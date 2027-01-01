"""Synchro automatique par événements : aucun contrôle périodique des clients.

Le manager contacte un client seulement quand il se passe quelque chose :
- le client s'annonce (`online` : agent démarré, sortie de veille) ou termine une partie (`exit`,
  POST /v1/events) : `catch_up`, ce client seul, puis les autres s'il a remonté des parties ;
- un client envoie une partie (PUT /v1/saves/tar) : `received`, les autres clients, ce jeu ;
- le manager démarre, ou la synchro auto est activée dans les Réglages : `catch_up_all`, une fois.

Ces fonctions attendent leur tour (un seul passage à la fois) : les appeler en arrière-plan."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable

from ..config import Settings
from . import activity, archive_watch, saves_sync
from .clients import ensure_declared, machine_rows, manager_fingerprint, open_machine
from .errors import ManagerError

log = logging.getLogger("wsquashfs-manager")

# Second et dernier essai d'un jeu « en cours » : à l'événement de fin de partie, le lanceur tient
# encore le jeu quelques secondes (démontage).
BUSY_RETRY = 30

_lock = threading.Lock()
_turn = threading.Lock()
_pending: dict[tuple[frozenset[str], str], set[str] | None] = {}    # demandes en attente ; None : tous les jeux


def request(settings: Settings, games: Iterable[str] | None = None, exclude: Iterable[str] = (),
            only: str = "") -> list[dict]:
    """Passage de synchro auto (saves_sync.sync_auto). Une demande faite pendant un passage n'est pas
    perdue : elle attend, réunie à celles qui visent les mêmes clients (dix envois d'affilée : un
    passage en cours, puis un seul pour le reste)."""
    if not settings.auto_push or settings.mode == "autonome":
        return []
    key = (frozenset(exclude), only)
    with _lock:
        waiting = _pending.get(key, set())
        _pending[key] = None if games is None or waiting is None else waiting | set(games)
    with _turn:
        with _lock:
            if key not in _pending:
                return []           # déjà traitée avec une autre demande
            todo = _pending.pop(key)
        return saves_sync.sync_auto(settings, None if todo is None else sorted(todo), set(exclude), only=only)


def _contact(settings: Settings, row: dict) -> bool:
    """Client de retour : actions reportées (renommages, désinstallations, archives) et adresses du
    manager. Faux s'il ne répond pas."""
    try:
        info = open_machine(settings, row["id"], timeout=15).info()
    except ManagerError:
        archive_watch.client_lost(row["id"])
        return False
    archive_watch.client_lost(row["id"])            # il s'annonce : traité comme un retour
    archive_watch.client_seen(settings, row["id"])
    try:
        manager_fp = manager_fingerprint(settings).replace(":", "") if settings.machine_url else ""
    except ManagerError as exc:
        log.warning("%s", exc)
        manager_fp = ""
    info = info if isinstance(info, dict) else {}
    activity.from_info(row["id"], info)             # jeux en cours : rattrape une fin de partie perdue
    ensure_declared(settings, row, info, manager_fp)
    return True


def catch_up(settings: Settings, machine_id: str, retry: bool = True) -> None:
    """Met ce client à jour, et les autres pour les parties qu'il a remontées."""
    if settings.mode == "autonome":
        return
    row = next((r for r in machine_rows(settings) if r["id"] == machine_id), None)
    if row is None:
        return
    try:
        _catch_up(settings, row, retry)
    finally:
        activity.changed()          # même injoignable : son état a changé, l'interface relit


def _catch_up(settings: Settings, row: dict, retry: bool) -> None:
    machine_id = row["id"]
    if not _contact(settings, row):
        return
    results = request(settings, only=machine_id)
    pulled = [r["game"] for r in results if r["ok"] and r["action"] == "remontée"]
    if pulled:
        request(settings, pulled, exclude={machine_id})
    if retry and any(r["busy"] for r in results):
        timer = threading.Timer(BUSY_RETRY, catch_up, args=(settings, machine_id, False))
        timer.daemon = True
        timer.start()


def received(settings: Settings, game: str, exclude: Iterable[str] = ()) -> None:
    """Partie reçue d'un client : les autres sont mis à jour, puis l'interface relit."""
    try:
        request(settings, [game], exclude=exclude)
    finally:
        activity.changed()


def catch_up_all(settings: Settings) -> None:
    """Tous les clients, une fois : événements manqués pendant que le manager (ou la synchro) était arrêté."""
    if settings.mode == "autonome":
        return
    for row in machine_rows(settings):
        _contact(settings, row)
    request(settings)
    activity.changed()
