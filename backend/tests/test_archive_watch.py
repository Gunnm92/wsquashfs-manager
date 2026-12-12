"""Archivage par événements (services/archive_watch.py) : échéance de 24 h posée quand une relecture
de la bibliothèque ne trouve plus l'image, restauration quand elle revient, reprise au retour d'un
client. Minuteur et horloge injectés : aucun test n'attend réellement."""

from __future__ import annotations

import json
from pathlib import Path
from typing import ClassVar

import pytest

from app.models import ImageInfo
from app.services import archive_watch, saves_archive, saves_status, saves_store, saves_sync
from app.services.errors import ManagerError
from app.services.saves import tech_name
from tests.test_saves import agents, associate, machine_ids, make_settings  # noqa: F401 (fixture)
from tests.test_saves_archive import GAME, gz, put_version

KEY = tech_name(GAME)              # la réserve range les jeux sous leur nom technique


class FakeTimer:
    """threading.Timer factice : garde le délai, ne part que sur fire()."""

    made: ClassVar[list[FakeTimer]] = []

    def __init__(self, delay, fn, args=()):
        self.delay, self.fn, self.args, self.cancelled, self.daemon = delay, fn, args, False, False
        FakeTimer.made.append(self)

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn(*self.args)


def live(game: str = KEY) -> list[FakeTimer]:
    return [t for t in FakeTimer.made if not t.cancelled and t.args == (game,)]


@pytest.fixture
def clock():
    return [1_000_000.0]


@pytest.fixture
def settings(tmp_path, monkeypatch):
    from app.services import scan
    s = make_settings(tmp_path)
    s.mode = "connecte"
    root = tmp_path / "roms"
    (root / "win").mkdir(parents=True)
    (root / "win" / "Autre.wsquashfs").write_bytes(b"img")      # partage monté : pas vide
    s.roms_dirs = [str(root)]
    monkeypatch.setattr(scan, "_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(scan, "unsquashfs_cat", lambda settings, image, member: None)
    scan.scan_all(s)                                             # bibliothèque analysée
    return s


@pytest.fixture
def watch(settings, clock):
    FakeTimer.made.clear()
    submitted: list[tuple[list[str], str]] = []
    archive_watch.start(lambda: settings, lambda games, origin: submitted.append((games, origin)),
                        timer=FakeTimer, now=lambda: clock[0], background=lambda fn: fn())
    yield submitted
    archive_watch.stop()


def image(name: str) -> ImageInfo:
    return ImageInfo(path=Path(f"/roms/win/{name}.wsquashfs"), name=name, system="win")


def deadlines(settings) -> dict:
    path = settings.state_dir / "archive-watch.json"
    return json.loads(path.read_text()) if path.exists() else {}


def test_missing_image_arms_a_24h_deadline(settings, watch, clock):
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [image("Autre")])
    assert deadlines(settings) == {KEY: clock[0] + 86400}
    [timer] = live()
    assert timer.delay == 86400
    archive_watch.observe(settings, [image("Autre")])           # relu : pas de nouvelle échéance
    assert deadlines(settings) == {KEY: clock[0] + 86400} and len(live()) == 1


def test_deadline_submits_an_auto_archive(settings, watch, monkeypatch):
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [])
    monkeypatch.setattr(saves_sync, "archive_refusal", lambda s, g, auto: "")
    live()[0].fire()
    assert watch == [([KEY], "auto")]


def test_deadline_with_a_refusal_submits_nothing_and_keeps_it(settings, watch, monkeypatch):
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [])
    monkeypatch.setattr(saves_sync, "archive_refusal", lambda s, g, auto: "installé sur steamdeck")
    live()[0].fire()
    assert watch == [] and KEY in deadlines(settings)


def test_image_back_cancels_the_deadline(settings, watch):
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [])
    timer = live()[0]
    archive_watch.observe(settings, [image(GAME)])
    assert deadlines(settings) == {} and timer.cancelled


def test_image_back_restores_an_archived_game(settings, watch):
    put_version(settings, KEY, gz("v1"))
    saves_archive.store_archive(settings, KEY, "auto")
    saves_archive.drop_reserve(settings, KEY)
    archive_watch.observe(settings, [image(GAME)])
    assert not saves_archive.is_archived(settings, KEY)
    assert (saves_store.reserve_dir(settings, KEY) / saves_store.CURRENT).read_bytes() == gz("v1")


def test_deadline_survives_a_restart(settings, watch, clock):
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [])
    archive_watch.stop()
    clock[0] += 1000
    archive_watch.start(lambda: settings, lambda g, o: None, timer=FakeTimer, now=lambda: clock[0],
                        background=lambda fn: fn())
    assert [t.delay for t in live()] == [86400 - 1000]


def test_overdue_deadline_runs_at_start(settings, clock, monkeypatch):
    put_version(settings, KEY, gz("v1"))
    (settings.state_dir / "archive-watch.json").write_text(json.dumps({KEY: clock[0] - 5}))
    monkeypatch.setattr(saves_sync, "archive_refusal", lambda s, g, auto: "")
    FakeTimer.made.clear()
    submitted = []
    archive_watch.start(lambda: settings, lambda g, o: submitted.append((g, o)), timer=FakeTimer,
                        now=lambda: clock[0], background=lambda fn: fn())
    try:
        [timer] = live()
        assert timer.delay == 0
        timer.fire()
        assert submitted == [([KEY], "auto")]
    finally:
        archive_watch.stop()


@pytest.mark.parametrize("state", ["absent", "vide"])
def test_unreadable_roms_dir_arms_nothing(settings, watch, tmp_path, state):
    put_version(settings, KEY, gz("v1"))
    empty = tmp_path / "monte-vide"
    if state == "vide":
        empty.mkdir()
    settings.roms_dirs = [str(empty)]
    archive_watch.observe(settings, [])
    assert deadlines(settings) == {} and live() == []


def test_autonomous_mode_does_nothing(settings, watch):
    settings.mode = "autonome"
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [])
    assert deadlines(settings) == {}


def test_folders_and_switch_saves_are_never_watched(settings, watch):
    put_version(settings, "dossier:Eden", gz("d"))
    put_version(settings, "switch:0100ABC", gz("s"))
    archive_watch.observe(settings, [])
    assert deadlines(settings) == {}


def test_archived_game_drops_its_deadline(settings, watch):
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [])
    saves_archive.store_archive(settings, KEY, "auto")
    saves_archive.drop_reserve(settings, KEY)
    archive_watch.observe(settings, [])
    assert deadlines(settings) == {}


def test_client_seen_retries_pending_deletes_once_back(settings, watch, monkeypatch):
    put_version(settings, KEY, gz("v1"))
    saves_archive.store_archive(settings, KEY, "manuel")
    saves_archive.drop_reserve(settings, KEY)
    saves_archive.set_pending(settings, KEY, ["m1", "m2"])
    calls = []

    def fake_delete(s, game, machine_id):
        calls.append((game, machine_id))
        return {"pending": False, "ok": True}

    monkeypatch.setattr(saves_sync, "_archive_delete", fake_delete)
    monkeypatch.setattr(saves_sync, "catch_up_refusal", lambda s, game, machine_id: "")   # copie inchangée
    archive_watch.client_seen(settings, "m1")
    assert calls == [(KEY, "m1")]
    assert saves_archive.archived_games(settings)[0]["pending"] == ["m2"]
    archive_watch.client_seen(settings, "m1")                   # déjà vu : rien de plus
    assert calls == [(KEY, "m1")]
    archive_watch.client_lost("m1")
    archive_watch.client_seen(settings, "m1")                   # revenu : on revérifie
    assert calls == [(KEY, "m1")]                              # plus rien en attente pour lui


def test_client_back_retries_an_overdue_deadline(settings, watch, clock, monkeypatch):
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [])
    clock[0] += 86400 + 1
    reasons = iter(["client injoignable : steamdeck", ""])
    monkeypatch.setattr(saves_sync, "archive_refusal", lambda s, g, auto: next(reasons))
    live()[0].fire()                                            # échéance : client éteint
    assert watch == []
    archive_watch.client_seen(settings, "m1")                   # il revient
    assert watch == [([KEY], "auto")]


# ------------------------------------------------------------------ branchements

def test_library_refresh_feeds_the_watch(settings, monkeypatch):
    from app import library_index
    from app.services import scan

    seen = []
    monkeypatch.setattr(scan, "scan_all", lambda s, force=False: [image("Autre")])
    monkeypatch.setattr(archive_watch, "observe", lambda s, images: seen.append([i.name for i in images]))
    library_index.refresh_library(settings, force=False)
    assert seen == [["Autre"]]


def test_library_refresh_survives_a_watch_error(settings, monkeypatch):
    from app import library_index
    from app.services import scan

    def boom(s, images):
        raise OSError("partage")

    monkeypatch.setattr(scan, "scan_all", lambda s, force=False: [image("Autre")])
    monkeypatch.setattr(archive_watch, "observe", boom)
    assert [i.name for i in library_index.refresh_library(settings, force=False)] == ["Autre"]


def test_saves_status_reports_clients_to_the_watch(agents, settings, monkeypatch):  # noqa: F811
    from app.config import set_saves_machine_field
    from app.services import saves_status

    seen, lost = [], []
    monkeypatch.setattr(archive_watch, "client_seen", lambda s, mid: seen.append(mid))
    monkeypatch.setattr(archive_watch, "client_lost", lambda mid: lost.append(mid))
    deck = agents("steamdeck")
    associate(settings, deck)
    deck_id = machine_ids(settings)["steamdeck"]
    saves_status.status(settings)
    assert seen == [deck_id]
    set_saves_machine_field(settings, deck_id, "url", "https://127.0.0.1:9")
    saves_status._unreachable.clear()
    saves_status.status(settings)
    assert lost == [deck_id]


def test_pc_folder_outside_the_images_counts_as_present(settings, watch):
    put_version(settings, KEY, gz("v1"))
    (Path(settings.roms_dirs[0]) / "win" / f"{GAME}.pc").mkdir()
    archive_watch.observe(settings, [])
    assert deadlines(settings) == {}


def test_arcade_squashfs_of_the_same_name_does_not_count(settings, watch):
    put_version(settings, KEY, gz("v1"))
    (Path(settings.roms_dirs[0]) / "win" / f"{GAME}.squashfs").write_bytes(b"img")   # image Batocera, pas un jeu PC
    archive_watch.observe(settings, [])
    assert KEY in deadlines(settings)
    assert not saves_status.has_image(settings, KEY)


def test_background_sync_reports_clients_to_the_watch(agents, settings, monkeypatch):  # noqa: F811
    deck = agents("steamdeck", version="16")
    associate(settings, deck)
    deck_id = machine_ids(settings)["steamdeck"]
    calls = []
    monkeypatch.setattr(archive_watch, "client_seen", lambda s, i: calls.append(("seen", i)))
    monkeypatch.setattr(archive_watch, "client_lost", lambda i: calls.append(("lost", i)))
    saves_sync.sync_auto(settings)
    assert calls == [("seen", deck_id)]

    def down(*a, **kw):
        raise ManagerError("injoignable")

    monkeypatch.setattr(saves_sync, "open_machine", down)
    saves_sync.sync_auto(settings)
    assert calls[-1] == ("lost", deck_id)


def test_deadline_of_a_game_gone_from_the_reserve_is_dropped(settings, watch):
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [])
    assert KEY in deadlines(settings)
    saves_archive.drop_reserve(settings, KEY)                 # sauvegardes supprimées à la main
    archive_watch.observe(settings, [])
    assert deadlines(settings) == {} and live() == []


def test_due_drops_the_deadline_of_a_game_gone_from_the_reserve(settings, watch, clock):
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [])
    saves_archive.drop_reserve(settings, KEY)
    clock[0] += archive_watch.ARCHIVE_DELAY
    live()[0].fire()
    assert deadlines(settings) == {} and watch == []


def test_image_with_a_close_name_counts(settings):
    win = Path(settings.roms_dirs[0]) / "win"
    assert not saves_status.has_image(settings, KEY)
    (win / f"{GAME} (2025).wsquashfs").write_bytes(b"img")      # nom rapproché : image renommée
    assert saves_status.has_image(settings, KEY)


def test_observe_keeps_a_game_whose_image_has_a_close_name(settings, watch):
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [image(f"{GAME} [PAL]")])
    assert deadlines(settings) == {}


def test_library_image_named_like_a_pc_folder_counts(settings, watch):
    put_version(settings, KEY, gz("v1"))
    (Path(settings.roms_dirs[0]) / "win" / "Autre.wsquashfs").unlink()
    (Path(settings.roms_dirs[0]) / "win" / "Vide.txt").write_bytes(b"")     # partage toujours monté
    archive_watch.observe(settings, [ImageInfo(path=Path(f"/ailleurs/win/{GAME}.pc.wsquashfs"), name=f"{GAME}.pc", system="win")])
    assert deadlines(settings) == {}


def test_observe_follows_the_save_key_of_a_library_image(settings, watch):
    """Image renommée rattachée par son numéro Steam (save_key) : sa réserve n'est pas archivée."""
    put_version(settings, "oldname", gz("v1"))
    renamed = image("New Name").model_copy(update={"save_key": "oldname", "steam_appid": "42"})
    archive_watch.observe(settings, [renamed])
    assert deadlines(settings) == {}


def test_game_installed_under_its_image_name_is_not_archived(settings, monkeypatch):
    from app.services import install
    put_version(settings, KEY, gz("v1"))
    (Path(settings.roms_dirs[0]) / "win" / "Autre.wsquashfs").write_bytes(b"img")
    monkeypatch.setattr(install, "status", lambda s: {"machines": [
        {"id": "m1", "name": "steamdeck", "ok": False, "system": "win", "games": [f"{GAME}.wsquashfs"]}]})
    assert saves_sync.archive_refusal(settings, KEY, auto=True) == "installé sur steamdeck"
    assert saves_sync.catch_up_refusal(settings, KEY, "m1") == "jeu installé sur le client"


def test_archive_refused_until_the_library_is_scanned(settings, monkeypatch):
    from app.services import install, scan
    put_version(settings, KEY, gz("v1"))
    monkeypatch.setattr(install, "status", lambda s: {"machines": []})
    monkeypatch.setattr(scan, "_library_keys", {})
    assert saves_sync.archive_refusal(settings, KEY, auto=True) == "bibliothèque pas encore analysée"
    scan.scan_all(settings)
    assert saves_sync.archive_refusal(settings, KEY, auto=True) == ""


def test_due_before_the_first_scan_retries_later(settings, watch, clock, monkeypatch):
    from app.services import scan
    put_version(settings, KEY, gz("v1"))
    archive_watch.observe(settings, [])
    monkeypatch.setattr(scan, "_library_keys", {})
    live()[0].fire()
    assert watch == [] and KEY in deadlines(settings)
    [retry] = live()
    assert 0 < retry.delay <= archive_watch.NOT_SCANNED_RETRY


def test_observe_keeps_an_old_name_of_a_prefixed_system(settings, watch):
    put_version(settings, "Blade Strangers (APM3)", gz("v1"))
    (Path(settings.roms_dirs[0]) / "segaalls").mkdir()
    (Path(settings.roms_dirs[0]) / "segaalls" / "Blade Strangers (APM3).wsquashfs").write_bytes(b"img")
    archive_watch.observe(settings, [])
    assert deadlines(settings) == {}
