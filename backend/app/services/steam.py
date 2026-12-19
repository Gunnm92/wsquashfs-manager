"""Ajouter un jeu au Steam d'un client, avec ses cinq images (agent 20, routes `/v1/steam`).

L'agent écrit le raccourci et range les images ; ce module ne lui donne que le fichier du jeu, le nom à
afficher et les images (services/artset.py). Steam n'est jamais écrit ouvert : l'agent garde la demande
et la fait à sa fermeture (« pending »), ou tout de suite avec « Redémarrer Steam ».

- Un jeu déjà dans Steam (par Steam ROM Manager, par exemple) n'est pas modifié par un ajout : ses images
  ne changent que sur demande (`art`), son nom et son numéro jamais.
- Client hors ligne, ou lanceur plus ancien que l'agent 20 : demande gardée dans
  `<state_dir>/steam_pending.json` et faite à son retour (archive_watch), jamais un échec.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from ..config import Settings
from ..models import ImageInfo, Task
from . import artset, sgdb
from .agent import OLD_AGENT_MESSAGE, AgentHost, AgentUnreachable
from .clients import find_machine, open_machine
from .durable import write_atomic
from .errors import ManagerError
from .jobs import Job

PENDING_FILE = "steam_pending.json"
TITRE_MAX = 200                     # caractères (contrat : SteamAddRequest)
LIBELLES = {"cover": "affiche", "banner": "bannière", "hero": "fond", "logo": "logo", "icon": "icône"}
OPS = ("add", "art", "remove")
_FAIT = {"add": "ajouté à Steam", "art": "images de Steam mises à jour", "remove": "retiré de Steam"}
_FERMETURE = {"add": "ajouté à la fermeture de Steam", "art": "images visibles au prochain démarrage de Steam",
              "remove": "retiré à la fermeture de Steam"}
log = logging.getLogger(__name__)
_lock = threading.Lock()


class SansSteam(ManagerError):
    """Le client n'a pas de Steam (ou aucun compte)."""


def titre(info: ImageInfo) -> str:
    """Nom proposé pour Steam : celui du jeu, sans les parenthèses ni les crochets du fichier."""
    return (sgdb.nettoyer_titre(info.name) or info.name)[:TITRE_MAX]


# ------------------------------------------------------------------ état d'un client

def etat(host: AgentHost) -> dict | None:
    """Steam du client : {present, running, playing, restarting, relaunch, managed_by, error,
    games:{fichier: {title, pending, art}}} ; None : lanceur à mettre à jour, ou état illisible."""
    try:
        brut = host.steam(timeout=15)
    except ManagerError:
        return None
    jeux = {str(s.get("name")): {"title": str(s.get("title") or ""), "pending": str(s.get("pending") or ""),
                                 "art": list(s.get("art") or [])} for s in brut.get("shortcuts") or []}
    return {"present": bool(brut.get("present")), "running": bool(brut.get("running")),
            "playing": bool(brut.get("playing")), "restarting": bool(brut.get("restarting")),
            "relaunch": bool(brut.get("relaunch")), "managed_by": str(brut.get("managed_by") or ""),
            "error": str(brut.get("error") or ""), "games": jeux}


# ------------------------------------------------------------------ demandes reportées

def _load(settings: Settings) -> dict[str, dict[str, dict]]:
    try:
        data = json.loads((settings.state_dir / PENDING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {m: {f: e for f, e in jeux.items() if isinstance(e, dict) and e.get("op") in OPS}
            for m, jeux in data.items() if isinstance(jeux, dict)}


def _save(settings: Settings, data: dict) -> None:
    write_atomic(settings.state_dir / PENDING_FILE,
                 json.dumps({m: j for m, j in data.items() if j}, indent=2, ensure_ascii=False) + "\n")


def _reporter(settings: Settings, machine_id: str, op: str, fichier: str, image: str, nom: str) -> None:
    """Garde la demande pour le retour du client ; une seule par jeu. Des images à mettre à jour ne
    remplacent pas un ajout qui attend déjà : il les enverra."""
    with _lock:
        data = _load(settings)
        jeux = data.setdefault(machine_id, {})
        if op == "art" and jeux.get(fichier, {}).get("op") == "add":
            return
        jeux[fichier] = {"op": op, "id": image, "title": nom}
        _save(settings, data)


def attentes(settings: Settings, machine_id: str) -> dict[str, dict]:
    """Demandes à faire au retour de ce client : {fichier: {op, id, title}}."""
    with _lock:
        return _load(settings).get(machine_id, {})


def oublier(settings: Settings, machine_id: str, fichier: str, ops: tuple[str, ...] = OPS) -> None:
    with _lock:
        data = _load(settings)
        if data.get(machine_id, {}).get(fichier, {}).get("op") in ops:
            del data[machine_id][fichier]
            _save(settings, data)


def renommer(settings: Settings, ancien: tuple[str, str], nouveau: tuple[str, str]) -> None:
    """Les demandes reportées suivent un jeu renommé ; (fichier, id d'image) avant et après."""
    with _lock:
        data = _load(settings)
        touches = [jeux for jeux in data.values() if ancien[0] in jeux]
        for jeux in touches:
            jeux[nouveau[0]] = {**jeux.pop(ancien[0]), "id": nouveau[1]}
        if touches:
            _save(settings, data)


# ------------------------------------------------------------------ sur un client

class _Images:
    """Images d'un jeu, cherchées une fois pour tous les clients, et seulement si l'un d'eux en a besoin."""

    def __init__(self, settings: Settings, info: ImageInfo):
        self.settings, self.info = settings, info
        self._trouvees: dict[str, bytes] | None = None
        self.soucis: list[str] = []

    def lues(self) -> dict[str, bytes]:
        if self._trouvees is None:
            arts, self.soucis = artset.images(self.settings, self.info)
            self._trouvees = {kind: art.path.read_bytes() for kind, art in arts.items()}
        return self._trouvees


def _envoyer_images(host: AgentHost, fichier: str, images: _Images) -> tuple[str, bool]:
    """(« done » ou « pending », au moins une image envoyée)."""
    state = "done"
    for kind, data in images.lues().items():
        if host.steam_art(fichier, kind, data).get("state") == "pending":
            state = "pending"
    return state, bool(images.lues())


def _manquantes(images: _Images) -> str:
    absentes = [LIBELLES[k] for k in artset.GENRES if k not in images.lues()]
    if not absentes:
        return ""
    raison = f" ({images.soucis[0]})" if images.soucis else ""
    return f", sans {', '.join(absentes)}{raison}"


def _agir(host: AgentHost, op: str, fichier: str, nom: str, images: _Images | None) -> str:
    """Fait la demande ; rend la phrase du résultat, sans le nom du client."""
    if op == "remove":
        reply = host.steam_remove(fichier)
        if not reply.get("removed"):
            return "pas dans Steam"
        return (_FERMETURE if reply.get("state") == "pending" else _FAIT)[op]
    assert images is not None
    etat_steam = host.steam(timeout=30)
    if not etat_steam.get("present"):
        raise SansSteam(str(etat_steam.get("error") or "Steam absent de cette machine"))
    connu = next((s for s in etat_steam.get("shortcuts") or [] if s.get("name") == fichier), None)
    if op == "add":
        if connu is not None and connu.get("pending") not in ("add", "remove"):
            return "déjà dans Steam : rien n'a changé"
        # Les images d'abord : sans elles le jeu est ajouté quand même, mais jamais à moitié sans le dire
        images.lues()
        ajoute = host.steam_add(fichier, nom)
        state, _ = _envoyer_images(host, fichier, images)
        state = "pending" if ajoute.get("state") == "pending" else state
        return (_FERMETURE if state == "pending" else _FAIT)[op] + _manquantes(images)
    if connu is None:
        raise ManagerError("pas dans Steam : l'ajouter d'abord")
    state, envoyees = _envoyer_images(host, fichier, images)
    if not envoyees:
        raise ManagerError("aucune image trouvée" + (f" : {images.soucis[0]}" if images.soucis else ""))
    return (_FERMETURE if state == "pending" else _FAIT)[op] + _manquantes(images)


def _ancien(exc: ManagerError) -> bool:
    return str(exc) == OLD_AGENT_MESSAGE


def _un(settings: Settings, machine_id: str, op: str, fichier: str, nom: str, info: ImageInfo | None,
        images: _Images | None, souple: bool = False) -> dict:
    """Une demande sur un client → {machine, machine_id, ok, message}. Injoignable ou lanceur ancien : gardée.
    `souple` : un client sans Steam n'est pas un échec."""
    try:
        label = str(find_machine(settings, machine_id)["name"])
    except KeyError:
        return {"machine": machine_id, "machine_id": machine_id, "ok": False, "message": "client inconnu"}
    row: dict[str, Any] = {"machine": label, "machine_id": machine_id, "ok": True}
    try:
        message = _agir(open_machine(settings, machine_id), op, fichier, nom, images)
    except (ManagerError, OSError) as exc:
        if isinstance(exc, AgentUnreachable) or (isinstance(exc, ManagerError) and _ancien(exc)):
            _reporter(settings, machine_id, op, fichier, info.id if info else "", nom)
            quand = "à son retour" if isinstance(exc, AgentUnreachable) else "quand son lanceur sera à jour"
            return {**row, "message": f"Steam : fait {quand}"}
        return {**row, "ok": souple and isinstance(exc, SansSteam), "message": f"Steam : {exc}"}
    oublier(settings, machine_id, fichier)
    return {**row, "message": message}


def ajouter(settings: Settings, info: ImageInfo, nom: str, machine_ids: list[str], op: str = "add",
            job: Job | None = None, souple: bool = False) -> list[dict]:
    """Ajoute un jeu au Steam de ces clients (`op` art : met ses images à jour) → une ligne par client.
    `souple` (case de l'installation) : un client sans Steam n'est pas un échec."""
    images, rows = _Images(settings, info), []
    for machine_id in dict.fromkeys(machine_ids):
        if job:
            job.check()
        rows.append(_un(settings, machine_id, op, info.path.name, nom or titre(info), info, images, souple))
    return rows


def retirer(settings: Settings, fichier: str, machine_ids: list[str], job: Job | None = None) -> list[dict]:
    """Retire un jeu (fichier « Jeu.wsquashfs » ou « Jeu.pc ») du Steam de ces clients."""
    rows = []
    for machine_id in dict.fromkeys(machine_ids):
        if job:
            job.check()
        rows.append(_un(settings, machine_id, "remove", fichier, "", None, None))
    return rows


def retirer_desinstalles(settings: Settings, fichier: str, rows: list[dict], job: Job | None = None) -> list[dict]:
    """Après une désinstallation : retire le raccourci des clients où elle a réussi. Rend les seules lignes à
    montrer (rien à dire quand le jeu n'était pas dans Steam, ou pour un client inconnu entre-temps)."""
    faits = [str(r.get("machine_id")) for r in rows if r.get("ok")]
    return [r for r in retirer(settings, fichier, faits, job) if r["message"] not in ("pas dans Steam", "client inconnu")]


def redemarrer(settings: Settings, machine_id: str) -> dict:
    """Ferme Steam, fait les demandes en attente, le laisse revenir → {closed, relaunch, managed_by}."""
    return open_machine(settings, machine_id, timeout=90).steam_restart()


# ------------------------------------------------------------------ retour d'un client

def catch_up(settings: Settings, machine_id: str) -> None:
    """Retour d'un client : demandes reportées, après les renommages et les désinstallations. Un ajout dont
    l'image a disparu de la bibliothèque est abandonné ; un échec passager est gardé."""
    from .. import library_index
    from .image_delete import _library_readable

    en_attente = attentes(settings, machine_id)
    if not en_attente or not _library_readable(settings):
        return
    for fichier, demande in en_attente.items():
        op, info = demande["op"], None
        if op != "remove":
            try:
                info = library_index.find_image(settings, str(demande.get("id") or ""))
            except HTTPException:
                oublier(settings, machine_id, fichier)
                continue
        images = _Images(settings, info) if info else None
        row = _un(settings, machine_id, op, fichier, str(demande.get("title") or ""), info, images)
        log.info("Steam de %s, %s : %s", row["machine"], fichier, row["message"])
        if not row["ok"]:
            # Pas de Steam, jeu désinstallé… : refus du client, pas une panne ; le rejouer ne changerait rien
            oublier(settings, machine_id, fichier)
        elif fichier in attentes(settings, machine_id):
            return                              # reparti, ou lanceur encore ancien : la suite attend aussi


# ------------------------------------------------------------------ tâche

def run_steam(settings: Settings, task: Task, job: Job) -> str:
    """Tâche « steam » : params {op: add | art | remove, machines, games: [{id, title}]}. Une ligne par jeu et par
    client dans params.result ; un échec fait échouer la tâche, les autres jeux sont faits."""
    from .. import library_index

    p = task.params
    op, machines, games = str(p.get("op")), [str(m) for m in p.get("machines") or []], list(p.get("games") or [])
    if op not in OPS:
        raise ManagerError(f"opération Steam inconnue : {op}")
    results: list[dict] = []
    for n, game in enumerate(games):
        job.check()
        image_id = str(game.get("id") or "")
        job.progress(f"{Path(image_id).stem} ({n + 1} / {len(games)})", n / max(1, len(games)))
        try:
            info = library_index.find_image(settings, image_id)
        except HTTPException:
            results.append({"machine": image_id, "machine_id": "", "ok": False, "message": "absent de la bibliothèque"})
            continue
        rows = (retirer(settings, info.path.name, machines, job) if op == "remove"
                else ajouter(settings, info, str(game.get("title") or ""), machines, op, job))
        for row in rows:
            job.log(f"{info.name}, {row['machine']} : {row['message']}")
            results.append({**row, "message": f"{info.name} : {row['message']}"} if len(games) > 1 else row)
    p["result"] = {"results": results}
    failed = [r for r in results if not r["ok"]]
    if failed:
        raise ManagerError(f"{len(failed)} échec(s) sur {len(results)} : {failed[0]['machine']} : {failed[0]['message']}")
    return f"{len(results)} opération(s) Steam réussie(s)"
