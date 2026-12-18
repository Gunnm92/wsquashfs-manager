"""Scan des dossiers roms/ avec cache.

Le cache (taille + mtime de chaque image) évite de relire le CONTENU des
images non modifiées (SPEC § 2.1) : autorun, liste des fichiers, type de
prefix. L'état qui change sans que l'image change — sauvegardes, `.old`,
`.keys`, jeu en cours — est recalculé à chaque scan.

La lecture se fait SANS monter l'image (`unsquashfs -cat`, `unsquashfs -l`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from ..config import Settings
from ..models import ImageInfo, ImageState, ImageType, RunnerKind
from .autorun import (
    Autorun,
    decode_autorun,
    merge_override,
    neighbor_file,
    neighbor_note,
    override_path,
    unquote,
)
from .durable import write_atomic
from .saves import game_name, key_system, tech_name
from .saves_store import context_identities, context_key

_CACHE_DIR = Path.home() / ".cache/wsquashfs-manager"
_CACHE_VERSION = 4          # à incrémenter quand le contenu mis en cache change (4 : numéro Steam)

# Dossiers système du prefix : un dinput8.dll qui s'y trouve n'est pas un relais.
_SYSTEM_DIRS = ("drive_c/windows/",)


def image_id(image: Path, system: str | None) -> str:
    return f"{system}/{image.stem}" if system else image.stem


def system_of(roms_dirs: list[str], image: Path) -> str | None:
    """Système d'une image d'après le dossier roms/ qui la contient (même déduction que
    `_find_images`) ; None si elle n'est dans aucun dossier roms/ ou directement dans l'un
    d'eux (sans système)."""
    for d in roms_dirs:
        root = Path(d).expanduser()
        try:
            rel = image.relative_to(root)
        except ValueError:
            continue
        if len(rel.parts) > 1:
            return rel.parts[0]
        return root.resolve().name if root.resolve().parent.name == "roms" else None
    return None


def _find_images(roms_dirs: list[str], max_depth: int,
                 suffix: str = ".wsquashfs") -> list[tuple[Path, str | None]]:
    """Retourne [(chemin image, système), ...], sans descendre au-delà de
    `max_depth` niveaux sous chaque dossier roms/. système = premier
    sous-dossier si l'image est dans roms/<système>/. `suffix` : extension
    cherchée (« .wsquashfs.old » pour les anciennes versions)."""
    out: list[tuple[Path, str | None]] = []
    seen: set[Path] = set()         # roms/ et roms/<système> cochés ensemble
    for d in roms_dirs:
        root = Path(d).expanduser()
        if not root.is_dir():
            continue
        for cur, dirnames, filenames in os.walk(root):
            depth = len(Path(cur).relative_to(root).parts)
            if depth + 1 >= max_depth:
                dirnames[:] = []            # ne pas descendre plus bas
            dirnames[:] = sorted(n for n in dirnames if not n.startswith("."))
            for f in sorted(filenames):
                if f.startswith(".") or not f.endswith(suffix):
                    continue
                p = Path(cur) / f
                if p.resolve() in seen:
                    continue
                seen.add(p.resolve())
                rel = p.relative_to(root)
                if len(rel.parts) > 1:
                    system = rel.parts[0]
                elif root.resolve().parent.name == "roms":
                    # Dossier choisi = roms/<système> lui-même : même déduction
                    # que le lanceur (batocera_saves_dir)
                    system = root.resolve().name
                else:
                    system = None
                out.append((p, system))
    return out


def find_damaged(settings: Settings) -> list[dict]:
    """Images absentes ou illisibles dont l'ancienne version (.old, ou .sb-old d'une édition
    en place) est intacte : ce qu'une coupure pendant un échange aurait pu laisser."""
    from .sqedit import undo_possible
    out = []
    for suffix in (".wsquashfs.old", ".wsquashfs.sb-old"):
        for old, system in _find_images(settings.roms_dirs, settings.scan_max_depth, suffix):
            image = old.with_name(old.name[:-len(suffix)] + ".wsquashfs")
            if not image.exists():
                problem = "image absente"
            elif not unsquashfs_ok(settings, image):
                problem = "image illisible"
            else:
                continue
            if suffix.endswith(".sb-old"):
                if not image.exists() or not undo_possible(image):
                    continue            # le superbloc seul ne remet rien sans l'image
                old_size = 0
            elif not unsquashfs_ok(settings, old):
                continue                # rien de sain à remettre
            else:
                old_size = old.stat().st_size
            out.append({"id": image_id(image, system), "image": str(image), "old": str(old),
                        "problem": problem, "old_size": old_size})
    return out


def unsquashfs_cat(settings: Settings, image: Path, member: str) -> bytes | None:
    if not shutil.which(settings.unsquashfs):
        return None
    try:
        r = subprocess.run([settings.unsquashfs, "-cat", str(image), member],
                           capture_output=True, timeout=60, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return r.stdout if r.returncode == 0 else None


def unsquashfs_ok(settings: Settings, image: Path) -> bool:
    """Superbloc et table lisibles (`unsquashfs -s`)."""
    try:
        return subprocess.run([settings.unsquashfs, "-s", str(image)], capture_output=True,
                              timeout=60, check=False).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def read_autorun_bytes(settings: Settings, image: Path) -> bytes | None:
    """Lit l'autorun sans monter l'image (`unsquashfs -cat`), octets bruts
    (l'encodage est conservé à la réécriture). None s'il n'y en a pas. Pour un dossier de
    jeu (`*.pc`), c'est le `autorun.cmd` de sa racine, lu directement."""
    if image.is_dir():
        auto = folder_autorun_path(image)
        try:
            return auto.read_bytes() if auto is not None else None
        except OSError:
            return None
    return unsquashfs_cat(settings, image, "autorun.cmd")


def _read_autorun_from_image(settings: Settings, image: Path) -> str | None:
    data = read_autorun_bytes(settings, image)
    return decode_autorun(data)[0] if data is not None else None


def parse_listing(text: str) -> list[str]:
    """Sortie de `unsquashfs -l` (un chemin par ligne, préfixé par
    `squashfs-root`) → chemins relatifs à la racine de l'image, dossiers
    compris. Les noms avec espaces sont conservés tels quels."""
    out = []
    for line in text.splitlines():
        if line == "squashfs-root" or not line.startswith("squashfs-root/"):
            continue
        out.append(line[len("squashfs-root/"):])
    return out


def list_files_uncached(settings: Settings, image: Path) -> list[str] | None:
    if not shutil.which(settings.unsquashfs):
        return None
    try:
        r = subprocess.run([settings.unsquashfs, "-l", str(image)],
                           capture_output=True, timeout=120, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0:
        return None
    return parse_listing(r.stdout.decode("utf-8", errors="replace"))


def list_files(settings: Settings, image: Path) -> list[str]:
    """Arborescence de l'image, mise en cache par (taille, mtime) : un prefix
    compte des dizaines de milliers d'entrées, relues à chaque validation
    d'autorun et à chaque aperçu d'action en masse. Pour un dossier de jeu, l'arborescence
    est lue sur le disque, sans cache (le mtime du dossier ne dit rien de ses sous-dossiers)."""
    if image.is_dir():
        return _tree_listing(image)
    try:
        stat = image.stat()
    except OSError:
        return []
    key = hashlib.sha1(str(image).encode()).hexdigest()
    cache_file = _CACHE_DIR / "listings" / f"{key}.json"
    try:
        cached = json.loads(cache_file.read_text())
        if cached["size"] == stat.st_size and cached["mtime"] == stat.st_mtime:
            return cached["files"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    files = list_files_uncached(settings, image)
    if files is None:
        return []
    write_atomic(cache_file, json.dumps({"size": stat.st_size, "mtime": stat.st_mtime,
                                         "files": files}), durable=False)
    return files


def _tree_listing(root: Path) -> list[str]:
    """Chemins relatifs (« / ») des fichiers et dossiers sous `root`, liens non suivis."""
    out: list[str] = []
    for cur, dirnames, filenames in os.walk(root, followlinks=False):
        rel = Path(cur).relative_to(root)
        prefix = "" if rel == Path(".") else rel.as_posix() + "/"
        out.extend(prefix + name for name in [*dirnames, *filenames])
    # Ordre de l'arborescence : le contenu d'un dossier suit le dossier (« a », « a/x », « a b »)
    return sorted(out, key=lambda p: p.split("/"))


def detect_type(files: list[str]) -> ImageType:
    """Type d'après les fichiers À LA RACINE de l'image. Un prefix Proton
    (Heroic, Steam) contient aussi system.reg : `config_info` est testé
    d'abord."""
    return _type_of_root({p.lower() for p in files if "/" not in p})


def _type_of_root(root: set[str]) -> ImageType:
    """Type d'après les noms (minuscules) de la racine d'une image ou d'un dossier."""
    if "config_info" in root:
        return ImageType.WINE_PROTON
    if "system.reg" in root:
        return ImageType.WINE_BATOCERA
    return ImageType.GAME_ONLY


def joined_runners(files: list[str]) -> list[str]:
    """Runners joints à l'image : dossiers runners/<nom> contenant un wine
    (Proton : files/bin/wine ; Wine : bin/wine), comme le lanceur."""
    names = set()
    for p in files:
        parts = p.split("/")
        if (len(parts) >= 4 and parts[0] == "runners"
                and parts[2:] in (["files", "bin", "wine"], ["bin", "wine"])):
            names.add(parts[1])
    return sorted(names, key=str.lower)


def _is_joined_proton(files: list[str], name: str) -> bool:
    return f"runners/{name}/proton" in files and f"runners/{name}/files/bin/wine" in files


def _apply_joined(info: ImageInfo, files: list[str] | None = None) -> None:
    """Runner intégré, résolu comme resolve_image_runner du lanceur : PROTON= ou
    WINE= désignant runners/<nom> (aussi wine-<nom>, casse ignorée), sinon un
    runner seul dans runners/."""
    joined = info.joined_runners
    lower = {n.lower() for n in joined}
    info.runner_joined = False
    if info.runner == RunnerKind.CUSTOM:
        return
    name = info.proton or info.wine
    if name:
        info.runner_joined = name.lower() in lower or f"wine-{name.lower()}" in lower
    elif len(joined) == 1:
        info.runner_joined = True
        if files is not None and _is_joined_proton(files, joined[0]):
            info.runner, info.proton = RunnerKind.PROTON, joined[0]
        else:
            info.runner, info.wine = RunnerKind.WINE, joined[0]


def _fakeping_candidates(files: list[str]) -> list[str]:
    """dinput8.dll hors des dossiers système : relais fakeping possible."""
    return [p for p in files
            if p.lower().endswith("/dinput8.dll")
            and not p.lower().startswith(_SYSTEM_DIRS)]


def _has_fakeping(settings: Settings, image: Path, files: list[str]) -> bool:
    for member in _fakeping_candidates(files):
        data = unsquashfs_cat(settings, image, member)
        if data and b"fakeping" in data:
            return True
    return False


# ----------------------------------------------------------------- numéro Steam

# Comme steamid.go du lanceur (steamIDSource, parseSteamID, steamIDSkip, imageSteamID)
_STEAM_SOURCES = frozenset({"steam_appid.txt", "steam_api.ini", "steam_emu.ini"})
_STEAM_ID_RE = re.compile(r"^[1-9][0-9]*$")
_STEAM_INI_RE = re.compile(rb"(?im)^[ \t]*appid[ \t]*=[ \t]*([^\s;#]*)")


def _steam_skip(rel: str) -> bool:
    """Dossiers jamais parcourus (relatifs à la racine) : runner joint, Windows d'un prefix empaqueté."""
    return rel == "runners" or rel.lower() == "drive_c/windows"


def _steam_source(rel: str) -> bool:
    parts = rel.split("/")
    if parts[-1].lower() not in _STEAM_SOURCES:
        return False
    return not any(_steam_skip("/".join(parts[:i])) for i in range(1, len(parts)))


def parse_steam_appid(name: str, data: bytes | None) -> str | None:
    """Numéro donné par le contenu d'un fichier source (nom de base `name`) ; None sinon. 480
    (Spacewar, jeu de test de Steam) ne désigne aucun jeu."""
    if not data:
        return None
    if name.lower().endswith(".ini"):
        m = _STEAM_INI_RE.search(data)
        if m is None:
            return None
        data = m.group(1)
    appid = data.decode("utf-8", errors="replace").strip()
    return appid if appid != "480" and _STEAM_ID_RE.match(appid) else None


def steam_appid_of(files: list[str], read) -> str | None:
    """Numéro Steam du jeu d'après ses fichiers (`files` : chemins relatifs à la racine, `read` : chemin
    → octets ou None), cherché partout sauf les dossiers écartés, à condition que tous les fichiers
    sources donnent le même ; None sinon."""
    found: set[str] = set()
    for rel in files:
        if _steam_source(rel):
            appid = parse_steam_appid(rel.rsplit("/", 1)[-1], read(rel))
            if appid:
                found.add(appid)
    return found.pop() if len(found) == 1 else None


def folder_steam_appid(folder: Path) -> str | None:
    """Numéro Steam d'un dossier de jeu, lu sur le disque (liens non suivis)."""
    files: list[str] = []
    for cur, dirnames, filenames in os.walk(folder, followlinks=False):
        rel = Path(cur).relative_to(folder)
        prefix = "" if rel == Path(".") else rel.as_posix() + "/"
        dirnames[:] = [d for d in dirnames if not _steam_skip(prefix + d)]
        files.extend(prefix + f for f in filenames if f.lower() in _STEAM_SOURCES)

    def read(rel: str) -> bytes | None:
        try:
            return (folder / rel).read_bytes()
        except OSError:
            return None
    return steam_appid_of(files, read)


# ----------------------------------------------------------------- clé du jeu

def base_key(info: ImageInfo) -> str:
    """Nom technique du jeu d'une entrée de la bibliothèque (nom de jeu tiré du fichier, système du
    dossier roms/<système>/ qui la contient : saves.key_system)."""
    return tech_name(game_name(info.path.name), key_system(info.path))


# Clés des jeux du dernier scan, par dossiers roms : has_image y voit une image rattachée par son
# numéro Steam (son nom technique ne le dit pas). Au pire périmée dans le sens prudent (une image
# disparue retient l'archivage jusqu'à la relecture suivante, qui précède toute échéance). Absente
# avant le premier scan (démarrage) : l'archivage attend (library_scanned).
_library_keys: dict[tuple[str, ...], set[str]] = {}
# Chemin → clé du contexte au dernier scan : image_in_use voit un jeu lancé sous la clé rattachée
# par son numéro Steam
_path_keys: dict[str, str] = {}
# Clé → nom de jeu de son image au dernier scan (nom affiché dans l'onglet Sauvegardes, nom envoyé à
# un agent d'avant la version 17 qui n'a pas encore ce jeu) : « win » d'abord
_library_names: dict[tuple[str, ...], dict[str, str]] = {}
_library_appids: dict[tuple[str, ...], dict[str, str]] = {}     # clé → numéro Steam de son image


def library_keys(settings: Settings) -> set[str]:
    return _library_keys.get(tuple(settings.roms_dirs), set())


def library_names(settings: Settings) -> dict[str, str]:
    """Clé du contexte → nom de jeu exact de son image (dernier scan) ; vide avant le premier scan."""
    return _library_names.get(tuple(settings.roms_dirs), {})


def library_appids(settings: Settings) -> dict[str, str]:
    """Clé du contexte → numéro Steam lu dans son image (dernier scan), pour les images qui en ont un."""
    return _library_appids.get(tuple(settings.roms_dirs), {})


def library_scanned(settings: Settings) -> bool:
    """Les clés de la bibliothèque sont connues pour ces dossiers roms (un scan a eu lieu)."""
    return tuple(settings.roms_dirs) in _library_keys


# ----------------------------------------------------------------- état dynamique

def _running_prefixes() -> set[str]:
    """WINEPREFIX de tous les processus, lus une seule fois par scan."""
    out: set[str] = set()
    try:
        pids = [p for p in Path("/proc").iterdir() if p.name.isdigit()]
    except OSError:
        return out
    for pid_dir in pids:
        try:
            env = (pid_dir / "environ").read_bytes()
        except OSError:
            continue
        for var in env.split(b"\0"):
            if var.startswith(b"WINEPREFIX="):
                out.add(var[len(b"WINEPREFIX="):].decode("utf-8", errors="replace"))
    return out


def _mount_points() -> list[str]:
    try:
        text = Path("/proc/mounts").read_text(errors="replace")
    except OSError:
        return []
    # 2e champ ; les espaces y sont encodés en \040
    return [ln.split()[1].replace("\\040", " ") for ln in text.splitlines() if len(ln.split()) > 1]


# Cache du lanceur, fixé au démarrage du service (main) ; lu par image_in_use
LAUNCHER_CACHE: Path = Path.home() / ".cache/wsquashfs"


def _held_lock_inodes() -> set[int]:
    """Inodes des fichiers verrouillés par flock, lus dans /proc/locks : on
    voit le verrou d'un lancement sans le prendre (le prendre, même un
    instant, ferait échouer un lancement simultané)."""
    try:
        text = Path("/proc/locks").read_text()
    except OSError:
        return set()
    out: set[int] = set()
    for line in text.splitlines():
        fields = line.split()
        # « 1: FLOCK ADVISORY WRITE <pid> <maj>:<min>:<inode> 0 EOF » ;
        # les lignes « -> » sont des attentes, pas des verrous tenus
        if len(fields) >= 6 and fields[1] == "FLOCK" and "->" not in fields[0]:
            try:
                out.add(int(fields[5].rsplit(":", 1)[1]))
            except (IndexError, ValueError):
                continue
    return out


def is_locked(cache: Path, stem: str, held: set[int]) -> bool:
    """Verrou du lanceur (cache/locks/<jeu>.lock), pris avant le moindre
    montage et tenu toute la partie. Comparé par inode seulement : sur btrfs,
    le périphérique affiché par /proc/locks n'est pas celui de stat()."""
    try:
        return (cache / "locks" / f"{stem}.lock").stat().st_ino in held
    except OSError:
        return False


def is_in_use(stem: str, prefixes: set[str], mounts: list[str], cache: Path | None = None,
              held: set[int] | None = None) -> bool:
    """Même test que le lanceur : verrou du jeu (préparation et partie), ou
    processus dont le WINEPREFIX est <cache>/wine/<jeu> (avec ou sans
    sous-dossier, ex. pfx/ de Proton), ou montage <cache>/(wine|mnt)/<jeu>
    (mode fuse-overlayfs ; ceux de l'overlay du noyau sont invisibles hors du
    namespace du lanceur, d'où le verrou). Comme le lanceur, …/wsquashfs/ est
    aussi reconnu, pour un jeu lancé avec un autre cache. Le nom exact est
    exigé : « Frogger » ≠ « Frogger 2 »."""
    roots = [r"/wsquashfs"]
    if cache is not None:
        roots += ["^" + re.escape(str(cache)), "^" + re.escape(str(cache.resolve()))]
    pat = re.compile(f"(?:{'|'.join(roots)})/(?:wine|mnt)/{re.escape(stem)}(?:/.*)?$")
    if any(pat.search(p) for p in prefixes) or any(pat.search(m) for m in mounts):
        return True
    return cache is not None and held is not None and is_locked(cache, stem, held)


def _game_names(image: Path, key: str = "") -> list[str]:
    """Noms sous lesquels le lanceur range un jeu en cours : la clé du contexte (lanceur à règle de
    nommage ; à défaut celle du dernier scan), son nom technique, et le nom exact (lanceur plus
    ancien)."""
    key = key or _path_keys.get(str(image), "")
    names = (key, tech_name(game_name(image.name), key_system(image)), image.stem)
    return list(dict.fromkeys(n for n in names if n))


def image_in_use(image: Path, key: str = "") -> bool:
    """Test « jeu en cours » à l'instant (avant une reconstruction, avant
    l'échange final) ; le scan, lui, lit /proc une fois pour toutes. `key` : clé du contexte
    (ImageInfo.save_key), sinon celle du dernier scan."""
    prefixes, mounts, held = _running_prefixes(), _mount_points(), _held_lock_inodes()
    return any(is_in_use(n, prefixes, mounts, LAUNCHER_CACHE, held) for n in _game_names(image, key))


def _tree_size(root: Path) -> int:
    """Octets des fichiers ordinaires sous `root`, liens non suivis : un seul stat par fichier
    (le type vient de readdir)."""
    total, pending = 0, [str(root)]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def saves_layer(settings: Settings, image: Path) -> Path:
    """Couche haute de l'overlay du jeu, comme le lanceur : saves/<jeu>/game pour une
    image qui ne contient que le jeu, saves/<jeu>/pfx (le prefix) pour une image qui en
    contient un."""
    saves = settings.saves_dir / saves_name(settings, image)
    return saves / "game" if (saves / "game").is_dir() else saves / "pfx"


# Périmètre des sauvegardes, comme le lanceur (savesync : CollectSaveFiles, saveProfileDirs,
# isCacheDirName, IsSystemProfile, SharedProfile) : sous pfx/drive_c/users, les profils hors comptes
# système, plus Public (des émulateurs Steam y sauvent : Public/Documents/Steam/RUNE/<appid>),
# seulement ces sous-dossiers, sans les caches. Le reste du dossier (prefix Proton, Temp,
# caches de shaders, DLL d'OptiScaler dans game/) n'est pas une sauvegarde.
SAVE_PROFILE_DIRS = ("Documents", "Saved Games", "AppData/Roaming", "AppData/LocalLow", "AppData/Local",
                     "My Documents", "Application Data", "Local Settings/Application Data")
SYSTEM_PROFILES = frozenset({"All Users", "Default User", "LocalService", "NetworkService"})
CACHE_DIRS = frozenset({"Temp", "NVIDIA", "D3DSCache", "DXCache", "INetCache", "CrashDumps"})


def _is_cache_dir(name: str) -> bool:
    return name in CACHE_DIRS or "shadercache" in name.lower()


def save_files_size(users: Path) -> int:
    """Octets des fichiers de sauvegarde sous `users` (drive_c/users), périmètre du lanceur ;
    liens jamais suivis, fichiers « .wh. » de l'overlay ignorés. Dossier absent : 0."""
    return save_files_stat(users)[0]


def save_files_stat(users: Path) -> tuple[int, int]:
    """(octets, date du fichier de sauvegarde le plus récent en secondes) : voir save_files_size."""
    try:
        profiles = sorted(e.name for e in os.scandir(users)
                          if e.is_dir(follow_symlinks=False) and e.name not in SYSTEM_PROFILES)
    except OSError:
        return 0, 0
    total = newest = 0
    for profile in profiles:
        for sub in SAVE_PROFILE_DIRS:
            pending = [os.path.join(users, profile, sub)]
            while pending:
                try:
                    with os.scandir(pending.pop()) as entries:
                        for entry in entries:
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    if not _is_cache_dir(entry.name):
                                        pending.append(entry.path)
                                elif entry.is_file(follow_symlinks=False) and not entry.name.startswith(".wh."):
                                    st = entry.stat(follow_symlinks=False)
                                    total += st.st_size
                                    newest = max(newest, int(st.st_mtime))
                            except OSError:
                                continue
                except OSError:
                    continue
    return total, newest


def _saves_size_uncached(settings: Settings, stem: str) -> tuple[bool, int, int, int]:
    """(dossier présent, sauvegardes seules, dossier entier : prefix Proton compris, date de la
    sauvegarde la plus récente)."""
    d = settings.saves_dir / stem
    if not d.is_dir():
        return False, 0, 0, 0
    size, newest = save_files_stat(d / "pfx" / "drive_c" / "users")
    return True, size, _tree_size(d), newest


# Taille des sauvegardes par jeu : parcourir saves/<jeu> (prefix Proton, des milliers de
# fichiers) à chaque scan coûtait l'essentiel du scan (12 s sur 193 jeux, partage Unraid).
# Recalculée seulement si le jeu vient de se terminer (« en cours » au scan précédent), sur
# Actualiser (force), après forget_saves (réinitialisation), ou au-delà de SAVES_TTL (une
# synchro venue d'un autre client écrit sans que le manager le voie).
SAVES_TTL = 600
_saves_cache: dict[tuple[str, str], tuple[float, bool, int, int, int]] = {}
_saves_in_use: set[tuple[str, str]] = set()
_saves_lock = threading.Lock()


def _saves_size(settings: Settings, stem: str, in_use: bool = False,
                force: bool = False) -> tuple[bool, int, int, int]:
    key = (str(settings.saves_dir), stem)
    now = time.monotonic()
    with _saves_lock:
        cached = _saves_cache.get(key)
        just_ended = key in _saves_in_use and not in_use
        if in_use:
            _saves_in_use.add(key)
        else:
            _saves_in_use.discard(key)
    if cached is not None and not force and not just_ended and now - cached[0] < SAVES_TTL:
        return cached[1], cached[2], cached[3], cached[4]
    present, size, prefix, newest = _saves_size_uncached(settings, stem)
    with _saves_lock:
        _saves_cache[key] = (now, present, size, prefix, newest)
    return present, size, prefix, newest


def forget_saves(stem: str | None = None) -> None:
    """Oublie la taille mise en cache des sauvegardes d'un jeu (toutes si None)."""
    with _saves_lock:
        for key in [k for k in _saves_cache if stem is None or k[1] == stem]:
            del _saves_cache[key]


def local_saves_name(settings: Settings, info: ImageInfo) -> str:
    """Dossier des sauvegardes locales (saves_dir) d'un jeu : sa clé, sinon son nom exact (pas encore
    migré par le lanceur), sinon la clé."""
    return _saves_folder(settings, info.path, info.save_key or base_key(info))


def saves_name(settings: Settings, image: Path) -> str:
    """Comme local_saves_name, pour un chemin d'image seul (tâches) : clé du dernier scan, sinon
    celle que donne son nom."""
    return _saves_folder(settings, image, _path_keys.get(str(image))
                         or tech_name(game_name(image.name), key_system(image)))


def _saves_folder(settings: Settings, image: Path, key: str) -> str:
    if (settings.saves_dir / key).is_dir() or not (settings.saves_dir / image.stem).is_dir():
        return key
    return image.stem


def _old_size(image: Path) -> int:
    """Taille de l'ancienne version (<image>.old), 0 sans : un simple stat, sans relire l'image."""
    try:
        return image.with_name(image.name + ".old").stat().st_size
    except OSError:
        return 0


def _apply_dynamic(settings: Settings, info: ImageInfo, prefixes: set[str],
                   mounts: list[str], held: set[int] | None = None,
                   force: bool = False) -> ImageInfo:
    """État qui change sans que l'image change : recalculé à chaque scan (la taille des
    sauvegardes, coûteuse, est mise en cache : voir _saves_size)."""
    from .sqedit import can_undo
    image = info.path
    in_use = any(is_in_use(n, prefixes, mounts, settings.launcher_cache, held)
                 for n in _game_names(image, info.save_key))
    info.saves_present, info.saves_size, info.prefix_size, info.saves_newest = _saves_size(
        settings, local_saves_name(settings, info), in_use, force)
    if info.kind == "folder":           # pas d'image : ni ancienne version ni clé à côté
        info.has_old, info.old_size, info.can_undo = False, 0, False
    else:
        info.has_old = image.with_name(image.name + ".old").exists()
        info.can_undo = can_undo(image)
        info.old_size = _old_size(image) if info.has_old else 0
        info.extras = [e for e in info.extras if e != ".keys"]
        if neighbor_file(image, ".keys") is not None:    # fichier À CÔTÉ de l'image (règle des voisins)
            info.extras.insert(0, ".keys")
    # Surcharge <jeu>.wsquashfs.autorun : valeurs effectives (comme le lanceur)
    override = read_override(image)
    info.override = sorted({k for k, _, _ in override.items()}) if override else []
    info.override_note = neighbor_note(image, ".autorun")
    if override is not None:
        base = _read_autorun_from_image(settings, image)
        _autorun_fields(info, merge_override(Autorun.parse(base) if base else None, override))
        _apply_joined(info, list_files(settings, image) if len(info.joined_runners) == 1 else None)
    if in_use:
        info.state = ImageState.IN_USE
    elif info.has_old:
        info.state = ImageState.HAS_OLD
    else:
        info.state = ImageState.OK
    return info


# ----------------------------------------------------------------- dossiers de jeu

# Dossiers de travail (empaquetage) : `.pc` = jeu Windows en dossier, lancé directement
# (mode Batocera) ; `.wine` = prefix intégré, reste dans la vue Dossiers.
FOLDER_SUFFIXES = (".pc", ".wine")
GAME_FOLDER_SUFFIX = ".pc"


def folder_stem(name: str) -> str:
    """« Jeu.pc » / « Jeu.wine » → « Jeu » (nom de l'image et des sauvegardes)."""
    for suffix in FOLDER_SUFFIXES:
        if name.lower().endswith(suffix) and len(name) > len(suffix):
            return name[:-len(suffix)]
    return name


def folder_id(folder: Path, system: str | None) -> str:
    return f"{system}/{folder.name}" if system else folder.name


def find_game_folders(roms_dirs: list[str]) -> list[tuple[Path, str | None]]:
    """Dossiers `*.pc` et `*.wine` directement dans roms/<système>/ (ou dans roms/ lui-même
    quand c'est un dossier de système) : [(chemin, système)]. Sans descendre plus bas, comme
    la déduction du système des images."""
    out: list[tuple[Path, str | None]] = []
    seen: set[Path] = set()
    for d in roms_dirs:
        root = Path(d).expanduser()
        if not root.is_dir():
            continue
        is_system_dir = root.resolve().parent.name == "roms"
        parents = [(root, root.resolve().name if is_system_dir else None)]
        if not is_system_dir:
            parents += [(p, p.name) for p in sorted(root.iterdir())
                        if p.is_dir() and not p.name.startswith(".")
                        and not p.name.lower().endswith(FOLDER_SUFFIXES)]
        for parent, system in parents:
            try:
                entries = sorted(parent.iterdir())
            except OSError:
                continue
            for entry in entries:
                if (not entry.is_dir() or entry.is_symlink()
                        or not entry.name.lower().endswith(FOLDER_SUFFIXES)
                        or entry.resolve() in seen):
                    continue
                seen.add(entry.resolve())
                out.append((entry, system))
    return out


def folder_autorun_path(folder: Path) -> Path | None:
    """`autorun.cmd` à la racine du dossier (casse ignorée), None s'il n'y en a pas."""
    direct = folder / "autorun.cmd"
    if direct.is_file():
        return direct
    try:
        for entry in folder.iterdir():
            if entry.name.lower() == "autorun.cmd" and entry.is_file():
                return entry
    except OSError:
        pass
    return None


def _folder_signature(folder: Path) -> list[float]:
    """Ce qui change quand le contenu de la racine ou l'autorun change. Un changement plus
    profond n'est vu qu'au rafraîchissement (force) : la taille est recomptée alors."""
    st = folder.stat()
    auto = folder_autorun_path(folder)
    if auto is None:
        return [st.st_mtime, -1, 0.0]
    a = auto.stat()
    return [st.st_mtime, a.st_size, a.st_mtime]


def scan_folder(settings: Settings, folder: Path, system: str | None) -> ImageInfo:
    """Dossier de jeu `*.pc` : taille, type (racine) et champs de l'autorun, sans image.
    Les dépendances joint-runner et fakeping ne sont pas calculées (elles exigent l'arborescence
    complète, lue seulement pour une image)."""
    st = folder.stat()
    info = ImageInfo(
        id=folder_id(folder, system),
        kind="folder",
        path=folder,
        name=folder_stem(folder.name),
        system=system,
        size=_tree_size(folder),
        mtime=st.st_mtime,
        type=_type_of_root({e.name.lower() for e in _safe_entries(folder)}),
    )
    autorun_text = _read_autorun_from_image(settings, folder)
    if autorun_text:
        _autorun_fields(info, Autorun.parse(autorun_text))
    info.steam_appid = folder_steam_appid(folder)
    return info


def _safe_entries(folder: Path) -> list[Path]:
    try:
        return list(folder.iterdir())
    except OSError:
        return []


# ----------------------------------------------------------------- scan

def _autorun_fields(info: ImageInfo, a: Autorun) -> None:
    """Champs de la bibliothèque tirés de l'autorun (celui de l'image, ou
    l'autorun effectif quand une surcharge existe)."""
    version = a.get("GAME_VERSION")
    info.version = unquote(version.strip()) if version else None
    info.wine = a.get("WINE")
    info.proton = a.get("PROTON")
    info.runner_path = a.get("RUNNER")
    info.runner = RunnerKind.DEFAULT
    if a.get("RUNNER"):
        info.runner = RunnerKind.CUSTOM
    elif info.proton:
        info.runner = RunnerKind.PROTON
    elif info.wine:
        info.runner = RunnerKind.WINE
    info.cmd = a.get("CMD")
    info.dir = a.get("DIR")
    attach = a.get("ATTACH")
    info.attach = attach.strip() or None if attach is not None else None
    hidraw = a.get("HIDRAW")
    # 1 : pont USB ; bt : hidraw direct (wsquashfs-launcher, 02/10)
    info.hidraw = (hidraw.strip().lower() in ("1", "bt")) if hidraw is not None else None
    # DXVK/VKD3D actifs par défaut dans le lanceur : seul "0" les coupe
    info.dxvk = (a.get("DXVK") or "1").strip() != "0"
    info.vkd3d = (a.get("VKD3D") or "1").strip() != "0"
    info.xinput = info.hidraw is not True


def read_override(image: Path) -> Autorun | None:
    try:
        data = override_path(image).read_bytes()
    except OSError:
        return None
    return Autorun.parse(decode_autorun(data)[0])


def scan_image(settings: Settings, image: Path, system: str | None) -> ImageInfo:
    """Contenu de l'image (mis en cache) ; l'état dynamique est ajouté par
    scan_all."""
    stat = image.stat()
    autorun_text = _read_autorun_from_image(settings, image)
    files = list_files(settings, image)
    a = Autorun.parse(autorun_text) if autorun_text else None

    info = ImageInfo(
        id=image_id(image, system),
        path=image,
        name=image.stem,
        system=system,
        size=stat.st_size,
        mtime=stat.st_mtime,
        type=detect_type(files),
    )
    if a:
        _autorun_fields(info, a)
    info.joined_runners = joined_runners(files)
    _apply_joined(info, files)
    if _has_fakeping(settings, image, files):
        info.extras.append("fakeping")
    info.steam_appid = steam_appid_of(files, lambda member: unsquashfs_cat(settings, image, member))
    return info


def scan_all(settings: Settings, force: bool = False) -> list[ImageInfo]:
    cache_file = _CACHE_DIR / "scan_cache.json"
    cache: dict = {}
    if not force and cache_file.exists():
        try:
            cache = json.loads(cache_file.read_text())
        except (json.JSONDecodeError, OSError):
            cache = {}
    if cache.get("version") != _CACHE_VERSION:
        cache = {}
    entries = cache.get("images", {})
    folder_entries = cache.get("folders", {})

    prefixes, mounts, held = _running_prefixes(), _mount_points(), _held_lock_inodes()
    identities = context_identities(settings)

    def with_key(info: ImageInfo) -> ImageInfo:
        """Contexte du jeu (spec règle de nommage §4) : recalculé à chaque scan (la réserve change
        sans que l'image change)."""
        info.save_key = context_key(base_key(info), info.steam_appid, identities)
        return info

    results: list[ImageInfo] = []
    new_entries: dict[str, dict] = {}
    new_folders: dict[str, dict] = {}
    for folder, system in find_game_folders(settings.roms_dirs):
        if not folder.name.lower().endswith(GAME_FOLDER_SUFFIX):
            continue                    # `.wine` : atelier d'empaquetage, pas un jeu
        key = str(folder)
        try:
            sig = _folder_signature(folder)
        except OSError:
            continue
        entry = folder_entries.get(key)
        if entry and not force and entry.get("sig") == sig:
            info = ImageInfo.model_validate(entry["info"])
            info.system, info.id = system, folder_id(folder, system)
        else:
            info = scan_folder(settings, folder, system)
        new_folders[key] = {"sig": sig, "info": info.model_dump(mode="json")}
        results.append(_apply_dynamic(settings, with_key(info), prefixes, mounts, held, force))
    for image, system in _find_images(settings.roms_dirs, settings.scan_max_depth):
        key = str(image)
        try:
            stat = image.stat()
        except OSError:
            continue
        entry = entries.get(key)
        if entry and entry.get("size") == stat.st_size and entry.get("mtime") == stat.st_mtime:
            info = ImageInfo.model_validate(entry["info"])
            # Le système dépend du dossier choisi, pas du contenu de l'image
            info.system, info.id = system, image_id(image, system)
        else:
            info = scan_image(settings, image, system)
        new_entries[key] = {
            "size": info.size,
            "mtime": info.mtime,
            "info": info.model_dump(mode="json"),
        }
        results.append(_apply_dynamic(settings, with_key(info), prefixes, mounts, held, force))

    write_atomic(cache_file, json.dumps({"version": _CACHE_VERSION, "images": new_entries,
                                         "folders": new_folders}, indent=1), durable=False)
    _library_keys[tuple(settings.roms_dirs)] = {info.save_key for info in results}
    names: dict[str, str] = {}
    for info in sorted(results, key=lambda i: i.system != "win"):      # « win » d'abord
        names.setdefault(info.save_key, game_name(info.path.name))
    _library_names[tuple(settings.roms_dirs)] = names
    _library_appids[tuple(settings.roms_dirs)] = {i.save_key: i.steam_appid for i in results if i.steam_appid}
    _path_keys.update({str(info.path): info.save_key for info in results})
    return results
