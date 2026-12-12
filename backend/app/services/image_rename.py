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


def _target(info, new_name: str) -> Path:
    """Chemin de la nouvelle image (ou du nouveau dossier .pc) ; `new_name` déjà validé."""
    from .install import EXT

    return info.path.with_name(new_name + (".pc" if info.kind == "folder" else EXT))


def _taken(target: Path) -> Path | None:
    """Premier fichier déjà présent à la cible : l'image, ou un voisin au nouveau nom (même ceux que
    l'ancienne image n'avait pas)."""
    for suffix in ("", *_SUFFIXES):
        p = target.with_name(target.name + suffix)
        if p.exists():
            return p
    return None


def _pairs(info, new_name: str) -> list[tuple[Path, Path]]:
    """(ancien, nouveau) : l'image (ou le dossier .pc) puis ses voisins, renommés au nouveau nom en
    gardant leur suffixe. Rien n'est touché ici."""
    from .image_delete import siblings

    image = info.path
    target = _target(info, new_name)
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
    taken = _taken(_target(info, new_name))
    if taken is not None:
        return f"cible déjà présente : {taken.name}"
    from . import scan

    if to_key != from_key:                                # le contexte bouge : on vérifie sa place
        if not scan.library_scanned(settings):            # sans analyse, une clé prise passerait inaperçue
            return "bibliothèque pas encore analysée : réessayer après l'analyse"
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
    taken = _taken(_target(info, new_name))
    if taken is not None:
        raise ManagerError(f"cible déjà présente : {taken.name}")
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


def _set_name(path: Path, new_name: str, written: list[tuple[Path, str]]) -> None:
    """Met `name` = new_name dans le JSON `path` (texte d'avant gardé dans `written` pour un retour
    arrière). Sans fichier lisible : rien, on ne crée pas de méta."""
    try:
        before = path.read_text(encoding="utf-8")
        data = json.loads(before)
    except (OSError, ValueError):
        log.info("pas de %s à renommer dans %s", path.name, path.parent.name)
        return
    if not isinstance(data, dict):
        return
    data["name"] = new_name
    written.append((path, before))
    write_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _undo(moved: list[tuple[Path, Path]], written: list[tuple[Path, str]]) -> None:
    """Remet les dossiers déplacés à leur place, puis le texte d'avant des fichiers réécrits."""
    for src, dst in reversed(moved):
        try:
            _move(dst, src)
        except OSError:
            log.error("contexte %s non remis en place (déplacé vers %s)", src, dst)
    for path, before in reversed(written):
        try:
            write_atomic(path, before)
        except OSError:
            log.error("nom d'origine non remis dans %s", path)


def move_context(settings: Settings, from_key: str, to_key: str, old_name: str, new_name: str) -> None:
    """Contexte du jeu après renommage. Clés différentes : réserve et archive passent de `from_key` à
    `to_key`, avec l'échéance d'archivage. Dans tous les cas : nom d'affichage (meta.json, archive.json),
    alias (ancien nom) et désinstallation reportée (ancien nom → nouveau). Une cible déjà présente
    lève ManagerError avant toute écriture ; une erreur ensuite annule tout et lève ManagerError."""
    from . import archive_watch, image_delete, saves_archive, saves_store
    from .saves_store import META, STORE_LOCK, reserve_dir

    moving = from_key != to_key
    src_res, dst_res = reserve_dir(settings, from_key), reserve_dir(settings, to_key)
    src_arc, dst_arc = saves_archive._folder(settings, from_key), saves_archive._folder(settings, to_key)
    pairs = [(s, d) for s, d in ((src_res, dst_res), (src_arc, dst_arc)) if moving and s.is_dir()]
    for _, dst in pairs:
        if dst.exists():
            raise ManagerError(f"contexte déjà présent : {dst.name}")
    with STORE_LOCK:
        written: list[tuple[Path, str]] = []
        moved: list[tuple[Path, Path]] = []
        try:
            _set_name(src_res / META, new_name, written)
            _set_name(src_arc / saves_archive.INFO, new_name, written)
            for src, dst in pairs:
                dst.parent.mkdir(parents=True, exist_ok=True)
                _move(src, dst)
                moved.append((src, dst))
        except OSError as exc:
            _undo(moved, written)
            raise ManagerError(f"déplacement du contexte impossible ({exc}) : rien n'a changé") from exc
    # Tenue de comptes après le point de non-retour : une écriture qui échoue est journalisée, sans annuler
    if moving:
        try:
            with archive_watch._lock:
                watched = archive_watch._load(settings)
                if from_key in watched:
                    deadline = watched.pop(from_key)
                    watched[to_key] = deadline
                    archive_watch._save(settings, watched)
                    archive_watch._cancel(from_key)
                    if archive_watch._ctx:
                        archive_watch._arm(to_key, deadline)
        except OSError as exc:
            log.error("échéance d'archivage de %s non déplacée vers %s : %s", from_key, to_key, exc)
    if old_name != new_name:
        try:
            with image_delete._lock:
                uninstall = image_delete._load(settings)
                if old_name in uninstall:
                    ids = uninstall.pop(old_name)
                    merged = uninstall.get(new_name, [])
                    uninstall[new_name] = merged + [i for i in ids if i not in merged]
                    image_delete._save(settings, uninstall)
        except OSError as exc:
            log.error("désinstallations reportées de %s non renommées en %s : %s", old_name, new_name, exc)
        try:
            saves_store.add_aliases(settings, to_key, {old_name})
        except OSError as exc:
            log.error("alias %s non noté pour %s : %s", old_name, to_key, exc)


# ------------------------------------------------------------------ tâche « rename »

def _label(settings: Settings, machine_id: str) -> str:
    from . import clients

    try:
        return str(clients.find_machine(settings, machine_id).get("name") or machine_id)
    except KeyError:
        return machine_id


def _rename_client(settings: Settings, machine_id: str, name: str, new_name: str, folder: bool) -> dict:
    """Renommage sur un client où le jeu est installé : une ligne de résultat, sans retour arrière."""
    from . import clients
    from .agent import RENAME_VERSION, AgentUnreachable
    from .saves_keys import agent_version

    label = _label(settings, machine_id)
    row = {"id": machine_id, "name": label}
    try:
        machine = clients.find_machine(settings, machine_id)
    except KeyError:
        return {**row, "ok": False, "message": "client introuvable"}
    version = agent_version(machine)
    if 0 < version < RENAME_VERSION:                      # version connue trop ancienne : son nom reste
        return {**row, "ok": True, "message": f"lanceur à mettre à jour : {label} garde l'ancien nom"}
    try:
        clients.open_machine(settings, machine_id).games_rename(name, new_name, folder)
    except AgentUnreachable:
        add_pending(settings, machine_id, name, new_name, folder)
        return {**row, "ok": True, "message": f"{label} : renommage à son retour"}
    except ManagerError as exc:                           # refus de l'agent, erreur : ligne en échec
        return {**row, "ok": False, "message": str(exc)}
    return {**row, "ok": True, "message": f"renommé sur {label}"}


def run_rename(settings: Settings, task, job) -> str:
    """Tâche « rename » : params {name, new_name, folder, from_key, to_key, installed (clients où le jeu
    est installé), offline (clients hors ligne)}. Refus et clés relus au lancement, sans interroger les
    clients ; puis fichiers renommés, contexte déplacé (les fichiers reviennent si cela échoue),
    bibliothèque relue (une erreur n'arrête pas la suite), renommage sur les clients (injoignable, ou
    mode autonome : à leur retour). Résultat dans params.result, avec le nouvel identifiant de l'image."""
    from .. import library_index
    from . import scan

    p = task.params
    new_name = str(p.get("new_name") or "")
    info = library_index.find_image(settings, task.image)
    current = plan(settings, info, new_name, {"machines": []})       # clés et nature relues maintenant
    if current["refusal"]:
        raise ManagerError(current["refusal"])
    name, from_key, to_key, folder = info.name, current["from_key"], current["to_key"], current["folder"]
    pairs = rename_files(info, new_name)
    try:
        move_context(settings, from_key, to_key, name, new_name)
    except ManagerError as exc:
        stuck = []
        for src, dst in reversed(pairs):                  # le contexte n'a pas bougé : on remet les fichiers
            try:
                _move(dst, src)
            except OSError:
                log.error("renommage annulé : %s non remis en place", src)
                stuck.append(src)
        if stuck:
            raise ManagerError(f"{exc} : fichiers non remis en place") from exc
        raise
    try:
        library_index.refresh_library(settings, force=False)
    except Exception:                                     # le renommage est fait : les clients restent à prévenir
        log.exception("bibliothèque non relue après le renommage de %s", name)
    installed = [str(i) for i in p.get("installed") or []]
    offline = [str(i) for i in p.get("offline") or []]
    rows: list[dict] = []
    if settings.mode == "autonome":                       # pas de client à joindre : à leur retour
        for machine_id in installed + offline:
            add_pending(settings, machine_id, name, new_name, folder)
            label = _label(settings, machine_id)
            rows.append({"id": machine_id, "name": label, "ok": True, "message": f"{label} : renommage à son retour"})
    else:
        for machine_id in installed:
            row = _rename_client(settings, machine_id, name, new_name, folder)
            rows.append(row)
            if job is not None:
                job.log(f"{row['name']} : {row['message']}")
        for machine_id in offline:
            add_pending(settings, machine_id, name, new_name, folder)
            label = _label(settings, machine_id)
            rows.append({"id": machine_id, "name": label, "ok": True, "message": f"{label} : renommage à son retour"})
    target = _target(info, new_name)
    new_id = scan.folder_id(target, info.system) if folder else scan.image_id(target, info.system)
    p["result"] = {"id": new_id, "files": [{"from": src.name, "to": dst.name} for src, dst in pairs],
                   "moved": from_key != to_key, "results": rows}
    return f"{name} renommé en {new_name} ({len(pairs)} fichier(s))"
