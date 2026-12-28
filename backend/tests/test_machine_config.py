"""Réglages communs du lanceur : modèle OptiScaler, fichiers partiels, couche plateforme, routes.

Aucune ludothèque ni client réels : dossiers temporaires et faux agent en mémoire."""

from __future__ import annotations

import hashlib

import httpx
import pytest
from fastapi.testclient import TestClient

from app import deps, main
from app.services import clients as clients_svc
from app.services import machine_config as mc
from app.services import scan
from app.services.agent import AgentHost, ConfigConflict
from app.services.autorun import KEY_HELP, Autorun

# Extrait du modèle OptiScaler.ini (forme réelle des commentaires)
TEMPLATE = """\
[Upscalers]
; xess, fsr21, fsr22, fsr31 (also for FSR4), dlss - Default (auto) is xess
Dx12Upscaler=auto
; true or false - Default (auto) is false
Dx11Upscaler=false

[FrameGen]
; nofg, dlssg, nukems, fsrfg, upscaler, fsrfg30 - Default (auto) is nofg
FGInput=nofg
FGOutput=nofg

[FSR]
; true or false - Default (auto) is false
Fsr4Update=false

[Spoofing]
; Spoofing Dxgi : texte libre
Dxgi=auto
"""


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ schéma

def test_schema_reads_sections_help_and_choices():
    sections = {s["name"]: s for s in mc.parse_optiscaler_schema(TEMPLATE)}
    assert list(sections) == ["Upscalers", "FrameGen", "FSR", "Spoofing"]
    dx12 = sections["Upscalers"]["keys"][0]
    assert dx12["key"] == "Dx12Upscaler" and dx12["default"] == "auto"
    assert dx12["choices"] == ["xess", "fsr21", "fsr22", "fsr31", "dlss", "auto"]
    assert "xess, fsr21" in dx12["help"]
    assert sections["Upscalers"]["keys"][1]["choices"] == ["true", "false", "auto"]
    assert sections["FrameGen"]["keys"][0]["choices"] == [
        "nofg", "dlssg", "nukems", "fsrfg", "upscaler", "fsrfg30", "auto"]
    assert sections["FSR"]["keys"][0]["key"] == "Fsr4Update"
    # Aide en texte libre : pas de liste de choix
    assert sections["Spoofing"]["keys"][0]["choices"] is None


def test_schema_help_stops_at_blank_line():
    text = "[S]\n; ancienne aide\n\n; aide\nCle=1\n"
    assert mc.parse_optiscaler_schema(text)[0]["keys"][0]["help"] == "aide"


def test_model_values_maps_section_key_to_default():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    assert model["FSR"] == {"Fsr4Update": "false"}
    assert model["Upscalers"]["Dx12Upscaler"] == "auto"


# ------------------------------------------------------------------ fichier partiel

def test_partial_keeps_only_what_differs_in_model_order():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    values = {
        "FSR": {"Fsr4Update": "true"},                        # changé
        "Upscalers": {"Dx12Upscaler": "fsr31", "Dx11Upscaler": "false"},   # un seul changé
        "FrameGen": {"FGInput": "nofg", "FGOutput": "nofg"},  # rien : section absente
        "Autre": {"Clé": "1"},                                # hors modèle : gardée
    }
    text = mc.render_partial_ini(values, model)
    assert text == "[Upscalers]\nDx12Upscaler=fsr31\n\n[FSR]\nFsr4Update=true\n\n[Autre]\nClé=1\n"


def test_partial_empty_when_nothing_differs():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    assert mc.render_partial_ini({"FSR": {"Fsr4Update": "false"}}, model) == ""


def test_partial_parse_roundtrip_and_errors():
    parsed = mc.parse_partial_ini("; note\n[Upscalers]\nDx12Upscaler=fsr31\n")
    assert parsed == {"Upscalers": {"Dx12Upscaler": "fsr31"}}
    with pytest.raises(ValueError, match="hors d'une section"):
        mc.parse_partial_ini("Dx12Upscaler=fsr31\n")
    with pytest.raises(ValueError, match="en double"):
        mc.parse_partial_ini("[A]\nk=1\nk=2\n")
    with pytest.raises(ValueError, match="attendu"):
        mc.parse_partial_ini("[A]\nsans égal\n")
    with pytest.raises(ValueError, match="NUL"):
        mc.parse_partial_ini("[A]\x00\n")


def test_merged_partial_empty_unsets_and_explicit_values_stay():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    current = "[Upscalers]\nDx12Upscaler=fsr31\n"
    # Vide : la clé n'est plus réglée ici (la couche plus faible s'applique)
    text = mc.merged_partial(current, {"Upscalers": {"Dx12Upscaler": ""}, "FSR": {"Fsr4Update": "true"}}, model)
    assert text == "[FSR]\nFsr4Update=true\n"
    # Une valeur choisie reste écrite, même égale au modèle (remet auto par-dessus la machine)
    text = mc.merged_partial(current, {"Upscalers": {"Dx12Upscaler": "auto"}}, model)
    assert text == "[Upscalers]\nDx12Upscaler=auto\n"
    with pytest.raises(ValueError):
        mc.merged_partial("", {"A": {"k": "a=b"}}, model)


# ------------------------------------------------------------------ autorun (défauts)

def test_defaults_validation_matches_agent_rules():
    mc.check_defaults("DXVK=1\r\n# commentaire\nREM autre\n\nENV=A=1\n")
    for bad, message in [("pas une clé\n", "CLÉ=valeur"), ("A\x00=1\n", "NUL"),
                         ("1A=2\n", "CLÉ=valeur"), ("x" * (64 * 1024 + 1), "64 Kio")]:
        with pytest.raises(ValueError, match=message):
            mc.check_defaults(bad)


def test_defaults_values_keep_comments_order_and_unlisted_keys():
    current = "# réglages de salon\r\nDXVK=1\r\nCMD=jeu.exe\r\nVIRTUAL_DESKTOP=1280x720\r\n"
    out = mc.apply_defaults_values(current, {"DXVK": "0", "VIRTUAL_DESKTOP": "", "FSYNC": "1"})
    assert out == "# réglages de salon\r\nDXVK=0\r\nCMD=jeu.exe\r\nFSYNC=1\r\n"
    assert mc.defaults_values(out) == {"DXVK": "0", "CMD": "jeu.exe", "FSYNC": "1"}


def test_defaults_values_refuse_bad_key():
    with pytest.raises(ValueError, match="clé invalide"):
        mc.apply_defaults_values("", {"A B": "1"})


def test_presets_keep_ini_only_when_the_model_has_the_key():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    amd = next(p for p in mc.presets_for(model) if p["id"] == "perf-amd")
    # Sans matériel connu : pas de FSYNC (il faut fsync_ok)
    assert amd["values"] == {"FSR4": "1"}
    assert {(i["section"], i["key"]) for i in amd["ini"]} == {("Upscalers", "Dx12Upscaler"), ("FSR", "Fsr4Update")}
    # Sans modèle (machine sans OptiScaler) : aucune clé ini proposée
    assert all(p["ini"] == [] for p in mc.presets_for(None))


# ------------------------------------------------------------------ guide et profils

DECK = {"device": "deck", "vendors": ["amd"], "fsr4_ok": None, "dlss_ok": None, "fsync_ok": True, "confidence": "exact"}
RTX = {"device": "desktop", "vendors": ["nvidia"], "fsr4_ok": False, "dlss_ok": True, "fsync_ok": True,
       "confidence": "exact"}
GTX = {"device": "desktop", "vendors": ["nvidia"], "fsr4_ok": False, "dlss_ok": False, "fsync_ok": True,
       "confidence": "exact"}


def by_id(presets: list[dict], pid: str) -> dict:
    return next(p for p in presets if p["id"] == pid)


def test_guide_covers_every_form_key_with_valid_values():
    keys = [key for _, group in mc.GROUPS for key in group]
    assert set(keys) <= set(mc.GUIDE)
    fields = {"label", "what", "when", "default", "values", "advanced", "graphic"}
    for key in keys:
        assert fields <= set(mc.GUIDE[key]), key
        choices = KEY_HELP[key][1]
        for value in mc.GUIDE[key]["values"]:
            if choices:
                assert value in choices, (key, value)
        if mc.GUIDE[key]["default"] and choices:
            assert mc.GUIDE[key]["default"] in choices, key
    item = next(k for g in mc.keys_payload()["groups"] for k in g["keys"] if k["key"] == "NVAPI")
    assert item["label"] and item["default"] == "auto" and item["graphic"] is True
    assert item["values"]["auto"] and item["help"] and item["choices"][-1] == "0"


def test_proton_default_is_a_form_key_with_launcher_families():
    """PROTON_DEFAULT (lanceur, runners.go) : mêmes noms de famille que protonFamilyLatest."""
    item = next(k for g in mc.keys_payload()["groups"] for k in g["keys"] if k["key"] == "PROTON_DEFAULT")
    assert list(item["values"]) == ["GE-Proton", "proton-cachyos", "UMU-Proton"]
    assert item["default"] == "GE-Proton" and item["advanced"] is False
    assert Autorun.parse("PROTON_DEFAULT=UMU-Proton\n").unknown_keys() == []


def test_presets_with_deck_recommend_portable_and_fsync_when_known():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    presets = mc.presets_for(model, DECK)
    recommended = [p["id"] for p in presets if p["recommended"]]
    assert recommended == ["portable"]
    # Steam Deck : X11 (WAYLAND=0) ; sous Plasma Wayland, le pilote Wayland de Wine lit mal la dalle
    # tournée et le jeu s'ouvre en petite fenêtre (800×800).
    assert by_id(presets, "portable")["values"] == {"FSR": "1", "FSYNC": "1", "WAYLAND": "0"}
    assert by_id(presets, "perf-amd")["values"] == {"FSR4": "1", "FSYNC": "1"}
    # Sans matériel : aucun FSYNC, sauf compatibilité qui le met à 0 explicitement
    bare = mc.presets_for(model)
    assert all("FSYNC" not in p["values"] for p in bare if p["id"] != "compat")
    assert by_id(bare, "compat")["values"]["FSYNC"] == "0"
    assert not any(p["recommended"] for p in bare)
    # Autre portable ou machine inconnue : pilote d'affichage laissé au runner.
    assert "WAYLAND" not in by_id(bare, "portable")["values"]
    handheld = {**DECK, "device": "handheld"}
    assert "WAYLAND" not in by_id(mc.presets_for(model, handheld), "portable")["values"]


def test_presets_rtx_recommends_perf_nvidia_with_dlss():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    presets = mc.presets_for(model, RTX)
    assert [p["id"] for p in presets if p["recommended"]] == ["perf-nvidia"]
    nvidia = by_id(presets, "perf-nvidia")
    assert nvidia["available"] is True and nvidia["note"] == ""
    assert {"section": "Upscalers", "key": "Dx12Upscaler", "value": "dlss"} in nvidia["ini"]
    # Pas d'AMD sur cette machine : perf-amd est proposé mais indisponible
    amd = by_id(presets, "perf-amd")
    assert amd["available"] is False and amd["reason"] == "Aucune carte AMD sur ce client."


def test_presets_gtx_falls_back_to_fsr31_with_note():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    nvidia = by_id(mc.presets_for(model, GTX), "perf-nvidia")
    assert {"section": "Upscalers", "key": "Dx12Upscaler", "value": "fsr31"} in nvidia["ini"]
    assert "Pas de DLSS" in nvidia["note"] and nvidia["values"]["NVAPI"] == "1"


def test_presets_amd_without_fsr4_drops_fsr4_and_says_so():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    hardware = {"device": "desktop", "vendors": ["amd"], "fsr4_ok": False, "dlss_ok": None,
                "fsync_ok": True, "confidence": "exact"}
    presets = mc.presets_for(model, hardware)
    amd = by_id(presets, "perf-amd")
    assert "FSR4" not in amd["values"] and amd["values"]["FSYNC"] == "1"
    # Fsr4Update revient à la valeur du modèle, et la note le dit
    assert {"section": "FSR", "key": "Fsr4Update", "value": ""} in amd["ini"]     # retirée : valeur du modèle
    assert amd["note"] == "Pas de FSR 4 sur cette carte : FSR 3.1 seulement."
    # Pas de carte principale connue (gpu_main absent) : Standard, prudent
    assert [p["id"] for p in presets if p["recommended"]] == ["standard"]


def test_known_amd_card_without_fsr4_gets_performance_amd():
    # Radeon RX 6000 (RDNA 2), détection exacte, sans FSR 4 : Performance AMD (FSR 3.1, fsync)
    hardware = {"device": "pc", "vendors": ["amd"], "fsr4_ok": False, "dlss_ok": False, "fsync_ok": True,
                "confidence": "exact", "gpu_main": {"vendor": "amd", "device": "0x73BF", "integrated": False}}
    presets = mc.presets_for(None, hardware)
    assert [p["id"] for p in presets if p["recommended"]] == ["perf-amd"]


def test_known_gtx_gets_performance_nvidia():
    presets = mc.presets_for(None, {**GTX, "confidence": "exact", "gpu_main": {"vendor": "nvidia"}})
    assert [p["id"] for p in presets if p["recommended"]] == ["perf-nvidia"]


def test_framegen_is_an_addon_not_a_profile():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    addon = by_id(mc.presets_for(model), "framegen")
    assert addon["addon"] is True and addon["recommended"] is False
    assert {"section": "FrameGen", "key": "FGInput", "value": "fsrfg"} in addon["ini"]
    assert all(not p["addon"] for p in mc.presets_for(model) if p["id"] != "framegen")


def test_match_empty_file_is_standard_exact():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    match = mc.match_profile({}, {}, mc.presets_for(model), model)
    assert match == {"id": "standard", "label": "Standard", "exact": True, "gaps": [], "addons": []}


def test_match_perf_nvidia_values_are_exact():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    match = mc.match_profile({"NVAPI": "1"}, {"Upscalers": {"Dx12Upscaler": "dlss"}}, mc.presets_for(model), model)
    assert match["id"] == "perf-nvidia" and match["exact"] is True and match["gaps"] == []


def test_match_perf_nvidia_with_virtual_desktop_has_one_gap():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    match = mc.match_profile({"NVAPI": "1", "VIRTUAL_DESKTOP": "1920x1080"},
                             {"Upscalers": {"Dx12Upscaler": "dlss"}}, mc.presets_for(model), model)
    assert match["id"] == "perf-nvidia" and match["exact"] is False
    assert match["gaps"] == [{"key": "VIRTUAL_DESKTOP", "label": "Bureau virtuel Wine",
                              "expected": "non réglé", "actual": "1920 × 1080"}]


def test_match_uses_env_override_over_the_file():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    presets = mc.presets_for(model)
    ini = {"Upscalers": {"Dx12Upscaler": "dlss"}}
    file_values = {"NVAPI": "0"}
    file_match = mc.match_profile(file_values, ini, presets, model)
    assert file_match["id"] == "perf-nvidia" and file_match["exact"] is False
    assert file_match["gaps"][0]["key"] == "NVAPI"
    effective = mc.effective_values(file_values, {"WSQUASHFS_NVAPI": "1", "WSQUASHFS_CMD": "x", "PATH": "/bin"})
    assert effective == {"NVAPI": "1"}      # seules les clés qui ont une variable côté lanceur
    assert mc.match_profile(effective, ini, presets, model)["exact"] is True


def test_match_reports_addon_when_its_ini_values_match():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    presets = mc.presets_for(model)
    fg = {"FrameGen": {"FGInput": "fsrfg", "FGOutput": "fsrfg"}}
    assert mc.match_profile({}, fg, presets, model)["addons"] == ["framegen"]
    assert mc.match_profile({}, {}, presets, model)["addons"] == []
    # Sans modèle, le module n'a aucun réglage : il ne compte pas comme appliqué
    assert mc.match_profile({}, fg, mc.presets_for(None), None)["addons"] == []


def test_keys_payload_groups_exclude_per_image_keys():
    payload = mc.keys_payload()
    keys = [k["key"] for g in payload["groups"] for k in g["keys"]]
    assert "OPTISCALER" in keys and "FSR4" in keys and "ENV" in keys
    assert not set(keys) & set(payload["excluded"])
    assert {"CMD", "DIR", "GAME_VERSION", "SAVEDIR", "SAVEFILES", "PRE", "ATTACH", "ATTACH_PROCESS"} == set(payload["excluded"])


# ------------------------------------------------------------------ plateformes

def test_platform_folders_only_systems_with_images(tmp_path, monkeypatch):
    roms = tmp_path / "roms"
    (roms / "win").mkdir(parents=True)
    (roms / "win" / "jeu.wsquashfs").write_bytes(b"x")
    (roms / "win" / ".defaults.autorun").write_text("DXVK=1\n")
    (roms / "win" / ".optiscaler.ini").write_text("[FSR]\nFsr4Update=true\n")
    (roms / "vide").mkdir()
    (roms / "vide" / ".defaults.autorun").write_text("DXVK=1\n")
    monkeypatch.setattr(deps.settings, "roms_dirs", [str(roms)])
    folders = mc.platform_folders(deps.settings)
    assert [f["id"] for f in folders] == ["win"]
    assert folders[0]["path"] == str(roms / "win")
    # Les fichiers de réglages ne sont jamais pris pour des images
    assert scan._find_images([str(roms)], 3) == [(roms / "win" / "jeu.wsquashfs", "win")]


def test_layer_write_checks_sha_and_deletes_when_empty(tmp_path):
    path = tmp_path / ".defaults.autorun"
    assert mc.read_layer(path) == ("", None)
    assert mc.write_layer(path, "DXVK=1\n") == sha("DXVK=1\n")
    text, current = mc.read_layer(path)
    assert text == "DXVK=1\n" and current == sha("DXVK=1\n")
    mc.check_sha(current, current)
    with pytest.raises(ConfigConflict):
        mc.check_sha(sha("autre"), current)
    assert mc.write_layer(path, "  \n") is None and not path.exists()


def test_diff_is_empty_when_nothing_changes():
    assert mc.diff_text("A=1\n", "A=1\n") == ""
    assert "-A=1" in mc.diff_text("A=1\n", "A=2\n") and "+A=2" in mc.diff_text("A=1\n", "A=2\n")


# ------------------------------------------------------------------ routes plateforme

@pytest.fixture
def platform(tmp_path, monkeypatch):
    roms = tmp_path / "roms"
    (roms / "win").mkdir(parents=True)
    (roms / "win" / "jeu.wsquashfs").write_bytes(b"x")
    monkeypatch.setattr(deps.settings, "roms_dirs", [str(roms)])
    monkeypatch.setattr(deps.settings, "password", "")
    monkeypatch.setattr(deps.settings, "mode", "connecte")       # page Configuration : mode connecté seulement
    return TestClient(main.app, headers={"x-wsfs-token": ""}), roms / "win"


def test_platform_defaults_written_from_form_and_preview_writes_nothing(platform):
    client, folder = platform
    body = {"values": {"DXVK": "0", "NVAPI": "1"}, "base_sha": None}
    preview = client.put("/api/config/folders/win/defaults?preview=1", json=body).json()
    assert preview["before"] == "" and "NVAPI=1" in preview["after"] and "+DXVK=0" in preview["diff"]
    assert not (folder / ".defaults.autorun").exists()

    done = client.put("/api/config/folders/win/defaults", json=body)
    assert done.status_code == 200
    written = (folder / ".defaults.autorun").read_bytes().decode()     # CRLF, comme un autorun Windows
    assert written == preview["after"]
    assert done.json() == {"sha": sha(written)}

    detail = client.get("/api/config/folders/win").json()
    assert detail["defaults"]["values"] == {"DXVK": "0", "NVAPI": "1"}
    assert detail["defaults"]["sha"] == sha(written)
    assert detail["folder"]["id"] == "win"


def test_platform_conflict_when_file_changed_since_read(platform):
    client, folder = platform
    (folder / ".defaults.autorun").write_text("DXVK=1\n")
    stale = client.put("/api/config/folders/win/defaults", json={"values": {"DXVK": "0"}, "base_sha": sha("ancien\n")})
    assert stale.status_code == 409
    assert (folder / ".defaults.autorun").read_text() == "DXVK=1\n"


def test_platform_refuses_invalid_text_and_missing_body(platform):
    client, folder = platform
    bad = client.put("/api/config/folders/win/defaults", json={"text": "pas une clé\n", "base_sha": None})
    assert bad.status_code == 422 and "CLÉ=valeur" in bad.json()["detail"]
    both = client.put("/api/config/folders/win/defaults", json={"text": "A=1\n", "values": {}, "base_sha": None})
    assert both.status_code == 422
    assert not (folder / ".defaults.autorun").exists()


def test_unknown_platform_is_404_and_free_paths_are_never_used(platform):
    client, _ = platform
    assert client.get("/api/config/folders/../../etc").status_code == 404
    assert client.get("/api/config/folders/inconnu").status_code == 404
    assert client.put("/api/config/folders/inconnu/optiscaler", json={"text": "", "base_sha": None}).status_code == 404


def test_platform_optiscaler_partial_and_empty_deletes(platform, monkeypatch):
    client, folder = platform
    monkeypatch.setattr(clients_svc, "machine_rows", lambda settings: [])     # pas de modèle de référence
    values = {"FSR": {"Fsr4Update": "true"}}
    done = client.put("/api/config/folders/win/optiscaler", json={"values": values, "base_sha": None})
    assert done.status_code == 200
    assert (folder / ".optiscaler.ini").read_text() == "[FSR]\nFsr4Update=true\n"
    detail = client.get("/api/config/folders/win").json()
    assert detail["optiscaler"]["reference"] is False
    assert detail["optiscaler"]["sections"][0]["keys"][0]["override"] is True
    removed = client.put("/api/config/folders/win/optiscaler",
                         json={"text": "", "base_sha": done.json()["sha"]})
    assert removed.status_code == 200 and not (folder / ".optiscaler.ini").exists()


# ------------------------------------------------------------------ routes machine (faux agent)

class FakeHost:
    """Agent en mémoire : mêmes réponses que /v1/config et ses PUT (sha, conflit)."""

    def __init__(self):
        self.files: dict[str, str | None] = {}
        self.template = TEMPLATE
        self.env: dict[str, str] = {}
        self.writes: list[tuple[str, str]] = []
        self.games_dir = ""
        self.roms: list[str] = []

    def info(self) -> dict:
        return {"games_dir": self.games_dir, "roms": self.roms}

    def config(self, timeout: float = 30) -> dict:
        d, o = self.files["defaults"], self.files["optiscaler"]
        return {
            "gpu": {"nvidia": False, "amd": True},
            "defaults": {"path": "~/.config/wsquashfs/defaults.autorun", "text": d or "",
                         "sha": sha(d) if d else None},
            "optiscaler": {"installed": True, "version": "0.7.9", "template": self.template,
                           "overrides": {"path": "~/.config/wsquashfs/optiscaler.ini", "text": o or "",
                                         "sha": sha(o) if o else None}},
            "env": dict(self.env),
        }

    def _put(self, key: str, text: str, base_sha: str | None) -> dict:
        current = self.files[key]
        if (sha(current) if current else None) != base_sha:
            raise ConfigConflict("fichier modifié entre-temps : recharger")
        self.writes.append((key, text))
        self.files[key] = text or None
        return {"sha": sha(text) if text else None}

    def config_defaults_put(self, text: str, base_sha: str | None) -> dict:
        return self._put("defaults", text, base_sha)

    def config_optiscaler_put(self, text: str, base_sha: str | None) -> dict:
        return self._put("optiscaler", text, base_sha)


@pytest.fixture
def machine(monkeypatch):
    fake = FakeHost()
    fake.files = {"defaults": "DXVK=1\n", "optiscaler": None}
    fake.env = {"WSQUASHFS_FSR4": "0"}
    rows = [{"id": "salon", "name": "Salon", "kind": "saved", "url": "https://x", "fingerprint": "", "removable": True, "icon": None}]
    monkeypatch.setattr(clients_svc, "machine_rows", lambda settings: rows)
    monkeypatch.setattr(clients_svc, "open_machine", lambda settings, machine_id, timeout=3600: fake)
    monkeypatch.setattr(deps.settings, "password", "")
    monkeypatch.setattr(deps.settings, "mode", "connecte")       # page Configuration : mode connecté seulement
    return fake, TestClient(main.app, headers={"x-wsfs-token": ""})


def test_machine_detail_shows_defaults_schema_and_env_warning(machine):
    _, client = machine
    body = client.get("/api/config/machines/salon").json()
    assert body["machine"]["name"] == "Salon" and body["gpu"]["amd"] is True
    assert body["defaults"]["values"] == {"DXVK": "1"}
    assert body["optiscaler"]["installed"] is True
    keys = {s["name"]: s["keys"] for s in body["optiscaler"]["sections"]}
    assert keys["Upscalers"][0]["choices"][-1] == "auto"
    assert body["env"] == [{"key": "FSR4", "var": "WSQUASHFS_FSR4"}]
    amd = next(p for p in body["presets"] if p["id"] == "perf-amd")
    assert {"section": "FSR", "key": "Fsr4Update", "value": "true"} in amd["ini"]
    # Pas de matériel détecté pour l'instant : aucun profil conseillé, profil actuel = standard
    # Agent sans `hardware` : détection partielle (gpu seul), FSR 4 à vérifier, Standard conseillé
    assert body["hardware"]["confidence"] == "guess" and body["hardware"]["fsr4_ok"] is None
    assert [p["id"] for p in body["presets"] if p["recommended"]] == ["standard"]
    assert body["profile"]["id"] == "standard" and body["profile"]["exact"] is True
    assert client.get("/api/config/machines/inconnu").status_code == 404


def test_machine_defaults_put_from_form_keeps_unlisted_lines(machine):
    fake, client = machine
    fake.files["defaults"] = "# salon\nDXVK=1\nCMD=jeu.exe\n"
    base = sha(fake.files["defaults"])
    preview = client.put("/api/config/machines/salon/defaults?preview=1",
                         json={"values": {"DXVK": "0", "NVAPI": "1"}, "base_sha": base}).json()
    assert preview["after"] == "# salon\nDXVK=0\nCMD=jeu.exe\nNVAPI=1\n"
    assert fake.writes == []                                              # aperçu : rien écrit
    done = client.put("/api/config/machines/salon/defaults",
                      json={"values": {"DXVK": "0", "NVAPI": "1"}, "base_sha": base})
    assert done.status_code == 200 and done.json()["sha"] == sha(fake.files["defaults"])
    assert "CMD=jeu.exe" in fake.files["defaults"] and fake.writes[-1][0] == "defaults"


def test_machine_put_conflict_is_409_and_nothing_written(machine):
    fake, client = machine
    response = client.put("/api/config/machines/salon/defaults", json={"text": "A=1\n", "base_sha": sha("autre\n")})
    assert response.status_code == 409
    assert fake.writes == []


def test_machine_optiscaler_put_writes_only_changes(machine):
    fake, client = machine
    values = {"Upscalers": {"Dx12Upscaler": "fsr31"}, "FSR": {"Fsr4Update": ""}}     # vide : non réglé ici
    done = client.put("/api/config/machines/salon/optiscaler", json={"values": values, "base_sha": None})
    assert done.status_code == 200
    assert fake.files["optiscaler"] == "[Upscalers]\nDx12Upscaler=fsr31\n"


def test_machine_optiscaler_invalid_text_is_422(machine):
    fake, client = machine
    response = client.put("/api/config/machines/salon/optiscaler", json={"text": "Dx12Upscaler=fsr31\n", "base_sha": None})
    assert response.status_code == 422 and "section" in response.json()["detail"]
    assert fake.writes == []


def test_machines_list_tolerates_unreachable_agent(machine, monkeypatch):
    from app.services.agent import AgentUnreachable

    def down(settings, machine_id, timeout=3600):
        raise AgentUnreachable("agent injoignable (test)")

    _, client = machine
    monkeypatch.setattr(clients_svc, "open_machine", down)
    row = client.get("/api/config/machines").json()["machines"][0]
    assert row["id"] == "salon" and row["optiscaler"] is None and "injoignable" in row["error"]


def test_machines_list_without_probe_opens_no_agent(machine, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("agent interrogé")

    _, client = machine
    monkeypatch.setattr(clients_svc, "open_machine", forbidden)
    assert client.get("/api/config/machines?probe=false").json() == {
        "machines": [{"id": "salon", "name": "Salon", "kind": "saved"}]}


def test_old_agent_answers_404_and_gets_the_update_message():
    response = httpx.Response(404, text="404 page not found")
    error = AgentHost._config_error(object.__new__(AgentHost), response)
    assert str(error) == "lanceur trop ancien sur ce client : le mettre à jour"


def test_machine_detail_profile_uses_env_override_and_hardware(machine, monkeypatch):
    from app.routes import config as routes_config

    fake, client = machine
    monkeypatch.setattr(routes_config, "_hardware", lambda cfg, row: RTX)
    fake.env = {"WSQUASHFS_NVAPI": "1", "WSQUASHFS_FSYNC": "0"}   # FSYNC n'a pas de variable : ignorée
    fake.files["defaults"] = "FSYNC=1\n"
    fake.files["optiscaler"] = "[Upscalers]\nDx12Upscaler=dlss\n"
    body = client.get("/api/config/machines/salon").json()
    assert body["hardware"] == RTX
    assert [p["id"] for p in body["presets"] if p["recommended"]] == ["perf-nvidia"]
    assert body["profile"] == {"id": "perf-nvidia", "label": "Performance NVIDIA", "exact": True,
                               "gaps": [], "addons": []}


STREAM_RTX = {**RTX, "device": "stream"}


def test_streaming_recommended_for_a_steambox_with_reflex_and_dlss():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    presets = mc.presets_for(model, STREAM_RTX)
    assert [p["id"] for p in presets if p["recommended"]] == ["streaming"]
    stream = by_id(presets, "streaming")
    assert stream["values"] == {"FSYNC": "1", "FSR": "0", "VKREFLEX": "1"}
    assert {"section": "Upscalers", "key": "Dx12Upscaler", "value": "dlss"} in stream["ini"]
    assert "latence" in stream["note"]


def test_streaming_without_nvidia_nor_fsync_keeps_only_fsr_off():
    stream = by_id(mc.presets_for(None, {"device": "stream", "vendors": ["amd"], "fsr4_ok": True,
                                          "dlss_ok": False, "fsync_ok": False, "confidence": "exact"}), "streaming")
    assert stream["values"] == {"FSR": "0"} and stream["available"] is True


def test_profile_applied_before_full_detection_stays_recognised():
    # SteamBox : Streaming appliqué quand l'agent ne décrivait pas encore le matériel (VKREFLEX=1, FSR=0) ;
    # avec RTX et fsync, le profil adapté ajoute FSYNC et DLSS : deux écarts, contre un pour Standard.
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    presets = mc.presets_for(model, STREAM_RTX)
    match = mc.match_profile({"VKREFLEX": "1", "FSR": "0"}, {}, presets, model)
    assert match["id"] == "streaming" and match["exact"] is False
    assert {gap["key"] for gap in match["gaps"]} == {"FSYNC", "Upscalers.Dx12Upscaler"}


def test_streaming_written_without_nvidia_is_recognised():
    # Plateforme win (21/12) : Streaming sans carte NVIDIA n'écrit que FSR=0, qui est aussi le défaut du
    # lanceur ; écrit dans le fichier, il distingue Streaming de Standard (qui n'écrit rien).
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    presets = mc.presets_for(model)
    match = mc.match_profile({"FSR": "0"}, {"Upscalers": {"Dx12Upscaler": "auto"}}, presets, model)
    assert match["id"] == "streaming" and match["exact"] is True


def test_untouched_configuration_stays_standard():
    model = mc.model_values(mc.parse_optiscaler_schema(TEMPLATE))
    match = mc.match_profile({}, {}, mc.presets_for(model, STREAM_RTX), model)
    assert match["id"] == "standard" and match["exact"] is True


def test_config_request_keeps_a_short_connect_timeout():
    # Client éteint ou en veille : la page Configuration n'attend pas le délai complet pour la connexion
    from app.services import agent as agent_mod

    seen = {}
    host = object.__new__(AgentHost)
    host._client_id = "m"

    class Client:
        def request(self, method, path, headers=None, timeout=None, **kwargs):
            seen["timeout"] = timeout
            return httpx.Response(200, json={}, request=httpx.Request(method, "https://x" + path))

    host.client = Client()
    host.settings = None
    host._head = dict
    host.config(timeout=30)
    assert seen["timeout"].connect == agent_mod.CONFIG_CONNECT and seen["timeout"].read == 30


# ------------------------------------------------------------------ anciens noms (_defaults.autorun)

def test_layer_path_renames_the_old_visible_name(tmp_path):
    (tmp_path / "_defaults.autorun").write_text("DXVK=0\n")
    path = mc.layer_path(tmp_path, mc.DEFAULTS_FILE)
    assert path == tmp_path / ".defaults.autorun" and path.read_text() == "DXVK=0\n"
    assert not (tmp_path / "_defaults.autorun").exists()
    assert mc.layer_path(tmp_path, mc.OPTI_FILE) == tmp_path / ".optiscaler.ini"      # rien à renommer


def test_layer_path_keeps_the_hidden_file_when_both_exist(tmp_path):
    (tmp_path / "_optiscaler.ini").write_text("ancien\n")
    (tmp_path / ".optiscaler.ini").write_text("nouveau\n")
    assert mc.layer_path(tmp_path, mc.OPTI_FILE).read_text() == "nouveau\n"
    assert (tmp_path / "_optiscaler.ini").read_text() == "ancien\n"          # jamais effacé sans le dire


def test_layer_path_reads_the_old_name_when_it_cannot_be_renamed(tmp_path, monkeypatch):
    old = tmp_path / "_defaults.autorun"
    old.write_text("DXVK=0\n")

    def refuse(self, target):
        raise PermissionError("lecture seule")

    monkeypatch.setattr(type(old), "rename", refuse)
    assert mc.layer_path(tmp_path, mc.DEFAULTS_FILE) == old


def test_platform_routes_move_the_old_files_to_hidden_names(platform):
    client, folder = platform
    (folder / "_defaults.autorun").write_text("DXVK=0\n")
    (folder / "_optiscaler.ini").write_text("[FSR]\nFsr4Update=true\n")
    listed = client.get("/api/config/folders").json()["folders"][0]
    assert listed["defaults"] and listed["optiscaler"]
    view = client.get("/api/config/folders/win").json()
    assert view["defaults"]["path"].endswith("/.defaults.autorun")
    assert sorted(p.name for p in folder.iterdir()) == [".defaults.autorun", ".optiscaler.ini", "jeu.wsquashfs"]


def test_platform_profiles_follow_the_hardware_of_the_chosen_machine(machine, platform, monkeypatch):
    # Plateforme win vue avec SteamBox (RTX, 21/12) : Streaming avec Reflex et DLSS, comme sur la page de
    # la machine ; sans machine choisie, profils génériques (FSR coupé seulement).
    from app.routes import config as routes_config

    monkeypatch.setattr(routes_config, "_hardware", lambda cfg, row: STREAM_RTX)
    monkeypatch.setattr(clients_svc, "find_machine", lambda settings, machine_id: {"id": machine_id, "icon": None})
    client, folder = platform
    (folder / ".defaults.autorun").write_text("FSR=0\n")
    body = client.get("/api/config/folders/win?machine=salon").json()
    stream = by_id(body["presets"], "streaming")
    assert stream["values"]["VKREFLEX"] == "1" and stream["recommended"] is True
    # FSR=0 seul (Streaming générique écrit avant la correction) : Reflex et DLSS manquent, Standard est plus proche
    assert body["profile"]["id"] == "standard"
    (folder / ".defaults.autorun").write_text("FSR=0\nFSYNC=1\nVKREFLEX=1\n")
    (folder / ".optiscaler.ini").write_text("[Upscalers]\nDx12Upscaler=dlss\n")
    body = client.get("/api/config/folders/win?machine=salon").json()
    assert body["profile"]["id"] == "streaming" and body["profile"]["exact"] is True
    generic = by_id(client.get("/api/config/folders/win").json()["presets"], "streaming")
    assert "VKREFLEX" not in generic["values"]


def test_machine_detail_lists_the_platforms_it_reads(machine, platform):
    # SteamBox (dossier « roms », structure Batocera) : toutes les plateformes ; aibox et le Deck (Games,
    # installent dans non-steam) : aucune ; seul games_dir connu : la plateforme de ce nom ; rien : None.
    fake, client = machine
    _, folder = platform
    other = folder.parent / "adrenaline"
    other.mkdir()
    (other / "Jeu PSP.wsquashfs").write_bytes(b"x")
    fake.roms, fake.games_dir = ["/userdata/roms/"], "/userdata/roms/win"
    assert client.get("/api/config/machines/salon").json()["platforms"] == ["adrenaline", "win"]
    fake.roms, fake.games_dir = ["/home/default/Games"], "/home/default/Games/non-steam"
    assert client.get("/api/config/machines/salon").json()["platforms"] == []
    fake.roms, fake.games_dir = [], "/data/win/"
    assert client.get("/api/config/machines/salon").json()["platforms"] == ["win"]
    fake.games_dir = ""
    assert client.get("/api/config/machines/salon").json()["platforms"] is None


def test_platforms_are_the_systems_of_settings_even_unticked(tmp_path, monkeypatch):
    # Réglages › Bibliothèque n'affiche que win ; adrenaline, décoché, reste une plateforme réglable :
    # cocher un dossier ne fait que l'afficher dans la Bibliothèque. Même liste que « Réglages ».
    roms = tmp_path / "roms"
    for system in ("win", "adrenaline"):
        (roms / system).mkdir(parents=True)
        (roms / system / "jeu.wsquashfs").write_bytes(b"x")
    (roms / "vide").mkdir()
    monkeypatch.setattr(deps.settings, "roms_roots", [str(roms)])
    monkeypatch.setattr(deps.settings, "roms_dirs", [str(roms / "win")])
    assert [f["id"] for f in mc.platform_folders(deps.settings)] == ["adrenaline", "win"]
    assert [s["name"] for s in mc.library_systems(deps.settings)] == ["adrenaline", "win"]
