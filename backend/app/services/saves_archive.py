"""Archives des sauvegardes : une copie unique des sauvegardes d'un jeu dont l'image a quitté la
bibliothèque, gardée par le manager pour le jour où le jeu revient.

- Archive : `<réserve>/.archives/<jeu>/archive.tar.gz` (copie de la version courante de la réserve)
  et `archive.json` (empreintes, profil, dossier déclaré, date, origine, clients où la suppression
  reste à faire). Le « . » initial évite toute collision avec un nom de jeu (`valid_game` le
  refuse) et `saves_store.reserve_games` ignore ce dossier.
- Restauration : l'archive redevient la version courante de la réserve, sans état client (la
  synchro décide ensuite qui la reçoit). Jamais par-dessus une version courante existante.

Ce module ne parle à aucun client : l'opération complète (conditions, suppression sur les clients)
est dans saves_sync.archive."""

from __future__ import annotations

import json
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

from ..config import Settings
from .durable import fsync_dir, publish_new, write_atomic
from .errors import ManagerError
from .saves import check_game, valid_game
from .saves_store import CURRENT, META, STORE_LOCK, reserve_dir, reserve_meta, reserve_root

ARCHIVES_DIR = ".archives"
ARCHIVE = "archive.tar.gz"
INFO = "archive.json"
_KEPT = ("fingerprint", "newest", "size", "profile", "content", "source", "dir", "name", "appid", "aliases",
         "game")    # game : mesure de la partie (saves_measure)


def archive_root(settings: Settings) -> Path:
    return reserve_root(settings) / ARCHIVES_DIR


def _folder(settings: Settings, game: str) -> Path:
    return archive_root(settings) / check_game(game)


def _info(settings: Settings, game: str) -> dict | None:
    try:
        data = json.loads((_folder(settings, game) / INFO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def archive_path(settings: Settings, game: str) -> Path:
    """Archive d'un jeu (archive.tar.gz), qu'elle existe ou non."""
    return _folder(settings, game) / ARCHIVE


def archive_info(settings: Settings, game: str) -> dict | None:
    """Informations de l'archive d'un jeu (archive.json) ; None sans archive lisible."""
    return _info(settings, game)


def _write_info(settings: Settings, game: str, info: dict) -> None:
    write_atomic(_folder(settings, game) / INFO, json.dumps(info, indent=2, ensure_ascii=False) + "\n")


def is_archived(settings: Settings, game: str) -> bool:
    if not valid_game(game):
        return False
    folder = _folder(settings, game)
    return (folder / ARCHIVE).is_file() and (folder / INFO).is_file()


def archived_games(settings: Settings) -> list[dict]:
    """Jeux archivés, par clé : {game (clé), label (nom d'affichage enregistré, sinon la clé),
    archived_at (epoch), size, origin, pending}."""
    root = archive_root(settings)
    if not root.is_dir():
        return []
    out = []
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or not is_archived(settings, folder.name):
            continue
        info = _info(settings, folder.name) or {}
        out.append({"game": folder.name, "label": str(info.get("name") or folder.name),
                    "archived_at": int(info.get("archived_at") or 0),
                    "size": int(info.get("size") or 0), "origin": str(info.get("origin") or ""),
                    "pending": [str(i) for i in info.get("pending") or []]})
    return out


def store_archive(settings: Settings, game: str, origin: str) -> dict:
    """Copie la version courante de la réserve dans l'archive du jeu (remplace une archive
    existante) ; rend les informations enregistrées. ManagerError sans version courante. Une
    erreur d'écriture laisse la réserve intacte et aucune archive partielle. Sous STORE_LOCK : aucun
    envoi d'un client ne remplace la version courante pendant la copie (après, il est refusé).
    `states` (empreinte de chaque client au dernier échange) sert au rattrapage des clients
    injoignables : une copie qui a changé depuis n'est pas effacée."""
    with STORE_LOCK:
        return _store_archive(settings, game, origin)


def _store_archive(settings: Settings, game: str, origin: str) -> dict:
    source = reserve_dir(settings, game) / CURRENT
    meta = reserve_meta(settings, game) or {}
    if not source.is_file():
        raise ManagerError(f"pas de copie sur le manager pour {game}")
    folder = _folder(settings, game)
    folder.mkdir(parents=True, exist_ok=True)
    part, target = folder / f"{ARCHIVE}.part", folder / ARCHIVE
    info = {key: meta[key] for key in _KEPT if key in meta}
    info.update(archived_at=int(time.time()), origin=origin, pending=[],
                states=dict(meta["states"]) if isinstance(meta.get("states"), dict) else {})
    try:
        shutil.copyfile(source, part)
        if target.exists():
            (folder / INFO).unlink(missing_ok=True)       # plus d'archive valide pendant le remplacement
            target.unlink()
        publish_new(part, target)
        _write_info(settings, game, info)
    except BaseException:
        part.unlink(missing_ok=True)
        if not (folder / INFO).is_file():
            target.unlink(missing_ok=True)
        raise
    return info


def drop_reserve(settings: Settings, game: str) -> None:
    """Supprime tout le dossier du jeu dans la réserve : version courante, versions datées et de
    conflit, états."""
    folder = reserve_dir(settings, game)
    with STORE_LOCK:
        if folder.exists():
            shutil.rmtree(folder)
            fsync_dir(folder.parent)


def set_pending(settings: Settings, game: str, ids: list[str]) -> None:
    """Clients où la suppression reste à faire (éteints pendant l'archivage)."""
    info = _info(settings, game)
    if info is None:
        raise KeyError(game)
    info["pending"] = sorted(set(ids))
    _write_info(settings, game, info)


def restore_archive(settings: Settings, game: str) -> dict:
    """L'archive redevient la version courante de la réserve (meta reconstitué, aucun état client),
    puis le dossier d'archive est supprimé. ManagerError si la réserve a déjà une version courante
    (nouvelle partie entre-temps : rien n'est écrasé, l'archive reste) ; KeyError sans archive."""
    if not is_archived(settings, game):
        raise KeyError(game)
    info = _info(settings, game) or {}
    folder = _folder(settings, game)
    d = reserve_dir(settings, game)
    with STORE_LOCK:
        if (d / CURRENT).exists():
            raise ManagerError(f"{game} a déjà une sauvegarde sur le manager : archive gardée")
        d.mkdir(parents=True, exist_ok=True)
        part = d / f"{CURRENT}.part"
        try:
            shutil.copyfile(folder / ARCHIVE, part)
            publish_new(part, d / CURRENT)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        meta = {key: info[key] for key in _KEPT if key in info}
        meta.update(fetched_at=datetime.now(UTC).isoformat(timespec="seconds"), states={})
        write_atomic(d / META, json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    shutil.rmtree(folder)
    fsync_dir(folder.parent)
    return meta


def delete_archive(settings: Settings, game: str) -> None:
    """Supprime définitivement l'archive d'un jeu ; KeyError si elle n'existe pas."""
    if not is_archived(settings, game):
        raise KeyError(game)
    folder = _folder(settings, game)
    shutil.rmtree(folder)
    fsync_dir(folder.parent)
