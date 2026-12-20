# Backlog

## TASK-040: Récupérer la partie de Professor Layton perdue sur SteamBox
**Priority:** P1 | **Tags:** sauvegardes
**Updated:** 2026-12-20 21:55

La partie de SteamBox a été effacée le 20/12/2026 à 22:40 par la poussée du manager. Les fichiers se trouvaient sous `saves/professorlaytonandthenewworldofsteam/pfx/drive_c/users/steamuser/AppData/LocalLow/LEVEL5 Inc_/Professor Layton and the New World of Steam/Remote/Users/76561197960287777/`.

Déjà vérifié, rien trouvé :
- `/backup/<jeu>/` et `/backup/.archives` du manager ;
- `~/.local/share/wsquashfs/backups` sur SteamBox.

Reste à chercher :
- instantanés btrfs ou sauvegardes Unraid du volume de SteamBox ;
- `Users/ffffffcca95adee7/` (seul `UserSettings0.sav` reste) ;
- éventuelle copie ailleurs (Steam Cloud non : émulateur Goldberg).

Ne rien pousser vers SteamBox pour ce jeu avant d'avoir conclu. Si rien n'est récupérable, le dire à l'utilisateur.

---
## TASK-039: Historique des sauvegardes : garder la dernière version de chaque machine
**Priority:** P1 | **Tags:** sync, sauvegardes
**Updated:** 2026-12-20 22:09

**Constat (20/12/2026) :** dans `/backup/professorlaytonandthenewworldofsteam/`, les envois de SteamBox du 11/12 (19:00 et 19:41) ont disparu. Il n'y reste que les versions du 20/12, quasi vides : 4 essais du Deck en quelques minutes ont fait sortir de l'historique la seule version qui contenait la partie.

**Cause :** `KEEP_ARCHIVES = 3` (`backend/app/services/saves_store.py:28`), appliqué par `prune` (l. 165-168) après chaque `store_archived`, sans regard pour la machine d'origine ni pour le contenu.

**Principe (décision de l'utilisateur, 20/12) :** ce n'est pas au client de gérer les sauvegardes, c'est le rôle du manager. L'agent ne garde pas de copie avant une poussée (il ne met de côté que les changements jamais envoyés) : l'historique du manager doit donc toujours contenir ce qu'une poussée remplace (tâche du lanceur fermée pour cette raison).

**Attendu :**
- la rotation garde toujours la dernière version envoyée par **chaque** machine, en plus des 3 plus récentes ;
- une version qui contient des fichiers de partie n'est pas supprimée au profit de versions qui n'en ont pas (même règle de « contenu de partie » que TASK-038) ;
- l'interface permet de restaurer une version précise vers une machine (vérifier ce qui existe déjà).

**Tests :** 4 envois d'une machine B après un envoi de A → la version de A est toujours là.

---
## TASK-038: Synchro auto : une sauvegarde sans partie ne doit jamais écraser les autres machines
**Priority:** P0 | **Tags:** sync, sauvegardes, bug
**Updated:** 2026-12-20 21:56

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

---
