# Thèmes de l'interface (TASK-048) — conception

Date : 2026-12-28 · Dépôt : wsquashfs-manager (interface seulement ; ni backend ni `config.json`).

## Intention

Choisir l'apparence de l'interface depuis les Réglages, au lieu d'écrire un `custom.css` à la main.

## Décisions de l'utilisateur

- Une **galerie de thèmes complets**, avec vignettes, plutôt qu'un réglage clair/sombre et une couleur d'accent.
- Le choix est **retenu par navigateur** : clair sur le PC et sombre sur le téléphone, par exemple.
- Plan validé : six thèmes, appliqués au clic : Nuit, Noir OLED, Clair, Nord, Rétro et Prune. Prune remplace Forêt,
  retiré après essai : pas de thème vert.

## Fonctionnement

- `css/tokens.css` : couleurs de base de Nuit, puis couleurs déduites (opacités, filets, ombres, tons) calculées
  pour `:root` et pour tout élément `[data-theme]`.
- `css/themes.css` : une règle commune calcule les nuances des autres thèmes, puis un bloc de couleurs de base par thème.
- `js/theme.js` : liste `THEMES`, galerie, attribut `data-theme` sur `<html>`, clé `wsfs-theme`. Nuit n'a ni
  attribut ni clé ; un thème inconnu ramène à Nuit.
- `index.html` : un script de tête pose l'attribut avant les styles, pour éviter un flash au chargement.
- Les vignettes portent `data-theme` : elles se dessinent avec les vraies couleurs, sans copie dans le JavaScript.

## Choix

- Appliqué au clic, sans « Enregistrer » : le réglage ne touche que ce navigateur et se juge à l'œil.
- `custom.css`, hors couche CSS, l'emporte toujours. Des couleurs posées en style par le JavaScript l'auraient
  écrasé ; une feuille par thème, chargée à la demande, aurait risqué un flash.
- Lisibilité garantie par les tests : textes 7:1, textes secondaires, accents et états 4,5:1.

## Hors périmètre

Éditeur de thème, suivi du clair/sombre du système, choix enregistré sur le manager.
