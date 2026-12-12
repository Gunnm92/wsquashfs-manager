"""Renommage d'une image ou d'un dossier de jeu (onglet Images) : attente des clients hors ligne.

Un client qui n'est pas joignable au moment du renommage reçoit le renommage à son retour, dans
l'ordre où il a été demandé (une file par client). Seul un refus définitif (400, 409 « cible déjà
présente » ou « contexte déjà présent ») abandonne une attente, et avec elle les attentes suivantes qui
partaient du nom qu'elle devait donner. Tout autre échec (client occupé, injoignable, erreur, agent
trop ancien) arrête le rejeu de ce client et garde la file. Un agent d'une version connue plus ancienne
que RENAME_VERSION abandonne toute sa file.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from ..config import Settings
from .durable import write_atomic

log = logging.getLogger(__name__)

PENDING_FILE = "rename_pending.json"
_lock = threading.Lock()
_running: set[str] = set()              # clients dont un rejeu est en cours (non réentrant)
BUSY = ("jeu monté ou en cours", "envoi en cours")
REFUSED = ("cible déjà présente",)
REFUSED_PREFIX = ("contexte déjà présent",)


def _path(settings: Settings) -> Path:
    return settings.state_dir / PENDING_FILE


def _entry(raw: object) -> dict | None:
    """Attente valide (source et cible en texte) ; None pour une entrée abîmée, ignorée."""
    if not isinstance(raw, dict) or not isinstance(raw.get("from"), str) or not isinstance(raw.get("to"), str):
        return None
    return {"from": raw["from"], "to": raw["to"], "folder": bool(raw.get("folder"))}


def _load(settings: Settings) -> dict[str, list[dict]]:
    try:
        data = json.loads(_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, list[dict]] = {}
    for machine_id, raw_list in data.items():
        if isinstance(raw_list, list):
            entries = [e for e in (_entry(raw) for raw in raw_list) if e is not None]
            if entries:
                out[str(machine_id)] = entries
    return out


def _save(settings: Settings, data: dict[str, list[dict]]) -> None:
    write_atomic(_path(settings), json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def add_pending(settings: Settings, machine_id: str, src: str, dst: str, folder: bool) -> None:
    """Renommage de `src` en `dst` à faire sur ce client à son retour (en fin de file)."""
    with _lock:
        data = _load(settings)
        data.setdefault(machine_id, []).append({"from": src, "to": dst, "folder": bool(folder)})
        _save(settings, data)


def pending_for(settings: Settings, machine_id: str) -> list[dict]:
    """Renommages à rejouer sur ce client, dans l'ordre de la demande."""
    with _lock:
        return list(_load(settings).get(machine_id, []))


def drop_entry(settings: Settings, machine_id: str, entry: dict) -> bool:
    """Retire la tête de la file si c'est `entry` (comparaison, pas un retrait aveugle) ; False sinon."""
    with _lock:
        data = _load(settings)
        entries = data.get(machine_id, [])
        if not entries or entries[0] != entry:
            return False
        entries.pop(0)
        if entries:
            data[machine_id] = entries
        else:
            data.pop(machine_id, None)
        _save(settings, data)
        return True


def _drop_refused(settings: Settings, machine_id: str, entry: dict, reason: str) -> None:
    """Abandon définitif de `entry` (tête de file) et, en cascade, des attentes suivantes qui partent du
    nom qu'elle devait donner : ce nom désigne un autre jeu chez le client."""
    if not drop_entry(settings, machine_id, entry):
        return
    log.warning("renommage %s → %s abandonné sur le client %s : %s",
                entry["from"], entry["to"], machine_id, reason)
    tainted = {entry["to"]}
    with _lock:
        data = _load(settings)
        kept, dropped = [], []
        for later in data.get(machine_id, []):
            if later["from"] in tainted:
                dropped.append(later)
                tainted.add(later["to"])
            else:
                kept.append(later)
        if dropped:
            if kept:
                data[machine_id] = kept
            else:
                data.pop(machine_id, None)
            _save(settings, data)
    for later in dropped:
        log.warning("renommage %s → %s abandonné sur le client %s : suite de %s → %s",
                    later["from"], later["to"], machine_id, entry["from"], entry["to"])


def _drop_all(settings: Settings, machine_id: str) -> None:
    with _lock:
        data = _load(settings)
        data.pop(machine_id, None)
        _save(settings, data)


def catch_up(settings: Settings, machine_id: str) -> None:
    """Retour d'un client : rejoue ses renommages dans l'ordre. Un seul rejeu par client à la fois
    (un appel concurrent est ignoré). S'arrête et garde la file sur tout échec non définitif."""
    with _lock:
        if machine_id in _running:
            return
        _running.add(machine_id)
    try:
        _replay(settings, machine_id)
    finally:
        with _lock:
            _running.discard(machine_id)


def _replay(settings: Settings, machine_id: str) -> None:
    from . import clients
    from .agent import RENAME_VERSION, AgentRejected, AgentUnreachable, RenameConflict
    from .errors import ManagerError
    from .saves_keys import agent_version

    if not pending_for(settings, machine_id):
        return
    try:
        machine = clients.find_machine(settings, machine_id)
    except KeyError:
        return                                  # client retiré : ses attentes restent sans effet
    version = agent_version(machine)
    if 0 < version < RENAME_VERSION:            # version connue et trop ancienne : inutile d'insister
        log.warning("renommages en attente abandonnés sur le client %s : agent trop ancien", machine_id)
        _drop_all(settings, machine_id)
        return
    host = clients.open_machine(settings, machine_id)
    while pending := pending_for(settings, machine_id):
        entry = pending[0]
        try:
            host.games_rename(entry["from"], entry["to"], entry["folder"])
        except AgentUnreachable:
            return                              # hors ligne à nouveau : la suite attend le prochain retour
        except RenameConflict as exc:
            if exc.detail in BUSY:              # jeu monté, lancé ou envoi en cours : on réessaiera
                return
            if exc.detail in REFUSED or exc.detail.startswith(REFUSED_PREFIX):
                _drop_refused(settings, machine_id, entry, exc.detail)
                continue
            log.warning("renommage %s → %s reporté sur le client %s : %s",
                        entry["from"], entry["to"], machine_id, exc.detail)
            return
        except AgentRejected as exc:            # 400 : nom ou type refusé, définitivement
            _drop_refused(settings, machine_id, entry, str(exc))
            continue
        except ManagerError as exc:             # erreur passagère, jeton, certificat, agent : on garde
            log.warning("renommage %s → %s reporté sur le client %s : %s",
                        entry["from"], entry["to"], machine_id, exc)
            return
        if not drop_entry(settings, machine_id, entry):
            return                              # file changée sous nos pieds : pas de rejeu aveugle
