"""Bibliothèque : liste des images, récupération des images abîmées (recovery) et
illustrations de l'image (aperçu des candidats compris)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import library_index
from ..deps import ImageDep, QueueDep, SettingsDep
from ..models import ImageInfo
from ..services import art_choice, artset, gameinfo, scan, sgdb
from ..services.artwork import embedded_cover, es_artwork, forget_embedded_misses
from ..services.durable import restore
from ..services.errors import ManagerError
from ..services.rebuild import undo_edit
from ..services.sgdb import forget_sgdb_misses

router = APIRouter()


@router.get("/api/library", response_model=list[ImageInfo])
def library(settings: SettingsDep, queue: QueueDep, refresh: bool = False, saves: bool = False):
    """Ludothèque : toutes les images des dossiers roms/, avec cache. `refresh` : contenu des
    images relu ; `saves` : taille des sauvegardes recalculée (Actualiser), sans relire les images."""
    if saves:
        scan.forget_saves()
    arts = artset.versions(settings)
    return [library_index.with_task_state(queue, info, arts) for info in library_index.refresh_library(settings, force=refresh)]


@router.get("/api/recovery")
def recovery(settings: SettingsDep, queue: QueueDep):
    """Images absentes ou illisibles dont l'ancienne version (.old) est saine."""
    return [d for d in scan.find_damaged(settings) if not queue.active_for(d["id"])]


class RecoveryRestore(BaseModel):
    old: str


@router.post("/api/recovery/restore")
def recovery_restore(settings: SettingsDep, queue: QueueDep, body: RecoveryRestore):
    """Remet l'ancienne version d'une image abîmée (seulement une image
    signalée par /api/recovery)."""
    damaged = {d["old"]: d for d in recovery(settings, queue)}
    if body.old not in damaged:
        raise HTTPException(status_code=404, detail="rien à remettre pour ce fichier")
    image = Path(damaged[body.old]["image"])
    if image.exists() and scan.image_in_use(image):
        raise HTTPException(status_code=409, detail="jeu en cours")
    if body.old.endswith(".sb-old"):
        try:
            undo_edit(image)            # édition en place défaite : superbloc remis
        except ManagerError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    else:
        restore(Path(body.old), image)
    library_index.refresh_library(settings, force=False)
    return {"restored": str(image)}


@router.post("/api/image/art/forget")
def image_art_forget(settings: SettingsDep):
    """Actualiser : les absences (SteamGridDB, illustration intégrée, jeu introuvable sur Steam)
    sont revalidées au prochain affichage."""
    forget_sgdb_misses(settings)
    forget_embedded_misses(settings)
    gameinfo.oublier_absences(settings)
    art_choice.oublier()
    artset.oublier()
    return {"ok": True}


@router.get("/api/image/art")
def image_art(info: ImageDep, settings: SettingsDep, kind: Literal["cover", "icon"] = "icon"):
    """Illustration d'une image selon la vue :
    - `icon` (vue liste) : l'illustration intégrée à l'image (`.wsquashfs/cover`, l'icône) ;
    - `cover` (tuiles de la bibliothèque) : l'affiche choisie, sinon celle de SteamGridDB en cache dans l'appdata
      (téléchargée au premier affichage, absence mémorisée), sinon la jaquette
      d'EmulationStation, sinon l'illustration intégrée.
    Un dossier de jeu (`*.pc`) n'a pas de cache HTTP durable : son fichier peut changer à tout moment.
    404 si rien n'est trouvé."""
    art = None
    if kind == "cover":
        art = (artset.choisi(settings, info.id, "cover")
               or sgdb.sgdb_artwork(settings, info.path, "cover", info.id)
               or es_artwork(info.path))
    if art is None:
        art = embedded_cover(settings, info.path)
    if art is None:
        raise HTTPException(status_code=404, detail="aucune illustration")
    cache = "private, no-cache" if info.path.is_dir() else "private, max-age=3600"
    return FileResponse(art.path, media_type=art.media_type,
                        headers={"X-Art-Kind": art.kind, "Cache-Control": cache})


@router.get("/api/image/art/candidates")
def image_art_candidates(info: ImageDep, settings: SettingsDep, q: str | None = Query(None, max_length=sgdb.ALIAS_NOM_MAX),
                         game_id: int | None = None):
    """Aperçu du remplacement de l'illustration : candidats (SteamGridDB, jaquette
    d'EmulationStation, icône de l'exécutable) et illustration intégrée actuelle. Aucune
    modification d'illustration. `q` : chercher sous un autre nom (mémorisé pour ce jeu ;
    vide : revenir au nom de l'image) ; `game_id` : jeu SteamGridDB choisi parmi `games`.
    Voir services/art_choice.py."""
    return art_choice.apercu(settings, art_choice.Cible(info.id, info.path), q, game_id)


@router.delete("/api/image/art/alias")
def image_art_alias_reset(info: ImageDep, settings: SettingsDep):
    """Revenir au nom de l'image pour la recherche SteamGridDB (nom mémorisé effacé)."""
    sgdb.oublier_alias(settings, info.id)
    art_choice.oublier()
    return {"ok": True}


@router.get("/api/image/art/candidate")
def image_art_candidate(info: ImageDep, settings: SettingsDep, key: str, size: Literal["thumb", "full"] = "thumb"):
    """Image d'un candidat de l'aperçu. Clé inconnue pour cette image : 404 ; SteamGridDB
    injoignable ou clé refusée : 502. Seules les adresses de la liste de l'image sont suivies."""
    try:
        art = art_choice.candidat_fichier(settings, art_choice.Cible(info.id, info.path),
                                          key, size)
    except art_choice.CandidatError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return FileResponse(art.path, media_type=art.media_type,
                        headers={"X-Art-Kind": art.kind, "Cache-Control": "private, max-age=3600"})
