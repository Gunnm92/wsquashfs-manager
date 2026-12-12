"""Renommage en attente (services/image_rename.py) : file ordonnée par client, rejeu au retour du client
(agent 18). Seuls les refus définitifs (400, 409 « cible déjà présente », 409 « contexte déjà présent »)
abandonnent une attente, avec ses suivantes qui dépendaient de son nom ; un client occupé, injoignable,
en erreur ou trop ancien garde sa file. Le rejeu passe avant la désinstallation des images supprimées."""

from __future__ import annotations

import json
import logging

import httpx

from app.services import archive_watch, clients, image_delete, image_rename
from app.services.agent import AgentHost, AgentRejected, AgentUnreachable, RenameConflict
from app.services.errors import ManagerError
from tests import test_archive_watch as _aw
from tests.test_agent import make_cert

clock, settings, watch = _aw.clock, _aw.settings, _aw.watch      # fixtures partagées

AB = {"from": "A", "to": "B", "folder": False}
BC = {"from": "B", "to": "C", "folder": False}
CD = {"from": "C", "to": "D", "folder": False}
XY = {"from": "X", "to": "Y", "folder": False}


class FakeHost:
    """AgentHost factice : games_rename lève la prochaine réponse de `replies` (exception, ou None)."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[tuple[str, str, bool]] = []

    def games_rename(self, src, dst, folder, timeout=120):
        self.calls.append((src, dst, folder))
        reply = self.replies.pop(0) if self.replies else None
        if isinstance(reply, Exception):
            raise reply
        return {"renamed": True, "moved": False, "from_key": src, "to_key": dst}


def use_host(monkeypatch, host, version: int = 18) -> None:
    monkeypatch.setattr(clients, "find_machine", lambda s, machine_id: {"id": machine_id, "version": version})
    monkeypatch.setattr(clients, "open_machine", lambda s, machine_id, timeout=3600: host)


def wire(tmp_path, settings, monkeypatch, replies, version: int = 18) -> list[dict]:
    """Vrai AgentHost (mapping des erreurs réel) dont le transport rend `replies` (statut, corps) dans
    l'ordre. Renvoie la liste des corps de requête reçus."""
    cert, _ = make_cert(tmp_path)
    host = AgentHost(settings, 5, pem=cert.read_text(), url="https://agent.test", token="jeton",
                     client_id="cafe" * 8)
    sent: list[dict] = []
    pending = list(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        status, body = pending.pop(0)
        return httpx.Response(status, json=body)

    host.client = httpx.Client(base_url="https://agent.test", headers={"Authorization": "Bearer jeton"},
                               transport=httpx.MockTransport(handler))
    use_host(monkeypatch, host, version)
    return sent


# ------------------------------------------------------------------ file et store

def test_pending_rename_keeps_order(settings):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "B", "C", False)
    image_rename.add_pending(settings, "m1", "X", "Y", True)
    assert image_rename.pending_for(settings, "m3") == [AB, BC]
    assert image_rename.pending_for(settings, "m1") == [{"from": "X", "to": "Y", "folder": True}]


def test_malformed_entries_never_block_the_head(settings):
    path = settings.state_dir / image_rename.PENDING_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"m3": [{"from": 1, "to": "B"}, "texte", {"to": "B"},
                                       {"from": "A", "to": "B", "folder": False}]}), encoding="utf-8")
    assert image_rename.pending_for(settings, "m3") == [AB]


def test_drop_entry_is_compare_and_pop(settings):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "B", "C", False)
    assert image_rename.drop_entry(settings, "m3", BC) is False          # pas la tête : rien
    assert image_rename.pending_for(settings, "m3") == [AB, BC]
    assert image_rename.drop_entry(settings, "m3", AB) is True
    assert image_rename.pending_for(settings, "m3") == [BC]


# ------------------------------------------------------------------ rejeu (agent simulé)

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
    host = FakeHost([RenameConflict("jeu monté ou en cours")])
    use_host(monkeypatch, host)
    image_rename.catch_up(settings, "m3")
    assert host.calls == [("A", "B", False)]                    # arrêt : B → C attend aussi
    assert image_rename.pending_for(settings, "m3") == [AB, BC]


def test_catch_up_sending_in_progress_keeps_pending(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    host = FakeHost([RenameConflict("envoi en cours")])
    use_host(monkeypatch, host)
    image_rename.catch_up(settings, "m3")
    assert image_rename.pending_for(settings, "m3") == [AB]


def test_catch_up_unreachable_keeps_pending(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    host = FakeHost([AgentUnreachable("client injoignable")])
    use_host(monkeypatch, host)
    image_rename.catch_up(settings, "m3")
    assert image_rename.pending_for(settings, "m3") == [AB]


def test_catch_up_refused_target_drops_only_that_entry(settings, monkeypatch, caplog):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "C", "D", False)
    host = FakeHost([RenameConflict("cible déjà présente"), None])
    use_host(monkeypatch, host)
    with caplog.at_level(logging.WARNING):
        image_rename.catch_up(settings, "m3")
    assert host.calls == [("A", "B", False), ("C", "D", False)]  # la suivante est rejouée
    assert image_rename.pending_for(settings, "m3") == []
    assert "cible déjà présente" in caplog.text


def test_refused_rename_drops_its_dependants(settings, monkeypatch, caplog):
    """A→B refusé (B est un autre jeu chez le client) : B→C vise cet autre jeu, C→D suit ; X→Y non."""
    for entry in (AB, BC, CD, XY):
        image_rename.add_pending(settings, "m3", entry["from"], entry["to"], entry["folder"])
    host = FakeHost([RenameConflict("cible déjà présente"), None])
    use_host(monkeypatch, host)
    with caplog.at_level(logging.WARNING):
        image_rename.catch_up(settings, "m3")
    assert host.calls == [("A", "B", False), ("X", "Y", False)]
    assert image_rename.pending_for(settings, "m3") == []
    assert "B → C" in caplog.text and "C → D" in caplog.text


def test_context_conflict_drops_entry(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "C", "D", False)
    host = FakeHost([RenameConflict("contexte déjà présent sous la nouvelle clé"), None])
    use_host(monkeypatch, host)
    image_rename.catch_up(settings, "m3")
    assert host.calls == [("A", "B", False), ("C", "D", False)]
    assert image_rename.pending_for(settings, "m3") == []


def test_old_agent_drops_pending(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "B", "C", False)
    host = FakeHost([])
    use_host(monkeypatch, host, version=17)
    image_rename.catch_up(settings, "m3")
    assert host.calls == []
    assert image_rename.pending_for(settings, "m3") == []


def test_unknown_version_keeps_queue(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "B", "C", False)
    host = FakeHost([ManagerError("agent trop ancien : wsquashfs-launcher --update")])
    use_host(monkeypatch, host, version=0)
    image_rename.catch_up(settings, "m3")
    assert image_rename.pending_for(settings, "m3") == [AB, BC]


def test_catch_up_is_not_reentrant(settings, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "B", "C", False)
    calls = []

    class Reentrant(FakeHost):
        def games_rename(self, src, dst, folder, timeout=120):
            image_rename.catch_up(settings, "m3")            # rejeu concurrent du même client : ignoré
            return super().games_rename(src, dst, folder, timeout)

    host = Reentrant([None, None])
    use_host(monkeypatch, host)
    image_rename.catch_up(settings, "m3")
    calls.extend(host.calls)
    assert calls == [("A", "B", False), ("B", "C", False)]
    assert image_rename.pending_for(settings, "m3") == []


# ------------------------------------------------------------------ mapping réel des erreurs

def test_wire_500_keeps_queue_and_stops(settings, tmp_path, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "C", "D", False)
    sent = wire(tmp_path, settings, monkeypatch, [(500, {"detail": "lecture impossible : copie illisible"})])
    image_rename.catch_up(settings, "m3")
    assert len(sent) == 1
    assert image_rename.pending_for(settings, "m3") == [AB, CD]


def test_wire_401_keeps_queue(settings, tmp_path, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    sent = wire(tmp_path, settings, monkeypatch, [(401, {"detail": "jeton refusé"})])
    image_rename.catch_up(settings, "m3")
    assert len(sent) == 1
    assert image_rename.pending_for(settings, "m3") == [AB]


def test_wire_old_agent_keeps_queue(settings, tmp_path, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    wire(tmp_path, settings, monkeypatch, [(404, None)])
    image_rename.catch_up(settings, "m3")
    assert image_rename.pending_for(settings, "m3") == [AB]


def test_wire_409_target_drops_entry_and_continues(settings, tmp_path, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "C", "D", False)
    sent = wire(tmp_path, settings, monkeypatch,
                [(409, {"detail": "cible déjà présente"}), (200, {"renamed": True, "moved": False,
                                                                 "from_key": "C", "to_key": "D"})])
    image_rename.catch_up(settings, "m3")
    assert [(b["from"], b["to"]) for b in sent] == [("A", "B"), ("C", "D")]
    assert image_rename.pending_for(settings, "m3") == []


def test_wire_409_busy_keeps_queue(settings, tmp_path, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "C", "D", False)
    sent = wire(tmp_path, settings, monkeypatch, [(409, {"detail": "jeu monté ou en cours"})])
    image_rename.catch_up(settings, "m3")
    assert len(sent) == 1
    assert image_rename.pending_for(settings, "m3") == [AB, CD]


def test_wire_409_envoi_keeps_queue(settings, tmp_path, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    sent = wire(tmp_path, settings, monkeypatch, [(409, {"detail": "envoi en cours"})])
    image_rename.catch_up(settings, "m3")
    assert len(sent) == 1
    assert image_rename.pending_for(settings, "m3") == [AB]


def test_wire_400_drops_entry(settings, tmp_path, monkeypatch):
    image_rename.add_pending(settings, "m3", "A", "B", False)
    image_rename.add_pending(settings, "m3", "C", "D", False)
    sent = wire(tmp_path, settings, monkeypatch,
                [(400, {"detail": "nom refusé"}), (200, {"renamed": False, "moved": False,
                                                         "from_key": "C", "to_key": "D"})])
    image_rename.catch_up(settings, "m3")
    assert len(sent) == 2
    assert image_rename.pending_for(settings, "m3") == []


def test_wire_400_is_an_agent_rejection(settings, tmp_path, monkeypatch):
    """Le 400 du renommage reste un AgentRejected (refus définitif), le 409 un RenameConflict."""
    cert, _ = make_cert(tmp_path)
    host = AgentHost(settings, 5, pem=cert.read_text(), url="https://agent.test", token="jeton")
    host.client = httpx.Client(base_url="https://agent.test", transport=httpx.MockTransport(
        lambda request: httpx.Response(400, json={"detail": "nom refusé"})))
    try:
        host.games_rename("A", "B", False)
    except AgentRejected as exc:
        assert str(exc) == "nom refusé"
    else:
        raise AssertionError("AgentRejected attendu")


# ------------------------------------------------------------------ archive_watch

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
