// library.js — Liste des images : chargement, filtres, tri, lignes et jaquettes, sélection, pastilles.

import { api } from "./api.js";
import { paintInitials, thumb } from "./art.js";
import { countLabel, layoutToggle, paintTodo, plural, selectAllBox, sortHeader, toggleSelbar, todoChip } from "./collection.js";
import { $, bigSize, cap, dotIc, el, emptyState, icon, size, stagger, state, storage, toast } from "./core.js";
import { markCurrent, openDetail, renderDetailHeader } from "./detail/detail.js";
import { chosenClient, paintRefreshAgo } from "./header.js";
import { inst, instCell, instPins, machineIcon, machineOf, missingItems, onClient } from "./install.js";
import { uninstallMissing } from "./install-dialog.js";
import { closeMenu, filterDropdown } from "./menu.js";
import { applyMode } from "./mode.js";
import { paintSelectionActions } from "./selbar.js";
import { lastActivityOf, loadSaves, syncCell, syncOfItem } from "./saves.js";
import { openTasks } from "./tasks.js";
import { folderOf, folderState, openFolder, pack, toPack, workItems } from "./pack.js";

export const TYPES = { wine_batocera: "wine", wine_proton: "proton", wine_other: "wine", game_only: "aucun", unknown: "inconnu" };

// Détail affiché après le nom court (info-bulle, fiche) : « wine — prefix Batocera (system.reg) »
const TYPE_DETAIL = { wine_batocera: "prefix Batocera (system.reg)", wine_proton: "prefix Proton", wine_other: "autre prefix Wine",
  game_only: "jeu seul, sans prefix", unknown: "prefix non reconnu" };

const typeLong = (t) => TYPE_DETAIL[t] ? `${TYPES[t]} — ${TYPE_DETAIL[t]}` : (TYPES[t] || t);

const TYPE_LOOK = { wine_batocera: ["windows", "t-accent"], wine_other: ["windows", "t-neutral"], wine_proton: ["atom", "t-violet"],
  game_only: ["app", "t-neutral"], unknown: ["alert", "t-err"] };

export const STATES = { ok: ["Prêt", "Image saine"], in_use: ["En cours", "Jeu lancé : aucune reconstruction possible"],
  modified: ["Tâche", "Une tâche est en file pour cette image"], has_old: [".old", "Ancienne version conservée : à supprimer ou restaurer"] };

// Filtres (menus déroulants à côté de la recherche) : chaque choix montre la
// même icône, de la même couleur, que dans la colonne « Prefix et réglages ».
// Le client se choisit dans l'en-tête (il filtre la liste, voir scopeOf).
const FILTERS = [
  { key: "kind", label: "Type", all: "Images et dossiers", options: () => [["image", "cartridge", "", "images"], ["folder", "folder", "t-accent", "dossiers de jeu"],
    ["work", "package", "t-violet", "dossiers de travail"], ["missing", "drive", "t-warn", "absents du manager"]] },
  { key: "system", label: "Système", all: "Tous les systèmes", options: () => [...new Set(state.items.map((i) => i.system).filter(Boolean))].sort().map((v) => [v, null, "", cap(v)]) },
  { key: "type", label: "Prefix", all: "Tous les prefix", options: () => [["wine", "windows", "t-accent", "wine"], ["wine_proton", "atom", "t-violet", "proton"], ["game_only", "app", "t-neutral", "aucun"]] },
  { key: "runner", label: "Runner", all: "Tous les runners", options: () => [["default", null, "", "aucun"], ["custom", "cpu", "t-accent", "custom"], ["joined", "clip", "t-accent", "intégré"]] },
  { key: "pad", label: "Manette", all: "Toutes les manettes", options: () => [["hidraw", "dualsense", "t-violet", "DualSense"], ["xinput", "xbox", "t-off", "Xbox"]] },
  // Synchro des sauvegardes (mode Connecté ; sans état de synchro, aucun choix utile : le filtre disparaît)
  { key: "sync", label: "Synchro", all: "Toutes les synchros", options: () => [["conflict", "alert", "t-warn", "conflit"],
    ["send", "upload", "t-accent", "à envoyer"], ["get", "refresh", "t-accent", "à récupérer"], ["ok", "check", "t-ok", "à jour"],
    ["off", "wifi", "t-off", "hors ligne"], ["none", "info", "t-neutral", "non partagée"], ["nosave", null, "", "sans sauvegarde"]] },
  { key: "extra", label: "Extras", all: "Tous", options: () => [["keys", "keyboard", "t-neutral", "Touches clavier"], ["fakeping", "wifi", "t-neutral", "Relais fakeping"]] },
];

// Client choisi dans l'en-tête : la liste ne montre que les jeux installés sur lui, ceux qui ne sont pas
// dans la bibliothèque compris (missingItems).
// status : « ok » (filtre appliqué), « loading » (état pas encore lu), « error », « offline » ;
// sauf « ok », la bibliothèque entière reste affichée (jamais 0 image par défaut).
function scopeOf() {
  const client = chosenClient();
  if (!client) return null;
  if (!client.ok) return { client, status: "offline" };
  if (!inst.loaded) return { client, status: inst.error ? "error" : "loading" };
  const machine = machineOf(client.id);
  return { client, status: "ok", items: [...state.items.filter((i) => onClient(machine, i)), ...missingItems(machine)] };
}

// Images de la portée courante (toute la bibliothèque sauf client filtrant). Les dossiers de travail
// (`*.wine`, à compresser) ne sont sur aucun client : seulement dans la liste complète.
function scopedItems(scope = scopeOf()) {
  return scope?.status === "ok" ? scope.items : [...state.items, ...workItems()];
}

const IMAGES = ["image", "images"];

let paintLayout = () => {};      // posé par init : bascule liste / jaquettes

// Synchro : les conflits d'abord, puis à envoyer / à récupérer, à jour, sans copie partagée
const SYNC_RANK = { conflict: 0, send: 1, get: 2, off: 3, ok: 4, absent: 5, none: 6 };
const SORTS = { name: (i) => i.name, size: (i) => i.size || 0, prefix: (i) => (i.saves_present ? i.prefix_size || 0 : -1),
  saves: (i) => (i.saves_present ? i.saves_size || 0 : -1), sync: (i) => SYNC_RANK[syncOfItem(i)?.sync.kind] ?? 7, state: (i) => i.state,
  activity: (i) => lastActivityOf(i).t };
const SORT_KEY = "wsfs-sort"; // tri mémorisé dans le navigateur, comme celui des Sauvegardes

// Colonne et filtre : « aucun », « custom » ou « intégré » ; le détail est dans l'info-bulle
const runnerLabel = (i) => i.runner === "default" ? "aucun" : i.runner_joined ? "intégré" : "custom";

function runnerDetails(i) {
  const joined = i.joined_runners || [];
  const used = i.proton || i.wine;
  const lines = [];
  if (i.runner === "custom") lines.push(`RUNNER=${i.runner_path || "?"}`, "binaire wine du client");
  else if (i.runner === "default") lines.push("choisi par le lanceur selon le prefix de l'image");
  else {
    lines.push(`${i.runner === "proton" ? "PROTON" : "WINE"}=${used}`);
    lines.push(i.runner_joined ? `intégré à l'image (runners/${used})` : "installé sur le client");
  }
  const unused = joined.filter((n) => !(i.runner_joined && n.toLowerCase() === (used || "").toLowerCase()));
  if (unused.length) lines.push(`runners/ : ${unused.join(", ")} (non utilisé)`);
  return lines;
}

// Pastilles de la colonne Profil : type, runner, manettes, extras, surcharge
function profileBadges(i) {
  const [typeIcon, typeTone] = TYPE_LOOK[i.type] || TYPE_LOOK.unknown;
  const out = [dotIc(typeIcon, typeTone, `Prefix : ${typeLong(i.type)}`)];
  if (i.runner !== "default") out.push(dotIc(i.runner_joined ? "clip" : "cpu", "t-accent", i.runner_joined ? "Runner intégré" : "Runner custom", runnerDetails(i)));
  out.push(i.hidraw ? dotIc("dualsense", "t-violet", "Manette : DualSense") : dotIc("xbox", "t-off", "Manette : Xbox"));
  for (const extra of i.extras || []) {
    if (extra === ".keys") out.push(dotIc("keyboard", "t-neutral", "Touches clavier", [".wsquashfs.keys à côté de l'image"]));
    else if (extra === "fakeping") out.push(dotIc("wifi", "t-neutral", "Relais fakeping", ["dinput8.dll"]));
    else out.push(dotIc("sparkles", "t-neutral", "Extra", [extra]));
  }
  if ((i.override || []).length) out.push(dotIc("filepen", "t-accent", "Surcharge à inscrire", i.override));
  return el("div", { className: "profile c-profile" }, ...out);
}

const stateBadge = (i) => {
  const [label, tip] = STATES[i.state] || [i.state, ""];
  return el("span", { className: `state ${i.state} c-state`, textContent: label, title: `${label} — ${tip}` });
};

export const versionLabel = (i) => el("span", { className: `ver${i.version ? "" : " none"}`, textContent: i.version || "sans version" });

// Dossier de jeu (`*.pc`) : lancé directement, sans image .wsquashfs. Dossier de travail (`*.wine`) : prefix
// intégré, à compresser, pas un jeu de la ludothèque. Marqués dans la liste et les jaquettes.
// Petite pastille ronde à côté du nom (icône seule, explication en infobulle)
function kindFlag(i) {
  const dot = (name, tone, title, lines) => { const d = dotIc(name, tone, title, lines); d.classList.add("kind-dot"); return d; };
  if (i.kind === "workdir") return dot("package", "t-violet", "Dossier de travail (.wine)",
    [i.folder.folder, "Prefix intégré, à compresser en image", "Pas un jeu de la ludothèque"]);
  if (i.kind !== "folder") return null;
  const f = folderOf(i.id);
  return dot("folder", "t-accent", "Dossier de jeu (.pc)", [f?.folder || i.name, "Lancé directement, sans image .wsquashfs",
    ...(f?.image_exists ? ["Son image existe : le dossier peut être supprimé"] : [])]);
}

// Nom suivi de la pastille du type (dossier de jeu ou de travail)
const nameRow = (i, title) => el("div", { className: "nrow" }, el("span", { className: "n", textContent: i.name, title }), kindFlag(i));

const isImage = (i) => i.kind !== "folder" && i.kind !== "workdir" && i.kind !== "missing";

// Lecture longue de la bibliothèque (nouvelles images, scan complet) :
// bandeau au-dessus de la liste, avec le temps écoulé
export const SCAN_TIMEOUT = 60 * 60 * 1000;     // une nouvelle image est ouverte une fois : plusieurs minutes possibles

let busyTimer = null, busyDepth = 0;

export function libBusy(text, hint) {
  busyDepth++;
  const start = Date.now();
  const box = $("lib-loading");
  const paint = () => {
    const s = Math.round((Date.now() - start) / 1000);
    box.replaceChildren(el("span", { className: "spinner" }), el("div", { className: "body" },
      el("strong", { textContent: `${text} — ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` }),
      hint ? el("span", { textContent: hint }) : null));
  };
  clearInterval(busyTimer);
  paint();
  box.hidden = false;
  busyTimer = setInterval(paint, 1000);
  $("btn-menu").classList.add("spin");
  return () => {
    if (--busyDepth > 0) return;
    clearInterval(busyTimer);
    box.hidden = true;
    $("btn-menu").classList.remove("spin");
  };
}

// refresh : relire toutes les images ; saves : recalculer la taille des sauvegardes (Actualiser)
export async function loadLibrary(refresh = false, saves = false) {
  // Bandeau seulement si la lecture dure : un chargement depuis le cache ne clignote pas
  let done = null;
  const slow = setTimeout(() => { done = libBusy(refresh ? "Lecture de toutes les images" : "Chargement de la bibliothèque",
    "Les images ajoutées ou modifiées sont ouvertes une fois ; les autres viennent du cache."); }, 600);
  try {
    const query = [refresh && "refresh=true", saves && "saves=true"].filter(Boolean).join("&");
    state.items = await api(`/api/library${query ? `?${query}` : ""}`, { timeout: SCAN_TIMEOUT });
    $("status").textContent = "";
  } catch (error) {
    $("status").textContent = `erreur : ${error.message}`;
    toast(`Bibliothèque : ${error.message}`, "alert", true);
    return;
  } finally {
    clearTimeout(slow);
    done?.();
  }
  state.byId = new Map(state.items.map((i) => [i.id, i]));
  for (const id of [...state.selected]) if (!state.byId.has(id) && !pack.byId.has(id)) state.selected.delete(id);
  state.loadedAt = Date.now();
  paintRefreshAgo();
  renderLibrary();
  loadRecovery();
  if (state.current && state.byId.has(state.current.id)) {
    state.current = state.byId.get(state.current.id);
    renderDetailHeader();
  }
}

export function renderFilters() {
  const f = state.filter;
  closeMenu();
  $("filters").replaceChildren(...FILTERS.map((def) => {
    // Seuls les choix utiles : au moins un jeu, mais pas tous (le choix en cours reste affiché)
    const base = scopedItems(), total = base.length;
    const options = def.options().map((o) => [...o, base.filter((i) => matches(i, def.key, o[0])).length])
      .filter((o) => o[0] === f[def.key] || (o[4] > 0 && o[4] < total));
    if (!options.length) { f[def.key] = ""; return null; }
    if (!options.some(([v]) => v === f[def.key])) f[def.key] = "";
    return filterDropdown({ ...def, total, options, value: f[def.key], onChoose: (value) => { f[def.key] = value; renderLibrary(); } });
  }).filter(Boolean));
}

// Une image correspond-elle à la valeur d'un filtre ?
function matches(i, key, value) {
  if (!value) return true;
  switch (key) {
    case "kind": return value === "missing" ? i.kind === "missing" : value === "folder" ? i.kind === "folder" : value === "work" ? i.kind === "workdir" : isImage(i);
    case "system": return i.system === value;
    case "type": return i.kind !== "missing" && value === "wine" ? ["wine_batocera", "wine_other"].includes(i.type) : i.type === value;
    case "runner": return i.kind === "missing" ? false : value === "default" ? i.runner === "default" : value === "joined" ? Boolean(i.runner_joined) : i.runner !== "default";
    case "pad": return i.kind !== "missing" && (value === "hidraw") === (i.hidraw === true);
    case "sync": { const kind = syncOfItem(i)?.sync.kind; return value === "nosave" ? !kind : value === "none" ? ["none", "absent"].includes(kind) : kind === value; }
    case "extra": return (i.extras || []).includes(value === "keys" ? ".keys" : value);
    case "special": return i.kind === "missing" && !["conflict", "sync"].includes(value) ? false : value === "noversion" ? !i.version && i.kind !== "workdir" : value === "old" ? Boolean(i.has_old)
      : value === "inuse" ? i.state === "in_use" : value === "noautorun" ? !i.cmd : value === "override" ? (i.override || []).length > 0
      : value === "pack" ? toPack(folderOf(i.id))
      : value === "conflict" ? syncOfItem(i)?.sync.kind === "conflict"
      : value === "sync" ? ["send", "get"].includes(syncOfItem(i)?.sync.kind) : true;
    default: return true;
  }
}

function filtered(items) {
  const q = $("f-search").value.trim().toLowerCase();
  return items.filter((i) =>
    (!q || [i.name, i.cmd, i.dir, i.version].some((v) => v && v.toLowerCase().includes(q)))
    && matches(i, "special", state.filter.special)
    && FILTERS.every((def) => matches(i, def.key, state.filter[def.key])));
}

function sorted(items) {
  const value = SORTS[state.sort.key];
  return [...items].sort((a, b) => {
    const x = value(a) ?? "", y = value(b) ?? "";
    const cmp = typeof x === "number" && typeof y === "number" ? x - y
      : String(x).localeCompare(String(y), "fr", { numeric: true, sensitivity: "base" });
    return cmp * state.sort.dir || a.name.localeCompare(b.name, "fr", { numeric: true, sensitivity: "base" });
  });
}

function selectBox(i) {
  const box = el("input", { type: "checkbox", checked: state.selected.has(i.id), title: "Sélectionner" });
  box.onclick = (event) => event.stopPropagation();
  box.onchange = () => {
    box.checked ? state.selected.add(i.id) : state.selected.delete(i.id);
    box.closest("[data-id]").classList.toggle("selected", box.checked);
    renderSelection();
  };
  return box;
}

let listSig = null;      // filtre, client, recherche, tri et présentation : les lignes entrent en cascade

// Bandeau du client choisi (sous le titre) : hors ligne ou état indisponible
function paintScope(scope) {
  const note = $("lib-scope");
  const offline = scope?.status === "offline", error = scope?.status === "error";
  note.hidden = !offline && !error;
  note.replaceChildren(...(note.hidden ? [] : [icon("wifi"), el("div", { className: "body" }, el("span", {
    textContent: offline ? `${scope.client.name} est hors ligne : liste des images installées indisponible. La liste complète reste affichée.`
      : `État d'installation de ${scope.client.name} indisponible : la liste complète reste affichée.` }))]));
}

export function renderLibrary() {
  renderFilters();
  const scope = scopeOf(), items = scopedItems(scope);
  const visible = sorted(filtered(items)), base = items.length;
  const total = items.reduce((n, i) => n + (i.size || 0), 0);
  // Images seules : les dossiers de jeu (.pc) et de travail (.wine) de la liste sont comptés à part
  const count = (list) => {
    const folders = list.filter((i) => i.kind === "folder").length, work = list.filter((i) => i.kind === "workdir").length;
    const missing = list.filter((i) => i.kind === "missing").length, images = list.length - folders - work - missing;
    return [(images || (!folders && !work && !missing)) && plural(images, IMAGES), folders && plural(folders, ["dossier de jeu", "dossiers de jeu"]),
      work && plural(work, ["dossier de travail", "dossiers de travail"]),
      missing && plural(missing, ["absent du manager", "absents du manager"])].filter(Boolean).join(" + ");
  };
  // Onglet : tout ce que liste Images sur le manager (images + dossiers de jeu + dossiers de travail), détail en infobulle
  const all = [...state.items, ...workItems()];
  $("count-images").textContent = all.length;
  $("count-images").title = count(all);
  $("lib-count").textContent = scope?.status === "ok" ? `${count(items)} sur ${scope.client.name}` : count(items);
  $("lib-size").textContent = bigSize(total, 2);
  $("visible-count").textContent = visible.length === base ? count(items) : countLabel(visible.length, base);
  paintScope(scope);
  renderTodo();
  const grid = state.layout === "grid";
  paintLayout();
  const scopeKey = scope?.status === "ok" ? scope.client.id : "";
  const sig = [JSON.stringify(state.filter), scopeKey, $("f-search").value, state.sort.key, state.sort.dir, state.layout].join("|");
  const enter = sig !== listSig;
  listSig = sig;

  const empty = scope?.status === "ok" && !base ? emptyState("drive", `Aucune image installée sur ${scope.client.name}`, "Choisir « Tous » pour voir toute la bibliothèque.")
    : base ? emptyState("search", "Aucune image pour ces filtres", "Élargir la recherche ou retirer un filtre.")
    : emptyState("layers", "Aucune image", "Choisir les systèmes à gérer dans « Réglages ».");
  if (grid) {
    $("grid").replaceChildren(...visible.map((i) => {
      if (i.kind === "workdir") return workCard(i);
      if (i.kind === "missing") return missingCard(i);
      const card = el("div", { className: `gcard${state.selected.has(i.id) ? " selected" : ""}` },
        el("div", { className: "gart" }, thumb(i, "gcover", "poster"), selectBox(i), stateBadge(i), profileBadges(i), instPins(i)),
        el("div", { className: "meta" }, nameRow(i, i.name),
          el("div", { className: "sub" }, versionLabel(i), el("span", { textContent: size(i.size) }))));
      card.dataset.id = i.id;
      card.onclick = () => openDetail(i.id);
      return card;
    }));
    if (!visible.length) $("grid").append(el("div", { className: "fcard-empty" }, empty));
    $("rows").replaceChildren();
  } else {
    const all = selectAllBox(visible.filter((i) => i.kind !== "missing").map((i) => i.id), state.selected, renderLibrary);
    const sortBtn = sortHeader(state.sort, (sort) => { state.sort = sort; storage.set(SORT_KEY, JSON.stringify(sort)); renderLibrary(); });
    // Ordre des colonnes : Jeu, Manette, les trois tailles (image ou dossier, prefix avec son type, sauvegardes), Clients,
    // Synchro, État, Réglages. Alignement : icônes seules au centre (Manette, Clients), nombres à droite, texte à gauche
    $("thead").replaceChildren(all, sortBtn("name", "Jeu"), el("span", { className: "c-pad", textContent: "Manette" }),
      sortBtn("size", "Taille", "r", { title: "Taille de l'image ou du dossier de jeu" }),
      sortBtn("prefix", "Prefix", "r c-prefix", { title: "Type du prefix (Wine, Proton, jeu seul) et sa taille : sauvegardes, Windows de Proton, caches" }),
      sortBtn("saves", "Sauveg.", "r c-saves", { title: "Taille des sauvegardes seules (ce qui est synchronisé)" }),
      el("span", { className: "c-inst", textContent: "Clients", title: "Clients où l'image est installée" }),
      sortBtn("sync", "Synchro", "c-sync", { title: "Trier par synchro des sauvegardes : conflits et retards d'abord" }), el("span", { className: "c-state hsort" }, sortBtn("state", "État"), el("span", { className: "hsep", textContent: "·" }),
        sortBtn("activity", "Activité", "", { first: -1, title: "Trier par dernière activité : en cours, puis la partie la plus récente" })),
      el("span", { className: "c-profile", textContent: "Réglages" }));
    $("rows").replaceChildren(...stagger(visible.map((i) => (i.kind === "workdir" ? workRow(i, enter) : i.kind === "missing" ? missingRow(i, enter) : listRow(i, enter)))));
    if (!visible.length) $("rows").append(empty);
    $("grid").replaceChildren();
  }
  markCurrent();
  renderSelection();
}

// Une ligne de la liste : case, jaquette et nom (version), manette, taille, prefix, clients, sauvegardes, état, réglages actifs

// Prefix : logo seul (Windows pour un prefix Wine, atome pour Proton, application pour un jeu seul) ; le nom est en infobulle
const PREFIX_ICON = { wine_batocera: "windows", wine_other: "windows", wine_proton: "atom", game_only: "app", unknown: "alert" };

// Prefix : son type en logo, puis sa taille (saves/<jeu> : sauvegardes, Windows de Proton, caches) si le jeu a déjà tourné
export function prefixCell(type, title = `Prefix : ${typeLong(type)}`, bytes = null) {
  const name = PREFIX_ICON[type];
  return el("span", { className: `prefix c-prefix${type === "game_only" ? " none" : ""}`, title, ariaLabel: title },
    name ? icon(name, "sm") : el("span", { className: "ico-gap" }),
    el("span", { className: "psize", textContent: bytes == null ? "" : size(bytes) }));
}

// Sauvegardes seules (le périmètre synchronisé) ; vide si le jeu n'a jamais tourné ici
const savesCell = (i) => el("span", { className: "gsize c-saves", textContent: i.saves_present ? size(i.saves_size) : "",
  title: i.saves_present ? `Sauvegardes seules : ${size(i.saves_size)}` : "Pas encore de sauvegarde : jeu jamais lancé ici" });

function listRow(i, enter) {
  const row = el("div", { className: `grow item${state.selected.has(i.id) ? " selected" : ""}${enter ? " enter" : ""}` },
    selectBox(i),
    el("div", { className: "iname" }, thumb(i), el("div", { className: "t" }, nameRow(i, i.name), versionLabel(i))),
    padCell(i),
    el("span", { className: "gsize", textContent: size(i.size), title: `${i.kind === "folder" ? "Dossier" : "Image"} : ${size(i.size)}` }),
    prefixCell(i.type, `Prefix : ${typeLong(i.type)}${i.saves_present ? ` · ${size(i.prefix_size)} (sauvegardes, Windows de Proton, caches)` : " · pas encore créé"}`,
      i.saves_present ? i.prefix_size : null),
    savesCell(i),
    instCell(i),
    syncCell(i),
    listState(i),
    listFlags(i));
  row.dataset.id = i.id;
  row.onclick = () => openDetail(i.id);
  return row;
}

// Dossier de travail (`*.wine`) : pas d'image, pas de client ni de sauvegarde ; état de compression et autorun.
// Un clic ouvre le panneau du dossier (autorun, compression).
const openWork = (i) => openFolder(i.folder).then(markCurrent);

function workState(i) {
  const { label, cls } = folderState(i.folder);
  return el("span", { className: `state ${cls} c-state`, textContent: label, title: `Compression : ${label}` });
}

const workAutorun = (i, cls = "flags c-profile") => el(cls.startsWith("profile") ? "div" : "span", { className: cls }, dotIc("terminal", i.folder.has_autorun ? "t-violet" : "t-accent",
  i.folder.has_autorun ? "autorun.cmd présent" : "Sans autorun : il sera proposé à la compression"));

function workRow(i, enter) {
  const row = el("div", { className: `grow item work${state.selected.has(i.id) ? " selected" : ""}${enter ? " enter" : ""}` },
    selectBox(i),
    el("div", { className: "iname" }, thumb(i.folder, "thumb", "folder"), el("div", { className: "t" }, nameRow(i, i.folder.folder))),
    el("span", { className: "c-pad" }),
    el("span", { className: "gsize" }),
    prefixCell(i.type, `${i.folder.folder} : prefix intégré, dossier de travail à compresser`),
    el("span", { className: "gsize c-saves" }),
    el("span", { className: "c-inst" }),
    el("span", { className: "c-sync" }),
    workState(i),
    workAutorun(i));
  row.dataset.id = i.id;
  row.onclick = () => openWork(i);
  return row;
}

function workCard(i) {
  const card = el("div", { className: `gcard work${state.selected.has(i.id) ? " selected" : ""}` },
    el("div", { className: "gart" }, thumb(i.folder, "gcover", "folder-poster"), selectBox(i), workState(i), workAutorun(i, "profile")),
    el("div", { className: "meta" }, nameRow(i, i.folder.folder),
      el("div", { className: "sub" }, el("span", { textContent: cap(i.system) || "—" }))));
  card.dataset.id = i.id;
  card.onclick = () => openWork(i);
  return card;
}

// Jeu d'un client absent de la bibliothèque du manager : ni fiche ni sélection (rien à ouvrir ici), mais
// sa synchro de sauvegardes, et sa désinstallation s'il est dans le dossier d'installation du client.
function missingState(i) {
  return el("span", { className: "state warn c-state", textContent: "Absent du manager",
    title: `Installé sur ${i.client.name}, mais pas dans la bibliothèque du manager` });
}

function missingThumb(i, className) {
  const node = el("span", { className });
  paintInitials(node, i.name);
  return node;
}

function missingButton(i) {
  if (!i.removable) return null;
  const b = el("button", { type: "button", className: "iconbtn bare sm", title: `Désinstaller de ${i.client.name}`, "aria-label": `Désinstaller ${i.name} de ${i.client.name}` }, icon("trash", "sm"));
  b.onclick = () => uninstallMissing(i, b);
  return b;
}

function missingRow(i, enter) {
  return el("div", { className: `grow item missing${enter ? " enter" : ""}` },
    el("span"),
    el("div", { className: "iname" }, missingThumb(i, "thumb"), el("div", { className: "t" }, nameRow(i, i.path), el("span", { className: "ver none", textContent: i.system || "—" }))),
    el("span", { className: "c-pad" }),
    el("span", { className: "gsize", textContent: i.size ? size(i.size) : "" }),
    el("span", { className: "c-prefix" }),
    el("span", { className: "gsize c-saves" }),
    el("span", { className: "c-inst" }, el("span", { className: "inst-logo", title: i.client.name }, icon(machineIcon(i.client.id), "sm"))),
    syncCell(i),
    missingState(i),
    el("span", { className: "flags c-profile" }, missingButton(i)));
}

function missingCard(i) {
  return el("div", { className: "gcard missing" },
    el("div", { className: "gart" }, missingThumb(i, "gcover"), missingState(i)),
    el("div", { className: "meta" }, nameRow(i, i.path),
      el("div", { className: "sub" }, el("span", { textContent: "absent du manager", title: i.size ? size(i.size) : "" }), missingButton(i))));
}

// Manette : le logo seul (le nom en infobulle) ; DualSense ressort, Xbox (le défaut) reste discrète
export function padCell(i) {
  const name = i.hidraw ? "DualSense" : "Xbox";
  return el("span", { className: `c-pad pad ${i.hidraw ? "hidraw" : "xinput"}`, role: "img", ariaLabel: `Manette : ${name}`,
    title: i.hidraw ? "Manette : DualSense (accès direct, clé HIDRAW)" : "Manette : Xbox" }, icon(i.hidraw ? "dualsense" : "xbox"));
}

// Réglages actifs seulement : commande pendant le jeu, surcharge à inscrire
function listFlags(i) {
  const flags = [];
  if (i.kind === "folder" && folderOf(i.id)?.image_exists) flags.push(el("span", { className: "flag", textContent: "Compressé",
    title: "L'image .wsquashfs de ce dossier existe : le dossier peut être supprimé (menu … de la fiche, ou corbeille de la barre de sélection)" }));
  if (i.attach) flags.push(el("span", { className: "flag attach", textContent: "ATTACH", title: `Commande pendant le jeu : ${i.attach}` }));
  if ((i.override || []).length) flags.push(el("span", { className: "flag warn", textContent: "Surcharge", title: "Surcharge à inscrire dans l'image" }));
  return el("span", { className: "flags c-profile" }, ...flags);
}

// État : « Prêt » reste gris ; seules les exceptions sont en couleur
// État, et dessous la dernière activité (en cours sur un client, sinon la dernière partie connue)
function listState(i) {
  const f = i.kind === "folder" ? folderOf(i.id) : null;
  let node;
  if (f?.task) { const { label, cls } = folderState(f); node = el("span", { className: `state ${cls}`, textContent: label, title: `Compression : ${label}` }); }
  else {
    const [cls, label, tip] = (i.override || []).length ? ["warn", "Surcharge", "Surcharge à inscrire : réglage appliqué hors de l'image"]
      : [i.state, ...(STATES[i.state] || [i.state, ""])];
    node = el("span", { className: `state ${cls}`, textContent: label, title: `${label} — ${tip}` });
  }
  const a = lastActivityOf(i);
  return el("span", { className: "c-state state-cell" }, node,
    a.t ? el("span", { className: `act${a.text.startsWith("en cours") ? " live" : ""}`, textContent: a.text, title: a.title }) : null);
}

// Images absentes ou illisibles dont l'ancienne version (.old) est saine
// (coupure pendant un échange, par exemple) : remise en un clic
async function loadRecovery() {
  let damaged = [];
  try { damaged = await api("/api/recovery"); } catch { /* serveur plus ancien */ }
  $("recovery").replaceChildren(...damaged.map((d) => {
    const fix = el("button", { className: "btn danger sm", textContent: "Remettre l'ancienne version" });
    fix.onclick = async () => {
      if (!confirm(`Remettre l'ancienne version de ${d.id} (${size(d.old_size)}) ?`)) return;
      try {
        await api("/api/recovery/restore", { method: "POST", body: { old: d.old } });
        await loadLibrary();
      } catch (error) { alert(error.message); }
    };
    return el("div", { className: "notice err" }, icon("alert"),
      el("div", { className: "body" }, el("span", { textContent: `${d.id} : ${d.problem}. L'ancienne version (.old) est intacte.` }),
        el("div", { className: "row" }, fix)));
  }));
}

// Pastilles « À traiter » : seules celles dont le compteur est non nul ; un clic filtre, un deuxième le retire
const SPECIALS = [   // [filtre, libellés (un, plusieurs), icône, ton, test]
  ["noversion", ["sans version", "sans version"], "tag", "accent", (i) => !i.version && i.kind !== "workdir" && i.kind !== "missing"],
  ["override", ["surcharge à inscrire", "surcharges à inscrire"], "filepen", "warn", (i) => (i.override || []).length > 0],
  ["old", ["ancienne version à supprimer ou restaurer", "anciennes versions à supprimer ou restaurer"], "history", "accent", (i) => Boolean(i.has_old)],
  ["inuse", ["en cours", "en cours"], "play", "accent", (i) => i.state === "in_use"],
  ["noautorun", ["sans autorun", "sans autorun"], "terminal", "accent", (i) => !i.cmd && i.kind !== "missing"],
  ["pack", ["dossier à compresser", "dossiers à compresser"], "package", "accent", (i) => toPack(folderOf(i.id))],
  ["conflict", ["conflit de sauvegarde", "conflits de sauvegarde"], "alert", "warn", (i) => syncOfItem(i)?.sync.kind === "conflict"],
  ["sync", ["sauvegarde à synchroniser", "sauvegardes à synchroniser"], "refresh", "accent", (i) => ["send", "get"].includes(syncOfItem(i)?.sync.kind)],
];

export function renderTodo() {
  const special = state.filter.special, items = scopedItems();
  const chips = [];
  for (const [id, [one, many], iconName, tone, test] of SPECIALS) {
    const n = items.filter(test).length;
    if (!n) continue;
    const on = special === id;
    chips.push(todoChip(n, n > 1 ? many : one, iconName, tone, on, () => {
      state.filter.special = on ? "" : id;
      renderLibrary();
    }));
  }
  const failed = state.tasks.filter((t) => t.status === "failed").length;
  if (failed) chips.push(todoChip(failed, `${failed > 1 ? "tâches" : "tâche"} en échec`, "alert", "err", false, openTasks));
  const active = SPECIALS.find((d) => d[0] === special);      // filtre actif, rappelé dans la barre
  paintTodo({ todo: "todo", clear: "filter-clear" }, chips, active ? cap(active[1][0]) : "");
}

function renderSelection() {
  // Unité : « images » tant que la sélection ne contient que des images
  const unit = [...state.selected].every((id) => { const i = state.byId?.get(id); return i && isImage(i); }) ? IMAGES : ["élément", "éléments"];
  toggleSelbar($("selection"), state.selected.size, $("sel-count"), unit);
  paintSelectionActions();
}

// Relit la configuration (Réglages, client d'essai…) : Actualiser, fin des Réglages
async function loadConfig() {
  try { state.config = await api("/api/config"); } catch { /* garde la configuration déjà lue */ }
  applyMode();
}

export function init() {
  try {
    const stored = JSON.parse(storage.get(SORT_KEY) || "null");
    if (Object.hasOwn(SORTS, stored?.key) && Math.abs(stored.dir) === 1) state.sort = { key: stored.key, dir: stored.dir };
  } catch { /* tri mémorisé illisible : tri par nom */ }
  $("filter-clear").onclick = () => { state.filter.special = ""; renderLibrary(); };
  $("f-search").addEventListener("input", renderLibrary);
  paintLayout = layoutToggle($("layout"), { key: "wsfs-layout", get: () => state.layout, set: (v) => { state.layout = v; },
    onChange: renderLibrary, list: "list", grid: "grid" });
  paintLayout();
  $("btn-refresh").onclick = () => { loadLibrary(false, true); loadConfig(); loadSaves(); };
  $("btn-sel-clear").onclick = () => { state.selected.clear(); renderLibrary(); };
}
