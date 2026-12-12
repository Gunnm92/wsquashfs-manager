"""Renommage en attente (services/image_rename.py) : file ordonnée par client, rejeu au retour du client
(agent 18), abandon pour un agent trop ancien ou un refus définitif, arrêt sur un client occupé ou
injoignable. Le rejeu passe avant la désinstallation des images supprimées (archive_watch)."""

from __future__ import annotations

from app.services import archive_watch, clients, image_delete, image_rename
from app.services.agent import AgentUnreachable
from app.services.errors import ManagerError
from tests import test_archive_watch as _aw

clock, settings, watch = _aw.clock, _aw.settings, _aw.watch      # fixtures partagées


class FakeHost:
    """AgentHost factice : games_rename répond selon `replies` (une exception à lever, ou None)."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[tuple[str, str, bool]] = []

    def games_rename(self, src, dst, folder, timeout=120):
        self.calls.append((src, dst, folder))
        reply = self.replies.pop(0) if self.replies else None
        if isinstance(reply, Exception):
            raise reply
        return {"renamed": True, "moved": False, "from_key": src, "to_key": dst}


def use_host(monkeypatch, host: FakeHost, version: int = 18) -> None:
    monkeypatch.setattr(clients, "find_machine", lambda s, machine_id: {"id": machine_id, "version": version})
    monkeypatch.setattr(clients, "open_machine", lambda s, machine_id, timeout=3600: host)


def test_pending_rename_keeps_order(settings):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "B", "C", False)
    image_rename.add_pending(settings, "m1", "X", "Y", True)
    assert image_rename.pending_for(settings, "m3") == [
        {"from": "A", "to": "B", "folder": False},
        {"from": "B", "to": "C", "folder": False},
    ]
    image_rename.drop_first(settings, "m3")
    assert image_rename.pending_for(settings, "m3") == [{"from": "B", "to": "C", "folder": False}]
    assert image_rename.pending_for(settings, "m1") == [{"from": "X", "to": "Y", "folder": True}]


def test_catch_up_replays_in_order(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "B", "C", False)
    host = FakeHost([None, None])
    use_host(monkeypatch, host)
    image_rename.catch_up(settings, "m3")
    assert host.calls == [("A", "B", False), ("B", "C", False)]
    assert image_rename.pending_for(settings, "m3") == []


def test_catch_up_busy_keeps_pending(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "B", "C", False)
    host = FakeHost([ManagerError("jeu monté ou en cours")])
    use_host(monkeypatch, host)
    image_rename.catch_up(settings, "m3")
    assert host.calls == [("A", "B", False)]                    # arrêt : B → C attend aussi
    assert image_rename.pending_for(settings, "m3") == [
        {"from": "A", "to": "B", "folder": False},
        {"from": "B", "to": "C", "folder": False},
    ]


def test_catch_up_sending_in_progress_keeps_pending(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    host = FakeHost([ManagerError("envoi en cours sur le client : réessayer plus tard")])
    use_host(monkeypatch, host)
    image_rename.catch_up(settings, "m3")
    assert image_rename.pending_for(settings, "m3") == [{"from": "A", "to": "B", "folder": False}]


def test_catch_up_unreachable_keeps_pending(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    host = FakeHost([AgentUnreachable("client injoignable")])
    use_host(monkeypatch, host)
    image_rename.catch_up(settings, "m3")
    assert image_rename.pending_for(settings, "m3") == [{"from": "A", "to": "B", "folder": False}]


def test_catch_up_refused_target_drops_only_that_entry(settings, monkeypatch, caplog):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "C", "D", False)
    host = FakeHost([ManagerError("cible déjà présente"), None])
    use_host(monkeypatch, host)
    image_rename.catch_up(settings, "m3")
    assert host.calls == [("A", "B", False), ("C", "D", False)]  # la suivante est rejouée
    assert image_rename.pending_for(settings, "m3") == []
    assert "cible déjà présente" in caplog.text


def test_catch_up_old_agent_drops_pending(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "B", "C", False)
    host = FakeHost([])
    use_host(monkeypatch, host, version=17)
    image_rename.catch_up(settings, "m3")
    assert host.calls == []
    assert image_rename.pending_for(settings, "m3") == []


def test_catch_up_runs_before_uninstall(settings, monkeypatch):
    calls = []
    monkeypatch.setattr(image_rename, "catch_up", lambda s, machine_id: calls.append(("rename", machine_id)))
    monkeypatch.setattr(image_delete, "catch_up", lambda s, machine_id: calls.append(("uninstall", machine_id)))
    archive_watch._catch_up(settings, "m3", [])
    assert calls == [("rename", "m3"), ("uninstall", "m3")]


def test_failing_rename_catch_up_does_not_stop_uninstall(settings, monkeypatch):
    calls = []

    def boom(s, machine_id):
        raise RuntimeError("panne")

    monkeypatch.setattr(image_rename, "catch_up", boom)
    monkeypatch.setattr(image_delete, "catch_up", lambda s, machine_id: calls.append(machine_id))
    archive_watch._catch_up(settings, "m3", [])
    assert calls == ["m3"]
