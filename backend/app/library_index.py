"""Index en mémoire de la bibliothèque : le dernier scan, pour que la fiche d'une image ne
relance pas un scan complet. Les réglages et la file de tâches sont passés par l'appelant.
L'état « en cours » est revérifié par la file avant d'agir."""

from __future__ import annotations

import logging
import threading

from fastapi import HTTPException

from .config import Settings
from .models import ImageInfo, ImageState
from .services import archive_watch, saves_migrate, scan
from .services.tasks import TaskQueue

log = logging.getLogger("wsquashfs-manager")

library: dict[str, ImageInfo] = {}


library_lock = threading.Lock()

# Refus pour un dossier de jeu (`*.pc`) : il n'a pas d'image à reconstruire ni à éditer
DOSSIER_RECONSTRUCTION = "dossier : pas d'image à reconstruire"


def refresh_library(settings: Settings, force: bool) -> list[ImageInfo]:
    """Rescanne les dossiers roms/ et remplace l'index. Chaque relecture alimente l'archivage
    automatique des sauvegardes (image disparue ou revenue) et reprend une migration de la réserve
    reportée ; une erreur de ce côté ne fait jamais échouer la relecture."""
    images = scan.scan_all(settings, force=force)
    with library_lock:
        library.clear()
        library.update({info.id: info for info in images})
    try:
        archive_watch.observe(settings, images)
    except Exception:  # un archivage impossible ne bloque pas la bibliothèque
        log.exception("archives : relecture de la bibliothèque non prise en compte")
    try:
        saves_migrate.resume(settings)          # migration reportée faute de bibliothèque lisible
    except Exception:  # la relecture de la bibliothèque n'échoue jamais pour la migration
        log.exception("migration des sauvegardes : reprise impossible")
    return images


def with_task_state(queue: TaskQueue, info: ImageInfo) -> ImageInfo:
    """L'image affichée « modifiée » tant qu'une tâche est en attente ou en cours dessus."""
    if queue.active_for(info.id) and info.state != ImageState.IN_USE:
        info = info.model_copy(update={"state": ImageState.MODIFIED})
    return info


def find_image(settings: Settings, image_id: str) -> ImageInfo:
    """Image de l'index (rescannée si elle manque ou a disparu) ; 404 si inconnue."""
    with library_lock:
        info = library.get(image_id)
    if info is None or not info.path.exists():
        refresh_library(settings, force=False)
        with library_lock:
            info = library.get(image_id)
    if info is None:
        raise HTTPException(status_code=404, detail=f"image inconnue : {image_id}")
    return info


def require_image(info: ImageInfo, detail: str = DOSSIER_RECONSTRUCTION) -> ImageInfo:
    """L'entrée est une image `.wsquashfs` : 409 pour un dossier de jeu, qui n'a rien à
    reconstruire (son autorun.cmd s'écrit directement)."""
    if info.kind == "folder":
        raise HTTPException(status_code=409, detail=detail)
    return info


def fresh_image(settings: Settings, queue: TaskQueue, image_id: str) -> ImageInfo:
    """Image relue (après une reconstruction, un échange de .old…)."""
    refresh_library(settings, force=False)
    return with_task_state(queue, find_image(settings, image_id))
