"""Reconstruction transactionnelle : vraies images squashfs (mode extraction,
le seul disponible sans /dev/fuse) et logique pure (arborescence attendue)."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.services import diskspace, rebuild, sqedit, squashfs
from app.services.errors import ManagerError
from app.services.jobs import Job, JobCancelled
from app.services.rebuild import (
    Changes,
    expected_listing,
    purge_backups,
    restore_backup,
    validate_backup,
)
from app.services.squashfs import safe_rel

needs_tools = pytest.mark.skipif(
    not (shutil.which("mksquashfs") and shutil.which("unsquashfs")),
    reason="squashfs-tools absent",
)


def _cat(image: Path, member: str) -> bytes:
    return subprocess.run(["unsquashfs", "-cat", str(image), member],
                          capture_output=True, check=True).stdout


def _listing(image: Path) -> set[str]:
    out = subprocess.run(["unsquashfs", "-l", str(image)], capture_output=True,
                         check=True).stdout.decode()
    return {ln[len("squashfs-root/"):] for ln in out.splitlines()
            if ln.startswith("squashfs-root/")}


@pytest.fixture
def image(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    (src / "Game Dir").mkdir(parents=True)
    (src / "Game Dir" / "game.exe").write_bytes(b"MZ" + b"\0" * 5000)
    (src / "Game Dir" / "old.dll").write_bytes(b"dll")
    (src / "autorun.cmd").write_bytes(b"REM test\r\nCMD=game.exe\r\nDIR=Game Dir\r\n")
    out = tmp_path / "roms" / "win" / "Jeu.wsquashfs"
    out.parent.mkdir(parents=True)
    subprocess.run(["mksquashfs", str(src), str(out), "-comp", "zstd", "-noappend", "-quiet"],
                   check=True, capture_output=True)
    return out


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(tmp_dir=tmp_path / "tmp", rebuild_mode="extract")


@pytest.fixture
def full_rebuild(monkeypatch):
    """L'éditeur en place refuse : les tests de la reconstruction complète (flux, extraction,
    échange, .old) passent par elle."""
    def refuse(*_args, **_kwargs):
        raise sqedit.Unsupported("refusé par le test")

    monkeypatch.setattr(sqedit, "edit", refuse)


# ------------------------------------------------------------------ logique pure

def test_safe_rel_refuses_escapes():
    assert safe_rel("\\drive_c\\game\\a.dll") == "drive_c/game/a.dll"
    assert safe_rel("a/./b") == "a/b"
    for bad in ("", "/", "../etc/passwd", "a/../../b", "a/.."):
        with pytest.raises(ManagerError):
            safe_rel(bad)


def test_expected_listing_adds_parents_and_removes_subtrees():
    old = ["a", "a/x.txt", "a/sub", "a/sub/y", "ab", "autorun.cmd"]
    changes = Changes(write={"new/dir/f.txt": b"", "autorun.cmd": b"x"}, delete=["a/sub"])
    assert expected_listing(old, changes) == {
        "a", "a/x.txt", "ab", "autorun.cmd", "new", "new/dir", "new/dir/f.txt",
    }


# ------------------------------------------------------------------ vraies images

@needs_tools
def test_full_rebuild_replaces_autorun_and_keeps_old(image: Path, settings: Settings, full_rebuild):
    before = image.read_bytes()
    listing_before = _listing(image)
    phases = []
    job = Job(on_progress=lambda phase, f: phases.append((phase, f)))
    new = b"REM test\r\nCMD=game.exe\r\nDIR=Game Dir\r\nGAME_VERSION=1.2\r\n"

    result = rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": new}), job)

    assert result.mode == "extract"
    assert _cat(image, "autorun.cmd") == new
    assert _listing(image) == listing_before
    assert image.with_name("Jeu.wsquashfs.old").read_bytes() == before
    assert not image.with_name("Jeu.wsquashfs.part").exists()
    assert phases[-1] == ("terminé", 1.0)
    assert any(phase == "mksquashfs" for phase, _ in phases)


@needs_tools
@pytest.mark.parametrize("mode", ["stream", "extract"])
def test_rebuild_adds_and_deletes_files(image: Path, tmp_path: Path, mode: str, full_rebuild):
    if mode == "stream" and not _squashfs_47():
        pytest.skip("mode flux : squashfs-tools 4.7 requis")
    settings = Settings(tmp_dir=tmp_path / "tmp", rebuild_mode=mode)
    patch = image.parent / "patch.dll"
    patch.write_bytes(b"P" * 1000)
    changes = Changes(copy={"Game Dir/plugins/new.dll": patch}, delete=["Game Dir/old.dll"])
    assert rebuild.rebuild(settings, image, changes).mode == mode

    files = _listing(image)
    assert "Game Dir/plugins/new.dll" in files
    assert "Game Dir/old.dll" not in files
    assert _cat(image, "Game Dir/plugins/new.dll") == b"P" * 1000


@needs_tools
def test_rebuild_edits_in_place_and_keeps_superblock(image: Path, settings: Settings):
    before = image.read_bytes()
    listing_before = _listing(image)
    log = []
    new = b"REM test\r\nCMD=game.exe\r\nDIR=Game Dir\r\nGAME_VERSION=1.2\r\n"

    result = rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": new}),
                             Job(on_log=log.append))

    assert result.mode == "edit" and result.mode_label == "édition en place"
    assert result.backup == sqedit.sb_old_path(image) and result.backup.exists()
    assert "annulable" in result.kept and ".old" not in result.kept and result.dead_bytes > 0
    assert _cat(image, "autorun.cmd") == new
    assert _listing(image) == listing_before
    assert not image.with_name(image.name + ".old").exists()
    assert not image.with_name(image.name + ".part").exists()
    assert any("édition en place" in line for line in log)
    assert not image.with_name(image.name + ".sqedit").exists()      # aucun compteur laissé à côté
    # Pas d'ancienne version : rien à valider ni à restaurer. Annuler remet l'image à l'octet près
    assert rebuild.pending_backup(image) is None
    for action in (validate_backup, restore_backup):
        with pytest.raises(ManagerError, match="aucune ancienne version"):
            action(image)
    rebuild.undo_edit(image)
    assert image.read_bytes() == before and not sqedit.sb_old_path(image).exists()
    with pytest.raises(ManagerError, match="rien à annuler"):
        rebuild.undo_edit(image)


@needs_tools
def test_next_change_replaces_the_previous_undo(image: Path, settings: Settings):
    """Une retouche annulable ne bloque pas la suivante ; un seul niveau d'annulation."""
    rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=a\r\n"}))
    after_first = image.read_bytes()
    rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=b\r\n"}))
    assert _cat(image, "autorun.cmd") == b"CMD=b\r\n"
    rebuild.undo_edit(image)
    assert image.read_bytes() == after_first


@needs_tools
def test_full_rebuild_forgets_the_undo(image: Path, settings: Settings, monkeypatch):
    """L'ancien superbloc n'a pas de sens dans une image reconstruite : seul le .old reste."""
    rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=a\r\n"}))
    edited = image.read_bytes()
    monkeypatch.setattr(sqedit, "MAX_NEW_DATA", 1)
    rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=b\r\n"}))
    assert not sqedit.sb_old_path(image).exists()
    assert rebuild.pending_backup(image) == image.with_name(image.name + ".old")
    restore_backup(image)
    assert image.read_bytes() == edited


@needs_tools
def test_undo_refused_on_another_image(image: Path, settings: Settings, tmp_path: Path):
    """Image remplacée à la main depuis la retouche : annuler l'abîmerait."""
    rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=a\r\n"}))
    assert sqedit.can_undo(image)
    (tmp_path / "autre").mkdir()
    (tmp_path / "autre" / "gros.bin").write_bytes(os.urandom(200_000))
    other = tmp_path / "autre.wsquashfs"
    subprocess.run(["mksquashfs", str(tmp_path / "autre"), str(other), "-noappend", "-quiet"], check=True)
    other.replace(image)
    content = image.read_bytes()
    assert not sqedit.can_undo(image)
    with pytest.raises(ManagerError, match="remplacée"):
        rebuild.undo_edit(image)
    assert image.read_bytes() == content


@needs_tools
def test_edit_in_place_failed_verification_restores(image: Path, settings: Settings, monkeypatch):
    before = image.read_bytes()

    def bad_verify(*_args):
        raise ManagerError("vérification : arborescence inattendue")

    monkeypatch.setattr(squashfs, "verify", bad_verify)
    with pytest.raises(ManagerError, match="vérification.*restaurée"):
        rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=x\r\n"}))
    assert image.read_bytes() == before
    assert rebuild.pending_backup(image) is None


@needs_tools
def test_edit_in_place_cancelled_after_edit_restores(image: Path, settings: Settings, monkeypatch):
    before = image.read_bytes()
    job = Job()
    real = squashfs.verify

    def verify_then_cancel(*args):
        real(*args)
        job.cancel()

    monkeypatch.setattr(squashfs, "verify", verify_then_cancel)
    with pytest.raises(JobCancelled):
        rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=x\r\n"}), job)
    assert image.read_bytes() == before


@needs_tools
def test_unsupported_edit_falls_back_to_full_rebuild(image: Path, settings: Settings, monkeypatch):
    """Au-delà de la limite, l'éditeur refuse : la raison est journalisée, l'image est
    reconstruite (original en .old)."""
    monkeypatch.setattr(sqedit, "MAX_NEW_DATA", 10)
    log = []
    result = rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=game.exe\r\n" * 4}),
                             Job(on_log=log.append))
    assert result.mode == "extract" and result.backup.name.endswith(".wsquashfs.old")
    assert any(line.startswith("Édition en place impossible") and "Mio" in line for line in log)
    assert _cat(image, "autorun.cmd") == b"CMD=game.exe\r\n" * 4


@needs_tools
def test_rebuild_refuses_when_old_exists(image: Path, settings: Settings):
    image.with_name(image.name + ".old").write_bytes(b"backup")
    with pytest.raises(ManagerError, match="sauvegarde existante"):
        rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=x\r\n"}))


@needs_tools
def test_game_started_during_rebuild_keeps_original(image: Path, settings: Settings):
    before = image.read_bytes()
    calls = []

    def in_use(_image: Path) -> bool:
        calls.append(1)
        return len(calls) > 1        # libre au départ, lancé avant l'échange

    with pytest.raises(ManagerError, match="lancé pendant"):
        rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=x\r\n"}),
                        in_use=in_use)
    assert image.read_bytes() == before
    assert not image.with_name(image.name + ".old").exists()
    assert not image.with_name(image.name + ".part").exists()


@needs_tools
def test_failed_verification_leaves_original(image: Path, settings: Settings, monkeypatch, full_rebuild):
    before = image.read_bytes()

    def bad_apply(root: Path, changes: Changes) -> None:
        (root / "autorun.cmd").write_bytes(b"autre chose")

    monkeypatch.setattr(rebuild, "apply_changes", bad_apply)
    with pytest.raises(ManagerError, match="vérification"):
        rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=x\r\n"}))
    assert image.read_bytes() == before
    assert not image.with_name(image.name + ".part").exists()


@needs_tools
def test_cancel_cleans_up(image: Path, settings: Settings, monkeypatch, full_rebuild):
    before = image.read_bytes()
    job = Job()
    real = squashfs.run_progress

    def cancel_then_run(command, job_, phase, start, end):
        job_.cancel()
        real(command, job_, phase, start, end)

    monkeypatch.setattr(squashfs, "run_progress", cancel_then_run)
    with pytest.raises(JobCancelled):
        rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=x\r\n"}), job)
    assert image.read_bytes() == before
    assert not image.with_name(image.name + ".part").exists()
    assert settings.tmp_dir is not None
    assert list(settings.tmp_dir.iterdir()) == []


@needs_tools
def test_space_check_blocks_before_work(image: Path, settings: Settings, monkeypatch, full_rebuild):
    monkeypatch.setattr(diskspace.shutil, "disk_usage",
                        lambda path: shutil._ntuple_diskusage(10**12, 10**12, 10))
    with pytest.raises(ManagerError, match="espace insuffisant"):
        rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=x\r\n"}))


def test_stream_mode_requires_pf(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(squashfs, "stream_missing", lambda settings: "unsquashfs sans -pf")
    with pytest.raises(ManagerError, match="stream"):
        squashfs.choose_mode(Settings(rebuild_mode="stream"))
    assert squashfs.choose_mode(Settings(rebuild_mode="auto")) == "extract"


# ------------------------------------------------------------------ .old

def test_validate_and_restore_backup(tmp_path: Path):
    image = tmp_path / "Jeu.wsquashfs"
    image.write_bytes(b"new")
    image.with_name("Jeu.wsquashfs.old").write_bytes(b"old")
    restore_backup(image)
    assert image.read_bytes() == b"old"
    assert not image.with_name("Jeu.wsquashfs.old").exists()
    with pytest.raises(ManagerError):
        validate_backup(image)

    image.with_name("Jeu.wsquashfs.old").write_bytes(b"old2")
    validate_backup(image)
    assert image.read_bytes() == b"old"
    assert not image.with_name("Jeu.wsquashfs.old").exists()


def test_purge_backups_respects_retention(tmp_path: Path):
    image = tmp_path / "Jeu.wsquashfs"
    image.with_name("Jeu.wsquashfs.old").write_bytes(b"old")
    assert purge_backups([image], None) == []
    assert purge_backups([image], 1) == []          # tout juste échangé
    assert purge_backups([image], -1) == [image.with_name("Jeu.wsquashfs.old")]


@needs_tools
def test_purge_forgets_old_undos_without_any_retention_set(image: Path, monkeypatch):
    sqedit.edit(image, Changes(write={"autorun.cmd": b"CMD=z\r\n"}))
    counter = image.with_name(image.name + ".sqedit")          # compteur laissé par une version précédente
    counter.write_text('{"dead_bytes": 1}')
    assert purge_backups([image], None) == [counter]            # retouche récente : encore annulable
    now = time.time()
    monkeypatch.setattr(rebuild.time, "time", lambda: now + (rebuild.UNDO_DAYS + 1) * 86400)
    assert purge_backups([image], None) == [sqedit.sb_old_path(image)]
    assert not sqedit.sb_old_path(image).exists() and _cat(image, "autorun.cmd") == b"CMD=z\r\n"


# ------------------------------------------------------------------ progression

def test_run_progress_parses_percentages(tmp_path: Path):
    script = tmp_path / "p.sh"
    script.write_text("#!/bin/sh\necho 'Parallel mksquashfs'\necho 10\necho 50\necho 100\n")
    script.chmod(0o755)
    seen = []
    squashfs.run_progress([str(script)], Job(on_progress=lambda p, f: seen.append(f)),
                          "mksquashfs", 0.5, 1.0)
    assert seen == [0.55, 0.75, 1.0]


def test_run_progress_reports_tail_on_failure(tmp_path: Path):
    script = tmp_path / "p.sh"
    script.write_text("#!/bin/sh\necho 'FATAL ERROR: no space'\nexit 1\n")
    script.chmod(0o755)
    with pytest.raises(ManagerError, match="no space"):
        squashfs.run_progress([str(script)], Job(), "mksquashfs", 0, 1)


def test_run_progress_cancel_kills_process(tmp_path: Path):
    script = tmp_path / "p.sh"
    script.write_text("#!/bin/sh\nexec sleep 30\n")
    script.chmod(0o755)
    job = Job()
    threading.Timer(0.2, job.cancel).start()
    with pytest.raises(JobCancelled):
        squashfs.run_progress([str(script)], job, "mksquashfs", 0, 1)


@needs_tools
def test_default_work_dir_is_next_to_image_and_removed(image: Path, tmp_path: Path, monkeypatch, full_rebuild):
    """Sans tmp_dir, le travail se fait à côté de l'image (même disque) ;
    le dossier caché disparaît ensuite."""
    seen = []
    real = rebuild._build_extract

    def spy(settings, image_, part, work, changes, job, owner_opts, existing=None):
        seen.append(work)
        real(settings, image_, part, work, changes, job, owner_opts, existing)

    monkeypatch.setattr(rebuild, "_build_extract", spy)
    settings = Settings(rebuild_mode="extract")
    rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=x\r\n"}))
    assert seen[0].parent == image.parent / ".wsquashfs-manager"
    assert not (image.parent / ".wsquashfs-manager").exists()


def test_fallback_reason_is_explained(tmp_path):
    assert "introuvable" in squashfs.stream_missing(Settings(unsquashfs=str(tmp_path / "absent")))


@needs_tools
def test_rebuilt_image_belongs_to_service_user(tmp_path: Path, full_rebuild):
    """Image root (Batocera) : la nouvelle image appartient à l'utilisateur du
    service (arcade dans SteamBox), ce que le lanceur sans privilèges préfère."""
    src = tmp_path / "src"
    (src / "Game").mkdir(parents=True)
    (src / "Game" / "game.exe").write_bytes(b"MZ")
    (src / "autorun.cmd").write_bytes(b"CMD=game.exe\r\nDIR=Game\r\n")
    image = tmp_path / "Root.wsquashfs"
    subprocess.run(["mksquashfs", str(src), str(image), "-noappend", "-quiet",
                    "-force-uid", "0", "-force-gid", "0"], check=True)
    settings = Settings(tmp_dir=tmp_path / "tmp", rebuild_mode="extract")
    assert squashfs.image_owners(settings, image) == {(0, 0)}
    log = []
    rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=game.exe\r\n"}),
                    Job(on_log=log.append))
    assert squashfs.image_owners(settings, image) == {(os.getuid(), os.getgid())}
    assert any(line.startswith("Propriétaire : 0:0 →") for line in log)


def _stream_build(src: Path, tmp_path: Path, changes: Changes, name: str = "out") -> Path:
    """Image de `src`, puis reconstruite en mode flux avec `changes`."""
    from app.services.squashfs import tree_entries
    image = tmp_path / f"{name}.in.sqfs"
    subprocess.run(["mksquashfs", str(src), str(image), "-noappend", "-quiet", "-no-progress"],
                   check=True, capture_output=True)
    work = tmp_path / f"{name}.work"
    work.mkdir()
    out = tmp_path / f"{name}.sqfs"
    existing = {rel for rel, _ in tree_entries(src)}
    rebuild._build_stream(Settings(), image, out, work, changes, Job(), [], existing)
    return out


@needs_tools
def test_stream_adds_tree_and_links(tmp_path: Path):
    """Mode flux : arborescence et liens ajoutés, fichier remplacé, sans rien
    écrire dans l'image d'origine."""
    from app.services.squashfs import tree_entries
    src = tmp_path / "src"
    (src / "runners/D/files/lib").mkdir(parents=True)
    (src / "runners/D/files/lib/old.dll").write_bytes(b"old")
    (src / "sys").mkdir()
    (src / "sys/a b.dll").symlink_to("/ailleurs/a b.dll")
    tree = tmp_path / "tree"
    (tree / "icu/x64").mkdir(parents=True)
    (tree / "icu/x64/ic u.dll").write_bytes(b"icu" * 1000)
    (tree / "icu/x64/lien.dll").symlink_to("ic u.dll")
    (tree / "old.dll").write_bytes(b"new")                     # remplace un fichier existant
    changes = Changes(trees={"runners/D/files/lib": tree},
                      links={"sys/a b.dll": "../runners/D/files/lib/icu/x64/ic u.dll"})
    out = _stream_build(src, tmp_path, changes)
    assert _cat(out, "runners/D/files/lib/icu/x64/ic u.dll") == b"icu" * 1000
    assert _cat(out, "runners/D/files/lib/old.dll") == b"new"
    lls = subprocess.run(["unsquashfs", "-lls", str(out)], capture_output=True, check=True).stdout.decode()
    assert "squashfs-root/sys/a b.dll -> ../runners/D/files/lib/icu/x64/ic u.dll" in lls
    assert "squashfs-root/runners/D/files/lib/icu/x64/lien.dll -> ic u.dll" in lls
    existing = sorted(rel for rel, _ in tree_entries(src))
    assert expected_listing(existing, changes) == _listing(out)


@needs_tools
def test_stream_keeps_binary_xattr(tmp_path: Path):
    if not _squashfs_47():
        pytest.skip("squashfs-tools 4.7 requis (4.6 plante sur une valeur binaire)")
    src = tmp_path / "src"
    src.mkdir()
    (src / "f").write_bytes(b"f")
    try:
        os.setxattr(src / "f", "user.DosStream.Zone.Identifier:$DATA", b"\x00\xff\x10 0x")
    except OSError:
        pytest.skip("attributs user.* non pris en charge ici")
    out = _stream_build(src, tmp_path, Changes())
    assert _xattrs_after(out, tmp_path, "f") == {"user.DosStream.Zone.Identifier:$DATA": b"\x00\xff\x10 0x"}


@needs_tools
def test_extract_keeps_user_xattrs(image: Path, tmp_path: Path):
    src = tmp_path / "xsrc"
    (src / "Game Dir").mkdir(parents=True)
    (src / "Game Dir/game.exe").write_bytes(b"MZ")
    try:
        os.setxattr(src / "Game Dir/game.exe", "user.DOSATTRIB", b"0x20")
    except OSError:
        pytest.skip("attributs user.* non pris en charge ici")
    img = tmp_path / "roms" / "X.wsquashfs"
    img.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["mksquashfs", str(src), str(img), "-noappend", "-quiet", "-no-progress"],
                   check=True, capture_output=True)
    rebuild.rebuild(Settings(tmp_dir=tmp_path / "tmp", rebuild_mode="extract"), img,
                    Changes(write={"autorun.cmd": b"CMD=game.exe\r\n"}))
    assert _xattrs_after(img, tmp_path, "Game Dir/game.exe") == {"user.DOSATTRIB": b"0x20"}


def test_stream_xattr_line_reencodes_ambiguous_values():
    b64 = rebuild.base64.b64encode
    assert rebuild.stream_xattr_line(b"a x user.v=0x20\n") == b"a x user.v=0s" + b64(b"0x20") + b"\n"
    assert rebuild.stream_xattr_line(b"G\\ Dir/a x user.v=0s1\n") == b"G\\ Dir/a x user.v=0s" + b64(b"0s1") + b"\n"
    for keep in (b"a x user.v=bonjour\n", b"a x user.v=0t\\000\\377\n", b"a R 1 644 0 0 6 0 0\n",
                 b"a\\ x\\ b R 1 644 0 0 6 0 0\n", b"/ D 1 755 0 0\n"):
        assert rebuild.stream_xattr_line(keep) == keep


def test_stream_name_unescapes():
    assert rebuild.stream_name(b"Game\\ Dir/a\\ b.txt R 1 644 0 0 6 0 0\n") == "Game Dir/a b.txt"
    assert rebuild.stream_name(b"quo'te\\\"s\\\\x R 1 644 0 0 1 0 0\n") == "quo'te\"s\\x"
    assert rebuild.stream_name(b"/ D 1 755 0 0\n") == "/"


def _xattrs_after(image: Path, tmp_path: Path, rel: str) -> dict[str, bytes]:
    dest = tmp_path / "xattrs-out"
    shutil.rmtree(dest, ignore_errors=True)
    subprocess.run(["unsquashfs", "-q", "-xattrs-include", r"^user\.", "-d", str(dest), str(image)],
                   capture_output=True, check=True)
    return {k: os.getxattr(dest / rel, k) for k in os.listxattr(dest / rel)}


def _squashfs_47() -> bool:
    v = squashfs.squashfs_version(Settings())
    return v is not None and v >= (4, 7)


@needs_tools
def test_stream_keeps_odd_names_and_xattrs(tmp_path: Path):
    """Noms à espaces, guillemets et barres obliques inverses ; supprimer un
    fichier n'abîme pas les données des suivants ; user.DOSATTRIB de Wine
    (« 0x20 », lu comme hexadécimal par mksquashfs sans réencodage) gardé."""
    src = tmp_path / "src"
    (src / "d d").mkdir(parents=True)
    names = ["d d/a b.txt", "d d/quo'te\"s\\x", "d d/z.bin"]
    for i, n in enumerate(names):
        (src / n).write_bytes(bytes([65 + i]) * (70000 * (i + 1)))
    (src / "d d/gone.bin").write_bytes(b"G" * 50000)
    try:
        os.setxattr(src / "d d/a b.txt", "user.DOSATTRIB", b"0x20")
        os.setxattr(src / "d d/z.bin", "user.DOSATTRIB", b"0x0")
        os.setxattr(src / "d d/z.bin", "user.texte", b"bonjour")
    except OSError:
        pytest.skip("attributs user.* non pris en charge ici")
    out = _stream_build(src, tmp_path, Changes(delete=["d d/gone.bin"]))
    assert _xattrs_after(out, tmp_path, "d d/a b.txt") == {"user.DOSATTRIB": b"0x20"}
    assert _xattrs_after(out, tmp_path, "d d/z.bin") == {"user.DOSATTRIB": b"0x0",
                                                         "user.texte": b"bonjour"}
    listing = _listing(out)
    assert "d d/gone.bin" not in listing
    for n in names:
        assert n in listing
    assert _cat(out, "d d/z.bin") == b"C" * 210000
    assert _cat(out, "d d/a b.txt") == b"A" * 70000


def test_run_progress_refuses_unreadable_files(tmp_path: Path):
    """mksquashfs continue (code 0) quand un fichier est illisible (montage
    FUSE mort) : l'image serait incomplète, la tâche doit échouer."""
    script = tmp_path / "p.sh"
    script.write_text("#!/bin/sh\necho 10\n"
                      "echo 'Failed to read file /m/system.reg, creating empty file'\n"
                      "echo 'Cannot stat dir/file /m/dosdevices because Transport endpoint is "
                      "not connected, ignoring'\necho 100\n")
    script.chmod(0o755)
    with pytest.raises(ManagerError, match="2 lecture.*system.reg"):
        squashfs.run_progress([str(script)], Job(), "mksquashfs", 0, 1)


@needs_tools
def test_stream_equivalent_to_apply_changes(tmp_path: Path):
    """Mode flux : la description filtrée doit produire exactement ce que
    donnent les changements appliqués sur une copie (mode extraction)."""
    from app.services.rebuild import Changes, apply_changes
    from app.services.squashfs import tree_entries
    src = tmp_path / "src"
    (src / "Game Dir/sub").mkdir(parents=True)
    (src / "Game Dir/game.exe").write_bytes(b"MZ" * 100)
    (src / "Game Dir/old.dll").write_bytes(b"old")
    (src / "Game Dir/sub/x.dat").write_bytes(b"x")
    (src / "autorun.cmd").write_bytes(b"CMD=game.exe\r\n")
    (src / "pfx").symlink_to(".")
    (src / "lien.dll").symlink_to("/ailleurs/lien.dll")
    patch = tmp_path / "patch.bin"
    patch.write_bytes(b"patch" * 50)
    tree = tmp_path / "tree"
    (tree / "files/lib").mkdir(parents=True)
    (tree / "files/lib/a.dll").write_bytes(b"a")
    (tree / "files/lib/a.so").symlink_to("a.dll")
    changes = Changes(
        write={"autorun.cmd": b"CMD=game.exe\r\nPROTON=P\r\n", "Game Dir/new.ini": b"[x]"},
        copy={"Game Dir/old.dll": patch, "Nouveau/d/patch.bin": patch},
        delete=["Game Dir/sub"],
        trees={"runners/P": tree},
        links={"lien.dll": "runners/P/files/lib/a.dll"})
    existing = {rel for rel, _ in tree_entries(src)}

    ref_root = tmp_path / "ref"
    shutil.copytree(src, ref_root, symlinks=True)
    apply_changes(ref_root, changes)
    ref = tmp_path / "ref.sqfs"
    subprocess.run(["mksquashfs", str(ref_root), str(ref), "-noappend", "-quiet", "-no-progress"],
                   check=True, capture_output=True)
    out = _stream_build(src, tmp_path, changes)

    def entries(image: Path) -> dict[str, str]:
        lls = subprocess.run(["unsquashfs", "-lls", str(image)], capture_output=True, text=True,
                             check=True).stdout
        out = {}
        for line in lls.splitlines():
            if "squashfs-root/" in line:
                rel = line.split("squashfs-root/", 1)[1]
                out[rel.split(" -> ")[0]] = line[0] + (rel.split(" -> ")[1] if " -> " in rel else "")
        return out
    assert entries(out) == entries(ref)
    for rel, kind in entries(ref).items():
        if kind == "-":
            assert _cat(out, rel) == _cat(ref, rel), rel
    assert expected_listing(sorted(existing), changes) == _listing(out)


# ------------------------------------------------------------------ illustration (.wsquashfs/cover)

def _es_cover(system_dir: Path, stem: str) -> Path:
    cover = system_dir / "covers" / f"{stem}.png"
    cover.parent.mkdir(parents=True, exist_ok=True)
    cover.write_bytes(b"\x89PNG\r\n\x1a\n" + b"jaquette")
    (system_dir / "gamelist.xml").write_text(
        f"<gameList><game><path>./{stem}.wsquashfs</path>"
        f"<thumbnail>./covers/{stem}.png</thumbnail></game></gameList>", encoding="utf-8")
    return cover


def test_add_cover_takes_es_artwork(tmp_path: Path, settings: Settings):
    img = tmp_path / "roms" / "win" / "Jeu.wsquashfs"
    img.parent.mkdir(parents=True)
    img.write_bytes(b"")
    cover = _es_cover(img.parent, "Jeu")
    changes = Changes(write={"autorun.cmd": b"CMD=game.exe\r\n"})
    rebuild.add_cover(settings, img, changes, Job())
    assert changes.copy[rebuild.COVER] == cover


def test_add_cover_leaves_explicit_wsquashfs_changes(tmp_path: Path, settings: Settings):
    img = tmp_path / "roms" / "win" / "Jeu.wsquashfs"
    img.parent.mkdir(parents=True)
    img.write_bytes(b"")
    _es_cover(img.parent, "Jeu")
    changes = Changes(delete=[".wsquashfs"])
    rebuild.add_cover(settings, img, changes, Job())
    assert rebuild.COVER not in changes.copy


@needs_tools
def test_rebuild_embeds_cover(image: Path, settings: Settings):
    cover = _es_cover(image.parent, "Jeu")
    rebuild.rebuild(settings, image, Changes(write={"autorun.cmd": b"CMD=game.exe\r\n"}))
    assert _cat(image, rebuild.COVER) == cover.read_bytes()


@needs_tools
def test_edit_in_place_source_gone_during_verification_restores(image: Path, settings: Settings,
                                                               tmp_path: Path, monkeypatch):
    """Une erreur de disque pendant la vérification remet l'image, comme un échec de vérification."""
    before = image.read_bytes()
    source = tmp_path / "ajout.bin"
    source.write_bytes(b"x" * 100)
    real = squashfs.verify

    def verify_without_source(*args):
        source.unlink()
        real(*args)

    monkeypatch.setattr(squashfs, "verify", verify_without_source)
    with pytest.raises(ManagerError, match="restaurée"):
        rebuild.rebuild(settings, image, Changes(copy={"ajout.bin": source}))
    assert image.read_bytes() == before
    assert not sqedit.sb_old_path(image).exists()


@needs_tools
@pytest.mark.skipif(squashfs.stream_missing(Settings()) is not None, reason="mode flux impossible ici")
def test_stream_keeps_exact_link_targets(image: Path, settings: Settings, tmp_path: Path):
    targets = {"espace": " debut", "fin": "fin ", "ligne": "a\nb", "guillemet": 'a"b\\c', "normal": "../x/y"}
    tree = tmp_path / "tree"
    tree.mkdir()
    for name, target in targets.items():
        os.symlink(target, tree / name)
    settings = settings.model_copy(update={"rebuild_mode": "stream"})
    result = rebuild.rebuild(settings, image, Changes(trees={"ajout": tree}, links={"Game Dir/old.dll": " cible"}))
    assert result.mode == "stream"
    out = tmp_path / "relu"
    subprocess.run(["unsquashfs", "-q", "-no-xattrs", "-d", str(out), str(image)], check=True, capture_output=True)
    assert {name: os.readlink(out / "ajout" / name) for name in targets} == targets
    assert os.readlink(out / "Game Dir/old.dll") == " cible"
