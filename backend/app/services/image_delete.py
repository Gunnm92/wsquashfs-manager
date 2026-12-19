"""Suppression d'une image de la bibliothèque (onglet Images).

Conception : docs/superpowers/specs/2026-12-12-suppression-image-design.md. L'image et ses voisins
(`.old`, `.sb-old`, surcharge `.autorun`, `.keys`) sont supprimés définitivement ; le jeu est
désinstallé des seuls clients où il est installé (un client hors ligne : à son retour, jamais un
échec) ; ses sauvegardes sont archivées aussitôt (restaurables si l'image revient). Rien n'est
supprimé si un conflit de sauvegardes ou un client en avance l'interdit.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from ..config import Settings
from ..models import ImageInfo
from .autorun import neighbor_file
from .durable import write_atomic

PENDING_FILE = "uninstall_pending.json"
# Voisins exacts (« <image><suffixe> ») puis voisins retenus par la règle des voisins du lanceur
_EXACT = (".old", ".sb-old")
_NEIGHBORS = (".autorun", ".keys")
log = logging.getLogger(__name__)
_lock = threading.Lock()


def siblings(image: Path) -> list[Path]:
    """L'image puis ses voisins présents : `.old`, `.sb-old`, surcharge `.autorun`, `.keys`."""
    out = [image] if image.exists() else []
    for suffix in _EXACT:
        p = image.with_name(image.name + suffix)
        if p.is_file():
            out.append(p)
    for suffix in _NEIGHBORS:
        found = neighbor_file(image, suffix)
        if found is not None and found not in out and not _shared(image, found, suffix):
            out.append(found)
    return out


def _shared(image: Path, found: Path, suffix: str) -> bool:
    """Voisin retenu par rapprochement de nom (pas au nom exact) qu'une autre image du dossier retient
    aussi : une autre version du jeu s'en sert, il reste."""
    if found == image.with_name(image.name + suffix):
        return False
    try:
        others = [p for p in image.parent.iterdir() if p != image and p.suffix.lower() == image.suffix.lower()]
    except OSError:
        return True
    return any(neighbor_file(other, suffix) == found for other in others)


def _installed(info: ImageInfo, machine: dict) -> bool:
    """Le jeu de l'image est installé sur ce client : par sa clé, ou par son nom de jeu (une image
    rattachée par son numéro Steam garde son propre nom chez les clients)."""
    from .saves_sync import _installed as installed

    return installed(info.save_key or info.name, machine) or installed(info.name, machine)


def refusal(settings: Settings, game: str, status: dict) -> str:
    """"" si les sauvegardes du jeu peuvent partir en archive après suppression de l'image ; sinon la
    raison. Seuls les clients joignables sont interrogés (un client hors ligne est revérifié à son
    retour par le rattrapage des archives)."""
    from . import saves_sync

    if saves_sync.conflict_versions(settings, game):
        return "conflit de sauvegardes à départager d'abord"
    for machine in status.get("machines", []):
        if machine.get("ok"):
            ahead = saves_sync._client_ahead(settings, game, machine, False)
            if ahead:
                return ahead
    return ""


def preview(settings: Settings, images: list[ImageInfo], status: dict) -> list[dict]:
    """Par image : fichiers supprimés (taille), clients où le jeu est installé, clients hors ligne
    (on ne sait pas s'ils l'ont : désinstallation à leur retour), sauvegardes à archiver, refus.
    `status` : install.status, lu une fois par l'appelant."""
    from .saves_store import reserve_dir

    out = []
    for info in images:
        game = info.save_key or info.name
        files = []
        for p in siblings(info.path):
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            files.append({"name": p.name, "size": size})
        machines = status.get("machines", [])
        out.append({
            "name": info.name, "game": game, "files": files,
            "installed": [{"id": m["id"], "name": m["name"]} for m in machines
                          if m.get("ok") and _installed(info, m)],
            "offline": [{"id": m["id"], "name": m["name"]} for m in machines if not m.get("ok")],
            "saves": reserve_dir(settings, game).is_dir(),
            "refusal": refusal(settings, game, status),
        })
    return out


# ------------------------------------------------------------------ désinstallations reportées

def _path(settings: Settings) -> Path:
    return settings.state_dir / PENDING_FILE


def _load(settings: Settings) -> dict[str, list[str]]:
    try:
        data = json.loads(_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): [str(i) for i in v] for k, v in data.items() if isinstance(v, list)} \
        if isinstance(data, dict) else {}


def _save(settings: Settings, data: dict[str, list[str]]) -> None:
    write_atomic(_path(settings), json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def add_pending(settings: Settings, name: str, machine_ids: list[str]) -> None:
    """Désinstallation de `name` (nom de jeu chez les clients) à faire au retour de ces clients."""
    with _lock:
        data = _load(settings)
        ids = data.setdefault(name, [])
        ids.extend(i for i in machine_ids if i not in ids)
        _save(settings, data)


def pending_for(settings: Settings, machine_id: str) -> list[str]:
    """Jeux à désinstaller de ce client à son retour, dans l'ordre d'inscription."""
    with _lock:
        return [name for name, ids in _load(settings).items() if machine_id in ids]


def drop_pending(settings: Settings, name: str, machine_id: str) -> None:
    with _lock:
        data = _load(settings)
        ids = [i for i in data.get(name, []) if i != machine_id]
        if ids:
            data[name] = ids
        else:
            data.pop(name, None)
        _save(settings, data)


def _library_readable(settings: Settings) -> bool:
    """Les dossiers roms sont là et ne sont pas tous vides : un partage pas encore monté ferait croire
    que toutes les images ont disparu."""
    try:
        filled = [any(Path(d).expanduser().iterdir()) for d in settings.roms_dirs]
        return not filled or any(filled)
    except OSError:
        return False


def catch_up(settings: Settings, machine_id: str) -> None:
    """Retour d'un client : désinstallations reportées (gardées en attente si elles échouent, jeu en
    cours par exemple). Appelé avant le rattrapage des archives : une copie encore installée
    retiendrait l'effacement de ses sauvegardes archivées."""
    from .. import library_index
    from . import image_rename, install, scan, steam

    waiting = pending_for(settings, machine_id)
    if not waiting:
        return
    if not _library_readable(settings):
        log.warning("désinstallations reportées sur le client %s : dossier de jeux absent ou vide", machine_id)
        return
    if not scan.library_scanned(settings):     # client revenu avant la première analyse
        library_index.refresh_library(settings, force=False)
    back = set(scan.library_names(settings).values())
    renaming_to = {entry["to"] for entry in image_rename.pending_for(settings, machine_id)}
    for name in waiting:
        if name in renaming_to:                    # un renommage en attente vise ce nom : d'abord lui
            log.info("désinstallation de %s reportée : renommage en attente sur le client %s", name, machine_id)
            continue
        if name in back:                           # l'image est revenue : le jeu reste installé
            drop_pending(settings, name, machine_id)
            continue
        result = install.uninstall(settings, name + install.EXT, [machine_id])   # le nom du fichier installé
        if all(r.get("ok") for r in result.get("results", [])):
            steam.retirer_desinstalles(settings, name + install.EXT, result.get("results", []))
            drop_pending(settings, name, machine_id)


# ------------------------------------------------------------------ tâche « delete »

def _unlink(path: Path) -> None:
    path.unlink(missing_ok=True)


def run_delete(settings: Settings, task, job) -> str:
    """Tâche « delete » : params {game (clé de réserve), name (nom chez les clients), machines (clients
    où le jeu est installé), offline (clients hors ligne)}. Refus revérifié, puis fichiers supprimés
    (un échec arrête tout : ni désinstallation ni archive), bibliothèque relue, désinstallation des
    clients concernés (injoignable entre-temps : reportée) et retrait de leur Steam, archivage des sauvegardes (un refus
    d'archivage n'est pas un échec : l'archivage automatique reprend). Résultat dans params.result."""
    from .. import library_index
    from . import install, saves_sync, steam
    from .errors import ManagerError

    p = task.params
    game, name = str(p.get("game") or ""), str(p.get("name") or "")
    machines = [str(i) for i in p.get("machines") or []]
    offline = [str(i) for i in p.get("offline") or []]
    from . import scan

    image = Path(task.image_path)
    reason = refusal(settings, game, {"machines": []})       # clients interrogés à l'aperçu ; ici conflit seul
    if reason:
        raise ManagerError(reason)
    if scan.image_in_use(image, game):                       # lancé depuis l'envoi de la tâche
        raise ManagerError("jeu en cours sur le manager : image gardée")
    files = []
    # Voisins d'abord, l'image en dernier : un échec laisse l'image en place, la suppression se relance
    for path in [*(n for n in siblings(image) if n != image), image]:
        size = path.stat().st_size if path.exists() else 0
        try:
            _unlink(path)
        except OSError as exc:
            raise ManagerError(f"{path.name} : suppression impossible ({exc}) ; clients et sauvegardes non touchés") from exc
        files.append({"name": path.name, "size": size})
    library_index.refresh_library(settings, force=False)
    results: list[dict] = []
    if machines:
        done = install.uninstall(settings, name + install.EXT, machines, job)   # le nom du fichier installé
        for row in done.get("results", []):
            if not row.get("ok") and row.get("unreachable"):       # hors ligne : à son retour
                add_pending(settings, name, [str(row.get("machine_id"))])
                row = {**row, "ok": True, "message": f"{row.get('message')} : désinstallation à son retour"}
            results.append(row)
        # Sans le jeu, son raccourci ne mène plus à rien
        results += steam.retirer_desinstalles(settings, name + install.EXT, done.get("results", []), job)
    if offline:
        add_pending(settings, name, offline)
    from .saves_store import reserve_dir

    if reserve_dir(settings, game).is_dir():               # rien sur le manager : rien à archiver
        archived = saves_sync.archive(settings, [game], origin="suppression", job=job)
        results.extend(archived.get("results", []))
    p["result"] = {"files": files, "results": results}
    return f"{name} supprimé ({len(files)} fichier(s))"
