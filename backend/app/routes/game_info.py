"""Onglet « Le jeu » de la fiche : résumé et informations (services/gameinfo.py)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..deps import ImageDep, SettingsDep
from ..services import gameinfo

router = APIRouter()


class Summary(BaseModel):
    text: str = Field(max_length=gameinfo.SUMMARY_MAX)          # vide : retour au résumé trouvé


class GameChoice(BaseModel):
    app_id: int | None = Field(ge=1, le=2**32)                  # None : aucun jeu Steam


@router.get("/api/image/info")
def game_info(info: ImageDep, settings: SettingsDep):
    """Résumé, identité, joueurs, langues et configuration requise. Steam est consulté si la réponse n'est
    pas en cache ; injoignable : `steam_error`, le reste est rendu."""
    return gameinfo.fiche(settings, info)


@router.put("/api/image/info/summary")
def game_info_summary(info: ImageDep, settings: SettingsDep, body: Summary):
    """Résumé écrit à la main, gardé par le manager (ni l'image ni gamelist.xml ne sont modifiés)."""
    gameinfo.saisir_resume(settings, info.id, body.text)
    return gameinfo.fiche(settings, info)


@router.get("/api/image/info/games")
def game_info_search(info: ImageDep, settings: SettingsDep, q: str = Query(min_length=1, max_length=gameinfo.QUERY_MAX)):
    """Jeux de Steam pour ce nom, à choisir. 409 si Steam est coupé dans les réglages, 502 s'il ne répond pas."""
    if not settings.game_info_online:
        raise HTTPException(status_code=409, detail="« Compléter avec Steam » est désactivé dans les réglages")
    try:
        return {"games": gameinfo.chercher(settings, q)}
    except gameinfo.SteamError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.put("/api/image/info/game")
def game_info_choose(info: ImageDep, settings: SettingsDep, body: GameChoice):
    """Jeu Steam retenu pour cette image (`app_id` null : aucun)."""
    gameinfo.choisir_jeu(settings, info.id, body.app_id)
    return gameinfo.fiche(settings, info)


@router.delete("/api/image/info/game")
def game_info_auto(info: ImageDep, settings: SettingsDep):
    """Retour au choix automatique."""
    gameinfo.jeu_automatique(settings, info.id)
    return gameinfo.fiche(settings, info)
