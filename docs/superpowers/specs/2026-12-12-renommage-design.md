# Renommer une image ou un dossier de jeu (TASK-002) — conception

Date : 2026-12-12 · Dépôts : wsquashfs-manager (onglet Images, réserve) et wsquashfs-launcher (agent 18).

## Intention

Corriger le nom d'un jeu depuis l'onglet Images (erreur de nommage comme « F1 22 Champions Edition »
→ « F1 22 »), pour une image `.wsquashfs` comme pour un dossier `.pc`, **sans rien perdre** :
sauvegardes, prefix, surcharge, copie du manager, archive, état de synchro, et avec le bon nom
affiché aussi sur les clients (EmulationStation de la SteamBox lit le nom du fichier).

## Décisions de l'utilisateur

- Les clients renomment eux-mêmes leur copie installée : **nouvelle route de l'agent (agent 18)**,
  donc une nouvelle publication du lanceur (option A).
- Seuls les clients où le jeu est installé sont touchés ; la plupart des jeux ne sont ni sur aibox
  ni sur le Steam Deck.
- Un vrai changement de nom **sans numéro Steam** (la clé technique change) est géré : le contexte
  est **déplacé** vers la nouvelle clé, sur le manager et sur chaque client concerné.
- Images et dossiers `.pc` sont concernés.

## Les trois cas (selon la règle de nommage, docs/superpowers/specs/2026-12-12-regle-de-nommage-design.md)

| Cas | Exemple | Clé | Contexte |
|---|---|---|---|
| Retouche de forme | `F1 22` → `F1® 22 (2022)` | inchangée | rien à déplacer |
| Vrai changement, numéro Steam connu | `Split Fiction` → `Split Fiction Deluxe` (appid) | change | retrouvé par le numéro (`ContextKey`, regroupement du manager) : rien à déplacer |
| Vrai changement, sans numéro Steam | `F1 22 Champions Edition` → `F1 22` | `f122championsedition` → `f122` | **à déplacer** |

Le « contexte » d'un jeu (clé `K`) :
- **Manager** : réserve `reserve_dir(K)` (copie courante, versions datées, `meta.json`), archive
  `.archives/K/`, échéance d'archivage (archive_watch), désinstallations en attente
  (`uninstall_pending.json`, par nom), état de synchro de la réserve par client.
- **Client (lanceur)** : `saves/K/` (couches pfx/ et game/), identité `saves/.games/K.json`,
  états `saves/.sync/<pair>/K.json`, sauvegardes locales `K-AAAAMMJJ-HHMMSS.tar.zst`,
  verrou `locks/<nom>.lock` (par nom de jeu).

## Approches

1. **Renommage coordonné manager + agent (retenue)** : le manager renomme ses fichiers et déplace son
   contexte, puis demande à chaque client concerné de renommer sa copie installée et, si la clé
   change sans numéro Steam, de déplacer son contexte. Client hors ligne : à son retour.
2. Manager seul (les clients gardent l'ancien nom jusqu'à réinstallation) : écartée par l'utilisateur.
3. Réinstallation automatique sous le nouveau nom : renvoie des Go par client ; écartée.
4. Refuser les vrais changements de nom sans numéro Steam : écartée par l'utilisateur.

## Conception

### Interface (manager)
- « Renommer… » dans le menu ⋯ de la fiche (image `.wsquashfs` ou dossier `.pc`), mode Connecté
  pour la partie clients (en mode autonome : seuls les fichiers du manager, avec une note).
- Fenêtre : champ du nouveau nom, puis **aperçu** (`POST /api/image/rename/preview`) avant validation :
  fichiers renommés (ancien → nouveau), cas (forme / numéro Steam / déplacement du contexte, avec
  l'ancienne et la nouvelle clé), clients où le jeu est installé, clients hors ligne (« à son
  retour »), agents trop anciens (« mettre à jour le lanceur »), ou la raison d'un refus.

### Refus (rien n'est touché)
- Nom invalide pour la règle `.wsquashfs` / `.pc` (`valid_name`), ou identique.
- Fichier ou dossier cible déjà présent.
- Nouvelle clé déjà utilisée par **un autre jeu** (autre image de la bibliothèque, réserve ou
  archive existante) : pas de fusion de contextes.
- Jeu en cours (manager ou client joignable), tâche en attente ou en cours sur l'image, `.old` à
  valider (reconstruction inachevée), conflit de sauvegardes à départager.

### Tâche « rename » (file de tâches, voies : image, disque, tous les clients)
1. Revérifie les refus.
2. Renomme sur le manager : l'image ou le dossier `.pc`, puis ses voisins au nom exact
   (`.old`, `.sb-old`, `.autorun`, `.keys`) ; un voisin rapproché (pas au nom exact) est renommé
   seulement si aucune autre image du dossier ne le retient (même règle que la suppression).
3. Si la clé change sans numéro Steam : déplace la réserve, l'archive, l'échéance d'archivage ;
   met à jour `meta.json` (nom affiché). Les désinstallations en attente et les noms gardés par nom
   de jeu passent au nouveau nom.
4. Relit la bibliothèque.
5. Clients où le jeu est installé : `POST /v1/games/rename {from, to}` (agent ≥ 18). Client
   injoignable : renommage **en attente**, rejoué à son retour **avant** la synchro et les
   rattrapages d'archives (comme les désinstallations reportées). Agent < 18 : note dans le bilan,
   pas un échec (la copie garde l'ancien nom ; son contexte reste trouvé tant que la clé ne change
   pas).
6. Bilan : fichiers renommés, contexte déplacé ou non, résultat par client.

### Route de l'agent 18 : `POST /v1/games/rename {from, to}`
- Renomme la copie installée (`<from>.wsquashfs` ou `<from>.pc` du dossier des jeux) en `<to>…`.
- Si `NameKey(to) != NameKey(from)` et que le jeu n'a pas de numéro Steam (identité) : déplace
  `saves/K/`, l'identité (nom mis à jour), les états `.sync/*/K.json`, les sauvegardes locales
  `K-*.tar.*` et le verrou. Avec numéro Steam : met seulement à jour le nom dans l'identité.
- Refus : jeu en cours (409), cible existante (409), nom invalide (400). Pas installé : réussite
  sans effet (le contexte est quand même déplacé s'il existe, pour un jeu installé ailleurs que
  dans le dossier des jeux).
- Contrat : `contract/agent-api.yaml` (copie identique côté manager), version annoncée `18`.

## Précisions après relecture (choix du concepteur, à vérifier)

1. **Qui décide du déplacement** : le manager envoie `{from, to, from_key, to_key}` ; l'agent retrouve
   sa propre clé par `ContextKey(from)` (identités locales). Identité locale avec numéro Steam : il ne
   met à jour que le nom. Sinon il déplace sa clé locale vers `NameKey(to)`. En désaccord avec le
   manager, c'est **l'identité du client qui décide** pour son propre contexte (jamais de déplacement
   sur la foi d'un numéro que le client n'a pas).
2. **Ancien nom gardé en alias** dans `meta.json` (`aliases`, mécanisme existant) : un client en
   retard (hors ligne, agent < 18) qui envoie encore sous l'ancien nom retombe sur le contexte
   déplacé, sans réserve fantôme. Les alias existants sont conservés tels quels.
3. **Collision chez un client** (la nouvelle clé y désigne déjà un autre jeu) : l'agent refuse (409,
   « contexte déjà présent ») ; le manager ne revient pas en arrière, signale ce client en échec
   dans le bilan ; sa copie garde l'ancien nom et reste synchronisée grâce à l'alias.
4. **Clients concernés** : `install.status` (comme la suppression) ; une image compte par
   `games`, un dossier `.pc` par `folders` (agent 14). Un client hors ligne reçoit le renommage à
   son retour ; s'il n'a pas le jeu, « pas installé » ne fait rien (le contexte est quand même
   déplacé s'il existe).
5. **Agent < 18** : le renommage reste permis ; note « mettre à jour le lanceur » ; l'alias garde
   la synchro. Le manager accepte les deux versions d'agent.
6. **Verrous** : l'agent prend le verrou de l'ancien et du nouveau nom pendant l'opération. Un
   rejeu qui tombe sur un jeu en cours (409) reste en attente, consigné au journal.
7. **Attente par client, dans l'ordre** : A→B puis B→C sont rejoués dans l'ordre ; une
   désinstallation en attente sous l'ancien nom passe au nouveau nom.
8. Le contenu de `.autorun` / `.keys` n'est pas réécrit (seul le fichier est renommé).
9. **Ordre de livraison** : lanceur (agent 18, contrat) publié d'abord ; contrat recopié à
   l'identique dans le manager (test existant), qui gère les deux versions.

## Non-objectifs
- Dossiers `.wine`, noms `dossier:` et `switch:`, images Batocera `.squashfs`.
- Renommer plusieurs images à la fois.
- Fusionner deux contextes.

## Anti-objectifs
- Perdre une sauvegarde : en cas de doute, refus et rien n'est touché.
- Interroger ou attendre les clients qui n'ont pas le jeu ; traiter un client hors ligne en échec.
- Afficher la clé technique comme nom (elle n'apparaît que dans l'aperçu, pour expliquer le cas).

## Laissé au constructeur
- Ordre exact des déplacements et reprise après coupure (chaque étape idempotente).
- Où ranger les renommages en attente (à côté de `uninstall_pending.json`).
- Libellés de la fenêtre et du bilan.
