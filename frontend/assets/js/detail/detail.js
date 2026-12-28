// detail/detail.js — Fiche d'une image : ouverture, en-tête, onglets (aperçu, le jeu, lancement, sauvegardes, fichiers, journal).

import { paintSaves, paintSyncButtons } from "../actions.js";
import { api } from "../api.js";
import { showArt } from "../art.js";
import { detailPanel, markCurrent as markCurrentRow } from "../collection.js";
import { $, cap, el, icon, setUnavailable, size, state, storage, toast, when } from "../core.js";
import { loadAutorun, paintAutoSave, saveFolder, syncForm } from "./autorun.js";
import { loadFiles, renderHistory } from "./files.js";
import { loadGameInfo } from "./game-info.js";
import { loadUpdateDefaults } from "./version.js";
import { placeInd } from "../header.js";
import { machineIcon, renderInstBox } from "../install.js";
import { STATES, TYPES, loadLibrary } from "../library.js";
import { connected, hostOn } from "../mode.js";
import { lastActivityOf, presentIn, saveCell, sv, syncOfItem } from "../saves.js";
import { setTasksOpen } from "../tasks.js";
import { currentFolder, dropFolder } from "../folder-detail.js";
import { folderOf } from "../pack.js";

// Pastille d'état de l'en-tête : « Prêt » en vert, les exceptions en couleur
const LINE_STATE = { ok: ["Prêt", "ok"], in_use: ["En cours", "accent"], modified: ["Tâche en file", "accent"], has_old: ["Ancienne version à trier", "warn"] };

export const TRIAL_DURS = [[30, "30 s"], [60, "60 s"], [120, "2 min"]];

export const trialPrefs = { seconds: 60 };   // réglé dans la page Réglages

// Clés de l'autorun, en français (le nom technique reste en dessous)
export const KEY_LABELS = { DIR: "Dossier du jeu", CMD: "Exécutable", GAME_VERSION: "Version du jeu", PRE: "Commande avant le jeu",
  ATTACH: "Commande pendant le jeu", ATTACH_PROCESS: "Processus attaché", WINE: "Version de Wine", PROTON: "Version de Proton", PROTON_DEFAULT: "Proton par défaut",
  RUNNER: "Runner", ARCH: "Architecture", LANG: "Langue", ENV: "Variables d'environnement", HIDRAW: "Manettes en accès direct",
  SAVEDIR: "Dossier des sauvegardes", SAVEFILES: "Fichiers de sauvegarde", DXVK: "DXVK", VKD3D: "VKD3D", D7VK: "D7VK",
  VIRTUAL_DESKTOP: "Bureau virtuel", NVAPI: "NVAPI", VKREFLEX: "VKReflex", FSR: "FSR", FSR4: "FSR 4", OPTISCALER: "OptiScaler",
  GXVK: "GXVK (3dfx Glide)", FPS_LIMIT: "Limite d'images par seconde", DXVK_HUD: "Informations DXVK", WAYLAND: "Pilote d'affichage", ESYNC: "ESYNC", FSYNC: "FSYNC" };

// Fiche latérale (colonne de la liste réduite, panneau en glissement), créée au premier usage : le DOM est prêt
let panel = null;
const sheet = () => panel ??= detailPanel($("main"), $("detail"));

export async function openDetail(id) {
  if (state.current?.id === id && sheet().isOpen()) return;
  if (!leaveEdit()) return;
  if (!dropFolder()) return;                  // un seul panneau à la fois : le dossier ouvert se ferme
  state.tab = null;
  state.autorunEdit = false;
  state.autorun = null;                       // celui de la fiche précédente : jamais enregistré dans celle-ci
  state.current = state.byId.get(id);
  delete $("u-anchor").dataset.edited;
  $("u-source").value = ""; $("u-version").value = "";
  state.pendingKeys.clear();
  sheet().open();
  markCurrent();
  renderDetailHeader();
  showTab("game");
  await loadAutorun();
}

// Panneau d'un dossier ouvert à la place : fiche retirée sans glissement. Faux si l'utilisateur garde ses modifications.
export function dropDetail() {
  if ($("detail").hidden) return true;
  if (!leaveEdit()) return false;
  clearTimeout($("detail").leaveTimer);
  $("detail").classList.remove("is-leaving");
  $("detail").hidden = true;
  state.current = null;
  state.tab = null;
  markCurrent();
  return true;
}

export function closeDetail() {
  if (!leaveEdit()) return;
  // Sortie en glissement ; la colonne de la liste ne reprend sa place qu'à la fin
  sheet().close();
  state.current = null;
  state.tab = null;
  markCurrent();
}

export function renderDetailHeader() {
  const i = state.current;
  $("d-title").textContent = i.name;
  $("d-cover").dataset.id = i.id;
  showArt($("d-cover"), i);
  paintStatusLine(i);
  paintTrial();
  renderInstBox();
  if ($("d-links-result").dataset.id !== i.id) {      // autre image : constat à refaire
    $("d-links-result").dataset.id = i.id;
    $("d-links-result").className = "msg";
    $("d-links-result").textContent = "Vérifie que l'image ne dépend pas d'un runner installé sur le client.";
  }
  paintOld(i);
  paintApercu();
  paintKind(i);
  paintSyncButtons();
  if (state.tab === "saves") paintSaves();
}

// Dossier de jeu (`*.pc`) : pas d'image, donc ni nouvelle version, ni vérification, ni reconstruction,
// ni analyse des runners. L'illustration et l'autorun sont écrits directement dans le dossier.
export const isDossier = (i = state.current) => i?.kind === "folder";

function paintKind(i) {
  const dossier = isDossier(i);
  $("d-verify").hidden = dossier;
  // Refusé par le serveur pendant la compression (routes/folders.py) : la raison est dite avant le clic
  setUnavailable($("d-cover-menu"), dossier && folderOf(i.id)?.task
    ? "Compression en file ou en cours : changer l'illustration la ferait échouer" : "");
  $("d-links").closest(".box").hidden = dossier;
  for (const id of ["a-check", "a-propose"]) $(id).hidden = dossier;
}

// En-tête : pastilles d'état et de version, puis taille et dernière partie en icônes
function paintStatusLine(i) {
  const [label, tone] = (i.override || []).length && i.state === "ok" ? [isDossier(i) ? "Surcharge à reporter" : "Surcharge à inscrire", "warn"]
    : LINE_STATE[i.state] || [STATES[i.state]?.[0] || i.state, "idle"];
  const version = i.version ? i.version.replace(/^v/i, "") : "";
  $("d-status").replaceChildren(
    el("span", { className: `pill ${tone}` }, el("span", { className: "pdot", ariaHidden: "true" }), el("span", { textContent: label })),
    el("span", { className: `pill ${version ? "mono" : "warn"}`, title: version ? "Version" : "Version inconnue : la renseigner pour suivre les mises à jour" },
      icon("tag", "xs"), el("span", { textContent: version || "?" })));
  const a = lastActivityOf(i);
  $("d-meta").replaceChildren(
    el("span", { title: `${isDossier(i) ? "Dossier" : "Image"} : taille` }, icon("drive", "xs"), el("span", { textContent: size(i.size) })),
    a.t ? el("span", { title: a.title }, icon(a.text.startsWith("en cours") ? "play" : "clock", "xs"), el("span", { textContent: a.text.replace(/^partie /, "") })) : "");
}

export function paintTrial() {
  const dur = (TRIAL_DURS.find(([s]) => s === trialPrefs.seconds) || TRIAL_DURS[1])[1];
  $("d-trial-dur").textContent = dur;
  $("d-trial").setAttribute("aria-label", `Lancer un essai de ${dur}`);
  // Essai sans client d'essai : grisé, la raison en infobulle
  const reason = hostOn() ? "" : "Aucun client d'essai : choisir un client (menu d'un client, « Utiliser pour les essais »)";
  setUnavailable($("d-trial"), reason);
  setUnavailable($("d-trial-pick"), reason);
}

// Bandeaux d'état : jeu en cours, ancienne version (.old) à valider ou à remettre
function paintOld(i) {
  const old = $("d-old");
  old.replaceChildren();
  if (i.state === "in_use") old.append(el("div", { className: "fbanner" }, icon("play"), el("span", { textContent: "Jeu en cours : aucune reconstruction possible." })));
  if (i.has_old) {
    const keep = el("button", { className: "btn primary sm" }, icon("archive-x", "sm"), "Supprimer l'ancienne version");
    const back = el("button", { className: "btn secondary sm on-accent" }, icon("undo", "sm"), "Restaurer l'ancienne version");
    keep.title = "Supprimer définitivement l'ancienne version (.old)";
    back.title = "Remettre l'ancienne version à la place de l'image actuelle";
    keep.onclick = () => oldAction("validate", `Supprimer définitivement l'ancienne version de « ${i.name} » (.old) ?`);
    back.onclick = () => oldAction("restore", "Remettre l'ancienne version à la place de l'image actuelle (.old) ? La reconstruction sera perdue.");
    old.append(el("div", { className: "fbanner tall" }, icon("history"), el("div", { className: "body" },
      el("span", { textContent: "Une ancienne version (.old) est conservée : vérifier le jeu, puis la supprimer ou la restaurer." }),
      el("div", { className: "row" }, keep, back))));
  }
}

// Aperçu : un bandeau Sauvegarde, puis les blocs Lancement et Image en lignes « icône + valeur » (le libellé
// en infobulle et pour les lecteurs d'écran). Un champ vide est masqué et listé en note.
function paintApercu() {
  const i = state.current, hiddenFields = [];
  const link = (text, action) => { const b = el("button", { type: "button", className: "linklike", textContent: text }); b.onclick = action; return b; };
  const row = (iconName, label, value, { mono = false, muted = false, action = null } = {}) => {
    const v = value instanceof Node ? value : document.createTextNode(String(value));
    return el("div", { className: "irow" }, el("span", { className: "k", title: label, role: "img", ariaLabel: label }, icon(iconName)),
      el("span", { className: `v${mono ? " mono" : ""}${muted ? " muted" : ""}` }, v), action || "");
  };
  const used = i.proton || i.wine;
  const exe = i.cmd ? [(i.dir || "").replace(/[\\/]+$/, ""), i.cmd].filter(Boolean).join("\\") : "";
  const gfx = [i.dxvk && "DXVK", i.vkd3d && "VKD3D"].filter(Boolean);
  const gfxNode = gfx.length ? el("span", { className: "chips" }, ...gfx.map((t) => el("span", { className: "chip plain t-accent", textContent: t }))) : null;
  const runner = i.runner === "default" ? "auto (choisi par le lanceur)"
    : i.runner_joined ? `intégré${used ? ` (${used})` : ""}` : `custom${used || i.runner_path ? ` (${used || i.runner_path})` : ""}`;
  const padName = i.hidraw ? "DualSense" : "Xbox";
  const pad = el("span", { className: "pad-ic" }, icon(i.hidraw ? "dualsense" : "xbox"), el("span", { textContent: padName }));
  const override = i.override || [];
  const dossier = isDossier(i);

  // Bandeau Sauvegarde : état, taille, dernière synchro, machines qui ont une copie ; un clic ouvre l'onglet
  const r = connected() ? syncOfItem(i) : null;
  const band = el("button", { type: "button", className: `saveband ${r ? r.sync.kind : "none"}`, title: "Sauvegardes : ouvrir l'onglet" },
    ...(r || i.saves_present ? [saveCell(i)] : [el("span", { className: "muted", textContent: "Pas encore de sauvegarde : jeu jamais lancé ici" })]),
    r ? el("span", { className: "band-cli" }, ...presentIn(r.g).map((m) => el("span", { className: "inst-logo", title: m.name, role: "img", ariaLabel: m.name },
      icon(machineIcon(m.id), "sm")))) : "");
  band.onclick = () => showTab("saves");

  const launchRows = [];
  if (exe) launchRows.push(row("terminal", "Exécutable", exe, { mono: true })); else hiddenFields.push("Exécutable");
  launchRows.push(row(i.type === "wine_proton" ? "atom" : i.type === "game_only" ? "app" : "windows", "Prefix", cap(TYPES[i.type] || i.type)));
  launchRows.push(row("cpu", "Runner", runner, { muted: i.runner === "default" }));
  if (gfxNode) launchRows.push(row("monitor", "Graphismes", gfxNode)); else hiddenFields.push("Graphismes");
  launchRows.push(row("gamepad", "Manette", pad));
  if ((i.extras || []).length) launchRows.push(row("sparkles", "Extras", i.extras.join(", ")));
  else hiddenFields.push("Extras");
  if (i.attach) launchRows.push(row("link", "Commande pendant le jeu", i.attach, { mono: true }));
  else hiddenFields.push("Commande pendant le jeu");
  if (override.length) launchRows.push(row("filepen", "Surcharge", `${override.join(", ")} (à ${dossier ? "reporter" : "inscrire"})`));
  // Plusieurs surcharges voisines possibles (image renommée) : aucune n'est prise, le scan dit lesquelles
  else if (i.override_note) launchRows.push(row("filepen", "Surcharge", el("span", { className: "muted", textContent: i.override_note })));
  else if (!dossier) hiddenFields.push("Surcharge");

  const versionText = i.version ? i.version.replace(/^v/i, "") : "?";
  const imageRows = [
    row(dossier ? "folder" : "file", "Emplacement", i.path, { mono: true }),
    row("tag", "Version", el("span", { className: i.version ? "" : "warn", textContent: versionText }), { mono: true,
      action: dossier ? null : iconLink("upload", "Mettre à jour : appliquer un nouveau build ou un patch", () => showTab("version")) }),
    row("clock", "Modifiée", when(i.mtime)),
  ];

  const block = (iconName, title, extra, rows) => el("section", { className: "iblock" },
    el("div", { className: "iblock-head" }, el("h3", { title, role: "img", ariaLabel: title }, icon(iconName, "sm")), extra || ""), ...rows);
  // « Installé sur » (mode connecté) fait partie du bloc Image. Le nœud est pris avant replaceChildren :
  // le bloc précédent le contient et le retire (sinon il serait introuvable)
  const inst = $("d-inst");
  $("d-apercu").replaceChildren(
    el("section", { className: "iblock" }, el("div", { className: "iblock-head" }, el("h3", { title: "Sauvegarde", role: "img", ariaLabel: "Sauvegarde" }, icon("save", "sm"))), band),
    block("terminal", "Lancement", iconLink("filepen", "Modifier le lancement", () => { showTab("autorun"); setAutorunEdit(true); }), launchRows),
    block(dossier ? "folder" : "package", dossier ? "Dossier" : "Image", null, imageRows));
  $("d-apercu").lastChild.append(inst);
  $("d-apercu-note").hidden = !hiddenFields.length;
  $("d-apercu-note").replaceChildren(icon("info"), document.createTextNode(`Champs vides masqués : ${hiddenFields.join(", ")}.`));
}

// Petit bouton icône d'un bloc de l'aperçu (Modifier le lancement, Mettre à jour)
function iconLink(iconName, label, action) {
  const b = el("button", { type: "button", className: "iconbtn bare sm", title: label, ariaLabel: label }, icon(iconName, "sm"));
  b.onclick = action;
  return b;
}


// Synchro d'un jeu entre clients (mode connecté) : partagé si présent sur plusieurs clients
export function syncLine(g) {
  const n = presentIn(g).length;
  return n > 1 ? `Partagées entre ${n} clients` : "Sur ce client seulement";
}

// Ancienne version (.old) : « validate » la supprime, « restore » la remet. « undo » annule la dernière retouche
// en place, qui ne laisse pas d'ancienne version.
const OLD_DONE = { validate: "Ancienne version supprimée", restore: "Ancienne version remise", undo: "Dernière modification annulée" };

export async function oldAction(action, question) {
  if (!confirm(question)) return;
  try {
    await api(`/api/image/${action === "undo" ? "undo" : `old/${action}`}?id=${encodeURIComponent(state.current.id)}`, { method: "POST" });
    await loadLibrary();
    await loadAutorun();
    toast(OLD_DONE[action]);
  } catch (error) {
    alert(error.message);
  }
}

// Lancement (autorun) : lecture par défaut ; « Modifier » ouvre l'édition. Nouvelle version
// est une sous-vue (sans onglet) ouverte par « Mettre à jour » ou le menu « … ».
// Quitter avec des changements non enregistrés demande confirmation.
const EDIT_TABS = new Set(["autorun", "version"]);

export function showTab(name) {
  if (name !== state.tab && !leaveEdit()) return;
  const entering = name !== state.tab;
  state.tab = name;
  for (const b of $("d-tabs").querySelectorAll("button[data-tab]")) {
    const on = b.dataset.tab === name;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
  }
  for (const pane of document.querySelectorAll(".dpane")) pane.hidden = pane.dataset.pane !== name;
  placeInd($("d-tabs"));
  if (entering && EDIT_TABS.has(name)) enterEdit(name);
  markDirty();
  if (name === "game") loadGameInfo();
  if (name === "files") loadFiles();
  if (name === "journal") renderHistory();
  if (name === "saves") paintSaves();
}

function enterEdit(kind) {
  if (kind === "autorun") {
    $("a-issues").replaceChildren(); $("a-result").replaceChildren(); $("a-proposal").replaceChildren();
    $("a-missing").hidden = true;
  } else {
    resetVersionForm();
    loadUpdateDefaults();
  }
  markDirty();
}

let editStart = "";       // autorun à l'ouverture de la modification (dossier : « Rétablir »)

// Mode modification du lancement : l'éditeur remplace la lecture
export function setAutorunEdit(on) {
  if (on) { editStart = $("a-editor").value; paintAutoSave(); }
  state.autorunEdit = on;
  $("a-edit").hidden = on;
  $("a-edit-box").hidden = !on;
  $("a-read").hidden = on;
  $("a-title").textContent = on ? "Autorun · modification" : "Autorun";
  syncForm();
}

export function resetVersionForm() {
  delete $("u-anchor").dataset.edited;
  $("u-source").value = ""; $("u-version").value = "";
}

function isDirty() {
  if (state.tab === "autorun") return state.autorunEdit && $("a-editor").value !== state.baseline;
  if (state.tab === "version") return Boolean($("u-source").value.trim() || $("u-version").value.trim() || $("u-anchor").dataset.edited);
  return false;
}

export function markDirty() { $("tab-dirty").hidden = !isDirty(); }

// Quitte l'onglet d'édition courant (confirmation si des changements seraient perdus) ; faux si refusé.
// force : après une écriture réussie, rien à confirmer ni à restaurer.
export function leaveEdit(force = false) {
  if (!EDIT_TABS.has(state.tab)) return true;
  // Dossier de jeu : rien à abandonner, la dernière modification est écrite en partant (sauf sans CMD : refusée)
  if (!force && state.tab === "autorun" && isDossier() && isDirty() && /^CMD=./m.test($("a-editor").value)) { saveFolder(); force = true; }
  if (!force && isDirty() && !confirm("Abandonner les modifications non enregistrées ?")) return false;
  if (state.tab === "autorun" && state.autorunEdit) {
    if (!force) { $("a-editor").value = state.baseline; state.pendingKeys.clear(); }
    setAutorunEdit(false);
  }
  return true;
}

// Surligne la fiche ouverte sans redessiner la liste
export function markCurrent() {
  markCurrentRow("#rows [data-id], #grid [data-id]", state.current?.id ?? currentFolder());
  for (const node of document.querySelectorAll("#rows [data-id], #grid [data-id]")) node.classList.toggle("selected", state.selected.has(node.dataset.id));
}

export function init() {
  trialPrefs.seconds = Number(storage.get("wsfs-trial-duration")) || 60;
  $("d-tabs").onclick = (event) => { const b = event.target.closest("button[data-tab]"); if (b) showTab(b.dataset.tab); };
  new ResizeObserver(() => placeInd($("d-tabs"))).observe($("d-tabs"));
  $("d-close").onclick = closeDetail;
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || document.querySelector("dialog[open]")) return;
    if (!$("tasks-panel").hidden) { setTasksOpen(false); return; }
    if ($("detail").hidden || event.target.closest?.("input, textarea, select")) return;
    closeDetail();
  });
  $("a-edit").onclick = () => setAutorunEdit(true);
  $("a-cancel").onclick = () => {
    if (isDossier()) {
      if ($("a-editor").value === editStart) return;
      $("a-editor").value = editStart; state.pendingKeys.clear();
      syncForm();
      return;
    }
    if (isDirty() && !confirm("Abandonner les modifications non enregistrées ?")) return;
    $("a-editor").value = state.baseline; state.pendingKeys.clear();
    $("a-issues").replaceChildren(); $("a-result").replaceChildren(); $("a-proposal").replaceChildren();
    setAutorunEdit(false);
  };
  for (const id of ["u-source", "u-anchor", "u-version"]) $(id).addEventListener("input", markDirty);
  $("v-back").onclick = () => showTab("apercu");
}
