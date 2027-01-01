// saves.js — Sauvegardes entre clients : état, lecture, liste, bandeau de sélection.

import { api } from "./api.js";
import { paintInitials, putArt, showArt } from "./art.js";
import { countLabel, detailPanel, headLabel, layoutToggle, markCurrent, plural, selectAllBox, sortHeader, toggleSelbar } from "./collection.js";
import { $, ago, bigSize, el, emptyState, icon, setUnavailable, size, stagger, state, storage, when, withTip } from "./core.js";
import { notice } from "./detail/autorun.js";
import { openDetail } from "./detail/detail.js";
import { paintSaves } from "./actions.js";
import { paintClients, showView } from "./header.js";
import { renderLibrary } from "./library.js";
import { filterDropdown, menus, openMenuNode } from "./menu.js";
import { linkOf, linkText, loadActivity, playingOn } from "./activity.js";
import { inst, linksDiffer, loadInstall } from "./install.js";
import { busyIcons } from "./aicons.js";
import { connected } from "./mode.js";
import { menuItem, onMachine } from "./saves-machines.js";
import { openResolve, openRestore } from "./saves-resolve.js";
import { NOTHING_TO_SYNC, deleteArchive, openSaveArchive, openSaveDelete, pullGames, pushFrom, pushManager, pushReserve, pushSelection, reachManagerTargets, syncGames, syncPlan, syncResultNode } from "./saves-ops.js";
import { paintSettingsClients } from "./settings.js";

// Onglet « Sauvegardes » (services/saves.py via /api/saves/*) : bandeau des clients,
// tableau jeux × clients, sélection et barre d'actions. Une opération à la fois : la
// tâche « saves » est suivie jusqu'à la fin (followTask), puis l'état est relu.

export const RESERVE = "__reserve__";          // source : le manager (copie des sauvegardes)

export const AUTO = "auto";                    // source : le client suggéré (la plus lourde), jeu par jeu

export const PRESENT_STATES = new Set(["présente", "identique", "plus avancée", "en retard"]);

// Nom affiché d'une ligne : nom lisible d'un dossier déclaré ou d'un jeu Switch, sinon le jeu
export const gameLabel = (g) => g.label || g.game;
export const archiveLabel = (a) => a.label || a.game;
// Nom affiché d'une clé de jeu (résultats des tâches) : ligne de l'onglet, sinon archive, sinon la clé
export const labelOfKey = (game) => {
  const g = sv.games.find((x) => x.game === game);
  if (g) return gameLabel(g);
  const a = sv.archives.find((x) => x.game === game);
  return a ? archiveLabel(a) : game;
};

// Plateformes (filtre de la barre) : une par système Batocera de l'image du jeu (dossier sous roms/), puis
// Switch, Switch 2, Dossiers, et « Autres » (aucune image trouvée). Ordre : Jeux PC, autres systèmes, Switch, Switch 2,
// Dossiers, Autres.
const SYSTEM_LABELS = { win: "Jeux PC", arcadepc: "Arcade PC", "type-x": "Taito Type X", "type-x2": "Taito Type X²",
  nesicax: "NESiCAxLive", nesicax2: "NESiCAxLive 2", exaarcadia: "exA-Arcadia", adrenaline: "Adrenaline", unis: "UNIS",
  segaalls: "Sega ALLS", segaer: "Sega Europa-R", seganu: "Sega Nu", segare: "Sega RingEdge", segarw: "Sega RingWide",
  konamipc: "Konami PC", rawthrills: "Raw Thrills", globalvr: "Global VR", namcoes3: "Namco ES3", namco2x6: "Namco System 2x6",
  ps3: "PlayStation 3" };

const sectionOf = (g) => g.kind === "switch" ? (g.system === "switch2" ? "switch2" : "switch") : g.kind === "dossier" ? "dossier" : `sys:${g.system || ""}`;

const sectionTitle = (key) => key === "switch" ? "Switch" : key === "switch2" ? "Switch 2" : key === "dossier" ? "Dossiers" : key === "sys:" ? "Autres (image introuvable)"
  : SYSTEM_LABELS[key.slice(4)] || key.slice(4);

const sectionRank = (key) => key === "sys:win" ? 0 : key === "switch" ? 2 : key === "switch2" ? 3 : key === "dossier" ? 4 : key === "sys:" ? 5 : 1;

// Console d'un jeu Switch : son icône, suivie de « 2 » pour la Switch 2 ; rien pour les autres jeux
export function consoleMark(g) {
  if (g.kind !== "switch") return [];
  const two = g.system === "switch2", label = `Nintendo Switch${two ? " 2" : ""}`;
  return [el("span", { className: "sv-console", title: label, role: "img", ariaLabel: label }, icon("switch", "sm"), ...(two ? [el("b", { textContent: "2" })] : []))];
}

// Filtre de plateforme et tri des colonnes, mémorisés dans le navigateur (relus par init : core.js
// n'est pas encore initialisé quand ce module est évalué)
const SORT_KEY = "wsfs-saves-sort", PLATFORM_KEY = "wsfs-saves-platform", LAYOUT_KEY = "wsfs-saves-layout";

const SAVES = ["sauvegarde", "sauvegardes"], GAMES = ["jeu", "jeux"];

// Fiche d'un jeu (colonne de la liste réduite, panneau en glissement), créée au premier usage
let panel = null;
const sheet = () => panel ??= detailPanel($("saves-main"), $("sv-detail"));

let paintLayout = () => {};      // posé par init : bascule liste / jaquettes

export const OS_ICONS = ["linux", "steamos", "steambox", "steamdeck", "batocera"];   // icônes choisissables d'un client

export const OS_LABELS = { linux: "Linux", steamos: "SteamOS", steambox: "SteamBox", steamdeck: "Steam Deck", batocera: "Batocera" };

export const sv = {
  machines: [],          // clients joints à leur état (kind, removable, ok, games, message)
  games: [],             // { game, reserve, machines: [état par client] }
  loaded: false, error: "", seq: 0,
  todo: "", selected: new Set(), unchecked: new Set(),   // todo : pastille « À traiter » active ; unchecked : cibles décochées
  source: AUTO,
  platform: "",          // plateforme filtrée ("" : toutes)
  sort: { key: "name", dir: 1 },   // colonne triée : name, size, played, synced
  current: null,         // jeu dont la fiche est ouverte
  layout: "list",        // liste ou jaquettes, comme Images
  op: null,              // { text } pendant une opération
  result: null,          // { task, error } de la dernière opération
  archives: [],          // jeux archivés : { game, archived_at, size, origin, pending }
};

// Jeu d'une entrée de la bibliothèque, pour la retrouver dans l'onglet Sauvegardes : sa clé (save_key,
// nom technique rattaché par numéro Steam, calculée par le scan ; jamais affichée), à défaut le nom de
// fichier sans .wsquashfs ni .pc (services/saves.game_name)
export function gameOfItem(i) {
  if (i.save_key) return i.save_key;
  let name = (i.path || i.id).split("/").pop();
  for (const suffix of [".wsquashfs", ".pc"]) {
    if (name.toLowerCase().endsWith(suffix) && name.length > suffix.length) name = name.slice(0, -suffix.length);
  }
  return name;
}

// Jeu → identifiant de sa fiche : l'image d'abord ; à défaut son dossier `*.pc` (même nom, mêmes
// sauvegardes). Une seule entrée par jeu : l'image l'emporte quand les deux existent.
const imageIds = () => {
  const ids = new Map();
  for (const i of state.items) if (i.kind === "folder") ids.set(gameOfItem(i), i.id);
  for (const i of state.items) if (i.kind !== "folder") ids.set(gameOfItem(i), i.id);
  return ids;
};
// Jeu présent à la fois comme image et comme dossier `*.pc` (la fiche de l'image est ouverte)
// (le dossier rendu, pour afficher son nom ; null sinon)
const imageAndFolder = (game) => (state.items.some((i) => i.kind !== "folder" && gameOfItem(i) === game)
  && state.items.find((i) => i.kind === "folder" && gameOfItem(i) === game)) || null;

export const busy = () => Boolean(sv.op);

// Raisons affichées sur les actions impossibles (infobulle, action grisée)
const BUSY = "Une opération est déjà en cours";
const NO_IMAGE = "Pas d'image dans la bibliothèque";

// Archiver : seulement un jeu PC sans image (g.image, du serveur), avec une copie sur le manager à jour et sans
// conflit. Le serveur revérifie
// tout, et refuse en plus un jeu installé sur un client (la raison s'affiche dans le résultat).
export function archiveReason(g) {
  if (busy()) return BUSY;
  if (g.kind === "switch" || g.kind === "dossier") return "Seuls les jeux PC s'archivent";
  if (g.image) return "Image présente dans la bibliothèque";      // règle de nom du lanceur, vue par le serveur
  if (!g.reserve) return "Pas de copie sur le manager : l'y envoyer d'abord";
  if (g.conflicts?.length || g.machines.some((s) => s.action === "conflit")) return "En conflit : choisis la version à garder avec « Départager… »";
  const ahead = g.machines.find((s) => s.action === "remonter");
  if (ahead) return `Copie plus récente sur ${ahead.name} : l'envoyer au manager d'abord`;
  return "";
}

export const machineName = (id) => sv.machines.find((m) => m.id === id)?.name ?? id;

export const names = (ids) => ids.map(machineName).join(", ");

export const reachableIds = () => sv.machines.filter((m) => m.ok).map((m) => m.id);

const targetIds = () => reachableIds().filter((id) => !sv.unchecked.has(id));

export const pushTargets = () => targetIds().filter((id) => id !== sv.source);

export const stateOf = (g, id) => g.machines.find((s) => s.id === id);

export const suggestedOf = (g) => g.machines.find((s) => s.state === "plus avancée");   // la suggérée (la plus lourde)

export const presentIn = (g) => g.machines.filter((s) => PRESENT_STATES.has(s.state));

// Un client sans le jeu (« absente » : stockage plus petit, jeu pas installé) n'est pas une
// différence : Sync ne vise que les clients « en retard ». L'installer : menu « … ».
export const lateIn = (g) => g.machines.filter((s) => s.state === "en retard").map((s) => s.id);

const absentIn = (g) => reachableIds().filter((id) => (stateOf(g, id)?.state ?? "absente") === "absente");

// Différences : une au moins est en retard.

// Source par défaut d'un jeu : la suggérée, sinon un client qui l'a (seul ou identique)
const sourceOf = (g) => suggestedOf(g) || presentIn(g).find((s) => reachableIds().includes(s.id));

// Le manager a déjà la version du client `s` (même empreinte, casse ignorée) : rien à copier
const inManager = (g, s) => Boolean(g.reserve?.fingerprint && s?.fingerprint
  && g.reserve.fingerprint.toLowerCase() === s.fingerprint.toLowerCase());

// Jeu à copier vers le manager depuis `source` (un client ou AUTO) : une version qu'il n'a pas encore
const pullNeeded = (g, source) => {
  const from = source === AUTO ? sourceOf(g) : stateOf(g, source);
  return Boolean(from && from.fingerprint && !inManager(g, from));
};

export const osIcon = (key, cls = "") => icon(OS_ICONS.includes(key) || key === "server" ? key : "linux", cls);

// `refresh` : interroge aussi un client resté muet il y a moins de 30 s
export async function loadSaves({ refresh = false, chained = false } = {}) {
  if (!connected()) return;
  const seq = ++sv.seq;               // seule la dernière lecture compte
  paintSavesView();
  try {
    const [status, listed, archived] = await Promise.all([api(`/api/saves/status${refresh ? "?refresh=true" : ""}`), api("/api/saves/machines"),
      api("/api/saves/archives").catch(() => null)]);
    if (seq !== sv.seq) return;
    if (archived) sv.archives = archived.archives;
    const kinds = new Map(listed.machines.map((m) => [m.id, m]));
    sv.machines = status.machines.map((m) => ({ ...(kinds.get(m.id) || {}), ...m }));
    sv.games = status.games;
    sv.loaded = true;
    sv.error = "";
    sv.selected = new Set([...sv.selected].filter((g) => sv.games.some((x) => x.game === g)));
    if (sv.source !== AUTO && sv.source !== RESERVE && !reachableIds().includes(sv.source)) sv.source = AUTO;
  } catch (error) {
    if (seq !== sv.seq) return;
    sv.error = error.message;
  }
  paintSavesView();
  paintSettingsClients();
  if (!$("main").hidden) renderLibrary();      // colonne Synchro et pastilles des images
  if (state.current && state.tab === "saves") paintSaves();   // fiche ouverte sur l'onglet Sauveg.
  loadActivity();                              // jeux en cours et manettes relus chez les agents
  if (!chained && !sv.error && inst.loaded && linksDiffer(sv.machines, inst.machines)) loadInstall({ chained: true });
}

// Vue Sauvegardes : le client choisi en haut de page (state.client), ou « Toutes », filtre la liste.
// Chaque ligne montre la synchro de ce client (ou de l'ensemble) et une seule action.
const SYNC_LABEL = { ok: "À jour", send: "À envoyer", get: "À récupérer", conflict: "Conflit", none: "Non partagée",
  absent: "Absente", off: "Hors ligne" };

const SYNC_ICON = { ok: "check", send: "arrow", get: "arrow", conflict: "alert", none: "info", absent: "info", off: "wifi" };

const CONFLICT_TITLE = "Modifiée sur le client et sur le manager depuis leur dernier échange : les deux versions sont gardées, choisis celle à conserver";

// Client choisi en haut de page, ou null pour « Toutes »
export const scopeMachine = () => (connected() && state.client !== "all" ? sv.machines.find((m) => m.id === state.client) : null) ?? null;

// Copie affichée pour un jeu : la plus récente entre celle du client choisi (ou des clients
// joignables) et celle du manager. `where` nomme son origine.
function copyOf(g, scope) {
  const reach = reachableIds();
  const cands = g.machines.filter((s) => (scope ? s.id === scope.id : reach.includes(s.id)) && PRESENT_STATES.has(s.state) && s.newest)
    .map((s) => ({ t: s.newest, size: s.size, where: s.name }));
  if (g.reserve?.newest) cands.push({ t: g.reserve.newest, size: g.reserve.size, where: g.reserve.source || "" });
  return cands.sort((a, b) => b.t - a.t)[0] ?? null;
}

// « aujourd'hui, 00:06 » · « hier » · « 12/11 »
export function dayText(t) {
  const d = new Date(t * 1000), now = new Date();
  const days = Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate())
    - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
  if (days === 0) return `aujourd'hui, ${d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}`;
  if (days === 1) return "hier";
  return d.toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit" });
}

// Synchro d'un jeu d'après la décision du backend (`action` de chaque client) : kind (ok, send, get,
// conflict, none, absent, off), et le bouton de la ligne (button ; act : action). Un client qui n'a pas
// le jeu n'est jamais servi par défaut : son installation se fait dans le menu de la ligne.
export function syncOf(g, scope) {
  const reach = reachableIds();
  const conflict = { kind: "conflict", title: CONFLICT_TITLE, button: "Départager…", act: () => openResolve(g) };
  const ids = scope ? [scope.id] : reach;
  const mine = g.machines.filter((s) => ids.includes(s.id));
  if (scope && !scope.ok) return { kind: "off", title: `${scope.name} est hors ligne : rien ne peut être envoyé avant son retour` };
  if (g.conflicts?.length || mine.some((s) => s.action === "conflit")) return conflict;
  const up = mine.filter((s) => s.action === "remonter").sort((a, b) => (b.newest || 0) - (a.newest || 0))[0];
  if (up) {
    return { kind: "send", title: `${up.name} est en avance sur le manager : sa copie remonte au manager`, button: "Envoyer au manager", act: () => pullGames([g], up.id) };
  }
  const down = mine.filter((s) => s.action === "descendre").map((s) => s.id);
  if (down.length) {
    return { kind: "get", title: `${names(down)} ${down.length > 1 ? "sont en retard" : "est en retard"} sur le manager : ${down.length > 1 ? "ils reçoivent" : "il reçoit"} sa version`,
      button: "Récupérer du manager", act: () => pushManager(g, down) };
  }
  if (scope && (stateOf(g, scope.id)?.state ?? "absente") === "absente") {
    const holders = reach.filter((id) => id !== scope.id && onMachine(g, id)).length;
    return holders ? { kind: "absent", title: `Pas de sauvegarde de ce jeu sur ${scope.name} : l'installer depuis le menu de la ligne` }
      : { kind: "none", title: `Pas de sauvegarde de ce jeu sur ${scope.name}, ni sur un autre client joignable` };
  }
  const places = reach.filter((id) => onMachine(g, id)).length + (g.reserve ? 1 : 0);
  if (places <= 1) return { kind: "none", title: "Une seule copie : aucun autre client ne la partage" };
  return { kind: "ok", title: scope ? `${scope.name} a la version du manager` : "Toutes les copies sont à jour" };
}

// Le jeu est présent sur ce client : une copie, quel que soit son état. « absente » (pas de copie)
// ne compte pas ; « injoignable » (client hors ligne) reste compté, la copie est connue à la dernière synchro.
const presentOn = (g, id) => (stateOf(g, id)?.state ?? "absente") !== "absente";

// Lignes du client choisi (ou de toutes) : jeux avec une copie sur un client joignable ou sur le manager.
// Hors ligne, seule la copie du manager est connue (dernière synchro). Client choisi : seulement les jeux
// présents sur lui (les lignes « Absente » ne sont pas listées ; l'installer se fait depuis le menu d'un jeu).
function svBase(scope) {
  const reach = reachableIds(), offline = Boolean(scope && !scope.ok);
  return sv.games.filter((g) => (offline ? Boolean(g.reserve) : Boolean(g.reserve) || reach.some((id) => onMachine(g, id))))
    .filter((g) => !scope || presentOn(g, scope.id))
    .map((g) => ({ g, sync: syncOf(g, scope), copy: copyOf(g, scope),
      // Dernière synchro : du client choisi, sinon du jeu (la plus récente)
      synced: (scope ? stateOf(g, scope.id)?.synced : g.synced_at) || 0 }));
}

// Valeur de tri d'une ligne ; à égalité, le nom
const SORTERS = { size: (r) => r.copy?.size || 0, played: (r) => r.copy?.t || 0, synced: (r) => r.synced };
const byName = (a, b) => gameLabel(a.g).localeCompare(gameLabel(b.g), "fr", { numeric: true, sensitivity: "base" });

// Pastille « À traiter » active, plateforme, recherche ; tri de la colonne choisie
function svVisible(base) {
  const q = $("s-search").value.trim().toLowerCase();
  const { key, dir } = sv.sort, value = SORTERS[key];
  // Noms des images de chaque jeu (la ligne porte la clé) : « Split Fiction » trouve splitfiction
  const shown = new Map();
  if (q) for (const i of state.items) shown.set(gameOfItem(i), `${shown.get(gameOfItem(i)) || ""}\n${i.name.toLowerCase()}`);
  return base.filter((r) => (!q || r.g.game.toLowerCase().includes(q) || gameLabel(r.g).toLowerCase().includes(q)
      || (shown.get(r.g.game) || "").includes(q))
    && (!sv.platform || sectionOf(r.g) === sv.platform)
    && (sv.todo !== "conflict" || r.sync.kind === "conflict")
    && sv.todo !== "archives"
    && (sv.todo !== "sync" || r.sync.kind === "send" || r.sync.kind === "get"))
    .sort((a, b) => (value ? dir * (value(a) - value(b)) : 0) || (value ? byName(a, b) : dir * byName(a, b)));
}

// Filtre Plateforme (comme les filtres des Images) : seulement s'il y a plusieurs plateformes
function paintPlatformFilter(base) {
  const keys = [...new Set(base.map((r) => sectionOf(r.g)))]
    .sort((a, b) => sectionRank(a) - sectionRank(b) || sectionTitle(a).localeCompare(sectionTitle(b), "fr"));
  if (sv.platform && !keys.includes(sv.platform)) sv.platform = "";
  const options = keys.map((k) => [k, null, "", sectionTitle(k), base.filter((r) => sectionOf(r.g) === k).length]);
  $("s-filters").replaceChildren(...(keys.length > 1 || sv.platform ? [filterDropdown({
    label: "Plateforme", all: "Toutes les plateformes", total: base.length, options, value: sv.platform,
    onChoose: (value) => { sv.platform = value; storage.set(PLATFORM_KEY, value); paintSvList(); } })] : []));
}

let svSig = null;           // client, pastille et recherche : les lignes entrent en cascade

function paintSvList() {
  const scope = scopeMachine(), base = svBase(scope), visible = svVisible(base);
  const total = base.reduce((n, r) => n + (r.copy?.size || 0), 0);
  // En-tête comme Images : « N sauvegardes » (« sur <client> » s'il est choisi), la taille seule ;
  // hors ligne, les tailles viennent de la copie du manager (dernière synchro), dit l'infobulle
  $("sv-count").textContent = `${plural(base.length, GAMES)} sauvegardé${base.length > 1 ? "s" : ""}`;
  $("sv-size").textContent = base.length ? ` · ${bigSize(total, 2)}` : "";
  $("sv-size").title = !scope ? "Sur tous les clients" : scope.ok ? `Sur ${scope.name}` : `${scope.name} hors ligne : tailles à sa dernière synchro`;
  $("sv-client").hidden = !scope;
  if (scope) $("sv-client").replaceChildren(el("span", { className: `dot ${linkOf(scope).key}`, ariaHidden: "true" }), el("span", { textContent: scope.name }));
  const off = Boolean(scope && !scope.ok);
  $("sv-offline").hidden = !off;
  $("sv-offline").replaceChildren(...(off ? [icon("wifi"), el("span", { textContent: `${scope.name} est ${linkText(scope)} : sauvegardes connues à sa dernière synchro. ${linkOf(scope).key === "away" ? "Il se synchronise de lui-même (sortie de jeu, réveil) ; le manager ne peut rien lui envoyer d'ici." : "Rien ne peut être envoyé avant son retour."}` })] : []));

  const conflicts = base.filter((r) => r.sync.kind === "conflict").length;
  const syncs = base.filter((r) => r.sync.kind === "send" || r.sync.kind === "get").length;
  paintBand(base, conflicts, syncs);
  if (sv.todo === "sync" && !syncs) sv.todo = "";
  paintSeg(base.length, conflicts, syncs);
  setUnavailable($("sv-sync-all"), busy() ? BUSY : syncPlan(base.map((r) => r.g)).count ? "" : NOTHING_TO_SYNC);
  const archivesView = sv.todo === "archives";
  $("s-list").hidden = archivesView || sv.layout === "grid";
  $("s-grid").hidden = archivesView || sv.layout !== "grid";
  $("s-visible").hidden = visible.length === base.length || archivesView;
  $("s-visible").textContent = `${countLabel(visible.length, base.length)} affichés`;

  const sig = [scope?.id ?? "all", sv.todo, sv.platform, sv.sort.key, sv.sort.dir, $("s-search").value.trim()].join("|");
  const enter = sig !== svSig;
  svSig = sig;
  const all = selectAllBox(visible.map((r) => r.g.game), sv.selected, () => { paintSvList(); paintSelection(); });
  // En-têtes triables, comme dans Images ; une date se trie d'abord de la plus récente
  const head = sortHeader(sv.sort, (sort) => { sv.sort = sort; storage.set(SORT_KEY, JSON.stringify(sort)); paintSvList(); });
  const sortBtn = (key, label, cls = "", first = 1, ico = "") => head(key, label, cls, { first, ico,
    title: key === "synced" ? "Trier par dernière synchro : ce qui a changé récemment" : `Trier par ${label.toLowerCase()}` });
  // Jeu, État, Taille, Présente sur, Synchro, actions ; en-têtes en icône et nom
  $("s-thead").replaceChildren(all, sortBtn("name", "Jeu"), headLabel("shield", "État", "c-state"), sortBtn("size", "Taille", "c-size r", -1, "drive"),
    headLabel("monitor", "Présente sur", "c-inst"), sortBtn("synced", "Synchro", "c-sync", -1, "refresh"), el("span"));
  paintPlatformFilter(base);

  const images = imageIds();
  const grid = sv.layout === "grid";
  paintLayout();
  if (archivesView) { $("s-list").hidden = $("s-grid").hidden = true; }
  if (grid) {
    $("s-grid").replaceChildren(...visible.map((r) => svCard(r, images)));
    if (!visible.length) $("s-grid").append(el("div", { className: "fcard-empty" }, base.length
      ? emptyState("search", "Aucun jeu pour ces filtres", "Élargir la recherche ou retirer le filtre.")
      : emptyState("save", "Aucune sauvegarde", "Les clients associés n'ont aucune sauvegarde de partie.")));
    $("s-rows").replaceChildren();
    return;
  }
  $("s-grid").replaceChildren();
  const rows = visible.map((r) => svListRow(r, enter, images));
  if (!visible.length) rows.push(el("div", { className: "svempty" }, base.length
    ? emptyState("search", "Aucun jeu pour ces filtres", "Élargir la recherche ou retirer le filtre.")
    : emptyState("save", "Aucune sauvegarde", "Les clients associés n'ont aucune sauvegarde de partie.")));
  $("s-rows").replaceChildren(...stagger(rows));
}

// Bandeau d'état global : tout est à jour (vert), à synchroniser (accent) ou en conflit (orange) ; nombre de
// conflits, dernière synchro
function paintBand(base, conflicts, syncs) {
  const band = $("sv-band");
  band.hidden = !base.length;
  if (band.hidden) return;
  const last = Math.max(0, ...base.map((r) => r.synced || 0));
  const [tone, iconName, text] = conflicts ? ["warn", "alert", `${conflicts} conflit${conflicts > 1 ? "s" : ""} à départager`]
    : syncs ? ["accent", "sync", `${syncs} jeu${syncs > 1 ? "x" : ""} à synchroniser`] : ["ok", "check", "Tout est à jour"];
  band.className = `sv-band ${tone}`;
  band.replaceChildren(el("span", { className: "band-ic" }, icon(iconName)), el("b", { textContent: text }),
    el("span", { className: "band-fact", title: "Conflits" }, icon("x", "xs"), el("span", { textContent: String(conflicts) })),
    el("span", { className: "band-fact", title: last ? `Dernière synchro le ${when(last)}` : "Jamais synchronisé" }, icon("refresh", "xs"),
      el("span", { textContent: last ? ago(last) : "jamais" })));
}

// Segments : Toutes, À synchroniser (s'il y en a), Conflits, Archives
function paintSeg(total, conflicts, syncs) {
  const seg = (key, iconName, label, n, disabled = false) => {
    const b = el("button", { type: "button", role: "radio", className: sv.todo === key ? "on" : "", "aria-checked": String(sv.todo === key),
      title: label, "aria-label": `${label} (${n})`, disabled }, icon(iconName, "sm"), el("span", { textContent: String(n) }));
    b.onclick = () => { sv.todo = key; paintSvList(); paintArchives(); };
    return b;
  };
  $("sv-seg").replaceChildren(seg("", "list", "Toutes", total),
    syncs ? seg("sync", "sync", "À synchroniser", syncs) : "",
    seg("conflict", "x", "Conflits", conflicts),
    seg("archives", "history", "Archives", sv.archives.length, !sv.archives.length));
}

// Ouvre la fiche de l'image du jeu (onglet Images)
const openImage = (id) => { showView("images"); openDetail(id); };

// Une ligne : case, vignette et jeu, taille, dernière partie, synchro et son bouton, menu « ⋯ »
function svListRow({ g, sync, copy, synced }, enter, images) {
  const scope = scopeMachine();
  const selected = sv.selected.has(g.game);
  const img = images.get(g.game);
  const box = el("input", { type: "checkbox", checked: selected, title: "Sélectionner" });
  box.onclick = (event) => event.stopPropagation();
  const more = el("button", { type: "button", className: "iconbtn bare sm", title: "Autres actions", "aria-label": `Autres actions pour ${gameLabel(g)}`, "aria-haspopup": "menu", "aria-expanded": "false" },
    icon("more", "sm"));
  const wrap = el("div", { className: "dd end sv-more" }, more);
  more.onclick = (event) => { event.stopPropagation(); openMenuNode(wrap, rowItems(g)); };
  const primary = sync.button ? el("button", { type: "button", className: "iconbtn bare sm sv-act", title: sync.button, "aria-label": `${sync.button} : ${gameLabel(g)}`, disabled: busy() },
    icon(sync.kind === "conflict" ? "alert" : "sync", "sm")) : null;
  if (primary) {
    primary.onclick = (event) => {
      event.stopPropagation();
      sync.act();
    };
  }
  // Nom et vignette : ouvrent la fiche de l'image ; sans image dans la bibliothèque, ils ne le sont pas
  const thumb = saveThumb(g, img);
  const name = gameLabel(g);
  const nameNode = img
    ? el("button", { type: "button", className: "n sv-open", textContent: name, title: `Ouvrir la fiche de l'image · ${name}` })
    : el("span", { className: "n", textContent: name, title: NO_IMAGE });
  if (img) {
    nameNode.onclick = (event) => { event.stopPropagation(); openImage(img); };
    thumb.classList.add("sv-open");
    thumb.title = `Ouvrir la fiche de l'image · ${name}`;
    thumb.onclick = (event) => { event.stopPropagation(); openImage(img); };
  } else {
    thumb.title = NO_IMAGE;
  }
  const whenText = copy ? [dayText(copy.t), copy.where && copy.where !== scope?.name ? `sur ${copy.where}` : ""].filter(Boolean).join(", ") : "";
  const stateTip = sync.title + (g.check ? " · la plus lourde n'est pas la plus récente : à vérifier" : "");
  // Présente sur : une tuile par client qui a une copie
  const on = presentIn(g).filter((st) => sv.machines.some((m) => m.id === st.id));
  const row = el("div", { className: `grow item${selected ? " selected" : ""}${enter ? " enter" : ""}` },
    box,
    el("div", { className: "iname" }, thumb, el("div", { className: "t" }, nameNode), ...consoleMark(g)),
    el("span", { className: `sv-state c-state ${sync.kind}`, title: `${SYNC_LABEL[sync.kind]} : ${stateTip}`, role: "img", ariaLabel: SYNC_LABEL[sync.kind] },
      icon(SYNC_ICON[sync.kind], "sm")),
    el("span", { className: "gsize c-size", textContent: copy ? size(copy.size) : "", title: whenText ? `Dernière partie : ${whenText}` : "" }),
    el("span", { className: "c-inst" }, ...on.map((st) => el("span", { className: "inst-logo", title: st.name, role: "img", ariaLabel: st.name },
      osIcon(sv.machines.find((m) => m.id === st.id)?.icon, "sm")))),
    el("span", { className: "sv-ago c-sync", textContent: synced ? ago(synced) : "jamais", title: synced ? `Dernière synchro le ${when(synced)}` : "Jamais synchronisé" }),
    el("span", { className: "sv-acts" }, primary, wrap));
  row.dataset.id = g.game;
  // Clic sur la ligne : la fiche du jeu, comme dans Images ; la case coche la ligne
  if (sv.current === g.game) row.classList.add("current");
  row.onclick = (event) => {
    if (event.target.closest("button, input")) return;
    openSave(g.game);
  };
  box.onchange = () => {
    box.checked ? sv.selected.add(g.game) : sv.selected.delete(g.game);
    row.classList.toggle("selected", box.checked);
    paintSelection();
  };
  return row;
}

// Jaquette d'un jeu (vue « Jaquettes ») : affiche, case de sélection, pastille de synchro ; clic : sa fiche
function svCard({ g, sync, synced }, images) {
  const img = images.get(g.game);
  const box = el("input", { type: "checkbox", checked: sv.selected.has(g.game), title: "Sélectionner", "aria-label": `Sélectionner ${gameLabel(g)}` });
  box.onclick = (event) => event.stopPropagation();
  box.onchange = () => {
    box.checked ? sv.selected.add(g.game) : sv.selected.delete(g.game);
    card.classList.toggle("selected", box.checked);
    paintSelection();
  };
  const badge = el("span", { className: `sv-badge ${sync.kind}`, title: `${SYNC_LABEL[sync.kind]} · ${sync.title}` }, icon(SYNC_ICON[sync.kind], "xs"));
  const card = el("div", { className: `gcard sv-card${sv.selected.has(g.game) ? " selected" : ""}${sv.current === g.game ? " current" : ""}` },
    el("div", { className: "gart" }, saveThumb(g, img, "gcover", "poster"), box, badge),
    el("div", { className: "meta" }, el("div", { className: "n", textContent: gameLabel(g), title: gameLabel(g) }),
      el("div", { className: "sub" }, el("span", { className: `sync-mini ${sync.kind}`, textContent: SYNC_LABEL[sync.kind] }),
        ...consoleMark(g), el("span", { textContent: synced ? ago(synced) : "jamais", title: synced ? `Dernière synchro le ${when(synced)}` : "Jamais synchronisé" }))));
  card.dataset.id = g.game;
  card.onclick = () => openSave(g.game);
  return card;
}

export function paintSavesView() {
  paintClients();
  const none = sv.loaded && sv.machines.length === 0;
  // Compteur de l'onglet : comme les pastilles « À traiter » (client choisi, ou tous)
  const kinds = svBase(scopeMachine()).map((r) => r.sync.kind);
  const conflicts = kinds.filter((k) => k === "conflict").length, syncs = kinds.filter((k) => k === "send" || k === "get").length;
  // Onglet secondaire : le compteur ne signale que les conflits (la synchro courante se fait dans Images)
  $("count-saves").textContent = conflicts || "";
  $("count-saves").title = [conflicts ? `${conflicts} conflit${conflicts > 1 ? "s" : ""} à départager` : "", syncs ? `${syncs} à synchroniser` : ""].filter(Boolean).join(", ");
  $("s-loading").hidden = sv.loaded || Boolean(sv.error);
  $("s-error").replaceChildren(...(sv.error ? [notice("err", sv.error)] : []));
  $("s-empty").hidden = !none;
  $("s-body").hidden = !sv.loaded || none;
  $("sv-head").hidden = $("sv-toolbar").hidden = $("s-body").hidden;
  if ($("s-body").hidden) $("sv-band").hidden = true;
  if (!$("s-body").hidden) {
    paintSvList();
    paintStatus();
    paintArchives();
  }
  paintSaveDetail();
  paintSelection();
}

// Section « Archives » sous la liste : un jeu archivé par ligne (date, taille, origine, clients où
// l'effacement reste à faire) et « Supprimer l'archive ». Cachée sans archive.
const ORIGIN_TEXT = { auto: "automatique", automatique: "automatique", manuel: "manuel" };

function paintArchives() {
  // `game` : la clé (identifiant des appels) ; `label` : le nom affiché, jamais la clé
  const list = [...sv.archives].sort((a, b) => archiveLabel(a).localeCompare(archiveLabel(b), "fr", { numeric: true, sensitivity: "base" }));
  // Segment « Archives » : la liste des jeux laisse la place aux archives
  $("sv-archives").hidden = !list.length || sv.todo !== "archives";
  $("sv-archives-size").textContent = list.length ? `${list.length} · ${bigSize(list.reduce((n, a) => n + a.size, 0))}` : "";
  $("sv-archive-rows").replaceChildren(...list.map((a) => {
    const remove = el("button", { className: "btn bare sm sv-danger", title: `Supprimer définitivement l'archive de ${archiveLabel(a)}` },
      icon("trash", "sm"), "Supprimer l'archive");
    setUnavailable(remove, busy() ? BUSY : "");
    remove.onclick = () => deleteArchive(a.game, archiveLabel(a));
    const pending = a.pending.length
      ? el("span", { className: "sv-archive-pending", textContent: `Effacement à faire sur ${names(a.pending)}`,
        title: "Ces clients étaient injoignables : leur copie sera effacée à leur retour" })
      : null;
    return el("div", { className: "sv-archive-row" },
      icon("archive", "sm"),
      el("span", { className: "sv-archive-name" }, el("b", { textContent: archiveLabel(a), title: archiveLabel(a) }),
        el("small", { textContent: [a.archived_at ? `le ${when(a.archived_at)}` : "", size(a.size), ORIGIN_TEXT[a.origin] || a.origin].filter(Boolean).join(" · ") }),
        ...(pending ? [pending] : [])),
      remove);
  }));
}

// Vignette d'une ligne : illustration de l'image (jeu PC de la bibliothèque, comme la vue Images),
// jaquette du gamelist.xml de Batocera (jeu Switch, /api/saves/art), sinon initiales.
const svArt = { cache: new Map(), done: new Map() };

function saveThumb(g, imgId, className = "thumb sv-thumb", source = "image") {
  const node = el("span", { className, "aria-hidden": "true" });
  const item = imgId ? state.byId.get(imgId) : null;
  if (item) {
    node.dataset.id = item.id;          // showArt vérifie que la vignette est toujours celle de l'image
    showArt(node, item, source);
    return node;
  }
  if (g.kind === "switch" && svArt.done.has(g.game)) {
    const a = svArt.done.get(g.game);
    a ? putArt(node, a, false) : paintInitials(node, gameLabel(g));
    return node;
  }
  paintInitials(node, gameLabel(g));
  if (g.kind === "switch") {
    if (!svArt.cache.has(g.game)) {
      svArt.cache.set(g.game, fetch(`/api/saves/art?game=${encodeURIComponent(g.game)}`, { headers: { "x-wsfs-token": storage.get("wsfs-token") || "" } })
        .then(async (r) => r.ok ? { url: URL.createObjectURL(await r.blob()), kind: r.headers.get("X-Art-Kind") || "es" } : null)
        .catch(() => null)
        .then((a) => { svArt.done.set(g.game, a); return a; }));
    }
    svArt.cache.get(g.game).then((a) => { if (a) putArt(node, a, true); });
  }
  return node;
}

// Menu « … » d'une ligne : une action impossible reste visible, grisée, avec sa raison
function rowItems(g) {
  const busyReason = busy() ? BUSY : "";
  const reach = reachableIds(), top = sourceOf(g), scope = scopeMachine();
  // Depuis un client qui a le jeu vers les autres qui l'ont dans une autre version
  const others = (s) => presentIn(g).filter((o) => o.id !== s.id && o.fingerprint !== s.fingerprint && reach.includes(o.id)).map((o) => o.id);
  const img = imageIds().get(g.game);
  // Copie envoyée au manager : celle du client choisi, sinon la plus récente des clients joignables
  const from = scope ? (reach.includes(scope.id) ? stateOf(g, scope.id) : null)
    : g.machines.filter((s) => reach.includes(s.id) && PRESENT_STATES.has(s.state)).sort((a, b) => (b.newest || 0) - (a.newest || 0))[0];
  const fromOk = from && PRESENT_STATES.has(from.state);
  const item = (label, iconName, reason, action, danger = false) => setUnavailable(menuItem(label, iconName, action, { danger }), reason);
  const conflict = Boolean(g.conflicts?.length || g.machines.some((s) => s.action === "conflit"));
  // En conflit, une copie ne remplace une autre qu'en passant par Départager (les deux y sont comparées)
  const held = busyReason || (conflict ? "En conflit : choisis la version à garder avec « Départager… »" : "");
  return [
    item("Ouvrir la fiche de l'image", "image", img ? "" : NO_IMAGE, () => openImage(img)),
    ...(conflict ? [item("Départager…", "alert", busyReason, () => openResolve(g))] : []),
    item("Envoyer au manager", "save", held || (!fromOk ? "Aucune copie sur un client joignable" : inManager(g, from) ? "Le manager a déjà cette version" : ""),
      () => pullGames([g], from.id)),
    item("Récupérer du manager", "server", held || (!g.reserve ? "Pas de copie sur le manager"
      : !reachManagerTargets(g).length ? "Aucun client joignable n'a une autre version" : ""), () => pushReserve(g)),
    ...presentIn(g).filter((s) => reach.includes(s.id) && others(s).length)
      .map((s) => item(`Copier de ${s.name} vers ${names(others(s))}`, "arrow", held, () => pushFrom(g, s.id, others(s)))),
    // Installer sur un client qui n'a pas le jeu : choix explicite, jamais par défaut
    ...(top ? absentIn(g).map((id) => item(`Installer sur ${machineName(id)} (depuis ${top.name})`, "arrow", busyReason, () => pushFrom(g, top.id, [id]))) : []),
    item("Archiver…", "archive", archiveReason(g), () => openSaveArchive([g])),
    item("Supprimer…", "trash", busyReason, () => openSaveDelete([g]), true),
  ];
}

// ------------------------------------------------------------------ fiche d'un jeu
// Même gabarit que la fiche d'une image : en-tête (jaquette, nom, ligne d'état), actions du jeu (celle que
// propose la synchro, la fiche de l'image), puis Clients et Manager avec, sur chaque ligne, les actions qui
// la concernent en icônes (pas de menu : la fiche sert à voir d'un coup ce qui peut être fait), et Conflit.

// Bouton qui a lancé l'opération en cours : son icône travaille en boucle jusqu'à la fin (la fiche est
// redessinée pendant l'opération, d'où la clé gardée dans sv.opAct). Après l'image d'arrêt posée par aicon().
function working(button, key) {
  if (!sv.op || sv.opAct !== key) return;
  button.classList.add("is-busy");
  button.setAttribute("aria-busy", "true");
  requestAnimationFrame(() => busyIcons(button, true));
}

// ------------------------------------------------------------------ dans Images (l'essentiel)
// Ligne d'Images → son jeu dans l'état des sauvegardes (mode connecté, état lu), sinon null
export const saveGameOf = (i) => (connected() && sv.loaded ? sv.games.find((g) => g.game === gameOfItem(i)) ?? null : null);

// Synchro d'une ligne d'Images pour le client choisi en haut (ou tous) : { g, sync, synced } ou null
export function syncOfItem(i) {
  const g = saveGameOf(i);
  if (!g) return null;
  const scope = scopeMachine();
  return { g, sync: syncOf(g, scope), synced: (scope ? stateOf(g, scope.id)?.synced : g.synced_at) || 0 };
}

// État d'une copie sur un client, en texte : « En retard · 21 Ko · partie hier »
function clientState(g, m) {
  const s = stateOf(g, m.id);
  if (!m.ok || s?.state === "injoignable") return ["Hors ligne", "idle", ""];
  if (!s || s.state === "absente") return ["Pas de copie", "idle", ""];
  const [text, tone] = STATE_TEXT[s.action] || ["Présente", ""];
  const facts = PRESENT_STATES.has(s.state)
    ? [size(s.size), s.newest ? `partie ${dayText(s.newest)}` : "", s.synced ? `synchro ${ago(s.synced)}` : ""].filter(Boolean).join(" · ") : "";
  return [text, tone, facts];
}

// Lignes d'infobulle : un client par ligne, puis la copie du manager
export function syncTipLines(g) {
  const lines = sv.machines.map((m) => { const [text, , facts] = clientState(g, m); return `${m.name} : ${text}${facts ? ` · ${facts}` : ""}`; });
  lines.push(g.reserve ? `Manager : ${size(g.reserve.size)}${g.reserve.newest ? ` · partie ${dayText(g.reserve.newest)}` : ""}` : "Manager : pas de copie");
  return lines;
}

// Colonne Synchro d'Images : icône et libellé de l'état, temps depuis la dernière synchro dessous (comme la vue
// Sauvegardes), détail par client en infobulle ; vide sans sauvegarde partagée
export function syncCell(i) {
  const r = syncOfItem(i);
  if (!r) return el("span", { className: "c-sync" });
  const { g, sync, synced } = r;
  const node = el("span", { className: `c-sync ${sync.kind}` },
    el("span", { className: "sync-lbl" }, icon(SYNC_ICON[sync.kind], "sm"), el("span", { textContent: SYNC_LABEL[sync.kind] })),
    el("span", { className: "sync-ago", textContent: synced ? ago(synced) : "jamais synchronisé" }));
  return withTip(node, sync.title, [...syncTipLines(g), synced ? `Dernière synchro : ${when(synced)}` : "Jamais synchronisé"], false);
}

// Colonne Sauvegarde d'Images : l'état en icône (coche verte à jour, alerte en conflit, flèche à envoyer ou à
// récupérer) et la taille de la copie, puis la dernière synchro ; détail par client en infobulle.
// Sans copie partagée : la taille locale seule ; jamais lancé : vide.
const SAVE_TONE = { ok: "t-ok", conflict: "t-warn", send: "t-accent", get: "t-accent", off: "t-off", none: "t-off", absent: "t-off" };

export function saveCell(i) {
  const r = syncOfItem(i);
  const box = el("span", { className: "c-saves savecell" });
  if (!r) {
    if (!i.saves_present) return box;
    box.title = `Sauvegardes seules : ${size(i.saves_size)}${connected() ? " · pas de copie partagée" : ""}`;
    box.append(el("span", { className: "sv-line" }, el("span", { className: "sv-size muted", textContent: size(i.saves_size) })));
    return box;
  }
  const { g, sync, synced } = r, copy = copyOf(g, scopeMachine());
  const bytes = copy?.size ?? (i.saves_present ? i.saves_size : 0);
  box.classList.add(sync.kind);
  box.append(
    el("span", { className: "sv-line" }, el("span", { className: `sv-ic ${SAVE_TONE[sync.kind] || ""}` }, icon(SYNC_ICON[sync.kind], "sm")),
      el("span", { className: "sv-size", textContent: bytes ? size(bytes) : SYNC_LABEL[sync.kind] })),
    el("span", { className: "sv-ago" }, icon("refresh", "xs"), el("span", { textContent: synced ? ago(synced) : "jamais" })));
  return withTip(box, `Sauvegarde : ${SYNC_LABEL[sync.kind]}`, [...syncTipLines(g), synced ? `Dernière synchro : ${when(synced)}` : "Jamais synchronisé"], false);
}

// Fiche d'Images, onglet Sauveg. : un bloc par client et la copie du manager, en lecture
export function saveRowsOf(g) {
  const row = (label, stateText, tone, facts) => el("div", { className: "frow" }, el("span", { className: "k" }, label),
    el("span", { className: "v" }, el("span", { className: "svd-facts" }, el("span", { className: `svd-state ${tone}`, textContent: stateText }),
      facts ? el("span", { className: "muted", textContent: facts }) : null)), el("span"));
  const clients = sv.machines.map((m) => {
    const [text, tone, facts] = clientState(g, m);
    return row(el("span", { className: "svd-client" }, osIcon(m.icon, "sm"), el("span", { textContent: m.name, title: m.name })), text, tone, facts);
  });
  const r = g.reserve, received = r?.fetched_at ? Date.parse(r.fetched_at) / 1000 : 0;
  clients.push(row(el("span", { className: "svd-client" }, icon("server", "sm"), el("span", { textContent: "Manager" })),
    r ? "Copie" : "Pas de copie", r ? "" : "idle",
    r ? [size(r.size), r.newest ? `partie ${dayText(r.newest)}` : "", received ? `reçue ${ago(received)}` : "",
      r.archives ? `${r.archives} archive${r.archives > 1 ? "s" : ""}` : ""].filter(Boolean).join(" · ") : ""));
  return clients;
}

export const SYNC_TEXT = SYNC_LABEL;

const STATE_TEXT = { "à jour": ["À jour", ""], remonter: ["En avance", "accent"], descendre: ["En retard", "accent"],
  conflit: ["Conflit", "warn"] };

export function openSave(game) {
  sv.current = game;
  sheet().open();
  paintSvList();
  paintSaveDetail();
}

export function closeSave() {
  sv.current = null;
  sheet().close();
  markCurrent("#s-rows [data-id], #s-grid [data-id]", null);
}

function paintSaveDetail() {
  if (!sv.current) return;
  const scope = scopeMachine();
  const g = sv.games.find((x) => x.game === sv.current);
  if (!g) { closeSave(); return; }
  if (!sv.op) sv.opAct = null;          // aucune opération : la dernière action retenue est oubliée
  const sync = syncOf(g, scope), copy = copyOf(g, scope);
  const synced = (scope ? stateOf(g, scope.id)?.synced : g.synced_at) || 0;
  const img = imageIds().get(g.game);

  $("svd-cover").replaceChildren(saveThumb(g, img, "cover"));
  $("svd-title").textContent = gameLabel(g);
  $("svd-title").title = gameLabel(g);
  const PILL = { ok: "ok", conflict: "warn", send: "accent", get: "accent" };
  $("svd-status").replaceChildren(
    el("span", { className: `pill ${PILL[sync.kind] ?? ""}`, title: sync.title }, el("span", { className: "pdot", ariaHidden: "true" }), el("span", { textContent: SYNC_LABEL[sync.kind] })),
    ...(copy ? [el("span", { className: "svd-size", textContent: size(copy.size) })] : []), ...consoleMark(g));
  $("svd-status").title = synced ? `Dernière synchro le ${when(synced)}` : "Jamais synchronisé";

  // Actions en icônes : celle que propose la synchro (ou Synchroniser), restaurer une copie, la fiche de l'image
  const sqbtn = (iconName, label, fn, cls = "") => {
    const b = el("button", { type: "button", className: `sqbtn ${cls}`.trim(), title: label, "aria-label": label }, icon(iconName));
    b.onclick = fn;
    return b;
  };
  const syncHere = syncPlan([g]).count;
  const primary = sync.button ? sqbtn(sync.kind === "conflict" ? "alert" : "sync", sync.button, () => { sv.opAct = "primary"; sync.act(); }, "primary")
    : sqbtn("sync", "Synchroniser : la version la plus avancée vers les clients joignables en retard", () => syncGames([g]), "primary");
  setUnavailable(primary, busy() ? BUSY : sync.button || syncHere ? "" : "Déjà à jour : les clients joignables ont la version la plus avancée");
  working(primary, "primary");
  const restore = sqbtn("history", "Restaurer une copie : une version précédente gardée par le manager", () => openRestore(g));
  setUnavailable(restore, busy() ? BUSY : g.reserve?.archives ? "" : "Aucune version précédente gardée par le manager");
  const imageBtn = img ? sqbtn("arrow", "Ouvrir la fiche de l'image dans la Bibliothèque", () => openImage(img)) : null;
  $("svd-actions").replaceChildren(...[primary, restore, imageBtn].filter(Boolean));
  $("svd-actions").hidden = false;
  $("svd-op").replaceChildren(...(sv.op ? [el("div", { className: "notice info", role: "status" },
    el("span", { className: "spinner" }), el("span", { textContent: sv.op.text }))] : []));

  const row = (label, value, action = null) => el("div", { className: "frow" }, el("span", { className: "k", textContent: label }),
    el("span", { className: "v" }, value instanceof Node ? value : document.createTextNode(String(value))), action || el("span"));
  const card = (title, rows, link = null) => el("div", {},
    el("div", { className: "dsec-row" }, el("p", { className: "dsec", textContent: title }), link),
    el("div", { className: "dcard" }, ...rows));
  const linkBtn = (text, action) => { const b = el("button", { type: "button", className: "linklike", textContent: text }); b.onclick = action; return b; };

  // Actions d'une ligne, en icônes : seulement celles qui ont un sens ici ; pendant une opération, grisées
  const busyReason = busy() ? BUSY : "";
  const conflict = Boolean(g.conflicts?.length || g.machines.some((s) => s.action === "conflit"));
  const act = (iconName, label, fn, danger = false) => {
    const b = el("button", { type: "button", className: `iconbtn bare sm${danger ? " danger" : ""}`, title: label, "aria-label": label }, icon(iconName, "sm"));
    b.onclick = () => { sv.opAct = label; fn(); };
    setUnavailable(b, busyReason);
    working(b, label);
    return b;
  };
  const acts = (...nodes) => el("span", { className: "svd-acts" }, ...nodes.filter(Boolean));
  const reach = reachableIds(), top = sourceOf(g);
  const clientActs = (m, s) => {
    if (!m.ok || s?.state === "injoignable") return null;
    if (!s || s.state === "absente") {
      // Pas de copie : l'installer, depuis le manager s'il l'a, sinon depuis le client le plus avancé
      if (g.reserve) return acts(act("install", `Installer sur ${m.name} (version du manager)`, () => pushManager(g, [m.id])));
      return top ? acts(act("install", `Installer sur ${m.name} (depuis ${top.name})`, () => pushFrom(g, top.id, [m.id]))) : null;
    }
    const others = presentIn(g).filter((o) => o.id !== s.id && o.fingerprint !== s.fingerprint && reach.includes(o.id)).map((o) => o.id);
    return acts(
      !conflict && !inManager(g, s) ? act("save", `Envoyer la copie de ${m.name} au manager`, () => pullGames([g], m.id)) : null,
      !conflict && s.action === "descendre" && g.reserve ? act("install", `Récupérer la version du manager sur ${m.name}`, () => pushManager(g, [m.id])) : null,
      !conflict && others.length ? act("sync", `Copier de ${m.name} vers ${names(others)}`, () => pushFrom(g, m.id, others)) : null,
      act("trash", `Supprimer la sauvegarde de ${m.name}…`, () => openSaveDelete([g], m.id), true));
  };

  // Clients : icône et pastille d'état, nom et dernière synchro (ou hors ligne), coche ou croix ; détail et actions
  const clientRows = sv.machines.map((m) => {
    const s = stateOf(g, m.id);
    const offline = !m.ok || s?.state === "injoignable";
    const has = !offline && s && PRESENT_STATES.has(s.state);
    const late = has && ["descendre", "conflit"].includes(s.action);
    const sub = offline ? linkText(m) : has ? (s.synced ? ago(s.synced) : "jamais synchronisé") : "pas de copie";
    return el("div", { className: "svd-mrow" },
      el("span", { className: "cli-ico big" }, osIcon(m.icon), el("span", { className: `dot ${linkOf(m).key}`, ariaHidden: "true" })),
      el("span", { className: "svd-mname" }, el("b", { textContent: m.name }), el("small", { textContent: sub })),
      clientActs(m, s) || "",
      el("span", { className: `svd-mark ${has && !late ? "ok" : late ? "warn" : "off"}`, role: "img",
        ariaLabel: has ? (late ? "En retard ou en conflit" : "À jour") : offline ? "Hors ligne" : "Pas de copie",
        title: has ? [STATE_TEXT[s.action]?.[0] || "Présente", size(s.size), s.newest ? `partie ${dayText(s.newest)}` : ""].filter(Boolean).join(" · ") : sub },
        icon(has ? (late ? "alert" : "check") : "x", "sm")));
  });

  // Manager : la copie de référence, d'où elle vient, quand elle a été reçue, versions archivées
  const r = g.reserve;
  const received = r?.fetched_at ? Date.parse(r.fetched_at) / 1000 : 0;
  const managerRows = r ? [
    row("Taille", size(r.size)),
    ...(r.newest ? [row("Dernière partie", dayText(r.newest))] : []),
    ...(received ? [row("Reçue", el("span", { textContent: ago(received), title: when(received) }))] : []),
    ...(r.source ? [row("Venue de", r.source)] : []),
    row("Archives", r.archives ? `${r.archives} version${r.archives > 1 ? "s" : ""} précédente${r.archives > 1 ? "s" : ""}` : "aucune"),
  ] : [row("Copie", el("span", { className: "faint", textContent: "aucune : le manager n'a pas encore reçu ce jeu" }))];

  // Manager : envoyer sa version aux clients joignables qui en ont une autre, supprimer sa copie
  const managerActs = r ? acts(
    !conflict && reachManagerTargets(g).length ? act("install", `Envoyer la version du manager à ${names(reachManagerTargets(g))}`, () => pushReserve(g)) : null,
    r.archives ? act("history", "Restaurer une version précédente…", () => openRestore(g)) : null,
    act("trash", "Supprimer la copie du manager…", () => openSaveDelete([g], "manager"), true)) : null;
  const cards = [el("div", { className: "svd-machines" }, el("h3", { title: "État par machine", role: "img", ariaLabel: "État par machine" }, icon("monitor", "sm")), ...clientRows),
    card("Manager", managerRows, managerActs)];
  if (g.conflicts?.length) {
    cards.push(card("Conflit", g.conflicts.map((v) => row(v.source || machineName(v.machine_id) || "Client",
      [size(v.size), v.newest ? `partie ${dayText(v.newest)}` : ""].filter(Boolean).join(" · "))),
      linkBtn("Départager…", () => openResolve(g))));
  }
  const folder = imageAndFolder(g.game);         // nom du dossier, jamais la clé
  const twin = folder
    ? [el("p", { className: "dnote", textContent: `Le dossier ${folder.path.split("/").pop()} existe aussi : mêmes sauvegardes, lancé directement.` })] : [];
  $("svd-body").replaceChildren(...twin, ...cards);
}

export function paintStatus() {
  const nodes = [];
  if (sv.op) nodes.push(el("div", { className: "notice info", role: "status" }, el("span", { className: "spinner" }), el("span", { textContent: sv.op.text })));
  if (sv.result) nodes.push(sv.result.error && !sv.result.task ? notice("err", sv.result.error) : syncResultNode(sv.result.task, true));
  $("s-status").replaceChildren(...nodes);
}

// Libellé de la source et des cibles dans la barre
const sourceLabel = () => sv.source === AUTO ? "La plus avancée" : sv.source === RESERVE ? "Manager" : machineName(sv.source);

function targetsLabel(targets) {
  if (!targets.length) return "Aucune cible";
  return targets.length <= 2 ? names(targets) : `${targets.length} clients`;
}

// Raison pour laquelle « Synchroniser » ne peut pas partir (vide : possible)
function syncReason(games, targets) {
  if (busy()) return BUSY;
  if (!targets.length) return "Aucune cible : coche au moins un autre client joignable";
  if (sv.source === RESERVE) return games.some((g) => g.reserve) ? "" : "Aucun jeu sélectionné n'est sur le manager";
  if (sv.source === AUTO) {
    return games.some((g) => suggestedOf(g) && targets.some((id) => lateIn(g).includes(id)))
      ? "" : "Rien à synchroniser : les cibles cochées ont déjà ces versions";
  }
  return games.some((g) => PRESENT_STATES.has(stateOf(g, sv.source)?.state)) ? ""
    : `${machineName(sv.source)} n'a aucun des jeux sélectionnés`;
}

// Menu « Copier depuis » : la proposition par défaut, les clients (hors ligne grisés), le manager
function sourceItems(games) {
  const pick = (value) => () => { sv.source = value; paintSelection(); };
  const choice = (label, iconName, value, reason = "", tag = "") => setUnavailable(menuItem(label, iconName, pick(value),
    { checked: sv.source === value, role: "menuitemradio", tag }), reason);
  const onManager = games.some((g) => g.reserve);
  return [
    el("div", { className: "dd-sub", textContent: "Copier depuis" }),
    choice("La plus avancée (par jeu)", "sparkles", AUTO, "", "recommandé"),
    ...sv.machines.map((m) => choice(m.name, OS_ICONS.includes(m.icon) ? m.icon : "linux", m.id,
      m.ok ? "" : `${m.name} est hors ligne : rien ne peut partir de ce client`)),
    choice("Manager", "server", RESERVE, onManager ? "" : "Aucun jeu sélectionné n'est sur le manager"),
  ];
}

// Menu « vers » : une case par client ; le client source et les clients hors ligne sont grisés
function targetItems() {
  return sv.machines.map((m) => {
    const reason = !m.ok ? `${m.name} est hors ligne : rien ne peut être envoyé avant son retour`
      : m.id === sv.source ? "C'est la source de la copie" : "";
    const box = el("input", { type: "checkbox", checked: !reason && !sv.unchecked.has(m.id), disabled: Boolean(reason) });
    box.onchange = () => { box.checked ? sv.unchecked.delete(m.id) : sv.unchecked.add(m.id); paintSelection(); };
    return el("label", { className: "dd-check", title: reason }, box, el("span", { textContent: m.name }));
  });
}

// Barre de sélection : « Copier depuis [source] → vers [cibles] », Synchroniser, Copier vers le manager,
// Supprimer… ; une action impossible reste visible, grisée, avec sa raison (setUnavailable)
function paintSelection() {
  if (!toggleSelbar($("s-selection"), sv.loaded ? sv.selected.size : 0, $("s-count"), GAMES)) return;
  if (!sv.machines.some((m) => m.id === sv.source) && sv.source !== AUTO && sv.source !== RESERVE) sv.source = AUTO;
  const games = sv.games.filter((g) => sv.selected.has(g.game));
  const targets = pushTargets();
  const others = reachableIds().filter((id) => id !== sv.source);

  const source = $("s-source");
  source.replaceChildren(el("span", { textContent: sourceLabel() }), icon("chevd", "sm"));
  setUnavailable(source, busy() ? BUSY : "");

  const dest = $("s-targets");
  dest.replaceChildren(el("span", { textContent: targetsLabel(targets) }), icon("chevd", "sm"));
  setUnavailable(dest, busy() ? BUSY : others.length ? "" : "Aucun autre client joignable à qui copier");

  setUnavailable($("s-push"), syncReason(games, targets));

  const toPull = sv.source === RESERVE ? [] : games.filter((g) => pullNeeded(g, sv.source));
  setUnavailable($("s-pull"), busy() ? BUSY : sv.source === RESERVE ? "La source est le manager : choisis un client, ou « La plus avancée »"
    : toPull.length ? "" : "Le manager a déjà ces versions");

  const archivable = games.filter((g) => !archiveReason(g));
  setUnavailable($("s-archive"), busy() ? BUSY : archivable.length ? "" : games.length === 1 ? archiveReason(games[0])
    : "Aucun jeu sélectionné ne peut être archivé (image présente, conflit ou pas de copie sur le manager)");

  setUnavailable($("s-delete"), busy() ? BUSY : "");
}

// Relecture des sauvegardes après un événement d'un client (activity.js) ou au retour sur l'onglet,
// jamais à intervalle régulier (SPEC § 1). Toutes les vues s'en servent (colonne Synchro, fiche). Pas
// pendant une opération, ni avec un menu ou un dialogue ouvert (faux : à refaire), ni deux à la fois.
let savesReading = false;

export async function refreshSaves() {
  if (!connected()) return true;
  if (savesReading || document.hidden || busy() || menus.open || document.querySelector("dialog[open]")) return false;
  savesReading = true;
  try { await loadSaves({ refresh: true, chained: true }); } finally { savesReading = false; }
  return true;
}

export function init() {
  // Menus de la barre : d'où part la copie, et vers quels clients (cases)
  $("s-source").onclick = () => openMenuNode($("s-source-dd"), sourceItems(sv.games.filter((g) => sv.selected.has(g.game))), $("s-source"), { list: true });
  $("s-targets").onclick = () => openMenuNode($("s-targets-dd"), [el("div", { className: "dd-sub", textContent: "Vers" }), ...targetItems()], $("s-targets"), { list: true });
  $("s-search").addEventListener("input", paintSvList);
  $("svd-close").onclick = closeSave;
  sv.platform = storage.get(PLATFORM_KEY) || "";
  paintLayout = layoutToggle($("s-layout"), { key: LAYOUT_KEY, get: () => sv.layout, set: (v) => { sv.layout = v; },
    onChange: paintSvList, list: "s-list", grid: "s-grid" });
  try {
    const stored = JSON.parse(storage.get(SORT_KEY) || "null");
    if (["name", "size", "played", "synced"].includes(stored?.key) && Math.abs(stored.dir) === 1) sv.sort = stored;
  } catch { /* tri mémorisé illisible : tri par nom */ }
  $("s-clear-filter").onclick = () => { sv.todo = ""; paintSvList(); };
  $("sv-sync-all").onclick = () => syncGames(svBase(scopeMachine()).map((r) => r.g));
  // Dossiers synchronisés : section des Réglages (tous les clients à la fois)
  $("sv-dirs").onclick = () => { $("btn-config").click(); requestAnimationFrame(() => $("st-syncdirs")?.scrollIntoView({ block: "start" })); };
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshSaves(); });
  $("s-clear").onclick = () => { sv.selected.clear(); paintSvList(); paintSelection(); };
  $("s-push").onclick = () => pushSelection();
  $("s-pull").onclick = () => pullGames(sv.games.filter((g) => sv.selected.has(g.game) && pullNeeded(g, sv.source)), sv.source);
  $("s-archive").onclick = () => openSaveArchive(sv.games.filter((g) => sv.selected.has(g.game) && !archiveReason(g)));
  $("s-delete").onclick = () => openSaveDelete(sv.games.filter((g) => sv.selected.has(g.game)));
}

// Dernière activité d'une image : en cours sur un client (agent 11), sinon la partie la plus récente connue,
// sauvegarde du manager (saves/<jeu>) ou copie d'un client (mode Connecté). {t, text, title} ; t = 0 : aucune.
export function lastActivityOf(i) {
  // Jeu en cours : l'agent donne le nom du jeu (celui de l'image), ou sa clé
  const game = gameOfItem(i), isIt = (p) => p.game === i.name || p.game === game;
  if (connected()) {
    const on = sv.machines.filter((m) => playingOn(m.id).some(isIt));
    if (on.length) {
      const since = Math.min(...on.flatMap((m) => playingOn(m.id).filter(isIt).map((p) => p.since || 0)));
      return { t: Date.now() / 1000, text: `en cours · ${on.map((m) => m.name).join(", ")}`, title: `En cours sur ${names(on.map((m) => m.id))}${since ? ` depuis ${when(since)}` : ""}` };
    }
  }
  const g = saveGameOf(i);
  const cands = [{ t: i.saves_newest || 0, where: "" }, { t: g?.reserve?.newest || 0, where: "" },
    ...(g?.machines || []).filter((s) => PRESENT_STATES.has(s.state)).map((s) => ({ t: s.newest || 0, where: s.name }))];
  const best = cands.sort((a, b) => b.t - a.t)[0];
  if (!best?.t) return { t: 0, text: "", title: "" };
  return { t: best.t, text: `partie ${dayText(best.t)}`, title: `Dernière partie : ${when(best.t)}${best.where ? ` (sur ${best.where})` : ""}` };
}

