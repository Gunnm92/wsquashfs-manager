"""Tâches de fond : purge des .old répétée (audit TASK-019)."""

from __future__ import annotations

import threading

from app import background


def test_purge_runs_at_start_then_periodically(monkeypatch):
    runs = []
    third = threading.Event()

    def fake_purge():
        runs.append(1)
        if len(runs) >= 3:
            third.set()

    monkeypatch.setattr(background, "purge_old_backups", fake_purge)
    monkeypatch.setattr(background, "PURGE_INTERVAL", 0.01)
    monkeypatch.setattr(background, "background_stop", threading.Event())
    thread = threading.Thread(target=background.purge_loop, daemon=True)
    thread.start()
    assert third.wait(5)
    background.background_stop.set()
    thread.join(5)
    assert not thread.is_alive()


def test_purge_stops_at_shutdown(monkeypatch):
    stop = threading.Event()
    stop.set()
    runs = []
    monkeypatch.setattr(background, "purge_old_backups", lambda: runs.append(1))
    monkeypatch.setattr(background, "background_stop", stop)
    background.purge_loop()
    assert runs == [1]              # celle du démarrage seulement
