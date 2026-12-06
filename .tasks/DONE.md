# Done

## TASK-003: Sauvegardes : couches pfx/ et game/ du lanceur (préfixe séparé du jeu)
**Priority:** P1 | **Tags:** sauvegardes, lanceur
**Updated:** 2026-12-06 13:31

Suit TASK-003 de wsquashfs-launcher (06/12) : `saves/<jeu>` devient `pfx/` (prefix, ou couche haute d'une image qui en contient un) et `game/` (couche haute d'une image qui ne contient que le jeu). Le manager cherchait les fichiers masquants et posait `user.reg` directement dans `saves/<jeu>`.

### Plan

Fait (06/12) : `scan.saves_layer` (game/ si présent, sinon pfx/), utilisé par update.py (fichiers masquants, mise de côté) et operations.py (fichiers masquants, user.reg) ; tests adaptés (842 OK), README. Image du manager à reconstruire par l'utilisateur.

---
