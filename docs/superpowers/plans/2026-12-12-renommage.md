# Renommer une image ou un dossier de jeu — plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** « Renommer… » une image `.wsquashfs` ou un dossier `.pc` depuis l'onglet Images, sans perte de contexte, avec renommage de la copie installée chez les clients concernés (agent 18).

**Architecture:** Lanceur : `Syncer.RenameContext` déplace le contexte local d'un jeu ; route `POST /v1/games/rename` (agent 18). Manager : service `image_rename.py` (aperçu, refus, déplacements côté manager, renommages en attente par client), tâche de file `rename`, routes, fenêtre dans l'interface.

**Tech Stack:** Go 1.27 (lanceur, `internal/savesync`, `internal/agent`) ; Python 3.12 / FastAPI / pytest (manager) ; JS sans framework.

**Spec:** docs/superpowers/specs/2026-12-12-renommage-design.md (section « Précisions après relecture » comprise).

Dépôts : lanceur `/config/workspace/wsquashfs-launcher` (tâches L1-L2, branche `feat/agent-rename`), manager `/config/workspace/wsquashfs-manager` (tâches M1-M4, branche `feat/renommage`).
Tests lanceur : `export PATH=$HOME/.local/go/bin:$PATH; GOTOOLCHAIN=local go test ./...`, `gofmt -l cmd internal` vide.
Tests manager : `cd backend && .venv/bin/python -m pytest -q`, `.venv/bin/ruff check app tests`, `.venv/bin/mypy app`.

## Global Constraints

- Version d'agent annoncée : `"18"` (`agentVersion`, internal/agent/agent.go) ; manager : `RENAME_VERSION = 18` (app/services/agent.py).
- Contrat : `contract/agent-api.yaml` du lanceur est la source de vérité ; copie identique dans `backend/contract/agent-api.yaml` du manager (`make contract` dans le manager ; un test vérifie l'identité).
- Noms : règle `.wsquashfs` / `.pc` intouchable (`GameNameOf`, `game_name`, `ValidGame`, `valid_name`). Clé technique : `NameKey` / `TechName(name, system)` (lanceur), `saves.tech_name(name, system)` (manager). Noms `dossier:` / `switch:` refusés.
- Un client hors ligne n'est jamais un échec : renommage en attente, rejoué à son retour avant les rattrapages d'archives et les désinstallations reportées.
- Identité locale du client avec numéro Steam : il ne met à jour que le nom, sans déplacer.
- L'ancien nom est ajouté aux `aliases` du `meta.json` de la réserve (`saves_store.add_aliases`).
- Textes en français ; jamais de clé technique comme nom affiché (sauf dans l'aperçu, pour expliquer le cas).
- Commits terminés par `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. Client dont l'identité locale a un numéro Steam alors que le manager n'en a pas : aucun déplacement côté client, seul le nom change (test L1 `TestRenameContextKeepsSteamGame`).
2. Nouvelle clé déjà occupée par un autre jeu chez un client : 409, rien déplacé, la copie installée garde son nom (test L2 `TestGamesRenameContextCollision`).
3. Renommage en attente puis client de retour avec agent < 18 : l'attente est abandonnée avec une note au journal, pas rejouée en boucle (test M1 `test_catch_up_old_agent_drops_pending`).
4. Retouche de forme (même clé) : aucun déplacement de réserve ni d'archive, seuls les fichiers changent (test M2 `test_same_key_moves_nothing`).
5. Échec au milieu du renommage des fichiers du manager : les fichiers déjà renommés sont remis, rien d'autre n'est fait (test M3 `test_run_rename_file_error_rolls_back`).

---

### Task L1: `Syncer.RenameContext` (lanceur)

**Files:** Create `internal/savesync/rename.go`, `internal/savesync/rename_test.go`.

**Interfaces — Produces:**
- `func (s *Syncer) RenameContext(from, to, backupDir string) (RenameResult, error)` ; `from`, `to` : noms de jeu (sans extension) ; `backupDir` : dossier des archives `--erase` ("" : non traité).
- `type RenameResult struct { FromKey, ToKey string; Moved bool }`.
- `var ErrContextExists = errors.New("contexte déjà présent sous la nouvelle clé")`.
- Comportement : `fromKey := s.NameKey(from)` ; identité `LoadIdentity(fromKey)` avec `AppID != ""` → met à jour `Name = to` dans l'identité, `Moved=false`, `ToKey=fromKey`. Sinon `toKey := TechName(to, id.System)` (`id` : identité de `fromKey`, système "" si absente) ; égal à `fromKey` → met à jour le nom seulement. Sinon : si `saves/toKey` ou `.games/toKey.json` existe → `ErrContextExists` ; sinon renomme, s'ils existent : `saves/fromKey` → `saves/toKey`, `.games/fromKey.json` → `.games/toKey.json` (avec `Name = to`), chaque fichier d'état de synchro de `fromKey` (`syncStatePath`, sous `StateRoot()`, un par pair) → même chemin avec `toKey`, chaque `backupDir/fromKey-AAAAMMJJ-HHMMSS[-n].tar.(zst|gz)` → `toKey-…` (même suffixe ; motif exact, pour ne pas prendre `fromKeyX-…`). Rien à déplacer : `Moved=false`, pas d'erreur.

- [ ] Step 1: tests rouges : `TestRenameContextMovesEverything` (saves dir, identité avec nouveau nom, deux fichiers `.sync/a/`, `.sync/b/`, une sauvegarde `fromKey-20261212-101010.tar.zst` → tous sous `toKey`, `Moved=true`), `TestRenameContextSameKey` (`"F1 22"` → `"F1® 22 (2022)"` : rien déplacé, identité renommée si présente), `TestRenameContextKeepsSteamGame` (identité avec `AppID "1234"` : rien déplacé, `Name` mis à jour), `TestRenameContextCollision` (`saves/toKey` existe → `ErrContextExists`, `saves/fromKey` intact), `TestRenameContextNothing` (aucun contexte → `Moved=false`, nil).
- [ ] Step 2: `go test ./internal/savesync -run RenameContext` → FAIL (non défini).
- [ ] Step 3: implémenter (os.Rename ; vérifier toutes les collisions avant le premier déplacement).
- [ ] Step 4: même commande → PASS ; `go test ./...` → ok ; gofmt vide.
- [ ] Step 5: commit `feat(savesync): déplacer le contexte d'un jeu renommé`.

### Task L2: route `POST /v1/games/rename` (agent 18), contrat, docs

**Files:** Modify `internal/agent/games.go` (handler `gamesRename`), `internal/agent/http.go` (route `s.auth`), `internal/agent/agent.go` (`agentVersion = "18"` ; champ `BackupDir func() string` dans `Env`, facultatif), `cmd/wsquashfs-launcher/` (là où `agent.Env` est rempli : `BackupDir: backupDir`), `contract/agent-api.yaml`, `docs/agent.md`, `README.md` ; Test `internal/agent/games_test.go`, `internal/agent/contract_test.go` si la liste des routes y est tenue.

**Interfaces:**
- Consumes: L1.
- Produces: requête JSON `{"from": "<nom>", "to": "<nom>", "folder": false}` ; réponse 200 `{"renamed": bool, "moved": bool, "from_key": "...", "to_key": "..."}` ; `renamed` faux si la copie n'est pas dans le dossier des jeux (le contexte est quand même traité). Erreurs : 400 nom invalide (`checkGamesName` sur `<nom>.wsquashfs`, ou `ValidGame` pour un dossier), 409 `"jeu monté ou en cours"` (`LockIdleGame` sur l'ancien **et** le nouveau nom, et `takeUpload`), 409 `"cible déjà présente"` (fichier/dossier cible existe), 409 `"contexte déjà présent sous la nouvelle clé"` (`ErrContextExists`). `folder: true` → dossier `<nom>.pc` (`gamesFolderExt`).
- Contexte : `s.env.Syncer()` (toujours fourni, cf. saves.go) ; `Env` rempli dans `cmd/wsquashfs-launcher/agent_env.go`.
- Ordre : vérifications, puis `RenameContext(from, to, backupDir)`, puis renommage de la copie installée (si `RenameContext` échoue : rien n'est renommé).

- [ ] Step 1: tests rouges : `TestGamesRenameImage` (copie `A.wsquashfs` → `B.wsquashfs`, contexte déplacé), `TestGamesRenameFolder` (`A.pc` → `B.pc`), `TestGamesRenameNotInstalled` (200, `renamed:false`), `TestGamesRenameTargetExists` (409), `TestGamesRenameContextCollision` (409, copie et contexte intacts), `TestGamesRenameBusy` (`LockIdleGame` faux → 409) ; `/v1/info` annonce `"18"`.
- [ ] Step 2: `go test ./internal/agent -run GamesRename` → FAIL.
- [ ] Step 3: implémenter ; contrat (`/v1/games/rename`, schémas, codes) ; docs (une entrée dans la liste des routes de docs/agent.md, une ligne dans README).
- [ ] Step 4: `go test ./...` → ok (tests de contrat compris) ; gofmt vide.
- [ ] Step 5: commit `feat(agent): renommer un jeu installé et son contexte (agent 18)`.

### Task M1: client agent 18 et renommages en attente (manager)

**Files:** Modify `backend/app/services/agent.py` (`RENAME_VERSION = 18`, `AgentHost.games_rename(self, src: str, dst: str, folder: bool, timeout: float = 120) -> dict`, POST `/v1/games/rename`, 409 → `ManagerError` avec le détail), `backend/contract/agent-api.yaml` (`make contract`), `backend/app/services/archive_watch.py` (`_catch_up`) ; Create `backend/app/services/image_rename.py` (partie attente seulement), Test `backend/tests/test_image_rename.py`.

**Interfaces — Produces** (dans `image_rename.py`) :
- `PENDING_FILE = "rename_pending.json"` ; `add_pending(settings, machine_id: str, src: str, dst: str, folder: bool) -> None` (liste ordonnée par client) ; `pending_for(settings, machine_id) -> list[dict]` (`{"from","to","folder"}`) ; `drop_first(settings, machine_id) -> None`.
- `catch_up(settings, machine_id) -> None` : rejoue dans l'ordre ; agent < `RENAME_VERSION` → abandonne toutes ses attentes avec `log.warning` ; 409 « en cours » → s'arrête et garde ; autre 409 (cible ou contexte) → abandonne cette entrée avec `log.warning` ; injoignable → s'arrête et garde.
- `_catch_up` d'archive_watch appelle `image_rename.catch_up` **avant** `image_delete.catch_up`, chacun dans un `try/except Exception: log.exception(...)`.

- [ ] Step 1: tests rouges : `test_pending_rename_keeps_order`, `test_catch_up_replays_in_order` (A→B puis B→C : deux appels `games_rename` dans l'ordre, attente vide), `test_catch_up_busy_keeps_pending`, `test_catch_up_old_agent_drops_pending`, `test_catch_up_runs_before_uninstall` (ordre des appels avec `image_delete.catch_up`).
- [ ] Step 2: `pytest -q tests/test_image_rename.py` → FAIL.
- [ ] Step 3: implémenter (fixtures de tests/test_archive_watch.py comme dans tests/test_image_delete.py : `clock, settings, watch = _aw.clock, _aw.settings, _aw.watch`).
- [ ] Step 4: suite entière, ruff, mypy → verts (test d'identité du contrat compris).
- [ ] Step 5: commit `feat(saves): renommages en attente par client (agent 18)`.

### Task M2: aperçu, refus et déplacements côté manager

**Files:** Modify `backend/app/services/image_rename.py` ; Test `backend/tests/test_image_rename.py`.

**Interfaces — Produces:**
- `plan(settings, info: ImageInfo, new_name: str, status: dict) -> dict` → `{name, new_name, folder: bool, files: [{"from","to"}], from_key, to_key, case: "forme"|"steam"|"contexte", installed: [{id,name,version}], offline: [{id,name}], old_agents: [{id,name}], refusal: str}`. `case` : clés égales → `"forme"` ; `info.steam_appid` → `"steam"` ; sinon `"contexte"`.
- `refusal` (premier trouvé) : nom invalide (`valid_name`) ou identique ; cible présente sur le disque ; `to_key` utilisée par une autre image de la bibliothèque (`scan.library_keys`), par une réserve (`reserve_dir(to_key)` existe) ou une archive (`saves_archive.is_archived`) — sauf `case == "forme"` ; jeu en cours (`scan.image_in_use`) ; `.old` à valider (`rebuild.pending_backup`) ; conflit (`saves_sync.conflict_versions`).
- `rename_files(info: ImageInfo, new_name: str) -> list[tuple[Path, Path]]` : image ou dossier `.pc`, puis voisins au nom exact (`.old`, `.sb-old`, `.autorun`, `.keys`) et voisin rapproché non partagé (`image_delete._shared`) ; en cas d'`OSError`, remet les fichiers déjà renommés et relève `ManagerError`.
- `move_context(settings, from_key: str, to_key: str, old_name: str, new_name: str) -> None` : rien si clés égales ; sinon déplace `reserve_dir(from_key)` → `reserve_dir(to_key)`, `saves_archive._folder` idem, échéance archive_watch (clé du fichier de `_path`) ; met `name = new_name` dans `meta.json`/`archive.json` ; `add_aliases(settings, to_key, {old_name})` ; renomme les entrées `uninstall_pending.json` de `old_name` vers `new_name`.

- [ ] Step 1: tests rouges : `test_plan_cases` (forme / steam / contexte), `test_plan_refuses_taken_key`, `test_plan_targets_only_installed_clients` (installé, hors ligne, agent 17 dans `old_agents`), `test_rename_files_with_neighbours`, `test_rename_files_rolls_back_on_error`, `test_move_context_moves_reserve_archive_and_alias`, `test_same_key_moves_nothing`.
- [ ] Step 2: `pytest -q tests/test_image_rename.py` → FAIL.
- [ ] Step 3: implémenter.
- [ ] Step 4: suite, ruff, mypy → verts.
- [ ] Step 5: commit `feat(images): aperçu et déplacements du renommage`.

### Task M3: tâche « rename » et routes

**Files:** Modify `backend/app/services/image_rename.py` (`run_rename`), `backend/app/deps.py` (handler `"rename"` via `connected_task`, import `from .services.image_rename import run_rename`), `backend/tests/test_mode.py` (ajouter `"rename": "run_rename"`), `backend/app/services/task_lanes.py` (`rename` : `{ALL_CLIENTS, DISK}`), `backend/app/routes/images.py` ; Test `backend/tests/test_image_rename.py`, `backend/tests/test_api.py`.

**Interfaces:**
- `run_rename(settings, task, job) -> str` ; params `{name, new_name, folder, from_key, to_key, installed: [ids], offline: [ids]}` ; ordre : refus revérifié (sans interroger les clients) → `rename_files` → `move_context` → `library_index.refresh_library(settings, force=False)` → `games_rename` sur `installed` (agent ≥ 18 ; < 18 : note ; `AgentUnreachable` → `add_pending`) → `add_pending` pour `offline` ; résultat dans `params["result"] = {"files": [...], "moved": bool, "results": [...]}`.
- Routes : `POST /api/image/rename/preview {id, name}` → `plan(...) | {id}` ; `POST /api/image/rename {id, name}` → `{task}` ou 409 avec la raison. Mode autonome : clients ignorés (`installed`/`offline` vides) mais renommage permis.

- [ ] Step 1: tests rouges : `test_run_rename_order`, `test_run_rename_file_error_rolls_back` (rien d'autre appelé), `test_run_rename_unreachable_becomes_pending`, `test_run_rename_old_agent_notes`, `test_image_rename_route_preview_and_submit` (test_api, client fixture).
- [ ] Step 2: FAIL.
- [ ] Step 3: implémenter.
- [ ] Step 4: suite, ruff, mypy → verts.
- [ ] Step 5: commit `feat(images): tâche de renommage et routes`.

### Task M4: interface, aide, README

**Files:** Create `frontend/assets/js/image-rename.js` (`openImageRename(item)`, `init()`) ; Modify `frontend/index.html` (dialogue `#dlg-image-rename` : champ `#ir-name`, zone `#ir-preview`, bouton `#ir-run`), `frontend/assets/js/main.js` (`initImageRename()`), `frontend/assets/js/actions.js` (menu ⋯ : « Renommer… », icône `pen`, pour image et dossier `.pc`), `frontend/assets/help.html`, `README.md`.

- [ ] Step 1: fenêtre : saisie (préremplie avec le nom actuel), aperçu rafraîchi 400 ms après la frappe (`/api/image/rename/preview`) : fichiers ancien → nouveau, cas en clair (« Retouche de forme : tout suit » / « Numéro Steam : tout suit » / « Changement de nom : sauvegardes déplacées de <clé> vers <clé> »), clients renommés, hors ligne (à leur retour), lanceurs à mettre à jour, ou la raison du refus ; bouton désactivé si refus.
- [ ] Step 2: après lancement : `queued(...)`, fiche fermée (`closeDetail`), `loadLibrary()`.
- [ ] Step 3: vérification en navigateur headless (serveur de test, cf. mémoire dev-environment) : renommer une copie d'image de test, capture de la fenêtre, fichier renommé sur le disque, aucune erreur de page.
- [ ] Step 4: aide (Images : « Renommer… ») et README (section « Renommer une image »).
- [ ] Step 5: commit `feat(images): renommer une image ou un dossier depuis l'onglet Images`.
