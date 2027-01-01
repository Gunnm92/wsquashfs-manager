# Work Log

Top-level trace of completed work and key decisions. One entry per task moved to Done — newest at top. Keep entries short (3–5 lines); detailed steps stay in each task's `### Plan` in `DONE.md`.

**Entry template** (insert after this header, before existing entries):

```markdown
## TASK-049 — 2027-01-01
**What:** Sauvegardes : base connue, un seul côté changé, conflit seulement sous 50 % du poids de l'autre (au lieu de 90 %), manager et lanceur.
**Decisions:** Les sauvegardes automatiques tournantes (Age of Mythology, 81 %) passent ; Castlevania (22 %) reste bloqué ; base inconnue inchangée (10 %).
**Outcome:** Non commité ; lanceur et image du manager à publier ensemble.

---

## TASK-051 — 2027-01-01
**What:** Sauvegardes Switch : nom et jaquette lus dans la ludothèque du manager, icône de console Switch / Switch 2.
**Decisions:** Nom de la ludothèque avant celui des clients (stable, clients éteints compris) ; édition Switch 2 sans fiche (`04…001`) : fiche du jeu d'origine.
**Outcome:** Xenoblade Chronicles 2 garde le nom erroné de sa fiche gamelist.xml (« Xenoblade Chronicles 3: DLC Wave 2 »), à corriger dans Batocera.

---

## TASK-050 — 2027-01-01
**What:** Interface tenue à jour par les événements des clients : fin de partie, état de liaison, « Synchroniser » complet (manager compris).
**Decisions:** Jamais de polling des clients (SPEC § 1) : les deux relectures toutes les 20 s retirées, compteur `changes` à la place.
**Outcome:** Va avec la TASK-061 du lanceur. Un client qui s'éteint n'envoie pas encore d'événement.

---

## TASK-048 — 2026-12-28
**What:** Galerie de thèmes dans Réglages › Apparence : Nuit, Noir OLED, Clair, Nord, Rétro, Prune.
**Decisions:** Choix retenu par navigateur, appliqué au clic sans « Enregistrer » ; un thème = un bloc de couleurs de base, le reste en est déduit. Pas de thème vert (Forêt remplacé par Prune).
**Outcome:** À voir avec les vraies jaquettes, surtout en Clair ; image du manager à publier.

---

## TASK-047 — 2026-12-22
**What:** Un client hors de la maison est affiché « à distance, vu il y a X » au lieu de « hors ligne ».
**Decisions:** Date du dernier appel reçu de lui, venu d'Internet ; une heure au plus. Aucun contact supplémentaire.
**Outcome:** À confirmer à l'écran avec le Deck.

---

## TASK-046 — 2026-12-22
**What:** Plus de passage toutes les 2 minutes : le manager ne contacte un client que sur événement (annonce, fin de partie, partie reçue, démarrage du manager).
**Decisions:** Réglage oui/non `auto_push` à la place de l'intervalle ; un seul client contacté par événement.
**Outcome:** Demande la version 23 de l'agent pour l'annonce et le réveil ; les anciens agents gardent la fin de partie.

---

## TASK-045 — 2026-12-22
**What:** Deux adresses du manager, privée et publique, données à tous les clients.
**Decisions:** Remplace l'adresse par client de TASK-044, retirée : l'adresse publique est la même pour tous.
**Outcome:** Demande le lanceur agent 22 ; un client absent la reçoit à son retour.

---

## TASK-002 — 2026-12-12
**What:** Renommer une image ou un dossier .pc depuis l'onglet Images ; contexte de sauvegardes déplacé, copies installées renommées (agent 18), renommages en attente rejoués au retour des clients.
**Decisions:** Lanceur < 18, client occupé ou hors ligne : renommage en attente (jamais un échec) ; refus si les sauvegardes sont partagées avec une autre copie ; seuls les clients ayant la copie sous ce nom exact sont renommés.
**Outcome:** Fusionné (manager b21305c, lanceur 28c5f00) ; publication du lanceur et image du manager à faire.

---

## TASK-### — YYYY-MM-DD
**What:** One-line summary of what was delivered.
**Decisions:** Key choices made and why (skip if none).
**Outcome:** Result or follow-ups (skip if obvious from What).

---

## TASK-044 — 2026-12-22
**What:** Adresse du manager propre à un client (menu du client), pour le Deck hors de chez soi ; plus de sync.json à modifier à la main.
**Decisions:** Réglage par client plutôt qu'une seconde adresse pour tous : aucun changement du lanceur, SteamBox et AIBox restent en local.

---

## TASK-043 — 2026-12-22
**What:** Retouche ou ajout d'illustration en échec : l'image revient à son état d'origine, à l'octet près ; cible exacte des liens en mode flux.
**Outcome:** Non poussé ; image Docker du manager à publier après accord.

---

## TASK-042 — 2026-12-21
**What:** Une copie nettement plus légère (moins de 90 % de la partie) ne remplace plus jamais une plus lourde, même avec une base connue : conflit (manager `decide`, lanceur `decideSync`) ; `best` pèse la partie.
**Decisions:** Conflit plutôt que d'imposer la plus lourde (une vraie nouvelle partie n'est pas écrasée) ; garde sur la taille seule ; ancien agent sans game_size : inchangé.
**Outcome:** Cas Castlevania (1 Mo du Deck remplacé par 232 Ko de SteamBox) couvert dans le contrat.

---

## TASK-041 — 2026-12-21
**What:** Réglages de plateforme cachés : `.defaults.autorun` et `.optiscaler.ini` au lieu de `_` (manager et lanceur).
**Decisions:** Le lanceur lit encore l'ancien nom s'il est seul ; le manager renomme l'ancien fichier à la première lecture.
**Outcome:** Publier le lanceur avant l'image du manager.

---

## TASK-040 — 2026-12-21
**What:** Partie de Professor Layton introuvable (SteamBox, historique du manager, hôte Unraid) : perdue.
**Decisions:** Conflit départagé en gardant la copie de SteamBox (ses réglages) ; le Deck la reçoit à la synchro suivante.

---

## TASK-039 — 2026-12-21
**What:** Historique : 3 versions récentes + la dernière de chaque machine + la dernière avec partie ; copie du client gardée avant toute poussée ; pas de version pour une copie identique.
**Decisions:** Si la copie du client ne peut pas être gardée, la poussée n'a pas lieu ; une copie sans partie n'est pas gardée.
**Outcome:** Non commité ; image du manager à reconstruire.

---

## TASK-038 — 2026-12-21
**What:** « La plus lourde gagne » appliquée à toutes les décisions automatiques (manager `decide`, lanceur `decideSync`), taille mesurée sans journaux ni caches.
**Decisions:** Taille inconnue → conflit ; une copie sans partie ne remplace jamais une partie ; en-tête `newest` absent ≠ maintenant.
**Outcome:** Simulation sur les 134 couples réels : aucune décision changée, Layton reste en conflit. Lanceur TASK-044 (agent 21) à publier.

---
```

## TASK-036 — 2026-12-20
**What:** « Ajouter à Steam… » : raccourci, cinq images et collection « WSquash » sur les clients, à la place de Steam ROM Manager.
**Decisions:** Jeux de Steam ROM Manager jamais modifiés sans demande ; client absent : demande gardée.
**Outcome:** Essai réel validé par l'utilisateur.

---

## TASK-037 — 2026-12-19
**What:** Choix de l'icône du jeu : les mêmes icônes SteamGridDB que « Images du jeu… » ; les `.ico` n'étaient pas demandées (Songs of Silence : 9 au lieu de 1).
**Decisions:** `.ico` converties en PNG avant d'être intégrées ; le choix automatique les voit aussi ; icônes déjà intégrées inchangées.
**Outcome:** Image du manager à publier.

---

## TASK-035 — 2026-12-19
**What:** Choix des cinq images d'un jeu (affiche, bannière, fond, logo, icône), SteamGridDB puis images officielles de Steam.
**Decisions:** Rien n'est écrit dans l'image `.wsquashfs` ; les choix suivent le jeu quand il est renommé.
**Outcome:** Image du manager à publier.

---

## TASK-033 et TASK-034 — 2026-12-19
**What:** Onglet « Le jeu » (résumé en français, informations) ; version installée sur chaque client comparée à celle du manager.
**Decisions:** `gamelist.xml` ignoré quand il décrit un autre jeu ; Steam consulté à l'ouverture de l'onglet seulement ; version absente : comparaison par la taille.
**Outcome:** « Le jeu » est le premier onglet, ouvert par défaut ; clients à passer au lanceur 19 pour lire les versions, taille seule d'ici là.

---

## TASK-028 à TASK-032 — 2026-12-18
**What:** Corrections de l'audit (sauvegardes cherchées par la clé, récupérations parallèles, désinstallation différée, jeton de connexion, corps de requête, déclaration aux clients, dépendances), vraie distinction entre `.old` et annulation d'une retouche en place, mode autonome par défaut, premiers tests de l'interface.
**Decisions:** Retouche en place annulable 7 jours, un seul niveau, jamais bloquante ; fonctions connectées activées (et non masquées) par le mode connecté ; jeton lié à un secret de l'installation.
**Outcome:** Une reconnexion nécessaire après la mise à jour ; `WSQUASHFS_MGR_TRUSTED_PROXIES` à poser s'il y a un proxy ; image du manager à reconstruire.

---

## TASK-027 — 2026-12-15
**What:** Icône du jeu entière dans la fiche et la vue liste (cadres carrés, contain), rognée depuis la refonte UI.

---

## TASK-026 — 2026-12-14
**What:** Refonte de l'interface d'après les maquettes docs/design/ui-refonte : barre du haut, Bibliothèque, fiche, Réglages de lancement, Sauvegardes (JS et CSS vanilla, sans changement d'API).
**Decisions:** Icônes animées existantes gardées (pas Lucide) ; états normaux masqués, seules les anomalies en badge ; menu engrenage remplacé par les boutons Réglages et Aide.
**Outcome:** 1110 tests passent ; vérifié par captures en mode connecté simulé ; panneau d'un dossier .pc non vu (pas de dossier dans les données de test).

---

## TASK-025 — 2026-12-14
**What:** Le tri de la page Images (ex. Activité) est mémorisé dans le navigateur et retrouvé à la connexion suivante.
**Decisions:** Même mécanisme que la page Sauvegardes (localStorage, clé `wsfs-sort`) ; valeur inconnue → tri par nom.

---

## TASK-001 — 2026-12-12
**What:** Supprimer une image depuis Images : fichiers et voisins, désinstallation des seuls clients concernés, sauvegardes archivées aussitôt.
**Decisions:** Sauvegardes archivées (choix A) ; client hors ligne → à son retour ; refus sur conflit ou client en avance.
**Outcome:** Fusionné (5d6f5d4), relecture finale corrigée ; quelques mineurs notés dans la tâche.

---

## TASK-024 — 2026-12-12
**What:** Retrait de la migration de la réserve (saves_migrate, op migrate, run_migrate, run_inline, archive_watch.rename).
**Decisions:** saves_keys gardé : ses alias servent au numéro Steam et aux agents < 17, pas à la migration.
**Outcome:** Branche chore/retrait-migration, image non reconstruite.

---

## TASK-023 — 2026-12-12
**What:** Règle de nommage côté manager : réserve, archives et état au nom technique (`tech_name`, contrat commun), migration au démarrage (avant la file, reportée si la bibliothèque est illisible) listée au journal, regroupement des clients par numéro Steam puis par clé, chaque client appelé par son propre nom.
**Decisions:** Rien n'est effacé (doublons laissés et signalés, versions rangées) ; alias seulement depuis un numéro Steam porté par un seul contexte ; arcade et PC jamais confondus ; l'interface montre toujours le nom de l'image.
**Outcome:** 1033 tests verts ; essai à blanc sur les 141 noms réels de la réserve sans erreur.

---

## TASK-022 — 2026-12-12
**What:** Archivage : un client hors ligne (le Steam Deck, presque toujours) n'est plus un échec ni attendu par l'automatique ; suppression reportée à son retour.
**Decisions:** Sûr grâce au rattrapage revérifié (jeu installé ou copie modifiée → gardée).
**Outcome:** Un client hors ligne qui n'a jamais eu de copie du jeu (jamais synchronisé) n'est pas concerné du tout.

---

## TASK-021 — 2026-12-12
**What:** Finitions des archives : échéances retirées quand les sauvegardes ont disparu, règle de nom du lanceur partout (serveur et interface via `image`), version gardée dans le dialogue, suppression d'archive par un dialogue du manager, tests de course réels.
**Decisions:** Rapprochement des noms gardé pour l'archivage (une image renommée garde le fil ; le lanceur, lui, suit le nom exact) ; le serveur seul décide (`image`), l'interface le reprend ; une image `Jeu.pc.wsquashfs` compte pour `Jeu`.
**Outcome:** 957 tests verts.

---

## TASK-020 — 2026-12-12
**What:** Archives des sauvegardes : un jeu sans image garde une seule copie sur le manager (auto 24 h ou manuel), tout le reste est effacé ; restauration quand l'image revient ; suppression d'archive.
**Decisions:** Archivage par événements (lecture de la bibliothèque, retour d'un client), sans boucle ni inotify ; effacement client définitif (agent 16) ; dossiers déclarés et Switch exclus.
**Outcome:** 940 tests verts. Lanceur agent 16 (TASK-027 du lanceur) à publier.

---

## TASK-019 — 2026-12-12
**What:** Corrections de l'audit : verrou commun sur config.json, anti-encadrement, purge quotidienne des .old, limite de connexion, envoi des sauvegardes hors boucle d'événements, ruff/mypy, CI.
**Decisions:** RLock + `update_saves_machines` plutôt qu'un verrou par fonction ; X-Frame-Options DENY (aucun encadrement voulu) ; httpx2 en dépendance de dev ; squashfs-tools 4.7.5 compilé en CI.
**Outcome:** 900 tests verts, ruff et mypy propres ; CI à valider au premier push.

---

## TASK-018 — 2026-12-11
**What:** Fiche d'un dossier de jeu : autorun.cmd enregistré tout seul à chaque modification, onglets Fichiers et Journal affichés.
**Decisions:** Plus de surcharge pour un dossier (route refusée) ; une surcharge existante est reportée dans l'autorun.cmd. Un autorun sans CMD n'est jamais écrit. Les actions en masse écrivent aussi dans le dossier.

---

## TASK-017 — 2026-12-10
**What:** Clés FPS_LIMIT, DXVK_HUD, GXVK et WAYLAND dans les formulaires et l'aide ; ENV= découpé hors guillemets, comme le lanceur.
**Outcome:** Contrat de l'agent recopié du lanceur (oublié au lot précédent).

---

## TASK-016 — 2026-12-09
**What:** Filtre Synchro dans la barre d'Images : conflit, à envoyer, à récupérer, à jour, hors ligne, non partagée, sans sauvegarde.

---

## TASK-015 — 2026-12-09
**What:** Images affiche sous la Synchro le temps écoulé depuis la dernière synchro, et sous l'État la dernière activité (en cours, ou dernière partie), avec un tri « Activité ».
**Decisions:** La dernière partie correspond à la sauvegarde la plus récente, relevée pendant le scan du manager sans parcours supplémentaire, et complétée par les copies des clients en mode Connecté.

---

## TASK-014 — 2026-12-08
**What:** L'essentiel des sauvegardes passe dans Images : colonne Synchro, bouton Synchroniser, fiche Sauveg. et tailles sur trois colonnes. Sauvegardes devient un onglet secondaire.
**Decisions:** Tailles en colonnes séparées, avec le logo du prefix dans sa colonne de taille. Images est la vue par défaut et le compteur de Sauvegardes ne compte que les conflits.

---

## TASK-013 — 2026-12-08
**What:** Public compté dans les sauvegardes ; .pc présents sur les clients ; pastille de type ; total de l'onglet Images.
**Decisions:** Public garde son nom dans les archives (jamais le profil neutre) ; les agents < 14 refusent ces archives, d'où la mise à jour de tous les clients.

---

## TASK-012 — 2026-12-08
**What:** Onglet Dossiers fusionné dans Images (.wine « travail », compression, suppression vérifiée, illustrations, pastille « à compresser »).
**Decisions:** .wine affichés seulement avec « Tous » (sur aucun client) ; actions d'images limitées aux ids de la bibliothèque ; un seul panneau ouvert à la fois.

---

## TASK-011 — 2026-12-08
**What:** Configuration d'un client hors ligne : échec en 4 s au lieu de 30, message clair (« est hors ligne », clients autonomes) et bouton Réessayer.
**Decisions:** Un client éteint est un cas normal, pas une panne : pas d'erreur rouge, détail technique replié.

---

## TASK-010 — 2026-12-08
**What:** Configuration en onglets Lanceur / OptiScaler, sur toute la largeur et en deux colonnes ; arc des logos Steam et SteamOS neutre.
**Decisions:** Arc en `var(--text)` (couleur de texte du thème), pas currentColor que la sélection teinte.

---

## TASK-009 — 2026-12-08
**What:** Colonne « Taille prefix » (prefix entier) et sauvegardes seules dans la fiche ; compteur d'images sans les dossiers de jeu ; logo SteamOS « pink orb » ; infobulles OptiScaler en français pour les clés essentielles.
**Decisions:** Périmètre des sauvegardes recopié du lanceur (CollectSaveFiles) ; les 261 aides des autres clés restent celles d'OptiScaler (anglais), marquées comme telles.
**Outcome:** EA FC 27 : 1,7 Go de prefix (dont 1,4 Go de Temp) pour ~2,7 Mo de sauvegardes.

---

## TASK-008 — 2026-12-08
**What:** Page Configuration : liste des clients sans interroger les agents (`?probe=false`).
**Outcome:** Premier chargement sans les 3 s d'attente d'un client éteint (Steam Deck).

---

## TASK-007 — 2026-12-08
**What:** FSR 4 reconnu sur RDNA 3 et RDNA 3.5 (RX 7000, 780M, 890M, 8060S…), plus seulement RX 9000.
**Decisions:** Pas de mention « à vérifier » ni « Proton récent » : vérifié par l'utilisateur.
**Outcome:** aibox (Strix Halo) : Performance AMD avec FSR 4.

---

## TASK-006 — 2026-12-08
**What:** Profil conseillé : Performance selon le fabricant du GPU principal, même sans FSR 4 ni DLSS.
**Decisions:** Seulement en détection exacte ; un agent ancien garde Standard.
**Outcome:** aibox (Radeon Strix Halo) se voit conseiller Performance AMD (FSR 3.1, fsync).

---

## TASK-005 — 2026-12-08
**What:** Profil déduit : un profil dont les réglages distinctifs sont en place passe devant à nombre d'écarts proche.
**Decisions:** Rang = (écarts − réglages distinctifs, −réglages distinctifs, ordre) ; un profil exact gagne toujours.
**Outcome:** La SteamBox (Streaming appliqué avant la détection complète) redevient « proche de Streaming ».

---

## TASK-004 — 2026-12-08
**What:** Page Configuration : profils d'usage (dont Streaming pour la SteamBox) recommandés selon le matériel, profil en place déduit, options expliquées.
**Decisions:** profil en place déduit des réglages (pas de marqueur dans le fichier) ; matériel détaillé par l'agent 13, repli prudent sinon ; SteamBox reconnue par son icône ; un profil retire les clés OptiScaler au lieu d'écrire le défaut.
**Outcome:** l'icône du client SteamBox doit être « SteamBox » pour que Streaming soit recommandé.

---

## TASK-003 — 2026-12-06
**What:** Fichiers masquants et `user.reg` cherchés dans la couche du lanceur (`saves/<jeu>/pfx` ou `game/`), plus à la racine de `saves/<jeu>`.
**Outcome:** 842 tests OK ; image du manager à reconstruire.

---
