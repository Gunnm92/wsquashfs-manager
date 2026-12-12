"""Migration de la réserve et des archives vers les noms techniques, au démarrage
(docs/superpowers/specs/2026-12-12-regle-de-nommage-design.md, §5)."""

from __future__ import annotations

import hashlib
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import background, deps, main
from app.services import archive_watch, saves_archive, saves_migrate, saves_store
from app.services.tasks import TaskQueue
from tests.test_saves import make_settings


def gz(text: str) -> bytes:
    return b"\x1f\x8b" + text.encode()


def put_version(settings, game: str, data: bytes, newest: int = 1000) -> None:
    part = saves_store.reserve_dir(settings, game) / "upload.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(data)
    saves_store.store(settings, game, part, fingerprint=hashlib.sha256(data).hexdigest(),
                      newest=newest, size=len(data), profile="steamuser", source="SteamBox",
                      content="c" * 64)


def put_dated(settings, game: str, stamp: str, data: bytes) -> None:
    """Version datée seule (reste d'un ancien nom, sans copie courante)."""
    d = saves_store.reserve_root(settings) / game
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{stamp}.tar.gz").write_bytes(data)
    (d / f"{stamp}.json").write_text(json.dumps({"fingerprint": hashlib.sha256(data).hexdigest()}))


def folders(settings) -> list[str]:
    return sorted(p.name for p in saves_store.reserve_root(settings).iterdir() if not p.name.startswith("."))


def readable_roms(settings, tmp_path, *images: str) -> None:
    """Bibliothèque lisible (roms/win non vide) avec ces images (chemins relatifs à roms/)."""
    roms = tmp_path / "roms"
    (roms / "win").mkdir(parents=True, exist_ok=True)
    (roms / "win" / "Autre jeu.wsquashfs").write_bytes(b"img")
    for image in images:
        (roms / image).parent.mkdir(parents=True, exist_ok=True)
        (roms / image).write_bytes(b"img")
    settings.roms_dirs = [str(roms)]


@pytest.fixture
def settings(tmp_path):
    settings = make_settings(tmp_path)
    readable_roms(settings, tmp_path)
    return settings


def test_migrate_renames_reserve_and_keeps_display_name(settings):
    put_version(settings, "Split Fiction", gz("v1"))
    put_version(settings, "Split Fiction", gz("v2"))
    saves_store.record_state(settings, "Split Fiction", "m1", "f" * 64)
    put_version(settings, "dossier:Mes jeux", gz("d"))           # noms dossier: et switch: inchangés
    put_version(settings, "switch:0100ABCD", gz("s"))

    lines = saves_migrate.migrate(settings)

    assert lines == ["Split Fiction → splitfiction"]
    assert folders(settings) == ["dossier:Mes jeux", "splitfiction", "switch:0100ABCD"]
    meta = saves_store.reserve_meta(settings, "splitfiction")
    assert meta["name"] == "Split Fiction"
    assert meta["states"] == {"m1": "f" * 64}
    assert (saves_store.reserve_dir(settings, "splitfiction") / saves_store.CURRENT).read_bytes() == gz("v2")
    assert len(saves_store.archives(settings, "splitfiction")) == 1
    # le nom d'affichage survit aux envois suivants
    put_version(settings, "splitfiction", gz("v3"))
    assert saves_store.reserve_meta(settings, "splitfiction")["name"] == "Split Fiction"


def test_migrate_folds_versions_of_a_duplicate_without_current(settings):
    put_dated(settings, "RIDE 6", "20240101-120000", gz("vieux"))
    put_dated(settings, "RIDE 6", "20240102-120000", gz("vieux2"))
    put_version(settings, "Ride 6", gz("a"))
    put_version(settings, "Ride 6", gz("b"))                     # une version datée côté Ride 6
    [own] = saves_store.archives(settings, "Ride 6")
    put_dated(settings, "Ride 6", "20240101-120000", gz("homonyme"))   # même horodatage : rien n'est écrasé

    lines = saves_migrate.migrate(settings)

    assert "Ride 6 → ride6" in lines
    assert "versions de RIDE 6 rangées dans ride6" in lines
    assert folders(settings) == ["ride6"]
    d = saves_store.reserve_dir(settings, "ride6")
    assert (d / saves_store.CURRENT).read_bytes() == gz("b")
    versions = saves_store.archives(settings, "ride6")
    assert own in versions and "20240102-120000" in versions and "20240101-120000" in versions
    contents = sorted((d / f"{v}.tar.gz").read_bytes() for v in versions)
    assert contents == sorted([gz("a"), gz("vieux"), gz("vieux2"), gz("homonyme")])
    assert len(versions) == 4                                    # pas d'élagage pendant la migration
    for v in versions:
        assert (d / f"{v}.json").is_file()


def test_migrate_leaves_a_duplicate_with_current_and_reports(settings):
    put_version(settings, "Split Fiction", gz("vieux"), newest=1000)
    put_version(settings, "split-fiction", gz("récent"), newest=2000)

    lines = saves_migrate.migrate(settings)

    assert lines == ["split-fiction → splitfiction",
                     "doublon laissé : Split Fiction (splitfiction plus récent)"]
    assert folders(settings) == ["Split Fiction", "splitfiction"]
    assert (saves_store.reserve_dir(settings, "splitfiction") / saves_store.CURRENT).read_bytes() == gz("récent")
    assert (saves_store.reserve_dir(settings, "Split Fiction") / saves_store.CURRENT).read_bytes() == gz("vieux")
    # dossier technique déjà là avec sa copie courante : il reste, jamais remplacé
    put_version(settings, "SPLIT FICTION", gz("plus récent encore"), newest=3000)
    lines = saves_migrate.migrate(settings)
    assert (saves_store.reserve_dir(settings, "splitfiction") / saves_store.CURRENT).read_bytes() == gz("récent")
    assert "doublon laissé : SPLIT FICTION (splitfiction existe déjà)" in lines


def test_migrate_archives_and_watch(settings):
    put_version(settings, "Split Fiction", gz("v1"))
    saves_archive.store_archive(settings, "Split Fiction", "auto")
    saves_archive.drop_reserve(settings, "Split Fiction")
    put_version(settings, "RIDE 6", gz("r"))
    (settings.state_dir / archive_watch.WATCH_FILE).write_text(json.dumps({"RIDE 6": 123.0, "Autre": 5.0}))

    lines = saves_migrate.migrate(settings)

    assert "archive de Split Fiction → splitfiction" in lines
    assert "RIDE 6 → ride6" in lines
    assert saves_archive.is_archived(settings, "splitfiction")
    assert not (saves_archive.archive_root(settings) / "Split Fiction").exists()
    assert saves_archive.archive_info(settings, "splitfiction")["name"] == "Split Fiction"
    watch = json.loads((settings.state_dir / archive_watch.WATCH_FILE).read_text())
    assert watch == {"ride6": 123.0, "Autre": 5.0}
    # l'archive garde le nom d'affichage jusqu'à sa restauration
    saves_archive.restore_archive(settings, "splitfiction")
    assert saves_store.reserve_meta(settings, "splitfiction")["name"] == "Split Fiction"


def test_migrate_is_idempotent(settings):
    put_version(settings, "Split Fiction", gz("v1"))
    put_dated(settings, "RIDE 6", "20240101-120000", gz("vieux"))
    put_version(settings, "Ride 6", gz("a"))
    put_version(settings, "Old (2004)", gz("o"), newest=1)
    put_version(settings, "old", gz("o2"), newest=2)
    saves_archive.store_archive(settings, "Old (2004)", "auto")
    assert saves_migrate.migrate(settings)
    assert saves_migrate.migrate(settings) == []


def test_migrate_task_is_journaled(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    readable_roms(settings, tmp_path)
    put_version(settings, "Split Fiction", gz("v1"))
    queue = TaskQueue(settings.state_dir / "tasks.json", deps.queue.handlers)
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(deps, "queue", queue)
    monkeypatch.setattr(background, "background_stop", threading.Event())
    monkeypatch.setattr(background, "purge_old_backups", lambda: None)

    with TestClient(main.app):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            tasks = [t for t in queue.list() if t.kind == "saves" and t.params.get("op") == "migrate"]
            if tasks and tasks[0].status.value in ("done", "failed"):
                break
            time.sleep(0.05)

    [task] = tasks
    assert task.status.value == "done", task.log
    assert "Split Fiction → splitfiction" in task.log[-1]
    assert (saves_store.reserve_root(settings) / "splitfiction").is_dir()


def test_migrate_key_folder_without_current_joins_the_winner(settings):
    put_dated(settings, "splitfiction", "20240101-120000", gz("reste"))   # dossier technique, versions seules
    put_version(settings, "Split Fiction", gz("v1"))

    lines = saves_migrate.migrate(settings)

    assert lines == ["versions de splitfiction rangées dans Split Fiction", "Split Fiction → splitfiction"]
    assert folders(settings) == ["splitfiction"]
    assert saves_store.archives(settings, "splitfiction") == ["20240101-120000"]
    assert (saves_store.reserve_dir(settings, "splitfiction") / saves_store.CURRENT).read_bytes() == gz("v1")


def test_migrate_moves_armed_deadlines(settings):
    from tests.test_archive_watch import FakeTimer, live

    FakeTimer.made.clear()
    put_version(settings, "RIDE 6", gz("r"))
    (settings.state_dir / archive_watch.WATCH_FILE).write_text(json.dumps({"RIDE 6": 123.0}))
    archive_watch.start(lambda: settings, lambda games, origin: None, timer=FakeTimer, now=lambda: 0.0,
                        background=lambda fn: fn())
    try:
        assert live("RIDE 6")
        saves_migrate.migrate(settings)
        assert not live("RIDE 6") and len(live("ride6")) == 1
    finally:
        archive_watch.stop()


def test_migrate_key_folder_with_only_states_does_not_block(settings):
    """Dossier technique sans copie courante mais avec un meta.json (record_state) : il ne bloque pas
    la migration ; son meta.json est mis de côté (jamais effacé), ses versions sont signalées."""
    put_dated(settings, "splitfiction", "20240101-120000", gz("reste"))
    saves_store.record_state(settings, "splitfiction", "m9", "e" * 64)
    put_version(settings, "Split Fiction", gz("v1"))

    lines = saves_migrate.migrate(settings)

    assert lines == ["versions de splitfiction rangées dans Split Fiction", "Split Fiction → splitfiction"]
    assert folders(settings) == ["splitfiction"]
    d = saves_store.reserve_dir(settings, "splitfiction")
    assert (d / saves_store.CURRENT).read_bytes() == gz("v1")
    assert saves_store.archives(settings, "splitfiction") == ["20240101-120000"]
    assert saves_store.reserve_meta(settings, "splitfiction")["name"] == "Split Fiction"
    assert "m9" not in saves_store.reserve_meta(settings, "splitfiction")["states"]
    aside = [p for p in d.iterdir() if p.name.startswith("meta-") and p.name.endswith(".json")]
    assert len(aside) == 1 and json.loads(aside[0].read_text())["states"] == {"m9": "e" * 64}
    assert saves_migrate.migrate(settings) == []


def test_migrate_key_follows_the_launcher_system_rule(tmp_path):
    # Le système qui préfixe la clé est le dossier de l'image directement sous un dossier « roms »
    # (règle du lanceur, key_system) : un dossier de système donné seul, hors de roms/, n'en donne pas ;
    # roms/segaalls en donne un
    settings = make_settings(tmp_path)
    alone = tmp_path / "bibliotheque" / "arcadepc"
    alone.mkdir(parents=True)
    (alone / "Foo.wsquashfs").write_bytes(b"img")
    (tmp_path / "roms" / "segaalls").mkdir(parents=True)
    (tmp_path / "roms" / "segaalls" / "Blade Strangers (APM3).wsquashfs").write_bytes(b"img")
    settings.roms_dirs = [str(alone), str(tmp_path / "roms")]
    put_version(settings, "Foo", gz("f"))
    put_version(settings, "Blade Strangers (APM3)", gz("b"))

    lines = saves_migrate.migrate(settings)

    assert sorted(lines) == ["Blade Strangers (APM3) → segaallsbladestrangers", "Foo → foo"]
    assert folders(settings) == ["foo", "segaallsbladestrangers"]


def test_migrate_waits_for_a_readable_library(tmp_path):
    # Partage pas encore monté au démarrage : aucun système connu, rien n'est renommé (une réserve
    # arcade prendrait pour toujours la clé de la version PC) ; reprise dès que la bibliothèque est lisible
    settings = make_settings(tmp_path)
    settings.roms_dirs = [str(tmp_path / "roms")]               # absent
    put_version(settings, "Blade Strangers (APM3)", gz("b"))
    resumed = []
    saves_migrate.on_resume(lambda: resumed.append(1))
    try:
        assert saves_migrate.migrate(settings) == [saves_migrate.POSTPONED]
        assert folders(settings) == ["Blade Strangers (APM3)"]
        saves_migrate.resume(settings)
        assert resumed == []                                    # toujours illisible
        (tmp_path / "roms" / "segaalls").mkdir(parents=True)
        (tmp_path / "roms" / "segaalls" / "Blade Strangers (APM3).wsquashfs").write_bytes(b"img")
        saves_migrate.resume(settings)
        saves_migrate.resume(settings)
        assert resumed == [1]                                   # une seule reprise
        assert saves_migrate.migrate(settings) == ["Blade Strangers (APM3) → segaallsbladestrangers"]
    finally:
        saves_migrate.on_resume(None)


def test_migrate_never_chooses_between_two_prefixed_systems(tmp_path):
    settings = make_settings(tmp_path)
    readable_roms(settings, tmp_path, "segaalls/Jeu.wsquashfs", "type-x2/Jeu.wsquashfs")
    put_version(settings, "Jeu", gz("j"))
    assert saves_migrate.migrate(settings) == []
    assert folders(settings) == ["Jeu"]


def test_migrate_runs_before_tasks_reloaded_at_start(tmp_path, monkeypatch):
    # Une tâche de sauvegardes en attente d'avant la mise à jour ne passe jamais sur une réserve pas
    # encore migrée : la migration a lieu dans le démarrage, avant la file, et figure au journal
    settings = make_settings(tmp_path)
    readable_roms(settings, tmp_path)
    put_version(settings, "Split Fiction", gz("v1"))
    seen: list[bool] = []
    ran = threading.Event()
    real = deps.queue.handlers["saves"]

    def saves(task, job):
        if task.params.get("op") == "migrate":
            return real(task, job)
        seen.append((saves_store.reserve_root(settings) / "splitfiction").is_dir())
        ran.set()
        return "ok"

    state = settings.state_dir / "tasks.json"
    state.write_text(json.dumps([{"id": "ancienne", "kind": "saves", "title": "envoi d'avant",
                                  "params": {"op": "push", "targets": [], "games": None},
                                  "status": "pending", "created_at": 1.0}]))
    queue = TaskQueue(state, {"saves": saves})
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(deps, "queue", queue)
    monkeypatch.setattr(background, "background_stop", threading.Event())
    monkeypatch.setattr(background, "purge_old_backups", lambda: None)

    with TestClient(main.app):
        migrations = [t for t in queue.list() if t.params.get("op") == "migrate"]
        assert [t.status.value for t in migrations] == ["done"]          # déjà faite, au journal
        assert "Split Fiction → splitfiction" in migrations[0].log[-1]
        assert ran.wait(10)
    assert seen == [True]


def test_migrate_keeps_the_name_of_a_folder_without_meta(settings):
    # Dossier sans meta.json (versions datées seules, copie retirée du manager) : son nom devient le
    # nom d'affichage de la clé (meta.json écrit avant le renommage), jamais perdu
    from app.services import saves_keys

    put_dated(settings, "Split Fiction", "20240101-120000", gz("vieux"))

    assert saves_migrate.migrate(settings) == ["Split Fiction → splitfiction"]

    assert saves_store.reserve_meta(settings, "splitfiction") == {"name": "Split Fiction"}
    assert saves_keys.label(settings, "splitfiction") == "Split Fiction"
    assert saves_store.reserve_games(settings) == []                # toujours sans copie courante
    assert saves_store.current_fingerprint(settings, "splitfiction") == ""
    saves_store.record_state(settings, "splitfiction", "m1", "f" * 64)
    put_version(settings, "splitfiction", gz("neuf"))               # une réception garde le nom
    meta = saves_store.reserve_meta(settings, "splitfiction")
    assert meta["name"] == "Split Fiction" and meta["states"] == {"m1": "f" * 64}
    assert saves_store.reserve_games(settings) == ["splitfiction"]
    assert saves_store.archives(settings, "splitfiction") == ["20240101-120000"]
