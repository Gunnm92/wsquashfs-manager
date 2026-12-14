// install.js — Installation sur les clients : état, pastilles, filtres.

import { api } from "./api.js";
import { $, el, icon, setUnavailable, state } from "./core.js";
import { paintClients } from "./header.js";
import { paintInstDialog } from "./install-dialog.js";
import { renderLibrary } from "./library.js";
import { connected } from "./mode.js";
import { OS_ICONS, sv } from "./saves.js";
import { paintSettingsClients } from "./settings.js";

// Une image .wsquashfs est copiée dans le dossier des jeux d'un client associé (les clients de
// l'onglet Sauvegardes) : une tâche « install » par image, puis l'état des clients est relu à la fin.
// Désinstaller retire l'image du client ; elle reste dans la bibliothèque.

export const inst = { machines: [], loaded: false, error: "", loading: false, seq: 0 };

export const instDialog = { current: null };             // dialogue ouvert : { mode, images, skipped, picked, edit, busy }

const GIB = 1024 ** 3;          // marge d'espace libre demandée au-delà de la taille à envoyer

const LINK_RATE = 100e6;        // débit supposé sans mesure (filaire), en octets/s

export const isWsq = (i) => /\.wsquashfs$/i.test(i.path || i.id);

export const imageFile = (i) => (i.path || i.id).split("/").pop();

const iconKey = (key) => OS_ICONS.includes(key) || key === "server" ? key : "linux";

export const machineIcon = (id) => iconKey(sv.machines.find((m) => m.id === id)?.icon);

export const machineOf = (id) => inst.machines.find((m) => m.id === id);

const machineNameOf = (id) => machineOf(id)?.name ?? id;

// Images et dossiers de jeu `*.pc` (agent 14) présents dans le dossier d'installation du client
const gamesOf = (m) => [...(m.games || []), ...(m.folders || [])];

// Un jeu du client (système `system`) est cette ligne de la bibliothèque : même système. Le nom suffit
// si le client range ses jeux ailleurs (aibox : « non-steam »), ou avant l'agent 15 ; pas s'il a
// lui-même ce système : un jeu du même nom y est un autre fichier.
function sameSystem(m, system, i) {
  if (system === (i.system || "")) return true;
  if (system && state.items.some((x) => x.system === system)) return false;
  return !(m.others || []).some((o) => o.system === i.system);
}

// Dans le dossier d'installation du client : le seul où le manager copie et supprime
export const inInstallDir = (m, i) => Boolean(m) && gamesOf(m).includes(imageFile(i)) && sameSystem(m, m.system, i);

// Sur le client, quel que soit le système de son dossier roms (agent 15)
export const onClient = (m, i) => inInstallDir(m, i)
  || (m?.others || []).some((o) => o.name === imageFile(i) && sameSystem(m, o.system, i));

// Ligne qu'un client peut avoir : une image .wsquashfs, ou un dossier de jeu (même partage, copie à la main)
const placeable = (i) => isWsq(i) || i.kind === "folder";
const placedTip = (i, ids) => `${i.kind === "folder" ? "Présent sur" : "Installée sur"} : ${ids.map(machineNameOf).join(", ")}`;

export const selectedImages = () => [...state.selected].map((id) => state.byId.get(id)).filter(Boolean);
// Identifiants de la bibliothèque dans la sélection (sans les dossiers de travail `.wine`) : actions sur les images
export const selectedIds = () => selectedImages().map((i) => i.id);

// Durée estimée : dernier débit réellement mesuré vers ce client (m.rate), sinon le filaire supposé
export function etaText(bytes, rate) {
  const min = Math.round(bytes / (rate || LINK_RATE) / 60);
  const span = min < 1 ? "moins d'1 min" : min < 60 ? `~${min} min` : `~${Math.floor(min / 60)} h ${String(min % 60).padStart(2, "0")}`;
  const mo = (rate || LINK_RATE) / 1e6;
  return `${span} (${rate ? `débit mesuré ${mo < 10 ? mo.toFixed(1).replace(".", ",") : Math.round(mo)} Mo/s` : "débit supposé 100 Mo/s"})`;
}

// Jeux du client qui ne sont pas dans la bibliothèque du manager : lignes à part quand ce client est choisi.
// Les systèmes cachés dans Réglages › Bibliothèque (m.hidden) ne manquent pas. Champs neutres pour les
// filtres et le tri ; removable : dans le dossier d'installation, seul endroit où le manager supprime.
export function missingItems(m) {
  const files = new Map();
  for (const i of state.items) files.set(imageFile(i), [...(files.get(imageFile(i)) || []), i]);
  const own = gamesOf(m).map((name) => ({ name, system: m.system || "", removable: isWsq({ path: name }) }));
  return [...own, ...(m.others || [])]
    .filter((g) => !(m.hidden || []).includes(g.system) && !(files.get(g.name) || []).some((i) => sameSystem(m, g.system, i)))
    .map((g) => ({ id: `client:${m.id}:${g.system}/${g.name}`, kind: "missing", path: g.name, name: g.name.replace(/\.(wsquashfs|pc)$/i, ""),
      system: g.system, client: m, removable: Boolean(g.removable), size: m.sizes?.[g.name] || 0,
      type: "", runner: "default", hidraw: false, extras: [], override: [], version: "", cmd: "" }));
}

// Identifiants des clients joignables qui ont cette ligne, et de ceux d'où elle peut être désinstallée
export const presentOn = (i) => inst.machines.filter((m) => m.ok && onClient(m, i)).map((m) => m.id);
export const removableFrom = (i) => inst.machines.filter((m) => m.ok && inInstallDir(m, i)).map((m) => m.id);

// Ce qui reste à envoyer sur un client pour ces images (un envoi coupé est compté à sa reprise)
export function instPlan(m, images) {
  const parts = new Map((m.parts || []).map((p) => [p.name, p.size]));
  const todo = images.filter((i) => !onClient(m, i));
  const bytes = todo.reduce((n, i) => n + Math.max(0, (i.size || 0) - (parts.get(imageFile(i)) || 0)), 0);
  return { todo, bytes, done: images.length - todo.length, fits: (m.free || 0) >= bytes + GIB };
}

export const canInstallOn = (m, plan) => m.ok && plan.todo.length > 0 && plan.fits;

export async function loadInstall() {
  if (!connected()) return;
  const seq = ++inst.seq;
  inst.loading = true;
  paintInstall();                 // liste, fiche et dialogue mis à jour pendant la lecture
  try {
    const status = await api("/api/install/status?refresh=true", { timeout: 60000 });
    if (seq !== inst.seq) return;
    inst.machines = status.machines;
    inst.loaded = true;
    inst.error = "";
  } catch (error) {
    if (seq !== inst.seq) return;
    inst.error = error.message;
  } finally {
    if (seq === inst.seq) inst.loading = false;
  }
  paintInstall();
  paintSettingsClients();
}

export function paintInstall() {
  if (state.items.length && !$("main").hidden) renderLibrary();   // filtre, pastilles
  renderInstBox();
  paintClients();
  paintInstDialog();
}

// Pastilles discrètes : icône de chaque client où l'image est installée (liste et jaquettes)
export function instPins(i) {
  const ids = placeable(i) ? presentOn(i) : [];
  if (!ids.length) return null;
  return el("span", { className: "inst-pins", title: placedTip(i, ids) },
    ...ids.map((id) => icon(machineIcon(id), "sm")));
}

// Colonne Clients de la liste : les logos seuls (nom de chaque client en infobulle) ; vide si installée nulle part
export function instCell(i) {
  const ids = placeable(i) ? presentOn(i) : [];
  return el("span", { className: "c-inst", title: ids.length ? placedTip(i, ids) : "" },
    ...ids.map((id) => el("span", { className: "inst-logo", role: "img", ariaLabel: machineNameOf(id) }, icon(machineIcon(id), "sm"))));
}

// Fiche : état d'une image .wsquashfs sur les clients, et boutons
export function renderInstBox() {
  const i = state.current, box = $("d-inst");
  box.hidden = !i || !isWsq(i);
  if (box.hidden) return;
  const ids = presentOn(i);
  const down = inst.machines.filter((m) => !m.ok).length;
  // Une tuile par client qui l'a ; dessous, ce qui n'a pas pu être vérifié
  const note = !inst.loaded ? (inst.error ? "État des clients indisponible" : "Lecture des clients…")
    : !ids.length ? "nulle part" : "";
  const downNote = inst.loaded && down ? `${down} client${down > 1 ? "s" : ""} injoignable${down > 1 ? "s" : ""}, non vérifié${down > 1 ? "s" : ""}` : "";
  $("d-inst-where").replaceChildren(
    ...(inst.loaded ? ids.map((id) => el("span", { className: "inst-logo", role: "img", title: machineNameOf(id), ariaLabel: machineNameOf(id) }, icon(machineIcon(id), "sm"))) : []),
    note ? el("span", { className: "muted", textContent: note }) : "",
    downNote ? el("span", { className: "inst-down", textContent: downNote }) : "");
  setUnavailable($("d-inst-uninstall"), removableFrom(i).length ? "" : ids.length ? "Hors du dossier d'installation du client" : "Pas installée sur un client joignable");
}

// Relecture périodique de l'état des clients, dans toutes les vues : un client qui se connecte (ou
// s'éteint) apparaît dans l'en-tête sans recharger la page. Page visible, aucune lecture en cours ni
// dialogue d'installation ouvert ; la vue n'est repeinte que si un client a changé. Les autres systèmes
// des clients ne sont relus qu'au retour sur l'onglet (refresh).
const CLIENTS_POLL_MS = 20000;
const machinesSig = (machines) => JSON.stringify(machines.map((m) => [m.id, m.name, m.ok, m.free, m.games.length, m.parts.length, (m.folders || []).length, m.system, m.others, m.hidden]));

async function pollClients(refresh = false) {
  if (!connected() || document.hidden || inst.loading || instDialog.current) return;
  const seq = ++inst.seq;
  inst.loading = true;
  try {
    const status = await api(`/api/install/status${refresh ? "?refresh=true" : ""}`, { timeout: 60000 });
    if (seq !== inst.seq) return;
    const changed = !inst.loaded || machinesSig(status.machines) !== machinesSig(inst.machines);
    inst.machines = status.machines;
    inst.loaded = true;
    inst.error = "";
    if (changed) {
      paintInstall();
      paintSettingsClients();
    }
  } catch { /* manager momentanément injoignable : prochaine lecture */ } finally {
    if (seq === inst.seq) inst.loading = false;
  }
}

export function init() {
  setInterval(pollClients, CLIENTS_POLL_MS);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) pollClients(true); });
}
