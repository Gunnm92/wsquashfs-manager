"""Jeux ajoutés au Steam des clients (services/steam.py) : tâche « steam », et redémarrage de Steam."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from .. import deps, library_index
from ..deps import QueueDep, SettingsDep
from ..services import steam
from ..services.agent import AgentUnreachable
from ..services.errors import ManagerError

router = APIRouter()


def titre_valide(value: str) -> str:
    """Nom affiché par Steam : « » (nom du jeu), ou un texte d'une ligne."""
    value = value.strip()
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        raise ValueError("nom invalide")
    return value


class SteamGame(BaseModel):
    id: str = Field(min_length=1, max_length=1024)                 # identifiant <système>/<nom>
    title: str = Field("", max_length=steam.TITRE_MAX)             # « » : nom du jeu

    _titre = field_validator("title")(titre_valide)


class SteamRequest(BaseModel):
    op: Literal["add", "art", "remove"]
    games: list[SteamGame] = Field(min_length=1, max_length=2000)     # toute la ludothèque d'un coup
    machines: list[str] = Field(min_length=1, max_length=20)


@router.post("/api/steam")
def steam_submit(settings: SettingsDep, queue: QueueDep, body: SteamRequest):
    """Une tâche « steam » pour tous les jeux et clients cochés : ajouter (`add`, avec les images), mettre les
    images à jour (`art`) ou retirer (`remove`). Un jeu déjà dans Steam n'est pas modifié par `add`."""
    if len({g.id for g in body.games}) != len(body.games):
        raise HTTPException(status_code=422, detail="jeu en double")
    if len(set(body.machines)) != len(body.machines):
        raise HTTPException(status_code=422, detail="client en double")
    infos = [library_index.find_image(settings, g.id) for g in body.games]
    for info in infos:
        if info.path.suffix not in (".wsquashfs", ".pc"):
            raise HTTPException(status_code=422, detail=f"{info.name} : seuls les .wsquashfs et les dossiers .pc vont dans Steam")
    for machine_id in body.machines:
        deps.saves_machine(settings, machine_id)
    what = infos[0].name if len(infos) == 1 else f"{len(infos)} jeux"
    title = {"add": f"Ajouter {what} à Steam", "art": f"Images de {what} dans Steam", "remove": f"Retirer {what} de Steam"}[body.op]
    params = {"op": body.op, "machines": body.machines, "games": [g.model_dump() for g in body.games]}
    return {"task": queue.submit("steam", None, None, params, f"{title} ({len(body.machines)} client(s))").id}


@router.post("/api/steam/machines/{machine_id}/restart")
def steam_restart(settings: SettingsDep, machine_id: str):
    """Ferme Steam sur ce client, fait les ajouts en attente et le laisse revenir. 409 : jeu en cours, ou refus de
    l'agent (son message) ; 502 : client injoignable."""
    deps.saves_machine(settings, machine_id)
    try:
        return steam.redemarrer(settings, machine_id)
    except AgentUnreachable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ManagerError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
