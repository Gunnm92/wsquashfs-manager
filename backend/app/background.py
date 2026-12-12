"""Tâches de fond : synchronisation automatique des clients en retard et purge des

anciennes versions (.old). Arrêtées à l'extinction (lifespan dans main.py)."""

from __future__ import annotations

import logging
import threading

from . import deps, library_index
from .services import saves_keys, saves_sync
from .services.errors import ManagerError
from .services.rebuild import purge_backups

logger = logging.getLogger("wsquashfs-manager")


background_stop = threading.Event()     # arrêt des tâches de fond à l'extinction


AUTO_PUSH_IDLE = 5                      # secondes entre deux tours quand la synchro auto est désactivée


def auto_push_loop() -> None:
    """Mise à jour automatique des clients en retard (services/saves_sync.py sync_auto), toutes les
    `auto_push_interval` secondes ; 0 : désactivée (tours vides). Relu à chaque tour : un réglage
    prend effet tout de suite."""
    while not background_stop.wait(deps.settings.auto_push_interval or AUTO_PUSH_IDLE):
        if not deps.settings.auto_push_interval or deps.settings.mode == "autonome":
            continue
        try:
            saves_sync.sync_auto(deps.settings)
        except Exception:  # tâche de fond : une erreur ne tue pas la boucle
            logger.exception("mise à jour automatique des clients impossible")


PURGE_INTERVAL = 86400                  # secondes entre deux purges des .old


def purge_old_backups() -> None:
    """Purge des .old plus vieux que la rétention (old_retention_days)."""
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


MIGRATE_TITLE = "sauvegardes : passage aux noms techniques"


def submit_archive(games: list[str], origin: str) -> None:
    """Archivage automatique (services/archive_watch.py) : une tâche « saves » op archive."""
    try:
        names = saves_keys.image_names(deps.settings)
        shown = ", ".join(saves_keys.label(deps.settings, g, names=names) for g in games)
        deps.queue.submit("saves", None, None, {"op": "archive", "games": games, "origin": origin},
                          f"sauvegardes : archivage automatique de {shown}")
    except Exception:  # tâche de fond : la prochaine échéance ou le retour d'un client réessaiera
        logger.exception("archivage automatique impossible à soumettre")


def submit_migrate() -> None:
    """Migration de la réserve vers les noms techniques (services/saves_migrate.py) reportée faute de
    bibliothèque lisible : tâche « saves » op migrate, dans la file (après les tâches de sauvegardes en
    cours, qui occupent tous les clients comme elle)."""
    try:
        deps.queue.submit("saves", None, None, {"op": "migrate"}, MIGRATE_TITLE)
    except Exception:  # tâche de fond : le prochain démarrage réessaie
        logger.exception("migration des sauvegardes impossible à soumettre")


def run_migrate() -> None:
    """Démarrage : migration de la réserve vers les noms techniques, dans le démarrage même, avant la
    file (une tâche de sauvegardes relue d'avant la mise à jour ne passe jamais sur une réserve pas
    encore migrée) et avant le serveur des clients. Gardée au journal des tâches."""
    try:
        deps.queue.run_inline("saves", {"op": "migrate"}, MIGRATE_TITLE)
    except Exception:  # démarrage : une erreur ne bloque pas le service (le prochain démarrage réessaie)
        logger.exception("migration des sauvegardes impossible")
