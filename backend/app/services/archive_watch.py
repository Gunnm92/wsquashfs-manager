"""Archivage automatique des sauvegardes, par événements (aucun contrôle périodique).

- Relecture de la bibliothèque (`observe`, appelé par library_index.refresh_library) : un jeu de la
  réserve sans image reçoit une échéance « maintenant + 24 h », notée dans
  `state_dir/archive-watch.json`, et un minuteur ; une image revenue annule l'échéance et restaure
  l'archive du jeu s'il en a une. Rien ne se passe si un dossier roms est absent ou vide (partage
  démonté) ni en mode autonome.
- Échéance atteinte : les conditions sont revérifiées (saves_sync.archive_refusal) ; si l'archivage
  est possible, une tâche « saves » op archive est soumise, sinon l'échéance reste.
- Retour d'un client (`client_seen`, appelé par saves_status.status quand il répond après avoir été
  injoignable) : suppressions en attente sur ce client, puis échéances dépassées revérifiées.
- Démarrage (`start`, lifespan) : minuteurs recréés depuis le fichier ; une échéance passée part
  tout de suite.

Une échéance ne disparaît que quand le jeu est archivé ou quand son image revient."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..config import Settings
from . import saves_archive, scan
from .durable import write_atomic
from .errors import ManagerError
from .saves import DIR_PREFIX, SWITCH_PREFIX, game_name, tech_name
from .saves_store import reserve_games

log = logging.getLogger("wsquashfs-manager")

ARCHIVE_DELAY = 86400                   # secondes entre la disparition de l'image et l'archivage
NOT_SCANNED_RETRY = 300                 # secondes : échéance revérifiée tant que la bibliothèque n'est pas analysée
WATCH_FILE = "archive-watch.json"

_lock = threading.RLock()
_ctx: dict[str, Any] = {}               # settings_of, submit, timer, now, background (vide : arrêté)
_timers: dict[str, Any] = {}
_online: set[str] = set()               # clients vus joignables depuis leur dernière perte de contact


def _run_in_thread(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name="archives", daemon=True).start()


def _path(settings: Settings) -> Path:
    return settings.state_dir / WATCH_FILE


def _load(settings: Settings) -> dict[str, float]:
    try:
        data = json.loads(_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float))} if isinstance(data, dict) else {}


def _save(settings: Settings, data: dict[str, float]) -> None:
    write_atomic(_path(settings), json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _watched(game: str) -> bool:
    """Seuls les jeux (images ou dossiers .pc) : ni dossiers déclarés, ni Switch."""
    return not game.startswith((DIR_PREFIX, SWITCH_PREFIX))


def _arm(game: str, deadline: float) -> None:
    _cancel(game)
    timer = _ctx["timer"](max(0.0, deadline - _ctx["now"]()), _due, args=(game,))
    timer.daemon = True
    timer.start()
    _timers[game] = timer


def _cancel(game: str) -> None:
    timer = _timers.pop(game, None)
    if timer is not None:
        timer.cancel()


def start(settings_of: Callable[[], Settings], submit: Callable[[list[str], str], None],
          timer: Callable[..., Any] = threading.Timer, now: Callable[[], float] = time.time,
          background: Callable[[Callable[[], None]], None] = _run_in_thread) -> None:
    """Active les événements et recrée les minuteurs des échéances enregistrées."""
    with _lock:
        _ctx.update(settings_of=settings_of, submit=submit, timer=timer, now=now, background=background)
        _online.clear()
        for game, deadline in _load(settings_of()).items():
            _arm(game, deadline)


def stop() -> None:
    with _lock:
        for game in list(_timers):
            _cancel(game)
        _ctx.clear()
        _online.clear()


def rename(settings: Settings, renamed: dict[str, str]) -> None:
    """Jeux renommés dans la réserve (migration vers les noms techniques, ancien → nouveau) : leurs
    échéances suivent le nouveau nom, minuteurs compris. Une échéance déjà posée au nouveau nom
    reste."""
    with _lock:
        data = _load(settings)
        before = dict(data)
        for old, new in renamed.items():
            if old in data:
                deadline = data.pop(old)
                data.setdefault(new, deadline)
        if data == before:
            return
        _save(settings, data)
        if _ctx:
            for game in list(_timers):
                if game not in data:
                    _cancel(game)
            for game, deadline in data.items():
                if game not in _timers:
                    _arm(game, deadline)


def roms_readable(settings: Settings) -> bool:
    """Tous les dossiers roms existent et ne sont pas vides (un partage démonté laisse un dossier
    vide) ; sinon aucune conclusion sur les images absentes."""
    dirs = settings.roms_dirs
    try:
        return bool(dirs) and all(Path(d).is_dir() and any(Path(d).iterdir()) for d in dirs)
    except OSError:
        return False


def observe(settings: Settings, images: list) -> None:
    """Relecture de la bibliothèque : échéances posées, annulées, archives restaurées."""
    from .saves_status import pc_keys, present_in  # import ici : saves_status importe ce module

    with _lock:
        if not _ctx or settings.mode != "connecte" or not roms_readable(settings):
            return
        # Clés des images de la bibliothèque (rattachement par numéro Steam compris), plus ce que voit
        # has_image (jeux PC de tous les dossiers roms) : la même règle, par clé, décide de l'échéance,
        # de l'archivage et de la restauration
        keys, bare = pc_keys(settings)
        keys |= {info.save_key or scan.base_key(info) for info in images}
        bare |= {tech_name(game_name(Path(info.path).name)) for info in images}

        def present(game: str) -> bool:
            return present_in(game, keys, bare)

        data = _load(settings)
        before = dict(data)
        reserve = set(reserve_games(settings))
        for game in reserve:
            if _watched(game) and not present(game) and game not in data:
                data[game] = _ctx["now"]() + ARCHIVE_DELAY
                _arm(game, data[game])
        for game in list(data):
            # image revenue, déjà archivé, ou sauvegardes supprimées entre-temps : plus d'échéance
            if present(game) or game not in reserve or saves_archive.is_archived(settings, game):
                del data[game]
                _cancel(game)
        for entry in saves_archive.archived_games(settings):
            if present(entry["game"]):
                try:
                    saves_archive.restore_archive(settings, entry["game"])
                    log.info("archives : sauvegardes de %s restaurées (image revenue)", entry["game"])
                except (ManagerError, OSError, KeyError) as exc:
                    log.warning("archives : restauration de %s impossible : %s", entry["game"], exc)
        if data != before:
            _save(settings, data)


def _due(game: str) -> None:
    """Échéance atteinte (ou revérifiée) : soumet l'archivage si les conditions sont réunies."""
    from . import saves_sync

    with _lock:
        if not _ctx:
            return
        settings, submit = _ctx["settings_of"](), _ctx["submit"]
    if settings.mode != "connecte":
        return
    if saves_archive.is_archived(settings, game) or game not in reserve_games(settings):
        with _lock:
            data = _load(settings)
            if data.pop(game, None) is not None:
                _save(settings, data)
        return
    reason = saves_sync.archive_refusal(settings, game, auto=True)
    if reason == saves_sync.NOT_SCANNED:       # démarrage : revérifié après la première analyse
        with _lock:
            if _ctx:
                _arm(game, _ctx["now"]() + NOT_SCANNED_RETRY)
        return
    if reason:
        log.info("archives : %s pas encore archivé (%s)", game, reason)
        return
    submit([game], "auto")


def client_lost(machine_id: str) -> None:
    """Client injoignable : son prochain retour sera traité par client_seen."""
    with _lock:
        _online.discard(machine_id)


def client_seen(settings: Settings, machine_id: str) -> None:
    """Client qui répond : au premier contact depuis sa perte, suppressions en attente sur lui et
    échéances dépassées revérifiées (en arrière-plan)."""
    with _lock:
        if not _ctx or machine_id in _online:
            return
        _online.add(machine_id)
        background, now = _ctx["background"], _ctx["now"]()
        overdue = [g for g, deadline in _load(settings).items() if deadline <= now]
    background(lambda: _catch_up(settings, machine_id, overdue))


def _catch_up(settings: Settings, machine_id: str, overdue: list[str]) -> None:
    from . import saves_sync

    for entry in saves_archive.archived_games(settings):
        if machine_id not in entry["pending"]:
            continue
        kept = saves_sync.catch_up_refusal(settings, entry["game"], machine_id)
        if kept:
            log.warning("archives : copie de %s gardée sur le client %s (%s)", entry["game"], machine_id, kept)
            continue
        done = saves_sync._archive_delete(settings, entry["game"], machine_id)
        if not done.get("pending"):
            saves_archive.set_pending(settings, entry["game"], [i for i in entry["pending"] if i != machine_id])
    for game in overdue:
        _due(game)
