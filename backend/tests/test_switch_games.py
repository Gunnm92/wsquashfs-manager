"""Jeux Switch de la ludothèque (services/switch_games.py) : nom, système et jaquette par TitleID."""

import os
from types import SimpleNamespace

import pytest

from app.services import saves_status, switch_games
from app.services.saves_keys import label

PNG = b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def library(tmp_path):
    roms = tmp_path / "roms"
    for rel in ("switch/covers/bayo.png", "switch/covers/wonder.png", "switch2/covers/fe.png"):
        (roms / rel).parent.mkdir(parents=True, exist_ok=True)
        (roms / rel).write_bytes(PNG + rel.encode())
    (roms / "switch" / "Hades [0100535012974000][v0].nsp").write_bytes(b"")
    (roms / "switch" / "gamelist.xml").write_text(
        "<gameList>"
        "<game><path>./Bayonetta 3 [01004A4010FEA000][v0].xci</path><name>Bayonetta 3</name><boxart>./covers/bayo.png</boxart></game>"
        "<game><path>./Wonder [010015100B514000][v0].xci</path><name>Super Mario Bros. Wonder</name><image>./covers/wonder.png</image></game>"
        "<game><path>./Crash [0100F9F00C696800][v196608].nsp</path><name>Crash [0100F9F00C696800][v196608]</name></game>"
        "</gameList>")
    (roms / "switch2" / "gamelist.xml").write_text(
        "<gameList>"
        "<game><path>./FE.nup</path><name>Fire Emblem: Fortune's Weave</name><thumbnail>./covers/fe.png</thumbnail></game>"
        "<game><path>./FE [04007ef01f8ae000].nup</path><name>Fire Emblem Fortunes Weave</name></game>"
        "</gameList>")
    return SimpleNamespace(roms_roots=[str(roms)], roms_dirs=[]), roms


@pytest.mark.parametrize("title, name, system, cover", [
    ("01004A4010FEA000", "Bayonetta 3", "switch", "bayo"),
    ("04007EF01F8AE000", "Fire Emblem Fortunes Weave", "switch2", "fe"),     # jaquette d'une fiche du même nom
    ("040015100B514001", "Super Mario Bros. Wonder", "switch2", "wonder"),   # édition Switch 2 sans fiche
    ("0100F9F00C696000", "Crash", "switch", None),                           # fiche de sa mise à jour
    ("0100535012974000", "Hades", "switch", None),                           # fichier sans fiche
    ("0100000000BBB000", "", "switch", None),
    ("0400000000BBB000", "", "switch2", None),
])
def test_name_system_and_cover_by_title(library, title, name, system, cover):
    settings, _ = library
    game = f"switch:{title}"
    assert switch_games.name_of(settings, game) == name
    assert switch_games.system_of(settings, game) == system
    art = switch_games.artwork_of(settings, game)
    assert (art.path.stem if art else None) == cover
    assert label(settings, game) == (name or game)          # journal et avancement des tâches


def test_other_lines_are_not_switch_games(library):
    settings, _ = library
    for game in ("dossier:retroarch", "switch:../x", "switch:", "Hades"):
        assert switch_games.name_of(settings, game) == ""
        assert switch_games.artwork_of(settings, game) is None


def test_library_name_does_not_depend_on_the_clients(library):
    """Le nom vient de la ludothèque même si aucun client joignable ne le donne."""
    settings, _ = library
    game = "switch:01004A4010FEA000"
    known = switch_games.name_of(settings, game)
    for listings in ([None], [{}], [{game: {"label": "Switch · Autre nom"}}]):
        assert saves_status.label_of(game, listings, known) == "Bayonetta 3"


def test_gamelist_is_read_again_only_when_it_changes(library, monkeypatch):
    settings, roms = library
    game = "switch:0100000000BBB000"
    assert switch_games.name_of(settings, game) == ""
    parsed = []
    real = switch_games.ET.parse
    monkeypatch.setattr(switch_games.ET, "parse", lambda path: parsed.append(path) or real(path))
    switch_games.name_of(settings, game)
    assert parsed == []
    gamelist = roms / "switch" / "gamelist.xml"
    gamelist.write_text("<gameList><game><path>./N [0100000000BBB000].nsp</path><name>Nouveau</name></game></gameList>")
    os.utime(gamelist, ns=(1, 1))
    assert switch_games.name_of(settings, game) == "Nouveau" and len(parsed) == 1
