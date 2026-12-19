# In Progress

## TASK-036: Ajouter un jeu au Steam d'un client
**Priority:** P2
**Updated:** 2026-12-19 13:35

Remplacer Steam ROM Manager : « Ajouter à Steam… » (fiche, sélection, case à l'installation), avec nom et images choisis dans le manager. Demande l'agent 20 du lanceur. Client hors ligne : à son retour.

### Plan

- « Ajouter à Steam… » (fiche, sélection, case à l'installation) avec les cinq images ; retrait à la désinstallation et à la suppression, suivi au renommage (`services/steam.py`, `routes/steam.py`, `steam-dialog.js`, `install-steam.js`).
- Jeux de Steam ROM Manager reconnus, jamais modifiés sans demande. Client hors ligne ou lanceur ancien : demande gardée.
- Essai sur une copie du Steam d'aibox : ajout Steam ouvert, redémarrage, images, retrait ; le reste du fichier est identique à l'octet près.
- Collection « WSquash » (19/12) : faite par le lanceur (sa TASK-038) ; ici, contrat, README, aide et texte de la fenêtre.
- Reste : essai sur un vrai client (relance de Steam, collection visible), après publication du lanceur.

---
