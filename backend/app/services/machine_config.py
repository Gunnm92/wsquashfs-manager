"""Réglages communs du lanceur, par machine et par plateforme.

Ordre du lanceur, du plus faible au plus fort : défauts du lanceur, machine (fichier
`~/.config/wsquashfs/defaults.autorun` puis variables WSQUASHFS_* qui l'emportent), dossier
de plateforme (`<roms>/<système>/.defaults.autorun`), image, surcharge du jeu.

- Machine : lue et écrite par l'agent du client (services/agent.py, routes /v1/config*).
- Plateforme : fichiers cachés `.defaults.autorun` et `.optiscaler.ini` écrits par le manager, à
  côté des images (un ancien `_defaults.autorun` ou `_optiscaler.ini` seul est renommé, voir
  layer_path) ; un jeu installé sur un client ne les voit pas.

Modèle OptiScaler : `optiscaler.ini` installé sur le client est le modèle complet ; le fichier
partiel (`[Section]` + `Clé=valeur` changées) n'en garde que ce qui diffère. Le lanceur l'applique
une fois, quand il copie l'OptiScaler.ini dans un jeu qui n'en a pas.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from pathlib import Path, PurePosixPath

from ..config import Settings
from .agent import ConfigConflict
from .autorun import KEY_HELP, KEY_NAME_RE, Autorun, decode_autorun
from .durable import fsync_dir, write_atomic

DEFAULTS_FILE = ".defaults.autorun"                    # cachés : pas au milieu des images
OPTI_FILE = ".optiscaler.ini"
MAX_BYTES = 64 * 1024

# Clés montrées dans le formulaire, par groupe (aide et valeurs : services/autorun.KEY_HELP)
GROUPS: list[tuple[str, list[str]]] = [
    ("Rendu et GPU", ["DXVK", "VKD3D", "D7VK", "NVAPI", "VKREFLEX", "FSR", "FSR4", "OPTISCALER", "GXVK"]),
    ("Synchronisation", ["ESYNC", "FSYNC"]),
    ("Affichage", ["VIRTUAL_DESKTOP", "FPS_LIMIT", "DXVK_HUD", "WAYLAND"]),
    ("Manettes", ["HIDRAW"]),
    ("Runner", ["PROTON_DEFAULT", "WINE", "PROTON", "RUNNER", "ARCH", "LANG"]),
    ("Environnement", ["ENV"]),
]
# Clés qu'une variable WSQUASHFS_<CLÉ> du client remplace (keyEnvVar du lanceur, layers.go) ;
# les autres (VKD3D, ESYNC, FSYNC…) n'en ont pas : la variable serait sans effet.
ENV_KEYS = ("DXVK", "D7VK", "NVAPI", "VKREFLEX", "VIRTUAL_DESKTOP", "HIDRAW", "FSR", "FSR4", "OPTISCALER",
            "GXVK", "FPS_LIMIT", "DXVK_HUD", "WAYLAND")
# Clés propres à une image (chemins, commandes) : jamais dans les réglages communs
EXCLUDED = ["CMD", "DIR", "GAME_VERSION", "SAVEDIR", "SAVEFILES", "PRE", "ATTACH", "ATTACH_PROCESS"]
# Aide par clé du formulaire, pour un débutant : libellé, effet, quand la changer, défaut du lanceur
# (layers.go ; "" : aucun), valeurs proposées (valeur → libellé), réglage avancé, et `graphic` : la clé
# compte dans la comparaison du profil graphique (match_profile).
_ACTIF = {"1": "Activé", "0": "Désactivé"}
_AUTO_NV = {"auto": "Auto (selon la carte)", "1": "Forcé", "0": "Désactivé"}
GUIDE: dict[str, dict] = {
    "DXVK": {
        "label": "DirectX 9 à 11 via Vulkan (DXVK)",
        "what": "Traduit DirectX 9, 10 et 11 en Vulkan : bien plus rapide que la traduction intégrée de Wine.",
        "when": "Laisse-le actif. À couper seulement si un jeu ancien affiche mal ses graphismes "
                "(Wine reprend alors avec wined3d).",
        "default": "1", "values": {"1": "Activé", "0": "Désactivé (wined3d)"}, "advanced": False, "graphic": True,
    },
    "VKD3D": {
        "label": "DirectX 12 via Vulkan (VKD3D-Proton)",
        "what": "Traduit DirectX 12 en Vulkan, indispensable aux jeux DirectX 12.",
        "when": "Laisse-le actif ; aucun jeu DirectX 12 ne démarre sans.",
        "default": "1", "values": _ACTIF, "advanced": False, "graphic": True,
    },
    "D7VK": {
        "label": "DirectDraw et Direct3D 7 via Vulkan (d7vk)",
        "what": "Traduit les très vieux jeux (DirectDraw, Direct3D 7 et antérieurs) en Vulkan.",
        "when": "Laisse-le actif ; à couper si un jeu d'avant 2003 a des couleurs ou un écran noir.",
        "default": "1", "values": _ACTIF, "advanced": False, "graphic": True,
    },
    "NVAPI": {
        "label": "Fonctions NVIDIA : DLSS, Reflex (NVAPI)",
        "what": "Donne au jeu l'accès aux fonctions propres aux cartes NVIDIA, dont le DLSS.",
        "when": "Auto suffit : actif sur une carte NVIDIA, ignoré ailleurs. Force-le seulement si un jeu "
                "ne propose pas le DLSS alors que la carte est RTX.",
        "default": "auto", "values": _AUTO_NV, "advanced": False, "graphic": True,
    },
    "VKREFLEX": {
        "label": "Réduction de latence NVIDIA (Reflex)",
        "what": "Charge la couche Reflex qui réduit le délai entre la manette et l'image, sur carte NVIDIA.",
        "when": "Auto suffit. « Forcé » active aussi NVAPI.",
        "default": "auto", "values": _AUTO_NV, "advanced": False, "graphic": True,
    },
    "FSR": {
        "label": "Mise à l'échelle FSR de Wine (plein écran)",
        "what": "Le jeu calcule l'image dans une définition plus basse et Wine l'agrandit avec FSR 1 : "
                "plus d'images par seconde, image un peu plus douce.",
        "when": "Utile sur une machine modeste ou un portable (Steam Deck). Le jeu doit être en plein écran "
                "dans une définition inférieure à celle de l'écran.",
        "default": "0", "values": _ACTIF, "advanced": False, "graphic": True,
    },
    "FSR4": {
        "label": "FSR 4 (AMD Radeon RDNA 3 et plus récentes)",
        "what": "Installe la bibliothèque FSR 4 d'AMD dans le prefix ; les jeux compatibles FSR 3.1 peuvent "
                "alors passer en FSR 4, plus net.",
        "when": "À activer avec une Radeon RX 7000 ou RX 9000, ou un GPU intégré RDNA 3 / 3.5 (780M, 890M, "
                "8060S…). Sans effet, voire gênant, sur les cartes plus anciennes, Steam Deck compris.",
        "default": "0", "values": _ACTIF, "advanced": False, "graphic": True,
    },
    "OPTISCALER": {
        "label": "OptiScaler (remplace l'upscaler du jeu)",
        "what": "Intercale OptiScaler pour remplacer le DLSS, le FSR ou le XeSS du jeu par un autre (par exemple "
                "FSR 4 ou DLSS), réglé dans la section OptiScaler plus bas.",
        "when": "Plutôt jeu par jeu : à activer pour un jeu qui propose un upscaler. « winmm » ou « version » "
                "si le jeu a déjà son propre dxgi.dll.",
        "default": "0", "values": {"1": "Activé (dxgi.dll)", "winmm": "Activé (winmm.dll)",
                                   "version": "Activé (version.dll)", "0": "Désactivé"},
        "advanced": False, "graphic": True,
    },
    "ESYNC": {
        "label": "Synchronisation esync",
        "what": "Accélère la synchronisation entre les fils d'exécution du jeu ; ancienne méthode, remplacée par fsync.",
        "when": "Laisse-le coupé si fsync est disponible. À essayer si un jeu saccade sur un noyau ancien.",
        "default": "0", "values": _ACTIF, "advanced": False, "graphic": True,
    },
    "FSYNC": {
        "label": "Synchronisation fsync",
        "what": "Même rôle qu'esync, en plus rapide : moins de saccades dans les jeux récents.",
        "when": "À activer si le noyau Linux le permet (5.16 ou plus, SteamOS compris). "
                "À couper si un jeu se fige au lancement.",
        "default": "0", "values": _ACTIF, "advanced": False, "graphic": True,
    },
    "VIRTUAL_DESKTOP": {
        "label": "Bureau virtuel Wine",
        "what": "Enferme le jeu dans une fenêtre de taille fixe, sans changer la définition de l'écran.",
        "when": "Pour les vieux jeux qui changent la définition de l'écran, plantent en plein écran "
                "ou s'ouvrent sur le mauvais moniteur.",
        "default": "", "values": {"1920x1080": "1920 × 1080", "1280x720": "1280 × 720"},
        "advanced": False, "graphic": True,
    },
    "FPS_LIMIT": {
        "label": "Limite d'images par seconde",
        "what": "Plafonne les images par seconde des jeux Direct3D : moins de chaleur, de bruit et de batterie.",
        "when": "Pour un jeu qui s'emballe au-delà de 60 images par seconde, ou pour suivre l'écran. "
                "Sans effet sur les jeux OpenGL ou Vulkan.",
        "default": "", "values": {"30": "30", "60": "60", "120": "120"}, "advanced": False, "graphic": True,
    },
    "DXVK_HUD": {
        "label": "Informations DXVK à l'écran",
        "what": "Affiche des mesures par-dessus le jeu (images par seconde, charge de la carte).",
        "when": "Le temps d'un réglage ; jeux Direct3D 8 à 11 seulement.",
        "default": "", "values": {"1": "Standard", "fps": "Images par seconde", "fps,gpuload": "Images et carte"},
        "advanced": True, "graphic": False,
    },
    "WAYLAND": {
        "label": "Pilote d'affichage",
        "what": "Choisit comment Wine affiche le jeu : directement en Wayland ou par X11.",
        "when": "Laisse vide sauf si la fenêtre d'un jeu s'affiche mal. En Wayland, Steam ne voit pas la fenêtre.",
        "default": "", "values": {"1": "Wayland", "0": "X11"}, "advanced": True, "graphic": False,
    },
    "GXVK": {
        "label": "Jeux 3dfx Glide via Vulkan (GXVK)",
        "what": "Traduit Glide, l'affichage des cartes 3dfx, en Vulkan. À installer sur le client : --setup gxvk.",
        "when": "Plutôt jeu par jeu, pour un jeu de la fin des années 90 qui propose un mode 3dfx ou Glide.",
        "default": "0", "values": _ACTIF, "advanced": True, "graphic": False,
    },
    "HIDRAW": {
        "label": "Manette Sony en mode natif",
        "what": "Laisse le jeu piloter directement une manette PlayStation (vibrations, gâchettes adaptatives "
                "de la DualSense) au lieu de la voir comme une manette Xbox.",
        "when": "Seulement pour un jeu qui gère la DualSense nativement. « Bluetooth » si la manette n'est pas "
                "branchée en USB.",
        "default": "0", "values": {"1": "Activé (USB)", "bt": "Activé (Bluetooth)", "0": "Désactivé"},
        "advanced": False, "graphic": False,
    },
    "PROTON_DEFAULT": {
        "label": "Proton par défaut",
        "what": "Famille de Proton des jeux qui n'en imposent pas, toujours dans sa version la plus récente installée.",
        "when": "GE-Proton convient à presque tout. En changer recalcule les shaders de chaque jeu ; "
                "Proton-CachyOS est remplacé en Big Picture sur le Steam Deck (écran noir).",
        "default": "GE-Proton", "values": {"GE-Proton": "GE-Proton", "proton-cachyos": "Proton-CachyOS",
                                           "UMU-Proton": "UMU-Proton"},
        "advanced": False, "graphic": False,
    },
    "WINE": {
        "label": "Version de Wine",
        "what": "Impose un Wine précis : celui intégré à l'image, puis ceux du client.",
        "when": "Laisse vide : le lanceur choisit.",
        "default": "", "values": {"tkg": "wine-tkg", "system": "Wine du système"},
        "advanced": True, "graphic": False,
    },
    "PROTON": {
        "label": "Version de Proton",
        "what": "Impose un Proton précis (intégré à l'image, puis Heroic ou Steam).",
        "when": "Laisse vide sauf pour un jeu qui ne tourne qu'avec un Proton donné.",
        "default": "", "values": {}, "advanced": True, "graphic": False,
    },
    "RUNNER": {
        "label": "Binaire Wine personnalisé",
        "what": "Chemin absolu d'un wine installé sur le client.",
        "when": "Réservé aux essais.",
        "default": "", "values": {}, "advanced": True, "graphic": False,
    },
    "ARCH": {
        "label": "Architecture du prefix",
        "what": "32 ou 64 bits pour un prefix créé par le lanceur.",
        "when": "Laisse vide ; win32 seulement pour un vieux jeu 32 bits qui refuse un prefix 64 bits.",
        "default": "", "values": {"win32": "32 bits", "win64": "64 bits"}, "advanced": True, "graphic": False,
    },
    "LANG": {
        "label": "Langue du jeu",
        "what": "Langue et encodage passés au jeu.",
        "when": "Pour un jeu qui choisit sa langue d'après le système, ou un jeu japonais qui affiche des "
                "caractères illisibles (ja_JP).",
        "default": "", "values": {"fr_FR.UTF-8": "Français", "en_US.UTF-8": "Anglais", "ja_JP.UTF-8": "Japonais"},
        "advanced": True, "graphic": False,
    },
    "ENV": {
        "label": "Variables d'environnement",
        "what": "Variables supplémentaires passées au jeu (VAR=valeur VAR2=valeur ; -VAR en retire une).",
        "when": "Pour un réglage précis conseillé pour un jeu. Jamais WINEDLLOVERRIDES.",
        "default": "", "values": {}, "advanced": True, "graphic": False,
    },
}

# Profils d'usage : remplissent le formulaire et le modèle OptiScaler sans rien enregistrer.
# `values` : clés du formulaire ; `ini` : (section, clé, valeur), gardé seulement si la clé existe
# dans le modèle de la machine ; `requires` : carte nécessaire (None : toutes).
PROFILES: list[dict] = [
    {"id": "standard", "label": "Standard",
     "pitch": "Réglages du lanceur, sans rien forcer : le bon point de départ.",
     "values": {}, "ini": [], "requires": None},
    {"id": "perf-amd", "label": "Performance AMD",
     "pitch": "Carte Radeon : FSR 4 (RDNA 3 et plus récentes), upscaler FSR 3.1 via OptiScaler.",
     "values": {"FSR4": "1", "FSYNC": "1"},
     "ini": [("Upscalers", "Dx12Upscaler", "fsr31"), ("FSR", "Fsr4Update", "true")], "requires": "amd"},
    {"id": "perf-nvidia", "label": "Performance NVIDIA",
     "pitch": "Carte GeForce RTX : DLSS et Reflex.",
     "values": {"NVAPI": "1", "FSYNC": "1"},
     "ini": [("Upscalers", "Dx12Upscaler", "dlss")], "requires": "nvidia"},
    {"id": "portable", "label": "Portable / Steam Deck",
     "pitch": "Petit écran et batterie : FSR de Wine pour gagner des images par seconde (Steam Deck : affichage X11, plein écran en mode Bureau).",
     "values": {"FSR": "1", "FSYNC": "1"}, "ini": [], "requires": None},
    {"id": "streaming", "label": "Streaming (SteamBox)",
     "pitch": "Machine qui diffuse vers Moonlight : latence au plus bas et image nette, sans génération d'images.",
     "values": {"FSYNC": "1", "FSR": "0"}, "ini": [], "requires": None},
    {"id": "compat", "label": "Compatibilité",
     "pitch": "Pour un jeu qui plante ou s'affiche mal : synchronisation classique, bureau virtuel 1280 × 720.",
     "values": {"ESYNC": "0", "FSYNC": "0", "VIRTUAL_DESKTOP": "1280x720"}, "ini": [], "requires": None},
]
# Modules, en plus d'un profil (ne remplacent rien)
ADDONS: list[dict] = [
    {"id": "framegen", "label": "Génération d'images (FSR 3)",
     "pitch": "Double les images par seconde affichées ; à réserver aux jeux qui tournent déjà à 60 i/s.",
     "values": {}, "ini": [("FrameGen", "FGInput", "fsrfg"), ("FrameGen", "FGOutput", "fsrfg")], "requires": None},
]
# Toutes les clés OptiScaler réglées par un profil : chaque profile les remet (valeur du modèle si non réglée)
_PROFILE_INI_KEYS: list[tuple[str, str]] = list(dict.fromkeys((s, k) for p in PROFILES for s, k, _ in p["ini"]))

WARN_OPTISCALER = "Le modèle OptiScaler ne s'applique qu'aux jeux qui n'ont pas encore leur OptiScaler.ini."
WARN_PLATFORM = ("Couche plateforme lue à côté de l'image : un jeu installé sur un client ne la voit pas.")

_SECTION_RE = re.compile(r"^\[([^\[\]=;]+)\]$")
_INI_KEY_RE = re.compile(r"^[^\[\]=;\s][^\[\]=;]*$")


def sha_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ clés et préréglages

def keys_payload() -> dict:
    """Groupes de clés (aide, guide, valeurs proposées), clés exclues et profils (sans modèle)."""
    groups = []
    for title, keys in GROUPS:
        items = []
        for key in keys:
            help_text, choices = KEY_HELP.get(key, ("", []))
            items.append({"key": key, "help": help_text, "choices": list(choices), **GUIDE[key]})
        groups.append({"title": title, "keys": items})
    return {"groups": groups, "excluded": list(EXCLUDED), "presets": presets_for(None)}


def _adapted(profile: dict, hardware: dict | None) -> tuple[dict[str, str], dict[tuple[str, str], str], str]:
    """Valeurs, réglages OptiScaler et note d'un profil, adaptés à la machine (`hardware` None : inconnue)."""
    hw = hardware or {}
    values = dict(profile["values"])
    chosen = {(s, k): v for s, k, v in profile["ini"]}
    note = ""
    if profile["id"] != "compat" and hw.get("fsync_ok") is not True:
        values.pop("FSYNC", None)
    vendors = hw.get("vendors") or []
    if profile["id"] == "perf-amd" and (not vendors or "amd" in vendors):
        if hw.get("fsr4_ok") is False:
            values.pop("FSR4", None)
            chosen.pop(("FSR", "Fsr4Update"), None)
            note = "Pas de FSR 4 sur cette carte : FSR 3.1 seulement."
        elif hw.get("fsr4_ok") is None:
            note = "FSR 4 demande une Radeon RDNA 3 ou plus récente."
    if profile["id"] == "portable" and hw.get("device") == "deck":
        # Mode Bureau (Plasma Wayland) : le pilote Wayland de Wine lit mal la dalle tournée du Deck et le
        # jeu s'ouvre en petite fenêtre (800×800) ; X11 par XWayland, comme Proton par défaut.
        values["WAYLAND"] = "0"
    if profile["id"] == "streaming":
        # Reflex (force aussi NVAPI) réduit la latence du flux ; DLSS plutôt qu'un FSR plus flou une fois encodé
        if "nvidia" in vendors:
            values["VKREFLEX"] = "1"
            if hw.get("dlss_ok") is True:
                chosen[("Upscalers", "Dx12Upscaler")] = "dlss"
        note = "Laisse la génération d'images coupée : elle ajoute de la latence au flux."
    if profile["id"] == "perf-nvidia" and (not vendors or "nvidia" in vendors):
        if hw.get("dlss_ok") is False:
            chosen[("Upscalers", "Dx12Upscaler")] = "fsr31"
            note = "Pas de DLSS sur cette carte (GTX) : FSR 3.1 à la place, Reflex reste actif."
        elif hw.get("dlss_ok") is None:
            note = "DLSS demande une GeForce RTX : à vérifier."
    return values, chosen, note


def _ini_list(keys: list[tuple[str, str]], chosen: dict[tuple[str, str], str],
              model: dict[str, dict[str, str]] | None) -> list[dict]:
    """Réglages OptiScaler d'un profil, seulement ceux du modèle. Une clé non réglée par le profil
    vaut "" (retirée du modèle partiel, donc valeur du modèle) : appliquer un profil remet à zéro les
    clés des autres profils sans écrire de valeur par défaut en dur."""
    if model is None:
        return []
    return [{"section": s, "key": k, "value": chosen.get((s, k), "")}
            for s, k in keys if k in model.get(s, {})]


def _recommended(hardware: dict | None, items: list[dict]) -> str | None:
    """Un seul profil conseillé, et seulement si la machine est connue."""
    if not hardware:
        return None
    if hardware.get("device") in ("deck", "handheld"):
        wanted = "portable"
    elif hardware.get("device") == "stream":
        wanted = "streaming"
    elif hardware.get("dlss_ok") is True:
        wanted = "perf-nvidia"
    elif hardware.get("fsr4_ok") is True:
        wanted = "perf-amd"
    elif hardware.get("confidence") == "exact" and (hardware.get("gpu_main") or {}).get("vendor") in ("amd", "nvidia"):
        # Sans FSR 4 ni DLSS, le profil Performance adapté (FSR 3.1, fsync, Reflex) reste le bon choix
        # pour une carte AMD ou NVIDIA connue ; en détection partielle, Standard reste plus prudent.
        wanted = "perf-" + hardware["gpu_main"]["vendor"]
    else:
        wanted = "standard"
    available = {item["id"] for item in items if item["available"]}
    return wanted if wanted in available else "standard"


def presets_for(model: dict[str, dict[str, str]] | None, hardware: dict | None = None) -> list[dict]:
    """Profils puis modules, adaptés au modèle OptiScaler et à la machine (`hardware` : description de
    services/hardware, None si inconnue). Un réglage OptiScaler n'est proposé que si la clé existe dans
    le modèle (aucun modèle : aucun réglage OptiScaler)."""
    vendors = list((hardware or {}).get("vendors") or [])
    out = []
    for profile in PROFILES:
        values, chosen, note = _adapted(profile, hardware)
        required = profile["requires"]
        missing = bool(hardware and vendors and required and required not in vendors)
        out.append({"id": profile["id"], "label": profile["label"], "pitch": profile["pitch"],
                    "values": values, "ini": _ini_list(_PROFILE_INI_KEYS, chosen, model),
                    "available": not missing,
                    "reason": f"Aucune carte {required.upper()} sur ce client." if missing else "",
                    "note": note, "recommended": False, "addon": False})
    for addon in ADDONS:
        chosen = {(s, k): v for s, k, v in addon["ini"]}
        out.append({"id": addon["id"], "label": addon["label"], "pitch": addon["pitch"],
                    "values": dict(addon["values"]), "ini": _ini_list(list(chosen), chosen, model),
                    "available": True, "reason": "", "note": "", "recommended": False, "addon": True})
    recommended = _recommended(hardware, out)
    for item in out:
        item["recommended"] = item["id"] == recommended
    return out


def _label(key: str, value: str) -> str:
    """Libellé d'une valeur du formulaire (la valeur brute si le guide ne la connaît pas)."""
    if not value:
        return "non réglé"
    return GUIDE[key]["values"].get(value, value)


def _actual_ini(ini: dict[str, dict[str, str]], model: dict[str, dict[str, str]], section: str, key: str) -> str:
    """Valeur OptiScaler effective : la surcharge, sinon celle du modèle."""
    return ini.get(section, {}).get(key) or model.get(section, {}).get(key, "")


def _gaps(profile: dict, values: dict[str, str], ini: dict[str, dict[str, str]],
          model: dict[str, dict[str, str]]) -> list[dict]:
    """Écarts entre la configuration actuelle et un profil : clés graphiques du formulaire (valeur du
    profil, sinon défaut du lanceur) et réglages OptiScaler du profil."""
    gaps = []
    for key, item in GUIDE.items():
        if not item["graphic"]:
            continue
        expected = profile["values"].get(key) or item["default"]
        actual = values.get(key) or item["default"]
        if expected != actual:
            gaps.append({"key": key, "label": item["label"], "expected": _label(key, expected),
                         "actual": _label(key, actual)})
    for entry in profile["ini"]:
        section, key = entry["section"], entry["key"]
        actual = _actual_ini(ini, model, section, key)
        expected = entry["value"] or model.get(section, {}).get(key, "")
        if expected != actual:
            name = f"{section}.{key}"
            gaps.append({"key": name, "label": name, "expected": expected, "actual": actual})
    return gaps


def _hits(profile: dict, values: dict[str, str], ini: dict[str, dict[str, str]],
          model: dict[str, dict[str, str]]) -> int:
    """Réglages distinctifs du profil déjà en place : une valeur autre que le défaut, ou écrite dans le
    fichier même si elle vaut le défaut du lanceur (Streaming sans NVIDIA n'écrit que FSR=0 : sans cela,
    rien ne le distingue de Standard, qui n'écrit rien, et la page affichait Standard, 21/12/2026)."""
    hits = 0
    for key, expected in profile["values"].items():
        item = GUIDE.get(key)
        if item and item["graphic"] and expected and values.get(key) == expected:
            hits += 1
    for entry in profile["ini"]:
        section, key, expected = entry["section"], entry["key"], entry["value"]
        if expected and expected != model.get(section, {}).get(key, "") \
                and _actual_ini(ini, model, section, key) == expected:
            hits += 1
    return hits


def match_profile(values: dict[str, str], ini: dict[str, dict[str, str]],
                  presets: list[dict], model: dict[str, dict[str, str]] | None) -> dict:
    """Profil disponible le plus proche de la configuration : le moins d'écarts, moins ses réglages
    distinctifs déjà en place (un profil appliqué avant que le matériel soit mieux connu reste reconnu) ;
    à égalité, le plus de réglages distinctifs en place, puis l'ordre de la liste.
    `values` : formulaire effectif ; `ini` : surcharges OptiScaler {section: {clé: valeur}} ;
    `model` : modèle {section: {clé: défaut}}. `addons` : modules dont les réglages OptiScaler sont tous là."""
    model = model or {}
    best: dict | None = None
    best_gaps: list[dict] = []
    best_rank: tuple[int, int] | None = None
    for preset in presets:
        if preset["addon"] or not preset["available"]:
            continue
        gaps = _gaps(preset, values, ini, model)
        hits = _hits(preset, values, ini, model)
        rank = (len(gaps) - hits, -hits)
        if best_rank is None or rank < best_rank:
            best, best_gaps, best_rank = preset, gaps, rank
    addons = [addon["id"] for addon in presets
              if addon["addon"] and addon["ini"]
              and all(_actual_ini(ini, model, e["section"], e["key"]) == e["value"] for e in addon["ini"])]
    if best is None:
        return {"id": None, "label": "", "exact": False, "gaps": [], "addons": addons}
    return {"id": best["id"], "label": best["label"], "exact": not best_gaps, "gaps": best_gaps, "addons": addons}


def overrides_of(text: str) -> dict[str, dict[str, str]]:
    """Surcharges OptiScaler (fichier partiel) → {section: {clé: valeur}} ; {} si le fichier est invalide."""
    try:
        return parse_partial_ini(text)
    except ValueError:
        return {}


def effective_values(file_values: dict[str, str], env: dict[str, str]) -> dict[str, str]:
    """Réglages effectifs d'une machine : ceux du fichier, que les variables WSQUASHFS_* de l'agent
    remplacent, pour les seules clés qui en ont une côté lanceur (ENV_KEYS)."""
    out = dict(file_values)
    for key in ENV_KEYS:
        if f"WSQUASHFS_{key}" in env:
            out[key] = env[f"WSQUASHFS_{key}"]
    return out


# ------------------------------------------------------------------ lanceur (autorun)

def check_defaults(text: str) -> None:
    """Validation d'un defaults.autorun, comme l'agent : 64 Kio au plus, pas de NUL, lignes
    vides, commentaires (REM, #) ou CLÉ=valeur. ValueError avec un message français."""
    if "\0" in text:
        raise ValueError("caractère NUL dans le fichier")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("fichier trop grand (64 Kio au plus)")
    for number, line in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        if not line.strip() or Autorun.is_comment(line):
            continue
        key, sep, _ = line.partition("=")
        if "\r" in line or not sep or not KEY_NAME_RE.match(key):
            raise ValueError(f"ligne {number} : CLÉ=valeur attendu (ex. DXVK=1)")


def defaults_values(text: str) -> dict[str, str]:
    """Première valeur de chaque clé du fichier (comme le lanceur)."""
    parsed = Autorun.parse(text)
    return {key: parsed.get(key) or "" for key, _, _ in parsed.items()}


def apply_defaults_values(current: str, values: dict[str, str]) -> str:
    """Modifie les clés données, les autres lignes (commentaires, clés hors formulaire) restent.
    Valeur vide : clé retirée."""
    out = Autorun.parse(current)
    for key, value in values.items():
        if not KEY_NAME_RE.match(key):
            raise ValueError(f"clé invalide : {key}")
        value = value.strip()
        if "\n" in value or "\r" in value or "\0" in value:
            raise ValueError(f"valeur de {key} sur plusieurs lignes")
        if value:
            out.set(key, value)
        else:
            out.remove(key)
    return out.render()


def compute_defaults(current: str, text: str | None, values: dict[str, str] | None) -> str:
    """Texte final d'un defaults.autorun : texte brut ou valeurs du formulaire appliquées au
    fichier actuel. ValueError si invalide."""
    if text is not None:
        check_defaults(text)
        return text
    result = apply_defaults_values(current, values or {})
    check_defaults(result)
    return result


# ------------------------------------------------------------------ OptiScaler

def parse_optiscaler_schema(template: str) -> list[dict]:
    """Sections du modèle complet : [{name, keys:[{key, default, help, choices}]}].

    `help` : les lignes de commentaire `;` qui précèdent la clé (sans ligne vide entre les deux).
    `choices` : valeurs possibles lues dans l'aide (« xess, fsr31 … - Default (auto) is xess »,
    « true or false - Default … »), avec « auto » ; None si l'aide ne les décrit pas clairement."""
    sections: list[dict] = []
    by_name: dict[str, dict] = {}
    section: dict | None = None
    comment: list[str] = []
    for raw in template.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line:
            comment = []
            continue
        if line.startswith(";"):
            comment.append(line.lstrip(";").strip())
            continue
        if match := _SECTION_RE.match(line):
            name = match.group(1).strip()
            section = by_name.get(name)
            if section is None:
                section = {"name": name, "keys": []}
                by_name[name] = section
                sections.append(section)
            comment = []
            continue
        key, sep, value = line.partition("=")
        if not sep or section is None or not key.strip():
            comment = []
            continue
        key = key.strip()
        if not any(item["key"] == key for item in section["keys"]):
            help_text = " ".join(part for part in comment if part)
            section["keys"].append({"key": key, "default": value.strip(), "help": help_text,
                                    "choices": _choices(help_text)})
        comment = []
    return sections


def _choices(help_text: str) -> list[str] | None:
    """Valeurs possibles d'après « … - Default (auto) is … » ; None si une partie n'est pas une valeur."""
    match = re.search(r"^(.*?)\s+-\s+Default\b", help_text)
    if not match:
        return None
    body = re.sub(r"\([^)]*\)", "", match.group(1))
    tokens = [t.strip() for t in re.split(r",|\bor\b", body)]
    tokens = [t for t in tokens if t]
    if len(tokens) < 2 or not all(re.fullmatch(r"[\w.+-]+", t) for t in tokens):
        return None
    choices = list(dict.fromkeys(tokens))
    if "auto" not in choices:
        choices.append("auto")
    return choices


def model_values(sections: list[dict]) -> dict[str, dict[str, str]]:
    """Modèle complet → {section: {clé: valeur du modèle}}."""
    return {s["name"]: {k["key"]: k["default"] for k in s["keys"]} for s in sections}


def parse_partial_ini(text: str) -> dict[str, dict[str, str]]:
    """Fichier partiel → {section: {clé: valeur}}, dans l'ordre du fichier. ValueError si invalide
    (64 Kio, NUL, clé hors section, clé en double, ligne qui n'est ni [Section] ni Clé=valeur)."""
    if "\0" in text:
        raise ValueError("caractère NUL dans le fichier")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("fichier trop grand (64 Kio au plus)")
    out: dict[str, dict[str, str]] = {}
    section: str | None = None
    for number, raw in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if match := _SECTION_RE.match(line):
            section = match.group(1).strip()
            out.setdefault(section, {})
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not _INI_KEY_RE.match(key):
            raise ValueError(f"ligne {number} : [Section] ou Clé=valeur attendu")
        if section is None:
            raise ValueError(f"ligne {number} : clé {key} hors d'une section [Section]")
        if key in out[section]:
            raise ValueError(f"ligne {number} : clé {key} en double dans [{section}]")
        out[section][key] = value.strip()
    return out


def render_partial_ini(values: dict[str, dict[str, str]],
                       model: dict[str, dict[str, str]] | None = None, drop_defaults: bool = True) -> str:
    """Fichier partiel, sections dans l'ordre du modèle ; `drop_defaults` : sans ce qui égale le
    modèle. Rien à garder : texte vide (fichier supprimé)."""
    model = model or {}
    blocks = []
    for section in [*model, *(s for s in values if s not in model)]:
        lines = [f"{key}={value}" for key, value in values.get(section, {}).items()
                 if not drop_defaults or model.get(section, {}).get(key) != value]
        if lines:
            blocks.append("\n".join([f"[{section}]", *lines]))
    return "\n\n".join(blocks) + "\n" if blocks else ""


def merged_partial(current: str, values: dict[str, dict[str, str]],
                   model: dict[str, dict[str, str]] | None) -> str:
    """Fichier partiel actuel, corrigé par les valeurs du formulaire. Une valeur vide retire la clé
    (« non réglé ici » : la couche plus faible s'applique) ; une valeur choisie est gardée même si elle
    égale le modèle (une plateforme peut remettre `auto` sur une machine qui a `fsr31`). ValueError si
    un nom ou une valeur est impossible."""
    merged = parse_partial_ini(current) if current.strip() else {}
    for section, keys in values.items():
        if not _INI_KEY_RE.match(section):
            raise ValueError(f"nom de section impossible : {section}")
        for key, value in keys.items():
            if not _INI_KEY_RE.match(key) or any(c in value for c in "=\n\r\0"):
                raise ValueError(f"valeur impossible pour [{section}] {key}")
            if value.strip():
                merged.setdefault(section, {})[key] = value.strip()
            else:
                merged.get(section, {}).pop(key, None)
    text = render_partial_ini(merged, model, drop_defaults=False)
    if text:
        parse_partial_ini(text)         # relecture : ce qui sera écrit est un fichier valide
    return text


def compute_optiscaler(current: str, text: str | None, values: dict | None,
                       model: dict[str, dict[str, str]] | None) -> str:
    """Texte final du modèle partiel : texte brut validé, ou valeurs du formulaire fusionnées."""
    if text is not None:
        if text.strip():
            parse_partial_ini(text)
        return text
    return merged_partial(current, values or {}, model)


def optiscaler_view(template: str, text: str, sha: str | None, path: str) -> dict:
    """Modèle + modèle partiel pour la fiche : sections avec la valeur effective de chaque clé
    (surcharge ou modèle), `override` si la surcharge la change ; les clés de la surcharge absentes
    du modèle sont ajoutées (`extra`)."""
    sections = parse_optiscaler_schema(template)
    error = ""
    try:
        partial = parse_partial_ini(text) if text.strip() else {}
    except ValueError as exc:
        partial, error = {}, str(exc)
    for section in sections:
        overrides = partial.get(section["name"], {})
        for item in section["keys"]:
            item["override"] = item["key"] in overrides
            item["value"] = overrides.get(item["key"], item["default"])
    known = {(s["name"], k["key"]) for s in sections for k in s["keys"]}
    for name, keys in partial.items():
        for key, value in keys.items():
            if (name, key) in known:
                continue
            target = next((s for s in sections if s["name"] == name), None)
            if target is None:
                target = {"name": name, "keys": []}
                sections.append(target)
            target["keys"].append({"key": key, "default": "", "help": "", "choices": None,
                                   "override": True, "value": value, "extra": True})
    return {"sections": sections, "text": text, "sha": sha, "path": path, "error": error}


# ------------------------------------------------------------------ dossiers de plateforme

def library_systems(settings: Settings) -> list[dict]:
    """Systèmes des dossiers de base (`roms_roots`, ex. /roms) qui ont des images ou des dossiers de
    jeux : [{path, name, root, images, folders}]. Sous-dossiers directs seulement. Liste de « Réglages »
    (on y coche les dossiers affichés par la Bibliothèque) et plateformes de la page Configuration."""
    out = []
    for root in settings.roms_roots or settings.roms_dirs:
        base = Path(root).expanduser()
        try:
            entries = sorted(base.iterdir())
        except OSError:
            continue
        for d in entries:
            hidden_or_game = d.name.startswith(".") or d.name.lower().endswith((".pc", ".wine"))
            if not d.is_dir() or hidden_or_game:
                continue
            try:
                names = [e.name.lower() for e in d.iterdir()]
            except OSError:
                continue
            images = sum(n.endswith(".wsquashfs") for n in names)
            folders = sum(n.endswith((".pc", ".wine")) for n in names)
            if images or folders:
                out.append({"path": str(d), "name": d.name, "root": str(base),
                            "images": images, "folders": folders})
    return out


def platform_folders(settings: Settings) -> list[dict]:
    """Plateformes réglables : les systèmes que propose « Réglages » (library_systems), cochés ou non :
    décocher un dossier ne fait que le masquer dans la Bibliothèque (21/12/2026). [{id, system, path}],
    id = nom du système (le premier trouvé s'il existe sous plusieurs dossiers de base)."""
    seen: dict[str, str] = {}
    for system in library_systems(settings):
        seen.setdefault(system["name"], system["path"])
    return [{"id": name, "system": name, "path": path} for name, path in sorted(seen.items())]


def platforms_read(settings: Settings, info: dict) -> list[str] | None:
    """Plateformes dont un client lit les réglages (`info` : /v1/info). Un dossier roms nommé « roms »
    (structure Batocera, comme SteamBox, qui partage la ludothèque du manager) : toutes. Sinon, celle
    dont le système porte le nom de son dossier d'installation (`games_dir`) : aibox et le Steam Deck
    installent dans Games/non-steam, aucune (21/12/2026). None si l'agent ne dit rien de ses dossiers
    (ancien ou injoignable) : rien n'est grisé."""
    roms = [str(r).rstrip("/") for r in info.get("roms") or [] if r]
    games_dir = str(info.get("games_dir") or "").rstrip("/")
    if not roms and not games_dir:
        return None
    folders = platform_folders(settings)
    if any(PurePosixPath(r).name == "roms" for r in roms):
        return [f["id"] for f in folders]
    name = PurePosixPath(games_dir).name if games_dir else ""
    return [f["id"] for f in folders if f["system"] == name]


def layer_path(base: Path, name: str) -> Path:
    """Chemin du fichier de plateforme caché `name` (« .defaults.autorun ») dans `base`. L'ancien nom
    (« _defaults.autorun »), s'il est seul, est renommé ; s'il ne peut pas l'être (dossier en lecture
    seule), il reste lu tel quel. Si les deux existent, le fichier caché l'emporte (comme au lanceur)."""
    path = base / name
    old = base / ("_" + name[1:])
    if path.exists() or not old.is_file():
        return path
    try:
        old.rename(path)
        fsync_dir(base)
    except OSError:
        return old
    return path


def read_layer(path: Path) -> tuple[str, str | None]:
    """(texte, sha) d'un fichier de plateforme ; ("", None) s'il n'existe pas."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return "", None
    return decode_autorun(data)[0], sha_of(data)


def check_sha(current_sha: str | None, base_sha: str | None) -> None:
    if current_sha != base_sha:
        raise ConfigConflict("fichier modifié entre-temps : recharger")


def write_layer(path: Path, text: str) -> str | None:
    """Écrit (ou supprime si le texte est vide) un fichier de plateforme → sha du nouveau contenu."""
    if not text.strip():
        path.unlink(missing_ok=True)
        fsync_dir(path.parent)
        return None
    write_atomic(path, text)
    return sha_of(text.encode("utf-8"))


def diff_text(before: str, after: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                        "avant", "après"))
