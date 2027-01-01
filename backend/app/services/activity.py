"""Activité des clients : jeux en cours, manettes et événements de partie (agent 11).

Deux sources, sans interrogation périodique des clients :
- GET /v1/info des agents (appelé à chaque relecture des sauvegardes, saves.status) : état de
  référence (jeux en cours, manettes, version du lanceur), qui remplace l'état connu du client ;
- POST /v1/events du lanceur (machine_api) : partie lancée ou terminée, entre deux relectures.

Chaque requête reconnue d'un client est aussi datée (`contact`) : hors de la maison, il parle au
manager par l'adresse publique alors que le manager ne peut pas le joindre.

Le manager n'interroge jamais un client à intervalle régulier (SPEC § 1).
L'interface lit l'état et les nouveaux événements ici (GET /api/clients/activity), sans contacter
les clients. Les événements de fin de partie sont aussi gardés dans activity.jsonl (historique borné).
"""

from __future__ import annotations

import ipaddress
import json
import threading
import time
from collections import deque

from ..config import Settings
from .durable import write_atomic

EVENT_KINDS = ("start", "exit")
CONTROLLER_KINDS = ("dualsense", "playstation", "xbox", "steam", "nintendo", "gamepad")
CRASH_SECONDS = 60                  # sortie en erreur avant ce délai : plantage probable
MAX_EVENTS = 200                    # événements gardés en mémoire pour l'interface
HISTORY_MAX = 2000                  # lignes de activity.jsonl au-delà desquelles on élague
HISTORY_KEEP = 1000
CONTACTS_FILE = "contacts.json"     # dernier appel de chaque client, gardé d'un démarrage à l'autre
CONTACT_EVERY = 60                  # s : appels rapprochés (liste, envois), une seule écriture

_lock = threading.Lock()
_live: dict[str, dict[str, int]] = {}            # client → {jeu: début (s)}
_controllers: dict[str, list[dict]] = {}         # client → manettes au dernier relevé
_events: deque[dict] = deque(maxlen=MAX_EVENTS)
_seq = 0
_changes = 0                                      # événements de clients entièrement traités (voir `changed`)
_contacts: dict[str, dict] | None = None         # client → {at, away} ; None : pas encore lu


def _load_contacts(settings: Settings) -> dict[str, dict]:
    """Appelée sous _lock."""
    global _contacts
    if _contacts is None:
        try:
            data = json.loads((settings.state_dir / CONTACTS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        _contacts = {k: {"at": v["at"], "away": bool(v.get("away"))} for k, v in data.items()
                     if isinstance(v, dict) and isinstance(v.get("at"), int)} if isinstance(data, dict) else {}
    return _contacts


def contact(settings: Settings, machine_id: str, address: str) -> None:
    """Requête reconnue d'un client, venue de `address` : `away` si c'est une adresse d'Internet."""
    try:
        away = ipaddress.ip_address(address).is_global
    except ValueError:
        away = False
    now = int(time.time())
    with _lock:
        contacts = _load_contacts(settings)
        before = contacts.get(machine_id)
        if before and before["away"] == away and now - before["at"] < CONTACT_EVERY:
            return
        contacts[machine_id] = {"at": now, "away": away}
        try:
            write_atomic(settings.state_dir / CONTACTS_FILE, json.dumps(contacts) + "\n")
        except OSError:
            pass                                        # date perdue au redémarrage, rien de plus


def clean_controllers(value: object) -> list[dict]:
    """Manettes valides d'une réponse d'agent ou d'un événement (16 au plus)."""
    out = []
    for c in value if isinstance(value, list) else []:
        if not isinstance(c, dict) or c.get("kind") not in CONTROLLER_KINDS:
            continue
        bus = c.get("bus") if c.get("bus") in ("usb", "bluetooth") else ""
        out.append({"kind": c["kind"], "name": str(c.get("name") or "")[:80], "bus": bus})
    return out[:16]


def clean_playing(value: object) -> dict[str, int]:
    """Jeux en cours d'une réponse d'agent : {jeu: début}."""
    out = {}
    for p in value if isinstance(value, list) else []:
        if isinstance(p, dict) and isinstance(p.get("game"), str) and 0 < len(p["game"]) <= 200:
            since = p.get("since")
            out[p["game"]] = since if isinstance(since, int) and since > 0 else 0
    return out


def from_info(machine_id: str, info: dict) -> None:
    """État de référence d'un client relu par GET /v1/info (agent 11 : champs playing, controllers)."""
    if "playing" not in info:
        return                                          # agent trop ancien : rien de connu
    with _lock:
        _live[machine_id] = clean_playing(info.get("playing"))
        _controllers[machine_id] = clean_controllers(info.get("controllers"))


def changed() -> None:
    """Un événement de client a fini d'être traité (rattrapage, partie reçue) : l'état des clients est à relire.
    L'interface compare ce compteur au dernier qu'elle a vu ; sans lui, elle devrait interroger les clients."""
    global _changes
    with _lock:
        _changes += 1


def forget(machine_id: str) -> None:
    with _lock:
        _live.pop(machine_id, None)
        _controllers.pop(machine_id, None)
        if _contacts:
            _contacts.pop(machine_id, None)


def record(settings: Settings, machine: dict, event: dict) -> dict:
    """Un événement envoyé par un client (déjà validé par machine_api) ; rend l'entrée du journal."""
    global _seq
    mid, game, kind = machine["id"], event["game"], event["event"]
    now = int(time.time())
    sent_at = event.get("at")
    at: int = sent_at if isinstance(sent_at, int) and sent_at > 0 else now
    entry = {"machine": mid, "name": machine.get("name") or mid, "event": kind, "game": game, "at": at}
    with _lock:
        if kind == "start":
            _live.setdefault(mid, {})[game] = at
            if event.get("controllers") is not None:
                _controllers[mid] = clean_controllers(event.get("controllers"))
        else:
            sent_start = event.get("started")
            started: int | None = sent_start if isinstance(sent_start, int) else _live.get(mid, {}).get(game)
            _live.get(mid, {}).pop(game, None)
            code = event.get("code") if isinstance(event.get("code"), int) else None
            duration = max(0, at - started) if started else None
            entry.update(code=code, duration=duration,
                         crash=bool(code not in (0, None) and duration is not None and duration < CRASH_SECONDS))
        _seq += 1
        entry["seq"] = _seq
        _events.append(entry)
    if kind == "exit":
        _history(settings, entry)
    return entry


def _history(settings: Settings, entry: dict) -> None:
    """Ajoute une fin de partie à activity.jsonl (élagué au-delà de HISTORY_MAX lignes)."""
    path = settings.state_dir / "activity.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({k: v for k, v in entry.items() if k != "seq"}, ensure_ascii=False) + "\n")
            lines = path.read_text(encoding="utf-8").splitlines()
            if len(lines) > HISTORY_MAX:
                path.write_text("\n".join(lines[-HISTORY_KEEP:]) + "\n", encoding="utf-8")
    except OSError:
        pass                                            # l'historique n'empêche jamais l'événement


def snapshot(settings: Settings, since: int = -1) -> dict:
    """État pour l'interface : jeux en cours, manettes et dernier appel par client, événements après `since`
    (tous si négatif ; aucun si `since` vaut 0 et qu'il n'y en a pas encore)."""
    with _lock:
        return {
            "seq": _seq,
            "changes": _changes,
            "contacts": {mid: dict(c) for mid, c in _load_contacts(settings).items()},
            "live": {mid: [{"game": g, "since": s} for g, s in sorted(games.items(), key=lambda x: x[1])]
                     for mid, games in _live.items()},
            "controllers": {mid: list(c) for mid, c in _controllers.items()},
            "events": [dict(e) for e in _events if e["seq"] > since] if since >= 0 else [dict(e) for e in _events],
        }


def reset() -> None:
    """Remise à zéro (tests)."""
    global _seq, _contacts, _changes
    with _lock:
        _contacts = None
        _live.clear()
        _controllers.clear()
        _events.clear()
        _seq = _changes = 0
