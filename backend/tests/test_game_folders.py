"""Dossiers de jeu `*.pc` (mode Batocera) : entrées « dossier » de la bibliothèque, surcharge
d'autorun à côté du dossier, refus des actions de reconstruction, sauvegardes rattachées,
et `*.wine` (atelier d'empaquetage) hors des jeux."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import deps, library_index, main
from app.config import Settings
from app.services import saves_status
from app.services import scan
from app.services.tasks import TaskQueue

AUTORUN = b"REM jeu\r\nCMD=Jeu.exe\r\nDIR=bin\r\n"


@pytest.fixture
def roms(tmp_path, monkeypatch):
    """roms/win : Jeu.pc (autorun, sauvegardes), Jeu.wine (atelier), Autre.pc sans autorun,
    et une image Jeu.wsquashfs pour une même clé de sauvegardes."""
    win = tmp_path / "roms" / "win"
    (win / "Jeu.pc" / "bin").mkdir(parents=True)
    (win / "Jeu.pc" / "bin" / "Jeu.exe").write_bytes(b"MZ")
    (win / "Jeu.pc" / "autorun.cmd").write_bytes(AUTORUN)
    (win / "Autre.pc").mkdir()
    (win / "Jeu.wine").mkdir()
    (win / "Jeu.wine" / "system.reg").write_bytes(b"x")
    (win / "Avec.wsquashfs").write_bytes(b"")
    (win / "Avec.pc").mkdir()
    docs = tmp_path / "saves" / "Jeu" / "pfx" / "drive_c" / "users" / "steamuser" / "Documents"
    docs.mkdir(parents=True)
    (docs / "slot.sav").write_bytes(b"12345")
    monkeypatch.setattr(scan, "_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(scan, "unsquashfs_cat", lambda settings, image, member: None)
    for key, value in {"roms_dirs": [str(tmp_path / "roms")], "saves_dir": tmp_path / "saves",
                       "tmp_dir": tmp_path / "tmp", "state_dir": tmp_path / "state"}.items():
        monkeypatch.setattr(deps.settings, key, value)
    library_index.library.clear()
    return tmp_path / "roms" / "win"


@pytest.fixture
def client(roms):
    return TestClient(main.app, headers={"x-wsfs-token": ""})


def _by_id(client):
    return {i["id"]: i for i in client.get("/api/library").json()}


def _edit(lines, **extra):
    return {"lines": lines, "eol": "\r\n", "trailing_eol": True, **extra}


def test_folder_appears_as_game_with_its_own_id(client):
    library = _by_id(client)
    assert library["win/Jeu.pc"]["kind"] == "folder"
    assert library["win/Jeu.pc"]["name"] == "Jeu"
    assert library["win/Jeu.pc"]["cmd"] == "Jeu.exe" and library["win/Jeu.pc"]["dir"] == "bin"
    assert library["win/Jeu.pc"]["size"] == len(b"MZ") + len(AUTORUN)
    assert library["win/Autre.pc"]["kind"] == "folder" and library["win/Autre.pc"]["cmd"] is None


def test_image_and_folder_with_same_name_are_distinct(client):
    library = _by_id(client)
    assert library["win/Avec"]["kind"] == "image"
    assert library["win/Avec.pc"]["kind"] == "folder"


def test_wine_folder_is_not_a_game(client):
    library = _by_id(client)
    assert "win/Jeu.wine" not in library and "win/Jeu" not in library
    assert all(not game_id.endswith(".wine") for game_id in library)


def _save(client, text, **extra):
    sha = client.get("/api/image/autorun", params={"id": "win/Jeu.pc"}).json()["sha"]
    return client.put("/api/folders/autorun", params={"id": "win/Jeu.pc"},
                      json={"text": text, "base_sha": sha, **extra})


def test_autorun_saved_in_the_folder_without_override(client, roms):
    r = _save(client, "REM jeu\nCMD=Autre.exe\nDIR=bin\nHIDRAW=1\n")
    assert r.status_code == 200, r.text
    assert (roms / "Jeu.pc" / "autorun.cmd").read_bytes() == b"REM jeu\r\nCMD=Autre.exe\r\nDIR=bin\r\nHIDRAW=1\r\n"
    assert not (roms / "Jeu.pc.autorun").exists()
    game = _by_id(client)["win/Jeu.pc"]
    assert (game["cmd"], game["hidraw"], game["override"]) == ("Autre.exe", True, [])


def test_autorun_saves_chain_with_the_returned_sha(client, roms):
    sha = _save(client, "CMD=Jeu.exe\n").json()["sha"]
    r = client.put("/api/folders/autorun", params={"id": "win/Jeu.pc"},
                   json={"text": "CMD=Jeu.exe\nLANG=fr_FR\n", "base_sha": sha})
    assert r.status_code == 200 and r.json()["sha"] != sha


def test_existing_override_is_absorbed(client, roms):
    (roms / "Jeu.pc.autorun").write_bytes(b"HIDRAW=1\r\n")
    assert _by_id(client)["win/Jeu.pc"]["override"] == ["HIDRAW"]
    # Refus (sans CMD) : la surcharge reste
    assert _save(client, "DIR=bin\n", drop_override=True).status_code == 422
    assert (roms / "Jeu.pc.autorun").exists()
    text = client.get("/api/image/autorun", params={"id": "win/Jeu.pc"}).json()["effective"]
    assert _save(client, text, drop_override=True).status_code == 200
    assert not (roms / "Jeu.pc.autorun").exists()
    assert (roms / "Jeu.pc" / "autorun.cmd").read_bytes() == AUTORUN + b"HIDRAW=1\r\n"


def test_override_route_refused_for_a_folder(client, roms):
    r = client.put("/api/image/override", params={"id": "win/Jeu.pc"}, json=_edit(["CMD=x.exe"]))
    assert r.status_code == 409
    assert not (roms / "Jeu.pc.autorun").exists()


@pytest.mark.parametrize("target", ["image", "override"])
def test_mass_autorun_writes_in_the_folder(client, roms, target):
    (roms / "Jeu.pc.autorun").write_bytes(b"LANG=fr_FR\r\n")
    body = {"ids": ["win/Jeu.pc", "win/Autre.pc"], "target": target,
            "ops": [{"op": "set", "key": "HIDRAW", "value": "1"}]}
    preview = client.post("/api/mass/autorun/preview", json=body).json()
    assert preview["ready"] == 1 and preview["space"] == []
    r = client.post("/api/mass/autorun", json=body).json()
    assert r["folders"] == ["win/Jeu.pc"] and r["tasks"] == []
    assert r["skipped"] == [{"id": "win/Autre.pc", "reason": "autorun sans CMD"}]
    assert (roms / "Jeu.pc" / "autorun.cmd").read_bytes() == AUTORUN + b"LANG=fr_FR\r\nHIDRAW=1\r\n"
    assert not (roms / "Jeu.pc.autorun").exists()


def test_mass_commit_writes_the_override_in_the_folder(client, roms):
    (roms / "Jeu.pc.autorun").write_bytes(b"HIDRAW=1\r\n")
    r = client.post("/api/mass/override/commit", json={"ids": ["win/Jeu.pc"]}).json()
    assert r == {"tasks": [], "folders": ["win/Jeu.pc"], "skipped": []}
    assert b"HIDRAW=1" in (roms / "Jeu.pc" / "autorun.cmd").read_bytes()


def test_autorun_read_comes_from_folder(client):
    r = client.get("/api/image/autorun", params={"id": "win/Jeu.pc"}).json()
    assert r["found"] is True and "CMD=Jeu.exe" in r["text"]


def test_folder_rebuild_routes_refused_with_409(client):
    detail = "dossier : pas d'image à reconstruire"
    for response in (
        client.post("/api/image/autorun", params={"id": "win/Jeu.pc"}, json=_edit(["CMD=x.exe"])),
        client.post("/api/image/autorun/preview", params={"id": "win/Jeu.pc"}, json=_edit(["CMD=x.exe"])),
        client.post("/api/image/relink", params={"id": "win/Jeu.pc"}, json={}),
        client.post("/api/image/update", params={"id": "win/Jeu.pc"},
                    json={"source": "/tmp", "anchor": ""}),
        client.post("/api/image/old/validate", params={"id": "win/Jeu.pc"}),
    ):
        assert response.status_code == 409, response.text
        assert response.json()["detail"]
    assert client.post("/api/image/relink", params={"id": "win/Jeu.pc"}, json={}).json()["detail"] == detail


def test_folder_files_listed(client, roms):
    (roms / "Jeu.pc" / "bin data").mkdir()
    r = client.get("/api/image/files", params={"id": "win/Jeu.pc"}).json()
    assert r["files"] == ["autorun.cmd", "bin", "bin/Jeu.exe", "bin data"]
    r = client.get("/api/image/files", params={"id": "win/Jeu.pc", "q": "jeu.EXE"}).json()
    assert r["files"] == ["bin/Jeu.exe"] and r["total"] == 4


def test_folder_journal_has_its_trials_and_packs(client, monkeypatch, tmp_path):
    queue = TaskQueue(tmp_path / "state" / "tasks.json", deps.queue.handlers)
    monkeypatch.setattr(deps, "queue", queue)
    queue.submit("trial", "win/Jeu.pc", None, {})
    queue.submit("pack", "win/Jeu", None, {})
    queue.submit("verify", "win/Avec", None, {})
    kinds = {t["kind"] for t in client.get("/api/tasks", params={"image": "win/Jeu.pc"}).json()}
    assert kinds == {"trial", "pack"}


def test_saves_route_accepts_folder(client, monkeypatch):
    """L'état des sauvegardes d'un dossier : la clé du jeu est « Jeu » (sans .pc)."""
    seen = {}

    def fake_status(settings, games=None, refresh=False):
        seen["games"] = games
        return {"games": {}}

    monkeypatch.setattr(saves_status, "status", fake_status)
    monkeypatch.setattr(deps.settings, "mode", "connecte", raising=False)
    r = client.get("/api/saves/status", params={"id": "win/Jeu.pc"})
    assert r.status_code == 200, r.text
    assert seen["games"] == ["Jeu"]


def test_saves_size_shared_by_image_and_folder(client):
    library = _by_id(client)
    assert library["win/Jeu.pc"]["saves_size"] == 5
    assert library["win/Jeu.pc"]["saves_present"] is True


def test_saves_row_gets_folder_system_without_image(roms, tmp_path):
    settings = Settings(roms_dirs=[str(tmp_path / "roms")])
    assert saves_status.game_systems(settings, ttl=0)["Jeu"] == "win"
    assert saves_status.system_of(settings, "Jeu") == "win"


def test_folder_cache_refreshes_on_autorun_change(client, roms):
    assert _by_id(client)["win/Jeu.pc"]["cmd"] == "Jeu.exe"
    (roms / "Jeu.pc" / "autorun.cmd").write_bytes(b"CMD=Nouveau.exe\r\n")
    assert _by_id(client)["win/Jeu.pc"]["cmd"] == "Nouveau.exe"


def test_folder_cover_read_from_folder(client, roms):
    cover = roms / "Jeu.pc" / ".wsquashfs"
    cover.mkdir()
    (cover / "cover").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 8)
    response = client.get("/api/image/art", params={"id": "win/Jeu.pc", "kind": "icon"})
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"


def test_folder_cover_is_revalidated_by_the_browser(client, roms):
    # L'illustration d'un dossier peut changer sans que le dossier change de date : jamais servie
    # par le cache du navigateur, contrairement à celle d'une image
    cover = roms / "Jeu.pc" / ".wsquashfs"
    cover.mkdir()
    (cover / "cover").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 8)
    for kind in ("icon", "cover"):
        response = client.get("/api/image/art", params={"id": "win/Jeu.pc", "kind": kind})
        assert "no-cache" in response.headers["cache-control"]
