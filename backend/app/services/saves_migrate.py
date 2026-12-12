"""Migration de la réserve vers les noms techniques (spec règle de nommage, §5), au démarrage.

Chaque dossier de la réserve (`<réserve>/<jeu>/`) et des archives (`<réserve>/.archives/<jeu>/`)
prend le nom technique du jeu (saves.tech_name, préfixé du système de son image hors « win ») ;
l'ancien nom devient le nom d'affichage (`name` de meta.json / archive.json). Les échéances
d'archivage (archive-watch.json) suivent. Les états par client sont dans meta.json : ils suivent
le dossier.

Rien n'est effacé :
- un dossier n'est renommé que si le nom technique est libre (jamais par-dessus un dossier) ;
- deux anciens noms avec une copie courante : la plus récente (`newest`) prend le nom technique,
  l'autre reste en place et est signalée (une fois) ; un dossier technique qui a déjà sa copie
  courante reste toujours ;
- un doublon sans copie courante (seulement des versions datées) voit ses fichiers rangés dans le
  dossier gardé (renommés s'ils existent déjà, jamais écrasés), puis son dossier retiré s'il est
  vide. La limite des 3 versions s'applique ensuite, au fil des envois.

Les noms `dossier:` et `switch:` ne changent pas. Une deuxième passe ne fait rien.

Le système d'un nom vient de l'image de ce nom exact dans la bibliothèque, à la règle du lanceur
(saves.key_system : le dossier de l'image directement sous un dossier `roms`). Bibliothèque
illisible (partage pas encore monté) : rien n'est renommé, la migration attend qu'elle le soit
(resume, à chaque relecture de la bibliothèque) ou le prochain démarrage."""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path

from ..config import Settings
from .durable import fsync_dir, publish_new, write_atomic
from .saves import DIR_PREFIX, SWITCH_PREFIX, tech_name, valid_game
from .saves_store import CONFLICT_RE, CURRENT, META, STORE_LOCK, archives_in, reserve_root

STATE_FILE = "saves-migration.json"     # doublons déjà signalés : une ligne au journal, pas à chaque démarrage
_STAMP = re.compile(r"^\d{8}-\d{6}")
POSTPONED = "migration reportée : bibliothèque illisible (partage démonté ?), reprise dès qu'elle est lisible"

_postponed: set[Path] = set()           # dossiers d'état dont la migration attend la bibliothèque
_postponed_lock = threading.Lock()
_resume: Callable[[], None] | None = None


def on_resume(submit: Callable[[], None] | None) -> None:
    """Fonction appelée pour relancer une migration reportée (démarrage : soumission d'une tâche)."""
    global _resume
    _resume = submit


def resume(settings: Settings) -> None:
    """Relecture de la bibliothèque : une migration reportée est relancée (une fois) dès que la
    bibliothèque est lisible."""
    from .archive_watch import roms_readable  # import ici : archive_watch importe saves_status

    with _postponed_lock:
        if settings.state_dir not in _postponed or _resume is None or not roms_readable(settings):
            return
        _postponed.discard(settings.state_dir)
    _resume()


def migrate(settings: Settings) -> list[str]:
    """Migre la réserve, les archives et les échéances ; rend les lignes du journal (renommages,
    versions rangées, doublons laissés en place), [] s'il n'y a rien à faire, [POSTPONED] si la
    bibliothèque est illisible (rien n'est touché)."""
    from . import archive_watch, saves_archive
    from .saves_status import exact_keys  # import ici : saves_status importe ce qui en dépend

    if not archive_watch.roms_readable(settings):
        with _postponed_lock:
            _postponed.add(settings.state_dir)
        return [POSTPONED]
    with _postponed_lock:
        _postponed.discard(settings.state_dir)
    exact = exact_keys(settings, ttl=0)

    def key_of(name: str) -> str:
        # clé de la seule image de ce nom exact (système compris, règle du lanceur) ; aucune image :
        # nom technique sans système ; même nom sous plusieurs systèmes : celui sans système s'il en
        # est (« win » d'abord), sinon le dossier reste à son nom (aucun choix entre deux jeux)
        keys = exact.get(name, set())
        if len(keys) == 1:
            return next(iter(keys))
        bare = tech_name(name)
        return bare if not keys or bare in keys else name

    lines: list[str] = []
    left: dict[str, str] = {}           # doublon laissé en place → ligne du journal
    with STORE_LOCK:
        renamed = _migrate_reserve(reserve_root(settings), key_of, lines, left)
        _migrate_archives(saves_archive.archive_root(settings), saves_archive.INFO, key_of, lines, left)
    # hors de STORE_LOCK : archive_watch prend son verrou puis STORE_LOCK (restauration)
    if renamed:
        archive_watch.rename(settings, renamed)
    return lines + _report_left(settings, left)


def _candidates(root: Path, key_of) -> dict[str, list[str]]:
    """Clé → anciens noms à migrer (dossiers valides, hors dossier:/switch:, pas déjà au nom
    technique)."""
    groups: dict[str, list[str]] = {}
    if not root.is_dir():
        return groups
    for folder in sorted(root.iterdir(), key=lambda p: p.name):
        name = folder.name
        if not folder.is_dir() or not valid_game(name) or name.startswith((DIR_PREFIX, SWITCH_PREFIX)):
            continue
        key = key_of(name)
        if key != name:
            groups.setdefault(key, []).append(name)
    return groups


def _meta(folder: Path, file: str) -> dict:
    try:
        data = json.loads((folder / file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _newest(folder: Path) -> int:
    try:
        return int(_meta(folder, META).get("newest") or 0)
    except (TypeError, ValueError):
        return 0


def _has_current(folder: Path) -> bool:
    return (folder / CURRENT).is_file()


def _rename(root: Path, old: str, new: str, info_file: str) -> bool:
    """Renomme `root/old` en `root/new` si `new` est libre ; le nom d'affichage (`name`) est
    inscrit d'abord dans le fichier d'informations (un arrêt entre les deux ne perd rien : la passe
    suivante renomme). Un dossier de la réserve sans meta.json (versions datées seules) en reçoit un
    qui ne porte que ce nom : sans copie courante, il n'en est pas une (reserve_games, current_*),
    et une réception, un état ou une restauration gardent le nom (keep_identity). Une archive sans
    archive.json n'en reçoit pas : elle passerait pour complète (is_archived)."""
    source, target = root / old, root / new
    if target.exists():
        return False
    if (source / info_file).is_file():
        info = _meta(source, info_file)
        if info and not info.get("name"):
            info["name"] = old
            write_atomic(source / info_file, json.dumps(info, indent=2, ensure_ascii=False) + "\n")
    elif info_file == META:
        write_atomic(source / META, json.dumps({"name": old}, indent=2, ensure_ascii=False) + "\n")
    os.rename(source, target)
    fsync_dir(root)
    return True


def _stem(filename: str) -> tuple[str, str]:
    for ext in (".tar.gz", ".json"):
        if filename.endswith(ext) and len(filename) > len(ext):
            return filename[: -len(ext)], ext
    return filename, ""


def _free_stem(stem: str, exts: list[str], target: Path) -> str:
    """Nom libre dans `target` pour toutes les extensions d'une version : le même, sinon avec un
    numéro après l'horodatage (« -002 »…, comme new_stamp ; une version de conflit le garde
    devant « -conflit-<client> »)."""
    if not any((target / f"{stem}{ext}").exists() for ext in exts):
        return stem
    conflict = CONFLICT_RE.match(stem)
    base, tail = (conflict.group(1), f"-conflit-{conflict.group(2)}") if conflict else (stem, "")
    if _STAMP.match(base):
        base = base[:15]
    n = 2
    while True:
        name = f"{base}-{n:03d}{tail}"
        if not any((target / f"{name}{ext}").exists() for ext in exts):
            return name
        n += 1


def _fold(source: Path, target: Path) -> tuple[bool, bool]:
    """Range les fichiers de `source` (versions datées et de conflit, sans copie courante) dans
    `target`, sans rien écraser ; `source` est retiré s'il est vide. Son meta.json (états d'un
    dossier sans version courante, écrits par record_state) n'est ni fusionné ni jeté : il est mis
    de côté dans `target` sous `meta-<source>.json` (numéroté s'il existe déjà), lu par personne.
    Rend (des fichiers ont été rangés, `source` a disparu)."""
    moved = False
    stems: dict[str, list[str]] = {}
    for path in sorted(source.iterdir()):
        if path.is_file() and path.name != META:
            stem, ext = _stem(path.name)
            stems.setdefault(stem, []).append(ext)
    # chaque nom libre est choisi juste avant de ranger : deux fichiers ne visent jamais le même
    for stem, exts in stems.items():
        # .json d'abord : un arrêt au milieu laisse au pire un .json sans archive (ignoré)
        exts.sort(key=lambda e: e != ".json")
        name = _free_stem(stem, exts, target)
        for ext in exts:
            publish_new(source / f"{stem}{ext}", target / f"{name}{ext}")
        moved = True
    if (source / META).is_file():
        aside = _free_stem(f"meta-{source.name}", [".json"], target)
        publish_new(source / META, target / f"{aside}.json")
        moved = True
    fsync_dir(source)
    try:
        source.rmdir()          # seulement vide : jamais de suppression d'un fichier
    except OSError:
        return moved, False
    fsync_dir(source.parent)
    return moved, True


def _latest_version(folder: Path) -> str:
    found = archives_in(folder)
    return found[0] if found else ""


def _migrate_reserve(root: Path, key_of, lines: list[str], left: dict[str, str]) -> dict[str, str]:
    """Rend {ancien nom: nom technique} des dossiers renommés avec leur copie courante."""
    renamed: dict[str, str] = {}
    for key, olds in _candidates(root, key_of).items():
        target = root / key
        current = [o for o in olds if _has_current(root / o)]
        others = [o for o in olds if o not in current]
        kept = ""                                   # nom du dossier gardé, à la fin : key
        if target.is_dir() and _has_current(target):
            kept = key
            for old in current:
                plus = "plus récent" if _newest(target) >= _newest(root / old) else "existe déjà"
                left[old] = f"doublon laissé : {old} ({key} {plus})"
        elif current:
            winner = max(current, key=lambda o: _newest(root / o))      # à égalité : le premier par nom
            # dossier technique sans copie courante : ses versions rejoignent le gagnant
            if target.is_dir():
                moved, _ = _fold(target, root / winner)
                if moved:
                    lines.append(f"versions de {key} rangées dans {winner}")
            if _rename(root, winner, key, META):
                lines.append(f"{winner} → {key}")
                renamed[winner] = key
                kept = key
            else:
                left[winner] = f"doublon laissé : {winner} ({key} existe déjà)"
            for old in current:
                if old != winner:
                    left[old] = f"doublon laissé : {old} ({key} plus récent)"
        elif target.exists():
            kept = key
        else:
            first = max(others, key=lambda o: _latest_version(root / o))
            if _rename(root, first, key, META):
                lines.append(f"{first} → {key}")
                kept = key
            others = [o for o in others if o != first]
        if kept != key or not target.is_dir():
            continue
        for old in others:
            moved, removed = _fold(root / old, target)
            if moved:
                lines.append(f"versions de {old} rangées dans {key}")
            if not removed:
                left[old] = f"dossier laissé : {old} (fichiers restants)"
    return renamed


def _migrate_archives(root: Path, info_file: str, key_of, lines: list[str], left: dict[str, str]) -> None:
    for key, olds in _candidates(root, key_of).items():
        def newest(old: str) -> int:
            try:
                return int(_meta(root / old, info_file).get("newest") or 0)
            except (TypeError, ValueError):
                return 0

        for old in sorted(olds, key=lambda o: -newest(o)):
            if _rename(root, old, key, info_file):
                lines.append(f"archive de {old} → {key}")
            else:
                tag = f"archive:{old}"
                left[tag] = f"doublon laissé : archive de {old} ({key} existe déjà)"


def _report_left(settings: Settings, left: dict[str, str]) -> list[str]:
    """Lignes des doublons laissés en place, sauf ceux déjà signalés à un démarrage précédent ;
    la liste des signalés est remplacée par celle d'aujourd'hui (un doublon disparu en sort)."""
    path = settings.state_dir / STATE_FILE
    known = _meta(path.parent, path.name).get("reported")
    reported = {str(t) for t in known} if isinstance(known, list) else set()
    if reported != set(left):
        write_atomic(path, json.dumps({"reported": sorted(left)}, indent=2, ensure_ascii=False) + "\n")
    return [line for tag, line in left.items() if tag not in reported]
