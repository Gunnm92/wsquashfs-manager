"""Mesure de la partie dans une archive de sauvegardes : taille, date et contenu sans les fichiers
hors partie (journaux, rapports de plantage, caches de pipeline et de shaders).

Ces fichiers sont réécrits à chaque démarrage d'un jeu : comptés, ils font paraître « plus récente »
ou « différente » la copie d'une machine qui n'a jamais joué (cas Layton du 20/12/2026 : le journal
EOS d'un premier lancement sur le Deck a battu la partie de SteamBox). La règle est commune avec le
lanceur : contract/cases/save-noise.yaml.

La mesure se fait sur l'archive reçue par le manager : elle ne dépend pas de la version de l'agent.
Elle est gardée dans le .json de chaque version (clé `game`, avec le numéro de la règle) et refaite
si la règle change.
"""

from __future__ import annotations

import hashlib
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path

RULE = 1        # numéro de la règle des fichiers hors partie : une mesure d'une autre règle est refaite

NOISE_DIRS = frozenset({"logs", "crashes", "crashreportclient", "crashdumps", "temp", "d3dscache",
                        "dxcache", "inetcache", "nvidia"})
NOISE_SUFFIXES = (".log", ".dmp", ".mdmp", ".upipelinecache", ".ushaderprecache")
NOISE_NAMES = frozenset({"output_log.txt"})
_ROTATED_LOG = re.compile(r"\.log\.(\d+|old|bak)$")


def is_noise(rel: str) -> bool:
    """Vrai si le fichier `rel` (chemin relatif, « / ») est hors partie (save-noise.yaml)."""
    parts = [p for p in rel.replace("\\", "/").lower().split("/") if p and p != "."]
    if not parts:
        return False
    *dirs, name = parts
    if any(d in NOISE_DIRS or "shadercache" in d for d in dirs):
        return True
    return name.endswith(NOISE_SUFFIXES) or name in NOISE_NAMES or bool(_ROTATED_LOG.search(name))


@dataclass(frozen=True)
class Measure:
    """Partie d'une archive : `size` octets, `newest` date du plus récent (s), `content` empreinte des
    contenus ("" sans fichier de partie), `files` nombre de fichiers de partie."""
    size: int
    newest: int
    content: str
    files: int

    def to_json(self) -> dict:
        return {"rule": RULE, "size": self.size, "newest": self.newest, "content": self.content,
                "files": self.files}

    @staticmethod
    def from_json(data: object) -> Measure | None:
        """Mesure gardée dans un .json ; None si absente, illisible ou d'une autre règle."""
        if not isinstance(data, dict) or data.get("rule") != RULE:
            return None
        try:
            return Measure(int(data["size"]), int(data["newest"]), str(data["content"]), int(data["files"]))
        except (KeyError, TypeError, ValueError):
            return None


def measure_archive(path: Path) -> Measure | None:
    """Mesure la partie d'une archive .tar.gz ; None si elle est illisible (la taille est alors
    inconnue : une décision sans base commune devient un conflit)."""
    lines: list[str] = []
    size = newest = 0
    try:
        with tarfile.open(path, "r|gz") as tar:
            for member in tar:
                if not member.isfile():
                    continue
                name = member.name.removeprefix("./")
                if is_noise(name):
                    continue
                handle = tar.extractfile(member)
                digest = hashlib.sha256()
                while handle is not None and (chunk := handle.read(1 << 20)):
                    digest.update(chunk)
                lines.append(f"{name}\x00{digest.hexdigest()}\n")
                size += member.size
                newest = max(newest, int(member.mtime))
    except (OSError, tarfile.TarError, EOFError):
        return None
    lines.sort()
    content = hashlib.sha256("".join(lines).encode("utf-8")).hexdigest() if lines else ""
    return Measure(size=size, newest=newest, content=content, files=len(lines))
