"""Réglages communs du lanceur (page Configuration) : par machine (agent du client) et par
plateforme (dossiers de système de la ludothèque). Logique dans services/machine_config.py.

Chaque écriture accepte `?preview=1` : renvoie {before, after, diff} sans rien écrire.
Erreurs : 404 inconnu, 409 fichier changé, 422 invalide, 502 agent injoignable."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..deps import SettingsDep
from ..services import clients as clients_svc
from ..services import hardware as hardware_svc
from ..services import machine_config as mc
from ..services.agent import AgentHost, AgentUnreachable, ConfigConflict
from ..services.errors import ManagerError

router = APIRouter()


class ConfigBody(BaseModel):
    """Fichier d'autorun : texte brut, ou valeurs du formulaire (clés du groupe) à appliquer."""
    text: str | None = None
    values: dict[str, str] | None = None
    base_sha: str | None = None         # sha lu à l'ouverture (None : pas de fichier)


class OptiBody(BaseModel):
    """Modèle partiel OptiScaler : texte brut, ou valeurs { section: { clé: valeur } } du formulaire."""
    text: str | None = None
    values: dict[str, dict[str, str]] | None = None
    base_sha: str | None = None


@contextmanager
def _erreurs() -> Iterator[None]:
    """Traduit les erreurs des services en codes HTTP."""
    try:
        yield
    except ConfigConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AgentUnreachable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except (ManagerError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _choix(text: str | None, values: object) -> None:
    if (text is None) == (values is None):
        raise HTTPException(status_code=422, detail="texte ou valeurs (un seul des deux)")


def _machine_row(settings, machine_id: str) -> dict:
    try:
        return clients_svc.find_machine(settings, machine_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"client inconnu : {machine_id}") from None


def _host(settings, machine_id: str) -> AgentHost:
    _machine_row(settings, machine_id)
    with _erreurs():
        return clients_svc.open_machine(settings, machine_id, timeout=30)


def _folder(settings, folder_id: str) -> dict:
    for folder in mc.platform_folders(settings):
        if folder["id"] == folder_id:
            return folder
    raise HTTPException(status_code=404, detail=f"dossier inconnu : {folder_id}")


def _reference_template(settings, machine_id: str | None = None) -> str:
    """Modèle OptiScaler de référence pour une plateforme (qui n'a pas d'agent) : celui de la
    première machine qui l'a installé. Une machine injoignable est ignorée."""
    ids = [machine_id] if machine_id else [row["id"] for row in clients_svc.machine_rows(settings)]
    for mid in ids:
        try:
            template = clients_svc.open_machine(settings, mid, timeout=8).config(timeout=8)["optiscaler"]["template"]
        except (ManagerError, KeyError, TypeError):
            continue
        if template:
            return template
    return ""


def _reference(settings, machine_id: str | None) -> tuple[str, dict | None]:
    """(modèle OptiScaler, matériel) pour une plateforme, lus en une fois sur la machine choisie en
    regard : les profils s'adaptent à son matériel (Streaming avec Reflex et DLSS sur une RTX, comme sur
    la page de la machine). Sans modèle de sa part, celui de la première machine qui l'a installé ;
    matériel None si aucune machine n'est choisie ou si elle est injoignable (profils génériques)."""
    template, hardware = "", None
    if machine_id:
        try:
            row = clients_svc.find_machine(settings, machine_id)
            cfg = clients_svc.open_machine(settings, machine_id, timeout=8).config(timeout=8)
        except (KeyError, ManagerError, TypeError):
            pass
        else:
            template = str((cfg.get("optiscaler") or {}).get("template") or "")
            hardware = _hardware(cfg, row)
    return template or _reference_template(settings), hardware


def _hardware(cfg: dict, row: dict) -> dict | None:
    """Description matérielle du client (GPU, DLSS, FSR 4…), None si inconnue : services/hardware.classify,
    avec l'icône choisie à la main (steamdeck) pour un agent trop ancien pour décrire son matériel."""
    return hardware_svc.classify(cfg, row.get("icon"))


def _defaults_block(path: str, text: str, sha: str | None) -> dict:
    return {"path": path, "text": text, "sha": sha, "values": mc.defaults_values(text)}


def _preview(before: str, after: str) -> dict:
    return {"before": before, "after": after, "diff": mc.diff_text(before, after)}


# ------------------------------------------------------------------ clés, préréglages

@router.get("/api/config/keys")
def config_keys():
    """Groupes de clés du formulaire (aide, valeurs proposées), clés exclues, préréglages."""
    return mc.keys_payload()


# ------------------------------------------------------------------ machines

@router.get("/api/config/machines")
def config_machines(settings: SettingsDep, probe: bool = True):
    """Clients associés avec le GPU détecté et la version d'OptiScaler (un client injoignable
    garde sa ligne, avec `error`). `probe=false` : id, nom et type seulement, sans interroger les
    agents (la page Configuration n'a besoin que de ça ; un client éteint coûte plusieurs secondes)."""
    rows = clients_svc.machine_rows(settings)
    if not probe:
        return {"machines": [{"id": row["id"], "name": row["name"], "kind": row["kind"]} for row in rows]}

    def probe_row(row: dict) -> dict:
        out = {"id": row["id"], "name": row["name"], "kind": row["kind"], "gpu": None, "hardware": None,
               "optiscaler": None, "error": ""}
        try:
            cfg = clients_svc.open_machine(settings, row["id"], timeout=8).config(timeout=8)
        except ManagerError as exc:
            out["error"] = str(exc)
            return out
        opti = cfg.get("optiscaler") or {}
        out["gpu"] = cfg.get("gpu")
        out["hardware"] = _hardware(cfg, row)
        out["optiscaler"] = {"installed": bool(opti.get("installed")), "version": str(opti.get("version") or "")}
        return out

    with ThreadPoolExecutor(max_workers=8) as pool:
        machines = list(pool.map(probe_row, rows))
    return {"machines": machines}


@router.get("/api/config/machines/{machine_id}")
def config_machine(settings: SettingsDep, machine_id: str):
    """Réglages d'une machine : défauts (fichier), modèle OptiScaler et son modèle partiel,
    variables WSQUASHFS_* de l'agent qui l'emportent sur le fichier."""
    row = _machine_row(settings, machine_id)
    with _erreurs():
        host = _host(settings, machine_id)
        cfg = host.config()
    try:
        platforms = mc.platforms_read(settings, host.info())
    except (ManagerError, TypeError):
        platforms = None
    opti = cfg.get("optiscaler") or {}
    overrides = opti.get("overrides") or {}
    template = opti.get("template") or ""
    sections = mc.parse_optiscaler_schema(template)
    model = mc.model_values(sections)
    env = cfg.get("env") or {}
    hardware = _hardware(cfg, row)
    presets = mc.presets_for(model, hardware)
    defaults_text = (cfg.get("defaults") or {}).get("text") or ""
    return {
        "machine": {"id": row["id"], "name": row["name"], "kind": row["kind"]},
        "gpu": cfg.get("gpu"),
        "hardware": hardware,
        "defaults": _defaults_block(str((cfg.get("defaults") or {}).get("path") or ""),
                                    defaults_text,
                                    (cfg.get("defaults") or {}).get("sha")),
        "optiscaler": {"installed": bool(opti.get("installed")), "version": str(opti.get("version") or ""),
                       **mc.optiscaler_view(template, overrides.get("text") or "", overrides.get("sha"),
                                            str(overrides.get("path") or ""))},
        "presets": presets,
        "profile": mc.match_profile(mc.effective_values(mc.defaults_values(defaults_text), env),
                                    mc.overrides_of(overrides.get("text") or ""), presets, model),
        "env": [{"key": key, "var": f"WSQUASHFS_{key}"} for key in mc.ENV_KEYS if f"WSQUASHFS_{key}" in env],
        "platforms": platforms,          # plateformes dont il lit les réglages (None : inconnu)
        "warnings": {"lanceur": [], "optiscaler": [mc.WARN_OPTISCALER]},
    }


@router.put("/api/config/machines/{machine_id}/defaults")
def config_machine_defaults(settings: SettingsDep, machine_id: str, body: ConfigBody, preview: bool = False):
    """Écrit defaults.autorun du client (texte vide : fichier supprimé)."""
    _machine_row(settings, machine_id)
    _choix(body.text, body.values)
    with _erreurs():
        host = _host(settings, machine_id)
        block = host.config()["defaults"]
        mc.check_sha(block.get("sha"), body.base_sha)
        after = mc.compute_defaults(block.get("text") or "", body.text, body.values)
        if preview:
            return _preview(block.get("text") or "", after)
        return {"sha": host.config_defaults_put(after, body.base_sha).get("sha")}


@router.put("/api/config/machines/{machine_id}/optiscaler")
def config_machine_optiscaler(settings: SettingsDep, machine_id: str, body: OptiBody, preview: bool = False):
    """Écrit le modèle partiel OptiScaler du client (texte vide : fichier supprimé)."""
    _machine_row(settings, machine_id)
    _choix(body.text, body.values)
    with _erreurs():
        host = _host(settings, machine_id)
        opti = host.config().get("optiscaler") or {}
        overrides = opti.get("overrides") or {}
        mc.check_sha(overrides.get("sha"), body.base_sha)
        model = mc.model_values(mc.parse_optiscaler_schema(opti.get("template") or ""))
        current = overrides.get("text") or ""
        after = mc.compute_optiscaler(current, body.text, body.values, model)
        if preview:
            return _preview(current, after)
        return {"sha": host.config_optiscaler_put(after, body.base_sha).get("sha")}


# ------------------------------------------------------------------ plateformes (dossiers)

@router.get("/api/config/folders")
def config_folders(settings: SettingsDep):
    """Dossiers de système qui contiennent des images, avec leurs fichiers de réglages présents."""
    out = []
    for folder in mc.platform_folders(settings):
        base = Path(folder["path"])
        out.append({**folder, "defaults": mc.layer_path(base, mc.DEFAULTS_FILE).is_file(),
                    "optiscaler": mc.layer_path(base, mc.OPTI_FILE).is_file()})
    return {"folders": out}


@router.get("/api/config/folders/{folder_id}")
def config_folder(settings: SettingsDep, folder_id: str, machine: str | None = None):
    """Réglages d'une plateforme ; le modèle OptiScaler vient du client choisi (`machine`), sinon
    de la première machine qui l'a installé."""
    folder = _folder(settings, folder_id)
    base = Path(folder["path"])
    defaults_path, opti_path = mc.layer_path(base, mc.DEFAULTS_FILE), mc.layer_path(base, mc.OPTI_FILE)
    with _erreurs():
        defaults_text, defaults_sha = mc.read_layer(defaults_path)
        opti_text, opti_sha = mc.read_layer(opti_path)
        template, hardware = _reference(settings, machine)
    model = mc.model_values(mc.parse_optiscaler_schema(template))
    presets = mc.presets_for(model, hardware)
    return {
        "folder": folder,
        "defaults": _defaults_block(str(defaults_path), defaults_text, defaults_sha),
        "optiscaler": {"reference": bool(template),
                       **mc.optiscaler_view(template, opti_text, opti_sha, str(opti_path))},
        "presets": presets,
        "profile": mc.match_profile(mc.defaults_values(defaults_text), mc.overrides_of(opti_text), presets, model),
        "warnings": {"lanceur": [mc.WARN_PLATFORM], "optiscaler": [mc.WARN_PLATFORM, mc.WARN_OPTISCALER]},
    }


@router.put("/api/config/folders/{folder_id}/defaults")
def config_folder_defaults(settings: SettingsDep, folder_id: str, body: ConfigBody, preview: bool = False):
    """Écrit .defaults.autorun dans le dossier de plateforme (texte vide : fichier supprimé)."""
    path = mc.layer_path(Path(_folder(settings, folder_id)["path"]), mc.DEFAULTS_FILE)
    _choix(body.text, body.values)
    with _erreurs():
        current, sha = mc.read_layer(path)
        mc.check_sha(sha, body.base_sha)
        after = mc.compute_defaults(current, body.text, body.values)
        if preview:
            return _preview(current, after)
        return {"sha": mc.write_layer(path, after)}


@router.put("/api/config/folders/{folder_id}/optiscaler")
def config_folder_optiscaler(settings: SettingsDep, folder_id: str, body: OptiBody, preview: bool = False,
                             machine: str | None = None):
    """Écrit .optiscaler.ini dans le dossier de plateforme (texte vide : fichier supprimé)."""
    path = mc.layer_path(Path(_folder(settings, folder_id)["path"]), mc.OPTI_FILE)
    _choix(body.text, body.values)
    with _erreurs():
        current, sha = mc.read_layer(path)
        mc.check_sha(sha, body.base_sha)
        template = _reference_template(settings, machine) or (_reference_template(settings) if machine else "")
        model = mc.model_values(mc.parse_optiscaler_schema(template))
        after = mc.compute_optiscaler(current, body.text, body.values, model)
        if preview:
            return _preview(current, after)
        return {"sha": mc.write_layer(path, after)}
