"""Onglet « Le jeu » (services/gameinfo.py, routes /api/image/info) : sources du résumé, jeu reconnu sur
Steam, cache, hors ligne, saisies et choix. Steam est simulé (httpx.MockTransport)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import deps, library_index, main
from app.config import Settings, get_settings
from app.models import ImageInfo
from app.services import gameinfo

FR = "Dans ce jeu, vous dirigez une équipe et explorez des donjons avec vos amis."
EN = "In this game you lead a team and explore the dungeons with your friends."


def app_data(name: str, **more) -> dict:
    return {"type": "game", "name": name, "short_description": FR, "release_date": {"date": "17 sept. 2020"},
            "developers": ["Studio"], "publishers": ["Éditeur"], **more}


class Steam:
    """Faux magasin : `apps` {numéro: données}, recherche par mot contenu dans le nom. `calls` : adresses demandées."""

    def __init__(self) -> None:
        self.apps: dict[int, dict] = {}
        self.calls: list[str] = []
        self.status = 200
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "store.steampowered.com"
        assert request.url.params["l"] == "french"
        self.calls.append(request.url.path + "?" + (request.url.params.get("term") or request.url.params.get("appids") or ""))
        if self.down:
            raise httpx.ConnectError("hors ligne", request=request)
        if self.status != 200:
            return httpx.Response(self.status)
        if request.url.path == "/api/appdetails":
            number = request.url.params["appids"]
            data = self.apps.get(int(number))
            return httpx.Response(200, json={number: {"success": True, "data": data} if data else {"success": False}})
        words = request.url.params["term"].lower().split()
        return httpx.Response(200, json={"items": [{"type": "app", "id": n, "name": a["name"]} for n, a in self.apps.items()
                                                   if all(w in a["name"].lower() for w in words)]})


@pytest.fixture
def steam(monkeypatch) -> Steam:
    faux = Steam()
    monkeypatch.setattr(gameinfo, "TRANSPORT", httpx.MockTransport(faux))
    return faux


@pytest.fixture
def cfg(tmp_path) -> Settings:
    (tmp_path / "roms" / "win").mkdir(parents=True)
    return Settings(state_dir=tmp_path / "state", runtime_config_file=tmp_path / "config.json",
                    roms_dirs=[str(tmp_path / "roms" / "win")])


def image(cfg: Settings, name: str = "Jeu.wsquashfs", **more) -> ImageInfo:
    path = Path(cfg.roms_dirs[0]) / name
    return ImageInfo(id=f"win/{path.stem}", name=path.stem, path=path, system="win", **more)


def gamelist(cfg: Settings, *games: dict) -> None:
    rows = "".join("<game>" + "".join(f"<{k}>{v}</{k}>" for k, v in g.items()) + "</game>" for g in games)
    (Path(cfg.roms_dirs[0]) / "gamelist.xml").write_text(f"<gameList>{rows}</gameList>", encoding="utf-8")


# ------------------------------------------------------------------ titres et langue

@pytest.mark.parametrize(("a", "b"), [
    ("God of War Ragnarok", "God of War Ragnarök"), ("SoulCalibur 6", "SOULCALIBUR™ VI"),
    ("STAR WARS - Jedi Fallen Order", "STAR WARS Jedi: Fallen Order"), ("Sonic & SEGA", "Sonic and SEGA"),
    ("Kingdom Hearts III (fr)", "Kingdom Hearts 3"), ("Assassins Creed", "Assassin’s Creed")])
def test_meme_titre(a, b):
    assert gameinfo.meme_titre(a, b) and gameinfo.titres_compatibles(a, b)


@pytest.mark.parametrize(("a", "b"), [
    ("Tekken 8", "Tekken 7"), ("Trine 5", "Trine 2"), ("Ride 6", "1$ Ride"), ("Wreckfest 2", "Wreckfest"),
    ("SUPER BOMBERMAN R2", "Super Bomberman R"), ("Ni No Kuni", "Ni no Kuni II"), ("Broken Sword DC", "Broken Sword Trilogy")])
def test_un_autre_episode_n_est_pas_compatible(a, b):
    assert not gameinfo.titres_compatibles(a, b)


def test_un_sous_titre_en_plus_est_compatible_mais_pas_identique():
    assert gameinfo.titres_compatibles("Ghost of Tsushima", "Ghost of Tsushima: Director's Cut")
    assert not gameinfo.meme_titre("Ghost of Tsushima", "Ghost of Tsushima: Director's Cut")


def test_titre_sans_lettre_latine_n_est_identique_a_rien():
    assert not gameinfo.meme_titre("東方", "東京")


def test_langue():
    assert gameinfo.langue(FR) == "fr"
    assert gameinfo.langue(EN) == "en"
    assert gameinfo.langue("ダンジョンを探索する") == "autre"


# ------------------------------------------------------------------ ordre des sources

def test_francais_local_puis_steam_puis_anglais_local(cfg, steam):
    steam.apps[10] = app_data("Jeu", short_description="Le résumé de Steam est dans la langue de Molière.")
    gamelist(cfg, {"path": "./Jeu.wsquashfs", "name": "Jeu", "desc": FR})
    assert gameinfo.fiche(cfg, image(cfg))["summary"] == {"text": FR, "lang": "fr", "source": "gamelist"}
    gamelist(cfg, {"path": "./Jeu.wsquashfs", "name": "Jeu", "desc": EN})
    assert gameinfo.fiche(cfg, image(cfg))["summary"]["source"] == "steam"
    steam.apps[10]["short_description"] = "You explore the dungeons of this world with your friends."
    (cfg.state_dir / "gameinfo" / "app-10.json").unlink()
    assert gameinfo.fiche(cfg, image(cfg))["summary"] == {"text": EN, "lang": "en", "source": "gamelist"}


def test_champs_de_steam_en_texte_simple(cfg, steam):
    steam.apps[10] = app_data(
        "Jeu", genres=[{"id": "1", "description": "Action"}], controller_support="full",
        categories=[{"id": 2, "description": "Solo"}, {"id": 39, "description": "x"}, {"id": 57, "description": "x"}],
        supported_languages="Anglais<strong>*</strong>, Français, Espagnol - Espagne<br><strong>*</strong>Langues avec support audio complet",
        metacritic={"score": 93}, short_description="Le jeu &amp; <b>vous</b><script>alert(1)</script>",
        pc_requirements={"minimum": "<strong>Minimale\xa0:</strong><br><ul><li><strong>Processeur\xa0:</strong> i5<br></li><li>8\xa0GB</li></ul>"})
    got = gameinfo.fiche(cfg, image(cfg))
    assert got["summary"]["text"] == "Le jeu & vous"
    assert got["genres"] == ["Action"] and got["released"] == "17 sept. 2020"
    assert got["rating"] == {"value": 93, "source": "Metacritic"}
    assert got["players"] == ["Solo", "Coopération", "Écran partagé"] and got["controller"] == "complète, DualSense"
    assert got["languages"] == [{"name": "Anglais", "audio": True}, {"name": "Français", "audio": False},
                                {"name": "Espagnol - Espagne", "audio": False}]
    assert got["requirements"] == {"minimum": ["Processeur : i5", "8 GB"]}
    assert got["steam"] == {"app_id": 10, "name": "Jeu", "url": "https://store.steampowered.com/app/10/", "how": "title"}


def test_champs_locaux_sans_steam(cfg, steam):
    gamelist(cfg, {"path": "./Jeu.wsquashfs", "name": "Jeu", "genre": "Racing", "releasedate": "20150511T000000",
                   "developer": "A", "publisher": "B", "rating": "0.75", "players": "1-4"})
    got = gameinfo.fiche(cfg, image(cfg))
    assert got["summary"] is None and got["steam"] is None and got["steam_error"] == ""
    assert got["genres"] == ["Course"] and got["released"] == "11 mai 2015" and got["players"] == ["1 à 4 joueurs"]
    assert got["rating"] == {"value": 75, "source": "gamelist.xml"}


def test_date_sans_jour_connu_ne_donne_que_l_annee():
    assert gameinfo._date_locale("20131231T000000") == "2013" and gameinfo._date_locale("") == ""


def test_gamelist_d_un_autre_jeu_est_ignoree_et_signalee(cfg, steam):
    gamelist(cfg, {"path": "./Tekken 8.wsquashfs", "name": "Tekken 7", "desc": FR, "developer": "Namco"})
    got = gameinfo.fiche(cfg, image(cfg, "Tekken 8.wsquashfs"))
    assert got["summary"] is None and got["developers"] == [] and got["gamelist_mismatch"] == "Tekken 7"
    assert not any("7" in call for call in steam.calls)           # son titre n'est pas cherché non plus


def test_dossier_pc_prend_la_fiche_de_l_image(cfg, steam):
    gamelist(cfg, {"path": "./Jeu.wsquashfs", "name": "Jeu", "desc": FR})
    assert gameinfo.fiche(cfg, image(cfg, "Jeu.pc", kind="folder"))["summary"]["text"] == FR


@pytest.mark.parametrize("contenu", [None, "<gameList><game>", ""])
def test_gamelist_absente_ou_abimee(cfg, steam, contenu):
    if contenu is not None:
        (Path(cfg.roms_dirs[0]) / "gamelist.xml").write_text(contenu)
    assert gameinfo.fiche(cfg, image(cfg))["summary"] is None


# ------------------------------------------------------------------ quel jeu sur Steam

def test_titre_approchant_jamais_pris_seul(cfg, steam):
    steam.apps[11] = app_data("Jeu II")
    assert gameinfo.fiche(cfg, image(cfg))["steam"] is None
    assert [g["name"] for g in gameinfo.chercher(cfg, "jeu")] == ["Jeu II"]


def test_recherche_sans_tiret_ni_marque(cfg, steam):
    steam.apps[12] = app_data("STAR WARS Jedi: Fallen Order™")
    gameinfo.fiche(cfg, image(cfg, "STAR WARS - Jedi Fallen Order.wsquashfs"))
    assert steam.calls[0] == "/api/storesearch/?STAR WARS Jedi Fallen Order"


def test_titre_de_gamelist_essaye_ensuite(cfg, steam):
    steam.apps[13] = app_data("Metaphor: ReFantazio")
    gamelist(cfg, {"path": "./METAPHOR.wsquashfs", "name": "Metaphor: ReFantazio"})
    assert gameinfo.fiche(cfg, image(cfg, "METAPHOR.wsquashfs"))["steam"]["app_id"] == 13


def test_homonyme_ecarte(cfg, steam):
    steam.apps[14] = app_data("Jeu", developers=["Inconnu Games"], publishers=["Inconnu Games"])
    gamelist(cfg, {"path": "./Jeu.wsquashfs", "name": "Jeu", "developer": "Milestone Games", "releasedate": "20050101T000000"})
    assert gameinfo.fiche(cfg, image(cfg))["steam"] is None
    # réédition : des années d'écart, mais le même studio
    steam.apps[14] = app_data("Jeu", developers=["Milestone S.r.l."])
    gameinfo.oublier_absences(cfg)
    (cfg.state_dir / "gameinfo" / "app-14.json").unlink()
    assert gameinfo.fiche(cfg, image(cfg))["steam"]["app_id"] == 14


def test_numero_lu_dans_l_image_avant_le_titre(cfg, steam):
    steam.apps = {20: app_data("Jeu"), 21: app_data("Titre officiel")}
    got = gameinfo.fiche(cfg, image(cfg, steam_appid="21"))["steam"]
    assert got["app_id"] == 21 and got["how"] == "image"
    assert gameinfo.fiche(cfg, image(cfg, steam_appid="99"))["steam"]["app_id"] == 20      # numéro inconnu du magasin


def test_bande_originale_refusee(cfg, steam):
    steam.apps[22] = app_data("Jeu", type="music")
    assert gameinfo.fiche(cfg, image(cfg))["steam"] is None


# ------------------------------------------------------------------ cache et réseau

def test_cache_trouve_et_introuvable(cfg, steam):
    steam.apps[10] = app_data("Jeu")
    gameinfo.fiche(cfg, image(cfg))
    gameinfo.fiche(cfg, image(cfg, "Autre.wsquashfs"))
    avant = len(steam.calls)
    gameinfo.fiche(cfg, image(cfg))
    gameinfo.fiche(cfg, image(cfg, "Autre.wsquashfs"))
    assert len(steam.calls) == avant
    gameinfo.oublier_absences(cfg)                                  # « Actualiser » : l'introuvable est redemandé
    gameinfo.fiche(cfg, image(cfg))
    assert len(steam.calls) == avant
    gameinfo.fiche(cfg, image(cfg, "Autre.wsquashfs"))
    assert len(steam.calls) == avant + 1


def test_hors_ligne_l_ancienne_fiche_reste_et_les_appels_s_arretent(cfg, steam, monkeypatch):
    steam.apps[10] = app_data("Jeu")
    gameinfo.fiche(cfg, image(cfg))
    now = gameinfo.time.time()
    monkeypatch.setattr(gameinfo.time, "time", lambda: now + gameinfo.APP_TTL - 10)
    # La recherche est encore valable, la fiche du jeu ne l'est plus
    path = cfg.state_dir / "gameinfo" / "app-10.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "date": now - gameinfo.APP_TTL}))
    steam.down = True
    got = gameinfo.fiche(cfg, image(cfg))
    assert got["summary"]["text"] == FR and got["steam_error"] == ""
    autre = gameinfo.fiche(cfg, image(cfg, "Autre.wsquashfs"))
    assert autre["steam"] is None and "Steam" in autre["steam_error"]
    avant = len(steam.calls)
    gameinfo.fiche(cfg, image(cfg, "Encore.wsquashfs"))
    assert len(steam.calls) == avant                                # pause après l'erreur


def test_trop_de_demandes_rien_en_cache(cfg, steam):
    steam.status = 429
    assert "limite" in gameinfo.fiche(cfg, image(cfg))["steam_error"]
    assert not list((cfg.state_dir).glob("gameinfo/find-*"))


def test_steam_coupe_aucun_appel_mais_le_cache_reste(cfg, steam):
    steam.apps[10] = app_data("Jeu")
    gameinfo.fiche(cfg, image(cfg))
    cfg.game_info_online = False
    avant = len(steam.calls)
    assert gameinfo.fiche(cfg, image(cfg))["steam"]["app_id"] == 10
    got = gameinfo.fiche(cfg, image(cfg, "Autre.wsquashfs"))
    assert got["steam"] is None and got["steam_error"] == "" and got["steam_online"] is False
    assert gameinfo.fiche(cfg, image(cfg, "Encore.wsquashfs", steam_appid="77"))["steam_error"] == ""
    assert len(steam.calls) == avant


# ------------------------------------------------------------------ saisies, choix, routes

def test_saisie_et_choix(cfg, steam):
    steam.apps = {10: app_data("Jeu"), 30: app_data("Un autre")}
    info = image(cfg)
    gameinfo.saisir_resume(cfg, info.id, "  Mon résumé.  ")
    assert gameinfo.fiche(cfg, info)["summary"]["text"] == "Mon résumé."
    gameinfo.choisir_jeu(cfg, info.id, 30)
    got = gameinfo.fiche(cfg, info)
    assert got["steam"]["app_id"] == 30 and got["steam_choice"] == "game" and got["summary"]["source"] == "manual"
    gameinfo.choisir_jeu(cfg, info.id, None)
    assert gameinfo.fiche(cfg, info)["steam"] is None
    gameinfo.renommer(cfg, info.id, "win/Nouveau")
    assert gameinfo._user(cfg) == {"win/Nouveau": {"summary": "Mon résumé.", "app_id": 0}}
    gameinfo.saisir_resume(cfg, "win/Nouveau", "")
    gameinfo.jeu_automatique(cfg, "win/Nouveau")
    assert gameinfo._user(cfg) == {}


@pytest.fixture
def client(cfg, monkeypatch):
    info = image(cfg)
    monkeypatch.setattr(library_index, "find_image", lambda settings, image_id: info)
    main.app.dependency_overrides[deps.current_settings] = lambda: cfg
    monkeypatch.setattr(deps, "settings", cfg)
    yield TestClient(main.app, headers={"x-wsfs-token": ""})
    main.app.dependency_overrides.clear()


def test_routes(cfg, steam, client):
    steam.apps = {10: app_data("Jeu"), 30: app_data("Jeu II")}
    url = "/api/image/info"
    assert client.get(url, params={"id": "win/Jeu"}).json()["steam"]["app_id"] == 10
    put = client.put(f"{url}/summary", params={"id": "win/Jeu"}, json={"text": "À moi"})
    assert put.json()["summary"]["text"] == "À moi"
    games = client.get(f"{url}/games", params={"id": "win/Jeu", "q": "Jeu"}).json()["games"]
    assert [g["app_id"] for g in games] == [10, 30]
    assert client.put(f"{url}/game", params={"id": "win/Jeu"}, json={"app_id": 30}).json()["steam"]["name"] == "Jeu II"
    assert client.put(f"{url}/game", params={"id": "win/Jeu"}, json={"app_id": None}).json()["steam_choice"] == "none"
    assert client.delete(f"{url}/game", params={"id": "win/Jeu"}).json()["steam"]["app_id"] == 10
    assert client.put(f"{url}/game", params={"id": "win/Jeu"}, json={"app_id": "../x"}).status_code == 422
    assert client.put(f"{url}/summary", params={"id": "win/Jeu"}, json={"text": "x" * 10_001}).status_code == 422
    steam.down = True
    assert client.get(f"{url}/games", params={"id": "win/Jeu", "q": "Jeu"}).status_code == 502


def test_reglage_enregistre_et_relu(cfg, client, monkeypatch):
    assert client.get("/api/config").json()["game_info_online"] is True
    assert client.put("/api/config/game_info", json={"online": False}).json()["game_info_online"] is False
    assert json.loads(cfg.runtime_config_file.read_text())["game_info_online"] is False
    assert client.get("/api/image/info/games", params={"id": "win/Jeu", "q": "Jeu"}).status_code == 409
    monkeypatch.setenv("WSQUASHFS_MGR_RUNTIME_CONFIG_FILE", str(cfg.runtime_config_file))
    assert get_settings().game_info_online is False
