"""Installation des images sur les clients associés et désinstallation (tâches « install »
de la file, résultat par machine dans task.params.result)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from .. import deps, library_index
from ..deps import QueueDep, SettingsDep
from ..services import install as install_svc
from ..services.agent import AgentRejected, AgentUnreachable
from ..services.errors import ManagerError
from ..services.install import valid_name
from ..services.steam import TITRE_MAX
from ..services.tasks import TaskConflict
from .steam import titre_valide

router = APIRouter()


class InstallIds(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=50)           # identifiants <système>/<nom>
    machines: list[str] = Field(min_length=1, max_length=20)
    steam: bool = False                                           # ajouter ensuite à Steam, avec les images
    steam_title: str = Field("", max_length=TITRE_MAX)      # nom affiché (une seule image) ; « » : nom du jeu

    _titre = field_validator("steam_title")(titre_valide)


class UninstallNames(BaseModel):
    names: list[str] = Field(min_length=1, max_length=50)         # « Jeu.wsquashfs »
    machines: list[str] = Field(min_length=1, max_length=20)
    steam: bool = False                                           # retirer aussi le raccourci Steam et ses images


class InstallDir(BaseModel):
    dir: str = Field(max_length=1024)                              # « » : dossier deviné


@router.get("/api/install/status")
def install_status(settings: SettingsDep, refresh: bool = False):
    """Par machine : joignable, dossier des jeux, espace libre, jeux et envois partiels. `refresh` :
    ouverture d'une page ou action ; sans lui (relecture périodique), les clients ne relisent pas
    leurs autres systèmes."""
    return install_svc.status(settings, refresh=refresh)


@router.post("/api/install")
def install_submit(settings: SettingsDep, queue: QueueDep, body: InstallIds):
    """Une tâche « install » par image, vers les clients cochés. Une image déjà en
    tâche active : 409 (rien n'est soumis)."""
    if len(set(body.ids)) != len(body.ids):
        raise HTTPException(status_code=422, detail="image en double")
    if len(set(body.machines)) != len(body.machines):
        raise HTTPException(status_code=422, detail="client en double")
    infos = [library_index.find_image(settings, image_id) for image_id in body.ids]
    for info in infos:
        if not valid_name(info.path.name):
            raise HTTPException(status_code=422, detail="seules les images .wsquashfs s'installent")
    targets = [deps.saves_machine(settings, machine_id) for machine_id in body.machines]
    for info in infos:
        if queue.active_for(info.id):
            raise HTTPException(status_code=409, detail=f"une tâche est déjà en attente ou en cours pour {info.id}")
    where = f"{len(targets)} client(s)"
    tasks = []
    for info in infos:
        params: dict = {"op": "install", "machines": body.machines}
        if body.steam:
            params["steam"] = body.steam_title if len(infos) == 1 else ""
        try:
            task = queue.submit("install", info.id, info.path, params, f"installer {info.path.name} sur {where}")
        except TaskConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        tasks.append(task.id)
    return {"tasks": tasks}


@router.post("/api/uninstall")
def uninstall_submit(settings: SettingsDep, queue: QueueDep, body: UninstallNames):
    """Une tâche « install » (op uninstall) par nom de jeu, sur les clients cochés."""
    if len(set(body.names)) != len(body.names):
        raise HTTPException(status_code=422, detail="jeu en double")
    for name in body.names:
        if not valid_name(name):
            raise HTTPException(status_code=422, detail=f"nom d'image invalide : {name}")
    if len(set(body.machines)) != len(body.machines):
        raise HTTPException(status_code=422, detail="client en double")
    targets = [deps.saves_machine(settings, machine_id) for machine_id in body.machines]
    where = f"{len(targets)} client(s)"
    tasks = []
    for name in body.names:
        params = {"op": "uninstall", "name": name, "machines": body.machines, **({"steam": True} if body.steam else {})}
        tasks.append(queue.submit("install", None, None, params, f"désinstaller {name} de {where}").id)
    return {"tasks": tasks}


@router.post("/api/install/machines/{machine_id}/dir")
def install_set_dir(settings: SettingsDep, machine_id: str, body: InstallDir):
    """Dossier des jeux du client (« » : le dossier deviné). 400 : refusé par l'agent
    (hors du HOME, inexistant), son message relayé ; 502 : client injoignable."""
    deps.saves_machine(settings, machine_id)
    try:
        return install_svc.set_dir(settings, machine_id, body.dir)
    except AgentRejected as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (AgentUnreachable, ManagerError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
