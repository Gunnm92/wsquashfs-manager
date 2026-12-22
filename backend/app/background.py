"""Tâches de fond : rattrapage des clients au démarrage et purge des

anciennes versions (.old). Arrêtées à l'extinction (lifespan dans main.py)."""

from __future__ import annotations

import logging
import threading

from . import deps, library_index
from .services import saves_keys, sync_events
from .services.errors import ManagerError
from .services.rebuild import purge_backups

logger = logging.getLogger("wsquashfs-manager")


background_stop = threading.Event()     # arrêt des tâches de fond à l'extinction


def catch_up_clients() -> None:
    """Au démarrage : clients contactés une fois (événements manqués), voir services/sync_events.py."""
    try:
        sync_events.catch_up_all(deps.settings)
    except Exception:  # tâche de fond : le prochain événement réessaiera
        logger.exception("synchro automatique au démarrage impossible")


PURGE_INTERVAL = 86400                  # secondes entre deux purges des .old


def purge_old_backups() -> None:
    """Purge des .old plus vieux que la rétention (old_retention_days) et des annulations de
    retouches en place trop anciennes (rebuild.UNDO_DAYS)."""
    try:
        images = [info.path for info in library_index.refresh_library(deps.settings, force=False)]
        purge_backups(images, deps.settings.old_retention_days)
    except (OSError, ManagerError):
        # tâche de fond : un dossier inaccessible ne bloque ni le démarrage ni les purges suivantes
        logger.exception("purge des .old impossible")


def purge_loop() -> None:
    """Purge au démarrage, puis une fois par jour : un conteneur qui tourne des semaines ne
    garde pas les .old au-delà de la rétention."""
    purge_old_backups()
    while not background_stop.wait(PURGE_INTERVAL):
        purge_old_backups()


def submit_archive(games: list[str], origin: str) -> None:
    """Archivage automatique (services/archive_watch.py) : une tâche « saves » op archive."""
    try:
        names = saves_keys.image_names(deps.settings)
        shown = ", ".join(saves_keys.label(deps.settings, g, names=names) for g in games)
        deps.queue.submit("saves", None, None, {"op": "archive", "games": games, "origin": origin},
                          f"sauvegardes : archivage automatique de {shown}")
    except Exception:  # tâche de fond : la prochaine échéance ou le retour d'un client réessaiera
        logger.exception("archivage automatique impossible à soumettre")
