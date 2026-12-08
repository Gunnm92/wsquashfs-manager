// selbar.js — Barre de sélection des images : une action impossible pour la sélection reste visible,
// grisée, avec la raison en infobulle (recalculé à chaque changement de sélection).

import { $, setUnavailable } from "./core.js";
import { inst, installedOn, imageFile, isWsq, selectedImages } from "./install.js";
import { coverFolders, deleteFolders, openPack, selectedFolders, toPack } from "./pack.js";
import { busy, saveGameOf } from "./saves.js";
import { syncGames, syncMoves } from "./saves-ops.js";

// Jeux des sauvegardes des images sélectionnées (mode connecté, état lu)
const selectedSaveGames = () => [...new Map(selectedImages().map(saveGameOf).filter(Boolean).map((g) => [g.game, g])).values()];

export function paintSelectionActions() {
  const images = selectedImages();
  // Sans image dans la sélection (dossiers de travail seuls) : les actions d'images restent visibles, grisées
  const none = images.length ? "" : "Aucune image dans la sélection";
  for (const id of ["btn-mass", "btn-files", "btn-verify", "btn-cover", "btn-cover-replace"]) setUnavailable($(id), none);

  // Dossiers (`.pc`, `.wine`) : compression, illustrations, suppression une fois compressés
  const folders = selectedFolders();
  for (const node of document.querySelectorAll("#selection [data-folder-actions]")) node.hidden = !folders.length;
  setUnavailable($("btn-pack"), folders.some(toPack) ? "" : "Tous les dossiers sélectionnés ont déjà leur image (ou une compression en file)");
  setUnavailable($("btn-folder-delete"), folders.some((f) => f.image_exists) ? "" : "Aucun dossier sélectionné n'a encore son image .wsquashfs");
  setUnavailable($("btn-mass-validate"), images.some((i) => i.has_old) ? "" : "Aucune image sélectionnée n'a d'ancienne version (.old)");
  setUnavailable($("btn-mass-commit"), images.some((i) => (i.override || []).length) ? "" : "Aucune image sélectionnée n'a de surcharge à inscrire");
  // Synchro des sauvegardes : la version la plus avancée vers les clients joignables en retard
  const saveGames = selectedSaveGames();
  setUnavailable($("btn-sync"), busy() ? "Une opération sur les sauvegardes est déjà en cours"
    : !saveGames.length ? "Aucune sauvegarde partagée pour la sélection"
    : syncMoves(saveGames).length ? "" : "Déjà à jour : les clients joignables ont la version la plus avancée");
  setUnavailable($("btn-saves-reset"), images.some((i) => i.saves_present) ? "" : "Aucune image sélectionnée n'a de sauvegardes");

  const wsq = images.filter(isWsq);
  const online = inst.machines.filter((m) => m.ok);
  const installed = (i) => installedOn(imageFile(i)).length;
  let install = "";
  if (!wsq.length) install = "Aucune image .wsquashfs dans la sélection";
  else if (!inst.loaded) install = inst.error ? "Clients indisponibles" : "Lecture des clients…";
  else if (!online.length) install = "Aucun client joignable";
  else if (!wsq.some((i) => installed(i) < online.length)) install = "Déjà installées sur tous les clients joignables";
  setUnavailable($("btn-inst-install"), install);

  const uninstall = !wsq.length ? "Aucune image .wsquashfs dans la sélection"
    : !wsq.some((i) => installed(i) > 0) ? "Aucune image sélectionnée n'est installée sur un client joignable" : "";
  setUnavailable($("btn-inst-uninstall"), uninstall);
}

export function init() {
  $("btn-sync").onclick = () => syncGames(selectedSaveGames());
  $("btn-pack").onclick = () => openPack(selectedFolders().filter(toPack));
  $("btn-folder-cover").onclick = () => coverFolders(selectedFolders());
  $("btn-folder-delete").onclick = () => deleteFolders(selectedFolders());
}
