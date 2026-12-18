"""Suppression d'une image (services/image_delete.py) : voisins, aperçu limité aux clients où le jeu
est installé, refus avant toute suppression, désinstallations reportées au retour d'un client."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.models import ImageInfo
from app.services import archive_watch, image_delete, install, saves_archive, saves_sync
from tests import test_archive_watch as _aw
from tests.test_archive_watch import KEY

clock, settings, watch = _aw.clock, _aw.settings, _aw.watch      # fixtures partagées
from tests.test_saves_archive import GAME


def img(tmp_path: Path, name: str = GAME) -> ImageInfo:
    path = tmp_path / "roms" / "win" / f"{name}.wsquashfs"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 10)
    return ImageInfo(path=path, name=name, system="win", save_key=KEY)


STEAMBOX = {"id": "m1", "name": "SteamBox", "ok": True, "games": [f"{GAME}.wsquashfs"], "folders": [], "others": []}
AIBOX = {"id": "m2", "name": "aibox", "ok": True, "games": ["Autre.wsquashfs"], "folders": [], "others": []}
DECK = {"id": "m3", "name": "steamdeck", "ok": False, "games": [], "folders": [], "others": []}
STATUS = {"machines": [STEAMBOX, AIBOX, DECK]}


def test_siblings_lists_existing_neighbours(tmp_path):
    info = img(tmp_path)
    old = info.path.with_name(info.path.name + ".old")
    override = info.path.with_name(info.path.name + ".autorun")
    old.write_bytes(b"o")
    override.write_text("CMD=x\n")
    assert image_delete.siblings(info.path) == [info.path, old, override]


def test_preview_targets_only_installed_clients(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(image_delete, "refusal", lambda s, game, status: "")
    [item] = image_delete.preview(settings, [img(tmp_path)], STATUS)
    assert item["game"] == KEY and item["name"] == GAME
    assert item["installed"] == [{"id": "m1", "name": "SteamBox"}]
    assert item["offline"] == [{"id": "m3", "name": "steamdeck"}]
    assert [f["name"] for f in item["files"]] == [f"{GAME}.wsquashfs"] and item["files"][0]["size"] == 10
    assert item["refusal"] == ""


def test_refusal_conflict_and_client_ahead(settings, monkeypatch):
    monkeypatch.setattr(saves_sync, "conflict_versions", lambda s, game: [{"v": 1}])
    assert "conflit" in image_delete.refusal(settings, KEY, STATUS)
    monkeypatch.setattr(saves_sync, "conflict_versions", lambda s, game: [])
    seen = []

    def ahead(s, game, machine, auto):
        seen.append(machine["id"])
        return "copie plus récente sur SteamBox : l'envoyer au manager d'abord" if machine["id"] == "m1" else ""

    monkeypatch.setattr(saves_sync, "_client_ahead", ahead)
    assert image_delete.refusal(settings, KEY, STATUS).startswith("copie plus récente sur SteamBox")
    assert "m3" not in seen                                      # hors ligne : pas interrogé


def test_pending_uninstalls_roundtrip(settings):
    image_delete.add_pending(settings, GAME, ["m3"])
    image_delete.add_pending(settings, "Autre", ["m3", "m1"])
    assert image_delete.pending_for(settings, "m3") == [GAME, "Autre"]
    image_delete.drop_pending(settings, GAME, "m3")
    assert image_delete.pending_for(settings, "m3") == ["Autre"]
    assert image_delete.pending_for(settings, "m1") == ["Autre"]


def test_catch_up_uninstalls_before_archive_discard(settings, watch, monkeypatch):
    from tests.test_saves_archive import gz, put_version
    put_version(settings, KEY, gz("v1"))
    saves_archive.store_archive(settings, KEY, "suppression")
    saves_archive.drop_reserve(settings, KEY)
    saves_archive.set_pending(settings, KEY, ["m3"])
    image_delete.add_pending(settings, GAME, ["m3"])
    calls = []

    def fake_uninstall(s, name, machine_ids, job=None):
        calls.append(("uninstall", name, machine_ids))
        return {"name": name, "results": [{"machine_id": "m3", "ok": True, "message": "désinstallé"}]}

    def fake_delete(s, game, machine_id):
        calls.append(("discard", game, machine_id))
        return {"pending": False, "ok": True}

    monkeypatch.setattr(install, "uninstall", fake_uninstall)
    monkeypatch.setattr(saves_sync, "_archive_delete", fake_delete)
    monkeypatch.setattr(saves_sync, "catch_up_refusal", lambda s, game, machine_id: "")
    archive_watch.client_seen(settings, "m3")
    assert calls == [("uninstall", GAME + ".wsquashfs", ["m3"]), ("discard", KEY, "m3")]
    assert image_delete.pending_for(settings, "m3") == []


def test_catch_up_keeps_pending_uninstall_on_failure(settings, watch, monkeypatch):
    image_delete.add_pending(settings, GAME, ["m3"])
    monkeypatch.setattr(install, "uninstall", lambda s, name, ids, job=None: {
        "name": name, "results": [{"machine_id": "m3", "ok": False, "message": "jeu en cours"}]})
    archive_watch.client_seen(settings, "m3")
    assert image_delete.pending_for(settings, "m3") == [GAME]


# ------------------------------------------------------------------ tâche « delete »

def _task(info: ImageInfo, machines=("m1",), offline=("m3",)):
    from types import SimpleNamespace
    return SimpleNamespace(image=info.id, image_path=str(info.path), params={
        "game": KEY, "name": info.name, "machines": list(machines), "offline": list(offline)})


def test_run_delete_order(settings, tmp_path, monkeypatch):
    from app import library_index
    info = img(tmp_path)
    old = info.path.with_name(info.path.name + ".old")
    old.write_bytes(b"o")
    calls = []
    monkeypatch.setattr(image_delete, "refusal", lambda s, game, status: "")
    monkeypatch.setattr(library_index, "refresh_library",
                        lambda s, force: calls.append(("refresh", info.path.exists())) or [])
    monkeypatch.setattr(install, "uninstall", lambda s, name, ids, job=None: calls.append(("uninstall", name, ids)) or {
        "name": name, "results": [{"machine_id": "m1", "ok": True, "message": "désinstallé de SteamBox"}]})
    monkeypatch.setattr(saves_sync, "archive", lambda s, games, origin, job=None: calls.append(("archive", games, origin)) or {
        "results": [{"game": KEY, "ok": True, "message": "archivé sur le manager"}]})
    from tests.test_saves_archive import gz, put_version
    put_version(settings, KEY, gz("v1"))                         # sauvegardes sur le manager
    task = _task(info)
    image_delete.run_delete(settings, task, None)
    assert not info.path.exists() and not old.exists()
    assert calls == [("refresh", False), ("uninstall", GAME + ".wsquashfs", ["m1"]), ("archive", [KEY], "suppression")]
    assert image_delete.pending_for(settings, "m3") == [GAME]
    assert [f["name"] for f in task.params["result"]["files"]] == [old.name, info.path.name]


def test_run_delete_unreachable_installed_client_becomes_pending(settings, tmp_path, monkeypatch):
    from app import library_index
    info = img(tmp_path)
    monkeypatch.setattr(image_delete, "refusal", lambda s, game, status: "")
    monkeypatch.setattr(library_index, "refresh_library", lambda s, force: [])
    monkeypatch.setattr(install, "uninstall", lambda s, name, ids, job=None: {
        "name": name, "results": [{"machine_id": "m1", "ok": False, "message": "connexion refusée", "unreachable": True}]})
    monkeypatch.setattr(saves_sync, "archive", lambda s, games, origin, job=None: {"results": []})
    image_delete.run_delete(settings, _task(info, offline=()), None)
    assert image_delete.pending_for(settings, "m1") == [GAME]


def test_run_delete_file_error_stops(settings, tmp_path, monkeypatch):
    from app.services.errors import ManagerError
    info = img(tmp_path)
    calls = []
    monkeypatch.setattr(image_delete, "refusal", lambda s, game, status: "")
    monkeypatch.setattr(image_delete, "_unlink", lambda p: (_ for _ in ()).throw(PermissionError("lecture seule")))
    monkeypatch.setattr(install, "uninstall", lambda *a, **k: calls.append("uninstall"))
    monkeypatch.setattr(saves_sync, "archive", lambda *a, **k: calls.append("archive"))
    with pytest.raises(ManagerError, match="lecture seule"):
        image_delete.run_delete(settings, _task(info), None)
    assert calls == [] and image_delete.pending_for(settings, "m3") == []


def test_run_delete_refused_touches_nothing(settings, tmp_path, monkeypatch):
    from app.services.errors import ManagerError
    info = img(tmp_path)
    monkeypatch.setattr(image_delete, "refusal", lambda s, game, status: "conflit de sauvegardes à départager d'abord")
    with pytest.raises(ManagerError, match="conflit"):
        image_delete.run_delete(settings, _task(info), None)
    assert info.path.exists()


def test_run_delete_without_saves_skips_archive(settings, tmp_path, monkeypatch):
    from app import library_index
    info = img(tmp_path)
    calls = []
    monkeypatch.setattr(image_delete, "refusal", lambda s, game, status: "")
    monkeypatch.setattr(library_index, "refresh_library", lambda s, force: [])
    monkeypatch.setattr(saves_sync, "archive", lambda *a, **k: calls.append("archive"))
    task = _task(info, machines=(), offline=())
    image_delete.run_delete(settings, task, None)
    assert calls == [] and task.params["result"]["results"] == []


# ------------------------------------------------------------------ relecture finale

def test_siblings_keeps_neighbour_another_version_uses(tmp_path):
    a, b = img(tmp_path, "Jeu (v1.0)"), img(tmp_path, "Jeu (v1.1)")
    shared = a.path.with_name("Jeu.wsquashfs.autorun")           # surcharge restée d'une image disparue
    shared.write_text("CMD=x\n")
    assert shared not in image_delete.siblings(a.path)
    assert b.path.exists()


def test_run_delete_removes_image_last(settings, tmp_path, monkeypatch):
    from app.services.errors import ManagerError
    info = img(tmp_path)
    old = info.path.with_name(info.path.name + ".old")
    old.write_bytes(b"o")
    monkeypatch.setattr(image_delete, "refusal", lambda s, game, status: "")
    real = image_delete._unlink

    def unlink(p):
        if p == old:
            raise PermissionError("lecture seule")
        real(p)

    monkeypatch.setattr(image_delete, "_unlink", unlink)
    with pytest.raises(ManagerError):
        image_delete.run_delete(settings, _task(info), None)
    assert info.path.exists()                                   # relançable depuis l'interface


def test_run_delete_busy_reachable_client_is_a_failure_not_pending(settings, tmp_path, monkeypatch):
    from app import library_index
    info = img(tmp_path)
    monkeypatch.setattr(image_delete, "refusal", lambda s, game, status: "")
    monkeypatch.setattr(library_index, "refresh_library", lambda s, force: [])
    monkeypatch.setattr(install, "uninstall", lambda s, name, ids, job=None: {"name": name, "results": [
        {"machine_id": "m1", "ok": False, "message": "jeu monté ou en cours : suppression refusée"}]})
    task = _task(info, offline=())
    image_delete.run_delete(settings, task, None)
    assert image_delete.pending_for(settings, "m1") == []
    assert task.params["result"]["results"][0]["ok"] is False


def test_run_delete_refuses_running_game(settings, tmp_path, monkeypatch):
    from app.services import scan
    from app.services.errors import ManagerError
    info = img(tmp_path)
    monkeypatch.setattr(image_delete, "refusal", lambda s, game, status: "")
    monkeypatch.setattr(scan, "image_in_use", lambda image, key="": True)
    with pytest.raises(ManagerError, match="en cours"):
        image_delete.run_delete(settings, _task(info), None)
    assert info.path.exists()


def test_catch_up_drops_pending_when_image_is_back(settings, watch, monkeypatch):
    from app.services import scan
    image_delete.add_pending(settings, GAME, ["m3"])
    monkeypatch.setattr(scan, "library_names", lambda s: {KEY: GAME})      # image revenue
    calls = []
    monkeypatch.setattr(install, "uninstall", lambda *a, **k: calls.append(1))
    archive_watch.client_seen(settings, "m3")
    assert calls == [] and image_delete.pending_for(settings, "m3") == []


def test_install_clears_pending_uninstall(settings, tmp_path, monkeypatch):
    from types import SimpleNamespace
    image_delete.add_pending(settings, GAME, ["m3", "m1"])
    monkeypatch.setattr(install, "install", lambda s, image, machines, job=None: {"results": []})
    task = SimpleNamespace(params={"op": "install", "machines": ["m3"]},
                           image_path=str(tmp_path / f"{GAME}.wsquashfs"))
    install.run_install(settings, task, SimpleNamespace(log=lambda *a: None))
    assert image_delete.pending_for(settings, "m3") == [] and image_delete.pending_for(settings, "m1") == [GAME]


def _library(tmp_path):
    from app.config import Settings
    roms = tmp_path / "bib" / "roms"
    (roms / "win").mkdir(parents=True)
    return roms, Settings(saves_dir=tmp_path / "bs", state_dir=tmp_path / "bstate", roms_dirs=[str(roms)])


def test_catch_up_reads_the_library_before_uninstalling(tmp_path, monkeypatch):
    """Client revenu avant la première analyse : l'image de retour garde le jeu installé."""
    roms, settings = _library(tmp_path)
    (roms / "win" / f"{GAME}.wsquashfs").write_bytes(b"x")
    calls = []
    monkeypatch.setattr(install, "uninstall", lambda s, name, ids, job=None: calls.append(name) or {"results": []})
    image_delete.add_pending(settings, GAME, ["m3"])
    image_delete.catch_up(settings, "m3")
    assert calls == [] and image_delete.pending_for(settings, "m3") == []


@pytest.mark.parametrize("state", ["absent", "vide"])
def test_catch_up_waits_when_the_library_is_unmounted(tmp_path, monkeypatch, state):
    roms, settings = _library(tmp_path)
    (roms / "win").rmdir()
    if state == "absent":
        roms.rmdir()
    calls = []
    monkeypatch.setattr(install, "uninstall", lambda s, name, ids, job=None: calls.append(name) or {"results": []})
    image_delete.add_pending(settings, GAME, ["m3"])
    image_delete.catch_up(settings, "m3")
    assert calls == [] and image_delete.pending_for(settings, "m3") == [GAME]


def test_catch_up_is_not_held_by_an_empty_system_folder(tmp_path, monkeypatch):
    """Un dossier de système sans jeu, à côté d'autres qui en ont, n'est pas un partage absent."""
    roms, settings = _library(tmp_path)
    (roms / "arcade").mkdir()
    (roms / "arcade" / "Autre.wsquashfs").write_bytes(b"x")
    settings.roms_dirs = [str(roms / "win"), str(roms / "arcade")]
    calls = []
    monkeypatch.setattr(install, "uninstall", lambda s, name, ids, job=None: calls.append(name) or {"results": [{"ok": True}]})
    image_delete.add_pending(settings, GAME, ["m3"])
    image_delete.catch_up(settings, "m3")
    assert calls == [GAME + ".wsquashfs"] and image_delete.pending_for(settings, "m3") == []
