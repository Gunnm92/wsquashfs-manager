# Archives des sauvegardes — conception

## Intention

Un jeu terminé, dont l'image est supprimée de la ludothèque (ex. Split Fiction), garde ses
sauvegardes de partie à l'abri pour le jour où on le reprend, sans occuper de place sur les clients
ni dans la réserve, et sans que l'espace grossisse indéfiniment. Tout se gère depuis le manager :
l'utilisateur n'ouvre pas les dossiers techniques.

## Ce qui est décidé (avec l'utilisateur)

- **Archiver** un jeu : le manager garde **une seule copie** de ses sauvegardes (la version
  courante de la réserve) et efface tout le reste : copies des clients **sans archive de sécurité
  côté client**, version courante, 3 versions datées et versions de conflit de la réserve.
- **Automatique** : un jeu est archivé quand son image a disparu du manager **depuis 24 h**.
- **Manuel** : action « Archiver » dans l'onglet Sauvegardes, sans attendre les 24 h.
- **Restaurer** : automatique quand l'image du jeu revient dans la ludothèque.
- **Supprimer une archive** : depuis le manager, après confirmation (irréversible).
- **Lanceur** : nouvelle suppression définitive (agent 16), sans archive de sécurité, qui efface
  aussi les archives d'effacement déjà présentes pour ce jeu. Publication du lanceur : demander
  avant (elle est proposée à tous les clients).

## Non-buts

- Pas d'archivage d'un jeu dont l'image est présente (la restauration automatique l'annulerait).
- Une seule archive par jeu ; pas de restauration manuelle.
- Pas de nettoyage général des versions datées des jeux actifs (hors sujet ici).

## Approches considérées

1. **Copie figée dans le dossier du jeu, réserve conservée** — refusée : clients et versions datées
   doivent être effacés.
2. **Dossier d'archives à part, réserve du jeu vidée** — retenue.
3. **Protection des versions datées contre la rotation** — refusée : rien n'est effacé, l'espace
   grossit, aucun état « archivé ».

## Conception

**Stockage** (choix de Claude) : `<réserve>/.archives/<jeu>/archive.tar.gz` + `archive.json`
(date d'archivage, taille, empreinte, empreinte de contenu, profil, dossier déclaré `dir`, source,
`pending` : clients où la suppression reste à faire). Le point initial évite toute collision avec
un nom de jeu (`valid_game` refuse un « . » initial) et `reserve_games` l'ignore. Écritures par
`durable.py`.

**Jeux candidats** : jeux ayant une version courante dans la réserve et aucune image du même nom
dans la ludothèque (`.wsquashfs`, `.squashfs`, dossier `.pc`, nom exact ou rapproché comme
`saves_status.system_of`).

**Conditions d'archivage** (automatique et manuel) :
- aucune image du jeu dans la ludothèque ;
- automatique seulement : absence constatée depuis au moins 24 h (`state_dir/archive-watch.json` :
  jeu → première absence constatée ; l'entrée disparaît si l'image revient). Le contrôle n'a lieu
  que si tous les dossiers roms sont lisibles, sinon il est sauté (partage démonté) ;
- le jeu n'est installé sur aucun client joignable (`install.status` : images et dossiers `.pc`),
  et tous les clients associés sont joignables pour l'automatique (choix de Claude : un client
  éteint pourrait l'avoir installé ; le contrôle sera refait plus tard) ;
- pas de version de conflit non départagée.

Le manuel affiche la raison d'un refus.

**Archiver** — tâche « saves », op `archive` (une par passage automatique, une par demande
manuelle) :
1. copie de `current.tar.gz` (+ meta) vers `.archives/<jeu>/`, `fsync` ;
2. suppression sur chaque client associé : suppression définitive (agent ≥ 16), sinon suppression
   normale (le client garde son archive de sécurité jusqu'à sa mise à jour) ;
3. suppression du dossier du jeu dans la réserve.

**Client éteint** : il entre dans `pending` ; la boucle de synchro automatique relance la
suppression quand il revient. Un envoi (`PUT /v1/saves/tar`) d'un client pour un jeu archivé est
ignoré sans erreur (réponse « à jour ») et le jeu est absent de `GET /v1/saves/list` : un client ne
relance pas le suivi d'un jeu archivé.

**Déclenchement par événements** (décidé avec l'utilisateur : pas de contrôle périodique) :
- relecture de la ludothèque (`library_index`) : une image absente → échéance « maintenant + 24 h »
  notée dans `archive-watch.json` et un minuteur armé ; une image revenue → minuteur annulé
  (et restauration si le jeu est archivé) ;
- échéance du minuteur : conditions revérifiées, puis archivage ;
- démarrage du manager : minuteurs recréés depuis `archive-watch.json`, échéances passées traitées
  tout de suite ;
- retour d'un client (réponse à `/v1/info` lors des appels que la synchro fait déjà) : reprise d'un
  archivage reporté faute de client joignable, et des suppressions en attente (`pending`).
Limite assumée : une image supprimée hors du manager n'est vue qu'à la relecture suivante de la
ludothèque (au plus tard à l'ouverture de l'interface). Mode connecté seulement.

**Restauration automatique** : à la relecture de la ludothèque, pour un jeu archivé dont l'image est
revenue : l'archive redevient `current.tar.gz` de la réserve (meta
reconstitué depuis `archive.json`, aucun état client), puis `.archives/<jeu>/` est supprimé. La
synchro normale l'envoie ensuite aux clients où le jeu est installé ; un client qui a déjà une
nouvelle sauvegarde passe par la règle de conflit existante (rien n'est écrasé).

**Interface** (onglet Sauvegardes) :
- action « Archiver » sur les jeux sans image (sélection multiple), confirmation qui liste ce qui
  sera effacé ;
- section « Archives » : jeu, date, taille, origine (automatique ou manuelle), clients où la
  suppression reste à faire, bouton « Supprimer l'archive » (confirmation : définitif).

**Lanceur (dépôt wsquashfs-launcher)** : `DELETE /v1/saves?game=…&discard=1` (agent 16) : pas
d'archive de sécurité, et suppression des archives d'effacement existantes de ce jeu
(`backupDir()`, `<jeu>-AAAAMMJJ-HHMMSS[.-n].tar.{zst,gz}`). Contrat `agent-api.yaml` mis à jour dans
le lanceur, puis recopié dans le manager (`make contract`).

## Laissé au constructeur

Les messages, la place exacte des boutons, le format du résultat de tâche.
