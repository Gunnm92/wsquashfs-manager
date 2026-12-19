"""Les cinq images d'un jeu : affiche, bannière, fond, logo et icône.

Elles sont choisies dans la fiche, ou prises automatiquement. L'affiche sert aux tuiles de la
bibliothèque ; les cinq sont envoyées au Steam d'un client avec le raccourci du jeu (services/steam.py).
Rien n'est écrit dans l'image `.wsquashfs` : l'icône intégrée reste l'affaire de services/art_choice.py.

Candidats d'un type, dans cet ordre (le premier est le choix automatique) :
- SteamGridDB (`sgdb:<id>`) : auteurs préférés, puis note décroissante ;
- image officielle de Steam (`steam`), si le jeu est reconnu (services/gameinfo.py).

Choix : `<state_dir>/art/choices.json`, par id d'image ; fichiers dans `<state_dir>/art/set`, PNG ou
JPEG seulement (Steam ne lit ni WebP ni les icônes Windows à coup sûr).

Sécurité : la requête ne donne qu'une clé, jamais une adresse ; une image n'est téléchargée que
depuis la liste des candidats du jeu.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from ..config import Settings
from ..models import ImageInfo
from . import art_choice, gameinfo, sgdb
from . import artwork as _art
from .durable import write_atomic

LISTE_TTL = 300                     # s : candidats d'un jeu gardés en mémoire
TAILLE_MAX = 16 << 20               # octets : au-delà, réencodée en JPEG (limite de l'agent)
COTE_MAX = 4096                     # px : une image plus grande est réduite


@dataclass(frozen=True)
class Genre:
    """Type d'image : sa route SteamGridDB et ses filtres."""
    route: str
    params: dict[str, str]


_SANS = {"types": "static", "nsfw": "false", "humor": "false", "epilepsy": "false"}
GENRES = {
    "cover": Genre("grids", sgdb.COVER_PARAMS),
    "banner": Genre("grids", {"dimensions": "920x430,460x215", **_SANS}),
    "hero": Genre("heroes", _SANS),
    "logo": Genre("logos", _SANS),
    "icon": Genre("icons", _SANS),
}
_CLE = re.compile(r"sgdb:\d{1,15}|steam")

_listes: dict[str, tuple[float, tuple]] = {}
_garde = threading.Lock()


class ArtsetError(Exception):
    """Image introuvable (`status` 404) ou indisponible (502)."""

    def __init__(self, message: str, status: int = 404):
        super().__init__(message)
        self.status = status


def cle_valide(key: str) -> bool:
    return bool(_CLE.fullmatch(key))


def oublier() -> None:
    """Actualiser : les candidats sont redemandés à la prochaine ouverture."""
    with _garde:
        _listes.clear()


# ------------------------------------------------------------------ choix gardés

def _base(settings: Settings) -> Path:
    return settings.state_dir / "art"


def _choix(settings: Settings) -> dict[str, dict[str, dict]]:
    try:
        data = json.loads((_base(settings) / "choices.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: {g: c for g, c in v.items() if g in GENRES and isinstance(c, dict)}
            for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _ecrire_choix(settings: Settings, data: dict) -> None:
    path = _base(settings) / "choices.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")


def choisi(settings: Settings, image_id: str, kind: str) -> _art.Artwork | None:
    """Image choisie à la main, None sans choix (ou si son fichier a disparu)."""
    return _fichier(settings, _choix(settings).get(image_id, {}).get(kind))


def _fichier(settings: Settings, entree: dict | None) -> _art.Artwork | None:
    nom = entree.get("file") if entree else None
    if not isinstance(nom, str) or Path(nom).name != nom:
        return None
    path = _base(settings) / "set" / nom
    media = {".png": "image/png", ".jpg": "image/jpeg"}.get(path.suffix)
    return _art.Artwork(path, media, "chosen") if media and path.is_file() else None


def versions(settings: Settings) -> dict[str, str]:
    """{id: empreinte de l'affiche choisie} : l'adresse de la tuile change avec le choix."""
    return {k: hashlib.sha1(str(v["cover"].get("file")).encode()).hexdigest()[:8]
            for k, v in _choix(settings).items() if "cover" in v}


def renommer(settings: Settings, ancien: str, nouveau: str) -> None:
    """Les choix suivent l'image renommée."""
    with _garde:
        data = _choix(settings)
        if ancien == nouveau or ancien not in data:
            return
        data[nouveau] = data.pop(ancien)
        _ecrire_choix(settings, data)


# ------------------------------------------------------------------ candidats

def _sgdb_liste(settings: Settings, kind: str, titre: str, gid: int | None) -> tuple:
    """(jeu, jeux trouvés, images triées, erreur), gardé LISTE_TTL secondes (sauf erreur)."""
    if not settings.sgdb_api_key or not titre:
        return None, [], [], None
    cle = f"{kind}|{titre.lower()}|{gid}|{','.join(settings.sgdb_authors)}"
    with _garde:
        garde = _listes.get(cle)
    if garde is not None and time.time() - garde[0] < LISTE_TTL:
        return garde[1]
    genre = GENRES[kind]
    try:
        jeu, jeux, images = sgdb.images_candidates(settings, titre, gid, genre.route, genre.params)
    except sgdb.SgdbError as exc:
        return None, [], [], str(exc)
    result = (jeu, jeux, images, None)
    with _garde:
        _listes[cle] = (time.time(), result)
    return result


def _entrees(settings: Settings, info: ImageInfo, kind: str, titre: str, gid: int | None) -> tuple:
    """(entrées avec leurs adresses, jeu, jeux, erreur SteamGridDB, erreur Steam)."""
    jeu, jeux, images, erreur = _sgdb_liste(settings, kind, titre, gid)
    entrees: list[dict[str, Any]] = []
    for image in images:
        image_id = image.get("id")
        if type(image_id) is not int or not isinstance(image.get("url"), str):
            continue
        auteur = image.get("author") if isinstance(image.get("author"), dict) else {}
        entrees.append({"key": f"sgdb:{image_id}", "source": "sgdb", "author": str(auteur.get("name") or "") or None,
                        "score": image.get("score"), "width": image.get("width"), "height": image.get("height"),
                        "urls": {"thumb": str(image.get("thumb") or image["url"]), "full": image["url"]}})
    steam_erreur = ""
    try:
        officielle = gameinfo.images_officielles(settings, info).get(kind)
    except gameinfo.SteamError as exc:
        officielle, steam_erreur = None, str(exc)
    if officielle:
        entrees.append({"key": "steam", "source": "steam", "author": None, "score": None, "width": None, "height": None,
                        "urls": {"thumb": officielle, "full": officielle}})
    return entrees, jeu, jeux, erreur, steam_erreur


def _telecharger(settings: Settings, kind: str, entree: dict, size: str) -> _art.Artwork:
    """Image d'un candidat, en cache par adresse."""
    url = entree["urls"][size]
    nom = hashlib.sha1(url.encode()).hexdigest()
    try:
        return sgdb.fichier_cache(settings, f"candidates-{GENRES[kind].route}", nom, url)
    except sgdb.SgdbError as exc:
        raise ArtsetError(str(exc), 502) from exc


def apercu(settings: Settings, info: ImageInfo, kind: str, q: str | None = None, game_id: int | None = None) -> dict:
    """Candidats d'un type et choix en cours. `q` et `game_id` : nom et jeu SteamGridDB, mémorisés comme
    dans l'aperçu de l'icône intégrée (même nom de recherche pour toutes les images du jeu)."""
    cible = art_choice.Cible(info.id, info.path, dossier=info.kind == "folder")
    if q is not None and not q.strip():
        sgdb.oublier_alias(settings, info.id)
        q, game_id = None, None
    titre, gid = art_choice.requete(settings, cible, q, game_id)
    entrees, jeu, jeux, erreur, steam_erreur = _entrees(settings, info, kind, titre, gid)
    if (q is not None or game_id is not None) and jeu is not None:
        sgdb.memoriser_alias(settings, info.id, titre, jeu)
        art_choice.oublier()
    choix = _choix(settings).get(info.id, {})
    alias = sgdb.alias_de(settings, info.id)
    return {"kind": kind, "sgdb_configured": bool(settings.sgdb_api_key), "game": jeu, "games": jeux,
            "query": titre, "default_query": cible.defaut(), "alias": alias,
            "candidates": [{k: v for k, v in e.items() if k != "urls"} for e in entrees],
            "auto": entrees[0]["key"] if entrees else None,
            "chosen": {g: c.get("key") for g, c in choix.items()},
            "sgdb_error": erreur, "steam_error": steam_erreur}


def _trouver(settings: Settings, info: ImageInfo, kind: str, key: str) -> dict:
    cible = art_choice.Cible(info.id, info.path, dossier=info.kind == "folder")
    entrees, _jeu, _jeux, erreur, steam_erreur = _entrees(settings, info, kind, *art_choice.requete(settings, cible))
    entree = next((e for e in entrees if e["key"] == key), None)
    if entree is None:
        panne = steam_erreur if key == "steam" else erreur
        raise ArtsetError(panne, 502) if panne else ArtsetError("image inconnue pour ce jeu")
    return entree


def candidat(settings: Settings, info: ImageInfo, kind: str, key: str, size: str) -> _art.Artwork:
    """Fichier d'un candidat (`size` « thumb » ou « full »). Le choix en cours est rendu même s'il n'est
    plus proposé (jeu de recherche changé depuis)."""
    actuel = _choix(settings).get(info.id, {}).get(kind)
    if actuel and actuel.get("key") == key and (art := _fichier(settings, actuel)) is not None:
        return art
    return _telecharger(settings, kind, _trouver(settings, info, kind, key), size)


# ------------------------------------------------------------------ fichier final

def convertir(data: bytes) -> tuple[bytes, str]:
    """(octets, extension) en PNG ou JPEG : tel quel si possible, sinon réencodé ; jamais plus de
    TAILLE_MAX octets. Lève ArtsetError si ce n'est pas une image."""
    fmt = sgdb.format_image(data)
    try:
        with Image.open(io.BytesIO(data)) as img:
            if fmt and fmt[0] in (".png", ".jpg") and len(data) <= TAILLE_MAX and max(img.size) <= COTE_MAX:
                return data, fmt[0]
            img.load()                                  # icône Windows : Pillow prend la plus grande
            out = img.convert("RGBA") if "A" in img.getbands() or "transparency" in img.info else img.convert("RGB")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ArtsetError("image illisible", 502) from exc
    out.thumbnail((COTE_MAX, COTE_MAX))
    tampon = io.BytesIO()
    out.save(tampon, "PNG")
    if len(tampon.getvalue()) <= TAILLE_MAX:
        return tampon.getvalue(), ".png"
    tampon = io.BytesIO()
    out.convert("RGB").save(tampon, "JPEG", quality=90)
    return tampon.getvalue(), ".jpg"


def _finir(settings: Settings, art: _art.Artwork) -> _art.Artwork:
    """Copie définitive d'une image téléchargée, nommée d'après son contenu."""
    data, ext = convertir(art.path.read_bytes())
    dossier = _base(settings) / "set"
    dossier.mkdir(parents=True, exist_ok=True)
    path = dossier / f"{hashlib.sha1(data).hexdigest()}{ext}"
    if not path.is_file():
        write_atomic(path, data)
    return _art.Artwork(path, "image/png" if ext == ".png" else "image/jpeg", "chosen")


def choisir(settings: Settings, info: ImageInfo, choix: dict[str, str | None]) -> dict[str, str | None]:
    """Enregistre le choix de chaque type (None : automatique). Toutes les images sont téléchargées
    avant d'enregistrer : un échec ne change rien."""
    actuels = _choix(settings).get(info.id, {})
    nouveaux: dict[str, dict | None] = {}
    for kind, key in choix.items():
        if key is None:
            nouveaux[kind] = None
        elif actuels.get(kind, {}).get("key") != key or _fichier(settings, actuels.get(kind)) is None:
            entree = _trouver(settings, info, kind, key)
            art = _finir(settings, _telecharger(settings, kind, entree, "full"))
            nouveaux[kind] = {"key": key, "file": art.path.name, "author": entree["author"], "date": time.time()}
    with _garde:
        data = _choix(settings)
        garde = {g: c for g, c in {**data.get(info.id, {}), **nouveaux}.items() if c is not None}
        data.pop(info.id, None)
        if garde:
            data[info.id] = garde
        _ecrire_choix(settings, data)
        _purger(settings, data)
    return {g: c["key"] for g, c in garde.items()}


def _purger(settings: Settings, data: dict) -> None:
    """Fichiers qu'aucun choix n'utilise plus, gardés un jour (un envoi vers un client peut les lire)."""
    utiles = {c.get("file") for v in data.values() for c in v.values()}
    for path in (_base(settings) / "set").glob("*.*"):
        try:
            if path.name not in utiles and time.time() - path.stat().st_mtime > 86400:
                path.unlink()
        except OSError:
            continue


def images(settings: Settings, info: ImageInfo) -> tuple[dict[str, _art.Artwork], list[str]]:
    """Les images à envoyer à Steam : le choix, sinon le premier candidat dont le fichier est lisible.
    (trouvées par type, problèmes rencontrés) ; un type sans image est absent, jamais une exception."""
    cible = art_choice.Cible(info.id, info.path, dossier=info.kind == "folder")
    titre, gid = art_choice.requete(settings, cible)
    out: dict[str, _art.Artwork] = {}
    soucis: list[str] = []
    for kind in GENRES:
        if (art := choisi(settings, info.id, kind)) is not None:
            out[kind] = art
            continue
        entrees, _jeu, _jeux, erreur, steam_erreur = _entrees(settings, info, kind, titre, gid)
        soucis += [e for e in (erreur, steam_erreur) if e and e not in soucis]
        for entree in entrees[:3]:
            try:
                out[kind] = _finir(settings, _telecharger(settings, kind, entree, "full"))
                break
            except (ArtsetError, OSError) as exc:
                soucis.append(str(exc))
    return out, soucis
