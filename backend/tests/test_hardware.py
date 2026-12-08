"""Classement du matériel (app.services.hardware) : cartes, modèles DMI, anciens agents."""

from __future__ import annotations

from app.services.hardware import classify


def _hw(gpus: list[dict], machine: dict | None = None, fsync: bool = True) -> dict:
    """Configuration d'un agent 13+ avec `hardware` seul."""
    return {
        "hardware": {
            "gpus": gpus,
            "machine": machine or {"vendor": "", "product": ""},
            "fsync": fsync,
            "components": {"dxvk_nvapi": False, "vkreflex": False},
        }
    }


def _gpu(vendor: str, device: str, integrated: bool = False, name: str = "") -> dict:
    return {"vendor": vendor, "device": device, "name": name, "integrated": integrated}


STEAM_DECK_OLED = {"vendor": "Valve", "product": "Galileo"}


def test_steam_deck_oled_exacte():
    out = classify(_hw([_gpu("amd", "0x1435", integrated=True)], STEAM_DECK_OLED))
    assert out is not None
    assert out["confidence"] == "exact"
    assert out["device"] == "deck"
    assert out["machine"] == "Steam Deck OLED"
    assert out["fsr4_ok"] is False
    assert out["fsync_ok"] is True
    assert out["gpu_main"]["family"] == "Steam Deck OLED (Sephiroth)"
    assert "Steam Deck OLED" in out["summary"]
    assert "fsync" in out["summary"]


def test_rx_9070_bureau_fsr4():
    out = classify(_hw([_gpu("amd", "0x7550")]))
    assert out["device"] == "pc"
    assert out["machine"] == ""
    assert out["fsr4_ok"] is True
    assert out["gpu_main"]["family"] == "Radeon RX 9000 (RDNA 4)"


def test_rx_7800_xt_fsr4():
    out = classify(_hw([_gpu("amd", "0x747E")]))
    assert out["fsr4_ok"] is True and out["gpu_main"]["family"] == "Radeon RX 7000 (RDNA 3)"


def test_rx_6800_sans_fsr4():
    out = classify(_hw([_gpu("amd", "0x73BF")]))
    assert out["fsr4_ok"] is False


def test_gtx_1080_sans_dlss():
    out = classify(_hw([_gpu("nvidia", "0x1B80")]))
    assert out["dlss_ok"] is False
    assert out["gpu_main"]["family"] == "GeForce GTX 10 ou plus ancienne"


def test_rtx_4070_dlss():
    out = classify(_hw([_gpu("nvidia", "0x2786")]))
    assert out["dlss_ok"] is True
    assert out["gpus"][0]["family"] == "GeForce RTX 40 (Ada)"


def test_portable_hybride_carte_dediee_principale():
    out = classify(_hw([
        _gpu("amd", "0x15BF", integrated=True),
        _gpu("nvidia", "0x28E0"),
    ]))
    assert out["gpu_main"]["vendor"] == "nvidia"
    assert out["gpu_main"]["integrated"] is False
    assert out["vendors"] == ["amd", "nvidia"]
    assert out["dlss_ok"] is True


def test_intel_seul():
    out = classify(_hw([_gpu("intel", "0x9A49", integrated=True)]))
    assert out["vendors"] == ["intel"]
    assert out["fsr4_ok"] is False
    assert out["dlss_ok"] is False


def test_rog_ally_dmi_handheld():
    out = classify(_hw([_gpu("amd", "0x15BF", integrated=True)],
                       {"vendor": "ASUSTeK COMPUTER INC.", "product": "RC71L"}))
    assert out["device"] == "handheld"
    assert out["machine"] == "ROG Ally"


def test_ancien_agent_guess_steamdeck():
    out = classify({"gpu": {"amd": True, "nvidia": False}}, icon="steamdeck")
    assert out["confidence"] == "guess"
    assert out["device"] == "deck"
    assert out["machine"] == "Steam Deck"
    assert out["fsr4_ok"] is None
    assert out["dlss_ok"] is False
    assert out["vendors"] == ["amd"]
    assert out["gpus"] == []
    assert out["gpu_main"] is None
    assert "détection partielle : lanceur à mettre à jour" in out["summary"]


def test_cfg_none_donne_none():
    assert classify(None) is None


def test_cfg_sans_gpu_ni_hardware_donne_none():
    assert classify({"env": {}}) is None


def test_nvidia_id_inconnu_dlss_none():
    out = classify(_hw([_gpu("nvidia", "0x3000")]))
    assert out["dlss_ok"] is None
    assert out["gpu_main"]["family"] == "NVIDIA"


def test_identifiant_vide_sans_capacite():
    out = classify(_hw([_gpu("amd", "")]))
    assert out["fsr4_ok"] is None
    assert out["gpu_main"]["family"] == ""


def test_steambox_par_son_icone_machine_de_streaming():
    # SteamBox : trois cartes NVIDIA, aucun modèle DMI ; seule l'icône du client la distingue d'un PC
    cfg = _hw([_gpu("nvidia", "0x2786"), _gpu("nvidia", "0x2786"), _gpu("nvidia", "0x2786")])
    out = classify(cfg, "steambox")
    assert out["device"] == "stream" and out["machine"] == "SteamBox (streaming)"
    assert out["summary"].startswith("SteamBox (streaming) · ") and out["dlss_ok"] is True
    assert classify(cfg, None)["device"] == "pc"
    # Agent ancien : même repli
    assert classify({"gpu": {"nvidia": True, "amd": False}}, "steambox")["device"] == "stream"


def test_icone_steambox_ne_remplace_pas_un_steam_deck():
    cfg = _hw([_gpu("amd", "0x1435", integrated=True)], STEAM_DECK_OLED)
    assert classify(cfg, "steambox")["device"] == "deck"


def test_strix_halo_is_named_and_has_fsr4():
    out = classify({"hardware": {"gpus": [{"vendor": "amd", "device": "0x1586"}], "fsync": True}})
    assert out["fsr4_ok"] is True and "Strix Halo" in out["summary"]
