"""Ajout d'un jeu au Steam des clients (services/steam.py, /api/steam). Les clients sont les faux agents de
test_install.py, contrôlés par le contrat ; les images viennent d'un faux artset.images."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from test_install import (
    NAME,
    _url,
    games_agents,  # noqa: F401  (fixture)
    make_image,
)
from test_saves import associate, machine_ids, make_settings

from app import auth, deps, library_index, main
from app.services import archive_watch, artset, image_delete, install, steam
from app.services.artwork import Artwork
from app.services.tasks import TaskQueue

ID = "arcade/Jeu"


@pytest.fixture
def rig(tmp_path, monkeypatch, games_agents):  # noqa: F811
    """(clients, réglages, faux agents par nom) : une image, et les images Steam du jeu sans bannière."""
    settings = make_settings(tmp_path)
    image = make_image(tmp_path, 5000)
    settings.mode = "connecte"
    settings.roms_dirs = [tmp_path / "roms" / "arcade"]
    arts = {}
    for kind in ("cover", "hero", "logo", "icon"):
        path = tmp_path / f"{kind}.png"
        path.write_bytes(b"\x89PNG" + kind.encode())
        arts[kind] = Artwork(path, "image/png", "test")
    calls = []
    monkeypatch.setattr(artset, "images", lambda s, i: calls.append(i.id) or (dict(arts), []))
    queue = TaskQueue(tmp_path / "tasks.json", handlers={k: deps.queue.handlers[k] for k in ("install", "steam", "delete", "rename")})
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(deps, "queue", queue)
    library_index.refresh_library(settings, force=True)
    queue.start()
    agents = {}

    class Rig:
        client = TestClient(main.app, headers={"x-wsfs-token": ""})

        def add(self, host, installed=True, **steam_state):
            data = image.read_bytes()
            agents[host] = games_agents(host, games={NAME: data} if installed else {}, steam=steam_state or {"running": False})
            associate(settings, agents[host])
            return machine_ids(settings)[host]

        def run(self, path, body):
            reply = self.client.post(path, json=body)
            assert reply.status_code == 200, reply.text
            ids = reply.json().get("tasks") or [reply.json()["task"]]
            end = time.monotonic() + 10
            while any(queue.get(i).status in ("pending", "running") for i in ids):
                assert time.monotonic() < end, "tâche trop longue"
                time.sleep(0.01)
            return queue.get(ids[0])

        def status(self):
            return {m["name"]: m for m in self.client.get("/api/install/status").json()["machines"]}

    r = Rig()
    r.settings, r.agents, r.image, r.calls = settings, agents, image, calls
    r.shortcuts = lambda host: agents[host]["st"]["steam"]["shortcuts"]
    yield r
    queue.stop()


def messages(task) -> list[str]:
    return [r["message"] for r in task.params["result"]["results"]]


def add_body(*machines, op="add", title=""):
    return {"op": op, "games": [{"id": ID, "title": title}], "machines": list(machines)}


def test_add_sends_title_and_images(rig):
    a, b = rig.add("salon"), rig.add("bureau", running=True)
    task = rig.run("/api/steam", add_body(a, b, title=" Mon jeu "))
    assert task.status == "done", task.error
    assert messages(task) == ["ajouté à Steam, sans bannière", "ajouté à la fermeture de Steam, sans bannière"]
    assert rig.shortcuts("salon")[NAME]["title"] == "Mon jeu"
    assert rig.shortcuts("salon")[NAME]["art"] == {k: b"\x89PNG" + k.encode() for k in ("cover", "hero", "logo", "icon")}
    assert rig.calls == [ID]                                       # images cherchées une fois pour les deux clients
    status = rig.status()
    assert status["salon"]["steam"]["games"][NAME] == {"title": "Mon jeu", "pending": "", "art": ["cover", "hero", "icon", "logo"]}
    assert status["bureau"]["steam"]["running"] and status["bureau"]["steam"]["games"][NAME]["pending"] == "add"


def test_known_game_changes_only_on_request(rig):
    """Jeu déjà ajouté (Steam ROM Manager) : l'ajout n'y touche pas ; « art » change ses seules images."""
    a = rig.add("salon", shortcuts={NAME: {"title": "Nom de SRM", "pending": "", "art": {"cover": b"avant"}}})
    assert messages(rig.run("/api/steam", add_body(a, title="Autre"))) == ["déjà dans Steam : rien n'a changé"]
    assert rig.shortcuts("salon")[NAME] == {"title": "Nom de SRM", "pending": "", "art": {"cover": b"avant"}}
    assert rig.calls == []
    assert messages(rig.run("/api/steam", add_body(a, op="art"))) == ["images de Steam mises à jour, sans bannière"]
    shortcut = rig.shortcuts("salon")[NAME]
    assert shortcut["title"] == "Nom de SRM" and shortcut["art"]["cover"] == b"\x89PNGcover"
    assert messages(rig.run("/api/steam", add_body(a, op="remove"))) == ["retiré de Steam"]
    assert rig.shortcuts("salon") == {}
    assert messages(rig.run("/api/steam", add_body(a, op="remove"))) == ["pas dans Steam"]


def test_refusals_fail_the_task_but_not_the_other_clients(rig):
    a, b, c = rig.add("salon", present=False), rig.add("bureau", installed=False), rig.add("deck")
    task = rig.run("/api/steam", add_body(a, b, c))
    assert task.status == "failed"
    assert messages(task) == ["Steam : Steam absent de cette machine", "Steam : jeu non installé : " + NAME,
                              "ajouté à Steam, sans bannière"]
    assert messages(rig.run("/api/steam", add_body(b, op="art"))) == ["Steam : pas dans Steam : l'ajouter d'abord"]


def test_offline_or_old_client_gets_it_on_return(rig):
    a, b = rig.add("deck"), rig.add("salon")
    url = rig.agents["deck"]["url"]
    _url(rig.settings, "deck", "https://127.0.0.1:1")
    rig.agents["salon"]["st"]["steam"] = None                      # lanceur d'avant l'agent 20
    task = rig.run("/api/steam", add_body(a, b, title="Titre"))
    assert task.status == "done"
    assert messages(task) == ["Steam : fait à son retour", "Steam : fait quand son lanceur sera à jour"]
    status = rig.status()
    assert status["deck"]["steam_waiting"] == status["salon"]["steam_waiting"] == {NAME: "add"}
    assert status["salon"]["ok"] and status["salon"]["steam"] is None
    steam.catch_up(rig.settings, b)                                # toujours ancien : gardé
    assert steam.attentes(rig.settings, b)
    _url(rig.settings, "deck", url)
    steam.catch_up(rig.settings, a)
    assert rig.shortcuts("deck")[NAME]["title"] == "Titre" and "cover" in rig.shortcuts("deck")[NAME]["art"]
    assert steam.attentes(rig.settings, a) == {}


def test_waiting_requests_follow_the_library(rig):
    a = rig.add("deck")
    steam._reporter(rig.settings, a, "add", NAME, ID, "Jeu")
    steam._reporter(rig.settings, a, "art", NAME, ID, "Jeu")
    assert steam.attentes(rig.settings, a)[NAME]["op"] == "add"    # l'ajout enverra les images
    steam.renommer(rig.settings, (NAME, ID), ("Neuf.wsquashfs", "arcade/Neuf"))
    assert steam.attentes(rig.settings, a) == {"Neuf.wsquashfs": {"op": "add", "id": "arcade/Neuf", "title": "Jeu"}}
    steam.catch_up(rig.settings, a)                                # image absente de la bibliothèque : abandonné
    assert steam.attentes(rig.settings, a) == {} and rig.shortcuts("deck") == {}
    # Retrait reporté, puis jeu réinstallé : il ne doit plus quitter Steam
    steam._reporter(rig.settings, a, "remove", NAME, "", "")
    rig.run("/api/install", {"ids": [ID], "machines": [a]})
    assert steam.attentes(rig.settings, a) == {}


def test_install_and_uninstall_options(rig):
    a = rig.add("salon", installed=False)
    task = rig.run("/api/install", {"ids": [ID], "machines": [a]})
    assert len(messages(task)) == 1 and rig.shortcuts("salon") == {}          # case décochée : rien dans Steam
    rig.run("/api/uninstall", {"names": [NAME], "machines": [a]})
    task = rig.run("/api/install", {"ids": [ID], "machines": [a], "steam": True, "steam_title": "Titre"})
    assert messages(task) == ["installé sur salon", "ajouté à Steam, sans bannière"]
    assert rig.shortcuts("salon")[NAME]["title"] == "Titre"
    task = rig.run("/api/uninstall", {"names": [NAME], "machines": [a]})
    assert messages(task) == ["désinstallé de salon"] and NAME in rig.shortcuts("salon")
    task = rig.run("/api/uninstall", {"names": [NAME], "machines": [a], "steam": True})
    assert messages(task) == ["pas installé sur salon", "retiré de Steam"] and rig.shortcuts("salon") == {}


def test_install_on_a_client_without_steam_is_not_a_failure(rig):
    a = rig.add("salon", installed=False, present=False)
    task = rig.run("/api/install", {"ids": [ID], "machines": [a], "steam": True})
    assert task.status == "done" and messages(task)[1] == "Steam : Steam absent de cette machine"


def test_failed_install_adds_nothing(rig):
    a = rig.add("salon", installed=False)
    rig.agents["salon"]["st"]["capacity"] = 10
    task = rig.run("/api/install", {"ids": [ID], "machines": [a], "steam": True})
    assert task.status == "failed" and len(messages(task)) == 1 and rig.shortcuts("salon") == {}


def test_deleted_image_leaves_no_dead_shortcut(rig):
    a = rig.add("salon")
    rig.run("/api/steam", add_body(a))
    image_delete.add_pending(rig.settings, "Jeu", [a])
    rig.image.unlink()
    make_image(rig.image.parents[2], 10, "Autre.wsquashfs")
    library_index.refresh_library(rig.settings, force=True)
    image_delete.catch_up(rig.settings, a)
    assert NAME not in rig.agents["salon"]["st"]["games"] and rig.shortcuts("salon") == {}


def test_returning_client_is_caught_up(rig, monkeypatch):
    seen = []
    monkeypatch.setattr(steam, "catch_up", lambda s, m: seen.append(m))
    archive_watch._catch_up(rig.settings, "x", [])
    assert seen == ["x"]


def test_restart(rig):
    a = rig.add("salon", running=True)
    reply = rig.client.post(f"/api/steam/machines/{a}/restart")
    assert reply.json() == {"closed": True, "relaunch": True, "managed_by": ""}
    _url(rig.settings, "salon", "https://127.0.0.1:1")
    assert rig.client.post(f"/api/steam/machines/{a}/restart").status_code == 502
    assert rig.client.post("/api/steam/machines/inconnu/restart").status_code == 404


def test_request_validation(rig):
    a = rig.add("salon")
    post = rig.client.post
    assert post("/api/steam", json={**add_body(a), "op": "erase"}).status_code == 422
    assert post("/api/steam", json=add_body(a, title="a\nb")).status_code == 422
    assert post("/api/steam", json=add_body(a, title="x" * 201)).status_code == 422
    assert post("/api/steam", json=add_body(a, a)).status_code == 422
    # Plus de 50 jeux cochés : accepté (404 : ces jeux-là n'existent pas)
    many = [{"id": f"win/Jeu {n}", "title": ""} for n in range(400)]
    assert post("/api/steam", json={**add_body(a), "games": many}).status_code == 404
    assert post("/api/steam", json=add_body("inconnu")).status_code == 404
    assert post("/api/steam", json={"op": "add", "games": [{"id": "arcade/Absent"}], "machines": [a]}).status_code == 404
    assert post("/api/install", json={"ids": [ID], "machines": [a], "steam_title": "a\nb"}).status_code == 422
    assert auth.needs_connection("/api/steam") and auth.needs_connection(f"/api/steam/machines/{a}/restart")


def test_last_known_steam_state_is_kept_offline(rig):
    rig.add("deck", shortcuts={NAME: {"title": "Jeu", "pending": "", "art": {}}})
    rig.status()
    _url(rig.settings, "deck", "https://127.0.0.1:1")
    deck = install.status(rig.settings)["machines"][0]
    assert deck["steam"] is None and deck["known"]["steam"] == [NAME]


def test_default_title_drops_the_file_tags(rig):
    info = library_index.find_image(rig.settings, ID)
    assert steam.titre(info) == "Jeu"
    assert steam.titre(info.model_copy(update={"name": "F1 22 (2022) [v1.2]"})) == "F1 22"
    assert steam.titre(info.model_copy(update={"name": "(2022)"})) == "(2022)"
