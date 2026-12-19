"""Images d'un jeu (services/artset.py) : candidats par type, choix, conversion, renommage.
Aucun appel réel : SteamGridDB et Steam sont remplacés par un même faux serveur."""

from __future__ import annotations

import io
import json
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import deps, library_index
from app.config import Settings
from app.main import app
from app.models import ImageInfo
from app.services import art_choice, artset, artwork, gameinfo, sgdb


def image_de(fmt: str, taille=(60, 90), couleur=(10, 20, 30), mode="RGB") -> bytes:
    out = io.BytesIO()
    Image.new(mode, taille, couleur if mode == "RGB" else (*couleur, 120)).save(out, fmt)
    return out.getvalue()


class Faux:
    def __init__(self):
        self.images = {"grids": [], "heroes": [], "logos": [], "icons": []}
        self.cdn: dict[str, bytes] = {}
        self.appels: list[str] = []
        self.params: list[dict] = []
        self.sgdb_panne = self.steam_panne = False
        self.assets: dict = {}

    def ajouter(self, route: str, id_: int, data: bytes, score=0, auteur="a", taille=(600, 900)):
        url = f"https://cdn.test/{route}/{id_}"
        self.cdn[url] = self.cdn[url + "-t"] = data
        self.images[route].append({"id": id_, "score": score, "url": url, "thumb": url + "-t", "width": taille[0],
                                   "height": taille[1], "author": {"name": auteur}})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url, path = request.url, unquote(request.url.path)
        if url.host == "www.steamgriddb.com":
            self.appels.append(path)
            self.params.append(dict(url.params))
            if self.sgdb_panne:
                return httpx.Response(500)
            if "/search/" in path:
                return httpx.Response(200, json={"data": [{"id": 7, "name": "RIDE 6"}, {"id": 8, "name": "Ride 5"}]})
            return httpx.Response(200, json={"data": self.images[path.split("/")[3]]})
        if url.host in ("store.steampowered.com", "api.steampowered.com"):
            self.appels.append(path)
            if self.steam_panne:
                return httpx.Response(503)
            if path == "/api/storesearch/":
                return httpx.Response(200, json={"items": [{"id": 42, "name": "RIDE 6"}]})
            if path == "/api/appdetails":
                return httpx.Response(200, json={"42": {"success": True, "data": {"type": "game", "name": "RIDE 6"}}})
            return httpx.Response(200, json={"response": {"store_items": [{"assets": self.assets}]}})
        data = self.cdn.get(str(url))
        return httpx.Response(200, content=data) if data else httpx.Response(404)


@pytest.fixture
def faux(monkeypatch) -> Faux:
    f = Faux()
    for module in (sgdb, gameinfo):
        monkeypatch.setattr(module, "TRANSPORT", httpx.MockTransport(f))
        monkeypatch.setattr(module, "_down_until", 0.0)
    monkeypatch.setattr(sgdb.time, "sleep", lambda s: None)
    artset.oublier()
    art_choice.oublier()
    return f


@pytest.fixture
def cfg(tmp_path) -> Settings:
    return Settings(state_dir=tmp_path / "state", runtime_config_file=tmp_path / "config.json", sgdb_api_key="cle")


@pytest.fixture
def info(tmp_path) -> ImageInfo:
    path = tmp_path / "roms" / "win" / "Ride 6.wsquashfs"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    return ImageInfo(id="win/Ride 6", name="Ride 6", system="win", path=path)


OFFICIELLES = {"asset_url_format": "steam/apps/42/${FILENAME}?t=1", "header": "abc/header.jpg",
               "library_capsule": "abc/library_capsule.jpg", "community_icon": "0" * 40}


def test_candidats_par_type(cfg, faux, info):
    faux.ajouter("grids", 1, image_de("PNG"), score=1)
    faux.ajouter("grids", 2, image_de("PNG"), score=9)
    faux.ajouter("heroes", 3, image_de("JPEG"))
    faux.assets = OFFICIELLES
    r = artset.apercu(cfg, info, "cover")
    assert [c["key"] for c in r["candidates"]] == ["sgdb:2", "sgdb:1", "steam"] and r["auto"] == "sgdb:2"
    assert r["game"] == {"id": 7, "name": "RIDE 6"} and r["chosen"] == {} and "urls" not in r["candidates"][0]
    assert [c["key"] for c in artset.apercu(cfg, info, "hero")["candidates"]] == ["sgdb:3"]
    assert artset.apercu(cfg, info, "icon")["auto"] == "steam"            # rien sur SteamGridDB
    assert faux.params[1]["dimensions"].startswith("600x900")


def test_memes_icones_que_le_choix_de_l_icone_integree(cfg, faux, info, monkeypatch):
    """Les deux fenêtres posent la même question à SteamGridDB : mêmes icônes, dans le même ordre."""
    monkeypatch.setattr(artwork, "embedded_cover", lambda settings, image: None)
    monkeypatch.setattr(artwork, "exe_icon", lambda settings, image, cmd, dir_: None)
    monkeypatch.setattr(art_choice, "_cmd_dir", lambda settings, image: (None, None))
    faux.ajouter("icons", 1, image_de("PNG"), score=1)
    faux.ajouter("icons", 2, image_de("PNG"), score=5)
    steam = [c["key"] for c in artset.apercu(cfg, info, "icon")["candidates"] if c["source"] == "sgdb"]
    demande = faux.params[-1]
    integree = [c["key"] for c in art_choice.apercu(cfg, art_choice.Cible(info.id, info.path))["candidates"] if c["source"] == "sgdb"]
    assert steam == integree == ["sgdb:2", "sgdb:1"]
    assert faux.params[-1] == demande and "mimes" not in demande


def test_auteur_prefere_d_abord(cfg, faux, info):
    cfg.sgdb_authors = ["Zed"]
    faux.ajouter("grids", 1, image_de("PNG"), score=9)
    faux.ajouter("grids", 2, image_de("PNG"), auteur="zed")
    assert artset.apercu(cfg, info, "banner")["auto"] == "sgdb:2"


def test_choisir_garde_l_image_et_revient_a_l_automatique(cfg, faux, info):
    faux.ajouter("grids", 1, octets := image_de("PNG"))
    assert artset.choisi(cfg, info.id, "cover") is None and artset.versions(cfg) == {}
    assert artset.choisir(cfg, info, {"cover": "sgdb:1"}) == {"cover": "sgdb:1"}
    art = artset.choisi(cfg, info.id, "cover")
    assert art and art.path.read_bytes() == octets and art.media_type == "image/png"
    assert artset.versions(cfg)[info.id]
    assert artset.choisir(cfg, info, {"cover": None}) == {}
    assert artset.choisi(cfg, info.id, "cover") is None and artset.versions(cfg) == {}


def test_un_echec_n_enregistre_rien(cfg, faux, info):
    faux.ajouter("grids", 1, image_de("PNG"))
    faux.ajouter("logos", 2, b"pas une image")
    with pytest.raises(artset.ArtsetError) as exc:
        artset.choisir(cfg, info, {"cover": "sgdb:1", "logo": "sgdb:2"})
    assert exc.value.status == 502 and artset.versions(cfg) == {}


def test_choix_inconnu_refuse(cfg, faux, info):
    with pytest.raises(artset.ArtsetError) as exc:
        artset.choisir(cfg, info, {"cover": "sgdb:99"})
    assert exc.value.status == 404


@pytest.mark.parametrize("fmt, mode, ext", [("PNG", "RGB", ".png"), ("JPEG", "RGB", ".jpg"), ("WEBP", "RGBA", ".png"), ("ICO", "RGBA", ".png")])
def test_conversion(fmt, mode, ext):
    data = image_de(fmt, (64, 64), mode=mode)
    out, got = artset.convertir(data)
    assert got == ext and (out == data) == (fmt in ("PNG", "JPEG"))
    with Image.open(io.BytesIO(out)) as img:
        assert img.size == (64, 64)


def test_image_trop_grande_reduite(monkeypatch):
    out, ext = artset.convertir(image_de("PNG", (5000, 20)))
    with Image.open(io.BytesIO(out)) as img:
        assert img.width == artset.COTE_MAX and ext == ".png"
    monkeypatch.setattr(artset, "TAILLE_MAX", 50)
    assert artset.convertir(image_de("PNG", (500, 500)))[1] == ".jpg"


def test_images_pour_steam(cfg, faux, info):
    """Choix, sinon premier candidat lisible, sinon image officielle ; un type sans rien est absent."""
    faux.ajouter("grids", 1, image_de("PNG", couleur=(1, 1, 1)), score=5)
    faux.ajouter("grids", 2, choisie := image_de("PNG", couleur=(2, 2, 2)))
    faux.ajouter("logos", 3, b"abimee", score=5)
    faux.ajouter("logos", 4, image_de("PNG", mode="RGBA"))
    faux.assets = {"asset_url_format": "steam/apps/42/${FILENAME}?t=1", "library_hero": "h/library_hero.jpg"}
    faux.cdn[gameinfo.ASSETS_URL + "steam/apps/42/h/library_hero.jpg?t=1"] = image_de("JPEG")
    artset.choisir(cfg, info, {"cover": "sgdb:2"})
    arts, soucis = artset.images(cfg, info)
    assert arts["cover"].path.read_bytes() == choisie
    assert arts["hero"].media_type == "image/jpeg" and arts["logo"].media_type == "image/png"
    assert "icon" not in arts and soucis == ["format d'image non géré"]


def test_hors_ligne_le_choix_reste(cfg, faux, info):
    faux.ajouter("grids", 1, image_de("PNG"))
    artset.choisir(cfg, info, {"cover": "sgdb:1"})
    artset.oublier()
    faux.sgdb_panne = faux.steam_panne = True
    gameinfo.oublier_absences(cfg)
    r = artset.apercu(cfg, info, "cover")
    assert r["candidates"] == [] and "HTTP 500" in r["sgdb_error"] and r["chosen"] == {"cover": "sgdb:1"}
    arts, soucis = artset.images(cfg, info)
    assert list(arts) == ["cover"] and soucis
    assert artset.candidat(cfg, info, "cover", "sgdb:1", "thumb").path.is_file()


def test_steam_coupe_dans_les_reglages(cfg, faux, info):
    cfg.game_info_online = False
    faux.assets = OFFICIELLES
    assert artset.apercu(cfg, info, "banner")["candidates"] == []
    assert not any(a.startswith(("/api/storesearch", "/IStore")) for a in faux.appels)


def test_sans_cle_les_images_de_steam_suffisent(cfg, faux, info):
    cfg.sgdb_api_key = ""
    faux.assets = OFFICIELLES
    r = artset.apercu(cfg, info, "banner")
    assert [c["key"] for c in r["candidates"]] == ["steam"] and not r["sgdb_configured"]


def test_nom_de_recherche_partage_et_renommage(cfg, faux, info):
    faux.ajouter("grids", 1, image_de("PNG"))
    artset.apercu(cfg, info, "cover", q="Ride six")
    assert sgdb.alias_de(cfg, info.id)["query"] == "Ride six"
    artset.choisir(cfg, info, {"cover": "sgdb:1"})
    sgdb.renommer_alias(cfg, info.id, "win/RIDE VI")
    artset.renommer(cfg, info.id, "win/RIDE VI")
    assert sgdb.alias_de(cfg, info.id) is None and sgdb.alias_de(cfg, "win/RIDE VI")["query"] == "Ride six"
    assert artset.choisi(cfg, info.id, "cover") is None and artset.choisi(cfg, "win/RIDE VI", "cover")


def test_fichier_de_choix_abime(cfg, info):
    path = cfg.state_dir / "art" / "choices.json"
    path.parent.mkdir(parents=True)
    for contenu in ("{", "[]", json.dumps({info.id: {"cover": {"file": "../../config.json"}, "x": {}}})):
        path.write_text(contenu)
        assert artset.choisi(cfg, info.id, "cover") is None


def test_routes(cfg, faux, info, monkeypatch):
    faux.ajouter("grids", 1, octets := image_de("PNG"))
    monkeypatch.setattr(deps, "settings", cfg)
    monkeypatch.setattr(library_index, "refresh_library", lambda settings, force: [info])
    monkeypatch.setitem(library_index.library, info.id, info)
    client = TestClient(app, headers={"x-wsfs-token": deps.settings.password or ""}) if hasattr(cfg, "password") else TestClient(app)
    q = {"id": info.id}
    assert client.get("/api/image/artset", params=q).json()["auto"] == "sgdb:1"
    assert client.get("/api/image/artset", params={**q, "kind": "autre"}).status_code == 422
    vue = client.get("/api/image/artset/candidate", params={**q, "kind": "cover", "key": "sgdb:1"})
    assert vue.content == octets and vue.headers["content-type"] == "image/png"
    assert client.get("/api/image/artset/candidate", params={**q, "kind": "cover", "key": "../x"}).status_code == 404
    assert client.put("/api/image/artset", params=q, json={"choices": {"cover": "http://x"}}).status_code == 422
    r = client.put("/api/image/artset", params=q, json={"choices": {"cover": "sgdb:1"}}).json()
    assert r["chosen"] == {"cover": "sgdb:1"} and r["art"]
    assert client.get("/api/library").json()[0]["art"] == r["art"] == client.get("/api/image", params=q).json()["art"]
    art = client.get("/api/image/art", params={**q, "kind": "cover"})
    assert art.content == octets and art.headers["X-Art-Kind"] == "chosen"
