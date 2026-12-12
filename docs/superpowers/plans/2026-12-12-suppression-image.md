# Supprimer une image — plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Supprimer une image depuis l'onglet Images : fichiers et voisins effacés, jeu désinstallé des seuls clients concernés (reporté pour un client hors ligne), sauvegardes archivées aussitôt.

**Architecture:** Un service `image_delete.py` (aperçu, refus, exécution) appelé par une nouvelle tâche de file `delete`, qui enchaîne des briques existantes : `install.uninstall`, `saves_sync.archive`. Les désinstallations reportées sont rattrapées au retour du client par `archive_watch._catch_up`, avant les effacements d'archives reportés.

**Tech Stack:** FastAPI, Python 3.12, pytest ; interface en JS sans framework (`frontend/assets/js`).

**Spec:** docs/superpowers/specs/2026-12-12-suppression-image-design.md

## Global Constraints

- Sauvegardes : archivées tout de suite (`saves_sync.archive(settings, [game], origin="delete")`), jamais supprimées.
- Clients : n'interroger et ne toucher que ceux où le jeu est installé ; un client hors ligne n'est jamais un échec (« <client> hors ligne : désinstallation à son retour »).
- Refus avant toute suppression : conflit de sauvegardes, ou client joignable avec une copie plus récente (`saves_sync._client_ahead(..., auto=False)`), ou tâche déjà en cours sur l'image.
- Voisins supprimés : `.wsquashfs.old`, `.wsquashfs.sb-old`, `.wsquashfs.autorun`, `.keys` (règle des voisins : `scan.neighbor_file`).
- Images `.wsquashfs` seulement : dossiers `.pc` et `.wine` hors périmètre. Pas de corbeille.
- Textes en français ; aide (`#h-…` de index.html) et README mis à jour.

## Review Focus

1. Jeu installé sur un client hors ligne : la tâche réussit, désinstallation inscrite en attente, puis faite au retour avant l'effacement des sauvegardes archivées (test de Task 1).
2. Image renommée par numéro Steam (clé de réserve ≠ nom du fichier) : l'archivage vise la clé de réserve (`saves_keys`/`resolve_games`), pas le nom du fichier (test de Task 2).
3. Échec de suppression d'un fichier (droits) : rien n'est désinstallé ni archivé, la tâche échoue avec la raison (test de Task 2).
4. Bibliothèque relue pendant la tâche : l'image supprimée ne réapparaît pas dans `library_keys` (sinon `archive_refusal` répond « image présente ») (test de Task 2).
5. Sélection multiple avec une image refusée : les autres partent, la refusée est listée avec sa raison (test de Task 3).

---

### Task 1: Service `image_delete` — voisins, aperçu, refus, désinstallations reportées

**Files:**
- Create: `backend/app/services/image_delete.py`
- Modify: `backend/app/services/scan.py` (ajouter `forget_image`), `backend/app/services/archive_watch.py` (`_catch_up`)
- Test: `backend/tests/test_image_delete.py`

**Interfaces:**
- Produces:
  - `siblings(image: Path) -> list[Path]` : image d'abord, puis voisins existants.
  - `preview(settings, images: list[Path], status: dict) -> list[dict]` : par image `{name, game, files:[{name, size}], installed:[{id, name}], offline:[{id, name}], saves: bool, refusal: str}` ; `status` = `install.status(settings)` lu une fois par l'appelant.
  - `refusal(settings, game: str, status: dict) -> str`.
  - `PENDING_FILE = "uninstall_pending.json"` dans `settings.state_dir` ; `add_pending(settings, name: str, machine_ids: list[str])`, `pending_for(settings, machine_id) -> list[str]`, `drop_pending(settings, name, machine_id)`.
  - `scan.forget_image(settings, key: str) -> None` : retire la clé de `_library_keys`, `_library_names`, `_library_appids`.
- Comportement : un client hors ligne (`ok` faux dans `status`) est listé dans `offline` (on ne sait pas s'il a le jeu) ; un client joignable sans le jeu n'apparaît nulle part.

- [ ] Step 1: tests (rouges) :
  - `test_siblings_lists_existing_neighbours` : image + `.old` + `.autorun` présents, `.sb-old` absent → exactement ces trois chemins.
  - `test_preview_targets_only_installed_clients` : status avec SteamBox (jeu installé), aibox (joignable, sans le jeu), steamdeck (`ok: False`) → `installed == [SteamBox]`, `offline == [steamdeck]`, aibox absent.
  - `test_refusal_conflict_and_client_ahead` : conflit → raison non vide ; client joignable en avance → « copie plus récente sur … ».
  - `test_catch_up_uninstalls_before_archive_discard` : en attente `{steamdeck: [jeu]}` ; au retour, `games_delete` appelé avant `saves_delete`, puis l'attente est vidée.
- [ ] Step 2: `.venv/bin/python -m pytest -q tests/test_image_delete.py` → FAIL (module absent).
- [ ] Step 3: implémenter ; `_catch_up` traite `pending_for(machine_id)` en premier (`install.uninstall`, puis `drop_pending` si `ok`).
- [ ] Step 4: même commande → PASS.
- [ ] Step 5: commit `feat(images): service de suppression d'une image (aperçu, refus, désinstallations reportées)`.

### Task 2: Tâche `delete` et routes

**Files:**
- Modify: `backend/app/services/image_delete.py` (`run_delete`), `backend/app/deps.py` (handler `"delete"` via `connected_task`), `backend/app/services/task_lanes.py` (voie image + clients `params["machines"]` + `DISK`), `backend/app/routes/images.py`
- Test: `backend/tests/test_image_delete.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `run_delete(settings, task, job) -> str` ; `params = {game, machines: [ids installés], offline: [ids]}` ; résultat dans `params["result"] = {files:[...], results:[...]}`.
  - `POST /api/image/delete/preview` `{ids}` → `{items: [preview…]}` ; `POST /api/image/delete` `{ids}` → `{tasks: [...], skipped: [{id, reason}]}` (même forme que `/api/folders/delete`).
- Ordre dans `run_delete` : refus revérifié → suppression des fichiers (`siblings`, échec = tâche en échec, rien d'autre) → `scan.forget_image` → `install.uninstall` sur `machines` (client injoignable entre-temps → `add_pending`) → `add_pending` pour `offline` → `saves_sync.archive([game], origin="delete")` (refus d'archivage noté, pas un échec : l'archivage automatique prend le relais).

- [ ] Step 1: tests (rouges) : `test_run_delete_order` (fichiers absents, uninstall SteamBox, attente steamdeck, archive appelée avec la clé de réserve), `test_run_delete_file_error_stops` (suppression impossible → ni uninstall ni archive), `test_forget_image_survives_until_rescan`, `test_route_skips_refused_and_queues_others`.
- [ ] Step 2: `pytest -q tests/test_image_delete.py` → FAIL.
- [ ] Step 3: implémenter.
- [ ] Step 4: `pytest -q` (suite entière), `ruff check app tests`, `mypy app` → verts.
- [ ] Step 5: commit `feat(images): tâche de suppression d'une image`.

### Task 3: Interface, aide, README

**Files:**
- Modify: `frontend/index.html` (dialogue `#dlg-image-delete`, aide), `frontend/assets/js/selbar.js` (bouton de sélection), menu … d'une image (même fichier que « Désinstaller »), `README.md`

- [ ] Step 1: menu … d'une image et barre de sélection → « Supprimer… » ; le dialogue appelle `/delete/preview` et affiche, par image : fichiers et taille, « Désinstallé de », « hors ligne → à son retour », « Sauvegardes : archivées (restaurables si l'image revient) », ou la raison du refus ; bouton Supprimer désactivé si tout est refusé.
- [ ] Step 2: vérification en navigateur headless sur une image de test (dossier roms temporaire), capture du dialogue.
- [ ] Step 3: aide et README (une ligne sous Images).
- [ ] Step 4: commit `feat(images): supprimer une image depuis l'onglet Images`.
