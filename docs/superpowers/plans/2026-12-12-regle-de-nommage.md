# Règle de nommage — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Renommer une image ou un dossier `.pc` (retouche de forme) sans perdre son contexte : dossiers au nom technique, numéro Steam en premier recours, migration automatique des anciens dossiers.

**Architecture:** Une règle commune (`TechName` / `tech_name`, cas dans `contract/cases/names.yaml`) donne le nom technique d'un jeu. Le lanceur range tout contexte de jeu sous ce nom, garde l'identité (nom affiché, numéro Steam, système) dans `saves/.games/<clé>.json` et migre seul les anciens dossiers. Le manager fait de même pour sa réserve et ses archives, et regroupe les copies des clients par numéro puis par clé ; l'interface affiche toujours le nom de l'image.

**Tech Stack:** Go 1.27 (lanceur, `golang.org/x/text/unicode/norm`), Python 3 / FastAPI (manager), JS sans framework (interface).

**Spec:** `docs/superpowers/specs/2026-12-12-regle-de-nommage-design.md`

## Global Constraints

- Nom technique : retirer `(...)` et `[...]` ; minuscules caractère par caractère (`str.lower` / `unicode.ToLower`, `ß` reste `ß`) ; NFKD puis retrait des `Mn` ; ne garder que `L*` et `Nd` ; vide → `jeu` + 8 premiers hex du SHA-256 UTF-8 du nom.
- Idempotent : `tech(tech(x)) == tech(x)` ; uniquement minuscules et chiffres (aucun séparateur).
- Système hors `win` : préfixe accolé `tech(système)` (`segaalls` + `bladestrangers` → `segaallsbladestrangers`, `type-x2` → `typex2…`).
- Rattachement : 1) numéro Steam porté par un seul contexte ; 2) contexte de la clé si son numéro est inconnu ou le même ; 3) sinon nouveau contexte `clé` ou `clé<numéro>` si la clé porte un autre numéro (signalé).
- Numéro Steam : `steam_appid.txt`, `steam_settings/steam_appid.txt`, `AppId=` de `steam_api.ini` / `steam_emu.ini` (noms sans casse) ; `480` et non-numériques écartés.
- Affichage : toujours le nom de l'image (ou le nom d'affichage enregistré), jamais la clé.
- Batocera : `GameNameOf` / `game_name` inchangés ; copies vers `saves/<système>/<jeu>/` au nom exact.
- Migration automatique, jamais d'effacement ; doublon avec copie courante des deux côtés : le plus récent (`newest`) gardé, l'autre laissé et signalé ; doublon manager sans copie courante : versions rangées dans le dossier gardé (limite de 3 inchangée).
- Agent 17 ; un agent < 17 reçoit toujours le nom qu'il a lui-même donné (ou, s'il n'en a donné aucun, le nom de l'image).
- Noms `dossier:` et `switch:` inchangés.
- Ne jamais publier le lanceur ni pousser sans l'accord de l'utilisateur.

## Review Focus

1. Deck hors ligne qui revient avec ses dossiers à l'ancien nom et un agent < 17 : le manager doit le regrouper avec la clé et lui parler avec ses noms (test Task 8).
2. Deux images de la bibliothèque qui donnent la même clé (`Jeu.wsquashfs` et `jeu.pc`) : un seul jeu, pas deux lignes ni deux réserves (test Task 7).
3. Migration interrompue (renommage partiel : `saves/<clé>` créé, `.images/<ancien>` resté) : la relance termine sans rien perdre (test Task 2).
4. Image renommée alors qu'une surcharge `.autorun` existe sous l'ancien nom et une autre sous un nom voisin : aucune prise (test Task 3).
5. Jeu lancé hors ligne avant toute migration du manager (le Deck) : les deux côtés convergent vers la même clé sans échange (test Task 2 : clé indépendante de l'ordre).

---

## Lanceur (`/config/workspace/wsquashfs-launcher`, branche `feat/regle-nommage`)

### Task 1: Règle commune du nom technique

**Files:**
- Modify: `contract/cases/names.yaml` (table `tech`)
- Create: `internal/savesync/techname.go`
- Modify: `internal/savesync/contract_cases_test.go`, `go.mod` (`golang.org/x/text` direct)

**Interfaces:**
- Produces: `func TechName(name, system string) string` (`system` "" ou "win" : pas de préfixe).

- [ ] **Step 1:** table `tech` dans `names.yaml`, liste `{name, system, key}` avec au moins :
  `Split Fiction|win|splitfiction`, `split-fiction||splitfiction`, `SPLIT_FICTION|win|splitfiction`,
  `Split Fiction (2025)|win|splitfiction`, `Pokémon Écarlate [PAL]|win|pokemonecarlate`,
  `Straße|win|straße`, `ﬁnal ＦＩＧＨＴ|win|finalfight`, `ゼルダの伝説|win|ゼルダの伝説`,
  `Blade Strangers (APM3)|segaalls|segaallsbladestrangers`, `Jeu|type-x2|typex2jeu`,
  `(2025)|win|jeu` + 8 hex du SHA-256 de `(2025)`, `splitfiction|win|splitfiction` (idempotence).
- [ ] **Step 2:** test Go `TestTechNameCases` lisant la table (comme les autres cas) ; plus `TestTechNameIdempotent` sur toutes les clés de la table. Lancer : `go test ./internal/savesync -run TechName` → FAIL (TechName indéfini).
- [ ] **Step 3:** `TechName` dans `techname.go` (norm.NFKD, `unicode.Is(unicode.Mn, r)`, `unicode.IsLetter` + `unicode.Is(unicode.Nd, r)`).
- [ ] **Step 4:** `go test ./internal/savesync` → PASS ; `go vet ./...`.
- [ ] **Step 5:** commit `feat(names): nom technique des jeux (contrat names.yaml)`.

### Task 2: Contexte d'un jeu — identité, résolution, migration

**Files:**
- Create: `internal/savesync/gamekey.go`, `internal/savesync/gamekey_test.go`

**Interfaces:**
- Consumes: `TechName`.
- Produces:
  - `type Identity struct { Name, AppID, System string }` — `saves/.games/<clé>.json`.
  - `func (s *Syncer) LoadIdentity(key string) (Identity, bool)` ; `func (s *Syncer) SaveIdentity(key string, id Identity) error` (écriture atomique).
  - `func (s *Syncer) ContextKey(name, system, appid string) (key string, notes []string)` : rattachement (Global Constraints) puis migration des anciens dossiers vers `key`, identité mise à jour (`Name` = nom donné). `notes` : lignes à journaliser (renommage, doublon laissé, conflit de numéro).
  - `func (s *Syncer) KeyOf(name string) string` : pour un nom reçu sans image (CLI, agent) : dossier exact s'il existe et est déjà une clé ; sinon le contexte dont l'identité porte `Name == name` ; sinon `TechName(name, "")`.
- Migration d'un ancien nom `old` (dossier `saves/<old>` dont `TechName(old, system) == key`, ou identité absente) : renommer `saves/<old>`, `saves/.images/<old>`, `saves/.work/<old>`, `cacheDir/wine/<old>`, `cacheDir/copy-users/<old>`, `saves/.sync/<pair>/<old>*` (état), copies de secours `<old>-<date>.tar.*` → `<key>-<date>…`. Chaque étape idempotente (cible déjà là et source absente : rien). Doublon : les deux ont des sauvegardes → garder celui au `newest` le plus récent sous `key`, l'autre reste, note.

- [ ] **Step 1: tests** (`gamekey_test.go`, dossiers temporaires) :
  - `TestContextKeyMigratesOldExactDir` : `saves/Split Fiction/pfx/...`, `.images/Split Fiction`, état `.sync/m/Split Fiction` → `ContextKey("split-fiction","win","")` rend `splitfiction`, tout est déplacé, identité `{Name:"split-fiction"}`.
  - `TestContextKeyResumesInterruptedMigration` : `saves/splitfiction` existe déjà et `.images/Split Fiction` reste → terminé, rien perdu.
  - `TestContextKeyAppIDFirst` : identité `oldname.json` avec AppID 123 → `ContextKey("New Name","win","123")` rend `oldname`.
  - `TestContextKeyAppIDConflict` : `splitfiction` porte AppID 1 → `ContextKey("Split Fiction","win","2")` rend `splitfiction2`, note de conflit.
  - `TestContextKeyDuplicateKeepsNewest` : `Split Fiction/` (newest 100) et `split-fiction/` (newest 200) → clé = contenu de `split-fiction`, l'autre reste, note.
  - `TestContextKeyOrderIndependent` : même résultat que le jeu soit vu d'abord sous `Split Fiction` ou `split-fiction`.
  - `TestKeyOfReceivedNames` : `KeyOf("Split Fiction")` = `splitfiction` ; `KeyOf("splitfiction")` = `splitfiction`.
- [ ] **Step 2:** `go test ./internal/savesync -run 'ContextKey|KeyOf'` → FAIL.
- [ ] **Step 3:** implémenter `gamekey.go` (verrou du jeu pris par l'appelant ; documenter).
- [ ] **Step 4:** `go test ./internal/savesync` → PASS.
- [ ] **Step 5:** commit `feat(saves): contexte d'un jeu au nom technique, migration des anciens dossiers`.

### Task 3: Lancement et commandes par clé, numéro Steam, voisins

**Files:**
- Modify: `cmd/wsquashfs-launcher/image.go` (`initGamePaths`), `steamid.go`, `layers.go` (surcharge), `clean.go`, `save_cmd.go`, `info.go`, `game_images.go`, `backup.go`, `savesync_env.go`, `config.go` (`launch.saveKey`)
- Test: `cmd/wsquashfs-launcher/*_test.go` existants + nouveaux

**Interfaces:**
- Consumes: `ContextKey`, `KeyOf`, `TechName`.
- Produces: `launch.saveKey string` (tous les chemins par jeu : `savesPrefixDir(key)`, `savesGameDir(key)`, `.work`, `cacheDir/mnt|wine/<key>`, `.images/<key>`) ; `func imageSteamID(root string) string` ; `func neighborFile(image, suffix string) string`.

- [ ] **Step 1: tests** :
  - `TestImageSteamIDSources` : `steam_appid.txt`, `steam_settings/steam_appid.txt`, `steam_api.ini` (`AppId=1234`), `steam_emu.ini` (`AppId = 5678`, casse du nom de fichier variable), `480` ignoré.
  - `TestInitGamePathsUsesTechKey` : image `roms/win/split-fiction.wsquashfs` avec `saves/Split Fiction/` existant → `launch.saveKey == "splitfiction"` et chemins sous `saves/splitfiction`.
  - `TestSystemPrefixFromRomsPath` : `roms/segaalls/Blade Strangers (APM3).wsquashfs` → `segaallsbladestrangers`.
  - `TestNeighborOverrideByTechName` : image `split-fiction.wsquashfs` + `Split Fiction.wsquashfs.autorun` → trouvée ; avec en plus `Split Fiction (USA).wsquashfs.autorun` → "" (ambigu).
  - `TestEraseResolvesDisplayName` : `--erase "Split Fiction"` agit sur `saves/splitfiction`.
  - Les notes de `ContextKey` (doublon laissé, conflit de numéro) sont affichées par le lanceur et écrites dans son journal ; le manager ne signale que ce qu'il voit lui-même (sa migration, Task 6).
- [ ] **Step 2:** `go test ./cmd/...` → FAIL sur ces tests.
- [ ] **Step 3:** `initGamePaths` : système = nom du dossier parent de l'image ; clé provisoire `ContextKey(name, system, "")`, puis après montage de l'image (avant l'overlay) `imageSteamID(squashfsPoint ou dossier .pc)` et, si le numéro change le rattachement, `ContextKey(name, system, appid)` et chemins recalculés ; notes affichées en `ui.Note`. Commandes (`--erase`, `--clear`, `--save`, `--info`, sauvegardes de secours, `gameImage`) : `KeyOf(name)`. `.autorun` et `.keys` : `neighborFile`. Copies Batocera : nom exact inchangé.
- [ ] **Step 4:** `go test ./...`, `go vet ./...`, `gofmt -l .` vide.
- [ ] **Step 5:** commit `feat(launch): contexte au nom technique, numéro Steam, voisins rapprochés`.

### Task 4: Agent 17

**Files:**
- Modify: `internal/agent/saves.go`, `internal/agent/http.go` (si besoin), `internal/savesync/sync.go` (`RemoteSave.AppID`), `cmd/wsquashfs-launcher/agent.go` (`agentVersion "17"`), `contract/agent-api.yaml`, `docs/agent.md`
- Test: `internal/agent/*_test.go`, `internal/savesync/sync_http_test.go`

**Interfaces:**
- Produces (contrat) : `SavesListEntry` : `name` = clé, `label` = nom d'affichage (identité, sinon clé), `appid` (chaîne, facultatif, `x-since-agent: 17`) ; toute route qui prend `game` l'accepte en nom d'affichage ou en clé (`KeyOf`).

- [ ] **Step 1: tests** : `TestSavesListGivesKeyLabelAppID` (identité `{Name:"Split Fiction",AppID:"42"}` sous `splitfiction`) ; `TestSavesRoutesAcceptDisplayName` (`GET /v1/saves/tar?game=Split%20Fiction` sert `splitfiction`) ; validation contrat (tests existants).
- [ ] **Step 2:** `go test ./internal/agent ./internal/savesync` → FAIL.
- [ ] **Step 3:** implémenter ; contrat version 17 ; `docs/agent.md`.
- [ ] **Step 4:** `go test ./...` → PASS.
- [ ] **Step 5:** commit `feat(agent): agent 17, liste par clé (label, appid), noms d'affichage acceptés`.

## Manager (`/config/workspace/wsquashfs-manager`, branche `feat/regle-nommage`)

### Task 5: Règle commune côté manager

**Files:**
- Modify: `backend/app/services/saves.py` (`tech_name`), `backend/contract/` (`make contract`), `backend/tests/test_contract_cases.py`

**Interfaces:**
- Produces: `tech_name(name: str, system: str | None = None) -> str`.

- [ ] **Step 1:** `make contract` ; test `test_tech_name_cases` (table `tech`) et `test_tech_name_idempotent`.
- [ ] **Step 2:** `cd backend && .venv/bin/python -m pytest -q tests/test_contract_cases.py` → FAIL.
- [ ] **Step 3:** `tech_name` (`unicodedata`, `re` pour les parenthèses, `hashlib`).
- [ ] **Step 4:** même commande → PASS.
- [ ] **Step 5:** commit `feat(saves): nom technique (contrat commun)`.

### Task 6: Migration de la réserve et des archives au démarrage

**Files:**
- Create: `backend/app/services/saves_migrate.py`
- Modify: `backend/app/services/saves_actions.py` (op `migrate`), `backend/app/main.py` (soumission au démarrage), `backend/app/services/saves_store.py` (`meta.json` : `name`, `appid`)
- Test: `backend/tests/test_saves_migrate.py`

**Interfaces:**
- Consumes: `tech_name`, `saves_status.game_systems` (système d'un nom de la bibliothèque, `win` par défaut).
- Produces: `migrate(settings) -> list[str]` (lignes du journal) ; tâche « saves » `{"op": "migrate"}` soumise au démarrage, résultat dans le journal des tâches (« rien à migrer » sinon).

- [ ] **Step 1: tests** :
  - `test_migrate_renames_reserve_and_keeps_display_name` : `Split Fiction/` → `splitfiction/`, `meta["name"] == "Split Fiction"`, ligne `Split Fiction → splitfiction`.
  - `test_migrate_folds_versions_of_a_duplicate_without_current` : `RIDE 6/` (versions seules) et `Ride 6/` (courante) → `ride6/` a la courante et les versions des deux, `RIDE 6/` retiré.
  - `test_migrate_leaves_a_duplicate_with_current_and_reports` : deux copies courantes → la plus récente (`newest`) gardée, l'autre intacte, ligne de signalement.
  - `test_migrate_archives_and_watch` : `.archives/Split Fiction/` → `.archives/splitfiction/`, `archive-watch.json` réécrit par clé.
  - `test_migrate_is_idempotent` : deuxième passage → `[]`.
  - `test_migrate_task_is_journaled` : lifespan soumet la tâche, son message liste les renommages.
- [ ] **Step 2:** `pytest -q tests/test_saves_migrate.py` → FAIL.
- [ ] **Step 3:** implémenter (sous `STORE_LOCK`, `publish`/`rename` + `fsync_dir`, jamais `rmtree` d'un dossier qui a encore un fichier).
- [ ] **Step 4:** PASS ; suite complète.
- [ ] **Step 5:** commit `feat(saves): migration de la réserve vers les noms techniques au démarrage`.

### Task 7: Bibliothèque — clé et numéro Steam des images

**Files:**
- Modify: `backend/app/models.py` (`ImageInfo.save_key`, `ImageInfo.steam_appid`), `backend/app/services/scan.py`, `backend/app/services/saves_status.py` (`has_image`, `_systems_scan`), `backend/app/services/archive_watch.py`, `frontend/assets/js/saves.js` (`gameOfItem` → `i.save_key`)
- Test: `backend/tests/test_scan.py` (ou fichier voisin existant), `backend/tests/test_archive_watch.py`

**Interfaces:**
- Consumes: `tech_name` ; identités de la réserve (`meta.json` `appid`).
- Produces: `ImageInfo.save_key: str` (rattachement Global Constraints contre la réserve), `ImageInfo.steam_appid: str | None` (lu par `unsquashfs -cat` pour une image, directement pour un `.pc`, mis en cache avec l'analyse) ; `has_image(settings, key)` et `archive_watch` comparent des clés.

- [ ] **Step 1: tests** : `test_save_key_of_images` (`split-fiction.wsquashfs` → `splitfiction` ; `segaalls/…(APM3)` → préfixe) ; `test_steam_appid_read_from_image_and_folder` (`steam_api.ini` `AppId=42` dans un `.pc`) ; `test_save_key_follows_appid_in_reserve` (réserve `oldname` avec `appid` 42, image `New Name` 42 → `oldname`) ; `test_image_and_pc_folder_same_key_one_game` ; `test_has_image_by_key` (`Split Fiction` présent pour une image `split-fiction`) ; tests archive_watch existants adaptés aux clés.
- [ ] **Step 2:** FAIL.
- [ ] **Step 3:** implémenter ; retirer `_loose_name` des décisions (il reste pour le rangement par plateforme). Dans `scan.py`, la surcharge `<jeu>.wsquashfs.autorun` est cherchée par la règle des voisins (nom exact, sinon un seul voisin de même clé) et la taille des sauvegardes locales (`saves_dir`) par la clé, puis le nom exact.
- [ ] **Step 4:** PASS ; suite complète.
- [ ] **Step 5:** commit `feat(library): clé et numéro Steam des images`.

### Task 8: Sauvegardes par clé — état, synchro, clients

**Files:**
- Modify: `backend/app/services/saves_status.py`, `saves_sync.py`, `saves_actions.py`, `machine_api.py`, `routes/saves.py`, `agent.py` (`saves_*` reçoivent le nom à envoyer)
- Test: `backend/tests/test_saves.py`, `test_saves_archive.py`, `test_machine_api.py`

**Interfaces:**
- Consumes: `tech_name`, `ImageInfo.save_key`, liste agent 17 (`name` clé, `label`, `appid`).
- Produces: `client_name(settings, machine, key, listing) -> str` (agent ≥ 17 : la clé ; sinon le nom listé par ce client, à défaut le nom de l'image) ; `status()` : une ligne par clé, `game` = clé, `label` = nom de l'image, sinon `meta.name`, sinon `label` du client ; regroupement des listes par `appid` puis par clé ; `PUT /v1/saves/tar` d'un client range sous la clé de son nom.

- [ ] **Step 1: tests** :
  - `test_old_agent_with_old_name_groups_with_key_and_is_addressed_by_its_name` (agent version 16, jeu `Split Fiction` ; réserve `splitfiction`) : une seule ligne, `push` appelle l'agent avec `Split Fiction`.
  - `test_agent_17_listing_by_key` : liste `{name:"splitfiction", label:"Split Fiction", appid:"42"}` → une ligne, libellé de l'image.
  - `test_put_from_old_client_stored_under_key`.
  - `test_appid_groups_two_names` : deux clients, `Split Fiction` et `Split Fiction Friend's Pass` au même `appid` → une ligne.
  - Tests d'archives existants passés aux clés.
- [ ] **Step 2:** FAIL.
- [ ] **Step 3:** implémenter.
- [ ] **Step 4:** PASS ; suite complète, `ruff`, `mypy`.
- [ ] **Step 5:** commit `feat(saves): sauvegardes par clé, noms propres à chaque client`.

### Task 9: Documentation, vérification réelle, clôture

**Files:**
- Modify: `README.md`, `frontend/assets/help.html`, `docs/agent.md` (lanceur), `.tasks/` (outils TaskPlanner), `.tasks/WORK_LOG.md` (deux dépôts)

- [ ] **Step 1:** README (règle, clés, migration, agent 17), aide (renommer librement une image), docs agent.
- [ ] **Step 2:** essai à blanc de `migrate` sur une copie de la liste réelle de la réserve (noms seuls, dossiers vides en scratch) : lignes attendues `RIDE 6`/`Ride 6` et `STAR WARS …` rangés, aucune erreur.
- [ ] **Step 3:** suites complètes des deux dépôts vertes ; vérification navigateur de l'onglet Sauvegardes (libellés = noms d'images).
- [ ] **Step 4:** TaskPlanner : tâches manager et lanceur en Done, WORK_LOG ; commit ; demander avant : push, image Docker, publication du lanceur.
