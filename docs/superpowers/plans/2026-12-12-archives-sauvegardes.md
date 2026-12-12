# Archives des sauvegardes — plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** archiver sur le manager les sauvegardes d'un jeu dont l'image a disparu (automatiquement après 24 h, ou à la main), effacer toutes les autres copies, restaurer quand l'image revient, et pouvoir supprimer une archive.

**Architecture:** un module de stockage (`saves_archive.py`) range une copie unique sous `<réserve>/.archives/<jeu>/` ; une opération de tâche « saves » `archive` vérifie les conditions, copie, efface sur les clients (suppression définitive de l'agent 16) puis vide la réserve du jeu. Un module d'événements (`archive_watch.py`) arme un minuteur de 24 h quand une relecture de la ludothèque ne trouve plus l'image, restaure quand elle revient, et reprend les suppressions en attente quand un client répond. Aucun contrôle périodique.

**Tech Stack:** Python 3.12 / FastAPI / pytest (manager) ; Go (lanceur, dépôt voisin `../wsquashfs-launcher`) ; JS modules sans framework (interface).

**Spec:** `docs/superpowers/specs/2026-12-12-archives-sauvegardes-design.md`

## Global Constraints

- Délai de l'archivage automatique : **24 h** (`ARCHIVE_DELAY = 86400` s).
- Stockage : `<reserve_root>/.archives/<jeu>/archive.tar.gz` + `archive.json` ; écritures par `services/durable.py`.
- Une seule archive par jeu ; pas de restauration manuelle.
- Jeux concernés : `saves_status.kind_of(game) == "jeu"` seulement (ni dossiers déclarés, ni Switch).
- Archivage automatique et restauration : **mode connecté** seulement.
- Pas de contrôle périodique : relecture de la ludothèque, échéance du minuteur, réponse d'un client.
- Lanceur : `DELETE /v1/saves/tar?game=…&discard=1`, `x-since-agent: 16`, `agentVersion = "16"`. **Ne pas publier le lanceur** (binaire, `make build`, push) sans l'accord de l'utilisateur.
- Textes d'interface en français, tutoiement, comme le reste de l'interface.
- Suivi : TaskPlanner (`taskplanner_*`), une tâche par dépôt ; WORK_LOG à la clôture.

## Review Focus

1. **Partage roms démonté** : `/roms` vide ou illisible au moment d'une relecture → aucun minuteur armé, aucune archive (test Task 6).
2. **Client éteint qui a le jeu installé** : l'automatique ne doit pas archiver tant qu'un client associé est injoignable (test Task 4).
3. **Client en retard qui renvoie sa copie d'un jeu archivé** : ni la synchro auto ni `PUT /v1/saves/tar` ne recréent le jeu dans la réserve (tests Task 5).
4. **Redémarrage du manager pendant les 24 h** : l'échéance survit (fichier), une échéance passée est traitée au démarrage (test Task 6).
5. **Échec au milieu de l'archivage** (copie impossible, disque plein) : rien n'est effacé, ni sur les clients ni dans la réserve (test Task 4).

---

### Task 1: Lanceur — suppression définitive (agent 16)

Dépôt `../wsquashfs-launcher`.

**Files:**
- Modify: `internal/agent/saves.go` (`savesDelete`), `internal/agent/agent.go:57` (`agentVersion`)
- Modify: env de l'agent (là où `ArchiveUsers` est fourni) : nouveau crochet `DropBackups`
- Modify: `cmd/wsquashfs-launcher/backup.go` : `dropBackups(name string) (int, error)`
- Modify: `contract/agent-api.yaml` (paramètre `discard`, `SavesDeleteReply.dropped`)
- Test: `cmd/wsquashfs-launcher/sync_http_test.go`, `cmd/wsquashfs-launcher/backup_test.go`

**Interfaces:**
- Produces: `DELETE /v1/saves/tar?game=<jeu>&discard=1` → `200 {"archived": "", "removed": n, "dropped": k}` ; sans `discard`, comportement inchangé (`dropped` absent).

- [ ] **Step 1: tests qui échouent** — `TestSavesDeleteDiscard` : avec `discard=1`, les fichiers du jeu sont supprimés, aucune archive n'est créée dans `backupDir()`, les archives existantes `<jeu>-AAAAMMJJ-HHMMSS[-n].tar.{zst,gz}` de ce jeu sont supprimées et celles d'un autre jeu (y compris un nom qui commence pareil, `Split Fiction 2-…`) restent ; `dropped` vaut leur nombre. `TestSavesDeleteDiscardNothingSaved` : sans fichier de sauvegarde, `discard=1` supprime quand même les archives existantes (`removed: 0`). `TestDropBackups` : correspondance par `backupNameRe` groupe 1 **exact** (nom avec « : » remplacé par « - », comme `ArchiveLocal`).
- [ ] **Step 2:** `go test ./...` → les nouveaux tests échouent.
- [ ] **Step 3:** `dropBackups(name string) (int, error)` dans `backup.go` ; crochet `DropBackups func(name string) (int, error)` dans l'env ; `savesDelete` : si `discard=1`, pas d'`ArchiveLocal`, puis `RemoveFiles`, puis `DropBackups`. Le verrou du jeu (409 « jeu en cours ») s'applique comme avant. `agentVersion = "16"`. Contrat : paramètre `discard` (booléen « 1 », `x-since-agent: 16`), propriété `dropped` (entier ≥ 0, non requise).
- [ ] **Step 4:** `go test ./...` → tout passe (dont le test de contrat).
- [ ] **Step 5:** commit dans le lanceur (`feat(agent): suppression définitive des sauvegardes (agent 16)`). Pas de `make build` ni de push.

### Task 2: Manager — contrat et client de l'agent

**Files:**
- Modify: `backend/contract/` (`make contract`), `backend/app/services/agent.py` (`saves_delete`)
- Test: `backend/tests/test_agent.py`, `backend/tests/test_contract.py` (existant, doit passer)

**Interfaces:**
- Consumes: Task 1 (`discard=1`, `dropped`).
- Produces: `AgentHost.saves_delete(game: str, timeout: float = 120, discard: bool = False) -> dict` ; constante `DISCARD_VERSION = 16` dans `agent.py`.

- [ ] **Step 1: test qui échoue** — `test_saves_delete_discard_sends_the_parameter` : avec `discard=True`, la requête porte `discard=1` ; sans, pas de paramètre.
- [ ] **Step 2:** `make contract` puis `pytest tests/test_agent.py tests/test_contract.py -q` → le nouveau test échoue, le contrat passe.
- [ ] **Step 3:** paramètre `discard` dans `saves_delete`.
- [ ] **Step 4:** les mêmes tests passent.
- [ ] **Step 5:** commit.

### Task 3: Manager — stockage des archives

**Files:**
- Create: `backend/app/services/saves_archive.py`
- Test: `backend/tests/test_saves_archive.py`

**Interfaces:**
- Consumes: `saves_store.reserve_root`, `reserve_dir`, `reserve_meta`, `CURRENT`, `META`, `STORE_LOCK` ; `durable.write_atomic`, `fsync_dir`.
- Produces:
  - `ARCHIVES_DIR = ".archives"`, `archive_root(settings) -> Path`
  - `is_archived(settings, game: str) -> bool`
  - `archived_games(settings) -> list[dict]` : `{game, archived_at (epoch), size, origin ("auto"|"manuel"), pending: [ids]}`, triés par nom
  - `store_archive(settings, game: str, origin: str) -> dict` : copie `current.tar.gz` + meta de la réserve vers l'archive (fichier `.part`, `fsync`, `publish_new`) ; `ManagerError` si pas de version courante ; remplace une archive existante du même jeu
  - `drop_reserve(settings, game: str) -> None` : supprime `reserve_dir(game)` entier, sous `STORE_LOCK`
  - `set_pending(settings, game: str, ids: list[str]) -> None`
  - `restore_archive(settings, game: str) -> dict` : l'archive devient `current.tar.gz` + `meta.json` (meta reconstitué, `states` et `synced` vides), puis le dossier d'archive est supprimé ; `ManagerError` si la réserve du jeu a déjà une version courante (rien n'est écrasé)
  - `delete_archive(settings, game: str) -> None` (`KeyError` si absente)

- [ ] **Step 1: tests qui échouent** — `test_store_then_restore_round_trip` (empreinte, profil, `dir`, contenu identiques ; `states` vide après restauration) ; `test_store_without_current_refused` ; `test_restore_never_overwrites_a_current_version` ; `test_archive_dir_is_not_a_reserve_game` (`reserve_games` ne liste pas `.archives`) ; `test_delete_archive` ; `test_store_failure_leaves_the_reserve_untouched` (copie qui lève `OSError` → réserve intacte, pas d'archive partielle).
- [ ] **Step 2:** `pytest tests/test_saves_archive.py -q` → échecs.
- [ ] **Step 3:** implémenter le module.
- [ ] **Step 4:** tests verts.
- [ ] **Step 5:** commit.

### Task 4: Manager — opération « archive », routes et conditions

**Files:**
- Modify: `backend/app/services/saves_status.py` : `has_image(settings, game: str) -> bool` (nom exact ou rapproché présent, relecture sans cache : `_systems_scan(settings, ttl=0)`)
- Modify: `backend/app/services/saves_sync.py` : `archive(...)` ; `backend/app/services/saves_actions.py` (`run_saves`, op `archive`)
- Modify: `backend/app/routes/saves.py` : routes
- Test: `backend/tests/test_saves_archive.py` (suite), `backend/tests/test_saves.py` (agents factices existants)

**Interfaces:**
- Consumes: Tasks 2 et 3 ; `install.status(settings)` (images `X.wsquashfs`/`X.squashfs`, dossiers `X.pc`, `others`) ; `saves_sync._delete_one`.
- Produces:
  - `archive_refusal(settings, game: str, auto: bool) -> str` : "" si archivable, sinon la raison affichée : `"image présente dans la bibliothèque"`, `"pas de copie sur le manager"`, `"conflit à départager"`, `"installé sur <client>"`, et, pour `auto` seulement, `"client injoignable : <client>"`
  - `archive(settings, games: list[str], origin: str, job: Job | None = None) -> dict` : `{"results": [{game, machine, machine_id, ok, message, archived}]}` ; par jeu : refus → résultat `ok: False` avec la raison ; sinon `store_archive` → suppression sur chaque client (`discard=True` si agent ≥ `DISCARD_VERSION`, sinon suppression normale ; injoignable → `pending`) → `drop_reserve`
  - `POST /api/saves/archive {games: [..]}` → `{"task": id}` (tâche « saves », op `archive`, origin `"manuel"`) ; 422 sur nom invalide ou doublon
  - `GET /api/saves/archives` → `{"archives": archived_games(...)}`
  - `POST /api/saves/archives/delete {game}` → `{"ok": true}` ; 404 si absente

- [ ] **Step 1: tests qui échouent** — `test_archive_keeps_one_copy_and_erases_everything_else` (réserve vidée : courante, 3 datées, conflits ; clients appelés avec `discard=1`) ; `test_archive_refused_when_image_present` ; `test_archive_refused_when_installed_on_a_client` ; `test_auto_archive_waits_for_unreachable_clients` vs `test_manual_archive_marks_unreachable_clients_pending` ; `test_old_agent_gets_a_normal_delete` (agent 15 : pas de `discard`) ; `test_failed_copy_erases_nothing` (Review Focus 5) ; routes : création de tâche, liste, suppression, 404.
- [ ] **Step 2:** `pytest tests/test_saves_archive.py -q` → échecs.
- [ ] **Step 3:** implémenter.
- [ ] **Step 4:** tests verts, puis `pytest -q` complet.
- [ ] **Step 5:** commit.

### Task 5: Manager — un jeu archivé reste hors du suivi

**Files:**
- Modify: `backend/app/services/machine_api.py` (`saves_list`, `saves_put`), `backend/app/services/saves_status.py` (`status`), `backend/app/services/saves_sync.py` (`sync_auto`)
- Test: `backend/tests/test_machine_api.py`, `backend/tests/test_saves_archive.py`

**Interfaces:**
- Consumes: `saves_archive.is_archived`.
- Produces: comportement seulement.

- [ ] **Step 1: tests qui échouent** — `test_archived_game_absent_from_v1_list` ; `test_put_of_an_archived_game_is_ignored` (200 `{"fingerprint": <reçue>, "archived": "", "same": true}`, réserve toujours vide) ; `test_status_skips_archived_games` (la copie restée sur un client en `pending` n'apparaît pas comme jeu) ; `test_sync_auto_does_not_pull_an_archived_game`.
- [ ] **Step 2:** échecs constatés.
- [ ] **Step 3:** filtrer par `is_archived` aux quatre endroits.
- [ ] **Step 4:** tests verts.
- [ ] **Step 5:** commit.

### Task 6: Manager — événements : minuteur, restauration, retour d'un client

**Files:**
- Create: `backend/app/services/archive_watch.py`
- Modify: `backend/app/library_index.py` (`refresh_library` → `archive_watch.observe`), `backend/app/services/saves_status.py` (`status` : `archive_watch.client_seen(settings, row["id"])` quand le client a répondu), `backend/app/main.py` (lifespan : `archive_watch.start(...)` / `stop()`), `backend/app/task_submit.py` si besoin pour soumettre la tâche
- Test: `backend/tests/test_archive_watch.py`

**Interfaces:**
- Consumes: Tasks 3 à 5.
- Produces:
  - `ARCHIVE_DELAY = 86400`, fichier `state_dir/archive-watch.json` : `{jeu: échéance epoch}`
  - `start(settings_of: Callable[[], Settings], submit: Callable[[list[str], str], None], timer=threading.Timer, now=time.time) -> None` : recrée les minuteurs, traite tout de suite les échéances passées ; `stop() -> None` annule les minuteurs
  - `observe(settings, images: list[ImageInfo]) -> None` : sans effet avant `start`, en mode autonome, ou si un dossier de `settings.roms_dirs` est illisible ; jeu de la réserve sans image → échéance posée (une seule fois) ; image revenue → échéance retirée, et `restore_archive` si le jeu est archivé
  - échéance atteinte → `submit([jeu], "auto")` (l'op `archive` revérifie les conditions ; un refus pour client injoignable garde l'échéance pour `client_seen`)
  - `client_seen(settings, machine_id: str) -> None` : relance les suppressions `pending` de ce client et les échéances passées en attente d'un client

- [ ] **Step 1: tests qui échouent** (minuteur et horloge injectés) — `test_missing_image_arms_a_24h_deadline` ; `test_deadline_submits_an_auto_archive` ; `test_image_back_cancels_the_deadline` ; `test_image_back_restores_an_archived_game` ; `test_deadline_survives_a_restart` et `test_overdue_deadline_runs_at_start` (Review Focus 4) ; `test_unreadable_roms_dir_arms_nothing` (Review Focus 1) ; `test_autonomous_mode_does_nothing` ; `test_client_seen_retries_pending_deletes`.
- [ ] **Step 2:** échecs constatés.
- [ ] **Step 3:** implémenter ; brancher `observe`, `client_seen`, `start`/`stop`.
- [ ] **Step 4:** tests verts, `pytest -q` complet, `ruff check app tests`, `mypy app`.
- [ ] **Step 5:** commit.

### Task 7: Interface — « Archiver… » et section « Archives »

**Files:**
- Modify: `frontend/assets/js/saves.js` (`rowItems` : entrée « Archiver… »), `frontend/assets/js/saves-ops.js` (dialogue de confirmation, appel des routes), `frontend/index.html` (dialogue `#dlg-save-archive`, section `#sv-archives`), `frontend/assets/css/views/saves.css`, `frontend/assets/help.html`
- Test: vérification dans le navigateur sans interface graphique (procédure habituelle du projet), sur un manager de test

**Interfaces:**
- Consumes: routes de la Task 4.

- [ ] **Step 1:** entrée « Archiver… » (icône existante, ex. `save`) dans le menu d'un jeu, grisée avec la raison quand il a une image (`NO_IMAGE` inversé : « Image présente dans la bibliothèque ») ; sélection multiple via la barre de sélection existante.
- [ ] **Step 2:** dialogue de confirmation : liste de ce qui sera effacé (clients qui ont une copie, versions du manager) et phrase « Le manager garde une copie ; elle revient toute seule si l'image revient dans la bibliothèque. »
- [ ] **Step 3:** section « Archives » sous la liste : jeu, date, taille, origine (« automatique » / « manuel »), clients où la suppression reste à faire, bouton « Supprimer l'archive » avec `confirm()` : « Supprimer définitivement l'archive de <jeu> ? Ses sauvegardes seront perdues. »
- [ ] **Step 4:** aide (`help.html`) : un paragraphe sur l'archivage automatique (24 h), manuel, restauration et suppression.
- [ ] **Step 5:** vérification navigateur : archiver un jeu factice, le voir dans « Archives », le supprimer ; capture d'écran.
- [ ] **Step 6:** commit.

### Task 8: Documentation et clôture

**Files:**
- Modify: `README.md` (section sauvegardes : archives, `.archives/`, agent 16), `.tasks/` (par les outils TaskPlanner), `.tasks/WORK_LOG.md`

- [ ] **Step 1:** README ; `pytest -q`, `ruff`, `mypy` verts.
- [ ] **Step 2:** tâches TaskPlanner en Done (manager et lanceur), entrées WORK_LOG.
- [ ] **Step 3:** commit ; demander à l'utilisateur avant : push du manager, `make push` de l'image, publication du lanceur.
