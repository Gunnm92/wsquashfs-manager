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


def test_archive_task_title_shows_display_names(tmp_path, monkeypatch):
    # Le titre de la tâche montre le nom d'affichage du jeu, jamais sa clé
    from app import deps
    from app.services import saves_store
    from tests.test_saves import gz, keyed_reserve, make_settings

    settings = make_settings(tmp_path)
    keyed_reserve(settings, "splitfiction", gz("r"), name="Split Fiction")
    submitted = []
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(deps.queue, "submit", lambda *args, **kwargs: submitted.append(args))
    background.submit_archive(["splitfiction"], "auto")
    [args] = submitted
    assert args[3]["games"] == ["splitfiction"]                 # la tâche vise la clé
    assert args[4] == "sauvegardes : archivage automatique de Split Fiction"
    assert saves_store.reserve_games(settings) == ["splitfiction"]
