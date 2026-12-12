# Supprimer une image (TASK-001) — conception courte

## Pourquoi
Retirer pour de bon une image de la bibliothèque (erreur de nommage comme F1 22, jeu dont on ne veut plus) depuis l'onglet Images, sans laisser de restes ni perdre de sauvegardes.

## Décisions de l'utilisateur
- Sauvegardes : **archivées tout de suite** (choix A), restaurables si l'image revient ; une archive se supprime ensuite à la main (section Archives).
- Les clients : **n'interroger et ne toucher que les clients concernés**, ceux où le jeu est installé. La plupart des jeux ne sont ni sur aibox ni sur le Steam Deck.
- Le renommage (images et dossiers `.pc`) reste TASK-002.

## Approches
1. **Une tâche « Supprimer l'image » qui enchaîne les briques existantes** (retenue) : suppression des fichiers, désinstallation ciblée, archivage immédiat.
2. Supprimer seulement les fichiers et laisser l'archivage automatique (24 h) faire le reste : contraire au choix A, et les copies installées restent chez les clients. Écartée.
3. Trois actions séparées laissées à l'utilisateur (supprimer, désinstaller, archiver) : restes oubliés, archivage refusé tant qu'une copie est installée. Écartée.

## Conception
1. **Vérification avant tout** (rien n'est supprimé si elle échoue) : refus avec la raison s'il y a un conflit de sauvegardes ou qu'un client joignable a une sauvegarde plus récente que le manager (« synchronise d'abord »). Mêmes règles que `archive_refusal`, hors « image présente » et « installé ».
2. **Fenêtre de confirmation**, depuis le menu … d'une image et la barre de sélection (plusieurs images) : fichiers supprimés définitivement et leur taille, clients où le jeu est installé, clients hors ligne (« à leur retour »), sauvegardes archivées.
3. **Tâche dans la file** :
   - supprime l'image et ses voisins : `.old`, `.sb-old`, `<jeu>.wsquashfs.autorun`, `.keys` ;
   - désinstalle le jeu **seulement des clients où il est installé** (état d'installation déjà connu de l'onglet Images, `install.status`), sans interroger les autres ;
   - client hors ligne : désinstallation **reportée à son retour** (jamais un échec), rien d'autre ; à son retour, « pas installé » ne fait rien ;
   - archive aussitôt les sauvegardes (`archive` existant). Si l'archivage ne peut pas encore se faire (copie encore installée sur un client hors ligne), l'archivage automatique existant prend le relais.
4. Bilan de la tâche : ce qui a été supprimé, désinstallé, reporté, archivé.

## Hors périmètre
- Les dossiers `.pc` (ils ont déjà leur suppression) et les dossiers de travail `.wine`.
- Pas de corbeille : la suppression des fichiers est définitive, la fenêtre le dit.

## Laissé au constructeur
- Où ranger la liste des désinstallations reportées (à côté de l'état d'archivage, lu au retour d'un client comme les effacements reportés de TASK-022).
- Libellés exacts, ordre des colonnes de la fenêtre.
