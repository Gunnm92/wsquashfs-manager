"""Renommage d'une image ou d'un dossier de jeu (onglet Images) : attente des clients hors ligne.

Un client qui n'est pas joignable au moment du renommage reçoit le renommage à son retour, dans
l'ordre où il a été demandé (une file par client). Un client occupé (jeu monté ou envoi en cours) garde
ses attentes ; un client qui refuse définitivement (cible ou contexte déjà présent) abandonne cette
entrée ; un agent trop ancien (avant RENAME_VERSION) abandonne toute sa file.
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


def _path(settings: Settings) -> Path:
    return settings.state_dir / PENDING_FILE


def _load(settings: Settings) -> dict[str, list[dict]]:
    try:
        data = json.loads(_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): [dict(e) for e in v if isinstance(e, dict)] for k, v in data.items() if isinstance(v, list)}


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


def drop_first(settings: Settings, machine_id: str) -> None:
    """Retire la première attente de ce client (rejouée, ou abandonnée)."""
    with _lock:
        data = _load(settings)
        entries = data.get(machine_id, [])
        if entries:
            entries.pop(0)
        if entries:
            data[machine_id] = entries
        else:
            data.pop(machine_id, None)
        _save(settings, data)


def _drop_all(settings: Settings, machine_id: str) -> None:
    with _lock:
        data = _load(settings)
        data.pop(machine_id, None)
        _save(settings, data)


def catch_up(settings: Settings, machine_id: str) -> None:
    """Retour d'un client : rejoue ses renommages dans l'ordre. S'arrête (et garde la suite) si le
    client est occupé ou injoignable ; abandonne une entrée refusée définitivement ; abandonne toute la
    file si l'agent est trop ancien pour renommer."""
    from . import clients
    from .agent import RENAME_VERSION, AgentUnreachable
    from .errors import ManagerError
    from .saves_keys import agent_version

    if not pending_for(settings, machine_id):
        return
    try:
        machine = clients.find_machine(settings, machine_id)
    except KeyError:
        return                                  # client retiré : ses attentes restent sans effet
    if agent_version(machine) < RENAME_VERSION:
        log.warning("renommages en attente abandonnés sur le client %s : agent trop ancien", machine_id)
        _drop_all(settings, machine_id)
        return
    host = clients.open_machine(settings, machine_id)
    while pending := pending_for(settings, machine_id):
        entry = pending[0]
        try:
            host.games_rename(entry["from"], entry["to"], bool(entry["folder"]))
        except AgentUnreachable:
            return                              # hors ligne à nouveau : la suite attend le prochain retour
        except ManagerError as exc:
            if "en cours" in str(exc):          # jeu monté, lancé ou envoi en cours : on réessaiera
                return
            log.warning("renommage %s → %s abandonné sur le client %s : %s",
                        entry["from"], entry["to"], machine_id, exc)
        drop_first(settings, machine_id)
