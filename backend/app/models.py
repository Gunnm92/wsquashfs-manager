"""Modèles de données (pydantic)."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


class ImageType(str, Enum):
    WINE_BATOCERA = "wine_batocera"     # prefix Batocera (system.reg)
    WINE_PROTON = "wine_proton"         # prefix Proton (config_info + version)
    WINE_OTHER = "wine_other"           # autre prefix Wine
    GAME_ONLY = "game_only"             # jeu seul, pas de prefix
    UNKNOWN = "unknown"


class RunnerKind(str, Enum):
    WINE = "wine"
    PROTON = "proton"
    CUSTOM = "custom"       # RUNNER=
    DEFAULT = "default"


class ImageState(str, Enum):
    OK = "ok"
    IN_USE = "in_use"         # monté / lancé
    MODIFIED = "modified"     # modifié depuis le scan (à relire)
    HAS_OLD = "has_old"       # .old présent


class AutorunKey(BaseModel):
    key: str
    value: str
    line: int  # numéro de ligne 1-indexé dans le fichier original
    raw: str   # ligne brute (avec CRLF éventuel conservé séparément)


class ImageInfo(BaseModel):
    id: str = ""                   # "<système>/<nom>" : le nom seul n'est pas unique
    kind: Literal["image", "folder"] = "image"   # dossier *.pc : jeu lancé directement, sans image
    path: Path
    name: str
    system: str | None = None      # dossier roms/<système>
    save_key: str = ""             # contexte du jeu (nom technique, rattaché par numéro Steam) : jamais affiché
    steam_appid: str | None = None # numéro Steam lu dans l'image ou le dossier (gardé avec l'analyse)
    size: int = 0
    mtime: float = 0.0
    version: str | None = None     # GAME_VERSION lu sans monter
    type: ImageType = ImageType.UNKNOWN
    runner: RunnerKind = RunnerKind.DEFAULT
    wine: str | None = None
    proton: str | None = None
    runner_path: str | None = None # RUNNER= (chemin d'un binaire wine du client)
    joined_runners: list[str] = Field(default_factory=list)   # dossiers runners/<nom> de l'image
    runner_joined: bool = False    # runner utilisé = runner intégré à l'image (comme le lanceur)
    hidraw: bool | None = None
    attach: str | None = None      # ATTACH= : commande lancée pendant le jeu (étiquette ATTACH)
    xinput: bool = False           # vrai si HIDRAW n'est pas à 1 (mode par défaut)
    cmd: str | None = None
    dir: str | None = None
    dxvk: bool = False
    vkd3d: bool = False
    extras: list[str] = Field(default_factory=list)   # .keys, fakeping, DllOverrides...
    saves_size: int = 0            # sauvegardes seules (périmètre du lanceur, comme l'onglet Sauvegardes)
    prefix_size: int = 0           # dossier saves/<jeu> entier : prefix Proton, Temp, caches compris
    saves_present: bool = False
    saves_newest: int = 0          # date (s) du fichier de sauvegarde le plus récent ici : la dernière partie connue
    has_old: bool = False
    old_size: int = 0              # taille en octets de <image>.old (0 sans .old)
    can_undo: bool = False         # dernière retouche en place annulable (aucune ancienne version gardée)
    override: list[str] = Field(default_factory=list)   # clés de <jeu>.wsquashfs.autorun
    override_note: str | None = None   # plusieurs surcharges voisines possibles : aucune prise (règle des voisins)
    state: ImageState = ImageState.OK
    art: str = ""                  # change avec l'affiche choisie (services/artset.py), "" : automatique


class ScanCacheEntry(BaseModel):
    path: str
    size: int
    mtime: float
    info: ImageInfo


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Task(BaseModel):
    id: str
    kind: str                        # "autorun" | ...
    title: str = ""                  # description lisible (« DXVK=0 », « autorun édité »…)
    image: str | None = None         # identifiant <système>/<nom>
    image_path: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)   # propres au type, persistés
    status: TaskStatus = TaskStatus.PENDING
    night: bool = False              # ne démarre que pendant la plage de nuit (Réglages)
    progress: float = 0.0            # 0..1
    phase: str = ""                  # étape en cours (extraction, mksquashfs, vérification…)
    log: list[str] = Field(default_factory=list)
    error: str | None = None
    created_at: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None


class RuleResult(BaseModel):
    """Résultat d'une règle YAML : une clé, un fichier, ou un avertissement."""
    key: str | None = None           # clé d'autorun proposée
    value: str | None = None
    file: str | None = None          # fichier à ajouter (chemin dans l'image)
    warning: str | None = None
    justification: str = ""
    confidence: str = "high"         # high | medium | low
    source: str = ""                 # nom de la règle
