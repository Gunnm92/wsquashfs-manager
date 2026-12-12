"""Renommage d'une image ou d'un dossier de jeu (onglet Images) : attente des clients hors ligne.

Un client qui n'est pas joignable au moment du renommage reçoit le renommage à son retour, dans
l'ordre où il a été demandé (une file par client). Seul un refus définitif (400, 409 « cible déjà
présente » ou « contexte déjà présent ») abandonne une attente, et avec elle les attentes suivantes qui
partaient du nom qu'elle devait donner. Tout autre échec (client occupé, injoignable, erreur, agent
trop ancien) arrête le rejeu de ce client et garde la file. Un agent d'une version connue plus ancienne
que RENAME_VERSION abandonne toute sa file.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from ..config import Settings
from .durable import write_atomic
from .errors import ManagerError

log = logging.getLogger(__name__)

PENDING_FILE = "rename_pending.json"
_lock = threading.Lock()
_running: set[str] = set()              # clients dont un rejeu est en cours (non réentrant)
BUSY = ("jeu monté ou en cours", "envoi en cours")
REFUSED = ("cible déjà présente",)
REFUSED_PREFIX = ("contexte déjà présent",)


def _path(settings: Settings) -> Path:
    return settings.state_dir / PENDING_FILE


def _entry(raw: object) -> dict | None:
    """Attente valide (source et cible en texte) ; None pour une entrée abîmée, ignorée."""
    if not isinstance(raw, dict) or not isinstance(raw.get("from"), str) or not isinstance(raw.get("to"), str):
        return None
    return {"from": raw["from"], "to": raw["to"], "folder": bool(raw.get("folder"))}


def _load(settings: Settings) -> dict[str, list[dict]]:
    try:
        data = json.loads(_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, list[dict]] = {}
    for machine_id, raw_list in data.items():
        if isinstance(raw_list, list):
            entries = [e for e in (_entry(raw) for raw in raw_list) if e is not None]
            if entries:
                out[str(machine_id)] = entries
    return out


def _save(settings: Settings, data: dict[str, list[dict]]) -> None:
    write_atomic(_path(settings), json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def add_pending(settings: Settings, machine_id: str, src: str, dst: str, folder: bool) -> None:
    """Renommage de `src` en `dst` à faire sur ce client à son retour (en fin de file)."""
    with _lock:
        data = _load(settings)
        data.setdefault(machine_id, []).append({"from": src, "to": dst, "folder": bool(folder)})
        _save(settings, data)


def pending_for(settings: Settings, machine_id: str) -> list[dict]:
    """Renommages à rejouer sur ce client, dans l'ordre de la demande."""
    with _lock:
        return list(_load(settings).get(machine_id, []))


def drop_entry(settings: Settings, machine_id: str, entry: dict) -> bool:
    """Retire la tête de la file si c'est `entry` (comparaison, pas un retrait aveugle) ; False sinon."""
    with _lock:
        data = _load(settings)
        entries = data.get(machine_id, [])
        if not entries or entries[0] != entry:
            return False
        entries.pop(0)
        if entries:
            data[machine_id] = entries
        else:
            data.pop(machine_id, None)
        _save(settings, data)
        return True


def _drop_refused(settings: Settings, machine_id: str, entry: dict, reason: str) -> None:
    """Abandon définitif de `entry` (tête de file) et, en cascade, des attentes suivantes qui partent du
    nom qu'elle devait donner : ce nom désigne un autre jeu chez le client."""
    if not drop_entry(settings, machine_id, entry):
        return
    log.warning("renommage %s → %s abandonné sur le client %s : %s",
                entry["from"], entry["to"], machine_id, reason)
    tainted = {entry["to"]}
    with _lock:
        data = _load(settings)
        kept, dropped = [], []
        for later in data.get(machine_id, []):
            if later["from"] in tainted:
                dropped.append(later)
                tainted.add(later["to"])
            else:
                kept.append(later)
        if dropped:
            if kept:
                data[machine_id] = kept
            else:
                data.pop(machine_id, None)
            _save(settings, data)
    for later in dropped:
        log.warning("renommage %s → %s abandonné sur le client %s : suite de %s → %s",
                    later["from"], later["to"], machine_id, entry["from"], entry["to"])


def _drop_all(settings: Settings, machine_id: str) -> None:
    with _lock:
        data = _load(settings)
        data.pop(machine_id, None)
        _save(settings, data)


def catch_up(settings: Settings, machine_id: str) -> None:
    """Retour d'un client : rejoue ses renommages dans l'ordre. Un seul rejeu par client à la fois
    (un appel concurrent est ignoré). S'arrête et garde la file sur tout échec non définitif."""
    with _lock:
        if machine_id in _running:
            return
        _running.add(machine_id)
    try:
        _replay(settings, machine_id)
    finally:
        with _lock:
            _running.discard(machine_id)


def _replay(settings: Settings, machine_id: str) -> None:
    from . import clients
    from .agent import RENAME_VERSION, AgentRejected, AgentUnreachable, RenameConflict
    from .errors import ManagerError
    from .saves_keys import agent_version

    if not pending_for(settings, machine_id):
        return
    try:
        machine = clients.find_machine(settings, machine_id)
    except KeyError:
        return                                  # client retiré : ses attentes restent sans effet
    version = agent_version(machine)
    if 0 < version < RENAME_VERSION:            # version connue et trop ancienne : inutile d'insister
        log.warning("renommages en attente abandonnés sur le client %s : agent trop ancien", machine_id)
        _drop_all(settings, machine_id)
        return
    host = clients.open_machine(settings, machine_id)
    while pending := pending_for(settings, machine_id):
        entry = pending[0]
        try:
            host.games_rename(entry["from"], entry["to"], entry["folder"])
        except AgentUnreachable:
            return                              # hors ligne à nouveau : la suite attend le prochain retour
        except RenameConflict as exc:
            if exc.detail in BUSY:              # jeu monté, lancé ou envoi en cours : on réessaiera
                return
            if exc.detail in REFUSED or exc.detail.startswith(REFUSED_PREFIX):
                _drop_refused(settings, machine_id, entry, exc.detail)
                continue
            log.warning("renommage %s → %s reporté sur le client %s : %s",
                        entry["from"], entry["to"], machine_id, exc.detail)
            return
        except AgentRejected as exc:            # 400 : nom ou type refusé, définitivement
            _drop_refused(settings, machine_id, entry, str(exc))
            continue
        except ManagerError as exc:             # erreur passagère, jeton, certificat, agent : on garde
            log.warning("renommage %s → %s reporté sur le client %s : %s",
                        entry["from"], entry["to"], machine_id, exc)
            return
        if not drop_entry(settings, machine_id, entry):
            return                              # file changée sous nos pieds : pas de rejeu aveugle


# ------------------------------------------------------------------ aperçu, fichiers, déplacements

_SUFFIXES = (".sb-old", ".old", ".autorun", ".keys")     # voisins : exacts (.old, .sb-old) ou retenus


def _move(src: Path, dst: Path) -> None:
    src.rename(dst)


def _valid_new(new_name: str) -> bool:
    """Nom sans extension, valable pour une image comme pour un dossier .pc ; sans préfixe réservé."""
    from . import install, saves
    from .saves import DIR_PREFIX, SWITCH_PREFIX

    return (install.valid_name(new_name + install.EXT) and saves.valid_game(new_name)
            and not new_name.startswith((DIR_PREFIX, SWITCH_PREFIX)))


def _pairs(info, new_name: str) -> list[tuple[Path, Path]]:
    """(ancien, nouveau) : l'image (ou le dossier .pc) puis ses voisins, renommés au nouveau nom en
    gardant leur suffixe. Rien n'est touché ici."""
    from .image_delete import siblings
    from .install import EXT

    image = info.path
    target = image.with_name(new_name + (".pc" if info.kind == "folder" else EXT))
    out: list[tuple[Path, Path]] = []
    for p in siblings(image):
        if p == image:
            out.append((p, target))
            continue
        suffix = next(s for s in _SUFFIXES if p.name.endswith(s))
        out.append((p, target.with_name(target.name + suffix)))
    return out


def _refusal(settings: Settings, info, new_name: str, from_key: str, to_key: str,
             pairs: list[tuple[Path, Path]]) -> str:
    """Premier motif qui interdit le renommage (dans l'ordre de la spec) ; "" sinon."""
    from . import rebuild, saves_archive, saves_sync
    from .saves_store import reserve_dir

    if not _valid_new(new_name):
        return f"nom invalide : {new_name!r}"
    if new_name == info.name:
        return "nom identique"
    for _, dst in pairs:
        if dst.exists():
            return f"cible déjà présente : {dst.name}"
    from . import scan

    if to_key != from_key:                                # le contexte bouge : on vérifie sa place
        if to_key in scan.library_keys(settings):
            return f"contexte déjà utilisé par une autre image : {to_key}"
        if reserve_dir(settings, to_key).is_dir():
            return f"contexte déjà présent dans la réserve : {to_key}"
        if saves_archive.is_archived(settings, to_key):
            return f"contexte déjà archivé : {to_key}"
    if scan.image_in_use(info.path, from_key):
        return "jeu en cours sur le manager : image gardée"
    if rebuild.pending_backup(info.path) is not None:
        return "sauvegarde .old à valider ou restaurer d'abord"
    if saves_sync.conflict_versions(settings, from_key):
        return "conflit de sauvegardes à départager d'abord"
    return ""


def plan(settings: Settings, info, new_name: str, status: dict) -> dict:
    """Aperçu d'un renommage d'image ou de dossier .pc : fichiers, contexte (clé d'origine et d'arrivée),
    clients où le jeu est installé, hors ligne, agents trop anciens, refus. Rien n'est modifié."""
    from . import image_delete, saves, saves_keys
    from .agent import RENAME_VERSION

    from_key = info.save_key or saves.tech_name(info.name, info.system)
    if saves.tech_name(new_name, info.system) == saves.tech_name(info.name, info.system):
        case, to_key = "forme", from_key
    elif info.steam_appid:
        case, to_key = "steam", from_key                  # le contexte reste : seul le nom d'affichage change
    else:
        case, to_key = "contexte", saves.tech_name(new_name, info.system)
    valid = _valid_new(new_name)
    pairs = _pairs(info, new_name) if valid and new_name != info.name else []
    refusal = _refusal(settings, info, new_name, from_key, to_key, pairs)
    machines = status.get("machines", [])
    installed: list[dict] = [{"id": str(m["id"]), "name": str(m.get("name", "")), "version": saves_keys.agent_version(m)}
                 for m in machines if m.get("ok") and image_delete._installed(info, m)]
    return {
        "name": info.name, "new_name": new_name, "folder": info.kind == "folder",
        "files": [{"from": src.name, "to": dst.name} for src, dst in pairs],
        "from_key": from_key, "to_key": to_key, "case": case,
        "installed": installed,
        "offline": [{"id": str(m["id"]), "name": str(m.get("name", ""))} for m in machines if not m.get("ok")],
        "old_agents": [{"id": row["id"], "name": row["name"]} for row in installed
                       if 0 < row["version"] < RENAME_VERSION],
        "refusal": refusal,
    }


def rename_files(info, new_name: str) -> list[tuple[Path, Path]]:
    """Renomme l'image (ou le dossier .pc) puis ses voisins. Une cible présente, ou une erreur du
    disque, remet en place les fichiers déjà renommés et lève ManagerError."""
    pairs = _pairs(info, new_name)
    for _, dst in pairs:
        if dst.exists():
            raise ManagerError(f"cible déjà présente : {dst.name}")
    done: list[tuple[Path, Path]] = []
    try:
        for src, dst in pairs:
            _move(src, dst)
            done.append((src, dst))
    except OSError as exc:
        for src, dst in reversed(done):
            try:
                _move(dst, src)
            except OSError:
                log.error("renommage annulé : %s non remis en place", src)
        raise ManagerError(f"renommage impossible ({exc}) : fichiers remis en place") from exc
    return pairs


def move_context(settings: Settings, from_key: str, to_key: str, old_name: str, new_name: str) -> None:
    """Déplace le contexte du jeu (réserve, archive, échéance d'archivage, désinstallations reportées)
    de `from_key` vers `to_key` ; rien si les clés sont égales. Une cible déjà présente lève
    ManagerError avant tout déplacement."""
    if from_key == to_key:
        return
    from . import archive_watch, image_delete, saves_archive, saves_store
    from .saves_store import META, STORE_LOCK, reserve_dir

    src_res, dst_res = reserve_dir(settings, from_key), reserve_dir(settings, to_key)
    src_arc, dst_arc = saves_archive._folder(settings, from_key), saves_archive._folder(settings, to_key)
    pairs = [(src, dst) for src, dst in ((src_res, dst_res), (src_arc, dst_arc)) if src.is_dir()]
    for _, dst in pairs:
        if dst.exists():
            raise ManagerError(f"contexte déjà présent : {dst.name}")
    with STORE_LOCK:
        done: list[tuple[Path, Path]] = []
        try:
            for src, dst in pairs:
                dst.parent.mkdir(parents=True, exist_ok=True)
                _move(src, dst)
                done.append((src, dst))
        except OSError as exc:
            for src, dst in reversed(done):
                _move(dst, src)                           # retour arrière : les chemins venaient d'être créés
            raise ManagerError(f"déplacement du contexte impossible ({exc})") from exc
        meta = saves_store.reserve_meta(settings, to_key)
        if meta is not None:
            meta["name"] = new_name
            write_atomic(dst_res / META, json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
        info = saves_archive._info(settings, to_key)
        if info is not None:
            info["name"] = new_name
            saves_archive._write_info(settings, to_key, info)
    with archive_watch._lock:
        watched = archive_watch._load(settings)
        if from_key in watched:
            deadline = watched.pop(from_key)
            watched[to_key] = deadline
            archive_watch._save(settings, watched)
            archive_watch._cancel(from_key)
            if archive_watch._ctx:
                archive_watch._arm(to_key, deadline)
    with image_delete._lock:
        uninstall = image_delete._load(settings)
        if old_name in uninstall and old_name != new_name:
            ids = uninstall.pop(old_name)
            merged = uninstall.get(new_name, [])
            uninstall[new_name] = merged + [i for i in ids if i not in merged]
            image_delete._save(settings, uninstall)
    saves_store.add_aliases(settings, to_key, {old_name})
