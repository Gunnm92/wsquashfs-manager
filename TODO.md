## À faire

- [ ] Renommer une image (onglet Images). À décider : le nom du jeu est la clé des sauvegardes (saves/<jeu>)
  et le nom de la copie installée sur les clients ; l'agent des clients ne sait pas renommer.
- [ ] Supprimer une image (onglet Images). À décider : fichiers voisins (.old, .sb-old, .autorun, .keys),
  sauvegardes, copies installées sur les clients ; suppression définitive (pas de corbeille sur le partage).

## Fait (26/11)

- [x] Manettes : vraie forme de la manette (DualSense iconoir, manette Xbox fluent) au lieu des logos.
- [x] Dossiers : plus de lien « Illustration… » sous le nom (la vignette ouvre toujours la galerie), comme Images.
- [x] Images : colonne « Clients » avec seulement les logos des clients où l'image est installée.
- [x] Fiche d'une image, menu « … » : « Illustration » retiré (badge de la jaquette), « Installer sur… » ajouté.
- [x] Colonnes alignées de la même façon dans Images et Dossiers : icônes seules au centre (Manette, Clients),
  nombres à droite, texte et pastilles à gauche ; le Prefix garde la place du logo quand il n'y en a pas.
- [x] Dossiers : le Prefix n'emprunte plus les icônes du Contenu (`>_`) : logo Windows pour un prefix intégré,
  atome pour Proton, rien pour un jeu seul (.pc).
- [x] Icônes revues depuis tools/icons/iconify : logos Windows (bleu), Tux (couleur), Steam (bleu clair) ;
  Proton = atome (les fichiers « proton » du dossier sont le logo de Proton AG, l'éditeur de Proton Mail, pas
  celui de Valve) ; sauvegardes, configuration et tâches au trait.
- [x] Onglet Images : cartouche de jeu (s'enfonce au survol).
