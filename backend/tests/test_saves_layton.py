"""Cas Professor Layton (20/12/2026) : la copie d'un premier lancement (seulement le journal EOS, plus
récent) ne doit jamais remplacer une vraie partie, ni par l'envoi d'un client (machine_api.saves_put),
ni par la synchro automatique (saves_sync.sync_auto). La règle de la taille de la partie (sans
journaux ni caches) départage les copies sans base commune ; jamais la date seule."""

from __future__ import annotations

import json
import threading

import pytest

from app.services import saves_store, saves_sync
from tests.save_tars import LAYTON_LOG, LAYTON_SAVE, only_log, real_game, save_tar
from tests.test_machine_api import GAME, fp, mapi, put_tar  # noqa: F401
from tests.test_saves import agents, associate, machine_ids, make_settings  # noqa: F401

DECEMBER_11 = 1796950000        # partie de SteamBox


def _join_background_syncs() -> None:
    """Attend les passages de synchro auto lancés en arrière-plan après un envoi (machine_api) : l'un
    d'eux, encore en cours, tiendrait BEHIND_LOCK et ferait sauter le passage du test suivant."""
    for thread in threading.enumerate():
        if thread.name == "synchro-auto":
            thread.join(60)


@pytest.fixture(autouse=True)
def no_background_sync():
    _join_background_syncs()
    yield
    _join_background_syncs()
DECEMBER_20 = 1797803040        # premier lancement sur le Deck


def newest(headers: dict, value: int) -> dict:
    return {**headers, "X-Wsq-Newest": str(value)}


# ------------------------------------------------------------------ envoi d'un client

def test_a_first_launch_copy_never_replaces_a_real_game(mapi):  # noqa: F811
    client, settings, steambox, deck = mapi
    game = real_game(DECEMBER_11)
    assert put_tar(client, newest(steambox, DECEMBER_11), game).status_code == 200
    reply = put_tar(client, newest(deck, DECEMBER_20), only_log(DECEMBER_20)).json()
    assert reply.get("behind") is True and not reply.get("archived")
    meta = saves_store.reserve_meta(settings, GAME)
    assert meta["fingerprint"] == fp(game)                       # la partie reste la version du manager
    assert saves_store.machine_state(settings, GAME, "aaaa0001") == fp(game)
    assert saves_store.archives(settings, GAME) == []


def test_the_real_game_wins_over_a_first_launch_copy_already_kept(mapi):  # noqa: F811
    """Ordre inverse : le manager a la copie sans partie, la vraie partie arrive (plus ancienne)."""
    client, settings, steambox, deck = mapi
    assert put_tar(client, newest(deck, DECEMBER_20), save_tar({
        LAYTON_LOG: (b"x" * 7040, DECEMBER_20),
        "_profil_/AppData/Local/L5LT_UE/Saved/Config/Windows/GameUserSettings.ini": (b"[s]", DECEMBER_20)})).status_code == 200
    game = real_game(DECEMBER_11)
    reply = put_tar(client, newest(steambox, DECEMBER_11), game).json()
    assert reply["archived"]                                     # la vraie partie remplace la copie
    assert saves_store.reserve_meta(settings, GAME)["fingerprint"] == fp(game)


def test_a_copy_without_game_is_not_kept_when_the_manager_has_nothing(mapi):  # noqa: F811
    client, settings, _, deck = mapi
    reply = put_tar(client, newest(deck, DECEMBER_20), only_log(DECEMBER_20)).json()
    assert reply.get("same") is True
    assert saves_store.reserve_games(settings) == []


def test_copies_without_game_are_identical(mapi):  # noqa: F811
    """Ton point : deux lancements qui n'écrivent que le journal ne font pas de nouvelle version."""
    client, settings, _, deck = mapi
    first = save_tar({LAYTON_LOG: (b"run 1", DECEMBER_20),
                      "_profil_/AppData/Local/L5LT_UE/Saved/Config/Windows/GameUserSettings.ini": (b"[s]", 10)})
    second = save_tar({LAYTON_LOG: (b"run 2, autre texte", DECEMBER_20 + 300),
                       "_profil_/AppData/Local/L5LT_UE/Saved/Config/Windows/GameUserSettings.ini": (b"[s]", 10)})
    assert put_tar(client, deck, first).status_code == 200
    reply = put_tar(client, deck, second).json()
    assert reply.get("same") is True and saves_store.archives(settings, GAME) == []


def test_without_newest_header_the_reception_time_is_never_used(mapi):  # noqa: F811
    client, settings, steambox, deck = mapi
    game = real_game(DECEMBER_11)
    put_tar(client, newest(steambox, DECEMBER_11), game)
    # Même taille de partie, sans date annoncée : la partie mesurée (plus ancienne) ne gagne pas
    other = save_tar({LAYTON_SAVE: (b"T" * 29635, DECEMBER_11 - 100)})
    reply = put_tar(client, deck, other).json()
    assert reply.get("behind") is True
    assert saves_store.reserve_meta(settings, GAME)["fingerprint"] == fp(game)


def test_a_known_base_copy_that_lost_its_game_is_a_conflict(mapi):  # noqa: F811
    client, settings, steambox, _ = mapi
    game = real_game(DECEMBER_11)
    put_tar(client, newest(steambox, DECEMBER_11), game)        # base de SteamBox : la partie
    reply = put_tar(client, newest(steambox, DECEMBER_20), only_log(DECEMBER_20)).json()
    assert reply.get("conflict") is True
    assert saves_store.reserve_meta(settings, GAME)["fingerprint"] == fp(game)


def test_measure_is_kept_in_the_version_json(mapi):  # noqa: F811
    client, settings, steambox, _ = mapi
    put_tar(client, newest(steambox, DECEMBER_11), real_game(DECEMBER_11, size=1234))
    kept = saves_store.reserve_meta(settings, GAME)["game"]
    assert kept["size"] == 1234 and kept["newest"] == DECEMBER_11 and kept["files"] == 1


# ------------------------------------------------------------------ synchro automatique

def _layton_machines(agents, tmp_path, deck_version="16"):  # noqa: F811
    settings = make_settings(tmp_path)
    game = real_game(DECEMBER_11)
    box = agents("steambox", games={"layton": (game, "steamuser", DECEMBER_11)}, auto=True)
    deck = agents("steamdeck", games={"layton": (only_log(DECEMBER_20), "deck", DECEMBER_20)}, auto=True,
                  version=deck_version)
    associate(settings, box)
    associate(settings, deck)
    ids = machine_ids(settings)
    saves_sync.sync_auto(settings, ["layton"], exclude={ids["steamdeck"]})     # SteamBox seul : la partie remonte
    assert saves_store.current_fingerprint(settings, "layton")
    box["st"]["states"] = {"layton": saves_store.current_fingerprint(settings, "layton")}
    return settings, box, deck, ids


def test_sync_auto_never_pushes_a_first_launch_copy_to_the_real_game(agents, tmp_path):  # noqa: F811
    settings, box, deck, ids = _layton_machines(agents, tmp_path)
    kept = saves_store.current_fingerprint(settings, "layton")
    results = saves_sync.sync_auto(settings, ["layton"])
    assert not [r for r in results if r["action"] == "remontée"]
    assert saves_store.current_fingerprint(settings, "layton") == kept
    assert not [e for e in box["st"]["log"] if e["method"] == "PUT" and e["path"] == "/v1/saves/tar"]
    # Le Deck, sans partie, reçoit la partie de SteamBox
    assert [r["action"] for r in results if r["machine_id"] == ids["steamdeck"]] == ["poussée"]
    assert [e for e in deck["st"]["log"] if e["method"] == "PUT" and e["path"] == "/v1/saves/tar"]


def test_sync_auto_uses_the_agent_measure_without_downloading(agents, tmp_path):  # noqa: F811
    settings, _, deck, ids = _layton_machines(agents, tmp_path, deck_version="21")
    results = saves_sync.sync_auto(settings, ["layton"])
    assert [r["action"] for r in results if r["machine_id"] == ids["steamdeck"]] == ["poussée"]
    assert not [e for e in deck["st"]["log"] if e["method"] == "GET" and e["path"] == "/v1/saves/tar"]


def test_sync_auto_measures_a_client_copy_only_once(agents, tmp_path):  # noqa: F811
    """Copie sans partie, manager vide : rien à garder, et pas de nouveau téléchargement à chaque passage."""
    settings = make_settings(tmp_path)
    deck = agents("steamdeck", games={"layton": (only_log(DECEMBER_20), "deck", DECEMBER_20)}, auto=True)
    associate(settings, deck)
    for _ in range(3):
        assert saves_sync.sync_auto(settings, ["layton"]) == []
    assert saves_store.reserve_games(settings) == []
    gets = [e for e in deck["st"]["log"] if e["method"] == "GET" and e["path"] == "/v1/saves/tar"]
    assert len(gets) == 1


# ------------------------------------------------------------------ historique (TASK-039)

def _sources(settings) -> list[str]:
    return [v["source"] for v in saves_store.archive_versions(settings, GAME)]


def test_history_keeps_the_last_version_of_each_machine(mapi):  # noqa: F811
    """4 envois d'une machine B après un envoi de A : la version de A est toujours là."""
    client, settings, steambox, deck = mapi
    put_tar(client, steambox, real_game(DECEMBER_11, size=1000))
    for n in range(4):                                       # chaque envoi de B est plus lourd : il gagne
        assert put_tar(client, deck, real_game(DECEMBER_20 + n, size=2000 + n * 1000)).status_code == 200
    assert "steambox" in _sources(settings)
    assert len(saves_store.archives(settings, GAME)) == 4    # 3 plus récentes + celle de A


def test_history_keeps_the_last_version_with_a_game(mapi):  # noqa: F811
    """Des versions sans partie ne font pas sortir la dernière version qui en a une (prune)."""
    _, settings, _, _ = mapi
    d = saves_store.reserve_dir(settings, GAME)
    d.mkdir(parents=True)

    def put(data: bytes, source: str) -> None:
        part = d / "p.part"
        part.write_bytes(data)
        saves_store.store(settings, GAME, part, fingerprint=fp(data), newest=1, size=len(data),
                          profile=None, source=source)

    put(real_game(DECEMBER_11), "steambox")                 # la partie
    put(only_log(1, b"a"), "steambox")                       # puis des copies sans partie, même machine
    for n in range(4):
        put(only_log(2 + n, bytes([65 + n]) * 10), "steambox")
    names = saves_store.archives(settings, GAME)
    kept = [(d / f"{n}.tar.gz").read_bytes() for n in names]
    assert real_game(DECEMBER_11) in kept and len(names) == 4


def test_a_behind_copy_is_kept_in_the_history_before_the_push(mapi):  # noqa: F811
    """Le manager pousse sa version vers un client dont il n'a pas la copie : elle est gardée d'abord."""
    client, settings, steambox, deck = mapi
    put_tar(client, steambox, real_game(DECEMBER_11, size=29635))
    small = save_tar({LAYTON_SAVE: (b"partie du Deck hors ligne", DECEMBER_20)})
    assert put_tar(client, deck, small).json().get("behind") is True
    versions = saves_store.archive_versions(settings, GAME)
    assert [v["source"] for v in versions] == ["aibox"]
    assert (saves_store.reserve_dir(settings, GAME) / f"{versions[0]['name']}.tar.gz").read_bytes() == small
    # Le même envoi ne fait pas de doublon
    put_tar(client, deck, small)
    assert len(saves_store.archive_versions(settings, GAME)) == 1


def test_sync_auto_keeps_the_client_copy_before_pushing_over_it(agents, tmp_path):  # noqa: F811
    settings = make_settings(tmp_path)
    box = agents("steambox", games={"layton": (real_game(DECEMBER_11), "steamuser", DECEMBER_11)}, auto=True)
    small = save_tar({LAYTON_SAVE: (b"petite partie", DECEMBER_20)})
    deck = agents("steamdeck", games={"layton": (small, "deck", DECEMBER_20)}, auto=True, version="21")
    associate(settings, box)
    associate(settings, deck)
    ids = machine_ids(settings)
    saves_sync.sync_auto(settings, ["layton"], exclude={ids["steamdeck"]})
    results = saves_sync.sync_auto(settings, ["layton"])
    assert [r["action"] for r in results if r["machine_id"] == ids["steamdeck"]] == ["poussée"]
    versions = saves_store.archive_versions(settings, "layton")
    assert [v["source"] for v in versions] == ["steamdeck"]
    d = saves_store.reserve_dir(settings, "layton")
    assert (d / f"{versions[0]['name']}.tar.gz").read_bytes() == small


def test_a_manual_push_keeps_the_client_copy_first(agents, tmp_path):  # noqa: F811
    """« Envoyer » à la main remplace aussi la copie du client : elle est gardée d'abord."""
    settings = make_settings(tmp_path)
    mine = save_tar({LAYTON_SAVE: (b"ma partie", DECEMBER_20)})
    deck = agents("steamdeck", games={"layton": (mine, "deck", DECEMBER_20)})
    associate(settings, deck)
    d = saves_store.reserve_dir(settings, "layton")
    d.mkdir(parents=True)
    (d / "p.part").write_bytes(real_game(DECEMBER_11))
    saves_store.store(settings, "layton", d / "p.part", fingerprint="f" * 64, newest=1, size=1,
                      profile=None, source="steambox")
    deck_id = machine_ids(settings)["steamdeck"]
    [result] = saves_sync.push(settings, [deck_id], ["layton"])["results"]
    assert result["ok"], result
    [kept] = saves_store.archive_versions(settings, "layton")
    assert kept["source"] == "steamdeck" and (d / f"{kept['name']}.tar.gz").read_bytes() == mine


# ------------------------------------------------------------------ robustesse

def _legacy_version(settings, game: str, data: bytes, source: str = "steambox", newest: int = DECEMBER_11) -> str:
    """Version courante écrite comme par l'ancien code : meta.json sans mesure de la partie."""
    d = saves_store.reserve_dir(settings, game)
    d.mkdir(parents=True, exist_ok=True)
    (d / "p.part").write_bytes(data)
    saves_store.store(settings, game, d / "p.part", fingerprint=fp(data), newest=newest, size=len(data),
                      profile=None, source=source)
    meta = saves_store.reserve_meta(settings, game)
    del meta[saves_store.GAME]
    (d / saves_store.META).write_text(json.dumps(meta), encoding="utf-8")
    return fp(data)


def test_an_existing_reserve_without_measure_is_measured_on_first_decision(mapi):  # noqa: F811
    """Réserve d'avant la correction (production) : la partie est mesurée à la première décision et
    gardée, et la copie sans partie du Deck ne gagne pas."""
    client, settings, _, deck = mapi
    game = real_game(DECEMBER_11)
    _legacy_version(settings, GAME, game)
    assert saves_store.GAME not in saves_store.reserve_meta(settings, GAME)
    reply = put_tar(client, newest(deck, DECEMBER_20), only_log(DECEMBER_20)).json()
    assert reply.get("behind") is True
    kept = saves_store.reserve_meta(settings, GAME)
    assert kept["fingerprint"] == fp(game) and kept[saves_store.GAME]["size"] == 29635


def test_rotation_measures_old_dated_versions_once(mapi):  # noqa: F811
    """Versions datées de l'ancien code (sans mesure) : la rotation les mesure, garde la dernière
    vraie partie et note la mesure dans leur .json."""
    _, settings, _, _ = mapi
    d = saves_store.reserve_dir(settings, GAME)
    game = real_game(DECEMBER_11)
    _legacy_version(settings, GAME, game)
    for n in range(4):                                       # 4 copies sans partie, ancien code
        _legacy_version(settings, GAME, only_log(n + 1, bytes([66 + n]) * 20))
    names = saves_store.archives(settings, GAME)
    assert game in [(d / f"{n}.tar.gz").read_bytes() for n in names]
    assert all(saves_store.GAME in json.loads((d / f"{n}.json").read_text()) for n in names)


def test_history_does_not_keep_the_same_game_twice(mapi):  # noqa: F811
    """Même partie, autre empreinte (dates ou journal différents) : une seule copie gardée."""
    _, settings, _, _ = mapi
    d = saves_store.reserve_dir(settings, GAME)
    d.mkdir(parents=True)
    first = save_tar({LAYTON_SAVE: (b"partie", 10), LAYTON_LOG: (b"run 1", 10)})
    second = save_tar({LAYTON_SAVE: (b"partie", 10), LAYTON_LOG: (b"run 2", 20)})
    for data in (first, second):
        (d / "p.part").write_bytes(data)
        with saves_store.STORE_LOCK:
            saves_store.store_history(settings, GAME, d / "p.part", fingerprint=fp(data), newest=1, size=1,
                                      source="steamdeck")
    assert len(saves_store.archives(settings, GAME)) == 1
    assert not (d / "p.part").exists()


def test_sync_auto_replaces_nothing_while_the_game_runs(agents, tmp_path):  # noqa: F811
    """Jeu lancé sur le client pendant la mesure : rien n'est remonté ni poussé, retenté plus tard."""
    settings, _box, deck, ids = _layton_machines(agents, tmp_path)
    kept = saves_store.current_fingerprint(settings, "layton")
    deck["st"]["busy"].add("layton")
    results = saves_sync.sync_auto(settings, ["layton"])
    assert [r["action"] for r in results if r["machine_id"] == ids["steamdeck"]] == ["jeu en cours"]
    assert saves_store.current_fingerprint(settings, "layton") == kept
    assert not [e for e in deck["st"]["log"] if e["method"] == "PUT" and e["path"] == "/v1/saves/tar"]


def test_no_push_when_the_client_copy_cannot_be_kept(agents, tmp_path, monkeypatch):  # noqa: F811
    """La copie du client n'a pas pu être gardée dans l'historique : la poussée n'a pas lieu."""
    settings = make_settings(tmp_path)
    mine = save_tar({LAYTON_SAVE: (b"partie hors ligne", DECEMBER_20)})
    deck = agents("steamdeck", games={"layton": (mine, "deck", DECEMBER_20)}, auto=True, version="21")
    associate(settings, deck)
    _legacy_version(settings, "layton", real_game(DECEMBER_11))

    def full_disk(*args, **kwargs):
        raise OSError("disque plein")

    monkeypatch.setattr(saves_sync, "store_history", full_disk)
    results = saves_sync.sync_auto(settings, ["layton"])
    assert [(r["action"], r["ok"]) for r in results] == [("échec", False)]
    assert "rien remplacé" in results[0]["message"]
    assert deck["st"]["games"]["layton"]["data"] == mine


def test_no_push_when_the_client_copy_cannot_be_read(agents, tmp_path, monkeypatch):  # noqa: F811
    settings = make_settings(tmp_path)
    mine = save_tar({LAYTON_SAVE: (b"partie hors ligne", DECEMBER_20)})
    deck = agents("steamdeck", games={"layton": (mine, "deck", DECEMBER_20)}, auto=True, version="21")
    associate(settings, deck)
    _legacy_version(settings, "layton", real_game(DECEMBER_11))

    def broken(*args, **kwargs):
        raise saves_sync.ManagerError("réponse illisible")

    monkeypatch.setattr(saves_sync, "download", broken)
    results = saves_sync.sync_auto(settings, ["layton"])
    assert [(r["action"], r["ok"]) for r in results] == [("échec", False)]
    assert deck["st"]["games"]["layton"]["data"] == mine


def test_an_offline_client_back_with_a_heavier_game_comes_up(agents, tmp_path):  # noqa: F811
    """Deck resté hors ligne qui revient avec une partie nettement plus avancée (plus lourde) : elle
    devient la version du manager ; l'ancienne reste dans l'historique."""
    settings = make_settings(tmp_path)
    heavy = real_game(DECEMBER_20, size=90000)
    deck = agents("steamdeck", games={"layton": (heavy, "deck", DECEMBER_20)}, auto=True)
    associate(settings, deck)
    before = _legacy_version(settings, "layton", real_game(DECEMBER_11))
    results = saves_sync.sync_auto(settings, ["layton"])
    assert [r["action"] for r in results] == ["remontée"]
    assert saves_store.current_fingerprint(settings, "layton") != before
    [old] = saves_store.archive_versions(settings, "layton")
    assert old["source"] == "steambox"


def test_the_manager_list_gives_the_game_measure(mapi):  # noqa: F811
    client, _, steambox, deck = mapi
    put_tar(client, newest(steambox, DECEMBER_11), real_game(DECEMBER_11, size=500))
    [entry] = client.get("/v1/saves/list", headers=deck).json()["games"]
    assert (entry["game_size"], entry["game_newest"]) == (500, DECEMBER_11) and entry["game_content"]


def test_measure_edge_cases(tmp_path):
    from app.services import saves_measure

    assert not saves_measure.is_noise("") and not saves_measure.is_noise("./")
    assert saves_measure.Measure.from_json({"rule": saves_measure.RULE, "size": "x"}) is None
    assert saves_measure.Measure.from_json({"rule": saves_measure.RULE - 1, "size": 1}) is None
    archive = tmp_path / "a.tar.gz"
    archive.write_bytes(save_tar({"./_profil_/Documents/s.sav": (b"abc", 7)}))
    got = saves_measure.measure_archive(archive)
    assert got is not None and (got.size, got.newest, got.files) == (3, 7, 1)
    import io
    import tarfile

    raw = io.BytesIO()                                       # dossiers et liens : ignorés
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        folder = tarfile.TarInfo("_profil_/Documents")
        folder.type = tarfile.DIRTYPE
        tar.addfile(folder)
        link = tarfile.TarInfo("_profil_/Documents/lien")
        link.type, link.linkname = tarfile.SYMTYPE, "ailleurs"
        tar.addfile(link)
    archive.write_bytes(raw.getvalue())
    empty = saves_measure.measure_archive(archive)
    assert empty is not None and (empty.size, empty.files, empty.content) == (0, 0, "")
    archive.write_bytes(b"\x1f\x8b pas une archive")
    assert saves_measure.measure_archive(archive) is None


def test_sync_auto_replaces_nothing_when_the_copy_cannot_be_measured(agents, tmp_path, monkeypatch):  # noqa: F811
    settings, _box, deck, ids = _layton_machines(agents, tmp_path)
    kept = saves_store.current_fingerprint(settings, "layton")

    def broken(*args, **kwargs):
        raise saves_sync.ManagerError("réponse illisible")

    monkeypatch.setattr(saves_sync, "download", broken)
    results = saves_sync.sync_auto(settings, ["layton"])
    assert [(r["action"], r["ok"]) for r in results if r["machine_id"] == ids["steamdeck"]] == [("échec", False)]
    assert saves_store.current_fingerprint(settings, "layton") == kept
    assert not [e for e in deck["st"]["log"] if e["method"] == "PUT" and e["path"] == "/v1/saves/tar"]


def test_a_conflict_that_cannot_be_stored_replaces_nothing(agents, tmp_path, monkeypatch):  # noqa: F811
    settings = make_settings(tmp_path)
    mine = save_tar({LAYTON_SAVE: (b"ma partie", DECEMBER_20)})
    deck = agents("steamdeck", games={"layton": (mine, "deck", DECEMBER_20)}, auto=True)
    associate(settings, deck)
    current = _legacy_version(settings, "layton", save_tar({LAYTON_SAVE: (b"autre partie", DECEMBER_11)}))
    saves_store.record_state(settings, "layton", machine_ids(settings)["steamdeck"], "zz")   # les deux ont changé

    def full_disk(*args, **kwargs):
        raise OSError("disque plein")

    monkeypatch.setattr(saves_sync, "store_conflict", full_disk)
    results = saves_sync.sync_auto(settings, ["layton"])
    assert [(r["action"], r["ok"]) for r in results] == [("échec", False)]
    assert saves_store.current_fingerprint(settings, "layton") == current
    assert deck["st"]["games"]["layton"]["data"] == mine


def test_catch_up_keeps_a_copy_it_cannot_check(agents, tmp_path, monkeypatch):  # noqa: F811
    """Rattrapage d'un archivage : copie du client non mesurable (agent ancien, téléchargement en
    échec) : elle n'est pas effacée."""
    from app.services import install, saves_archive

    settings = make_settings(tmp_path)
    deck = agents("steamdeck", games={"layton": (save_tar({LAYTON_SAVE: (b"x", 5)}), "deck", 5)})
    associate(settings, deck)
    deck_id = machine_ids(settings)["steamdeck"]
    _legacy_version(settings, "layton", real_game(DECEMBER_11))
    saves_archive.store_archive(settings, "layton", "manuel")
    monkeypatch.setattr(install, "status", lambda settings, refresh=False: {"machines": []})

    def broken(*args, **kwargs):
        raise saves_sync.ManagerError("réponse illisible")

    monkeypatch.setattr(saves_sync, "download", broken)
    reason = saves_sync.catch_up_refusal(settings, "layton", deck_id)
    assert reason.startswith("copie non vérifiée")
