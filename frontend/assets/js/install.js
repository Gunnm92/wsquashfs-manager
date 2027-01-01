// install.js — Installation sur les clients : état, pastilles, filtres.

import { api } from "./api.js";
import { $, el, icon, setUnavailable, state } from "./core.js";
import { paintClients } from "./header.js";
import { paintInstDialog } from "./install-dialog.js";
import { restartReason, steamState } from "./install-steam.js";
import { isOutdated, versionVerdict } from "./install-version.js";
import { renderLibrary } from "./library.js";
import { connected } from "./mode.js";
import { OS_ICONS, loadSaves, sv } from "./saves.js";
import { paintSettingsClients } from "./settings.js";
import { restartSteam } from "./steam-dialog.js";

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
const placedTip = (i, ids) => [`${i.kind === "folder" ? "Présent sur" : "Installée sur"} : ${ids.map(machineNameOf).join(", ")}`,
  ...ids.filter((id) => outdatedOn(id, i)).map((id) => `${machineNameOf(id)} : ${verdictOn(machineOf(id), i).label}`)].join("\n");

// Version du jeu sur un client face à celle du manager ; null hors de son dossier d'installation (jamais lue là)
function verdictOn(m, i) {
  if (!inInstallDir(m, i)) return null;
  const name = imageFile(i);
  return versionVerdict(i, { version: m.versions?.[name], size: m.sizes?.[name], reads: Boolean(m.reads_versions) });
}
const outdatedOn = (id, i) => isOutdated(verdictOn(machineOf(id), i));

// Client hors ligne : ses jeux à la dernière lecture, sous la même forme qu'un client joignable
export function lastKnown(m) {
  if (m.ok || !m.known) return null;
  const games = Object.entries(m.known.games);
  return { ...m, games: games.map(([name]) => name), folders: [], others: [], system: m.known.system, reads_versions: m.known.reads_versions,
    sizes: Object.fromEntries(games.map(([name, g]) => [name, g.size])),
    versions: Object.fromEntries(games.filter(([, g]) => typeof g.version === "string").map(([name, g]) => [name, g.version])) };
}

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

// Un client joint par une lecture et pas par l'autre (installation, sauvegardes) : l'en-tête et la vue se
// contrediraient. La liste la plus ancienne est relue, une fois (`chained` : pas de relecture en retour).
export const linksDiffer = (a, b) => a.some((m) => { const o = b.find((x) => x.id === m.id); return o && Boolean(o.ok) !== Boolean(m.ok); });

export async function loadInstall({ chained = false } = {}) {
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
  if (!chained && !inst.error && sv.loaded && linksDiffer(inst.machines, sv.machines)) loadSaves({ refresh: true, chained: true });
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
    ...ids.map((id) => el("span", { className: outdatedOn(id, i) ? "inst-pin outdated" : "inst-pin" }, icon(machineIcon(id), "sm"))));
}

// Colonne Clients de la liste : les logos seuls (nom de chaque client en infobulle) ; vide si installée nulle part
export function instCell(i) {
  const ids = placeable(i) ? presentOn(i) : [];
  return el("span", { className: "c-inst", title: ids.length ? placedTip(i, ids) : "" },
    ...ids.map((id) => el("span", { className: outdatedOn(id, i) ? "inst-logo outdated" : "inst-logo", role: "img",
      ariaLabel: outdatedOn(id, i) ? `${machineNameOf(id)}, ${verdictOn(machineOf(id), i).label}` : machineNameOf(id) }, icon(machineIcon(id), "sm"))));
}

// Fiche, une ligne par client : nom, version, verdict ; `at` : date du dernier état connu d'un client hors ligne
function instRow(m, i, at = 0) {
  const verdict = verdictOn(m, i);
  const version = m.versions?.[imageFile(i)] || "";
  const day = at ? new Date(at * 1000).toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit" }) : "";
  return el("span", { className: "inst-row", title: verdict?.tip || "Hors du dossier d'installation du client : version non lue" },
    el("span", { className: isOutdated(verdict) ? "inst-logo outdated" : "inst-logo", ariaHidden: "true" }, icon(machineIcon(m.id), "sm")),
    el("span", { className: "inst-name", textContent: m.name }),
    version ? el("span", { className: "inst-ver", textContent: version.replace(/^v/i, "") }) : "",
    el("span", { className: `inst-verdict ${verdict?.tone || "muted"}`, textContent: verdict?.label || "version non comparée" }),
    day ? el("span", { className: "inst-seen", textContent: `hors ligne, vu le ${day}` }) : "",
    ...(verdict ? steamNodes(m, i) : []));
}

// « dans Steam », ou ce qui attend la fermeture de Steam, avec le bouton qui la provoque
function steamNodes(m, i) {
  const s = steamState(m, imageFile(i));
  if (!s.label) return [];
  const restart = s.key === "pending" ? el("button", { type: "button", className: "linklike", textContent: "Redémarrer Steam" }) : "";
  if (restart) {
    restart.onclick = () => restartSteam(m, restart);
    setUnavailable(restart, restartReason(m));
  }
  return [el("span", { className: `inst-steam ${s.tone}`, title: m.steam?.error || "" }, icon("gamepad", "xs"), s.label), restart];
}

// Fiche : état d'une image ou d'un dossier de jeu sur les clients, et boutons (image seulement)
export function renderInstBox() {
  const i = state.current, box = $("d-inst");
  box.hidden = !i || !placeable(i);
  if (box.hidden) return;
  $("d-inst-acts").hidden = !isWsq(i);
  const ids = presentOn(i);
  const away = inst.machines.map((m) => [lastKnown(m), m]).filter(([k]) => k && inInstallDir(k, i));
  const down = inst.machines.filter((m) => !m.ok).length - away.length;
  // Une tuile par client qui l'a ; dessous, ce qui n'a pas pu être vérifié
  const note = !inst.loaded ? (inst.error ? "État des clients indisponible" : "Lecture des clients…")
    : !ids.length && !away.length ? "nulle part" : "";
  const downNote = inst.loaded && down ? `${down} client${down > 1 ? "s" : ""} injoignable${down > 1 ? "s" : ""}, non vérifié${down > 1 ? "s" : ""}` : "";
  $("d-inst-where").replaceChildren(
    ...(inst.loaded ? [...ids.map((id) => instRow(machineOf(id), i)), ...away.map(([known, m]) => instRow(known, i, m.known.at))] : []),
    note ? el("span", { className: "muted", textContent: note }) : "",
    downNote ? el("span", { className: "inst-down", textContent: downNote }) : "");
  setUnavailable($("d-inst-uninstall"), removableFrom(i).length ? "" : ids.length ? "Hors du dossier d'installation du client" : "Pas installée sur un client joignable");
}

// Relecture discrète de l'état des clients, dans toutes les vues : après un événement d'un client
// (activity.js) ou au retour sur l'onglet, jamais à intervalle régulier (SPEC § 1). Page visible, aucune
// lecture en cours ni dialogue d'installation ouvert (faux : à refaire) ; la vue n'est repeinte que si un client a changé.
const machinesSig = (machines) => JSON.stringify(machines.map((m) => [m.id, m.name, m.ok, m.free, m.games.length, m.parts.length, (m.folders || []).length, m.system, m.others, m.hidden,
  m.versions, m.sizes, m.known?.at, m.steam, m.steam_waiting]));

export async function refreshInstall() {
  if (!connected()) return true;
  if (document.hidden || inst.loading || instDialog.current) return false;
  const seq = ++inst.seq;
  inst.loading = true;
  try {
    const status = await api("/api/install/status?refresh=true", { timeout: 60000 });
    if (seq !== inst.seq) return true;
    const changed = !inst.loaded || machinesSig(status.machines) !== machinesSig(inst.machines);
    inst.machines = status.machines;
    inst.loaded = true;
    inst.error = "";
    if (changed) {
      paintInstall();
      paintSettingsClients();
    }
  } catch { /* manager momentanément injoignable : prochain événement, ou retour sur l'onglet */ } finally {
    if (seq === inst.seq) inst.loading = false;
  }
  if (sv.loaded && linksDiffer(inst.machines, sv.machines)) loadSaves({ refresh: true, chained: true });
  return true;
}

export function init() {
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshInstall(); });
}
