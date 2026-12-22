"""Archives des sauvegardes (services/saves_archive.py) : une copie unique par jeu, hors de la
réserve, restaurée quand l'image revient (docs/superpowers/specs/2026-12-12-archives-sauvegardes-design.md)."""

from __future__ import annotations

import hashlib
import json

import pytest

from app.config import set_saves_machine_field
from app.services import install, saves_archive, saves_status, saves_store, saves_sync
from app.services.errors import ManagerError
from tests.save_tars import save_tar
from tests.test_machine_api import mapi, put_tar  # noqa: F401 (fixture)
from tests.test_saves import agents, api, associate, machine_ids, make_settings  # noqa: F401 (fixtures)

GAME = "Split Fiction"      # nom du dossier sur le Steam Deck (agent < 17, ancien nom)
KEY = "splitfiction"        # clé du contexte : réserve et archives du manager


def gz(text: str) -> bytes:
    """Vraie archive : une partie de 1000 octets datée 1000 (contenu selon `text`)."""
    return save_tar({"_profil_/Documents/s.sav": (text.encode().ljust(1000, b"."), 1000)})


# Copie du Deck sans base commune : partie nettement plus légère que celle du manager (règle de la taille)
DECK = save_tar({"_profil_/Documents/s.sav": (b"deck", 5)})


def put_version(settings, game: str, data: bytes, **kw) -> None:
    """Range `data` comme nouvelle version courante de la réserve (comme un envoi de client) ; le
    contexte KEY porte le nom d'affichage GAME."""
    part = saves_store.reserve_dir(settings, game) / "upload.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(data)
    saves_store.store(settings, game, part, fingerprint=hashlib.sha256(data).hexdigest(),
                      newest=kw.get("newest", 1000), size=len(data), profile=kw.get("profile", "steamuser"),
                      source=kw.get("source", "SteamBox"), content=kw.get("content", "c" * 64),
                      identity={"name": GAME} if game == KEY else None)


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


def test_store_then_restore_round_trip(settings):
    put_version(settings, KEY, gz("v1"))
    put_version(settings, KEY, gz("v2"))
    saves_store.record_state(settings, KEY, "m1", hashlib.sha256(gz("v2")).hexdigest())
    before = saves_store.reserve_meta(settings, KEY)
    saves_archive.store_archive(settings, KEY, "manuel")
    saves_archive.drop_reserve(settings, KEY)
    assert saves_store.reserve_games(settings) == []
    assert saves_archive.is_archived(settings, KEY)

    saves_archive.restore_archive(settings, KEY)
    assert not saves_archive.is_archived(settings, KEY)
    current = saves_store.reserve_dir(settings, KEY) / saves_store.CURRENT
    assert current.read_bytes() == gz("v2")
    meta = saves_store.reserve_meta(settings, KEY)
    for key in ("fingerprint", "profile", "content", "newest", "size", "source"):
        assert meta[key] == before[key]
    assert meta["states"] == {} and meta.get("synced", {}) == {}     # aucun client à jour d'office


def test_archived_games_lists_date_size_origin(settings):
    put_version(settings, KEY, gz("v1"))
    saves_archive.store_archive(settings, KEY, "auto")
    saves_archive.set_pending(settings, KEY, ["m2"])
    [entry] = saves_archive.archived_games(settings)
    assert (entry["game"], entry["label"]) == (KEY, GAME) and entry["origin"] == "auto" and entry["pending"] == ["m2"]
    assert entry["size"] == len(gz("v1")) and entry["archived_at"] > 0


def test_store_without_current_refused(settings):
    with pytest.raises(ManagerError):
        saves_archive.store_archive(settings, KEY, "manuel")
    assert not saves_archive.is_archived(settings, KEY)


def test_restore_never_overwrites_a_current_version(settings):
    put_version(settings, KEY, gz("old"))
    saves_archive.store_archive(settings, KEY, "manuel")
    saves_archive.drop_reserve(settings, KEY)
    put_version(settings, KEY, gz("new game"))          # nouvelle partie commencée entre-temps
    with pytest.raises(ManagerError):
        saves_archive.restore_archive(settings, KEY)
    assert (saves_store.reserve_dir(settings, KEY) / saves_store.CURRENT).read_bytes() == gz("new game")
    assert saves_archive.is_archived(settings, KEY)     # l'archive reste


def test_archive_dir_is_not_a_reserve_game(settings):
    put_version(settings, KEY, gz("v1"))
    put_version(settings, "Autre", gz("x"))
    saves_archive.store_archive(settings, KEY, "manuel")
    saves_archive.drop_reserve(settings, KEY)
    assert saves_archive.archive_root(settings).name == ".archives"
    assert saves_store.reserve_games(settings) == ["Autre"]


def test_delete_archive(settings):
    put_version(settings, KEY, gz("v1"))
    saves_archive.store_archive(settings, KEY, "manuel")
    saves_archive.delete_archive(settings, KEY)
    assert saves_archive.archived_games(settings) == []
    with pytest.raises(KeyError):
        saves_archive.delete_archive(settings, KEY)


def test_store_failure_leaves_the_reserve_untouched(settings, monkeypatch):
    put_version(settings, KEY, gz("v1"))

    def boom(*a, **k):
        raise OSError("disque plein")

    monkeypatch.setattr(saves_archive, "publish_new", boom)
    with pytest.raises(OSError):
        saves_archive.store_archive(settings, KEY, "manuel")
    assert not saves_archive.is_archived(settings, KEY)
    assert saves_store.reserve_games(settings) == [KEY]
    folder = saves_archive.archive_root(settings) / KEY
    assert not folder.exists() or not any(folder.iterdir())        # pas d'archive partielle


def test_archive_json_is_readable(settings):
    put_version(settings, KEY, gz("v1"))
    saves_archive.store_archive(settings, KEY, "manuel")
    info = json.loads((saves_archive.archive_root(settings) / KEY / "archive.json").read_text())
    assert info["fingerprint"] == hashlib.sha256(gz("v1")).hexdigest() and info["origin"] == "manuel"


# ------------------------------------------------------------------ opération « archive »



@pytest.fixture
def roms(tmp_path, settings, monkeypatch):
    """Bibliothèque vide (roms/win), déjà analysée : le jeu n'a plus d'image."""
    from app.services import scan
    root = tmp_path / "roms"
    (root / "win").mkdir(parents=True)
    settings.roms_dirs = [str(root)]
    monkeypatch.setattr(scan, "_CACHE_DIR", tmp_path / "cache")
    scan.scan_all(settings)
    return root


def installed(monkeypatch, machines):
    """install.status factice : [(id, name, ok, [jeux installés])]."""
    rows = [{"id": i, "name": n, "ok": ok, "message": "" if ok else "client injoignable",
             "games": [g for g in games if g.endswith((".wsquashfs", ".squashfs"))],
             "folders": [g for g in games if g.endswith(".pc")], "others": []}
            for i, n, ok, games in machines]
    monkeypatch.setattr(install, "status", lambda settings, refresh=False: {"machines": rows})


def deck_with_game(agents, settings, version="16"):  # noqa: F811
    deck = agents("steamdeck", games={GAME: (DECK, None, 5)}, version=version)
    associate(settings, deck)
    return deck, machine_ids(settings)["steamdeck"]


def test_archive_keeps_one_copy_and_erases_everything_else(agents, settings, roms, monkeypatch):  # noqa: F811
    deck, deck_id = deck_with_game(agents, settings)
    for i in range(4):                                       # courante + 3 versions datées
        put_version(settings, KEY, gz(f"v{i}"))
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    [result] = [r for r in saves_sync.archive(settings, [KEY], "manuel")["results"] if r["machine_id"] == deck_id]
    assert result["ok"], result
    assert not saves_store.reserve_dir(settings, KEY).exists()
    assert saves_archive.is_archived(settings, KEY)
    assert (saves_archive.archive_root(settings) / KEY / saves_archive.ARCHIVE).read_bytes() == gz("v3")
    assert GAME not in deck["st"]["games"]
    assert [e.get("discard") for e in deck["st"]["log"] if e["method"] == "DELETE"] == [True]


def test_archive_refused_when_image_present(agents, settings, roms, monkeypatch):  # noqa: F811
    deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    (roms / "win" / f"{GAME}.wsquashfs").write_bytes(b"img")
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    [result] = saves_sync.archive(settings, [KEY], "manuel")["results"]
    assert not result["ok"] and result["message"] == "image présente dans la bibliothèque"
    assert not saves_archive.is_archived(settings, KEY) and GAME in deck["st"]["games"]
    assert saves_sync.archive_refusal(settings, KEY, auto=False) == "image présente dans la bibliothèque"


def test_archive_refused_when_installed_on_a_client(agents, settings, roms, monkeypatch):  # noqa: F811
    _deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    installed(monkeypatch, [(deck_id, "steamdeck", True, [f"{GAME}.wsquashfs"])])
    assert saves_sync.archive_refusal(settings, KEY, auto=False) == "installé sur steamdeck"
    installed(monkeypatch, [(deck_id, "steamdeck", True, [f"{GAME}.pc"])])
    assert saves_sync.archive_refusal(settings, KEY, auto=True) == "installé sur steamdeck"


def test_archive_refused_without_manager_copy_or_with_conflict(agents, settings, roms, monkeypatch):  # noqa: F811
    _deck, deck_id = deck_with_game(agents, settings)
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    assert saves_sync.archive_refusal(settings, KEY, auto=False) == "pas de copie sur le manager"
    put_version(settings, KEY, gz("v1"))
    part = saves_store.reserve_dir(settings, KEY) / "c.part"
    part.write_bytes(gz("other"))
    saves_store.store_conflict(settings, KEY, part, machine_id=deck_id, fingerprint="f" * 64, newest=9,
                               size=5, source="steamdeck", content="", profile=None, dir_path=None)
    assert saves_sync.archive_refusal(settings, KEY, auto=False) == "conflit à départager"


def test_archive_refused_for_declared_folders_and_switch(settings):
    for game in ("dossier:hookshot", "switch:0100ABCD00000000"):
        assert saves_sync.archive_refusal(settings, game, auto=False) == "seuls les jeux PC s'archivent"


def test_auto_archive_does_not_wait_for_offline_clients(agents, settings, roms, monkeypatch):  # noqa: F811
    # Le Steam Deck ne se connecte presque jamais : l'automatique n'attend pas ; sa copie est
    # supprimée à son retour, seulement si le jeu n'y est pas installé et que sa copie n'a pas changé
    _deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    saves_store.record_state(settings, KEY, deck_id, "f" * 64)
    set_saves_machine_field(settings, deck_id, "url", "https://127.0.0.1:9")    # éteint
    installed(monkeypatch, [(deck_id, "steamdeck", False, [])])
    assert saves_sync.archive_refusal(settings, KEY, auto=True) == ""
    saves_sync.archive(settings, [KEY], "auto")
    assert saves_archive.is_archived(settings, KEY)
    assert saves_archive.archived_games(settings)[0]["pending"] == [deck_id]


def test_manual_archive_marks_unreachable_clients_pending(agents, settings, roms, monkeypatch):  # noqa: F811
    _deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    saves_store.record_state(settings, KEY, deck_id, "f" * 64)              # le Deck a déjà eu une copie
    set_saves_machine_field(settings, deck_id, "url", "https://127.0.0.1:9")    # éteint
    installed(monkeypatch, [(deck_id, "steamdeck", False, [])])
    assert saves_sync.archive_refusal(settings, KEY, auto=False) == ""
    results = saves_sync.archive(settings, [KEY], "manuel")["results"]
    assert saves_archive.is_archived(settings, KEY)
    assert saves_archive.archived_games(settings)[0]["pending"] == [deck_id]
    # Client hors ligne : cas normal (le Deck ne se connecte presque jamais), pas un échec
    [deck] = [r for r in results if r["machine_id"] == deck_id]
    assert deck["ok"] and deck["deferred"] and deck["message"] == "steamdeck hors ligne : suppression à son retour"
    assert not saves_store.reserve_dir(settings, KEY).exists()


def test_old_agent_gets_a_normal_delete(agents, settings, roms, monkeypatch):  # noqa: F811
    deck, deck_id = deck_with_game(agents, settings, version="15")
    put_version(settings, KEY, gz("v1"))
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    saves_sync.archive(settings, [KEY], "manuel")
    assert [e.get("discard") for e in deck["st"]["log"] if e["method"] == "DELETE"] == [None]
    assert GAME not in deck["st"]["games"]


def test_failed_copy_erases_nothing(agents, settings, roms, monkeypatch):  # noqa: F811
    deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])

    def boom(*a, **k):
        raise OSError("disque plein")

    monkeypatch.setattr(saves_archive, "publish_new", boom)
    [result] = saves_sync.archive(settings, [KEY], "manuel")["results"]
    assert not result["ok"] and "disque plein" in result["message"]
    assert GAME in deck["st"]["games"] and saves_store.reserve_games(settings) == [KEY]
    assert [e for e in deck["st"]["log"] if e["method"] == "DELETE"] == []


def test_archive_routes(api, monkeypatch):  # noqa: F811
    client, settings, queue = api
    put_version(settings, KEY, gz("v1"))
    response = client.post("/api/saves/archive", json={"games": [KEY]})
    assert response.status_code == 200
    task = queue.get(response.json()["task"])
    assert task.kind == "saves" and task.params["op"] == "archive" and task.params["origin"] == "manuel"
    assert task.params["games"] == [KEY]
    legacy = queue.get(client.post("/api/saves/archive", json={"games": [GAME]}).json()["task"])
    assert legacy.params["games"] == [KEY]                   # page restée ouverte : nom rattaché à la clé
    assert client.post("/api/saves/archive", json={"games": [KEY, KEY]}).status_code == 422
    assert client.post("/api/saves/archive", json={"games": [KEY, GAME]}).status_code == 422     # même clé
    assert client.post("/api/saves/archive", json={"games": ["../x"]}).status_code == 422

    saves_archive.store_archive(settings, KEY, "manuel")
    listed = client.get("/api/saves/archives").json()["archives"]
    assert [(a["game"], a["label"]) for a in listed] == [(KEY, GAME)]
    assert client.post("/api/saves/archives/delete", json={"game": KEY}).json() == {"ok": True}
    assert client.get("/api/saves/archives").json()["archives"] == []
    assert client.post("/api/saves/archives/delete", json={"game": KEY}).status_code == 404


# ------------------------------------------------------------------ jeu archivé : hors du suivi

def archived(settings, game: str = KEY) -> None:
    put_version(settings, game, gz("v1"))
    saves_archive.store_archive(settings, game, "manuel")
    saves_archive.drop_reserve(settings, game)


def test_archived_game_absent_from_v1_list(mapi):  # noqa: F811
    client, settings, headers_a, _ = mapi
    archived(settings)
    put_version(settings, "Autre", gz("x"))
    names = [g["name"] for g in client.get("/v1/saves/list", headers=headers_a).json()["games"]]
    assert names == ["Autre"]


def test_put_of_an_archived_game_is_ignored(mapi):  # noqa: F811
    client, settings, headers_a, _ = mapi
    archived(settings)
    data = gz("copie en retard")
    response = put_tar(client, headers_a, data, game=GAME)
    assert response.status_code == 200
    assert response.json() == {"fingerprint": hashlib.sha256(data).hexdigest(), "archived": "", "same": True}
    assert saves_store.reserve_games(settings) == [] and saves_archive.is_archived(settings, KEY)


def test_status_skips_archived_games(agents, settings):  # noqa: F811
    deck_with_game(agents, settings)              # le client a encore sa copie (suppression en attente)
    archived(settings)
    assert KEY not in [g["game"] for g in saves_status.status(settings)["games"]]
    assert saves_status.status(settings, [KEY])["games"] == []


def test_sync_auto_does_not_pull_an_archived_game(agents, settings):  # noqa: F811
    deck = agents("steamdeck", games={GAME: (DECK, None, 5)}, version="16", auto=True)
    associate(settings, deck)
    archived(settings)
    saves_sync.sync_auto(settings)
    assert saves_store.reserve_games(settings) == []
    assert [e for e in deck["st"]["log"] if e["method"] == "GET" and e["path"] == "/v1/saves/tar"] == []


# ------------------------------------------------------------------ relecture finale : garde-fous

def test_archive_refused_when_a_client_copy_is_ahead(agents, settings, roms, monkeypatch):  # noqa: F811
    deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"), newest=1000)
    deck["st"]["games"][GAME] = {"data": gz("plus récente"), "profile": None, "newest": 5000, "size": 12}
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    assert saves_sync.archive_refusal(settings, KEY, auto=False) == "copie plus récente sur steamdeck : l'envoyer au manager d'abord"
    [result] = saves_sync.archive(settings, [KEY], "manuel")["results"]
    assert not result["ok"] and GAME in deck["st"]["games"] and not saves_archive.is_archived(settings, KEY)


def test_archive_refused_when_the_library_is_unreadable(agents, settings, roms, monkeypatch):  # noqa: F811
    _deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    (roms / "win").rmdir()                                   # partage démonté : dossier vide
    assert saves_sync.archive_refusal(settings, KEY, auto=False) == "bibliothèque illisible (partage démonté ?)"
    assert saves_sync.archive_refusal(settings, KEY, auto=True) == "bibliothèque illisible (partage démonté ?)"


def test_catch_up_keeps_a_client_that_played_since(agents, settings, roms, monkeypatch):  # noqa: F811
    from app.services import archive_watch

    deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    deck["st"]["busy"].add(GAME)                              # suppression reportée
    saves_sync.archive(settings, [KEY], "manuel")
    assert saves_archive.archived_games(settings)[0]["pending"] == [deck_id]
    deck["st"]["busy"].clear()
    deck["st"]["games"][GAME] = {"data": gz("partie continuée"), "profile": None, "newest": 9000, "size": 16}
    archive_watch._catch_up(settings, deck_id, [])
    assert GAME in deck["st"]["games"]                        # sa progression n'est pas effacée
    assert saves_archive.archived_games(settings)[0]["pending"] == [deck_id]


def test_catch_up_erases_an_unchanged_client(agents, settings, roms, monkeypatch):  # noqa: F811
    from app.services import archive_watch

    deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    deck["st"]["busy"].add(GAME)
    saves_sync.archive(settings, [KEY], "manuel")
    deck["st"]["busy"].clear()
    archive_watch._catch_up(settings, deck_id, [])
    assert GAME not in deck["st"]["games"] and saves_archive.archived_games(settings)[0]["pending"] == []


def test_archive_excludes_the_background_sync(agents, settings, roms, monkeypatch):  # noqa: F811
    _deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    held = []
    real = saves_archive.store_archive

    def store(settings, game, origin):
        held.append((saves_sync.BEHIND_LOCK.locked(), saves_store.STORE_LOCK.locked()))
        return real(settings, game, origin)

    monkeypatch.setattr(saves_archive, "store_archive", store)
    saves_sync.archive(settings, [KEY], "manuel")
    assert held == [(True, False)]
    assert not saves_sync.BEHIND_LOCK.locked()


def test_put_checks_archived_under_the_store_lock(mapi, monkeypatch):  # noqa: F811
    client, _settings, headers_a, _ = mapi
    seen = []
    real = saves_archive.is_archived
    monkeypatch.setattr(saves_archive, "is_archived", lambda s, g: seen.append(saves_store.STORE_LOCK.locked()) or real(s, g))
    put_tar(client, headers_a, gz("v"), game=GAME)
    assert seen and all(seen)


def test_status_tells_whether_the_game_has_an_image(agents, settings, roms):  # noqa: F811
    deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    put_version(settings, "crazytaxi3", gz("ct"))
    (roms / "win" / "Crazy Taxi 3.wsquashfs").write_bytes(b"img")
    image = {g["game"]: g["image"] for g in saves_status.status(settings)["games"]}
    assert image == {KEY: False, "crazytaxi3": True}


# ------------------------------------------------------------------ courses réelles (deux fils à la fois)

def test_background_sync_skips_while_a_game_is_archived(agents, settings, roms, monkeypatch):  # noqa: F811
    import threading

    _deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    inside, release = threading.Event(), threading.Event()
    real = saves_sync._archive_delete

    def slow_delete(settings, game, machine_id):
        inside.set()
        release.wait(10)
        return real(settings, game, machine_id)

    monkeypatch.setattr(saves_sync, "_archive_delete", slow_delete)
    worker = threading.Thread(target=saves_sync.archive, args=(settings, [KEY], "manuel"))
    worker.start()
    assert inside.wait(10)
    results = []
    sync = threading.Thread(target=lambda: results.append(saves_sync.sync_auto(settings)))
    sync.start()
    sync.join(0.3)
    assert sync.is_alive() and results == []                  # il attend la fin de l'archivage
    release.set()
    worker.join(10)
    sync.join(10)
    assert results == [[]]                                    # jeu archivé : rien n'est remonté
    assert saves_archive.is_archived(settings, KEY) and saves_store.reserve_games(settings) == []


def test_client_upload_during_the_copy_waits_then_is_ignored(mapi, monkeypatch):  # noqa: F811
    import threading

    client, settings, headers_a, _ = mapi
    put_version(settings, KEY, gz("v1"))
    copying, release = threading.Event(), threading.Event()
    real_copy = saves_archive.shutil.copyfile

    def slow_copy(src, dst):
        copying.set()
        release.wait(10)
        return real_copy(src, dst)

    monkeypatch.setattr(saves_archive.shutil, "copyfile", slow_copy)
    archiver = threading.Thread(target=saves_archive.store_archive, args=(settings, KEY, "manuel"))
    archiver.start()
    assert copying.wait(10)
    replies = []
    uploader = threading.Thread(target=lambda: replies.append(put_tar(client, headers_a, gz("v2"), game=GAME)))
    uploader.start()
    uploader.join(0.5)
    assert uploader.is_alive()                                 # l'envoi attend la fin de la copie
    release.set()
    archiver.join(10)
    uploader.join(10)
    assert replies[0].json()["same"] is True                   # puis il est ignoré : jeu archivé
    archive = saves_archive.archive_root(settings) / KEY / saves_archive.ARCHIVE
    assert archive.read_bytes() == gz("v1")
    assert (saves_store.reserve_dir(settings, KEY) / saves_store.CURRENT).read_bytes() == gz("v1")


def test_offline_client_that_never_had_the_game_is_left_out(agents, settings, roms, monkeypatch):  # noqa: F811
    # Le Deck n'a que quelques jeux : hors ligne et jamais synchronisé pour ce jeu, rien à lui demander
    _deck, deck_id = deck_with_game(agents, settings)
    put_version(settings, KEY, gz("v1"))
    set_saves_machine_field(settings, deck_id, "url", "https://127.0.0.1:9")    # éteint
    installed(monkeypatch, [(deck_id, "steamdeck", False, [])])
    results = saves_sync.archive(settings, [KEY], "manuel")["results"]
    assert saves_archive.is_archived(settings, KEY)
    assert saves_archive.archived_games(settings)[0]["pending"] == []
    assert [r for r in results if r["machine_id"] == deck_id] == []


def test_catch_up_finds_an_old_agent_name_of_a_prefixed_archived_game(agents, settings, roms, monkeypatch):  # noqa: F811
    # Jeu d'arcade archivé sous sa clé préfixée ; le Deck (agent 16) revient avec son ancien dossier
    # « Blade Strangers » : il est reconnu par le nom d'affichage de l'archive et effacé sous ce nom
    prefixed, old = "segaallsbladestrangers", "Blade Strangers"
    deck = agents("steamdeck", games={old: (DECK, None, 5)}, version="16")
    associate(settings, deck)
    deck_id = machine_ids(settings)["steamdeck"]
    put_version(settings, prefixed, gz("v1"))
    meta = saves_store.reserve_meta(settings, prefixed) | {"name": old}
    (saves_store.reserve_dir(settings, prefixed) / saves_store.META).write_text(json.dumps(meta), encoding="utf-8")
    saves_archive.store_archive(settings, prefixed, "manuel")
    saves_archive.set_pending(settings, prefixed, [deck_id])
    saves_archive.drop_reserve(settings, prefixed)
    installed(monkeypatch, [(deck_id, "steamdeck", True, [])])
    from app.services import archive_watch, saves_keys

    _, listing = saves_keys.client_view(settings, saves_sync.open_machine(settings, deck_id))
    assert listing[prefixed]["client"] == old
    archive_watch._catch_up(settings, deck_id, [])
    assert old not in deck["st"]["games"]
    assert [e["game"] for e in deck["st"]["log"] if e["method"] == "DELETE"] == [old]
    assert saves_archive.archived_games(settings)[0]["pending"] == []
