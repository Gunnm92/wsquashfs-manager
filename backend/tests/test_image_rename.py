"""Renommage en attente (services/image_rename.py) : file ordonnée par client, rejeu au retour du client
(agent 18). Seuls les refus définitifs (400, 409 « cible déjà présente », 409 « contexte déjà présent »)
abandonnent une attente, avec ses suivantes qui dépendaient de son nom ; un client occupé, injoignable,
en erreur ou trop ancien garde sa file. Le rejeu passe avant la désinstallation des images supprimées."""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from app.services import (
    archive_watch,
    clients,
    image_delete,
    image_rename,
    saves,
    saves_archive,
    saves_store,
    saves_sync,
    scan,
)
from app.services.agent import AgentHost, AgentRejected, AgentUnreachable, RenameConflict
from app.services.errors import ManagerError
from tests import test_archive_watch as _aw
from tests.test_agent import make_cert
from tests.test_archive_watch import KEY
from tests.test_saves_archive import GAME, gz, put_version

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


# ------------------------------------------------------------------ aperçu, fichiers, déplacements (M2)

M_OK = {"id": "m1", "name": "SteamBox", "ok": True, "version": 18, "games": [f"{GAME}.wsquashfs"],
        "folders": [], "others": []}
M_AIBOX = {"id": "m2", "name": "aibox", "ok": True, "version": 18, "games": ["Autre.wsquashfs"],
           "folders": [], "others": []}
M_OFF = {"id": "m3", "name": "steamdeck", "ok": False, "games": [], "folders": [], "others": []}
M_OLD = {"id": "m4", "name": "ancien", "ok": True, "version": 17, "games": [f"{GAME}.wsquashfs"],
         "folders": [], "others": []}


def img(tmp_path, name: str = GAME, folder: bool = False, appid: str | None = None, key: str = KEY):
    from app.models import ImageInfo
    base = tmp_path / "roms" / "win"
    if folder:
        path = base / f"{name}.pc"
        path.mkdir(parents=True, exist_ok=True)
    else:
        path = base / f"{name}.wsquashfs"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 10)
    return ImageInfo(path=path, name=name, system="win", save_key=key, steam_appid=appid,
                     kind="folder" if folder else "image")


def quiet(monkeypatch, in_use: bool = False, conflicts: list | None = None) -> None:
    monkeypatch.setattr(scan, "image_in_use", lambda image, key="": in_use)
    monkeypatch.setattr(saves_sync, "conflict_versions", lambda s, game: list(conflicts or []))


def test_plan_cases(settings, tmp_path, monkeypatch):
    quiet(monkeypatch)
    forme = image_rename.plan(settings, img(tmp_path), f"{GAME} (v2)", {"machines": []})
    assert forme["case"] == "forme" and forme["to_key"] == KEY and forme["refusal"] == ""
    assert forme["files"] == [{"from": f"{GAME}.wsquashfs", "to": f"{GAME} (v2).wsquashfs"}]
    steam = image_rename.plan(settings, img(tmp_path, appid="1234"), "Autre Titre", {"machines": []})
    assert steam["case"] == "steam" and steam["to_key"] == KEY and steam["refusal"] == ""
    ctx = image_rename.plan(settings, img(tmp_path), "Jeu Nouveau", {"machines": []})
    assert ctx["case"] == "contexte" and ctx["to_key"] == saves.tech_name("Jeu Nouveau", "win")
    assert ctx["from_key"] == KEY and ctx["refusal"] == ""


def test_plan_refuses_invalid_identical_and_taken_names(settings, tmp_path, monkeypatch):
    quiet(monkeypatch)
    info = img(tmp_path)
    assert image_rename.plan(settings, info, "dossier:Truc", {"machines": []})["refusal"].startswith("nom invalide")
    assert image_rename.plan(settings, info, "a/b", {"machines": []})["refusal"].startswith("nom invalide")
    assert image_rename.plan(settings, info, GAME, {"machines": []})["refusal"] == "nom identique"
    put_version(settings, "jeunouveau", gz("v1"))                 # réserve déjà sous la clé cible
    refusal = image_rename.plan(settings, info, "Jeu Nouveau", {"machines": []})["refusal"]
    assert refusal.startswith("contexte déjà présent")
    assert image_rename.plan(settings, info, f"{GAME} (v2)", {"machines": []})["refusal"] == ""   # forme : libre
    monkeypatch.setattr(scan, "library_keys", lambda s: {"jeunouveau"})
    assert image_rename.plan(settings, info, "Jeu Nouveau", {"machines": []})["refusal"].startswith(
        "contexte déjà utilisé")


def test_plan_refuses_target_on_disk_running_old_and_conflict(settings, tmp_path, monkeypatch):
    quiet(monkeypatch)
    info = img(tmp_path)
    img(tmp_path, name="Jeu Nouveau")                              # cible présente sur le disque
    assert image_rename.plan(settings, info, "Jeu Nouveau", {"machines": []})["refusal"].startswith("cible")
    (tmp_path / "roms" / "win" / "Jeu Nouveau.wsquashfs").unlink()
    quiet(monkeypatch, in_use=True)
    assert image_rename.plan(settings, info, "Jeu Nouveau", {"machines": []})["refusal"].startswith("jeu en cours")
    quiet(monkeypatch)
    old = info.path.with_name(info.path.name + ".old")
    old.write_bytes(b"o")
    assert "à valider" in image_rename.plan(settings, info, "Jeu Nouveau", {"machines": []})["refusal"]
    old.unlink()
    quiet(monkeypatch, conflicts=[{"name": "c"}])
    assert "conflit" in image_rename.plan(settings, info, "Jeu Nouveau", {"machines": []})["refusal"]


def test_plan_targets_only_installed_clients(settings, tmp_path, monkeypatch):
    quiet(monkeypatch)
    status = {"machines": [M_OK, M_AIBOX, M_OFF, M_OLD]}
    plan = image_rename.plan(settings, img(tmp_path), "Jeu Nouveau", status)
    assert plan["installed"] == [{"id": "m1", "name": "SteamBox", "version": 18},
                                 {"id": "m4", "name": "ancien", "version": 17}]
    assert plan["offline"] == [{"id": "m3", "name": "steamdeck"}]
    assert plan["old_agents"] == [{"id": "m4", "name": "ancien"}]


def test_rename_files_with_neighbours(settings, tmp_path):
    info = img(tmp_path)
    old = info.path.with_name(info.path.name + ".old")
    autorun = info.path.with_name(info.path.name + ".autorun")
    old.write_bytes(b"o")
    autorun.write_text("CMD=x\n", encoding="utf-8")
    new = info.path.with_name("Jeu Nouveau.wsquashfs")
    pairs = image_rename.rename_files(info, "Jeu Nouveau")
    assert pairs == [(info.path, new), (old, new.with_name(new.name + ".old")),
                     (autorun, new.with_name(new.name + ".autorun"))]
    assert new.read_bytes() == b"x" * 10 and new.with_name(new.name + ".old").read_bytes() == b"o"
    assert not info.path.exists() and not old.exists() and not autorun.exists()
    assert new.with_name(new.name + ".autorun").read_text(encoding="utf-8") == "CMD=x\n"


def test_rename_folder_keeps_its_content(settings, tmp_path):
    info = img(tmp_path, folder=True)
    (info.path / "save.txt").write_text("s", encoding="utf-8")
    image_rename.rename_files(info, "Jeu Nouveau")
    new = info.path.with_name("Jeu Nouveau.pc")
    assert (new / "save.txt").read_text(encoding="utf-8") == "s"
    assert not info.path.exists()


def test_rename_files_rolls_back_on_error(settings, tmp_path, monkeypatch):
    info = img(tmp_path)
    old = info.path.with_name(info.path.name + ".old")
    autorun = info.path.with_name(info.path.name + ".autorun")
    old.write_bytes(b"o")
    autorun.write_text("CMD=x\n", encoding="utf-8")
    real_move = image_rename._move

    def failing(src, dst):
        if src.name.endswith(".autorun"):
            raise OSError("disque en lecture seule")
        real_move(src, dst)

    monkeypatch.setattr(image_rename, "_move", failing)
    with pytest.raises(ManagerError, match="remis en place"):
        image_rename.rename_files(info, "Jeu Nouveau")
    assert info.path.exists() and old.exists() and autorun.exists()
    assert not info.path.with_name("Jeu Nouveau.wsquashfs").exists()


def test_move_context_moves_reserve_archive_and_alias(settings, watch, tmp_path):
    put_version(settings, KEY, gz("v1"))                          # identité : nom GAME
    saves_archive.store_archive(settings, KEY, "suppression")
    image_delete.add_pending(settings, GAME, ["m3"])
    archive_watch._save(settings, {KEY: 5.0})
    image_rename.move_context(settings, KEY, "jeunouveau", GAME, "Jeu Nouveau")
    assert not saves_store.reserve_dir(settings, KEY).exists()
    assert (saves_store.reserve_dir(settings, "jeunouveau") / saves_store.CURRENT).is_file()
    meta = saves_store.reserve_meta(settings, "jeunouveau")
    assert meta["name"] == "Jeu Nouveau" and meta["aliases"] == [GAME]
    assert saves_archive.archive_info(settings, "jeunouveau")["name"] == "Jeu Nouveau"
    assert saves_archive.is_archived(settings, "jeunouveau") and not saves_archive.is_archived(settings, KEY)
    assert archive_watch._load(settings) == {"jeunouveau": 5.0}
    assert "jeunouveau" in archive_watch._timers
    assert image_delete._load(settings) == {"Jeu Nouveau": ["m3"]}


def test_move_context_refuses_existing_target_before_moving(settings, tmp_path):
    put_version(settings, KEY, gz("v1"))
    put_version(settings, "jeunouveau", gz("v2"))
    with pytest.raises(ManagerError):
        image_rename.move_context(settings, KEY, "jeunouveau", GAME, "Jeu Nouveau")
    assert saves_store.reserve_dir(settings, KEY).is_dir()


def test_same_key_moves_nothing_but_names_and_pending(settings, tmp_path):
    """Même clé (forme, steam) : aucun dossier ne bouge, mais le nom d'affichage, l'alias et la
    désinstallation reportée suivent le nouveau nom."""
    put_version(settings, KEY, gz("v1"))
    saves_archive.store_archive(settings, KEY, "suppression")
    image_delete.add_pending(settings, GAME, ["m3"])
    archive_watch._save(settings, {KEY: 5.0})
    image_rename.move_context(settings, KEY, KEY, GAME, "Autre Nom")
    assert saves_store.reserve_dir(settings, KEY).is_dir() and saves_archive.is_archived(settings, KEY)
    meta = saves_store.reserve_meta(settings, KEY)
    assert meta["name"] == "Autre Nom" and meta["aliases"] == [GAME]
    assert saves_archive.archive_info(settings, KEY)["name"] == "Autre Nom"
    assert image_delete._load(settings) == {"Autre Nom": ["m3"]}
    assert archive_watch._load(settings) == {KEY: 5.0}


def test_same_key_without_meta_creates_none(settings, caplog):
    saves_store.reserve_dir(settings, "sansmeta").mkdir(parents=True)
    with caplog.at_level(logging.INFO):
        image_rename.move_context(settings, "sansmeta", "sansmeta", GAME, "Autre Nom")
    assert not (saves_store.reserve_dir(settings, "sansmeta") / saves_store.META).exists()
    assert "sansmeta" in caplog.text


def test_move_context_rollback_failure_still_raises_manager_error(settings, monkeypatch, caplog):
    put_version(settings, KEY, gz("v1"))
    saves_archive.store_archive(settings, KEY, "suppression")
    real_move = image_rename._move
    calls = []

    def failing(src, dst):
        calls.append(src)
        if len(calls) in (2, 3):                              # 2 : archive ; 3 : retour arrière
            raise OSError("disque en lecture seule")
        real_move(src, dst)

    monkeypatch.setattr(image_rename, "_move", failing)
    with caplog.at_level(logging.ERROR), pytest.raises(ManagerError):
        image_rename.move_context(settings, KEY, "jeunouveau", GAME, "Jeu Nouveau")
    assert "non remis en place" in caplog.text


def test_move_context_write_failure_restores_both_folders(settings, monkeypatch):
    put_version(settings, KEY, gz("v1"))
    saves_archive.store_archive(settings, KEY, "suppression")
    real_write = image_rename.write_atomic
    calls = []

    def second_write_fails(path, text):
        calls.append(path)
        if len(calls) == 2:                                   # méta de la réserve écrite, archive non
            raise OSError("disque plein")
        real_write(path, text)

    monkeypatch.setattr(image_rename, "write_atomic", second_write_fails)
    with pytest.raises(ManagerError):
        image_rename.move_context(settings, KEY, "jeunouveau", GAME, "Jeu Nouveau")
    assert saves_store.reserve_dir(settings, KEY).is_dir() and saves_archive.is_archived(settings, KEY)
    assert not saves_store.reserve_dir(settings, "jeunouveau").exists()
    assert saves_store.reserve_meta(settings, KEY)["name"] == GAME      # écriture annulée
    assert saves_archive.archive_info(settings, KEY)["name"] == GAME


def test_plan_refuses_until_library_is_scanned(settings, tmp_path, monkeypatch):
    quiet(monkeypatch)
    monkeypatch.setattr(scan, "library_scanned", lambda s: False)
    refusal = image_rename.plan(settings, img(tmp_path), "Jeu Nouveau", {"machines": []})["refusal"]
    assert refusal == "bibliothèque pas encore analysée : réessayer après l'analyse"
    assert image_rename.plan(settings, img(tmp_path), f"{GAME} (v2)", {"machines": []})["refusal"] == ""


def test_plan_refuses_neighbour_target_already_present(settings, tmp_path, monkeypatch):
    quiet(monkeypatch)
    info = img(tmp_path)                                      # pas de voisin sur l'ancienne image
    taken = info.path.with_name("Jeu Nouveau.wsquashfs.autorun")
    taken.write_text("CMD=x\n", encoding="utf-8")
    assert image_rename.plan(settings, info, "Jeu Nouveau", {"machines": []})["refusal"] == \
        "cible déjà présente : Jeu Nouveau.wsquashfs.autorun"
    with pytest.raises(ManagerError, match="cible déjà présente"):
        image_rename.rename_files(info, "Jeu Nouveau")
    assert info.path.exists()


def test_plan_folder_pc(settings, tmp_path, monkeypatch):
    quiet(monkeypatch)
    info = img(tmp_path, folder=True)
    plan = image_rename.plan(settings, info, "Jeu Nouveau", {"machines": []})
    assert plan["folder"] is True and plan["refusal"] == ""
    assert plan["files"] == [{"from": f"{GAME}.pc", "to": "Jeu Nouveau.pc"}]
    (tmp_path / "roms" / "win" / "Jeu Nouveau.pc").mkdir()
    assert image_rename.plan(settings, info, "Jeu Nouveau", {"machines": []})["refusal"] == \
        "cible déjà présente : Jeu Nouveau.pc"


def test_bookkeeping_failure_after_move_is_logged_not_raised(settings, watch, monkeypatch, caplog):
    """Après le point de non-retour (dossiers déplacés, noms écrits), une écriture de tenue de compte
    qui échoue est journalisée ; le contexte reste déplacé et rien n'est annulé."""
    put_version(settings, KEY, gz("v1"))
    image_delete.add_pending(settings, GAME, ["m3"])
    archive_watch._save(settings, {KEY: 5.0})

    def failing_save(s, data):
        raise OSError("disque plein")

    monkeypatch.setattr(image_delete, "_save", failing_save)
    with caplog.at_level(logging.ERROR):
        image_rename.move_context(settings, KEY, "jeunouveau", GAME, "Jeu Nouveau")
    assert saves_store.reserve_dir(settings, "jeunouveau").is_dir()
    assert not saves_store.reserve_dir(settings, KEY).exists()
    assert saves_store.reserve_meta(settings, "jeunouveau")["name"] == "Jeu Nouveau"
    assert "désinstallations reportées de" in caplog.text


# ------------------------------------------------------------------ tâche « rename »

def rtask(info, installed=("m1",), offline=("m3",), new: str = "Jeu Nouveau"):
    from types import SimpleNamespace
    return SimpleNamespace(image=info.id, image_path=str(info.path), params={
        "name": info.name, "new_name": new, "folder": info.kind == "folder",
        "from_key": KEY, "to_key": KEY, "installed": list(installed), "offline": list(offline)})


def rsetup(settings, tmp_path, monkeypatch, host=None, replies=(None,), version: int = 18, folder=False):
    """Image (ou dossier) de bibliothèque, analyse et refus neutralisés, clients factices ; renvoie
    (info, journal des appels, hôte)."""
    from app import library_index
    info = img(tmp_path, folder=folder)
    calls: list = []
    quiet(monkeypatch)
    monkeypatch.setattr(scan, "library_scanned", lambda s: True)       # changement de contexte : analyse faite
    monkeypatch.setattr(scan, "library_keys", lambda s: set())
    monkeypatch.setattr(library_index, "find_image", lambda s, image_id: info)
    monkeypatch.setattr(library_index, "refresh_library", lambda s, force: calls.append("refresh") or [])
    real_files, real_context = image_rename.rename_files, image_rename.move_context
    monkeypatch.setattr(image_rename, "rename_files",
                        lambda i, new: calls.append("files") or real_files(i, new))
    monkeypatch.setattr(image_rename, "move_context",
                        lambda *a: calls.append("context") or real_context(*a))
    host = host or FakeHost(replies)
    use_host(monkeypatch, host, version)
    return info, calls, host


def test_run_rename_order(settings, tmp_path, monkeypatch):
    info, calls, host = rsetup(settings, tmp_path, monkeypatch)
    task = rtask(info, installed=("m1",), offline=("m3",))
    result = image_rename.run_rename(settings, task, None)
    assert calls == ["files", "context", "refresh"]          # clients après le disque et la bibliothèque
    assert host.calls == [(GAME, "Jeu Nouveau", False)]
    assert (tmp_path / "roms" / "win" / "Jeu Nouveau.wsquashfs").is_file()
    assert not info.path.exists()
    assert image_rename.pending_for(settings, "m3") == [{"from": GAME, "to": "Jeu Nouveau", "folder": False}]
    out = task.params["result"]
    assert out["files"] == [{"from": f"{GAME}.wsquashfs", "to": "Jeu Nouveau.wsquashfs"}]
    assert out["moved"] is True                              # nom différent : contexte « jeunouveau »
    assert [r["id"] for r in out["results"]] == ["m1", "m3"] and all(r["ok"] for r in out["results"])
    assert "Jeu Nouveau" in result


def test_run_rename_file_error_rolls_back(settings, tmp_path, monkeypatch):
    from app.services.errors import ManagerError
    info, calls, host = rsetup(settings, tmp_path, monkeypatch)

    def refuse(src, dst):
        raise PermissionError("lecture seule")
    monkeypatch.setattr(image_rename, "_move", refuse)
    with pytest.raises(ManagerError, match="lecture seule"):
        image_rename.run_rename(settings, rtask(info), None)
    assert calls == ["files"] and host.calls == []           # rien d'autre n'a été appelé
    assert info.path.exists()
    assert image_rename.pending_for(settings, "m3") == []


def test_run_rename_context_error_moves_files_back(settings, tmp_path, monkeypatch):
    from app.services.errors import ManagerError
    info, calls, host = rsetup(settings, tmp_path, monkeypatch)

    def failing_context(*args):
        raise ManagerError("déplacement du contexte impossible")
    monkeypatch.setattr(image_rename, "move_context", failing_context)
    with pytest.raises(ManagerError, match="contexte"):
        image_rename.run_rename(settings, rtask(info), None)
    assert info.path.exists() and not (tmp_path / "roms" / "win" / "Jeu Nouveau.wsquashfs").exists()
    assert calls == ["files"] and host.calls == []


def test_run_rename_refused_touches_nothing(settings, tmp_path, monkeypatch):
    from app.services.errors import ManagerError
    info, calls, host = rsetup(settings, tmp_path, monkeypatch)
    monkeypatch.setattr(scan, "image_in_use", lambda image, key="": True)
    with pytest.raises(ManagerError, match="jeu en cours"):
        image_rename.run_rename(settings, rtask(info), None)
    assert calls == [] and host.calls == [] and info.path.exists()


def test_run_rename_unreachable_becomes_pending(settings, tmp_path, monkeypatch):
    info, _calls, _host = rsetup(settings, tmp_path, monkeypatch,
                               replies=[AgentUnreachable("connexion refusée")])
    task = rtask(info, installed=("m1",), offline=())
    image_rename.run_rename(settings, task, None)
    assert image_rename.pending_for(settings, "m1") == [{"from": GAME, "to": "Jeu Nouveau", "folder": False}]
    [row] = task.params["result"]["results"]
    assert row["id"] == "m1" and row["ok"] is True and "à son retour" in row["message"]


def test_run_rename_client_refusal_is_a_failed_row_without_rollback(settings, tmp_path, monkeypatch):
    info, _calls, _host = rsetup(settings, tmp_path, monkeypatch,
                               replies=[RenameConflict("jeu monté ou en cours")])
    task = rtask(info, installed=("m1",), offline=())
    image_rename.run_rename(settings, task, None)
    assert (tmp_path / "roms" / "win" / "Jeu Nouveau.wsquashfs").is_file()    # pas de retour arrière
    assert image_rename.pending_for(settings, "m1") == []
    [row] = task.params["result"]["results"]
    assert row["ok"] is False and row["message"] == "jeu monté ou en cours"


def test_run_rename_old_agent_notes(settings, tmp_path, monkeypatch):
    info, _calls, host = rsetup(settings, tmp_path, monkeypatch, version=17)
    task = rtask(info, installed=("m1",), offline=())
    image_rename.run_rename(settings, task, None)
    assert host.calls == []                                   # agent 17 : aucun appel
    [row] = task.params["result"]["results"]
    assert row["ok"] is True and "lanceur à mettre à jour" in row["message"]
    assert "garde l'ancien nom" in row["message"]


def test_run_rename_autonome_renames_without_clients(settings, tmp_path, monkeypatch):
    info, _calls, host = rsetup(settings, tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "mode", "autonome")
    task = rtask(info, installed=("m1",), offline=("m3",))
    image_rename.run_rename(settings, task, None)
    assert (tmp_path / "roms" / "win" / "Jeu Nouveau.wsquashfs").is_file()
    assert host.calls == []                                   # mode autonome : aucun client joint
    assert image_rename.pending_for(settings, "m1") == [{"from": GAME, "to": "Jeu Nouveau", "folder": False}]
    assert image_rename.pending_for(settings, "m3") == [{"from": GAME, "to": "Jeu Nouveau", "folder": False}]
    rows = task.params["result"]["results"]
    assert [r["id"] for r in rows] == ["m1", "m3"] and all("à son retour" in r["message"] for r in rows)


def test_run_rename_refresh_failure_still_notifies_clients(settings, tmp_path, monkeypatch, caplog):
    from app import library_index
    info, _calls, host = rsetup(settings, tmp_path, monkeypatch)

    def broken(s, force):
        raise RuntimeError("relecture en échec")
    monkeypatch.setattr(library_index, "refresh_library", broken)
    task = rtask(info, installed=("m1",), offline=("m3",))
    with caplog.at_level(logging.ERROR):
        image_rename.run_rename(settings, task, None)          # la tâche ne lève pas
    assert host.calls == [(GAME, "Jeu Nouveau", False)]        # clients prévenus malgré la relecture
    assert image_rename.pending_for(settings, "m3") == [{"from": GAME, "to": "Jeu Nouveau", "folder": False}]
    assert "relecture en échec" in caplog.text


def test_run_rename_uses_runtime_keys_and_kind(settings, tmp_path, monkeypatch):
    """Clés et nature (dossier) relues au lancement : les paramètres de la demande peuvent être périmés."""
    info, _calls, host = rsetup(settings, tmp_path, monkeypatch, folder=True)
    seen = []
    real_context = image_rename.move_context
    monkeypatch.setattr(image_rename, "move_context",
                        lambda s, fk, tk, old, new: seen.append((fk, tk)) or real_context(s, fk, tk, old, new))
    task = rtask(info, installed=("m1",), offline=())
    task.params.update(from_key="PERIMEE", to_key="PERIMEE", folder=False)
    image_rename.run_rename(settings, task, None)
    assert seen == [(KEY, "jeunouveau")]                       # clés relues, pas celles de la demande
    assert host.calls == [(GAME, "Jeu Nouveau", True)]         # dossier .pc relu
    assert task.params["result"]["moved"] is True


def test_run_rename_result_carries_new_id(settings, tmp_path, monkeypatch):
    info, _calls, _host = rsetup(settings, tmp_path, monkeypatch)
    task = rtask(info, installed=(), offline=())
    image_rename.run_rename(settings, task, None)
    assert task.params["result"]["id"] == "win/Jeu Nouveau"
    info2, _, _ = rsetup(settings, tmp_path / "f", monkeypatch, folder=True)
    task2 = rtask(info2, installed=(), offline=())
    image_rename.run_rename(settings, task2, None)
    assert task2.params["result"]["id"] == "win/Jeu Nouveau.pc"


def test_run_rename_context_error_and_stuck_files_are_reported(settings, tmp_path, monkeypatch):
    from app.services.errors import ManagerError
    info, _calls, host = rsetup(settings, tmp_path, monkeypatch)
    real_move = image_rename._move
    seen: list = []

    def move_once(src, dst):                                   # l'aller passe, le retour échoue
        seen.append(src)
        if len(seen) > 1:
            raise OSError("disque")
        real_move(src, dst)
    monkeypatch.setattr(image_rename, "_move", move_once)

    def failing_context(*args):
        raise ManagerError("déplacement du contexte impossible")
    monkeypatch.setattr(image_rename, "move_context", failing_context)
    with pytest.raises(ManagerError, match="fichiers non remis en place"):
        image_rename.run_rename(settings, rtask(info), None)
    assert host.calls == []
