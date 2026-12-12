"""Archives des sauvegardes (services/saves_archive.py) : une copie unique par jeu, hors de la
réserve, restaurée quand l'image revient (docs/superpowers/specs/2026-12-12-archives-sauvegardes-design.md)."""

from __future__ import annotations

import hashlib
import json

import pytest

from app.services import saves_archive, saves_store
from app.services.errors import ManagerError
from tests.test_saves import make_settings

GAME = "Split Fiction"


def gz(text: str) -> bytes:
    return b"\x1f\x8b" + text.encode()


def put_version(settings, game: str, data: bytes, **kw) -> None:
    """Range `data` comme nouvelle version courante de la réserve (comme un envoi de client)."""
    part = saves_store.reserve_dir(settings, game) / "upload.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(data)
    saves_store.store(settings, game, part, fingerprint=hashlib.sha256(data).hexdigest(),
                      newest=kw.get("newest", 1000), size=len(data), profile=kw.get("profile", "steamuser"),
                      source=kw.get("source", "SteamBox"), content=kw.get("content", "c" * 64))


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


def test_store_then_restore_round_trip(settings):
    put_version(settings, GAME, gz("v1"))
    put_version(settings, GAME, gz("v2"))
    saves_store.record_state(settings, GAME, "m1", hashlib.sha256(gz("v2")).hexdigest())
    before = saves_store.reserve_meta(settings, GAME)
    saves_archive.store_archive(settings, GAME, "manuel")
    saves_archive.drop_reserve(settings, GAME)
    assert saves_store.reserve_games(settings) == []
    assert saves_archive.is_archived(settings, GAME)

    saves_archive.restore_archive(settings, GAME)
    assert not saves_archive.is_archived(settings, GAME)
    current = saves_store.reserve_dir(settings, GAME) / saves_store.CURRENT
    assert current.read_bytes() == gz("v2")
    meta = saves_store.reserve_meta(settings, GAME)
    for key in ("fingerprint", "profile", "content", "newest", "size", "source"):
        assert meta[key] == before[key]
    assert meta["states"] == {} and meta.get("synced", {}) == {}     # aucun client à jour d'office


def test_archived_games_lists_date_size_origin(settings):
    put_version(settings, GAME, gz("v1"))
    saves_archive.store_archive(settings, GAME, "auto")
    saves_archive.set_pending(settings, GAME, ["m2"])
    [entry] = saves_archive.archived_games(settings)
    assert entry["game"] == GAME and entry["origin"] == "auto" and entry["pending"] == ["m2"]
    assert entry["size"] == len(gz("v1")) and entry["archived_at"] > 0


def test_store_without_current_refused(settings):
    with pytest.raises(ManagerError):
        saves_archive.store_archive(settings, GAME, "manuel")
    assert not saves_archive.is_archived(settings, GAME)


def test_restore_never_overwrites_a_current_version(settings):
    put_version(settings, GAME, gz("old"))
    saves_archive.store_archive(settings, GAME, "manuel")
    saves_archive.drop_reserve(settings, GAME)
    put_version(settings, GAME, gz("new game"))          # nouvelle partie commencée entre-temps
    with pytest.raises(ManagerError):
        saves_archive.restore_archive(settings, GAME)
    assert (saves_store.reserve_dir(settings, GAME) / saves_store.CURRENT).read_bytes() == gz("new game")
    assert saves_archive.is_archived(settings, GAME)     # l'archive reste


def test_archive_dir_is_not_a_reserve_game(settings):
    put_version(settings, GAME, gz("v1"))
    put_version(settings, "Autre", gz("x"))
    saves_archive.store_archive(settings, GAME, "manuel")
    saves_archive.drop_reserve(settings, GAME)
    assert saves_archive.archive_root(settings).name == ".archives"
    assert saves_store.reserve_games(settings) == ["Autre"]


def test_delete_archive(settings):
    put_version(settings, GAME, gz("v1"))
    saves_archive.store_archive(settings, GAME, "manuel")
    saves_archive.delete_archive(settings, GAME)
    assert saves_archive.archived_games(settings) == []
    with pytest.raises(KeyError):
        saves_archive.delete_archive(settings, GAME)


def test_store_failure_leaves_the_reserve_untouched(settings, monkeypatch):
    put_version(settings, GAME, gz("v1"))

    def boom(*a, **k):
        raise OSError("disque plein")

    monkeypatch.setattr(saves_archive, "publish_new", boom)
    with pytest.raises(OSError):
        saves_archive.store_archive(settings, GAME, "manuel")
    assert not saves_archive.is_archived(settings, GAME)
    assert saves_store.reserve_games(settings) == [GAME]
    folder = saves_archive.archive_root(settings) / GAME
    assert not folder.exists() or not any(folder.iterdir())        # pas d'archive partielle


def test_archive_json_is_readable(settings):
    put_version(settings, GAME, gz("v1"))
    saves_archive.store_archive(settings, GAME, "manuel")
    info = json.loads((saves_archive.archive_root(settings) / GAME / "archive.json").read_text())
    assert info["fingerprint"] == hashlib.sha256(gz("v1")).hexdigest() and info["origin"] == "manuel"
