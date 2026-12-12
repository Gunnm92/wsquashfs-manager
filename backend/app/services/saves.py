"""Noms de jeux et dossiers des sauvegardes (SPEC « Manager de sauvegardes »).

Le manager de sauvegardes est réparti en modules :
- clients.py : registre des clients et déclaration du manager ;
- saves_store.py : la réserve du manager (archives, conflits, états) ;
- saves_sync.py : pull, push, suppression, décision, synchro automatique ;
- saves_status.py : l'état exposé (par client et par jeu) ;
- saves_actions.py : départage des conflits, envois automatiques, tâche « saves ».

Ce module ne contient que ce qui est commun : validité des noms de jeux et des
chemins de dossiers déclarés, préfixes des genres de sauvegardes.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path

from .errors import ManagerError

_CONTROL_OR_SEPARATOR = re.compile(r"[\x00-\x1f/\\]")
_GAME_SUFFIXES = (".wsquashfs", ".pc")     # nom d'image ou de dossier, jamais un nom de jeu
_BRACKETED = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_KANA_VOICING = ("\u3099", "\u309a")      # voisement du kana : conservé à la décomposition
GAME_MAX = 200                             # caractères
DIR_MAX = 512                              # caractères


def valid_game(name: object) -> bool:
    """Nom de jeu sûr (règle commune avec le lanceur, contract/cases/names.yaml) : non vide, 200
    caractères au plus, ni « / », ni « \\ », ni caractère de contrôle, pas de « . » initial, pas de
    « .. », et pas de suffixe .wsquashfs ni .pc (casse ignorée)."""
    if not isinstance(name, str) or not name or len(name) > GAME_MAX:
        return False
    if _CONTROL_OR_SEPARATOR.search(name) or name.startswith(".") or ".." in name:
        return False
    return not name.lower().endswith(_GAME_SUFFIXES)


def clean_dir(value: object) -> str | None:
    """Chemin d'un dossier déclaré par un client (à partir de son HOME, ex. « .local/share/x »),
    relayé aux autres clients : rendu s'il est relatif, non vide, 512 caractères au plus, sans
    caractère de contrôle, sans espace au bord, sans « .. » (« / » ou « \\ » séparateurs), et pas
    seulement « . » (la racine HOME ne se déclare pas) ; None sinon. Le lanceur le revérifie à la
    réception (checkDeclaredRel), avec la même règle."""
    if not isinstance(value, str) or not value or len(value) > DIR_MAX:
        return None
    if value != value.strip() or value.startswith(("/", "~")) or any(ord(c) < 32 for c in value):
        return None
    parts = value.replace("\\", "/").split("/")
    if any(part == ".." for part in parts) or not any(part not in ("", ".") for part in parts):
        return None
    return value


def check_game(name: object) -> str:
    if not valid_game(name):
        raise ManagerError(f"nom de jeu invalide : {name!r}")
    return str(name)


def game_name(filename: str) -> str:
    """Nom de jeu = nom de fichier de l'image sans .wsquashfs ni .pc (casse ignorée),
    comme `image.stem` dans le calcul de la taille des sauvegardes (scan)."""
    name = filename
    for suffix in (".wsquashfs", ".pc"):
        if name.lower().endswith(suffix) and len(name) > len(suffix):
            name = name[: -len(suffix)]
    return name


def dedupe(names) -> list[str]:
    return list(dict.fromkeys(names))


DIR_PREFIX = "dossier:"         # dossier déclaré sur les clients (agent v8)
SWITCH_PREFIX = "switch:"       # sauvegarde Eden d'un jeu Switch, par TitleID (agent v8)


def key_system(path: Path) -> str | None:
    """Système qui préfixe la clé d'une image ou d'un dossier de jeu, règle du lanceur (gameSystem) :
    le dossier qui le contient, s'il est directement dans un dossier `roms` ; None sinon (aucun
    préfixe, comme « win »)."""
    return path.parent.name if path.parent.parent.name == "roms" else None


def tech_name(name: str, system: str | None = None) -> str:
    """Nom technique d'un jeu (règle commune avec le lanceur, contract/cases/names.yaml, table `tech`) :
    passages (...) et [...] retirés, minuscules, NFKD sans accents (sauf le voisement du kana), NFC, seules
    les lettres et chiffres restent ; vide -> « jeu » + 8 hex du SHA-256 du nom donné. Système absent, ""
    ou "win" : sans préfixe, sinon le nom technique du système est collé devant."""
    text = _BRACKETED.sub("", name)
    text = "".join(c.lower() for c in text)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if c in _KANA_VOICING or unicodedata.category(c) != "Mn")
    text = unicodedata.normalize("NFC", text)
    key = "".join(c.lower() for c in text if unicodedata.category(c)[0] == "L" or unicodedata.category(c) == "Nd")
    if not key:
        key = "jeu" + hashlib.sha256(name.encode()).hexdigest()[:8]
    if system and system != "win":
        return tech_name(system) + key
    return key
