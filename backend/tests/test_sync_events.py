"""Synchro par événements (services/sync_events.py) : qui est contacté, quand, et rien d'autre."""

from __future__ import annotations

import threading

import pytest

from app import background, deps
from app.services import activity, archive_watch, machine_api, saves_store, saves_sync, sync_events
from app.services.clients import ManagerError
from tests.test_machine_api import mapi  # noqa: F401
from tests.test_saves import (  # noqa: F401
    MANAGER_URL,
    agents,
    associate,
    fp_of,
    gz,
    machine_ids,
    make_settings,
    store_manager_version,
)

EXIT = {"event": "exit", "game": "Jeu", "at": 1000}


@pytest.fixture
def two(agents, tmp_path):  # noqa: F811
    """Deux clients en synchro auto, à jour de la version v1 du jeu."""
    settings = make_settings(tmp_path, mode="connecte", machine_url=MANAGER_URL)
    clients = [agents(name, games={"Jeu": (gz("v1"), None, 100)}, auto=True, version="23")
               for name in ("deck", "steambox")]
    store_manager_version(settings, "jeu", gz("v1"))
    for c in clients:
        associate(settings, c)
    ids = machine_ids(settings)
    for name in ("deck", "steambox"):
        saves_store.record_state(settings, "jeu", ids[name], fp_of(gz("v1")))
    for c in clients:
        c["st"]["log"].clear()
    return settings, *clients, ids


def data_of(client) -> bytes:
    return client["st"]["games"]["Jeu"]["data"]


def test_catch_up_contacts_only_this_client(two):
    settings, deck, steambox, ids = two
    store_manager_version(settings, "jeu", gz("v2"))
    sync_events.catch_up(settings, ids["deck"])
    assert data_of(deck) == gz("v2")
    assert steambox["st"]["log"] == [] and data_of(steambox) == gz("v1")


def test_a_game_brought_back_reaches_the_other_clients(two):
    settings, deck, steambox, ids = two
    deck["st"]["games"]["Jeu"] = {**deck["st"]["games"]["Jeu"], "data": gz("v1 puis plus loin"), "newest": 500}
    sync_events.catch_up(settings, ids["deck"])
    assert data_of(steambox) == gz("v1 puis plus loin")


def test_catch_up_does_nothing_when_disabled_but_keeps_the_addresses_current(two):
    settings, deck, _steambox, ids = two
    settings.auto_push = False
    deck["st"]["manager_ui"] = deck["st"]["manager_public"] = ""
    settings.public_url = "https://manager.example:8791"
    store_manager_version(settings, "jeu", gz("v2"))
    sync_events.catch_up(settings, ids["deck"])
    assert data_of(deck) == gz("v1") and deck["st"]["manager_public"] == settings.public_url


def test_catch_up_ignores_unknown_and_absent_clients(two, monkeypatch):
    settings, deck, _steambox, ids = two
    sync_events.catch_up(settings, "inconnu")
    settings.mode = "autonome"
    sync_events.catch_up(settings, ids["deck"])
    assert deck["st"]["log"] == []
    settings.mode = "connecte"
    lost = []
    monkeypatch.setattr(archive_watch, "client_lost", lost.append)

    def down(*a, **kw):
        raise ManagerError("injoignable")

    monkeypatch.setattr(sync_events, "open_machine", down)
    monkeypatch.setattr(saves_sync, "sync_auto", lambda *a, **kw: pytest.fail("synchro d'un client absent"))
    sync_events.catch_up(settings, ids["deck"])
    assert lost == [ids["deck"]]


def test_a_returning_client_gets_its_postponed_actions(two, monkeypatch):
    """Connu comme joignable, il s'annonce : ses actions reportées sont rejouées quand même."""
    settings, _deck, _steambox, ids = two
    order = []
    monkeypatch.setattr(archive_watch, "client_lost", lambda i: order.append(("lost", i)))
    monkeypatch.setattr(archive_watch, "client_seen", lambda s, i: order.append(("seen", i)))
    sync_events.catch_up(settings, ids["deck"])
    assert order[:2] == [("lost", ids["deck"]), ("seen", ids["deck"])]


def test_a_busy_game_is_tried_once_more(two, monkeypatch):
    settings, _deck, _steambox, ids = two
    timers = []

    class Timer:
        daemon = False

        def __init__(self, delay, fn, args):
            timers.append((delay, fn, args))

        def start(self):
            pass

    monkeypatch.setattr(sync_events.threading, "Timer", Timer)
    busy = [{"game": "jeu", "ok": False, "busy": True, "action": "jeu en cours"}]
    monkeypatch.setattr(saves_sync, "sync_auto", lambda *a, **kw: busy)
    sync_events.catch_up(settings, ids["deck"])
    [(delay, fn, args)] = timers
    assert delay == sync_events.BUSY_RETRY
    fn(*args)
    assert len(timers) == 1                                 # toujours occupé : on n'insiste pas


def test_requests_made_during_a_pass_are_joined_not_lost(tmp_path, monkeypatch):
    settings = make_settings(tmp_path, mode="connecte")
    inside, release, calls = threading.Event(), threading.Event(), []

    def sync_auto(_settings, games, exclude, only=""):
        calls.append((games, exclude, only))
        inside.set()
        release.wait(10)
        return []

    monkeypatch.setattr(saves_sync, "sync_auto", sync_auto)
    threads = [threading.Thread(target=sync_events.request, args=(settings, [g], {"a"})) for g in "xyz"]
    threads[0].start()
    assert inside.wait(5)
    for t in threads[1:]:
        t.start()
    while len(sync_events._pending.get((frozenset({"a"}), ""), ())) < 2:
        pass
    release.set()
    for t in threads:
        t.join(10)
    assert calls == [(["x"], {"a"}, ""), (["y", "z"], {"a"}, "")]


def test_events_route_wakes_the_right_client(mapi, monkeypatch):  # noqa: F811
    client, _settings, headers_a, _ = mapi
    calls = []
    monkeypatch.setattr(machine_api, "_background", lambda fn, *args, **kw: calls.append((fn, args[1:])))
    for body, expected in (({"event": "start", "game": "Jeu"}, []),
                           (EXIT, [(sync_events.catch_up, ("aaaa0001",))]),
                           ({"event": "online", "at": 5}, [(sync_events.catch_up, ("aaaa0001",))])):
        calls.clear()
        assert client.post("/v1/events", headers=headers_a, json=body).status_code == 200
        assert calls == expected, body
    assert client.post("/v1/events", headers=headers_a, json={"event": "exit"}).status_code == 400    # jeu exigé


def test_info_gives_the_two_addresses(mapi):  # noqa: F811
    client, settings, headers_a, _ = mapi
    settings.machine_url, settings.public_url = MANAGER_URL, "https://manager.example:8791"
    info = client.get("/v1/info", headers=headers_a).json()
    assert (info["url"], info["public"]) == (MANAGER_URL, "https://manager.example:8791")


def test_startup_catches_every_client_up_once(two, monkeypatch):
    settings, deck, steambox, _ids = two
    monkeypatch.setattr(deps, "settings", settings)
    store_manager_version(settings, "jeu", gz("v2"))
    background.catch_up_clients()
    assert data_of(deck) == data_of(steambox) == gz("v2")




def test_a_handled_event_tells_the_page_to_read_again(two, monkeypatch):
    """L'interface relit quand `changes` avance : jamais avant la fin du rattrapage, et aussi pour un client
    qui n'a pas répondu (son état a changé)."""
    settings, _deck, _steambox, ids = two
    activity.reset()
    seen = []
    monkeypatch.setattr(saves_sync, "sync_auto", lambda *a, **kw: seen.append(activity.snapshot(settings)["changes"]) or [])
    sync_events.catch_up(settings, ids["deck"])
    assert seen == [0] and activity.snapshot(settings)["changes"] == 1

    def down(*a, **kw):
        raise ManagerError("injoignable")

    monkeypatch.setattr(sync_events, "open_machine", down)
    sync_events.catch_up(settings, ids["deck"])
    assert activity.snapshot(settings)["changes"] == 2
    sync_events.catch_up(settings, "inconnu")
    assert activity.snapshot(settings)["changes"] == 2


def test_an_event_corrects_the_running_games(two, monkeypatch):
    """Fin de partie perdue (lanceur tué) : l'état lu à l'événement suivant du client la remplace."""
    settings, _deck, _steambox, ids = two
    activity.reset()
    activity.from_info(ids["deck"], {"playing": [{"game": "Jeu", "since": 5}]})
    monkeypatch.setattr(saves_sync, "sync_auto", lambda *a, **kw: [])
    monkeypatch.setattr(sync_events, "ensure_declared", lambda *a, **kw: None)

    class Host:
        def info(self):
            return {"version": "23", "playing": [], "controllers": []}

    monkeypatch.setattr(sync_events, "open_machine", lambda *a, **kw: Host())
    sync_events.catch_up(settings, ids["deck"])
    assert activity.snapshot(settings)["live"][ids["deck"]] == []


def test_a_received_save_tells_the_page_to_read_again(tmp_path, monkeypatch):
    settings = make_settings(tmp_path, mode="connecte")
    activity.reset()
    monkeypatch.setattr(saves_sync, "sync_auto", lambda *a, **kw: [])
    sync_events.received(settings, "jeu", exclude={"a"})
    assert activity.snapshot(settings)["changes"] == 1
