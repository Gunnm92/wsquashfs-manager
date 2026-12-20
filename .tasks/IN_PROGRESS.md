# In Progress

## TASK-040: Récupérer la partie de Professor Layton perdue sur SteamBox
**Priority:** P1 | **Tags:** sauvegardes
**Updated:** 2026-12-20 23:27

La partie de SteamBox a été effacée le 20/12/2026 à 22:40 par la poussée du manager. Les fichiers se trouvaient sous `saves/professorlaytonandthenewworldofsteam/pfx/drive_c/users/steamuser/AppData/LocalLow/LEVEL5 Inc_/Professor Layton and the New World of Steam/Remote/Users/76561197960287777/`.

Déjà vérifié, rien trouvé :
- `/backup/<jeu>/` et `/backup/.archives` du manager ;
- `~/.local/share/wsquashfs/backups` sur SteamBox.

Reste à chercher :
- instantanés btrfs ou sauvegardes Unraid du volume de SteamBox ;
- `Users/ffffffcca95adee7/` (seul `UserSettings0.sav` reste) ;
- éventuelle copie ailleurs (Steam Cloud non : émulateur Goldberg).

Ne rien pousser vers SteamBox pour ce jeu avant d'avoir conclu. Si rien n'est récupérable, le dire à l'utilisateur.

### Plan

Recherches faites (lecture seule, 21/12) :
- SteamBox : il ne reste que `UserSettings0.sav` (profils steamuser et arcade), plus des fichiers de config et de cache ; plus de dossier `Remote/Users/76561197960287777`.
- Manager : la copie de SteamBox gardée en conflit fait 4 061 o, sans la partie ; les versions du 11/12 sont sorties de l'historique (avant le correctif de TASK-039).
- Rien dans la corbeille, les sauvegardes du lanceur, GSE Saves (appid 3384600) ni la couche `game/`.
- Hôte Unraid (via Krusader, /mnt → /storage) : pas de dossier de sauvegarde appdata, pas de `.snapshots` ; `appdata/steambox` n'existe que sur le cache (absent de user0 = aucune copie sur l'array).
- Conclusion : partie non récupérable depuis ici, sauf sauvegarde hors de ce serveur (ou cloud Steam du jeu, à vérifier par l'utilisateur). Rien poussé vers SteamBox.

---
