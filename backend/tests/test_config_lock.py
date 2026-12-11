"""config.json : écritures simultanées sans perte (verrou commun, audit TASK-019)."""

from __future__ import annotations

import threading

import pytest

from app import config
from app.config import (
    save_mode,
    save_night,
    save_saves_machines,
    saves_machines,
    set_saves_machine_field,
    update_saves_machines,
)
from tests.test_saves import make_settings

MACHINE = {"id": "m1", "name": "m1", "url": "https://h:1", "token": "t", "pem": "p"}


def _slow_reads(monkeypatch):
    """Élargit la fenêtre entre lecture et écriture : sans verrou, une écriture se perd à coup sûr."""
    real = config._read_runtime

    def slow(settings):
        data = real(settings)
        threading.Event().wait(0.02)
        return data

    monkeypatch.setattr(config, "_read_runtime", slow)


def _together(*targets):
    threads = [threading.Thread(target=t) for t in targets]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def test_setting_and_machine_field_both_kept(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    save_saves_machines(settings, [dict(MACHINE)])
    _slow_reads(monkeypatch)
    _together(lambda: set_saves_machine_field(settings, "m1", "manager_token_sha256", "abc"),
              lambda: save_mode(settings, "connecte"),
              lambda: save_night(settings, "01:00", "06:00"))
    data = config._read_runtime(settings)
    assert data["mode"] == "connecte"
    assert data["night_start"] == "01:00"
    assert saves_machines(settings)[0]["manager_token_sha256"] == "abc"


def test_concurrent_machine_updates_all_kept(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    _slow_reads(monkeypatch)

    def add(i):
        return lambda: update_saves_machines(settings, lambda ms: ms.append({**MACHINE, "id": f"m{i}"}))

    _together(*(add(i) for i in range(5)))
    assert sorted(m["id"] for m in saves_machines(settings)) == [f"m{i}" for i in range(5)]


def test_failed_change_writes_nothing(tmp_path):
    settings = make_settings(tmp_path)
    save_saves_machines(settings, [dict(MACHINE)])

    def boom(machines):
        machines.clear()
        raise KeyError("x")

    with pytest.raises(KeyError):
        update_saves_machines(settings, boom)
    assert [m["id"] for m in saves_machines(settings)] == ["m1"]
