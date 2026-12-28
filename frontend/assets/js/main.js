// main.js — Démarrage : initialisation des modules dans l'ordre d'origine, puis premier affichage.
import { init as initCore } from "./core.js";
import { hydrateAicons } from "./aicons.js";
import { init as initArt } from "./art.js";
import { init as initApi } from "./api.js";
import { init as initMenu } from "./menu.js";
import { init as initLibrary } from "./library.js";
import { init as initDetailDetail } from "./detail/detail.js";
import { init as initDetailAutorun } from "./detail/autorun.js";
import { init as initDetailVersion } from "./detail/version.js";
import { init as initDetailKb } from "./detail/kb.js";
import { init as initDetailFiles } from "./detail/files.js";
import { init as initDetailGame } from "./detail/game-info.js";
import { init as initTasks } from "./tasks.js";
import { init as initMode } from "./mode.js";
import { init as initSavesMachines } from "./saves-machines.js";
import { init as initActivity } from "./activity.js";
import { init as initSaves } from "./saves.js";
import { init as initSavesOps } from "./saves-ops.js";
import { init as initDoctor } from "./doctor.js";
import { init as initSettings } from "./settings.js";
import { init as initSettingsDirs } from "./settings-dirs.js";
import { init as initTheme } from "./theme.js";
import { init as initMass } from "./mass.js";
import { init as initActions } from "./actions.js";
import { init as initHeader } from "./header.js";
import { init as initPack, loadFolders } from "./pack.js";
import { init as initSelbar } from "./selbar.js";
import { init as initWhen } from "./when.js";
import { init as initInstallDialog } from "./install-dialog.js";
import { init as initConfig } from "./config.js";
import { init as initImageDelete } from "./image-delete.js";
import { init as initImageRename } from "./image-rename.js";

import { api } from "./api.js";
import { $, state, storage } from "./core.js";
import { buildForm } from "./detail/autorun.js";
import { showView } from "./header.js";
import { init as initInstall, loadInstall } from "./install.js";
import { loadLibrary, renderFilters } from "./library.js";
import { applyMode, connected } from "./mode.js";
import { loadSaves, paintSavesView } from "./saves.js";
import { refreshTasks } from "./tasks.js";
import { fillWhen } from "./when.js";

initCore();
hydrateAicons();
initArt();
initApi();
initMenu();
initLibrary();
initDetailDetail();
initDetailAutorun();
initDetailVersion();
initDetailKb();
initDetailFiles();
initDetailGame();
initTasks();
initMode();
initSavesMachines();
initActivity();
initSaves();
initSavesOps();
initDoctor();
initSettings();
initSettingsDirs();
initTheme();
initMass();
initActions();
initHeader();
initPack();
initSelbar();
initWhen();
initInstallDialog();
initInstall();
initConfig();
initImageDelete();
initImageRename();

(async () => {
  fillWhen();
  renderFilters();
  state.keys = await api("/api/autorun/keys");
  try { state.config = await api("/api/config"); } catch { state.config = null; }
  applyMode();
  fillWhen();
  $("known-keys").replaceChildren(...state.keys.map((k) => new Option(k.key, k.key)));
  buildForm();
  // La vue par défaut s'affiche tout de suite (Sauvegardes ne dépend pas de la bibliothèque) ;
  // Images à l'ouverture : la vue centrale (sauvegardes comprises). Configuration (mode connecté), aide et
  // réglages restent mémorisés ; Sauvegardes (onglet secondaire, ancien défaut) et l'ancienne vue Dossiers ramènent à Images.
  const stored = storage.get("wsfs-view");
  const view = ["config", "help", "settings"].includes(stored) ? stored : "images";
  showView(view);              // charge aussi les sauvegardes si c'est la vue
  if (connected() && view !== "saves") loadSaves();   // colonne Synchro d'Images, compteur de l'onglet
  await loadLibrary();
  loadFolders();                   // dossiers .pc et .wine : état de compression, dossiers de travail dans Images
  paintSavesView();                // les liens vers les images attendent la bibliothèque
  loadInstall();               // images installées par client : filtre, pastilles, fiche (connecté)
  refreshTasks();
})();
