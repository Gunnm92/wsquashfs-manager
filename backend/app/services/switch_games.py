"""Jeux Switch de la ludothèque (roms/switch et roms/switch2), retrouvés par le TitleID de leurs
sauvegardes Eden : nom affiché, système et jaquette.

Le manager les lit lui-même : un client éteint, ou qui ne sait pas nommer un jeu, ne réduit pas sa
ligne à un identifiant. Sources : gamelist.xml (nom et médias de la fiche ; TitleID dans <path>),
puis les noms de fichiers « Nom [TitleID]… ». Un dossier n'est relu que s'il a changé.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Settings
from .artwork import Artwork, es_entry_art, es_media
from .saves import SWITCH_PREFIX

SYSTEMS = ("switch", "switch2")
_TITLE = re.compile(r"[0-9A-F]{16}")
_TITLE_IN_PATH = re.compile(r"\[([0-9A-Fa-f]{16})\]")
# Édition Switch 2 d'un jeu Switch : 04…001, le jeu d'origine étant 01…000
# (Super Mario Bros. Wonder : 040015100B514001 et 010015100B514000)
_EDITION = re.compile(r"04([0-9A-F]{11})001")


@dataclass
class SwitchGame:
    name: str
    system: str                                         # switch | switch2 (dossier sous roms/)
    folder: Path
    media: list[str] = field(default_factory=list)      # chemins donnés par la fiche, par préférence


@dataclass
class _Folder:
    stamp: tuple
    by_id: dict[str, SwitchGame]
    by_name: dict[str, list[SwitchGame]]


_folders: dict[str, _Folder] = {}       # dossier → contenu lu (remplacé d'un bloc : pas de verrou)


def _plain(name: str) -> str:
    return re.sub(r"[\W_]+", "", name.lower())


def _clean(name: str) -> str:
    """Nom sans « [TitleID]… » (fiche jamais complétée, nom de fichier)."""
    return " ".join(_TITLE_IN_PATH.split(name)[0].split())[:160]


def _stamp(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _read(folder: Path, system: str) -> _Folder:
    gamelist = folder / "gamelist.xml"
    stamp = (_stamp(folder), _stamp(gamelist))
    known = _folders.get(str(folder))
    if known and known.stamp == stamp:
        return known
    exact: dict[str, SwitchGame] = {}
    updates: dict[str, SwitchGame] = {}
    by_name: dict[str, list[SwitchGame]] = {}

    def add(path: str, game: SwitchGame) -> None:
        for title in _TITLE_IN_PATH.findall(path):
            title = title.upper()
            exact.setdefault(title, game)
            updates.setdefault(title[:13] + "000", game)     # mise à jour (…800) : son jeu de base

    try:
        entries = list(ET.parse(gamelist).getroot().iter("game")) if stamp[1] else []
    except (ET.ParseError, OSError):
        entries = []
    for entry in entries:
        path = entry.findtext("path") or ""
        name = _clean(entry.findtext("name") or "") or _clean(Path(path).name)
        game = SwitchGame(name, system, folder, es_entry_art(entry))
        add(path, game)
        if name:
            by_name.setdefault(_plain(name), []).append(game)
    try:
        files = sorted(p.name for p in folder.iterdir()) if stamp[0] else []
    except OSError:
        files = []
    for name in files:
        if _clean(name) and _TITLE_IN_PATH.search(name):
            add(name, SwitchGame(_clean(name), system, folder))
    found = _Folder(stamp, updates | exact, by_name)
    _folders[str(folder)] = found
    return found


def _library(settings: Settings) -> list[_Folder]:
    out = []
    for root in settings.roms_roots or settings.roms_dirs:
        for system in SYSTEMS:
            folder = Path(root) if Path(root).name == system else Path(root) / system
            out.append(_read(folder.resolve(), system))
    return out


def _find(folders: list[_Folder], title: str) -> SwitchGame | None:
    return next((f.by_id[title] for f in folders if title in f.by_id), None)


def _original(title: str) -> str:
    """TitleID du jeu Switch dont `title` est l'édition Switch 2, "" sinon."""
    match = _EDITION.fullmatch(title)
    return f"01{match.group(1)}000" if match else ""


def title_of(game: str) -> str:
    """TitleID d'une ligne « switch:<TitleID> », "" si ce n'en est pas une."""
    title = game[len(SWITCH_PREFIX):].upper() if game.startswith(SWITCH_PREFIX) else ""
    return title if _TITLE.fullmatch(title) else ""


def name_of(settings: Settings, game: str) -> str:
    """Nom d'un jeu Switch dans la ludothèque (à défaut celui du jeu dont il est l'édition Switch 2),
    "" s'il n'y est pas."""
    title = title_of(game)
    if not title:
        return ""
    folders = _library(settings)
    found = _find(folders, title) or _find(folders, _original(title))
    return found.name if found else ""


def system_of(settings: Settings, game: str) -> str:
    """« switch » ou « switch2 » : dossier du jeu ; absent de la ludothèque, d'après son TitleID
    (ceux des jeux Switch 2 commencent par 04)."""
    title = title_of(game)
    found = _find(_library(settings), title) if title else None
    return found.system if found else "switch2" if title.startswith("04") else "switch"


def artwork_of(settings: Settings, game: str) -> Artwork | None:
    """Jaquette d'un jeu Switch : médias de sa fiche ; sans média, ceux d'une fiche du même nom (le
    même jeu sous un autre fichier), puis ceux du jeu d'origine d'une édition Switch 2."""
    title = title_of(game)
    if not title:
        return None
    folders = _library(settings)
    for wanted in filter(None, (title, _original(title))):
        found = _find(folders, wanted)
        if not found:
            continue
        twins = [g for f in folders for g in f.by_name.get(_plain(found.name), [])]
        for candidate in (found, *twins):
            for rel in candidate.media:
                if art := es_media(candidate.folder, rel):
                    return art
    return None
