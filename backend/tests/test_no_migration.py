"""Plus de migration vers les noms techniques : tous les clients et la réserve y sont passés
(vérifié le 2026-12-12). Le démarrage ne renomme plus rien et l'opération « migrate » n'existe plus."""

from __future__ import annotations

import hashlib
import threading

import pytest
from fastapi.testclient import TestClient

from app import background, deps, main
from app.services import saves_store
from app.services.errors import ManagerError
from app.services.jobs import Job
from app.services.saves_actions import run_saves
from app.services.tasks import Task, TaskQueue
from tests.test_saves import make_settings


def test_startup_leaves_old_reserve_names(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    roms = tmp_path / "roms" / "win"
    roms.mkdir(parents=True)
    (roms / "Autre jeu.wsquashfs").write_bytes(b"img")
    settings.roms_dirs = [str(tmp_path / "roms")]
    part = saves_store.reserve_dir(settings, "Split Fiction") / "upload.part"
    part.parent.mkdir(parents=True)
    part.write_bytes(b"\x1f\x8bv1")
    saves_store.store(settings, "Split Fiction", part, fingerprint=hashlib.sha256(b"v1").hexdigest(),
                      newest=1000, size=4, profile="steamuser", source="SteamBox", content="c" * 64)
    queue = TaskQueue(settings.state_dir / "tasks.json", deps.queue.handlers)
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(deps, "queue", queue)
    monkeypatch.setattr(background, "background_stop", threading.Event())
    monkeypatch.setattr(background, "purge_old_backups", lambda: None)

    with TestClient(main.app):
        assert not [t for t in queue.list() if t.params.get("op") == "migrate"]
    root = saves_store.reserve_root(settings)
    assert (root / "Split Fiction").is_dir() and not (root / "splitfiction").exists()


def test_migrate_op_is_unknown(tmp_path):
    settings = make_settings(tmp_path)
    task = Task(id="t", kind="saves", title="", params={"op": "migrate"}, created_at=0.0)
    with pytest.raises(ManagerError, match="inconnue"):
        run_saves(settings, task, Job())
