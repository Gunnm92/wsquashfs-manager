"""Ce qu'est un jeu : résumé (en français si possible), genres, dates, joueurs, langues, configuration requise.

Sources, sans jamais rien écrire dans les images ni dans la ludothèque :
- le résumé saisi par l'utilisateur ;
- `gamelist.xml` du dossier du système (EmulationStation, rempli par RomM), seulement si son titre va
  avec le nom du fichier : les outils qui le remplissent confondent les épisodes (« Tekken 8 » → Tekken 7) ;
- l'API publique du magasin Steam, en français, sans clé. Seul le nom du jeu (ou son numéro) y est envoyé,
  à l'ouverture de la fiche, sur l'onglet « Le jeu » ; réglage `game_info_online` pour couper.

Le jeu Steam est, dans l'ordre : celui choisi par l'utilisateur, celui du numéro lu dans l'image, celui
dont le titre est identique. Un titre approchant n'est jamais pris seul : il est proposé (`chercher`).

Dans `<state_dir>/gameinfo` : `user.json` (saisies et choix, par id d'image), `app-<numéro>.json` et
`find-<sha1 du titre>.json` (cache de Steam). Erreur réseau : rien n'est mis en cache, l'ancien contenu
reste servi, et plus aucun appel pendant GRACE secondes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from ..models import ImageInfo
from .autorun import normalize_path
from .durable import write_atomic
from .saves import game_name
from .sgdb import nettoyer_titre

API_URL = "https://store.steampowered.com"
PAGE_URL = "https://store.steampowered.com/app/{}/"
ASSETS_API = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1"
ASSETS_URL = "https://shared.fastly.steamstatic.com/store_item_assets/"
ICON_URL = "https://shared.fastly.steamstatic.com/community_assets/images/apps/{}/{}.jpg"
TIMEOUT = 15                      # s
APP_TTL = 30 * 86400              # s : fiche d'un jeu redemandée après ce délai
MISS_TTL = 7 * 86400              # s : jeu introuvable, redemandé après ce délai
GRACE = 300                       # s : sans appel après une erreur réseau ou un refus (trop de demandes)
SUMMARY_MAX = 10_000              # caractères d'un résumé saisi
QUERY_MAX = 200
RESULTS_MAX = 10
GAMELISTS_MAX = 16                # gamelist.xml gardés en mémoire

# Bouchon des tests (httpx.MockTransport) : None en production
TRANSPORT: httpx.BaseTransport | None = None

log = logging.getLogger(__name__)
_down_until = 0.0
_net_lock = threading.Lock()        # une demande à Steam à la fois
_user_lock = threading.Lock()
_lists_lock = threading.Lock()
_lists: dict[Path, tuple[tuple[int, int], dict[str, dict[str, str]]]] = {}


class SteamError(Exception):
    """Steam injoignable, refus ou réponse illisible : rien n'est mis en cache."""


# ------------------------------------------------------------------ titres

_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9",
          "x": "10", "xi": "11", "xii": "12", "xiii": "13", "xiv": "14", "xv": "15", "xvi": "16"}


def mots(titre: str) -> list[str]:
    """Mots d'un titre, comparables : sans parenthèses, ™, accents ni ponctuation ; chiffres romains en
    chiffres, « & » en « and », lettre et numéro collés séparés (« R2 » → « r », « 2 »)."""
    titre = re.sub("[™®©]", "", nettoyer_titre(titre)).replace("&", " and ")
    plat = unicodedata.normalize("NFKD", titre).encode("ascii", "ignore").decode().lower()
    plat = re.sub(r"['’`]", "", plat)
    return [_ROMAN.get(m, str(int(m)) if m.isdigit() else m) for m in re.findall(r"[a-z]+|\d+", plat)]


def meme_titre(a: str, b: str) -> bool:
    x, y = "".join(mots(a)), "".join(mots(b))
    return bool(x) and x == y


def titres_compatibles(a: str, b: str) -> bool:
    """Le même jeu, à un sous-titre près : mêmes numéros, et les mots de l'un sont tous dans l'autre."""
    if meme_titre(a, b):
        return True
    x, y = mots(a), mots(b)
    nx, ny = sorted(m for m in x if m.isdigit()), sorted(m for m in y if m.isdigit())
    lx, ly = {m for m in x if not m.isdigit()}, {m for m in y if not m.isdigit()}
    return bool(lx and ly) and nx == ny and (lx <= ly or ly <= lx)


def requete(titre: str) -> str:
    """Nom envoyé à Steam : sa recherche ne trouve rien avec « - » ou « ™ »."""
    titre = re.sub("[™®©]", "", nettoyer_titre(titre))
    return " ".join(re.sub(r"[^\w'’&.+!]+|_", " ", titre).split())[:QUERY_MAX]


# ------------------------------------------------------------------ texte

_FR = frozenset(("le", "la", "les", "des", "une", "un", "et", "vous", "dans", "est", "du", "en", "pour", "avec", "sur", "votre",
                 "vos", "aux", "au", "qui", "que", "ce", "cette", "son", "ses", "par"))
_EN = frozenset(("the", "and", "of", "you", "is", "with", "in", "to", "an", "for", "your", "on", "from", "are", "this", "that",
                 "as", "by", "its", "it", "will"))


def langue(texte: str) -> str:
    """« fr », « en » ou « autre », d'après les mots courants : Steam renvoie le texte anglais, sans le
    dire, quand l'éditeur n'a pas traduit."""
    tous = re.findall(r"[a-zà-öø-ÿœ]+", texte.lower())
    fr, en = sum(m in _FR for m in tous), sum(m in _EN for m in tous)
    if fr > en or (fr == en and re.search("[éèêàçùœ]", texte.lower())):
        return "fr"
    return "en" if re.search("[a-z]{3}", texte.lower()) and len(tous) > 2 else "autre"


class _Texte(HTMLParser):
    """HTML de Steam réduit à son texte : une ligne par bloc, ni balise ni script."""

    BLOCS = frozenset({"br", "li", "p", "div", "h1", "h2", "h3", "ul", "tr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.morceaux: list[str] = []
        self.muet = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.muet += 1
        elif tag in self.BLOCS:
            self.morceaux.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.muet = max(0, self.muet - 1)
        elif tag in self.BLOCS:
            self.morceaux.append("\n")

    def handle_data(self, data):
        if not self.muet:
            self.morceaux.append(data)


def lignes(html: object) -> list[str]:
    if not isinstance(html, str):
        return []
    parser = _Texte()
    parser.feed(html)
    parser.close()
    return [ligne for brut in "".join(parser.morceaux).split("\n") if (ligne := " ".join(brut.split()))]


# ------------------------------------------------------------------ gamelist.xml

_GENRES = {"action": "Action", "adventure": "Aventure", "arcade": "Arcade", "compilation": "Compilation",
           "fighting": "Combat", "hack and slash/beat 'em up": "Beat'em up", "indie": "Indépendant",
           "music": "Musique", "pinball": "Flipper", "platform": "Plateforme", "point-and-click": "Pointer-cliquer",
           "puzzle": "Réflexion", "quiz/trivia": "Quiz", "racing": "Course", "real time strategy (rts)": "Stratégie en temps réel",
           "role-playing (rpg)": "Jeu de rôle", "shooter": "Tir", "simulator": "Simulation", "sport": "Sport",
           "strategy": "Stratégie", "tactical": "Tactique", "turn-based strategy (tbs)": "Stratégie au tour par tour",
           "visual novel": "Roman visuel", "card & board game": "Cartes et plateau"}
_CHAMPS = ("name", "desc", "genre", "developer", "publisher", "releasedate", "rating", "players")
_MOIS = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc.")


def _gamelist(path: Path) -> dict[str, dict[str, str]]:
    """Jeux d'un gamelist.xml par nom de fichier ; {} s'il est absent ou illisible. Relu quand il change."""
    try:
        stat = path.stat()
    except OSError:
        return {}
    signature = (stat.st_mtime_ns, stat.st_size)
    with _lists_lock:
        connu = _lists.get(path)
        if connu is not None and connu[0] == signature:
            return connu[1]
    jeux: dict[str, dict[str, str]] = {}
    try:
        for game in ET.parse(path).getroot().iter("game"):
            nom = normalize_path(game.findtext("path") or "")
            if nom:
                jeux.setdefault(nom, {c: v for c in _CHAMPS if (v := (game.findtext(c) or "").strip())})
    except (ET.ParseError, OSError) as exc:
        log.warning("gamelist.xml illisible (%s) : %s", path, exc)
        jeux = {}
    with _lists_lock:
        if len(_lists) >= GAMELISTS_MAX and path not in _lists:
            _lists.pop(next(iter(_lists)))
        _lists[path] = (signature, jeux)
    return jeux


def fiche_locale(image: Path) -> dict[str, str]:
    """Entrée de gamelist.xml de l'image, à défaut celle de l'autre forme du jeu (image ou dossier `.pc`)."""
    jeux = _gamelist(image.parent / "gamelist.xml")
    for nom in (image.name, f"{game_name(image.name)}.wsquashfs", f"{game_name(image.name)}.pc"):
        if (fiche := jeux.get(normalize_path(nom))) is not None:
            return fiche
    return {}


def _date_locale(brut: str) -> str:
    """« 20200917T000000 » → « 17 sept. 2020 » ; le 1er janvier et le 31 décembre ne disent que l'année."""
    m = re.match(r"(\d{4})(\d\d)(\d\d)", brut)
    if not m or not 1 <= int(m[2]) <= 12 or int(m[1]) < 1950:
        return ""
    if m[2] + m[3] in ("0101", "1231"):
        return m[1]
    return f"{int(m[3])} {_MOIS[int(m[2]) - 1]} {m[1]}"


def _champs_locaux(fiche: dict[str, str]) -> dict[str, Any]:
    joueurs = fiche.get("players", "")
    m = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", joueurs)
    if m:
        bas, haut = int(m[1]), int(m[2] or m[1])
        joueurs = "1 joueur" if haut <= 1 else f"{bas} à {haut} joueurs" if bas < haut else f"{haut} joueurs"
    try:
        note = round(float(fiche.get("rating", "")) * 100)
    except ValueError:
        note = 0
    genre = fiche.get("genre", "")
    return {"genres": [_GENRES.get(genre.lower(), genre)] if genre else [],
            "released": _date_locale(fiche.get("releasedate", "")),
            "developers": [fiche["developer"]] if fiche.get("developer") else [],
            "publishers": [fiche["publisher"]] if fiche.get("publisher") else [],
            "rating": {"value": note, "source": "gamelist.xml"} if 0 < note <= 100 else None,
            "players": [joueurs] if joueurs else []}


# ------------------------------------------------------------------ Steam

def _dossier(settings: Settings) -> Path:
    return settings.state_dir / "gameinfo"


def _lire(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _garder(path: Path, data: dict) -> None:
    try:
        write_atomic(path, json.dumps(data, ensure_ascii=False), durable=False)
    except OSError as exc:
        log.warning("cache de Steam non écrit : %s", exc)


def _frais(cache: dict, ttl: float) -> bool:
    date = cache.get("date")
    return isinstance(date, int | float) and 0 <= time.time() - date < ttl


def _get(path: str, params: dict[str, str]) -> Any:
    """Réponse JSON du magasin Steam, en français. SteamError (et pause) en cas d'échec."""
    global _down_until
    if time.time() < _down_until:
        raise SteamError("Steam ne répondait pas il y a un instant : nouvel essai dans quelques minutes")
    try:
        with httpx.Client(base_url=API_URL, timeout=TIMEOUT, transport=TRANSPORT) as client:
            response = client.get(path, params={**params, "l": "french", "cc": "FR"})
        if response.status_code != 200:
            raise SteamError("Steam limite les demandes : réessayer dans quelques minutes"
                             if response.status_code in (403, 429) else f"Steam : HTTP {response.status_code}")
        return response.json()
    except httpx.HTTPError as exc:
        erreur = SteamError(f"Steam injoignable : {exc}")
    except ValueError:
        erreur = SteamError("Steam : réponse illisible")
    except SteamError as exc:
        erreur = exc
    _down_until = time.time() + GRACE
    log.warning("%s", erreur)
    raise erreur


def _textes(valeurs: object) -> list[str]:
    return [v.strip() for v in valeurs if isinstance(v, str) and v.strip()] if isinstance(valeurs, list) else []


def _joueurs(ids: set[int]) -> list[str]:
    """Façons de jouer, d'après les catégories Steam (numéros stables, textes traduits)."""
    out = [nom for nom, cats in (("Solo", {2}), ("Coopération", {9, 38, 39, 48}), ("Écran partagé", {24, 37, 39}),
                                 ("En ligne", {36, 38}), ("Réseau local", {47, 48})) if ids & cats]
    return out if ids & {9, 24, 36, 37, 38, 39, 47, 48} or not ids & {1, 49} else [*out, "Multijoueur"]


def _manette(ids: set[int], support: object) -> str:
    prise = "complète" if 28 in ids or support == "full" else "partielle" if 18 in ids or support == "partial" else ""
    return f"{prise}, DualSense" if prise and 57 in ids else prise


def _langues(brut: object) -> list[dict]:
    """« Anglais<strong>*</strong>, Français<br>… » → [{name, audio}] ; l'étoile signale les voix."""
    if not isinstance(brut, str):
        return []
    texte = " ".join(lignes(re.split(r"<br\s*/?>", brut, maxsplit=1)[0]))
    return [{"name": nom, "audio": "*" in part} for part in texte.split(",") if (nom := part.replace("*", "").strip())]


def _config_requise(brut: object) -> dict[str, list[str]]:
    """{minimum, recommended} en lignes, sans leur titre (« Minimale : »). Steam donne [] quand il n'y a rien."""
    if not isinstance(brut, dict):
        return {}
    out = {}
    for cle in ("minimum", "recommended"):
        contenu = lignes(brut.get(cle))
        if contenu and re.fullmatch(r"\w+\s*:", contenu[0]):
            contenu = contenu[1:]
        if contenu:
            out[cle] = contenu
    return out


def _fiche_steam(data: dict) -> dict:
    """Ce qui est gardé d'une réponse appdetails, en texte simple."""
    ids = {c["id"] for c in data.get("categories") or [] if isinstance(c, dict) and isinstance(c.get("id"), int)}
    meta = data.get("metacritic")
    note = meta.get("score") if isinstance(meta, dict) else None
    sortie = data.get("release_date")
    return {"name": str(data.get("name") or ""), "type": str(data.get("type") or ""),
            "summary": "\n".join(lignes(data.get("short_description"))),
            "genres": [str(g["description"]) for g in data.get("genres") or []
                       if isinstance(g, dict) and g.get("description")],
            "released": str(sortie.get("date") or "") if isinstance(sortie, dict) else "",
            "developers": _textes(data.get("developers")), "publishers": _textes(data.get("publishers")),
            "rating": {"value": note, "source": "Metacritic"} if isinstance(note, int) and 0 < note <= 100 else None,
            "players": _joueurs(ids), "controller": _manette(ids, data.get("controller_support")),
            "languages": _langues(data.get("supported_languages")),
            "requirements": _config_requise(data.get("pc_requirements"))}


def _app(settings: Settings, app_id: int) -> dict | None:
    """Fiche Steam d'un jeu (cache), None si Steam ne la donne pas (retirée de la vente…) ou si ce n'est pas
    un jeu (bande originale, extension). Hors ligne : l'ancienne fiche ; sans elle, SteamError."""
    path = _dossier(settings) / f"app-{int(app_id)}.json"
    cache = _lire(path)
    connue = cache.get("app") if isinstance(cache.get("app"), dict) else None
    if _frais(cache, APP_TTL if connue else MISS_TTL) or not settings.game_info_online:
        return connue
    try:
        brut = _get("/api/appdetails", {"appids": str(int(app_id))})
    except SteamError:
        if connue:
            return connue
        raise
    entree = brut.get(str(int(app_id))) if isinstance(brut, dict) else None
    data = entree.get("data") if isinstance(entree, dict) and entree.get("success") else None
    app = _fiche_steam(data) if isinstance(data, dict) and data.get("type") == "game" else None
    if app is None and connue:
        app = connue                    # fiche retirée du magasin : on garde celle qu'on avait
    _garder(path, {"date": time.time(), "app": app})
    return app


_IMAGES = {"cover": ("library_capsule_2x", "library_capsule"), "banner": ("header",),
           "hero": ("library_hero_2x", "library_hero")}


def _images(settings: Settings, app_id: int) -> dict[str, str]:
    """Adresses des images officielles d'un jeu, par type (services/artset.py) ; cache."""
    path = _dossier(settings) / f"assets-{int(app_id)}.json"
    cache = _lire(path)
    brutes = cache.get("images")
    connues: dict[str, str] = brutes if isinstance(brutes, dict) else {}
    if _frais(cache, APP_TTL if connues else MISS_TTL) or not settings.game_info_online:
        return connues
    demande = {"ids": [{"appid": int(app_id)}], "context": {"country_code": "FR", "language": "french"},
               "data_request": {"include_assets": True}}
    try:
        brut = _get(ASSETS_API, {"input_json": json.dumps(demande)})
    except SteamError:
        if connues:
            return connues
        raise
    items = (brut.get("response") or {}).get("store_items") if isinstance(brut, dict) else None
    assets = items[0].get("assets") if items and isinstance(items[0], dict) else None
    assets = assets if isinstance(assets, dict) else {}
    modele = str(assets.get("asset_url_format") or "")
    out = {}
    for kind, noms in _IMAGES.items():
        nom = next((assets[n] for n in noms if isinstance(assets.get(n), str) and assets[n]), None)
        if nom and "${FILENAME}" in modele:
            out[kind] = ASSETS_URL + modele.replace("${FILENAME}", nom)
    if out.get("cover", "").split("?")[0].endswith(f"/{int(app_id)}/library_600x900_2x.jpg"):
        out["logo"] = ASSETS_URL + modele.replace("${FILENAME}", "logo.png")        # anciens jeux : adresse fixe
    icone = assets.get("community_icon")
    if isinstance(icone, str) and re.fullmatch(r"[0-9a-f]{40}", icone):
        out["icon"] = ICON_URL.format(int(app_id), icone)
    _garder(path, {"date": time.time(), "images": out})
    return out


def images_officielles(settings: Settings, info: ImageInfo) -> dict[str, str]:
    """Images de Steam du jeu reconnu pour cette image (même reconnaissance que l'onglet « Le jeu »),
    {} si aucun. Lève SteamError."""
    if not settings.game_info_online:
        return {}
    jeu = fiche(settings, info)
    if jeu["steam"] is None:
        if jeu["steam_error"]:
            raise SteamError(jeu["steam_error"])
        return {}
    with _net_lock:
        return _images(settings, jeu["steam"]["app_id"])


def _recherche(texte: str) -> list[dict]:
    """Jeux du magasin pour un nom : [{app_id, name}]."""
    brut = _get("/api/storesearch/", {"term": texte})
    items = brut.get("items") if isinstance(brut, dict) else None
    return [{"app_id": i["id"], "name": str(i.get("name") or "")} for i in items or []
            if isinstance(i, dict) and type(i.get("id")) is int]


def _autre_jeu(app: dict, locale: dict[str, str]) -> bool:
    """Même titre, mais ni studio ni éditeur en commun et plus d'un an d'écart : un homonyme."""
    def noms(valeurs: list[str]) -> set[str]:
        vides = {"inc", "ltd", "co", "llc", "games", "game", "studio", "studios", "entertainment", "interactive", "the"}
        return {m for v in valeurs for m in mots(v)} - vides
    ici = noms([locale.get("developer", ""), locale.get("publisher", "")])
    la = noms([*app["developers"], *app["publishers"]])
    a, b = (re.search(r"(?:19|20)\d\d", t) for t in (locale.get("releasedate", ""), app["released"]))
    return bool(ici and la and not ici & la and a and b and abs(int(a[0]) - int(b[0])) > 1)


def _par_titre(settings: Settings, titres: list[str], locale: dict[str, str]) -> tuple[int, dict] | None:
    """Jeu dont le titre est exactement l'un de `titres` (dans l'ordre), ou None. Cache par titres."""
    cle = hashlib.sha1("|".join(" ".join(mots(t)) for t in titres).encode()).hexdigest()
    path = _dossier(settings) / f"find-{cle}.json"
    cache = _lire(path)
    trouve = cache.get("app_id") if type(cache.get("app_id")) is int else None
    if _frais(cache, APP_TTL if trouve else MISS_TTL) or (cache and not settings.game_info_online):
        app = _app(settings, trouve) if trouve else None
        return (trouve, app) if trouve and app else None
    if not settings.game_info_online:
        return None
    for titre in titres:
        for item in _recherche(requete(titre)):
            if meme_titre(item["name"], titre):
                app = _app(settings, item["app_id"])
                if app is not None and not _autre_jeu(app, locale):
                    _garder(path, {"date": time.time(), "app_id": item["app_id"]})
                    return item["app_id"], app
    _garder(path, {"date": time.time(), "app_id": None})
    return None


def chercher(settings: Settings, texte: str) -> list[dict]:
    """Choix du jeu à la main : jeux du magasin pour ce nom, [{app_id, name, url}]. SteamError."""
    nom = requete(texte)
    if not nom:
        return []
    with _net_lock:
        return [{**i, "url": PAGE_URL.format(i["app_id"])} for i in _recherche(nom)[:RESULTS_MAX]]


def oublier_absences(settings: Settings) -> None:
    """Actualiser : les jeux introuvables sont recherchés de nouveau, et la pause après une erreur est levée."""
    global _down_until
    _down_until = 0.0
    base = _dossier(settings)
    for path in [*base.glob("find-*.json"), *base.glob("app-*.json"), *base.glob("assets-*.json")]:
        cache = _lire(path)
        if not any(cache.get(k) for k in ("app_id", "app", "images")):
            path.unlink(missing_ok=True)


# ------------------------------------------------------------------ saisies et choix

def _user(settings: Settings) -> dict[str, dict]:
    return {k: v for k, v in _lire(_dossier(settings) / "user.json").items() if isinstance(v, dict)}


def _modifier(settings: Settings, image_id: str, **valeurs: object) -> None:
    """Pose ces valeurs pour l'image ; None retire la valeur."""
    with _user_lock:
        data = _user(settings)
        entree = {k: v for k, v in {**data.get(image_id, {}), **valeurs}.items() if v is not None}
        data.pop(image_id, None)
        if entree:
            data[image_id] = entree
        write_atomic(_dossier(settings) / "user.json", json.dumps(data, ensure_ascii=False, indent=1) + "\n")


def saisir_resume(settings: Settings, image_id: str, texte: str) -> None:
    """Résumé écrit à la main ; vide : retour au résumé trouvé."""
    _modifier(settings, image_id, summary=texte.strip()[:SUMMARY_MAX] or None)


def choisir_jeu(settings: Settings, image_id: str, app_id: int | None) -> None:
    """Jeu Steam de l'image ; None : aucun (Steam n'est plus consulté pour elle)."""
    _modifier(settings, image_id, app_id=app_id or 0)


def jeu_automatique(settings: Settings, image_id: str) -> None:
    _modifier(settings, image_id, app_id=None)


def renommer(settings: Settings, ancien: str, nouveau: str) -> None:
    """La saisie et le choix suivent l'image renommée."""
    with _user_lock:
        data = _user(settings)
        if ancien == nouveau or ancien not in data:
            return
        data[nouveau] = data.pop(ancien)
        write_atomic(_dossier(settings) / "user.json", json.dumps(data, ensure_ascii=False, indent=1) + "\n")


# ------------------------------------------------------------------ fiche

def _steam_de(settings: Settings, info: ImageInfo, choix: object, titres: list[str],
              locale: dict[str, str]) -> tuple[int, dict, str] | None:
    """(numéro, fiche, origine : « choice », « image » ou « title ») du jeu sur Steam, None si aucun."""
    if type(choix) is int:
        app = _app(settings, choix) if choix else None
        return (choix, app, "choice") if app else None
    if info.steam_appid and info.steam_appid.isdigit():
        app = _app(settings, int(info.steam_appid))
        if app is not None:
            return int(info.steam_appid), app, "image"
    trouve = _par_titre(settings, titres, locale)
    return (*trouve, "title") if trouve else None


def _resume(saisi: str, local: str, steam: str) -> dict | None:
    """Saisi, puis le premier en français (gamelist.xml avant Steam), puis le premier tout court."""
    if saisi:
        return {"text": saisi, "lang": langue(saisi), "source": "manual"}
    trouves = [{"text": t, "lang": langue(t), "source": s} for t, s in ((local, "gamelist"), (steam, "steam")) if t]
    return next((r for r in trouves if r["lang"] == "fr"), trouves[0] if trouves else None)


def fiche(settings: Settings, info: ImageInfo) -> dict:
    """Tout ce que l'onglet « Le jeu » montre. Jamais d'exception pour Steam : `steam_error` le dit."""
    saisie = _user(settings).get(info.id, {})
    titre = nettoyer_titre(game_name(info.path.name))
    brute = fiche_locale(info.path)
    ecart = bool(brute.get("name")) and not titres_compatibles(titre, brute["name"])
    locale = {} if ecart else brute
    titres = [titre, *([locale["name"]] if locale.get("name") and not meme_titre(titre, locale["name"]) else [])]
    trouve, erreur = None, ""
    if settings.game_info_online or _dossier(settings).is_dir():
        with _net_lock:
            try:
                trouve = _steam_de(settings, info, saisie.get("app_id"), titres, locale)
            except SteamError as exc:
                erreur = str(exc) if settings.game_info_online else ""
    app = trouve[1] if trouve else {}
    local = _champs_locaux(locale)
    champs: dict[str, Any] = {k: app.get(k) or local.get(k) or vide for k, vide in
              (("genres", []), ("released", ""), ("developers", []), ("publishers", []), ("rating", None), ("players", []),
               ("controller", ""), ("languages", []), ("requirements", {}))}
    saisi = saisie.get("summary")
    return {"id": info.id, "title": titre,
            "summary": _resume(saisi if isinstance(saisi, str) else "", locale.get("desc", ""), app.get("summary", "")),
            **champs,
            "steam": {"app_id": trouve[0], "name": app["name"], "url": PAGE_URL.format(trouve[0]), "how": trouve[2]}
            if trouve else None,
            "steam_choice": "none" if saisie.get("app_id") == 0 else "game" if saisie.get("app_id") else "auto",
            "steam_online": settings.game_info_online, "steam_error": erreur,
            # Titre de gamelist.xml qui ne va pas avec le fichier : ses informations sont ignorées
            "gamelist_mismatch": brute["name"] if ecart else ""}
