"""Opérations sur les images exécutées par la file de tâches.

Une édition d'autorun est décrite par ses paramètres, persistés avec la
tâche :

- ``{"text": …, "encoding": …, "base_sha": …}`` : contenu complet (fiche
  d'une image). `base_sha` est l'empreinte de l'autorun au moment de
  l'ouverture de l'éditeur : s'il a changé entre-temps, la tâche échoue au
  lieu d'écraser la modification ;
- ``{"ops": [...]}`` : opérations (action en masse), appliquées à l'autorun
  tel qu'il est AU MOMENT de l'exécution.

Le même calcul (`plan_autorun`, `plan_files`) sert à l'aperçu et à l'exécution.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings, work_area
from ..models import Task
from . import scan
from .analyze import scan_folder
from .autorun import (
    Autorun,
    apply_ops,
    decode_autorun,
    exe_from_cmd,
    merge_override,
    normalize_path,
    override_from,
    override_path,
)
from .durable import fsync_dir, publish_new, write_atomic
from .errors import ManagerError
from .jobs import Job
from .links import classify, folder_links, image_links, relink_options
from .rebuild import Changes, rebuild
from .registry import prefix_reg, set_value
from .scan import folder_stem  # réexporté : les appelants l'importent d'ici
from .sqedit import restored_on_error
from .squashfs import (
    USER_XATTRS,
    file_sizes,
    priority_prefix,
    run_progress,
    safe_rel,
    tree_entries,
    verify,
)


def autorun_sha(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


@dataclass
class AutorunPlan:
    before: bytes | None      # None : pas d'autorun dans l'image
    after: bytes
    after_text: str
    encoding: str
    issues: list[dict]

    @property
    def changed(self) -> bool:
        return self.before != self.after


def plan_autorun(settings: Settings, image: Path, name: str, system: str | None,
                 params: dict, validate: bool = True) -> AutorunPlan:
    before = scan.read_autorun_bytes(settings, image)
    if before is not None:
        current_text, encoding = decode_autorun(before)
        current = Autorun.parse(current_text)
    else:
        current, encoding = None, "utf-8"
    override = scan.read_override(image) if "ops" in params else None
    if override is not None:
        # Les opérations partent de l'autorun effectif (image + surcharge),
        # celui que le lanceur applique ; la surcharge est ensuite inscrite
        current = merge_override(current, override)

    if "text" in params:
        base = params.get("base_sha")
        if base is not None and base != autorun_sha(before):
            raise ManagerError("l'autorun de l'image a changé depuis l'ouverture de "
                               "l'éditeur : rouvrir la fiche")
        encoding = params.get("encoding") or encoding
        new = Autorun.parse(params["text"])
        after_text = params["text"]
    else:
        new = apply_ops(current, params["ops"], name, system)
        after_text = new.render()
    if not new.lines:
        raise ManagerError("l'autorun obtenu est vide")
    try:
        after = after_text.encode(encoding)
    except UnicodeEncodeError as exc:
        char = exc.object[exc.start]
        raise ManagerError(f"caractère impossible à écrire en {encoding} : {char!r}") from exc
    issues = new.validate(set(scan.list_files(settings, image))) if validate else []
    return AutorunPlan(before=before, after=after, after_text=after_text, encoding=encoding,
                       issues=issues)


def run_autorun(settings: Settings, task: Task, job: Job) -> str:
    """Gestionnaire de la tâche « autorun »."""
    image, system = task_image(task)
    plan = plan_autorun(settings, image, image.stem, system, task.params, validate=False)
    if not plan.changed:
        message = "Autorun déjà à jour : image non reconstruite"
    else:
        result = rebuild(settings, image, Changes(write={"autorun.cmd": plan.after}), job,
                         in_use=scan.image_in_use)
        message = (f"Terminé en {result.duration:.0f} s (mode {result.mode_label}) : "
                   f"{result.size_before / 1e6:.0f} → {result.size_after / 1e6:.0f} Mo, "
                   f"{result.kept}")
    # Surcharge inscrite dans l'image : elle n'a plus lieu d'être
    if task.params.get("drop_override"):
        override_path(image).unlink(missing_ok=True)
        message += " ; surcharge supprimée (inscrite dans l'image)"
    return message


# ------------------------------------------------------------------ surcharge

def image_autorun(settings: Settings, image: Path) -> tuple[Autorun | None, bytes | None, str]:
    """(autorun de l'image, octets bruts, encodage)."""
    data = scan.read_autorun_bytes(settings, image)
    if data is None:
        return None, None, "utf-8"
    text, encoding = decode_autorun(data)
    return Autorun.parse(text), data, encoding


def effective_autorun(settings: Settings, image: Path) -> Autorun | None:
    """Autorun tel que le lanceur l'applique : image + surcharge."""
    base, _, _ = image_autorun(settings, image)
    override = scan.read_override(image)
    return merge_override(base, override) if override is not None else base


def write_override(settings: Settings, image: Path, wanted: Autorun) -> list[str]:
    """Écrit la surcharge minimale qui donne `wanted` (différence avec
    l'autorun de l'image), ou la supprime s'il n'y a plus de différence.
    Retourne les clés surchargées."""
    base, _, _ = image_autorun(settings, image)
    over = override_from(base, wanted)
    target = override_path(image)
    if not over.lines:
        target.unlink(missing_ok=True)
        return []
    write_atomic(target, over.encode("utf-8"), mode=0o644)
    return [line.split("=", 1)[0] for line in over.lines]


def write_folder_autorun(folder: Path, wanted: Autorun, encoding: str, base_sha: str | None,
                         drop_override: bool = False) -> tuple[bool, str]:
    """Écrit `autorun.cmd` dans un dossier de jeu (`*.pc`) ou de travail (`*.wine`) :
    (écrit, empreinte du contenu). Refusé sans CMD, ou si le fichier n'est plus celui de
    `base_sha` (None : il n'y en avait pas). `drop_override` : `wanted` contient déjà la
    surcharge posée à côté du dossier, supprimée une fois l'autorun écrit."""
    if not wanted.get("CMD"):
        raise ManagerError("autorun sans CMD")
    try:
        data = wanted.encode(encoding)
    except UnicodeEncodeError:
        data = wanted.encode("utf-8")
    current = scan.folder_autorun_path(folder)
    try:
        old = current.read_bytes() if current else None
        if autorun_sha(old) != base_sha:
            raise ManagerError("autorun.cmd modifié entre-temps : recharger le dossier")
        if old != data:
            mode = current.stat().st_mode & 0o777 if current else 0o644
            write_atomic(current or folder / "autorun.cmd", data, mode=mode)
        if drop_override:
            override_path(folder).unlink(missing_ok=True)
    except OSError as exc:
        raise ManagerError(f"écriture impossible : {exc}") from exc
    return old != data, hashlib.sha256(data).hexdigest()


def commit_params(settings: Settings, image: Path) -> dict | None:
    """Paramètres d'une tâche « autorun » qui inscrit la surcharge dans
    l'image puis la supprime ; None s'il n'y a pas de surcharge."""
    override = scan.read_override(image)
    if override is None:
        return None
    base, data, encoding = image_autorun(settings, image)
    merged = merge_override(base, override)
    return {"text": merged.render(), "encoding": encoding, "base_sha": autorun_sha(data),
            "drop_override": True}


# ------------------------------------------------------------------ fichiers et registre

def resolve_exe(files: list[str], autorun: Autorun | None) -> str | None:
    """Chemin réel (casse de l'image) de l'exécutable de CMD, résolu comme le
    lanceur : depuis la racine, puis depuis DIR. None si introuvable."""
    if autorun is None or not autorun.get("CMD"):
        return None
    by_lower = {f.lower(): f for f in files}
    exe = exe_from_cmd(autorun.get("CMD") or "")
    d = normalize_path(autorun.get("DIR") or "")
    for candidate in (normalize_path(exe), normalize_path(f"{d}/{exe}")):
        if candidate in by_lower:
            return by_lower[candidate]
    return None


_COMPARE_LIMIT = 64 * 2**20     # au-delà, le fichier est recopié sans comparaison


def _same_content(settings: Settings, image: Path, member: str, source: Path) -> bool:
    """Fichier de l'image identique à la source : une opération rejouée ne
    reconstruit pas l'image pour rien."""
    if source.stat().st_size > _COMPARE_LIMIT:
        return False
    return scan.unsquashfs_cat(settings, image, member) == source.read_bytes()


def _image_case(path: str, by_lower: dict[str, str]) -> str:
    """Windows ignore la casse : chaque composant déjà présent dans l'image
    garde la casse de l'image (pas de second dossier « Game » à côté de « game »)."""
    parts = path.split("/")
    for i in range(len(parts), 0, -1):
        found = by_lower.get("/".join(parts[:i]).lower())
        if found:
            return "/".join([found, *parts[i:]])
    return path


def _fill(text: str, variables: dict[str, str | None], what: str) -> str:
    for var, value in variables.items():
        token = "{" + var + "}"
        if token in text:
            if value is None:
                raise ManagerError(f"{what} : {token} inconnu (exécutable de CMD introuvable "
                                   "dans l'image)")
            text = text.replace(token, value)
    return text


@dataclass
class FilesPlan:
    changes: Changes
    actions: list[dict]               # {"action": add|replace|delete|reg, "path", "detail"}
    warnings: list[str]
    saves_writes: dict[Path, bytes]   # fichiers de la couche de sauvegardes à réécrire

    @property
    def changed(self) -> bool:
        return not self.changes.is_empty() or bool(self.saves_writes)


def plan_files(settings: Settings, image: Path, name: str, system: str | None,
               params: dict) -> FilesPlan:
    """params : {"copy": [{"dest", "source"}], "delete": [chemins],
    "reg": [{"file", "key", "name", "value"}]}. Variables : {exe_dir},
    {exe_name} (exécutable de CMD), {name}, {system}.

    Une valeur de registre est aussi posée dans la couche de sauvegardes
    (saves/<jeu>/…) si le fichier y existe : Wine le réécrit à chaque partie,
    et cette copie masque celle de l'image."""
    files = scan.list_files(settings, image)
    if not files:
        raise ManagerError("arborescence de l'image illisible")
    by_lower = {f.lower(): f for f in files}
    data = scan.read_autorun_bytes(settings, image)
    autorun = Autorun.parse(decode_autorun(data)[0]) if data is not None else None
    exe = resolve_exe(files, autorun)
    variables = {"exe_dir": exe.rpartition("/")[0] if exe else None,
                 "exe_name": exe.rpartition("/")[2] if exe else None,
                 "name": name, "system": system or ""}
    saves_root = scan.saves_layer(settings, image)
    changes, actions, warnings = Changes(), [], []
    saves_writes: dict[Path, bytes] = {}

    for item in params.get("copy", []):
        source = Path(item["source"])
        if not source.is_file():
            raise ManagerError(f"fichier source introuvable : {source}")
        dest = _image_case(safe_rel(_fill(item["dest"], variables, "destination")), by_lower)
        existing = by_lower.get(dest.lower())
        if existing and any(f.startswith(existing + "/") for f in files):
            raise ManagerError(f"{dest} est un dossier dans l'image")
        if existing and _same_content(settings, image, existing, source):
            actions.append({"action": "same", "path": dest, "detail": "déjà identique"})
            continue
        changes.copy[dest] = source
        actions.append({"action": "replace" if existing else "add", "path": dest,
                        "detail": f"{source} ({source.stat().st_size} o)"})
        if (saves_root / dest).exists():
            warnings.append(f"{dest} existe dans les sauvegardes et masquera le nouveau fichier")

    for raw in params.get("delete", []):
        path = safe_rel(_fill(raw, variables, "suppression"))
        existing = by_lower.get(path.lower())
        if existing is None:
            warnings.append(f"{path} absent de l'image : rien à supprimer")
            continue
        changes.delete.append(existing)
        actions.append({"action": "delete", "path": existing, "detail": ""})

    for item in params.get("reg", []):
        reg_file = prefix_reg(files, item.get("file", "user.reg"))
        if reg_file is None:
            raise ManagerError("pas de prefix Wine dans l'image (jeu seul) : registre "
                               "impossible à modifier")
        key = _fill(item["key"], variables, "clé de registre")
        before = changes.write.get(reg_file)
        if before is None:
            before = scan.unsquashfs_cat(settings, image, reg_file)
            if before is None:
                raise ManagerError(f"{reg_file} illisible")
        text = before.decode("latin-1")
        after = set_value(text, key, item["name"], item["value"]).encode("latin-1")
        detail = f'[{key}] "{item["name"]}"="{item["value"]}"'
        if after != before:
            changes.write[reg_file] = after
            actions.append({"action": "reg", "path": reg_file, "detail": detail})
        saved = saves_root / reg_file
        if saved.is_file():
            current = saves_writes.get(saved) or saved.read_bytes()
            updated = set_value(current.decode("latin-1"), key, item["name"],
                                item["value"]).encode("latin-1")
            if updated != current:
                saves_writes[saved] = updated
                actions.append({"action": "reg", "path": f"sauvegardes/{reg_file}",
                                "detail": detail})
    return FilesPlan(changes=changes, actions=actions, warnings=warnings,
                     saves_writes=saves_writes)


def _write_saves(writes: dict[Path, bytes]) -> None:
    for path, data in writes.items():
        write_atomic(path, data, mode=stat.S_IMODE(path.stat().st_mode))


def run_files(settings: Settings, task: Task, job: Job) -> str:
    """Gestionnaire de la tâche « files »."""
    image, system = task_image(task)
    plan = plan_files(settings, image, image.stem, system, task.params)
    for warning in plan.warnings:
        job.log(f"Attention : {warning}")
    if not plan.changed:
        return "Déjà à jour : image non reconstruite"
    message = "Image inchangée"
    if not plan.changes.is_empty():
        result = rebuild(settings, image, plan.changes, job, in_use=scan.image_in_use)
        message = (f"Terminé en {result.duration:.0f} s (mode {result.mode_label}), "
                   f"{result.kept}")
    elif scan.image_in_use(image):
        raise ManagerError("jeu en cours d'utilisation")
    if plan.saves_writes:
        _write_saves(plan.saves_writes)
        scan.forget_saves(scan.saves_name(settings, image))
        message += f" ; registre des sauvegardes mis à jour ({len(plan.saves_writes)} fichier(s))"
    return message


def task_image(task: Task) -> tuple[Path, str | None]:
    if not task.image_path:
        raise ManagerError("tâche sans image")
    system = task.image.split("/", 1)[0] if task.image and "/" in task.image else None
    return Path(task.image_path), system


# ------------------------------------------------------------------ vérification

def run_verify(settings: Settings, task: Task, job: Job) -> str:
    """SPEC § 2.4 : table de l'image lisible, autorun lisible et cohérent."""
    image, _ = task_image(task)
    job.progress("table", 0.1)
    if not scan.unsquashfs_ok(settings, image):
        raise ManagerError("table de l'image illisible (unsquashfs -s)")
    job.progress("arborescence", 0.4)
    files = scan.list_files_uncached(settings, image)
    if files is None:
        raise ManagerError("arborescence illisible (unsquashfs -l)")
    job.log(f"{len(files)} entrées")
    job.progress("autorun", 0.8)
    data = scan.read_autorun_bytes(settings, image)
    if data is None:
        return "Image lisible, mais sans autorun.cmd"
    issues = Autorun.parse(decode_autorun(data)[0]).validate(set(files))
    job.progress("liens", 0.9)
    issues += classify(image_links(image, settings.unsquashfs), files).issues(image=True)
    for issue in issues:
        job.log(f"{'Erreur' if issue['level'] == 'error' else 'Attention'} : {issue['message']}")
    return f"Image intègre ; autorun : {len(issues)} remarque(s)" if issues else \
        "Image intègre, autorun cohérent"


# ------------------------------------------------------------------ illustration

COVER_DIR = ".wsquashfs"


def run_cover(settings: Settings, task: Task, job: Job) -> str:
    """Ajoute l'illustration (.wsquashfs/cover : jaquette d'EmulationStation,
    sinon icône de l'exécutable) à une image qui n'en a pas, SANS la
    reconstruire : mksquashfs en mode ajout écrit le fichier à la suite et ne
    réécrit que les tables (instantané, contenu et attributs existants
    intacts). L'image est modifiée en place, sans .old : jamais pendant une
    partie (vérifié juste avant) ; un échec, même à la vérification, la remet
    à l'octet près (sqedit.restored_on_error)."""
    from .artwork import artwork
    from .rebuild import COVER

    replace = bool(task.params.get("replace"))
    choice = task.params.get("choice")          # clé d'un candidat de l'aperçu (art_choice)
    image, _ = task_image(task)
    job.progress("arborescence", 0.01)
    files = scan.list_files_uncached(settings, image)
    if files is None:
        raise ManagerError("arborescence illisible (unsquashfs -l)")
    present = COVER in files
    if present and not replace:
        return "Illustration déjà présente : rien à faire"
    if COVER_DIR in files and not replace:
        # mksquashfs renommerait le nouveau dossier (.wsquashfs_1) : passer
        # par une reconstruction, qui la dépose (add_cover)
        raise ManagerError(f"{COVER_DIR}/ existe sans illustration : reconstruire l'image")
    if choice:
        # Candidat choisi dans l'aperçu : exactement celui-là, sans repli sur une autre source
        from .art_choice import CandidatError, Cible, candidat_fichier
        try:
            art = candidat_fichier(settings, Cible(task.image or "", image), str(choice), "full")
        except CandidatError as exc:
            raise ManagerError(f"illustration choisie indisponible ({exc}) : "
                               "aucune autre source n'est utilisée") from exc
    else:
        data = scan.read_autorun_bytes(settings, image)
        a = Autorun.parse(decode_autorun(data)[0]) if data is not None else None
        found = artwork(settings, image, a.get("CMD") if a else None, a.get("DIR") if a else None,
                        cle=task.image or None)
        if found is None:
            return ("Aucune illustration trouvée (ni jaquette d'EmulationStation ni icône "
                    "d'exécutable)")
        art = found
    job.log(f"Illustration : {art.path.name} (source : {art.kind}"
            f"{', choisie' if choice else ''})")
    if replace and (present or COVER_DIR in files):
        return _replace_cover(settings, image, art, present, job, choisie=bool(choice))
    if scan.image_in_use(image):
        raise ManagerError("jeu en cours d'utilisation")
    cover = art.path.read_bytes()
    with restored_on_error(image):
        with work_area(settings, image, "cover-") as tmp:
            folder = tmp / "src" / COVER_DIR
            folder.mkdir(parents=True)
            (folder / "cover").write_bytes(cover)
            for p in (tmp / "src", folder):
                p.chmod(0o755)
            (folder / "cover").chmod(0o644)
            job.check()
            run_progress([*priority_prefix(settings), settings.mksquashfs, str(tmp / "src"), str(image),
                          "-force-uid", str(os.getuid()), "-force-gid", str(os.getgid()),
                          *USER_XATTRS, "-percentage"],
                         job, "ajout", 0.2, 0.9)
        job.progress("vérification", 0.92)
        after = scan.list_files_uncached(settings, image)
        if after is None or set(after) != set(files) | {COVER_DIR, COVER}:
            raise ManagerError("vérification : arborescence inattendue après l'ajout")
        verify_out = subprocess.run([settings.unsquashfs, "-cat", str(image), COVER],
                                    capture_output=True, timeout=60, check=False).stdout
        if verify_out != cover:
            raise ManagerError("vérification : illustration relue différente")
        job.check()
    return f"Illustration ajoutée ({'jaquette' if art.kind == 'es' else 'icône'}, {len(cover) // 1024} Kio)"


_SOURCE_LABEL = {"sgdb": "icône SteamGridDB", "es": "jaquette EmulationStation",
                 "icon": "icône de l'exécutable"}


def _replace_cover(settings: Settings, image: Path, art, present: bool, job: Job,
                   choisie: bool = False) -> str:
    """Remplace l'illustration par `rebuild` : édition en place, ou reconstruction ciblée si
    elle est refusée (mksquashfs en ajout ne peut pas remplacer un fichier ; l'original reste
    alors en .old). Rien si l'illustration intégrée est déjà identique octet pour octet."""
    from .rebuild import COVER, Changes, rebuild

    cover = art.path.read_bytes()
    current = scan.unsquashfs_cat(settings, image, COVER) if present else None
    if current == cover:
        if not choisie and art.kind != "sgdb" and not settings.sgdb_api_key:
            # Sans clé, la source est la jaquette ES ou l'icône : souvent celle déjà intégrée
            return ("Illustration déjà à jour : rien à faire (SteamGridDB n'est pas configuré : "
                    "ajouter la clé API dans Réglages › Illustrations)")
        return "Illustration déjà à jour : rien à faire"
    # mksquashfs n'envoie son premier pourcentage qu'après un moment sur un gros jeu :
    # sans ce libellé, la tâche resterait affichée sur l'étape précédente
    job.progress("reconstruction", 0.02)
    result = rebuild(settings, image, Changes(copy={COVER: art.path}), job,
                     in_use=scan.image_in_use)
    label = _SOURCE_LABEL.get(art.kind, art.kind)
    return f"Illustration remplacée ({label}) : {result.kept}"


# ------------------------------------------------------------------ sauvegardes

def reset_saves(settings: Settings, image: Path) -> Path:
    """« Réinitialiser » (SPEC § 2.2) : saves/<jeu> est renommé en
    <jeu>.avant-<date>, jamais supprimé."""
    name = scan.saves_name(settings, image)
    saves = settings.saves_dir / name
    if not saves.is_dir():
        raise ManagerError("aucune sauvegarde pour ce jeu")
    target = saves.with_name(f"{saves.name}.avant-{time.strftime('%Y%m%d-%H%M%S')}")
    os.rename(saves, target)
    fsync_dir(saves.parent)
    scan.forget_saves(name)
    return target


# ------------------------------------------------------------------ empaquetage (création)

def find_folders(settings: Settings) -> list[dict]:
    """Dossiers de jeux à empaqueter (`*.pc`, `*.wine`) dans roms/<système>/, avec la même
    déduction du système que les images (`scan.find_game_folders`)."""
    out = []
    for entry, system in scan.find_game_folders(settings.roms_dirs):
        stem = folder_stem(entry.name)
        image = entry.with_name(stem + ".wsquashfs")
        has_autorun = any(p.name.lower() == "autorun.cmd" for p in _safe_iterdir(entry))
        out.append({
            "id": f"{system}/{entry.name}" if system else entry.name,
            "system": system, "name": stem, "folder": entry.name,
            "path": str(entry), "kind": entry.name.rsplit(".", 1)[-1].lower(),
            "has_autorun": has_autorun,
            "image_id": scan.image_id(image, system), "image_exists": image.exists(),
        })
    return out


def _safe_iterdir(path: Path) -> list[Path]:
    try:
        return list(path.iterdir())
    except OSError:
        return []


def remove_tree(path: Path, attempts: int = 6) -> None:
    """Suppression d'un dossier de jeu, avec plusieurs essais : le partage
    Unraid (shfs) répond parfois « Directory not empty » juste après avoir
    effacé les fichiers (01/10 : Rayman Origins.wine, supprimé au 4e essai)."""
    for attempt in range(attempts):
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(1 + attempt)


def folder_not_in_image(settings: Settings, folder: Path, image: Path) -> list[str]:
    """Fichiers du dossier absents de l'image ou d'une autre taille : le dossier n'est pas
    supprimable sans perte. `autorun.cmd` (remplacé à l'empaquetage) et `.wsquashfs/`
    (illustration) ne comptent pas. ManagerError si l'image est illisible."""
    try:
        in_image = {rel.lower(): size for rel, size in file_sizes(settings, image).items()}
    except (OSError, subprocess.SubprocessError) as exc:
        raise ManagerError(f"image illisible : {exc}") from exc
    if not in_image:
        raise ManagerError("image illisible ou vide")
    differ = []
    for rel, size in tree_entries(folder):
        path = folder / rel
        if path.is_symlink() or not path.is_file():
            continue
        if rel.lower() == "autorun.cmd" or rel.startswith(".wsquashfs/"):
            continue
        if in_image.get(rel.lower()) != size:
            differ.append(rel)
    return sorted(differ)


def pack_target(source: Path) -> Path:
    return source.with_name(folder_stem(source.name) + ".wsquashfs")


def run_pack(settings: Settings, task: Task, job: Job) -> str:
    """Gestionnaire de la tâche « pack » : dossier → .wsquashfs (SPEC § 2.3).

    1. renommage `<jeu>.pc` → `<jeu>.wine` (option) ;
    2. mksquashfs vers `<jeu>.wsquashfs.part`, avec l'autorun validé injecté
       sans modifier le dossier (chaque entrée de premier niveau est une
       source, l'ancien autorun.cmd n'en fait pas partie) ;
    3. vérification : table lisible, arborescence identique à celle du
       dossier, autorun relu à l'octet près ;
    4. `.part` → `<jeu>.wsquashfs` ; dossier supprimé seulement si demandé."""
    params = task.params
    source = Path(params["source"])
    stem = folder_stem(source.name)
    wine = source.with_name(stem + ".wine")
    if not source.is_dir() and wine.is_dir():
        source = wine                # tâche reprise après un renommage déjà fait
    if not source.is_dir():
        raise ManagerError(f"dossier introuvable : {source}")
    target = pack_target(source)
    part = target.with_name(target.name + ".part")
    if target.exists():
        raise ManagerError(f"{target.name} existe déjà : jamais écrasé")
    if part.exists():
        part.unlink()               # reste d'une tâche interrompue
    if not shutil.which(settings.mksquashfs):
        raise ManagerError(f"outil requis introuvable : {settings.mksquashfs}")

    job.progress("analyse", 0.0)
    listing = scan_folder(source)
    job.log(f"{len(listing.sizes)} fichiers, {listing.total_size / 1e9:.1f} Go")
    free = shutil.disk_usage(source.parent).free
    if free < listing.total_size * 1.02:
        raise ManagerError(f"espace insuffisant : {listing.total_size / 1e9:.1f} Go à écrire "
                           f"au pire, {free / 1e9:.1f} Go libres")
    job.check()

    if params.get("rename_wine") and source != wine:
        if wine.exists():
            raise ManagerError(f"{wine.name} existe déjà")
        os.rename(source, wine)
        fsync_dir(source.parent)
        job.log(f"Renommé : {source.name} → {wine.name}")
        source = wine
        params["source"] = str(wine)

    # Liens du prefix vers un runner intégré mais pointant hors du dossier :
    # réécrits en relatif dans l'image, le dossier n'est pas modifié
    links = classify(folder_links(source), listing.files)
    for issue in links.issues():
        job.log(issue["message"])

    autorun: bytes | None = None
    if params.get("autorun") is not None:
        autorun = params["autorun"].encode(params.get("encoding") or "utf-8")
    old_autorun = [f for f in listing.files if f.lower() == "autorun.cmd"]
    expected = set(listing.files)
    if autorun is not None:
        expected -= set(old_autorun)
        expected.add("autorun.cmd")
    elif not old_autorun:
        raise ManagerError("ni autorun existant ni autorun proposé")

    done = False
    try:
        with work_area(settings, source, "pack-") as tmp:
            if autorun is not None:
                injected = tmp / "autorun.cmd"
                injected.write_bytes(autorun)
                sources = [str(source / name) for name in sorted(os.listdir(source))
                           if name.lower() != "autorun.cmd"] + [str(injected)]
            else:
                sources = [str(source)]
            # Image à l'utilisateur du service (arcade), comme les reconstructions
            relink = relink_options(links.fixable, tmp, os.getuid(), os.getgid())
            run_progress([*priority_prefix(settings), settings.mksquashfs, *sources, str(part),
                           *settings.mksquashfs_opts, "-force-uid", str(os.getuid()),
                           "-force-gid", str(os.getgid()), *USER_XATTRS, "-noappend", "-percentage", *relink],
                          job, "mksquashfs", 0.02, 0.92)
        job.check()
        job.progress("vérification", 0.93)
        verify(settings, part, expected, Changes(write={"autorun.cmd": autorun}
                                                 if autorun is not None else {}))
        if links.fixable:
            left = classify(image_links(part, settings.unsquashfs), expected).fixable
            if left:
                raise ManagerError(f"vérification : {len(left)} lien(s) non réécrit(s), "
                                   f"ex. {next(iter(left))}")
        os.chmod(part, 0o644)
        job.progress("écriture sur le disque", 0.97)
        try:
            publish_new(part, target)        # jamais d'écrasement, même en course
        except FileExistsError:
            raise ManagerError(f"{target.name} est apparu pendant l'empaquetage") from None
        done = True
    finally:
        if not done:
            part.unlink(missing_ok=True)
    size = target.stat().st_size
    message = (f"{target.name} créé : {size / 1e9:.2f} Go "
               f"({size / max(listing.total_size, 1):.0%} du dossier)")
    if params.get("delete_source"):
        job.progress("suppression du dossier", 0.97)
        try:
            remove_tree(source)
            message += f" ; dossier {source.name} supprimé"
        except OSError as exc:
            job.log(f"Attention : dossier {source.name} non supprimé ({exc})")
            message += f" ; dossier {source.name} NON supprimé (à refaire)"
    else:
        message += f" ; dossier {source.name} conservé"
    return message
