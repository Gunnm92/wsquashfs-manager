"""Images d'un jeu : affiche, bannière, fond, logo et icône (services/artset.py)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from ..deps import ImageDep, SettingsDep
from ..services import artset, sgdb

router = APIRouter()

Kind = Literal["cover", "banner", "hero", "logo", "icon"]


class Choices(BaseModel):
    choices: dict[Kind, str | None] = Field(min_length=1)       # clé d'un candidat ; null : automatique

    @field_validator("choices")
    @classmethod
    def _cles(cls, value: dict[str, str | None]) -> dict[str, str | None]:
        if any(key is not None and not artset.cle_valide(key) for key in value.values()):
            raise ValueError("clé d'image invalide (sgdb:<id> ou steam)")
        return value


@router.get("/api/image/artset")
def artset_list(info: ImageDep, settings: SettingsDep, kind: Kind = "cover",
                q: str | None = Query(None, max_length=sgdb.ALIAS_NOM_MAX), game_id: int | None = None):
    """Images proposées pour un type (SteamGridDB, puis Steam), celle du choix automatique (`auto`) et les
    choix en cours (`chosen`). `q`, `game_id` : nom et jeu SteamGridDB, mémorisés ; `q` vide : nom de l'image."""
    return artset.apercu(settings, info, kind, q, game_id)


@router.get("/api/image/artset/candidate")
def artset_candidate(info: ImageDep, settings: SettingsDep, kind: Kind, key: str, size: Literal["thumb", "full"] = "thumb"):
    """Image d'un candidat. 404 si la clé n'est pas dans la liste du jeu, 502 si le site ne répond pas."""
    if not artset.cle_valide(key):
        raise HTTPException(status_code=404, detail="clé d'image invalide")
    try:
        art = artset.candidat(settings, info, kind, key, size)
    except artset.ArtsetError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return FileResponse(art.path, media_type=art.media_type, headers={"Cache-Control": "private, max-age=3600"})


@router.put("/api/image/artset")
def artset_choose(info: ImageDep, settings: SettingsDep, body: Choices):
    """Enregistre les choix ({type: clé ou null}) ; les types absents ne changent pas. Rend les choix en
    cours et la version de l'affiche. Rien n'est écrit dans l'image."""
    try:
        chosen = artset.choisir(settings, info, {str(k): v for k, v in body.choices.items()})
    except artset.ArtsetError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return {"chosen": chosen, "art": artset.versions(settings).get(info.id, "")}
