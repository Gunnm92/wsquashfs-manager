"""Actions en masse sur plusieurs images : autorun, fichiers, vérification, illustration,
sauvegardes, inscription des surcharges, validation des .old."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from .. import library_index, task_submit
from ..config import Settings
from ..deps import QueueDep, SettingsDep
from ..models import ImageInfo
from ..services import art_choice, scan
from ..services.artwork import embedded_cover
from ..services.autorun import KEY_NAME_RE, Autorun, apply_ops, decode_autorun, override_path
from ..services.diskspace import existing_parent
from ..services.errors import ManagerError
from ..services.operations import (
    autorun_sha,
    commit_params,
    effective_autorun,
    image_autorun,
    pack_target,
    plan_autorun,
    plan_files,
    write_folder_autorun,
    write_override,
)
from ..services.rebuild import validate_backup
from ..services.tasks import TaskQueue

router = APIRouter()
logger = logging.getLogger("wsquashfs-manager")


class AutorunOp(BaseModel):
    op: Literal["set", "remove", "replace"]
    key: str | None = None
    value: str | None = None
    template: str | None = None

    @model_validator(mode="after")
    def _check(self) -> AutorunOp:
        if self.op in ("set", "remove") and not (self.key and KEY_NAME_RE.match(self.key)):
            raise ValueError(f"nom de clé invalide : {self.key!r}")
        if self.op == "set" and (self.value is None or "\n" in self.value or "\r" in self.value):
            raise ValueError("valeur absente ou sur plusieurs lignes")
        if self.op == "replace" and not (self.template or "").strip():
            raise ValueError("modèle vide")
        return self


class MassAutorun(BaseModel):
    ids: list[str] = Field(min_length=1)
    ops: list[AutorunOp] = Field(min_length=1)
    when: Literal["now", "night"] = "now"
    # image : reconstruction ; override : surcharge, effet immédiat
    target: Literal["image", "override"] = "image"

    def params(self) -> dict:
        return {"ops": [op.model_dump(exclude_none=True) for op in self.ops]}

    def title(self) -> str:
        parts = []
        for op in self.ops:
            if op.op == "set":
                parts.append(f"{op.key}={op.value}")
            elif op.op == "remove":
                parts.append(f"−{op.key}")
            else:
                parts.append("modèle")
        return ", ".join(parts)


def _folder_blocked(queue: TaskQueue, info: ImageInfo, wanted: Autorun) -> str | None:
    """Ce qui empêche d'écrire l'autorun d'un dossier de jeu maintenant."""
    if queue.active_for(scan.image_id(pack_target(info.path), info.system)):
        return "compression en file ou en cours"
    return None if wanted.get("CMD") else "autorun sans CMD"


def _write_folder(settings: Settings, queue: TaskQueue, info: ImageInfo, wanted: Autorun,
                  folders: list[str], skipped: list[dict]) -> None:
    """Écrit `wanted` (surcharge éventuelle comprise) dans l'autorun.cmd du dossier."""
    reason = _folder_blocked(queue, info, wanted)
    if reason is None:
        _, data, encoding = image_autorun(settings, info.path)
        try:
            write_folder_autorun(info.path, wanted, encoding, autorun_sha(data), drop_override=True)
        except ManagerError as exc:
            reason = str(exc)
    if reason is None:
        folders.append(info.id)
    else:
        skipped.append({"id": info.id, "reason": reason})


@router.post("/api/mass/autorun/preview")
def mass_autorun_preview(settings: SettingsDep, queue: QueueDep, body: MassAutorun):
    """Aperçu image par image, et espace disque nécessaire (chaque image
    reconstruite garde son .old jusqu'à validation)."""
    items: list[dict] = []
    needs: dict[str, dict] = {}
    for image_id in body.ids:
        try:
            info = library_index.find_image(settings, image_id)
        except HTTPException:
            items.append({"id": image_id, "error": "image inconnue"})
            continue
        folder = info.kind == "folder"
        if body.target == "override" or folder:
            # Surcharge, ou autorun.cmd d'un dossier : comparé à l'autorun effectif, rien n'est reconstruit
            current = effective_autorun(settings, info.path)
            wanted = apply_ops(current, body.params()["ops"], info.name, info.system)
            changed = current is None or wanted.render() != current.render()
            items.append({"id": image_id, "name": info.name,
                          "before": current.render() if current else None,
                          "after": wanted.render(), "changed": changed,
                          "issues": wanted.validate(set(scan.list_files(settings, info.path))),
                          "blocked": _folder_blocked(queue, info, wanted) if folder and changed else None,
                          "folder": folder})
            continue
        try:
            plan = plan_autorun(settings, info.path, info.name, info.system, body.params())
        except ManagerError as exc:
            items.append({"id": image_id, "name": info.name, "error": str(exc)})
            continue
        before = decode_autorun(plan.before)[0] if plan.before is not None else None
        blocked = task_submit.blocked_reason(queue, info) if plan.changed else None
        items.append({"id": image_id, "name": info.name, "before": before,
                      "after": plan.after_text, "changed": plan.changed,
                      "issues": plan.issues, "blocked": blocked})
        if plan.changed and not blocked:
            fs = str(existing_parent(info.path.parent))
            entry = needs.setdefault(fs, {"path": fs, "needed": 0,
                                          "free": shutil.disk_usage(fs).free})
            entry["needed"] += info.size
    return {"items": items, "space": list(needs.values()),
            "ready": sum(1 for i in items if i.get("changed") and not i.get("blocked")
                         and not i.get("error"))}


@router.post("/api/mass/autorun")
def mass_autorun(settings: SettingsDep, queue: QueueDep, body: MassAutorun):
    """Crée une tâche par image modifiée ; les autres sont listées avec la raison.
    En surcharge (target=override), écrit tout de suite les surcharges, sans tâche.
    Dossiers de jeu : `autorun.cmd` écrit tout de suite dans le dossier, quelle que soit la cible."""
    created: list[str] = []
    skipped: list[dict] = []
    folders: list[str] = []
    params, title = body.params(), body.title()
    if body.target == "override":
        written = []
        for image_id in body.ids:
            try:
                info = library_index.find_image(settings, image_id)
            except HTTPException as exc:
                skipped.append({"id": image_id, "reason": exc.detail})
                continue
            current = effective_autorun(settings, info.path)
            wanted = apply_ops(current, params["ops"], info.name, info.system)
            if current is not None and wanted.render() == current.render():
                skipped.append({"id": image_id, "reason": "aucun changement"})
                continue
            if info.kind == "folder":
                _write_folder(settings, queue, info, wanted, folders, skipped)
                continue
            write_override(settings, info.path, wanted)
            written.append(image_id)
        library_index.refresh_library(settings, force=False)
        return {"tasks": [], "overrides": written, "folders": folders, "skipped": skipped}
    for image_id in body.ids:
        try:
            info = library_index.find_image(settings, image_id)
            if info.kind == "folder":
                current = effective_autorun(settings, info.path)
                wanted = apply_ops(current, params["ops"], info.name, info.system)
                if current is not None and wanted.render() == current.render():
                    skipped.append({"id": image_id, "reason": "aucun changement"})
                else:
                    _write_folder(settings, queue, info, wanted, folders, skipped)
                continue
            plan = plan_autorun(settings, info.path, info.name, info.system, params,
                                validate=False)
        except (HTTPException, ManagerError) as exc:
            skipped.append({"id": image_id, "reason": getattr(exc, "detail", str(exc))})
            continue
        has_override = override_path(info.path).exists()
        if not plan.changed and not has_override:
            skipped.append({"id": image_id, "reason": "aucun changement"})
            continue
        task_params = {**params, "drop_override": True} if has_override else params
        try:
            created.append(task_submit.submit(queue, info, "autorun", task_params, title,
                                   night=body.when == "night").id)
        except HTTPException as exc:
            skipped.append({"id": image_id, "reason": exc.detail})
    if folders:
        library_index.refresh_library(settings, force=False)
    return {"tasks": created, "folders": folders, "skipped": skipped}


class MassIds(BaseModel):
    ids: list[str] = Field(min_length=1)
    when: Literal["now", "night"] = "now"


class FileCopy(BaseModel):
    dest: str = Field(min_length=1)       # chemin dans l'image ({exe_dir}, {name}…)
    source: str = Field(min_length=1)     # fichier sur le serveur

    @field_validator("source")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if not Path(value).is_absolute():
            raise ValueError("chemin source absolu attendu (fichier sur le serveur)")
        return value


class RegValue(BaseModel):
    file: Literal["user.reg", "system.reg"] = "user.reg"
    # ex. Software\\Wine\\AppDefaults\\{exe_name}\\DllOverrides
    key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    value: str

    @field_validator("key", "name", "value")
    @classmethod
    def _single_line(cls, value: str) -> str:
        if "\n" in value or "\r" in value:
            raise ValueError("une seule ligne attendue")
        return value


class MassFiles(BaseModel):
    ids: list[str] = Field(min_length=1)
    copy_: list[FileCopy] = Field(default_factory=list, alias="copy")
    delete: list[str] = Field(default_factory=list)
    reg: list[RegValue] = Field(default_factory=list)
    when: Literal["now", "night"] = "now"

    @model_validator(mode="after")
    def _not_empty(self) -> MassFiles:
        if not (self.copy_ or self.delete or self.reg):
            raise ValueError("aucune opération")
        return self

    def params(self) -> dict:
        return {"copy": [c.model_dump() for c in self.copy_], "delete": self.delete,
                "reg": [r.model_dump() for r in self.reg]}

    def title(self) -> str:
        parts = [f"+{Path(c.dest).name}" for c in self.copy_]
        parts += [f"−{Path(d).name}" for d in self.delete]
        parts += [f"reg {r.name}={r.value}" for r in self.reg]
        return ", ".join(parts)


@router.post("/api/mass/files/preview")
def mass_files_preview(settings: SettingsDep, queue: QueueDep, body: MassFiles):
    """Aperçu : fichiers ajoutés/remplacés/supprimés et valeurs de registre,
    image par image, avec les sauvegardes qui masqueraient un changement."""
    items: list[dict] = []
    needs: dict[str, dict] = {}
    for image_id in body.ids:
        try:
            info = library_index.find_image(settings, image_id)
        except HTTPException:
            items.append({"id": image_id, "error": "image inconnue"})
            continue
        try:
            plan = plan_files(settings, info.path, info.name, info.system, body.params())
        except ManagerError as exc:
            items.append({"id": image_id, "name": info.name, "error": str(exc)})
            continue
        rebuilds = not plan.changes.is_empty()
        blocked = task_submit.blocked_reason(queue, info, rebuilds) if plan.changed else None
        items.append({"id": image_id, "name": info.name, "changed": plan.changed,
                      "actions": plan.actions, "warnings": plan.warnings, "blocked": blocked})
        if rebuilds and not blocked:
            fs = str(existing_parent(info.path.parent))
            entry = needs.setdefault(fs, {"path": fs, "needed": 0,
                                          "free": shutil.disk_usage(fs).free})
            entry["needed"] += info.size
    return {"items": items, "space": list(needs.values()),
            "ready": sum(1 for i in items if i.get("changed") and not i.get("blocked")
                         and not i.get("error"))}


@router.post("/api/mass/files")
def mass_files(settings: SettingsDep, queue: QueueDep, body: MassFiles):
    created, skipped = [], []
    params, title = body.params(), body.title()
    for image_id in body.ids:
        try:
            info = library_index.find_image(settings, image_id)
            plan = plan_files(settings, info.path, info.name, info.system, params)
        except (HTTPException, ManagerError) as exc:
            skipped.append({"id": image_id, "reason": getattr(exc, "detail", str(exc))})
            continue
        if not plan.changed:
            skipped.append({"id": image_id, "reason": "aucun changement"})
            continue
        try:
            created.append(task_submit.submit(queue, info, "files", params, title,
                                   rebuild=not plan.changes.is_empty(),
                                   night=body.when == "night").id)
        except HTTPException as exc:
            skipped.append({"id": image_id, "reason": exc.detail})
    return {"tasks": created, "skipped": skipped}


@router.post("/api/mass/verify")
def mass_verify(settings: SettingsDep, queue: QueueDep, body: MassIds):
    """Vérification d'intégrité (lecture seule), une tâche par image."""
    created, skipped = [], []
    for image_id in body.ids:
        try:
            info = library_index.find_image(settings, image_id)
            created.append(task_submit.submit(queue, info, "verify", {}, "vérification", rebuild=False,
                                   night=body.when == "night").id)
        except HTTPException as exc:
            skipped.append({"id": image_id, "reason": exc.detail})
    return {"tasks": created, "skipped": skipped}


class MassCover(MassIds):
    # replace : remplace l'illustration intégrée par reconstruction (ancienne en .old)
    replace: bool = False
    # choices : {id d'image: clé du candidat de l'aperçu} (GET /api/image/art/candidates)
    choices: dict[str, str] = Field(default_factory=dict)

    @field_validator("choices")
    @classmethod
    def _cles(cls, value: dict[str, str]) -> dict[str, str]:
        if not all(art_choice.cle_valide(key) for key in value.values()):
            raise ValueError("clé de candidat invalide (sgdb:<id>, es ou icon)")
        return value


REFUS_REMPLACEMENT = "choisir l'illustration dans l'aperçu avant de remplacer"


@router.post("/api/mass/cover")
def mass_cover(settings: SettingsDep, queue: QueueDep, body: MassCover):
    """Illustration ajoutée aux images qui n'en ont pas, sans reconstruction
    (mksquashfs en ajout), une tâche par image. Avec `replace`, l'illustration
    déjà intégrée est remplacée par reconstruction (ancienne image gardée en .old) ;
    ce remplacement exige un choix (`choices`) pour chaque image déjà illustrée : sans
    choix, l'image est refusée dans `skipped`. Un choix porte exactement le candidat choisi."""
    created, skipped = [], []
    title = "Remplacement de l'illustration" if body.replace else "illustration"
    for image_id in body.ids:
        try:
            info = library_index.find_image(settings, image_id)
            choice = body.choices.get(image_id)
            if body.replace and choice is None and embedded_cover(settings, info.path) is not None:
                skipped.append({"id": image_id, "reason": REFUS_REMPLACEMENT})
                continue
            params: dict = {"replace": body.replace}
            if choice is not None:
                params["choice"] = choice
            created.append(task_submit.submit(queue, info, "cover", params, title,
                                   rebuild=body.replace, night=body.when == "night").id)
        except HTTPException as exc:
            skipped.append({"id": image_id, "reason": exc.detail})
    return {"tasks": created, "skipped": skipped}


@router.post("/api/mass/saves/reset")
def mass_saves_reset(settings: SettingsDep, queue: QueueDep, body: MassIds):
    done, skipped = [], []
    for image_id in body.ids:
        try:
            done.append({"id": image_id, "renamed": task_submit.reset_saves(settings, queue, image_id)})
        except HTTPException as exc:
            skipped.append({"id": image_id, "reason": exc.detail})
    return {"done": done, "skipped": skipped}


@router.post("/api/mass/override/commit")
def mass_override_commit(settings: SettingsDep, queue: QueueDep, body: MassIds):
    """« Inscrire dans l'image » : reconstruit chaque image avec son autorun
    effectif, puis supprime sa surcharge. Dossier de jeu : surcharge reportée tout de suite
    dans son `autorun.cmd`."""
    created: list[str] = []
    skipped: list[dict] = []
    folders: list[str] = []
    for image_id in body.ids:
        try:
            info = library_index.find_image(settings, image_id)
        except HTTPException as exc:
            skipped.append({"id": image_id, "reason": exc.detail})
            continue
        params = commit_params(settings, info.path)
        if params is None:
            skipped.append({"id": image_id, "reason": "pas de surcharge"})
            continue
        if info.kind == "folder":
            wanted = effective_autorun(settings, info.path)
            assert wanted is not None           # surcharge présente (commit_params) : autorun fusionné
            _write_folder(settings, queue, info, wanted, folders, skipped)
            continue
        try:
            created.append(task_submit.submit(queue, info, "autorun", params, "surcharge inscrite dans l'image",
                                   night=body.when == "night").id)
        except HTTPException as exc:
            skipped.append({"id": image_id, "reason": exc.detail})
    if folders:
        library_index.refresh_library(settings, force=False)
    return {"tasks": created, "folders": folders, "skipped": skipped}


@router.post("/api/mass/old/validate")
def mass_old_validate(settings: SettingsDep, queue: QueueDep, body: MassIds):
    done, skipped = [], []
    for image_id in body.ids:
        try:
            task_submit.old_action(settings, queue, image_id, validate_backup, fresh=False)
            done.append(image_id)
            logger.info(".old supprimé : %s", image_id)
        except HTTPException as exc:
            skipped.append({"id": image_id, "reason": exc.detail})
    if done:
        library_index.refresh_library(settings, force=False)      # une seule relecture, pas une par image
    return {"done": done, "skipped": skipped}
