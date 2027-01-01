# Done

## TASK-051: Sauvegardes Switch : nom, jaquette et icône Switch / Switch 2 trouvés par le manager
**Priority:** P2 | **Tags:** saves, ui
**Updated:** 2027-01-01 19:59

L'onglet Sauvegardes affiche le TitleID au lieu du nom quand le client qui connaît le jeu est hors ligne (Bayonetta 3, Dragon Ball Xenoverse 2, Fire Emblem Fortune's Weave : Steam Deck), ou qu'aucun client ne sait le nommer (Super Mario Bros. Wonder, édition Switch 2). Le manager a pourtant ces noms et jaquettes dans roms/switch et roms/switch2. Demande aussi : montrer l'icône du jeu, Switch ou Switch 2.

### Plan

- Cause : le nom ne venait que des clients ; Steam Deck hors ligne = TitleID affiché.
- `services/switch_games.py` : nom, système et jaquette par TitleID, lus dans roms/switch et roms/switch2 (relus seulement si le dossier change) ; édition Switch 2 rattachée au jeu d'origine.
- Nom de la ludothèque d'abord, partout (liste, avancement et journal des tâches) ; icône de console et filtre Switch 2.
- Vérifié : suite complète (1354 tests backend, 85 frontend), 16 jeux réels tous nommés, page affichée avec ces données.

---
## TASK-050: Interface figée : fin de partie, état des clients et Synchroniser, par événements seulement
**Priority:** P1 | **Tags:** sync, ui
**Updated:** 2027-01-01 19:04

L'interface garde « En jeu » après la fin d'un jeu, dit SteamBox hors ligne alors que l'en-tête le dit en ligne, et « Synchroniser » ignore les sauvegardes à envoyer au manager.

Règle de l'utilisateur : on fonctionne par événements, jamais par polling des clients (à inscrire dans SPEC.md).

### Plan

- Règle « par événements, jamais par polling des clients » écrite dans SPEC § 1 ; les deux relectures des clients toutes les 20 s (install.js, saves.js) retirées.
- Manager : compteur `changes` (activity.py) avancé quand un événement de client est traité ; l'interface relit alors sauvegardes et installations, une fois. Jeux en cours corrigés par /v1/info au même moment.
- États de liaison divergents : la liste la plus ancienne relue une fois (linksDiffer).
- « Synchroniser » (syncPlan) : aussi client → manager et manager → client.
- Lanceur : `exit` sans code sur signal (reportGameEnd) ; lanceur tué : l'agent le voit par inotify sur le verrou (session_watch.go).
- Vérifié : suites manager, interface et lanceur (Go, lint) ; interface rejouée en navigateur avec les données réelles. Scénarios FUSE du lanceur non lancés ici (pas de /dev/fuse) : CI.
- Reste : commit et publication (lanceur et image du manager), accord de l'utilisateur ; un client qui s'éteint n'envoie pas d'événement.

---
## TASK-049: Sauvegardes : base connue, seuil de la règle de la taille à 50 % (faux conflit des sauvegardes automatiques tournantes)
**Priority:** P1 | **Tags:** saves, lanceur
**Updated:** 2027-01-01 13:28

Age of Mythology Retold, 31/12/2026 : conflit « manager / SteamBox » alors que seule SteamBox avait joué. Le jeu fait tourner ses sauvegardes automatiques : la partie passe de 25,0 Mo à 20,3 Mo (81 %), sous les 90 % de TASK-042.

Demande de l'utilisateur (01/01/2027) : quand la base est connue et qu'un seul côté a changé, le conflit ne se déclenche plus que sous 50 % du poids de l'autre. Castlevania (22 %) reste bloqué. Base inconnue : inchangé (10 %). Manager et lanceur, avec les tests ; ne rien pousser sans accord.

### Plan

Fait : base connue avec un seul côté changé, ce côté ne perd plus que sous 50 % du poids de l'autre (`too_light` du manager, `tooLight` du lanceur). Base inconnue et `best` : inchangés (10 %). Contrat : 4 cas ajoutés (Age of Mythology des deux points de vue, 50 % pile, juste dessous), copies identiques ; SPEC.md et docs/agent.md à jour. Tests : manager 1 341, frontend 78, ruff et mypy ; lanceur go test et lint. Scénarios FUSE : par la CI. Non commité ; lanceur et image du manager à publier sur accord.

---
## TASK-048: Thèmes de l'interface, choisis dans les Réglages
**Priority:** P2
**Updated:** 2026-12-28 22:11

Demande du 28/12/2026 : gérer le thème de l'interface depuis les Réglages. Décisions : une galerie de thèmes complets (Nuit, Noir OLED, Clair, Nord, Rétro, Prune), choix retenu par navigateur. Pas de thème vert : Forêt retiré après essai, remplacé par Prune.

### Plan

- Fait : section Apparence des Réglages (`js/theme.js`), appliquée au clic, retenue par navigateur (`wsfs-theme`) ; script de tête contre le flash au chargement.
- Fait : `css/themes.css`, un bloc de couleurs de base par thème, nuances calculées ; `tokens.css` déduit opacités, filets et ombres ; plus de couleur en dur dans les vues. `custom.css` l'emporte toujours.
- Vérifié : toute la suite, dont tests/theme.test.mjs (choix, contrastes, couleurs en dur) ; captures des six thèmes, Nuit sans différence visible.
- Reste à voir avec les vraies jaquettes, surtout en Clair ; fenêtres d'installation et de Steam, journaux du lanceur non capturés.
- Conception : docs/superpowers/specs/2026-12-28-themes-design.md

---
## TASK-047: Client hors de la maison affiché « hors ligne » alors qu'il parle au manager
**Priority:** P1
**Updated:** 2026-12-22 02:45

Constat du 22/12/2026 : le Steam Deck, à distance, contacte bien le manager par l'adresse publique (POST /v1/events reçu), mais l'interface l'affiche hors ligne : elle ne regarde que si le manager peut joindre le client à son adresse privée.

### Plan

- Fait : activity.py date chaque appel reconnu d'un client (contacts.json, venu d'Internet ou non) ; aucun appel de plus vers les clients.
- Fait : l'interface affiche « à distance, vu il y a X » (pastille orange) pour un appel venu d'Internet depuis moins d'une heure, sinon « hors ligne, vu il y a X ». Envois et installations restent inactifs.
- Vérifié : toute la suite, tests/test_activity.py et frontend/tests/link.test.mjs. Reste à voir à l'écran avec le Deck.

---
## TASK-046: Synchro par événements : plus de passage périodique vers les clients
**Priority:** P1
**Updated:** 2026-12-22 02:34

Demande du 22/12/2026 : aucun appel systématique du manager vers les clients (toutes les 2 min depuis le 16/11).

### Plan

- Fait : boucle retirée ; services/sync_events.py réagit à `online`, `exit`, à une partie reçue, au démarrage du manager et à l'activation du réglage. Un seul client contacté, les autres seulement s'il a remonté une partie.
- Fait : `auto_push` oui/non, `/v1/info` avec les deux adresses, page Réglages, aide, README, contrat 23.
- Une demande faite pendant un passage attend son tour ; jeu occupé : un seul nouvel essai après 30 s.
- Vérifié : toute la suite, dont tests/test_sync_events.py.

---
## TASK-045: Adresse privée et adresse publique du manager, données à tous les clients
**Priority:** P2
**Updated:** 2026-12-22 01:56

Demande du 22/12/2026 : deux réglages, connus de chaque client ; il prend la publique si la privée ne répond pas. Remplace le réglage par client (TASK-044).

### Plan

- Fait : réglage `public_url` (`PUT /api/config/public_url`, page Réglages, `PUBLIC_URL`), envoyé avec l'adresse privée ; redéclaré à l'état suivant si un agent 22 en connaît une autre.
- Adresse propre à un client retirée partout.

---
## TASK-044: Adresse du manager propre à un client (Steam Deck hors de chez soi)
**Priority:** P2 | **Tags:** clients, sync
**Updated:** 2026-12-22 01:37

Le Deck en déplacement joint le manager par l'adresse publique ; il fallait la mettre à la main dans son sync.json (sed), et une redéclaration la remplaçait par l'adresse locale. Demande du 22/12/2026 : ne plus avoir de commande à retenir.

### Plan

Fait : champ `manager_url` par client (config.json), prioritaire sur l'adresse commune, gardé à la réassociation ; menu du client → « Adresse du manager… », `PUT /api/saves/machines/{id}/manager_url` ; https:// et port complétés ; redéclaré tout de suite, ou au retour du client. Aucun changement du lanceur.

---
## TASK-043: Retouche ou illustration en échec : l'image revient toujours à son état d'origine
**Priority:** P2 | **Tags:** images
**Updated:** 2026-12-22 00:58

Relecture du 22/12/2026. Une erreur de disque pendant la vérification laisse l'image retouchée ; l'ajout d'une illustration (mksquashfs en ajout) n'a aucun retour arrière si la vérification échoue ; la cible d'un lien qui commence par une espace la perd à la reconstruction en flux.

### Plan

Fait : `_edit_in_place` défait la retouche sur toute erreur (disque compris) ; `sqedit.restored_on_error` garde superbloc et tables avant l'ajout d'une illustration et les remet si l'ajout, la vérification ou une annulation l'interrompt (image identique à l'octet près) ; liens repris du disque (`l`) dans `pseudo_plan`, cible exacte. 6 tests, en échec sans le correctif.

---
## TASK-042: Sauvegardes : une copie nettement plus légère ne remplace jamais une plus lourde, même avec une base connue
**Priority:** P0 | **Tags:** saves
**Updated:** 2026-12-21 03:09

Castlevania - Belmont's Curse, 21/12 : la partie du Deck (1 Mo) a été remplacée sur le manager par une copie de SteamBox de 232 Ko. La base était connue et seul SteamBox avait changé : la règle à trois points l'a fait gagner sans regarder la taille. Consigne de l'utilisateur : la plus lourde gagne, toujours.

### Plan

Fait : `decide` (manager) et `decideSync` (lanceur), base connue avec un seul côté changé : ce côté ne gagne plus si sa partie est nettement plus légère (`ahead` sur la taille seule, sans la date) → conflit. `best` pèse la partie (`weight` = game_size) quand tous les agents la donnent. Contrat : un ancien cas qui faisait gagner 100 o sur 29 Ko a été inversé, et 5 cas ajoutés (dont Castlevania). docs/agent.md mis à jour. Tests : manager 1 311, frontend 65, lanceur lint et go test.

---
## TASK-041: Fichiers de réglages du dossier cachés : .defaults.autorun et .optiscaler.ini au lieu de _
**Priority:** P2 | **Tags:** config, lanceur
**Updated:** 2026-12-20 23:59

Demande de l'utilisateur (21/12/2026) : `_defaults.autorun` et `_optiscaler.ini`, posés dans le dossier de chaque plateforme (`roms/<système>/`), s'affichent au milieu des images dans le gestionnaire de fichiers. Ils doivent commencer par un point pour être cachés. `_info.txt` vient de Batocera : on n'y touche pas.

Lanceur : lecture des couches « dossier » (layers.go, launch.go, info.go, optiscaler.go). Manager : `machine_config.py` (`DEFAULTS_FILE`, `OPTI_FILE`), aide et textes de l'interface.

### Plan

Fait (21/12) :
- Lanceur : `folderFile(nom)` (layers.go) lit `.nom` à côté de l'image, sinon l'ancien `_nom` s'il est seul : transition (le lanceur est publié avant que le manager renomme `roms/win/_defaults.autorun`, partagé avec SteamBox) et fichier écrit à la main. Le manager n'écrit les fichiers de plateforme que dans ses dossiers de roms ; le Deck n'en a pas (ses réglages : fichier machine par l'agent). Utilisée par les couches, `--info`, `--show` et le modèle OptiScaler. Tests `folderfile_test.go`, run-tests.sh et doc à jour.
- Manager : `DEFAULTS_FILE=".defaults.autorun"`, `OPTI_FILE=".optiscaler.ini"` ; `layer_path` renomme un ancien `_nom` seul (le caché l'emporte si les deux existent ; dossier en lecture seule : l'ancien reste lu). Routes, aide et interface à jour ; 4 tests.
- Réel : `roms/win/_defaults.autorun` et `_optiscaler.ini` seront renommés à la première ouverture de la plateforme dans le manager → publier le lanceur (SteamBox à jour) avant l'image du manager.

---
## TASK-040: Récupérer la partie de Professor Layton perdue sur SteamBox
**Priority:** P1 | **Tags:** sauvegardes
**Updated:** 2026-12-20 23:37

La partie de SteamBox a été effacée le 20/12/2026 à 22:40 par la poussée du manager. Les fichiers se trouvaient sous `saves/professorlaytonandthenewworldofsteam/pfx/drive_c/users/steamuser/AppData/LocalLow/LEVEL5 Inc_/Professor Layton and the New World of Steam/Remote/Users/76561197960287777/`.

Déjà vérifié, rien trouvé :
- `/backup/<jeu>/` et `/backup/.archives` du manager ;
- `~/.local/share/wsquashfs/backups` sur SteamBox.

Reste à chercher :
- instantanés btrfs ou sauvegardes Unraid du volume de SteamBox ;
- `Users/ffffffcca95adee7/` (seul `UserSettings0.sav` reste) ;
- éventuelle copie ailleurs (Steam Cloud non : émulateur Goldberg).

Ne rien pousser vers SteamBox pour ce jeu avant d'avoir conclu. Si rien n'est récupérable, le dire à l'utilisateur.

### Plan

Conclu (21/12) : partie non récupérable. Elle n'était ni sur SteamBox, ni dans l'historique du manager (sortie par la rotation avant TASK-039), ni sur l'hôte Unraid (pas de sauvegarde appdata, pas d'instantané). L'utilisateur n'a pas d'autre sauvegarde : c'est le rôle du manager. Conflit départagé en gardant la copie de SteamBox (`20261220-224822-conflit-f07b93b3`, ses réglages) ; SteamBox à jour, le Deck la reçoit à la synchro suivante.

---
## TASK-039: Historique des sauvegardes : garder la dernière version de chaque machine
**Priority:** P1 | **Tags:** sync, sauvegardes
**Updated:** 2026-12-20 23:21

**Constat (20/12/2026) :** dans `/backup/professorlaytonandthenewworldofsteam/`, les envois de SteamBox du 11/12 (19:00 et 19:41) ont disparu. Il n'y reste que les versions du 20/12, quasi vides : 4 essais du Deck en quelques minutes ont fait sortir de l'historique la seule version qui contenait la partie.

**Cause :** `KEEP_ARCHIVES = 3` (`backend/app/services/saves_store.py:28`), appliqué par `prune` (l. 165-168) après chaque `store_archived`, sans regard pour la machine d'origine ni pour le contenu.

**Principe (décision de l'utilisateur, 20/12) :** ce n'est pas au client de gérer les sauvegardes, c'est le rôle du manager. L'agent ne garde pas de copie avant une poussée (il ne met de côté que les changements jamais envoyés) : l'historique du manager doit donc toujours contenir ce qu'une poussée remplace (tâche du lanceur fermée pour cette raison).

**Attendu :**
- la rotation garde toujours la dernière version envoyée par **chaque** machine, en plus des 3 plus récentes ;
- une version qui contient des fichiers de partie n'est pas supprimée au profit de versions qui n'en ont pas (même règle de « contenu de partie » que TASK-038) ;
- l'interface permet de restaurer une version précise vers une machine (vérifier ce qui existe déjà).

**Tests :** 4 envois d'une machine B après un envoi de A → la version de A est toujours là.

### Plan

Fait (21/12) :
- `prune` garde les 3 plus récentes, plus la dernière version de chaque machine (la courante compte pour la sienne), plus la dernière version avec partie.
- Copies identiques (même partie, même sans journaux) : pas de nouvelle version.
- `store_history` : avant **toute** poussée (auto, manuelle, départage, restauration), la copie du client est gardée dans l'historique, sauf si le manager l'a déjà ou si elle n'a pas de partie ; si elle ne peut pas être gardée, la poussée n'a pas lieu. Même chose pour un envoi « en retard » (`saves_put`).
- Restaurer : la fonction existait déjà (version → courante, puis envoi aux clients en retard) ; la fenêtre signale « copie de X gardée avant une mise à jour ». Il n'y a pas d'envoi direct vers une machine en conflit (il faut départager).

---
## TASK-038: Synchro auto : une sauvegarde sans partie ne doit jamais écraser les autres machines
**Priority:** P0 | **Tags:** sync, sauvegardes, bug
**Updated:** 2026-12-20 23:21

**Constat (20/12/2026, Professor Layton and the New World of Steam) :** premier lancement sur le Steam Deck, où le jeu quittait au bout de 8 s. La sauvegarde envoyée ne contenait que `AppData/Local/Epic Games/.../EOSBootstrapper.log`. Le manager l'a retenue (`20261220-224702`) puis l'a **poussée vers SteamBox à 22:40:01**. Sur SteamBox, `LocalLow/LEVEL5 Inc_/…/Remote/Users/76561197960287777/` (les vraies sauvegardes de la partie) a été vidé à cette minute-là. Il n'y reste que `UserSettings0.sav`.

**Cause (lecture du code) :** `decide` (`backend/app/services/saves_sync.py:349-379`). Le Deck n'avait aucune base pour ce jeu (`states` vide) : la règle « base inconnue » compare seulement `newest`, la date du fichier le plus récent (l. 377-379). Le journal EOS du jour bat la partie du 11/12 : le Deck est « remonté », puis la passe de descente (`_push_one`, boucle `auto_push_loop`) pousse vers SteamBox, dont l'état était la base précédente. De plus, sans en-tête `newest`, `machine_api.py:198-200` prend `time.time()` : la copie gagne à coup sûr. Même règle côté agent : `decideSync` (lanceur, `internal/savesync/sync.go:803-817`).

**Attendu :**
- base inconnue et le manager a déjà une version → **conflit** à départager, jamais « remonter » d'office ;
- la version d'une machine sans fichier de partie (seulement journaux, caches, config de démarrage) ne remplace jamais une version qui en a ;
- `newest` calculé sans les fichiers réécrits à chaque démarrage (`*.log`, `Logs/`, `*.upipelinecache`, caches de shaders, `CrashReportClient/`, `Manifest.ini`…) ;
- en-tête `newest` absent → pas `time.time()`, mais traité comme inconnu (conflit) ;
- même règle dans `decideSync` du lanceur (tâche liée à créer dans ce dépôt au moment du lot, ou dans le même lot : pas de legacy).

**Tests :** reproduire le cas Layton (machine A avec partie avancée et base connue, machine B sans base qui envoie seulement un journal plus récent) : conflit, aucune poussée vers A.

Liées : TASK-039 (historique), TASK-040 (récupération de Layton) ; lanceur TASK-040 (archive avant poussée), TASK-041 (premier lancement).

### Plan

Fait (21/12) :
- Cause : la doc disait « la plus lourde gagne », mais `decide` (manager) et `decideSync` (lanceur) tranchaient par la date seule quand il n'y avait pas de base commune ; `best()` (la règle de la taille) ne servait qu'à l'affichage.
- Règle de la taille appliquée à toutes les décisions automatiques : partie > pas de partie, puis la plus lourde, puis la plus récente à 10 % près ; taille inconnue → conflit. Avec une base connue, une copie sans partie ne remplace jamais une partie.
- Taille, date et contenu mesurés sans journaux ni caches (`saves_measure.py`, `contract/cases/save-noise.yaml`), gardés sous `game` dans les .json ; anciennes versions mesurées au besoin.
- `saves_put` : décision sur l'archive reçue, fin de `time.time()` ; copie sans partie face à rien : pas rangée. `_sync_auto` : copie téléchargée et mesurée une fois (cache `MEASURED`).
- Lanceur (agent 21) : `decideSync` sur les mêmes cas, liste avec `game_size`/`game_newest`/`game_content`, pas d'envoi à la sortie d'un jeu sans partie.
- Tests : cas Layton rejoué (envoi et synchro auto), 1 289 tests manager, couverture des modules de sauvegardes 93 % ; Go 100 % sur le nouveau code. Simulation à blanc sur les 134 couples réels : aucune décision ne change, Layton reste en conflit (rien poussé vers SteamBox).

---
## TASK-036: Ajouter un jeu au Steam d'un client
**Priority:** P2
**Updated:** 2026-12-20 21:04

Remplacer Steam ROM Manager : « Ajouter à Steam… » (fiche, sélection, case à l'installation), avec nom et images choisis dans le manager. Demande l'agent 20 du lanceur. Client hors ligne : à son retour.

### Plan

- Fait : « Ajouter à Steam… » (fiche, sélection, case à l'installation) avec les cinq images ; retrait à la désinstallation et à la suppression, suivi au renommage.
- Jeux de Steam ROM Manager reconnus, jamais modifiés sans demande ; client hors ligne ou lanceur ancien : demande gardée.
- Collection « WSquash » faite par le lanceur.
- Essai réel validé par l'utilisateur le 20/12.

---
## TASK-037: Choix de l'icône : mêmes icônes SteamGridDB que pour Steam (.ico compris)
**Priority:** P2
**Updated:** 2026-12-19 13:35

Songs of Silence : 3 icônes proposées pour l'icône du jeu, 10 dans « Images du jeu… ». Le choix de l'icône intégrée ne demande à SteamGridDB que les PNG (`ICON_PARAMS`), les images pour Steam reçoivent aussi les `.ico` (8 sur 9 pour ce jeu).

### Plan

- Une seule demande à SteamGridDB pour les deux fenêtres (`sgdb.ICON_PARAMS`, sans filtre de format) : mêmes icônes, même ordre.
- `.ico` converties en PNG à leur plus grande taille dans `fichier_grille` : c'est ce fichier qui est intégré à l'image.
- Le choix automatique voit aussi les `.ico` : plus d'icônes rondes trouvées ; les icônes déjà intégrées ne changent pas.
- Vérifié avec le vrai SteamGridDB : Songs of Silence, 9 icônes des deux côtés au lieu de 1.

---
## TASK-035: Choisir les images d'un jeu (affiche, bannière, fond, logo, icône)
**Priority:** P2
**Updated:** 2026-12-19 11:24

L'affiche est prise automatiquement sur SteamGridDB et ne peut pas être changée. Permettre de choisir les 5 images d'un jeu (SteamGridDB, puis images officielles de Steam) ; l'affiche choisie sert aux tuiles, les 5 serviront à l'ajout dans Steam.

### Plan

- Badge de la jaquette → « Images du jeu… » : affiche, bannière, fond, logo, icône, au choix parmi SteamGridDB puis les images officielles de Steam (`services/artset.py`, `routes/artset.py`, `art-set.js`).
- L'affiche choisie remplace celle des tuiles ; rien n'est écrit dans l'image `.wsquashfs`.
- Choix et nom de recherche suivent le jeu quand il est renommé.
- Tests : `test_artset.py`, `art-set.test.mjs` ; vérifié à l'écran, ordinateur et mobile.

---
## TASK-034: Onglet « Le jeu » : résumé en français et informations
**Priority:** P2
**Updated:** 2026-12-19 01:45

Résumé du jeu (en français si possible), identité, joueurs et manette, langues, configuration requise, dans un onglet de la fiche. Sources : texte saisi, `gamelist.xml`, API publique de Steam.

### Plan

- `services/gameinfo.py`, `routes/game_info.py` : résumé (saisi, puis français, puis anglais signalé) et informations depuis `gamelist.xml` et Steam ; cache et saisies dans `STATE_DIR/gameinfo`, rien d'écrit dans les images.
- `gamelist.xml` ignoré et signalé quand il décrit un autre jeu que le nom du fichier (Ride 6, Tekken 8) ; Steam cherché par l'appid de l'image, puis le nom du fichier.
- Onglet « Le jeu » (`detail/game-info.js`), choix du jeu Steam, résumé modifiable, réglage « Compléter avec Steam ».
- Saisies et choix suivent un renommage.
- Vérifié avec le vrai Steam, captures ordinateur et mobile.

---
## TASK-033: Version installée sur chaque client comparée à celle du manager
**Priority:** P2
**Updated:** 2026-12-19 01:45

Dire dans la fiche et la liste si le jeu installé sur un client est à jour par rapport au manager (`GAME_VERSION`, sinon taille de l'image). Demande l'agent 19 du lanceur pour la version ; avec un agent plus ancien, taille seule.

### Plan

- `services/install.py` : `status()` renvoie les versions lues par l'agent 19 ; dernier état connu gardé dans `STATE_DIR/install-seen.json` pour les clients hors ligne.
- `install-version.js` : verdict (version, sinon taille) ; « Installé sur » donne une ligne par client, point orange dans la liste.
- Agent 18 ou plus ancien : taille seule. Jeux hors du dossier d'installation : pas de verdict.
- Vérifié avec un vrai agent 19 (à jour, en retard, image différente, `.pc`, hors ligne).
- Reste : publier le lanceur 19. Mise à jour d'un client en un clic non faite (désinstaller puis réinstaller).

---
## TASK-032: Audit : premiers tests automatiques de l'interface (JavaScript)
**Priority:** P2
**Updated:** 2026-12-18 22:09

Point 9 de l'audit : environ 8 300 lignes de JavaScript sans aucun test.

### Plan

Fait : `frontend/tests/` (node --test, DOM simulé, sans dépendance), 15 tests sur le mode, les vues, l'ancienne version et le formatage ; travail `frontend` dans la CI ; `make test`. Reste peu couvert : sauvegardes, fiche, masse, réglages.

---
## TASK-031: Audit : accès (jeton, limite d'essais, corps de requête, déclaration aux clients, dépendances)
**Priority:** P1
**Updated:** 2026-12-18 22:09

Points 3, 4, 6, 7 et 8 de l'audit.

### Plan

Fait : jeton lié à un secret aléatoire (`STATE_DIR/session.key`, reconnexion nécessaire une fois) ; déclaration aux clients sérialisée et refaite après une réponse perdue ; corps limités (`body_limit.py`), jeton vérifié avant le corps ; `TRUSTED_PROXIES` ; certifi 2026.11.20, opentelemetry-api 1.45.3. À faire par l'utilisateur : poser `WSQUASHFS_MGR_TRUSTED_PROXIES` s'il y a un proxy.

---
## TASK-030: Audit : sauvegardes locales cherchées par la clé, récupérations parallèles, désinstallation différée
**Priority:** P1
**Updated:** 2026-12-18 22:09

Points 1, 2 et 5 de l'audit : dossier de sauvegardes cherché au nom de l'image au lieu de la clé ; fetch.part partagé par deux récupérations ; désinstallation différée exécutée avant la première analyse de la bibliothèque.

### Plan

Fait : `scan.saves_name` (clé, sinon ancien nom exact) dans `operations` et `update` ; un fichier temporaire par récupération ; `image_delete.catch_up` analyse la bibliothèque si besoin et reporte si les dossiers roms sont absents ou tous vides. Un test par point, vu en échec avant.

---
## TASK-029: Mode autonome par défaut : les fonctions connectées s'activent en mode connecté
**Priority:** P1
**Updated:** 2026-12-18 22:09

En autonome, la colonne des clients et la page Configuration restent présentes. Demande : ne pas seulement masquer ; l'autonome est la base et les fonctions connectées ne sont activées qu'en mode connecté.

### Plan

Fait : l'autonome est la base, `connected()` n'est vrai qu'en mode « connecte » lu. Configuration et Sauvegardes = vues connectées (`CONNECTED_VIEWS`). Colonne « Installé sur » construite seulement en connecté. Serveur : réglages des machines et plateformes, client d'essai et activité refusés en autonome (409). Vérifié dans un navigateur dans les deux modes : aucun appel connecté en autonome.

---
## TASK-028: Ancienne version : distinguer le vrai .old de l'annulation d'une retouche en place
**Priority:** P1
**Updated:** 2026-12-18 22:09

Après un changement d'icône, l'interface propose de supprimer un .old qui n'existe pas : seul un petit fichier d'annulation (.sb-old) est écrit, et il n'est jamais supprimé. Un compteur .sqedit reste aussi à côté de l'image.

### Plan

Fait : `has_old` = vrai `.old` seulement ; `can_undo` et `/api/image/undo` (« Annuler la dernière modification ») pour les retouches en place. Une retouche ne bloque plus la suivante. `.sb-old` effacé après 7 jours au plus, refus d'annuler si l'image a été remplacée. Compteur `.sqedit` supprimé. Textes, aide, README, SPEC corrigés. Tests : test_rebuild, test_scan, test_api, frontend/tests/old-version.

---
## TASK-027: Fiche jeu : icône rognée dans l'en-tête
**Priority:** P2
**Updated:** 2026-12-15 14:22

Depuis la refonte UI (55b80e2), l'icône carrée est coupée à gauche et à droite dans le cadre vertical de la fiche ; même défaut dans la vue liste.

### Plan

- Fait : cadres carrés (fiche 84×84, liste 44×44) et image entière (contain) ; règles `object-fit: cover` retirées de detail.css et library.css.
- Vérifié en navigateur headless avec une icône ronde de test.


- Cause : `#detail .cover img { object-fit: cover; }` dans `frontend/assets/css/views/detail.css` s'applique aussi aux icônes carrées.
- Afficher l'icône entière, garder le remplissage pour les vraies jaquettes.
- Vérifier le rendu en navigateur headless.

---
## TASK-026: Refonte de l'interface selon les maquettes docs/design/ui-refonte
**Priority:** P1 | **Tags:** ui
**Updated:** 2026-12-14 19:56

Reproduire les maquettes validées (`docs/design/ui-refonte/maquette-*.html`, brief `HANDOFF.md`) dans le frontend vanilla existant : barre du haut sans barre latérale, Bibliothèque à 4 colonnes, fiche en panneau à onglets icônes, Réglages de lancement en cartes, Sauvegardes avec bandeau d'état. Icônes et animations existantes conservées, aucun changement backend ni contrat d'API.

### Plan

Fait :
- Barre du haut : vues en icônes, sélecteur de machine avec pastilles et espace libre, boutons Réglages et Aide (menu engrenage retiré).
- Bibliothèque : en-tête de page, puces « à traiter » colorées, filtres en icônes et menu « Plus de filtres », tableau cadré en 5 colonnes (jeu + faits, taille, sauvegarde, présente sur), mode « Traiter en masse ».
- Fiche : pastilles d'état, essai scindé, onglets en icônes, blocs Sauvegarde / Lancement / Image en lignes à icônes.
- Réglages de lancement : niveau Machine/Plateforme avec étapes, profils en cartes radio, interrupteurs d'add-on, pastille « modifié », barre d'enregistrement collante.
- Sauvegardes : bandeau d'état, segments Toutes/À synchroniser/Conflits/Archives, colonnes en icônes, fiche par machine avec coche ou croix, actions en icônes.
- Vérifié : 1110 tests backend, captures 1440/1000/760/500 px comparées aux maquettes.

---
## TASK-025: Images : mémoriser le tri choisi entre les connexions
**Priority:** P2 | **Tags:** interface
**Updated:** 2026-12-14 18:58

Le tri de la page Images (ex. « Activité ») revient à « Jeu » à chaque connexion. Le mémoriser dans le navigateur, comme le fait déjà la page Sauvegardes.

### Plan

Fait :
- library.js : le tri d'Images est écrit dans localStorage (`wsfs-sort`) à chaque clic sur un en-tête, et relu dans init() ; une clé inconnue ou une valeur illisible retombe sur le tri par nom.
- Vérifié en headless : tri Activité ↓, rechargement, tri conservé.

---
## TASK-002: Renommer une image ou un dossier de jeu (onglet Images)
**Priority:** P2 | **Tags:** images
**Updated:** 2026-12-12 19:13

Concerne les images **et** les dossiers .pc (précision de l'utilisateur, 2026-12-12).

À décider : le nom du jeu est la clé des sauvegardes (`saves/<jeu>`) et le nom de la copie installée sur les clients ; l'agent des clients ne sait pas renommer. Depuis la règle de nommage (TASK-023), un changement de forme qui garde le nom technique retrouve sa réserve.

N'interroger que les clients concernés (où le jeu est installé) : la plupart des jeux ne sont ni sur aibox ni sur le Steam Deck.

### Plan

Fait (2026-12-12) — plan docs/superpowers/plans/2026-12-12-renommage.md, spec docs/superpowers/specs/2026-12-12-renommage-design.md.
- Lanceur (main 28c5f00, non publié) : Syncer.RenameContext (saves, identité, états de synchro, archives --erase ; collisions vérifiées avant tout, retour arrière) ; route POST /v1/games/rename, agent 18, contrat.
- Manager (main b21305c) : AgentHost.games_rename ; renommages en attente par client rejoués au retour (avant les désinstallations reportées) ; service image_rename (aperçu, refus dont jeu en cours et sauvegardes partagées, déplacement réserve/archive/échéance, alias) ; tâche « rename » ; fenêtre « Renommer… » ; aide et README.
- Lanceur < 18 ou client occupé/injoignable : renommage en attente. Seuls les clients ayant la copie sous ce nom exact sont renommés.
- Vérifié : manager 1110 tests, ruff, mypy ; lanceur go test ./... ; essai navigateur headless sur une copie.
- Reportés : réserve fantôme si un client revient avant toute réserve ; pas de reprise après redémarrage en plein renommage ; petites retouches de la fenêtre.

---
## TASK-001: Supprimer une image (onglet Images)
**Priority:** P2 | **Tags:** images
**Updated:** 2026-12-12 17:22

À décider avant d'implémenter :
- fichiers voisins (`.old`, `.sb-old`, `.autorun`, `.keys`) ;
- sauvegardes ;
- copies installées sur les clients ;
- suppression définitive (pas de corbeille sur le partage).

### Plan

Fait (5d6f5d4, fusionné dans main, non poussé) :
- « Supprimer l'image… » (menu ⋯ de la fiche, barre de sélection, mode Connecté) avec aperçu : fichiers et voisins, clients où le jeu est installé, hors ligne, archivage ; refus sur conflit ou client en avance.
- Tâche « delete » : voisins puis image, relecture, désinstallation ciblée (hors ligne → à son retour, uninstall_pending.json), archivage immédiat (sauté sans sauvegarde).
- Relecture finale : 5 points importants corrigés (voisin partagé gardé, image en dernier, seul l'injoignable est reporté, attente oubliée si l'image revient ou réinstallée, jeu en cours revérifié). 1039 tests.
- Mineurs laissés : homonymes de systèmes différents, catch_up non isolé, aperçu relancé à la soumission.

---
## TASK-024: Retirer la migration de la réserve vers les noms techniques (tous les clients migrés)
**Priority:** P3 | **Tags:** nettoyage, sauvegardes
**Updated:** 2026-12-12 16:00

Le manager a migré sa réserve au démarrage (tâche « sauvegardes : passage aux noms techniques », 120 lignes au journal). Les 3 clients (SteamBox, aibox, Steam Deck) ont été migrés à la main le 2026-12-12 avec un script ponctuel. Depuis le manager, il ne reste plus aucun ancien nom chez les clients, et les 103 jeux ont tous leur réserve. Le passage d'un ancien nom à la clé n'a donc plus d'utilité.

À faire **après la fin des tests de migration**.

Code à retirer ou à simplifier :
- `backend/app/services/saves_migrate.py` et son appel au démarrage dans `main.py`, avant la file et les clients ;
- `_fold` (versions datées rangées, meta mise de côté en meta-<src>.json) s'il ne sert qu'à la migration ;
- `archive_watch.rename`, s'il ne sert qu'à elle ;
- dans `saves_keys.py`, les replis qui retrouvent une réserve sous un ancien nom, à vérifier un par un ;
- les tests et la doc liés.

Attention : **garder la règle de nommage** elle-même (`tech_name`, `save_key` de la bibliothèque, regroupement par numéro Steam puis par clé, `client_name`).
- Le changement de nom d'une image doit continuer de retrouver sa réserve.
- Les entrées `switch:`/`dossier:` restent hors règle des clés.

Le lanceur a sa propre tâche pour la même raison (gamekey.go).

### Plan

Fait (branche chore/retrait-migration, 3816730, image non reconstruite) :
- Code retiré : saves_migrate.py et son test, l'opération « migrate » (saves_actions, task_lanes, deps), background.run_migrate et submit_migrate, la reprise à la relecture de la bibliothèque, TaskQueue.run_inline et archive_watch.rename.
- saves_keys.py est gardé tel quel : ses alias servent au regroupement par numéro Steam et aux agents de moins de 17, pas à la migration de la réserve.
- Tests : test_no_migration.py (démarrage sans renommage, op « migrate » refusée) d'abord rouge, puis vert. 1021 tests, ruff et mypy propres.
- README et contrat de l'agent mis à jour.

---
## TASK-023: Règle de nommage : réserve et archives au nom technique, migration au démarrage
**Priority:** P1
**Updated:** 2026-12-12 14:03

Renommer une image ou un dossier .pc (retouche de forme) sans perdre son contexte côté manager. Spec : docs/superpowers/specs/2026-12-12-regle-de-nommage-design.md ; plan : docs/superpowers/plans/2026-12-12-regle-de-nommage.md (tâches 5 à 9).

### Plan

Fait (branche feat/regle-nommage, 20 commits) : `tech_name` (contrat commun) ; saves_migrate.py (réserve, archives, archive-watch au nom technique, au démarrage avant la file, reportée si bibliothèque illisible, nom gardé, doublons laissés/rangés) ; ImageInfo.save_key/steam_appid/override_note, has_image/archive_watch par clé, refus avant la première analyse ; saves_keys.py (regroupement numéro puis clé, alias sûrs, `client_name` = nom propre au client) ; interface aux noms d'images ; docs README/aide. 1033 tests, ruff/mypy verts ; essai à blanc sur la réserve réelle OK. Non poussé.

---
## TASK-022: Archives : un client hors ligne n'est ni un échec ni attendu
**Priority:** P1
**Updated:** 2026-12-12 03:35

Le Steam Deck ne se connecte presque jamais : l'archivage de Split Fiction a fini « en échec » parce qu'il était injoignable, et l'archivage automatique attendait que tous les clients répondent (il ne se serait jamais déclenché).

### Plan

Fait :
- _archive_delete : client hors ligne ou jeu en cours → `ok` et `deferred` vrais (« steamdeck hors ligne : suppression à son retour »), la tâche n'échoue plus.
- archive_refusal : l'automatique n'attend plus les clients hors ligne ; leur copie est revérifiée à leur retour (installé ou modifiée → gardée).
- Interface : ligne reportée marquée ↻, bilan « dont N reportée(s) au retour du client ». Aide et README à jour.

---
## TASK-021: Archives : finitions après relecture (échéances orphelines, règle de nom, dialogue, tests de course)
**Priority:** P2
**Updated:** 2026-12-12 03:22

Reliquats de la relecture de TASK-020 : échéances de jeux sortis de la réserve jamais nettoyées ; interface et serveur qui ne reconnaissent pas les images de la même façon (appliquer la règle de nom du lanceur partout) ; dialogue sans la version gardée et suppression d'archive par confirm() ; tests de course réels.

### Plan

Fait :
- Échéances retirées quand le jeu a quitté la réserve sans être archivé (observe et _due).
- Présence d'image : nom tiré par game_name, exact ou rapproché (une image renommée retient l'archivage), `.squashfs` exclu ; `image` exposé dans /api/saves/status et repris par l'interface (le serveur seul décide).
- Dialogue d'archivage : « Sera gardé » (date, client, taille) ; suppression d'archive par #dlg-archive-delete.
- Tests de course à deux fils (synchro auto pendant un archivage, envoi d'un client pendant la copie) : passent avec les verrous de la relecture.

---
## TASK-020: Archives des sauvegardes : archivage auto (24 h) et manuel, restauration, suppression d'archive
**Priority:** P1
**Updated:** 2026-12-12 02:33

Conception : docs/superpowers/specs/2026-12-12-archives-sauvegardes-design.md. Plan : docs/superpowers/plans/2026-12-12-archives-sauvegardes.md. Branche feat/archives-sauvegardes.

### Plan

Fait (branche feat/archives-sauvegardes, spec et plan dans docs/superpowers/) :
- Stockage `<réserve>/.archives/<jeu>/` (saves_archive.py) : une copie unique, restauration, suppression définitive.
- Tâche « saves » op archive : conditions (image, copie manager, conflit, installé, dossiers/Switch refusés), effacement définitif chez les clients (agent 16, discard) et de la réserve ; clients injoignables effacés au retour.
- Archivage automatique 24 h par événements (archive_watch.py : lecture de la bibliothèque, retour d'un client), restauration quand l'image revient ; un jeu archivé reste hors du suivi.
- Interface : Archiver… (menu et sélection), dialogue de ce qui sera effacé, section Archives, aide, README.

---
## TASK-019: Corrections de l'audit : config.json, clickjacking, purge .old, connexion, envoi des sauvegardes, lint
**Priority:** P1
**Updated:** 2026-12-11 23:44

Points relevés par l'audit du 2026-12-12 :
1. Écritures concurrentes de config.json (`_save_runtime` hors verrou, add/remove_machine lus hors verrou) : perte possible de `manager_token_sha256`.
2. Pas de protection contre l'encadrement (clickjacking).
3. Purge des .old seulement au démarrage.
4. Limite des essais de connexion contournable en parallèle.
5. `saves_put` async avec E/S et verrou bloquants.
6. ruff / mypy, version incohérente, CI absente.

### Plan

Fait :
- config.json : `_config_lock` (RLock) dans `_save_runtime` ; `update_saves_machines` pour add_machine, remove_machine, set_icon (test_config_lock.py, qui échoue sans le verrou).
- `X-Frame-Options: DENY` + CSP `frame-ancestors 'none'` (middleware no_framing).
- Purge des .old : `purge_loop` au démarrage puis toutes les 24 h, arrêtée avec le service (test_background.py).
- Connexion : chaque essai est compté dès son arrivée, sous verrou (test en parallèle).
- saves_put : disque, fsync et STORE_LOCK passent par run_in_threadpool (test : /v1/info répond pendant qu'un envoi attend le verrou).
- ruff et mypy propres ; version unique `app.__version__` ; httpx2 en dépendance de dev ; CI `.github/workflows/tests.yml` (squashfs-tools 4.7.5 compilé, ruff, mypy, pytest). 900 tests verts.

---
## TASK-018: Fiche d'un dossier de jeu : autorun enregistré tout seul, onglets Fichiers et Journal
**Priority:** P1 | **Tags:** images
**Updated:** 2026-12-11 14:14

Pour un dossier `.pc`, pas de surcharge : une modification de l'autorun est écrite directement dans l'`autorun.cmd` du dossier. Afficher aussi Fichiers et Journal, masqués sans raison valable.

### Plan

- `operations.write_folder_autorun`, partagée par `PUT /api/folders/autorun` et les actions en masse ; surcharge existante reportée puis supprimée
- Fiche d'un dossier : enregistrement automatique, état affiché, « Rétablir » et « Terminer » à la place de la carte Surcharge
- Onglets Fichiers et Journal pour les dossiers (essais et compressions)
- Vérifié : suite de tests, parcours complet en navigateur sur des dossiers de test

---
## TASK-017: Clés FPS_LIMIT, DXVK_HUD, GXVK et WAYLAND, guillemets de ENV=
**Priority:** P2
**Updated:** 2026-12-10 13:57

Suit le lanceur (TASK-017 et TASK-018 de wsquashfs-launcher) : nouvelles clés dans les formulaires et l'aide, ENV= découpé hors guillemets.

### Plan

Fait : FPS_LIMIT, DXVK_HUD, GXVK et WAYLAND dans autorun.py, machine_config.py (guide, variables WSQUASHFS_*), la fiche et l'aide ; split_env suit splitEnv du lanceur ; contrat de l'agent recopié (oublié au lot précédent). 881 tests OK.

---
## TASK-016: Images : filtre Synchro
**Priority:** P2 | **Tags:** interface, sync
**Updated:** 2026-12-08 23:44

Filtre de la barre d'Images selon l'état de synchro des sauvegardes (conflit, à envoyer, à récupérer, à jour, hors ligne, non partagée, sans sauvegarde).

### Plan

Fait : entrée `sync` dans FILTERS (library.js), cas `sync` dans matches. « Non partagée » regroupe none et absent, « sans sauvegarde » couvre les jeux sans état. Ajout de state.filter.sync (core.js) et mise à jour de l'aide. Le filtre disparaît hors mode Connecté, faute de choix utile.

---
## TASK-015: Images : temps depuis la dernière synchro et dernière activité triable
**Priority:** P2 | **Tags:** interface, sync
**Updated:** 2026-12-08 23:39

Sous Synchro : « il y a X » depuis la dernière synchro. Sous État : dernière activité (en cours sur un client, sinon dernière partie connue), avec un tri « Activité ».

### Plan

Fait :
- Backend :
  - save_files_stat renvoie la taille et la date du fichier de sauvegarde le plus récent, dans le même parcours ;
  - ImageInfo.saves_newest est mis en cache avec les tailles.
- saves.js :
  - syncCell ajoute la ligne « il y a X » ;
  - lastActivityOf(i) donne « en cours » (agent 11) ou la dernière partie : saves_newest, la copie du manager ou celle des clients.
- library.js : cellule État avec l'activité dessous ; en-tête « État · Activité » ; tri `activity`, du plus récent au plus ancien.
- CSS : colonne État élargie à 140 px ; ligne de synchro alignée à gauche.
- Aide mise à jour.

---
## TASK-014: Sauvegardes : l'essentiel dans Images, l'onglet dédié en secondaire
**Priority:** P2 | **Tags:** interface, sync
**Updated:** 2026-12-08 21:26

Images centralise le quotidien des sauvegardes : colonne Synchro (état, détail par client), tailles regroupées (image/dossier, prefix, sauvegarde), pastilles « à synchroniser » / « conflits », Synchroniser dans la barre de sélection (la plus avancée → clients en retard), fiche Sauveg. avec l'état par client, la copie du manager et l'action proposée. Sauvegardes garde les opérations sensibles (source/cibles manuelles, restauration, suppressions, Switch, dossiers déclarés, jeux sans image) ; onglet après Configuration ; Images vue par défaut.

### Plan

Fait :
- Images devient la vue centrale des sauvegardes. On y trouve :
  - une colonne Synchro, avec le détail par client en infobulle ;
  - les pastilles « conflits » et « à synchroniser » ;
  - le bouton Synchroniser dans la barre de sélection : la copie la plus avancée part vers les clients joignables en retard, après confirmation, et les conflits sont écartés ;
  - l'onglet Sauveg. de la fiche : état par client et copie du manager, action proposée, Synchroniser, et le lien « Gérer dans Sauvegardes ».
- Tailles réparties sur trois colonnes : Taille (image ou dossier), Prefix (type et taille) et Sauveg.
- Sauvegardes devient secondaire : l'onglet passe après Configuration et son compteur ne montre que les conflits. Images est la vue par défaut.
- saves-folders.css est importé hors couche : les cellules d'Images n'utilisent plus la classe .sync, sinon le masquage des colonnes ne s'appliquait plus quand la fiche est ouverte.
- Aide mise à jour.

---
## TASK-013: Images : sauvegardes du profil Public, dossiers .pc présents sur les clients, pastille de type
**Priority:** P1 | **Tags:** interface, sync
**Updated:** 2026-12-08 20:34

Taille des sauvegardes : Public compté (émulateurs Steam). install.status relaie folders (agent 14) : colonne Clients et filtre par client pour les .pc. Pastille ronde à la place du texte « dossier » / « travail ». Onglet Images : total images + dossiers.

### Plan

Fait : scan.SYSTEM_PROFILES sans Public ; install.status renvoie folders ; gamesOf = images + dossiers, colonne Clients et pastilles pour les .pc (« Présent sur ») ; kindFlag = pastille ronde (dossier / paquet) à côté du nom ; onglet Images = total avec détail en infobulle ; contrat 14 recopié. 880 tests.

---
## TASK-012: Fusion de l'onglet Dossiers dans Images
**Priority:** P2 | **Tags:** interface
**Updated:** 2026-12-08 20:15

Images reprend tout ce que faisait l'onglet Dossiers : dossiers de travail .wine dans la liste, compression (analyse + autorun), suppression vérifiée des dossiers compressés, illustrations des dossiers, pastille « à compresser ». L'onglet Dossiers disparaît. Captures avant commit.

### Plan

Fait : onglet Dossiers retiré. Images liste les .wine (étiquette « travail », état de compression, panneau du dossier), filtre Type à 3 choix, pastille « à compresser », étiquette « Compressé » sur les .pc ; barre de sélection : Compresser…, illustrations et suppression des dossiers ; menu … d'un .pc : compresser / supprimer le dossier. folders.js → pack.js ; actions d'images limitées aux ids de la bibliothèque (selectedIds). Aide à jour.

---
## TASK-011: Configuration : client hors ligne, attente courte et message clair
**Priority:** P2
**Updated:** 2026-12-08 19:50

Steam Deck (rarement connecté) : la page Configuration restait sur « Lecture de steamdeck… » (connexion jusqu'à 30 s : _config_request remplaçait le délai de connexion de 10 s) puis affichait l'erreur réseau brute. Les clients sont autonomes : un client éteint est un cas normal.

### Plan

Fait : connexion des requêtes de configuration limitée à 4 s (`CONFIG_CONNECT`, au lieu de 30 s) ; `api.js` garde le code HTTP de l'erreur ; page Configuration : client injoignable (502) → « <client> est hors ligne », explication (clients autonomes), bouton Réessayer, détail technique replié. Test du délai ; vérifié en navigateur headless ; suite 880 OK.

---
## TASK-010: Configuration en onglets Lanceur / OptiScaler sur toute la largeur ; arc des logos Steam neutre
**Priority:** P2
**Updated:** 2026-12-08 19:22

La page Configuration laissait la moitié droite vide et empilait tout (long défilement) ; l'arc des logos Steam/SteamOS prenait la teinte de sélection (rose).

### Plan

Fait : onglets Lanceur / OptiScaler (mémorisés, point sur l'onglet modifié, un seul Enregistrer) ; page jusqu'à 1760 px, réglages de chaque groupe sur deux colonnes (et « Toutes les options » d'OptiScaler) ; arc des logos Steam et SteamOS en `var(--text)` au lieu de currentColor. Vérifié en navigateur headless.

---
## TASK-009: Tailles prefix / sauvegardes, compteur d'images, logo SteamOS, infobulles OptiScaler
**Priority:** P2
**Updated:** 2026-12-08 19:08

- Dossiers : EA FC 27 affichait 1,7 Go (prefix Proton entier, dont 1,4 Go de AppData/Local/Temp) contre 926 Ko dans Sauvegardes (périmètre de CollectSaveFiles du lanceur).
- Logo SteamOS invisible sur fond sombre : remplacé par le Steam Deck « pink orb » (Wikimedia Commons).
- Configuration : infobulles des clés OptiScaler essentielles en anglais (commentaire du OptiScaler.ini) alors que l'aide française existe.

### Plan

Fait :
- `scan.py` : `saves_size` = périmètre du lanceur (pfx/drive_c/users, Documents/AppData…, sans Temp ni caches) et nouveau `prefix_size` = dossier entier ; listes Images et Dossiers : colonne « Taille prefix » (infobulle : prefix et sauvegardes seules), fiche : sauvegardes seules.
- Compteur : 205 = 194 images + 11 dossiers de jeu ; l'onglet compte les images, le titre « N images + M dossiers de jeu ».
- Logo SteamOS : Steam Deck « pink orb » (Wikimedia Commons), arc en currentColor.
- Infobulles OptiScaler : aide française pour les clés essentielles, « Aide d'OptiScaler (en anglais) » pour les autres.
- Vérifié en navigateur headless ; suite 879 OK.

---
## TASK-008: Configuration : premier chargement sans interroger tous les clients
**Priority:** P2
**Updated:** 2026-12-08 18:45

La page attendait GET /api/config/machines, qui interroge chaque client (3 s pour un Steam Deck éteint : « No route to host »), alors qu'elle n'utilise que l'id et le nom.

### Plan

Fait : `GET /api/config/machines?probe=false` (id, nom, type, aucun agent interrogé), utilisé par `loadConfig`. Mesuré avant : 3,1 s dus au Steam Deck injoignable. Test ajouté, suite 878 OK.

---
## TASK-007: FSR 4 sur RDNA 3 et RDNA 3.5
**Priority:** P2
**Updated:** 2026-12-08 18:33

FSR 4 fonctionne sur RDNA 3 (RX 7000, 780M) et RDNA 3.5 (890M, 8060S), vérifié par l'utilisateur. La table PCI et les textes le limitaient aux RX 9000.

### Plan

Fait : FSR 4 reconnu sur RX 7000 (0x7440–0x749F), Phoenix, Krackan, Strix Point et Strix Halo (`hardware.py`) ; textes FSR4, pitch Performance AMD et note de détection partielle mis à jour (sans « à vérifier ») ; note de `--setup` du lanceur corrigée. Suite 877 OK.

---
## TASK-006: Profil conseillé : Performance selon le fabricant du GPU principal
**Priority:** P2
**Updated:** 2026-12-08 15:05

aibox (Radeon Strix Halo 0x1586, RDNA 3.5, sans FSR 4) se voyait conseiller Standard alors que Performance AMD (FSR 3.1 + fsync) lui convient et est déjà en place. La recommandation exigeait FSR 4 ou DLSS.

### Plan

Fait : `_recommended` conseille Performance selon le fabricant du GPU principal en détection exacte (Standard en détection partielle) ; Strix Halo / Strix Point nommés dans `hardware.py` ; aide #h-config précisée. 3 tests, suite 876 OK.

---
## TASK-005: Profil déduit : départager par les réglages distinctifs
**Priority:** P2
**Updated:** 2026-12-08 14:53

Sur la SteamBox (Streaming appliqué avant la détection complète), le profil déduit était « proche de Standard » (1 écart) plutôt que Streaming (2 écarts) : égalité de score départagée par l'ordre de la liste. Un profil dont les réglages distinctifs sont en place doit passer devant.

### Plan

Fait : `match_profile` classe par (écarts − réglages distinctifs en place, −réglages distinctifs, ordre) avec `_hits`. La SteamBox redevient « proche de Streaming » (FSYNC, DLSS à ajouter). Deux tests, suite 873 OK.

---
## TASK-004: Configuration : profils d'usage, profil en place et options expliquées
**Priority:** P2 | **Tags:** interface, configuration
**Updated:** 2026-12-08 12:08

La page Configuration montre des clés brutes (DXVK, FSR4…) en 1/0 : on ne sait ni à quoi sert une option, ni s'il faut l'activer, ni quel profil est en place. Profils d'usage (Standard, Performance selon GPU, Portable/Steam Deck, Compatibilité) recommandés selon le matériel du client, profil déduit des réglages, options en langage clair.

### Plan

Fait : services/hardware.classify (Deck, portable, SteamBox par son icône, FSR 4 = RDNA 4, DLSS = RTX, fsync ; repli prudent pour un agent < 13) ; machine_config : GUIDE (options en clair), profils Standard, Performance AMD/NVIDIA, Portable, Streaming (SteamBox), Compatibilité + Génération d'images, recommandation selon le matériel, match_profile (profil en place et écarts, seules les clés qui ont une variable WSQUASHFS_* côté lanceur sont superposées) ; page Configuration : carte Profil, options expliquées avec conseil, Avancé replié ; aide à jour. Un profil retire les clés OptiScaler des autres profils au lieu d'écrire le défaut en dur.

---
## TASK-003: Sauvegardes : couches pfx/ et game/ du lanceur (préfixe séparé du jeu)
**Priority:** P1 | **Tags:** sauvegardes, lanceur
**Updated:** 2026-12-06 13:31

Suit TASK-003 de wsquashfs-launcher (06/12) : `saves/<jeu>` devient `pfx/` (prefix, ou couche haute d'une image qui en contient un) et `game/` (couche haute d'une image qui ne contient que le jeu). Le manager cherchait les fichiers masquants et posait `user.reg` directement dans `saves/<jeu>`.

### Plan

Fait (06/12) : `scan.saves_layer` (game/ si présent, sinon pfx/), utilisé par update.py (fichiers masquants, mise de côté) et operations.py (fichiers masquants, user.reg) ; tests adaptés (842 OK), README. Image du manager à reconstruire par l'utilisateur.

---
