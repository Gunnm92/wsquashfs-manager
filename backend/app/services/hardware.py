"""Classement du matériel de la machine de jeu, pour le manager.

Deux sources, par ordre de confiance :

- `cfg["hardware"]` (agent 13 et plus) : cartes DRM, modèle DMI, noyau, composants. Résultat « exact ».
- `cfg["gpu"]` seul (agent 12 et plus anciens) : fournisseurs présents, sans modèle. Résultat « guess ».

Les capacités (FSR 4, DLSS) se déduisent de l'identifiant PCI du modèle, rangé par génération : les
plages sont établies à partir des identifiants PCI publics de chaque génération. Elles sont à
compléter au besoin. Un identifiant inconnu ne débloque jamais une recommandation : la capacité
reste None (« on ne sait pas ») et ne passe jamais à True.
"""

from __future__ import annotations

# (début, fin, famille, capacité) : bornes incluses, identifiants PCI du modèle.
# AMD : capacité = FSR 4, à partir de RDNA 3 (RX 7000, GPU intégrés RDNA 3 / 3.5) ; un identifiant absent de la
# table et sous 0x7550 est une génération plus ancienne, sans FSR 4 (voir _amd_capability).
AMD_IDS: tuple[tuple[int, int, str, bool | None], ...] = (
    (0x163F, 0x163F, "Steam Deck (Van Gogh)", False),
    (0x1435, 0x1435, "Steam Deck OLED (Sephiroth)", False),
    (0x1114, 0x1114, "Radeon 840M / 860M (Krackan Point, RDNA 3.5)", True),
    (0x150E, 0x150E, "Radeon 880M / 890M (Strix Point, RDNA 3.5)", True),
    (0x1586, 0x1586, "Radeon 8050S / 8060S (Strix Halo, RDNA 3.5)", True),
    (0x15BF, 0x15BF, "Radeon 760M / 780M (Phoenix, RDNA 3)", True),
    (0x15C8, 0x15C8, "Radeon 740M (Phoenix 2, RDNA 3)", True),
    (0x7440, 0x749F, "Radeon RX 7000 (RDNA 3)", True),
    (0x7550, 0x75BF, "Radeon RX 9000 (RDNA 4)", True),
)
AMD_FSR4_FLOOR = 0x7550
AMD_FSR4_CEIL = 0x75BF

# NVIDIA : capacité = DLSS (réseau de neurones, RTX seulement).
NVIDIA_IDS: tuple[tuple[int, int, str, bool | None], ...] = (
    (0x0000, 0x1DFF, "GeForce GTX 10 ou plus ancienne", False),
    (0x1E00, 0x1F7F, "GeForce RTX 20 (Turing)", True),
    (0x1F80, 0x1FFF, "GeForce GTX 16 (Turing)", False),
    (0x2180, 0x21FF, "GeForce GTX 16 (Turing)", False),
    (0x2200, 0x25FF, "GeForce RTX 30 (Ampere)", True),
    (0x2680, 0x28FF, "GeForce RTX 40 (Ada)", True),
    (0x2B80, 0x2FFF, "GeForce RTX 50 (Blackwell)", True),
)

# Modèles DMI : (sous-chaîne en minuscules, libellé). La comparaison se fait sur product_name.
HANDHELD_PRODUCTS: tuple[tuple[str, str], ...] = (
    ("rog ally", "ROG Ally"),
    ("rc71l", "ROG Ally"),
    ("rc72l", "ROG Ally"),
    ("83e1", "Legion Go"),
    ("83l3", "Legion Go S"),
    ("83n6", "Legion Go S"),
    ("83q2", "Legion Go S"),
    ("83q3", "Legion Go S"),
    ("claw", "MSI Claw"),
)
# Fabricants de consoles portables dont tout le modèle est une portable.
HANDHELD_VENDORS: tuple[str, ...] = ("gpd", "ayaneo", "ayn", "one-netbook")

# Fournisseur DMI → (produit, libellé) pour la Steam Deck.
STEAM_DECK_PRODUCTS: dict[str, str] = {
    "jupiter": "Steam Deck LCD",
    "galileo": "Steam Deck OLED",
}


def _parse_id(text: object) -> int | None:
    """Identifiant PCI hexadécimal → entier ; vide ou invalide → None."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return int(text.strip(), 16)
    except ValueError:
        return None


def _lookup(table: tuple[tuple[int, int, str, bool | None], ...], value: int | None) -> tuple[str, bool | None] | None:
    """Première entrée de la table dont la plage contient `value`, sinon None."""
    if value is None:
        return None
    for start, end, family, capability in table:
        if start <= value <= end:
            return family, capability
    return None


def _amd_capability(value: int | None) -> tuple[str, bool | None]:
    """Famille et FSR 4 d'une carte AMD."""
    hit = _lookup(AMD_IDS, value)
    if hit is not None:
        return hit
    if value is None:
        return "", None
    # Absent de la table et sous RDNA 4 : génération plus ancienne que RDNA 3 (les RDNA 3 sont dans la table).
    if value < AMD_FSR4_FLOOR:
        return "Radeon", False
    return "Radeon", None


def _gpu_capability(vendor: str, device: str, name: str) -> tuple[str, bool | None]:
    """Famille (libellé) et capacité (FSR 4 pour AMD, DLSS pour NVIDIA) d'une carte."""
    value = _parse_id(device)
    if vendor == "amd":
        family, capability = _amd_capability(value)
    elif vendor == "nvidia":
        hit = _lookup(NVIDIA_IDS, value)
        family, capability = hit if hit is not None else ("NVIDIA", None)
    elif vendor == "intel":
        family, capability = "Intel", None
    else:
        family, capability = "", None
    # Le nom remonté par le pilote, s'il existe, est plus parlant que la table.
    if name:
        family = name
    return family, capability


def _best(values: list[bool | None]) -> bool | None:
    """True si une carte le permet, sinon False si une carte ne le permet pas, sinon None."""
    if any(v is True for v in values):
        return True
    if any(v is False for v in values):
        return False
    return None


def _device(machine: dict) -> tuple[str, str]:
    """Type d'appareil (deck, handheld, pc) et libellé de modèle."""
    vendor = str(machine.get("vendor") or "").strip()
    product = str(machine.get("product") or "").strip()
    v_key = vendor.casefold()
    p_key = product.casefold()
    if v_key == "valve" and p_key in STEAM_DECK_PRODUCTS:
        return "deck", STEAM_DECK_PRODUCTS[p_key]
    for needle, label in HANDHELD_PRODUCTS:
        if needle in p_key:
            return "handheld", label
    if v_key in HANDHELD_VENDORS:
        return "handheld", " ".join(part for part in (vendor, product) if part)
    return "pc", ""


def _from_hardware(hw: dict) -> dict:
    """Résultat « exact » à partir de `cfg["hardware"]` (agent 13+)."""
    entries: list[tuple[dict, bool | None]] = []
    for raw in hw.get("gpus") or []:
        if not isinstance(raw, dict):
            continue
        vendor = str(raw.get("vendor") or "").strip().lower() or "other"
        device = str(raw.get("device") or "").strip()
        name = str(raw.get("name") or "").strip()
        family, capability = _gpu_capability(vendor, device, name)
        entries.append((
            {"vendor": vendor, "device": device, "family": family, "integrated": bool(raw.get("integrated"))},
            capability,
        ))

    gpus = [gpu for gpu, _ in entries]
    vendors = list(dict.fromkeys(gpu["vendor"] for gpu in gpus))

    amd_caps = [cap for gpu, cap in entries if gpu["vendor"] == "amd"]
    nvidia_caps = [cap for gpu, cap in entries if gpu["vendor"] == "nvidia"]
    fsr4_ok = _best(amd_caps) if amd_caps else False
    dlss_ok = _best(nvidia_caps) if nvidia_caps else False

    # Carte dédiée d'abord, sinon la première.
    gpu_main = next((g for g in gpus if not g["integrated"]), gpus[0] if gpus else None)

    device, machine_label = _device(hw.get("machine") or {})
    fsync_ok = bool(hw.get("fsync"))

    return {
        "device": device,
        "machine": machine_label,
        "vendors": vendors,
        "gpu_main": dict(gpu_main) if gpu_main else None,
        "gpus": gpus,
        "fsr4_ok": fsr4_ok,
        "dlss_ok": dlss_ok,
        "fsync_ok": fsync_ok,
        "confidence": "exact",
        "summary": _summary(
            machine_label,
            _gpu_text(gpu_main),
            fsync_ok,
            partial=False,
        ),
    }


def _from_gpu_flags(gpu: dict, icon: str | None) -> dict:
    """Résultat « guess » à partir de `cfg["gpu"]` seul (agent 12 et plus anciens)."""
    amd = bool(gpu.get("amd"))
    nvidia = bool(gpu.get("nvidia"))
    vendors = [v for v, present in (("amd", amd), ("nvidia", nvidia)) if present]

    if icon == "steamdeck":
        device, machine_label = "deck", "Steam Deck"
    else:
        device, machine_label = "pc", ""

    if amd and nvidia:
        gpu_text = "NVIDIA + AMD"
    elif amd:
        gpu_text = "AMD"
    elif nvidia:
        gpu_text = "NVIDIA"
    else:
        gpu_text = "GPU non reconnu"

    return {
        "device": device,
        "machine": machine_label,
        "vendors": vendors,
        "gpu_main": None,
        "gpus": [],
        "fsr4_ok": None if amd else False,
        "dlss_ok": None if nvidia else False,
        "fsync_ok": None,
        "confidence": "guess",
        "summary": _summary(machine_label, gpu_text, None, partial=True),
    }


def _gpu_text(gpu_main: dict | None) -> str:
    """Libellé de la carte principale, « GPU non reconnu » si aucune carte n'est connue."""
    if gpu_main is None:
        return "GPU non reconnu"
    label = gpu_main["family"] or gpu_main["vendor"].upper()
    if gpu_main["integrated"]:
        label += " (intégrée)"
    return label


def _summary(machine: str, gpu_text: str, fsync_ok: bool | None, *, partial: bool) -> str:
    """Ligne de résumé : parties non vides jointes par « · »."""
    # « Steam Deck OLED · Steam Deck OLED (Sephiroth) » : la carte du Deck ne répète pas la machine
    if machine and gpu_text.startswith(machine.split(" (")[0]):
        gpu_text = "GPU intégré" if "(intégrée)" in gpu_text else ""
    parts = [machine, gpu_text]
    if fsync_ok is True:
        parts.append("fsync")
    if partial:
        parts.append("détection partielle : lanceur à mettre à jour")
    return " · ".join(part for part in parts if part)


def classify(cfg: dict | None, icon: str | None = None) -> dict | None:
    """Classe le matériel d'après le JSON de `GET /v1/config` de l'agent.

    Retourne None si `cfg` est absent ou ne contient ni `gpu` ni `hardware`.
    `icon` est l'icône de la machine : « steamdeck » sert en mode « guess » (agent ancien), « steambox »
    marque toujours une machine de streaming (`device` « stream »).
    """
    if not isinstance(cfg, dict):
        return None
    hw = cfg.get("hardware")
    gpu = cfg.get("gpu")
    if isinstance(hw, dict):
        out = _from_hardware(hw)
    elif isinstance(gpu, dict):
        out = _from_gpu_flags(gpu, icon)
    else:
        return None
    # Machine de streaming (SteamBox, vers Moonlight) : rien dans le matériel ne la distingue d'un PC,
    # c'est l'icône « steambox » choisie pour le client qui le dit.
    if icon == "steambox" and out["device"] == "pc":
        out["device"], out["machine"] = "stream", "SteamBox (streaming)"
        out["summary"] = " · ".join(p for p in (out["machine"], out["summary"]) if p)
    return out
