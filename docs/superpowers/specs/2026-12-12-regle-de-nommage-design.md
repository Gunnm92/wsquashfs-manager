# Règle de nommage : renommer une image sans perdre son contexte

Date : 2026-12-12 · Dépôts : wsquashfs-manager et wsquashfs-launcher (contrat commun).

## Intention

La philosophie du lanceur est la simplicité : l'utilisateur doit pouvoir **retoucher le nom** d'une
image `.wsquashfs` ou d'un dossier `.pc` (majuscules/minuscules, tiret ajouté ou retiré, espaces,
accents, ponctuation, mention entre parenthèses ou crochets) **sans perdre son contexte** :
sauvegardes, prefix, surcharge, copie du manager, archive, état de synchro. Aujourd'hui, le nom exact
du fichier est la clé partout : `Split Fiction` → `split-fiction` repart de zéro sur les clients.

Le Steam Deck n'est presque jamais connecté : la solution ne doit pas reposer sur un renommage
coordonné entre machines.

## Objectifs

- Une retouche de forme du nom garde tout le contexte, sur chaque client et sur le manager.
- Un vrai changement de nom (mots ajoutés) garde le contexte quand le jeu a un numéro Steam.
- Les dossiers techniques n'ont plus d'espaces, d'accents ni de caractères spéciaux.
- Aucune coordination entre machines : chacune applique la même règle de son côté.

## Non-objectifs

- Une action « Renommer… » dans le manager (TASK-002) : traitée à part, si elle reste utile.
- Les noms de synchro `dossier:<nom>` et `switch:<TitleID>` : inchangés.
- Les images Batocera (`.squashfs`, arcade) : hors du lanceur, non concernées.

## Anti-objectifs (échec même si « ça marche »)

- Afficher le nom technique à l'utilisateur : le manager et les clients affichent **toujours le nom
  de l'image**.
- Casser la compatibilité Batocera : le nom du jeu se lit toujours depuis le fichier (règle
  `.wsquashfs` / `.pc` de `names.yaml`, `GameNameOf`, `game_name`), et les copies vers
  `saves/<système>/<jeu>/` de la ludothèque gardent le nom exact.
- Rattacher deux jeux différents par erreur (faux positif) : en cas de doute, rien n'est rattaché et
  le manager le signale.
- Perdre des sauvegardes pendant le passage aux nouveaux dossiers.

## Décisions

### 1. Numéro du jeu (identifiant)

- Numéro Steam lu dans les fichiers du jeu : `steam_appid.txt`, `steam_settings/steam_appid.txt`,
  et la ligne `AppId=` de `steam_api.ini` ou `steam_emu.ini` (casse des noms de fichiers ignorée).
  Les numéros bouche-trou (480) sont écartés, comme aujourd'hui (`steamid.go`).
- Le lanceur le lit au lancement (comme pour Proton aujourd'hui). Le manager le lit à l'analyse de
  l'image (liste des fichiers, lecture d'un fichier par unsquashfs) ou du dossier `.pc`, et le garde
  en cache avec l'analyse.
- Il est **noté dans le contexte** : un fichier d'identité dans le dossier de sauvegardes du client,
  `meta.json` de la réserve, `archive.json` de l'archive. Il n'est jamais le nom d'un dossier.

### 2. Nom technique (forme simplifiée)

Calculé depuis le nom du jeu (déjà sans `.wsquashfs` / `.pc`) :

1. retirer les passages entre parenthèses et entre crochets ;
2. minuscules, caractère par caractère (Python `str.lower`, Go `unicode.ToLower` : `ß` reste `ß`,
   pas de casefold) ;
3. décomposer (NFKD : Python `unicodedata`, Go `golang.org/x/text/unicode/norm`, déjà dépendance
   indirecte du lanceur) et retirer les signes de catégorie `Mn` (`é` → `e`, ligatures et pleine
   chasse ramenées à leurs lettres) ;
4. ne garder que les caractères de catégorie `L*` (lettres, toutes écritures : un titre japonais ne
   devient pas vide) ou `Nd` (chiffres) — définition identique des deux côtés ;
5. résultat vide (ex. `(2025)`, `!!!`) : `jeu` suivi des 8 premiers caractères hexadécimaux du
   SHA-256 du nom du jeu en UTF-8 — jamais de caractère spécial dans un nom de dossier.

**Idempotence** : le nom technique d'un nom technique est lui-même (l'agent et le manager se
renvoient ces noms) ; d'où aucun séparateur : seulement des lettres minuscules et des chiffres.

*Choix du constructeur (relecture)* : minuscules simples plutôt que casefold, catégories Unicode
explicites, repli haché : c'est ce qui se code à l'identique en Go et en Python. Les cas du contrat
couvrent accents, `ß`, ligature, pleine chasse, japonais, parenthèses, repli.

Exemples : `Split Fiction`, `split-fiction`, `SPLIT_FICTION`, `Split Fiction (2025)` →
`splitfiction` ; `Pokémon Écarlate [PAL]` → `pokemonecarlate`.

**Système** : un jeu dont l'image (ou le dossier `.pc`) est dans un autre système que `win` a un
nom technique préfixé par le nom technique de ce système, accolé : `segaallsbladestrangers`,
`win` sans préfixe (`bladestrangers`). Raison : l'essai sur la bibliothèque (2026-12-12) a montré des versions arcade et
PC d'un même jeu (Blade Strangers, Darius Burst, Cotton Rock'n'Roll, Nosferatu Lilinor) qui se
seraient fusionnées. Temporaire (ces systèmes passent en `.squashfs`, hors du lanceur) : rien de
plus qu'un préfixe ; déplacer une image d'un système à l'autre la sépare de son contexte, sauf
numéro Steam. Le système vient du chemin `roms/<système>/` ; un nom reçu sans image (synchro) garde
le nom technique que lui donne la machine qui l'a créé.

La règle et ses cas entrent dans `contract/cases/names.yaml`, testée par les deux suites.

### 3. Dossiers

- Le dossier du contexte porte **le nom technique** : `saves/splitfiction/` sur un client,
  `<réserve>/splitfiction/` et `<réserve>/.archives/splitfiction/` sur le manager. Il en va de même
  pour tout ce qui est rangé par jeu : `.images`, `.work`, copies de secours, état de synchro,
  stash du mode copy.
- Le fichier d'identité du contexte garde **le nom d'affichage** (nom de la dernière image vue) et
  le numéro Steam s'il est connu.

### 4. Rattachement d'un jeu à son contexte

Pour un jeu donné (image lancée, liste de la bibliothèque, nom reçu d'un client) :

1. **numéro Steam** connu et porté par **un seul** contexte → ce contexte ;
2. sinon le contexte du **nom technique**, si son numéro est inconnu ou le même ;
3. sinon un nouveau contexte : au nom technique, ou à `<nom technique><numéro>` si le contexte du
   nom technique porte **un autre numéro** (deux jeux différents au même nom simplifié : pas de
   faux positif ; le manager le signale).

Plusieurs contextes portent le même numéro → on passe à l'étape 2.
*Choix du constructeur (relecture)* : le cas « même nom simplifié, numéros différents » sépare les
deux jeux plutôt que de les rattacher.
Conséquence acceptée : deux éditions d'un même jeu au même numéro, sans contexte à leur nom
technique, se rattachent au contexte existant de ce numéro.

### 5. Passage des anciens dossiers (migration)

- Chaque machine migre **seule**, la première fois qu'elle rencontre un dossier à l'ancien nom
  exact : renommage vers le nom technique, avec le fichier d'identité. Le Deck le fait à son
  prochain lancement, sans attendre le manager.
- Si le dossier technique existe déjà (deux anciens noms qui se simplifient pareil, ex.
  `Split Fiction/` et `split-fiction/`) : **rien n'est fusionné ni supprimé**, le plus récent est
  utilisé, l'autre reste en place et le manager le signale. « Le plus récent » : la date du fichier
  de sauvegarde le plus récent (`newest`, déjà calculé par la synchro).
- Manager : un doublon **sans copie courante** (seulement des versions datées, restes d'un ancien
  nom : `RIDE 6` à côté de `Ride 6`, `STAR WARS Galactic Racer` à côté de
  `STAR WARS - Galactic Racer` dans la réserve réelle) voit ses versions rangées parmi les versions
  précédentes du dossier gardé, puis son dossier vide retiré : rien n'est effacé au passage, rien ne
  traîne. Elles comptent ensuite dans les 3 versions gardées et partiront au fil des envois, comme
  toute ancienne version.
- Sur un client, la migration d'un jeu se fait sous le verrou du jeu (celui que prennent déjà le
  lancement et la synchro) : deux lanceurs ne migrent pas le même dossier en même temps.
- Le manager migre sa réserve, ses archives, `archive-watch.json` et les états par client de la même
  façon, **automatiquement au démarrage** (décision de l'utilisateur : rien n'est effacé), et
  inscrit la liste des renommages (ancien nom → nom technique) et des doublons laissés en place
  dans le journal des tâches. Sur les clients aussi, sans aperçu : le Deck migre seul, hors ligne.

### 6. Surcharge et voisins de l'image

`<jeu>.wsquashfs.autorun` (surcharge) et les autres voisins (`.keys`…) sont cherchés au nom exact,
puis à un voisin du même dossier dont le nom technique est le même : renommer l'image seule ne
perd pas sa surcharge. Plusieurs voisins conviennent (ex. `Jeu.wsquashfs.autorun` et
`Jeu (USA).wsquashfs.autorun` pour une image `jeu.wsquashfs`) → aucun n'est pris et le manager le
signale (une mauvaise surcharge lancerait le jeu avec les réglages d'un autre).

### 7. Agent et synchro

- Agent 17 : la liste des sauvegardes donne pour chaque jeu son **nom d'affichage**, son **nom
  technique** et son **numéro Steam** s'il est connu ; les routes acceptent un nom d'affichage ou un
  nom technique et le résolvent par la règle du §4.
- Le manager regroupe les copies des clients par numéro, puis par nom technique. Un client plus
  ancien (< 17) : le manager calcule le nom technique depuis le nom qu'il donne pour regrouper, et
  **lui renvoie toujours le nom que ce client a donné** dans ses appels (restauration, envoi,
  suppression) : c'est le nom de son dossier.
- Le nom affiché dans le manager est celui de l'image de la bibliothèque ; à défaut, le nom
  d'affichage le plus récent connu.

### 8. Ce qui remplace l'existant

Le rapprochement actuel (`_loose_name` du manager, index `loose` du lanceur) est remplacé par le nom
technique pour tout ce qui rattache un contexte (synchro, archivage, restauration, `has_image`). Le
rangement par plateforme dans l'onglet Sauvegardes peut garder son propre rapprochement.

## Approches considérées

- **A. Renommer les dossiers quand le nom change** (clé = nom exact) : chaque machine renomme à son
  rythme ; avec un Deck presque toujours hors ligne, les noms divergent et il faut réconcilier à
  chaque synchro. Écartée.
- **B. Comparer par forme simplifiée, dossiers à leur nom de création** : pas de renommage, mais une
  recherche par comparaison à chaque accès et des dossiers aux noms hétérogènes. Remplacée par C.
- **C. Dossier au nom technique, numéro Steam en premier recours** (retenue) : un nom simplifié
  déterministe tombe toujours sur le même dossier ; le numéro rattrape les vrais renommages. Le
  numéro n'est pas le nom du dossier : il n'est souvent connu qu'au premier lancement (le dossier
  devrait déménager) et des éditions peuvent le partager.
- **D. Identifiant inscrit dans l'image** : survit à tout renommage, mais impose de reconstruire les
  images existantes. Écartée.

## Laissé au constructeur

- Nom et format du fichier d'identité côté client (ex. `saves/<technique>/.wsq-game.json`).
- Mise en cache du numéro Steam côté manager, invalidée comme l'analyse de l'image (date et taille
  du fichier).
- Détail de la version du contrat et compatibilité des agents < 17.
- Messages et emplacement du signalement d'un doublon dans le manager.
