# Refonte de l'interface : brief pour Claude Code

Les trois fichiers `maquette-*.html` sont la cible visuelle, validée sur un canevas de design.
Ce sont des **maquettes**, pas du code à copier : styles en ligne, données en dur, balises du canevas
(`<x-dc>`, `<helmet>`, `support.js`) et icônes clients chargées depuis `/_blob/...`.
Il faut **reproduire le rendu dans le code existant** (vanilla JS + CSS, `frontend/assets`), sans
nouvelle dépendance ni framework, et sans toucher au backend ni aux contrats d'API.

## Principes retenus

1. **Pas de barre latérale.** Une seule barre du haut, collante, sur toute la largeur.
2. **Des icônes plutôt que du texte**, toujours avec `title` et `aria-label`.
   Le texte reste pour les noms (jeux, machines) et les explications (profils, réglages OptiScaler).
3. **Garder les icônes et les animations existantes** (`aicons.js`, `aicons-iconify.js`, `css/aicons.css`) :
   cartouche pour la Bibliothèque, logos Steam / Tux / Steam Deck pour les clients, trait qui se dessine au survol.
   Ne pas les remplacer par les Lucide des maquettes, qui ne sont là que pour le rendu du canevas.
4. **Moins de bruit** : un état « normal » (Prêt, À jour) ne s'affiche pas sur chaque ligne ;
   seules les anomalies apparaissent.
5. Jetons inchangés (`css/tokens.css`) : Figtree, `--accent` #6d87f5, `--accent2` #9776ee, fond sombre.

## Écran par écran

### Barre du haut (`index.html` `header.top`, `js/header.js`, `css/views/header.css`)
- Gauche : logo, puis les 3 vues (`#views`) en icônes seules avec compteur
  (cartouche + 203, display + rien, save + 99).
- Droite : sélecteur de client (`#client-seg`) avec l'icône du client, une pastille d'état
  (vert en ligne, gris et icône atténuée hors ligne), le nom ; « Tous » devient une icône grille.
  Puis l'espace libre (icône disque + « 16,7 To »).
- Tout à droite, séparés par un filet : Tâches (`#btn-tasks`), Réglages, Aide en icônes.
  Le menu ⚙ actuel peut disparaître : Réglages et Aide deviennent des boutons directs.

### Bibliothèque (`js/library.js`, `css/views/library.css`)
- En-tête : client courant, titre « Bibliothèque », résumé (« 193 images et 10 dossiers de jeu · 4,79 To »),
  à droite Actualiser et Traiter en masse en icônes.
- « À traiter » : pastilles rondes compactes (icône colorée + nombre + 2 mots), explication au survol.
  Couleurs : sans autorun = `--err`, surcharge = `--warn`, dossiers à compresser = `--accent2`, sans version = `--accent`.
- Filtres en icônes (type, manette, synchro, plus) ; recherche « Jeu, commande, version… » ; bascule liste / jaquettes.
- Tableau à 4 colonnes seulement : Jeu (jaquette, nom, puis ligne 2 : version ou « ? » orange,
  horloge + dernière partie, icône manette si prise en charge, badge « à compresser » pour un dossier),
  Taille, Sauvegarde (coche verte + taille, puis synchro relative), Installé sur (icônes clients).
  En-têtes de colonnes en icônes. Les colonnes Prefix et État sortent de la liste (vont dans la fiche).
  Ligne sélectionnée : fond accent léger + filet gauche de 3 px.

### Fiche d'une image (`js/detail/*.js`, `css/views/detail*.css`)
- Panneau à droite (≈360 à 440 px). Jaquette, titre, pastilles d'état, taille et dernière partie.
- Actions : bouton principal ▶ « 60 s » (garder le choix de durée `#d-trial-pick`), puis
  Vérifier, Synchroniser, Plus en icônes.
- Onglets en icônes pleine largeur : aperçu (œil), lancement (terminal), sauvegardes, fichiers, journal.
- Aperçu : un bandeau sauvegarde (coche, taille, synchro, clients), puis les blocs Lancement et Image
  sous forme de lignes « icône + valeur » (libellé au survol).

### Réglages de lancement (`js/config.js`, `js/config-optiscaler.js`, `css/views/config.css`)
- Contenu centré (max ≈1240 px).
- Sélecteur de niveau Machine / Plateforme, et un schéma en 3 étapes
  Machine → Plateforme → Jeu qui montre l'ordre de priorité.
- Profils en cartes radio (grille auto-fit, min 240 px) ; Streaming sélectionné avec « Recommandé » et « En place » ;
  profil impossible (AMD sans carte AMD) atténué avec la raison en orange.
- Génération d'images (FSR 3) : interrupteur + avertissement court.
- Onglets Lanceur / OptiScaler ; réglages en lignes (libellé, description, clé ini en mono, liste à droite),
  pastille « modifié » quand la valeur s'écarte du modèle.
- Barre d'enregistrement collante en bas : « 1 modification », Annuler (×), Enregistrer (✓).

### Sauvegardes (`js/saves*.js`, `css/views/saves*.css`)
- En-tête + Dossiers synchronisés et Tout synchroniser en icônes.
- Bandeau d'état global vert « Tout est à jour », conflits 0, dernière synchro.
- Filtres : recherche, segments Toutes (99) / Conflits (0) / Archives, plateforme.
- Tableau : Jeu, État (icône), Taille, Présente sur (icônes clients), Synchro, actions (…).
- Panneau de détail : état par machine (icône client + pastille + coche ou ×),
  puis Synchroniser, Restaurer une copie, Ouvrir la fiche, en icônes.

## Contraintes
- Pas de tiret cadratin (—) dans les textes français : virgules, deux-points ou point médian.
- Tutoiement, comme aujourd'hui.
- Accessibilité : vrais `<button>`/`<a>`, `aria-label` sur chaque bouton icône, cibles de 44 px,
  contraste 4,5:1, respect de `prefers-reduced-motion`.
- Responsive : la barre du haut passe sur deux lignes en largeur étroite, les tableaux défilent
  horizontalement dans leur cadre.
- Procéder vue par vue (barre du haut, Bibliothèque, fiche, Réglages de lancement, Sauvegardes),
  lancer les tests existants après chaque étape et comparer visuellement à la maquette.
