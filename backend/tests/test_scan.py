"""Tests du scan : lecture de `unsquashfs -l`, type de prefix, jeu en cours."""

from __future__ import annotations

import fcntl
import json
import shutil
import subprocess

import pytest

from app.config import Settings
from app.models import ImageInfo, ImageType
from app.services.scan import (
    _apply_dynamic,
    _fakeping_candidates,
    _held_lock_inodes,
    detect_type,
    is_in_use,
    parse_listing,
)

LISTING = """Parallel unsquashfs: Using 8 processors
squashfs-root
squashfs-root/autorun.cmd
squashfs-root/system.reg
squashfs-root/drive_c
squashfs-root/drive_c/Game Dir
squashfs-root/drive_c/Game Dir/game.exe
"""


def test_parse_listing_strips_prefix_and_keeps_spaces():
    assert parse_listing(LISTING) == [
        "autorun.cmd", "system.reg", "drive_c", "drive_c/Game Dir",
        "drive_c/Game Dir/game.exe",
    ]


def test_detect_type_batocera():
    assert detect_type(["system.reg", "user.reg", "drive_c"]) is ImageType.WINE_BATOCERA


def test_detect_type_proton_wins_over_system_reg():
    assert detect_type(["config_info", "pfx/system.reg", "system.reg"]) is ImageType.WINE_PROTON


def test_detect_type_ignores_nested_files():
    assert detect_type(["game/system.reg", "game/config_info"]) is ImageType.GAME_ONLY


def test_fakeping_candidates_skip_system_dirs():
    files = ["drive_c/windows/system32/dinput8.dll", "drive_c/game/dinput8.dll"]
    assert _fakeping_candidates(files) == ["drive_c/game/dinput8.dll"]


def test_is_in_use_exact_name():
    prefixes = {"/userdata/saves/windows/wsquashfs/wine/Frogger 2/pfx"}
    assert is_in_use("Frogger 2", prefixes, [])
    assert not is_in_use("Frogger", prefixes, [])


def test_is_in_use_by_mount():
    mounts = ["/tmp/wsquashfs/mnt/gticlub"]
    assert is_in_use("gticlub", set(), mounts)
    assert not is_in_use("gti", set(), mounts)


def test_find_images_system_from_roms_parent(tmp_path):
    from app.services.scan import _find_images
    win = tmp_path / "roms" / "win"
    win.mkdir(parents=True)
    (win / "Jeu.wsquashfs").write_bytes(b"")
    (tmp_path / "ailleurs").mkdir()
    (tmp_path / "ailleurs" / "Autre.wsquashfs").write_bytes(b"")
    assert _find_images([str(tmp_path / "roms")], 3) == [(win / "Jeu.wsquashfs", "win")]
    assert _find_images([str(win) + "/"], 3) == [(win / "Jeu.wsquashfs", "win")]
    assert _find_images([str(tmp_path / "ailleurs")], 3) == \
        [(tmp_path / "ailleurs" / "Autre.wsquashfs", None)]


def test_find_images_no_duplicates_when_root_and_system_chosen(tmp_path):
    from app.services.scan import _find_images
    win = tmp_path / "roms" / "win"
    win.mkdir(parents=True)
    (win / "Jeu.wsquashfs").write_bytes(b"")
    found = _find_images([str(tmp_path / "roms"), str(win)], 3)
    assert found == [(win / "Jeu.wsquashfs", "win")]


def test_is_in_use_with_custom_launcher_cache(tmp_path):
    cache = tmp_path / "cache-ailleurs"
    prefixes = {f"{cache}/wine/Ride 6/pfx"}
    assert is_in_use("Ride 6", prefixes, [], cache)
    assert not is_in_use("Ride 6", prefixes, [])          # cache inconnu : pas reconnu
    assert is_in_use("Ride 6", set(), [f"{cache}/mnt/Ride 6"], cache)
    assert not is_in_use("Ride", set(), [f"{cache}/mnt/Ride 6"], cache)


def test_launcher_lock_seen_without_taking_it(tmp_path):
    """Lancement en préparation (verrou tenu, Wine pas encore démarré, montages
    de l'overlay du noyau invisibles) : jeu en cours."""
    cache = tmp_path / "cache"
    (cache / "locks").mkdir(parents=True)
    lock = cache / "locks" / "Hell is Us.lock"
    lock.touch()
    assert not is_in_use("Hell is Us", set(), [], cache, _held_lock_inodes())
    with open(lock) as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)      # comme `flock -n` du lanceur
        assert is_in_use("Hell is Us", set(), [], cache, _held_lock_inodes())
        assert not is_in_use("Hell", set(), [], cache, _held_lock_inodes())
    assert not is_in_use("Hell is Us", set(), [], cache, _held_lock_inodes())


# ----------------------------------------------------------------- runner joint

PROTON_FILES = ["runners/DenuvOwO-11", "runners/DenuvOwO-11/proton",
                "runners/DenuvOwO-11/files/bin/wine"]
WINE_FILES = ["runners/wine-mine/bin/wine"]


def _info(**kw):
    from pathlib import Path

    from app.models import ImageInfo
    return ImageInfo(path=Path("/x/Jeu.wsquashfs"), name="Jeu", **kw)


def test_joined_runners_lists_dirs_with_wine():
    from app.services.scan import joined_runners
    files = PROTON_FILES + WINE_FILES + ["runners/vide/readme.txt", "drive_c/runners/x/bin/wine"]
    assert joined_runners(files) == ["DenuvOwO-11", "wine-mine"]


def test_joined_runner_named_by_proton_or_wine():
    from app.models import RunnerKind
    from app.services.scan import _apply_joined
    info = _info(runner=RunnerKind.PROTON, proton="denuvowo-11", joined_runners=["DenuvOwO-11"])
    _apply_joined(info, PROTON_FILES)
    assert info.runner_joined
    info = _info(runner=RunnerKind.WINE, wine="mine", joined_runners=["wine-mine"])
    _apply_joined(info, WINE_FILES)
    assert info.runner_joined
    info = _info(runner=RunnerKind.PROTON, proton="GE-Proton9-1", joined_runners=["DenuvOwO-11"])
    _apply_joined(info, PROTON_FILES)
    assert not info.runner_joined


def test_single_joined_runner_used_without_key():
    from app.models import RunnerKind
    from app.services.scan import _apply_joined
    info = _info(joined_runners=["DenuvOwO-11"])
    _apply_joined(info, PROTON_FILES)
    assert (info.runner, info.proton, info.runner_joined) == (RunnerKind.PROTON, "DenuvOwO-11", True)
    info = _info(joined_runners=["wine-mine"])
    _apply_joined(info, WINE_FILES)
    assert (info.runner, info.wine, info.runner_joined) == (RunnerKind.WINE, "wine-mine", True)
    info = _info(joined_runners=["a", "b"])
    _apply_joined(info, [])
    assert (info.runner, info.runner_joined) == (RunnerKind.DEFAULT, False)


def test_autorun_attach_is_reported():
    """ATTACH= (commande lancée pendant le jeu) remonte dans la bibliothèque : étiquette ATTACH."""
    from pathlib import Path

    from app.models import ImageInfo
    from app.services.autorun import Autorun
    from app.services.scan import _autorun_fields

    def info_for(text: str) -> ImageInfo:
        info = ImageInfo(id="win/Jeu", name="Jeu", system="win", path=Path("/x/Jeu.wsquashfs"),
                         size=1, mtime=0)
        _autorun_fields(info, Autorun.parse(text))
        return info

    assert info_for("CMD=Jeu.exe\nATTACH=sh attach.sh\n").attach == "sh attach.sh"
    assert info_for("CMD=Jeu.exe\n").attach is None
    assert info_for("CMD=Jeu.exe\nATTACH=\n").attach is None


def test_old_size_is_the_backup_size_next_to_the_image(tmp_path):
    """old_size : taille de <image>.old à côté de l'image, 0 sans .old ; calculée au scan
    (comme has_old), sans relire le squashfs."""
    image = tmp_path / "Jeu.wsquashfs"
    image.write_bytes(b"img")
    settings = Settings(saves_dir=tmp_path / "saves", state_dir=tmp_path / "state")

    def scanne():
        return _apply_dynamic(settings, ImageInfo(id="win/Jeu", path=image, name="Jeu"),
                              set(), [], set())

    info = scanne()
    assert (info.has_old, info.old_size) == (False, 0)
    image.with_name("Jeu.wsquashfs.old").write_bytes(b"x" * 1234)
    info = scanne()
    assert (info.has_old, info.old_size) == (True, 1234)


@pytest.mark.skipif(not shutil.which("mksquashfs"), reason="squashfs-tools absent")
def test_in_place_edit_is_not_an_old_version(tmp_path):
    """Retouche en place : aucune ancienne version gardée, seulement une annulation possible."""
    from app.models import ImageState
    from app.services import sqedit
    from app.services.rebuild import Changes
    source = tmp_path / "src"
    source.mkdir()
    (source / "autorun.cmd").write_bytes(b"CMD=a.exe\r\n")
    image = tmp_path / "Jeu.wsquashfs"
    subprocess.run(["mksquashfs", str(source), str(image), "-noappend", "-quiet"], check=True)
    sqedit.edit(image, Changes(write={"autorun.cmd": b"CMD=b.exe\r\n"}))
    settings = Settings(saves_dir=tmp_path / "saves", state_dir=tmp_path / "state")
    info = _apply_dynamic(settings, ImageInfo(id="win/Jeu", path=image, name="Jeu"), set(), [], set())
    assert (info.has_old, info.old_size, info.can_undo, info.state) == (False, 0, True, ImageState.OK)
    sqedit.undo(image)
    info = _apply_dynamic(settings, ImageInfo(id="win/Jeu", path=image, name="Jeu"), set(), [], set())
    assert not info.can_undo


def test_saves_size_cached_until_game_ends_or_forgotten(tmp_path, monkeypatch):
    """Taille des sauvegardes : mise en cache d'un scan à l'autre ; recalculée quand le jeu
    vient de se terminer, après forget_saves, sur force, ou au-delà de SAVES_TTL."""
    from app.services import scan
    saves = tmp_path / "saves" / "Jeu"
    docs = saves / "pfx" / "drive_c" / "users" / "steamuser" / "Documents"
    docs.mkdir(parents=True)
    (docs / "save.dat").write_bytes(b"x" * 100)
    (saves / "lien").symlink_to(docs / "save.dat")    # pas compté
    settings = Settings(saves_dir=tmp_path / "saves", state_dir=tmp_path / "state")
    walks = []
    real = scan._saves_size_uncached
    monkeypatch.setattr(scan, "_saves_size_uncached",
                        lambda s, stem: walks.append(stem) or real(s, stem))
    two = lambda *a, **k: scan._saves_size(*a, **k)[:2]

    assert two(settings, "Jeu") == (True, 100)
    (docs / "save2.dat").write_bytes(b"y" * 50)
    assert two(settings, "Jeu") == (True, 100)          # cache : pas de parcours
    assert len(walks) == 1
    assert two(settings, "Jeu", in_use=True) == (True, 100)
    assert two(settings, "Jeu", in_use=False) == (True, 150)   # partie terminée
    assert len(walks) == 2
    (docs / "save3.dat").write_bytes(b"z")
    scan.forget_saves("Jeu")
    assert two(settings, "Jeu") == (True, 151)
    (docs / "save3.dat").write_bytes(b"zz")
    assert two(settings, "Jeu", force=True) == (True, 152)
    monkeypatch.setattr(scan, "SAVES_TTL", 0)
    (docs / "save3.dat").write_bytes(b"zzz")
    assert two(settings, "Jeu") == (True, 153)
    assert two(settings, "Absent") == (False, 0)


def test_saves_size_counts_only_the_launcher_save_perimeter(tmp_path):
    """Comme le lanceur : Documents, AppData… des profils et de Public, sans Temp, caches, comptes système, prefix."""
    from app.services import scan
    users = tmp_path / "saves" / "Jeu" / "pfx" / "drive_c" / "users"
    for rel, n in {"steamuser/AppData/Local/Jeu/save.dat": 10, "steamuser/Documents/My Games/cfg.ini": 5,
                   "steamuser/AppData/Local/Temp/big.tmp": 1000, "steamuser/AppData/Local/Jeu/D3DSCache/x": 1000,
                   "steamuser/AppData/Local/Jeu/ShaderCache/y": 1000, "All Users/Documents/z": 1000,
                   "Public/Documents/Steam/RUNE/1/remote/data.save": 7,
                   "steamuser/Downloads/w": 1000, "../windows/system32/a.dll": 1000,
                   "steamuser/Documents/.wh.old": 1000}.items():
        f = users / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * n)
    (tmp_path / "saves" / "Jeu" / "game").mkdir()
    (tmp_path / "saves" / "Jeu" / "game" / "dxgi.dll").write_bytes(b"x" * 1000)
    settings = Settings(saves_dir=tmp_path / "saves", state_dir=tmp_path / "state")
    present, saves, prefix, newest = scan._saves_size_uncached(settings, "Jeu")
    # Public compte (émulateurs Steam), All Users non
    assert (present, saves) == (True, 22) and prefix == 22 + 8 * 1000
    assert newest > 0                    # date de la sauvegarde la plus récente (dernière partie)


# ------------------------------------------------------------------ clé et numéro Steam (règle de nommage)

@pytest.fixture
def lib(tmp_path, monkeypatch):
    """Bibliothèque vide sous tmp_path/roms, cache du scan à part, réserve sous state."""
    from app.services import scan
    (tmp_path / "roms" / "win").mkdir(parents=True)
    monkeypatch.setattr(scan, "_CACHE_DIR", tmp_path / "cache")
    settings = Settings(roms_dirs=[str(tmp_path / "roms")], saves_dir=tmp_path / "saves",
                        state_dir=tmp_path / "state", tmp_dir=tmp_path / "tmp")
    settings.state_dir.mkdir(parents=True)
    return settings


def _keys(settings, force=True):
    from app.services import scan
    return {i.id: i.save_key for i in scan.scan_all(settings, force=force)}


def _reserve(settings, key, appid=None):
    from app.services import saves_store
    d = saves_store.reserve_dir(settings, key)
    d.mkdir(parents=True)
    (d / saves_store.CURRENT).write_bytes(b"gz")
    meta = {"fingerprint": "f", "newest": 1, "name": key}
    if appid:
        meta["appid"] = appid
    (d / saves_store.META).write_text(json.dumps(meta))


def test_save_key_of_images(lib, tmp_path):
    roms = tmp_path / "roms"
    (roms / "win" / "split-fiction.wsquashfs").write_bytes(b"")
    (roms / "segaalls").mkdir()
    (roms / "segaalls" / "Blade Strangers (APM3).wsquashfs").write_bytes(b"")
    (roms / "win" / "Blade Strangers.pc").mkdir()
    keys = _keys(lib)
    assert keys == {"win/split-fiction": "splitfiction",
                    "segaalls/Blade Strangers (APM3)": "segaallsbladestrangers",
                    "win/Blade Strangers.pc": "bladestrangers"}
    assert _keys(lib, force=False) == keys          # relu du cache : même clé


def test_steam_appid_read_from_image_and_folder(lib, tmp_path):
    from app.services import scan
    win = tmp_path / "roms" / "win"
    (win / "Jeu.pc" / "bin").mkdir(parents=True)
    (win / "Jeu.pc" / "bin" / "STEAM_API.INI").write_text("[Settings]\nAppId=42\n")
    (win / "Bouche.pc").mkdir()
    (win / "Bouche.pc" / "steam_appid.txt").write_text("480\n")        # Spacewar : écarté
    (win / "Joint.pc" / "runners" / "GE").mkdir(parents=True)
    (win / "Joint.pc" / "runners" / "GE" / "steam_appid.txt").write_text("7\n")   # runner joint : ignoré
    (win / "Joint.pc" / "steam_settings").mkdir()
    (win / "Joint.pc" / "steam_settings" / "steam_appid.txt").write_text("99\n")
    if shutil.which("mksquashfs"):
        src = tmp_path / "src"
        (src / "steam_settings").mkdir(parents=True)
        (src / "steam_settings" / "steam_appid.txt").write_text("1234\n")
        (src / "game.exe").write_bytes(b"MZ")
        subprocess.run(["mksquashfs", str(src), str(win / "Image.wsquashfs"), "-noappend", "-quiet"], check=True)
    by_id = {i.id: i for i in scan.scan_all(lib, force=True)}
    assert by_id["win/Jeu.pc"].steam_appid == "42"
    assert by_id["win/Bouche.pc"].steam_appid is None
    assert by_id["win/Joint.pc"].steam_appid == "99"
    if shutil.which("mksquashfs"):
        assert by_id["win/Image"].steam_appid == "1234"
        cached = {i.id: i for i in scan.scan_all(lib)}            # gardé avec l'analyse de l'image
        assert cached["win/Image"].steam_appid == "1234"


def test_steam_appid_sources_must_agree():
    from app.services.scan import steam_appid_of
    files = {"steam_appid.txt": b"42\n", "x/steam_emu.ini": b"[Settings]\nAppId = 42 ; jeu\n"}
    assert steam_appid_of(list(files), files.get) == "42"
    files["y/steam_api.ini"] = b"AppId=43\n"
    assert steam_appid_of(list(files), files.get) is None           # sources en désaccord : aucun
    assert steam_appid_of(["steam_appid.txt"], lambda m: b"abc") is None


def test_save_key_follows_appid_in_reserve(lib, tmp_path):
    from app.services.saves_store import context_key
    _reserve(lib, "oldname", appid="42")
    win = tmp_path / "roms" / "win"
    (win / "New Name.pc").mkdir()
    (win / "New Name.pc" / "steam_appid.txt").write_text("42")
    (win / "Autre.pc").mkdir()
    (win / "Autre.pc" / "steam_appid.txt").write_text("7")
    _reserve(lib, "autre", appid="8")
    keys = _keys(lib)
    assert keys["win/New Name.pc"] == "oldname"
    assert keys["win/Autre.pc"] == "autre7"            # même nom simplifié, autre numéro : séparé
    # Règle pure (spec §4)
    ids = {"oldname": "42", "jeu": "", "twin1": "5", "twin2": "5"}
    assert context_key("newname", "42", ids) == "oldname"
    assert context_key("jeu", "9", ids) == "jeu"                 # numéro du contexte inconnu
    assert context_key("twin", "5", ids) == "twin"               # numéro porté par deux contextes
    assert context_key("oldname", "43", ids) == "oldname43"
    assert context_key("oldname", None, ids) == "oldname"
    assert context_key("neuf", None, ids) == "neuf"


def test_image_and_pc_folder_same_key_one_game(lib, tmp_path):
    from app.services import saves_status
    win = tmp_path / "roms" / "win"
    (win / "Jeu.wsquashfs").write_bytes(b"")
    (win / "jeu.pc").mkdir()
    keys = _keys(lib)
    assert keys == {"win/Jeu": "jeu", "win/jeu.pc": "jeu"}
    assert saves_status.has_image(lib, "jeu")


def test_has_image_by_key(lib, tmp_path):
    from app.services import saves_status
    win = tmp_path / "roms" / "win"
    assert not saves_status.has_image(lib, "Split Fiction")
    (win / "split-fiction.wsquashfs").write_bytes(b"")
    assert saves_status.has_image(lib, "Split Fiction")
    assert saves_status.has_image(lib, "splitfiction")
    assert not saves_status.has_image(lib, "Split Fiction 2")
    (tmp_path / "roms" / "segaalls").mkdir()
    (tmp_path / "roms" / "segaalls" / "Darius.wsquashfs").write_bytes(b"")
    assert saves_status.has_image(lib, "segaallsdarius")
    assert not saves_status.has_image(lib, "darius")             # version arcade : un autre jeu


def test_has_image_follows_appid_of_the_last_scan(lib, tmp_path):
    from app.services import saves_status
    _reserve(lib, "oldname", appid="42")
    (tmp_path / "roms" / "win" / "New Name.pc").mkdir()
    (tmp_path / "roms" / "win" / "New Name.pc" / "steam_appid.txt").write_text("42")
    _keys(lib)
    assert saves_status.has_image(lib, "oldname")


def test_override_found_by_neighbor_rule(lib, tmp_path):
    from app.services import scan
    win = tmp_path / "roms" / "win"
    image = win / "split-fiction.wsquashfs"
    image.write_bytes(b"")
    (win / "Split Fiction.wsquashfs.autorun").write_bytes(b"DXVK=0\r\n")
    info = {i.id: i for i in scan.scan_all(lib, force=True)}["win/split-fiction"]
    assert info.override == ["DXVK"] and info.dxvk is False
    (win / "Split Fiction (USA).wsquashfs.autorun").write_bytes(b"VKD3D=0\r\n")   # deux voisins : aucun
    info = {i.id: i for i in scan.scan_all(lib, force=True)}["win/split-fiction"]
    assert info.override == []
    (win / "split-fiction.wsquashfs.autorun").write_bytes(b"HIDRAW=1\r\n")       # nom exact : pris
    info = {i.id: i for i in scan.scan_all(lib, force=True)}["win/split-fiction"]
    assert info.override == ["HIDRAW"]


def test_local_saves_found_by_key_then_exact_name(lib, tmp_path):
    from app.services import scan
    win = tmp_path / "roms" / "win"
    (win / "Split Fiction.wsquashfs").write_bytes(b"")
    (win / "Old Game.wsquashfs").write_bytes(b"")
    for d, n in (("splitfiction", 10), ("Old Game", 5)):
        docs = tmp_path / "saves" / d / "pfx" / "drive_c" / "users" / "steamuser" / "Documents"
        docs.mkdir(parents=True)
        (docs / "s.sav").write_bytes(b"x" * n)
    scan.forget_saves()
    by_id = {i.id: i for i in scan.scan_all(lib, force=True)}
    assert by_id["win/Split Fiction"].saves_size == 10
    assert by_id["win/Old Game"].saves_size == 5


# ------------------------------------------------------------------ relecture (fix round 1)

def test_ambiguous_override_is_reported_on_the_image(lib, tmp_path):
    from app.services import scan
    win = tmp_path / "roms" / "win"
    (win / "jeu.wsquashfs").write_bytes(b"")
    (win / "Jeu.wsquashfs.autorun").write_bytes(b"DXVK=0\r\n")
    (win / "Jeu [PAL].wsquashfs.autorun").write_bytes(b"VKD3D=0\r\n")
    info = {i.id: i for i in scan.scan_all(lib, force=True)}["win/jeu"]
    assert info.override == []
    assert info.override_note and "Jeu.wsquashfs.autorun" in info.override_note \
        and "Jeu [PAL].wsquashfs.autorun" in info.override_note and "jeu.wsquashfs.autorun" in info.override_note
    (win / "Jeu [PAL].wsquashfs.autorun").unlink()
    info = {i.id: i for i in scan.scan_all(lib, force=True)}["win/jeu"]
    assert info.override == ["DXVK"] and info.override_note is None


def test_override_of_a_sibling_image_is_never_taken(lib, tmp_path):
    from app.services.autorun import override_path
    win = tmp_path / "roms" / "win"
    v10, v11 = win / "Jeu (v1.0).wsquashfs", win / "Jeu (v1.1).wsquashfs"
    v10.write_bytes(b"")
    v11.write_bytes(b"")
    (win / "Jeu (v1.0).wsquashfs.autorun").write_bytes(b"DXVK=0\r\n")
    assert override_path(v11) == win / "Jeu (v1.1).wsquashfs.autorun"      # pas celle de v1.0
    assert override_path(v10) == win / "Jeu (v1.0).wsquashfs.autorun"
    v10.unlink()                                                           # image renommée : sa surcharge suit
    v11.rename(win / "jeu.wsquashfs")
    assert override_path(win / "jeu.wsquashfs") == win / "Jeu (v1.0).wsquashfs.autorun"


def test_image_in_use_under_its_context_key(lib, tmp_path, monkeypatch):
    from app.services import scan
    _reserve(lib, "oldname", appid="42")
    (tmp_path / "roms" / "win" / "New Name.pc").mkdir()
    (tmp_path / "roms" / "win" / "New Name.pc" / "steam_appid.txt").write_text("42")
    [info] = scan.scan_all(lib, force=True)
    monkeypatch.setattr(scan, "_running_prefixes", lambda: {"/x/wsquashfs/wine/oldname/pfx"})
    monkeypatch.setattr(scan, "_mount_points", list)
    monkeypatch.setattr(scan, "_held_lock_inodes", set)
    assert scan.image_in_use(info.path)                     # clé retenue par le dernier scan
    assert scan.image_in_use(info.path, info.save_key)


def test_has_image_for_an_old_name_of_a_prefixed_system(lib, tmp_path):
    from app.services import saves_status
    (tmp_path / "roms" / "segaalls").mkdir()
    (tmp_path / "roms" / "segaalls" / "Blade Strangers (APM3).wsquashfs").write_bytes(b"")
    assert saves_status.has_image(lib, "Blade Strangers (APM3)")     # ancien nom laissé en place
    assert saves_status.has_image(lib, "segaallsbladestrangers")
    assert not saves_status.has_image(lib, "bladestrangers")         # une clé : la version PC, absente


def test_key_system_shared_rule(tmp_path):
    from app.services.saves import key_system
    assert key_system(tmp_path / "roms" / "segaalls" / "Jeu.wsquashfs") == "segaalls"
    assert key_system(tmp_path / "roms" / "win" / "Jeu.pc") == "win"
    assert key_system(tmp_path / "roms" / "win" / "sous" / "Jeu.wsquashfs") is None
    assert key_system(tmp_path / "ailleurs" / "Jeu.wsquashfs") is None
