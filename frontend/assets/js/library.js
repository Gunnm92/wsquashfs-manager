// library.js — Liste des images : chargement, filtres, tri, lignes et jaquettes, sélection, pastilles.

import { api } from "./api.js";
import { paintInitials, thumb } from "./art.js";
import { PREFIX_SIZE_TIP, countLabel, headLabel, layoutToggle, paintTodo, plural, selectAllBox, sortHeader, toggleSelbar, todoChip } from "./collection.js";
import { $, bigSize, cap, dotIc, el, emptyState, icon, size, stagger, state, storage, toast } from "./core.js";
import { markCurrent, openDetail, renderDetailHeader } from "./detail/detail.js";
import { linkOf, linkText } from "./activity.js";
import { chosenClient, paintRefreshAgo } from "./header.js";
import { inst, instCell, instPins, machineIcon, machineOf, missingItems, onClient } from "./install.js";
import { uninstallMissing } from "./install-dialog.js";
import { closeMenu, filterDropdown, filterGroupDropdown } from "./menu.js";
import { applyMode, connected } from "./mode.js";
import { paintSelectionActions } from "./selbar.js";
import { lastActivityOf, loadSaves, saveCell, syncOfItem } from "./saves.js";
import { openTasks } from "./tasks.js";
import { folderOf, folderState, openFolder, pack, toPack, workItems } from "./pack.js";

export const TYPES = { wine_batocera: "wine", wine_proton: "proton", wine_other: "wine", game_only: "aucun", unknown: "inconnu" };

// Détail affiché après le nom court (info-bulle, fiche) : « wine, prefix Batocera (system.reg) »
const TYPE_DETAIL = { wine_batocera: "prefix Batocera (system.reg)", wine_proton: "prefix Proton", wine_other: "autre prefix Wine",
  game_only: "jeu seul, sans prefix", unknown: "prefix non reconnu" };

const typeLong = (t) => TYPE_DETAIL[t] ? `${TYPES[t]}, ${TYPE_DETAIL[t]}` : (TYPES[t] || t);

const TYPE_LOOK = { wine_batocera: ["windows", "t-accent"], wine_other: ["windows", "t-neutral"], wine_proton: ["atom", "t-violet"],
  game_only: ["app", "t-neutral"], unknown: ["alert", "t-err"] };

export const STATES = { ok: ["Prêt", "Image saine"], in_use: ["En cours", "Jeu lancé : aucune reconstruction possible"],
  modified: ["Tâche", "Une tâche est en file pour cette image"], has_old: [".old", "Ancienne version conservée : à supprimer ou restaurer"] };

// Filtres (menus déroulants à côté de la recherche) : chaque choix montre la
// même icône, de la même couleur, que dans la colonne « Prefix et réglages ».
// Le client se choisit dans l'en-tête (il filtre la liste, voir scopeOf).
const FILTERS = [
  { key: "kind", label: "Type", glyph: "file", all: "Images et dossiers", options: () => [["image", "cartridge", "", "images"], ["folder", "folder", "t-accent", "dossiers de jeu"],
    ["work", "package", "t-violet", "dossiers de travail"], ["missing", "drive", "t-warn", "absents du manager"]] },
  { key: "system", label: "Système", all: "Tous les systèmes", options: () => [...new Set(state.items.map((i) => i.system).filter(Boolean))].sort().map((v) => [v, null, "", cap(v)]) },
  { key: "type", label: "Prefix", all: "Tous les prefix", options: () => [["wine", "windows", "t-accent", "wine"], ["wine_proton", "atom", "t-violet", "proton"], ["game_only", "app", "t-neutral", "aucun"]] },
  { key: "runner", label: "Runner", all: "Tous les runners", options: () => [["default", null, "", "aucun"], ["custom", "cpu", "t-accent", "custom"], ["joined", "clip", "t-accent", "intégré"]] },
  { key: "pad", label: "Manette", glyph: "gamepad", all: "Toutes les manettes", options: () => [["hidraw", "dualsense", "t-violet", "DualSense"], ["xinput", "xbox", "t-off", "Xbox"]] },
  // Synchro des sauvegardes (mode Connecté ; sans état de synchro, aucun choix utile : le filtre disparaît)
  { key: "sync", label: "Synchro", glyph: "refresh", all: "Toutes les synchros", options: () => [["conflict", "alert", "t-warn", "conflit"],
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
  return el("span", { className: `state ${i.state} c-state`, textContent: label, title: `${label} : ${tip}` });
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
      el("strong", { textContent: `${text} · ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` }),
      hint ? el("span", { textContent: hint }) : null));
  };
  clearInterval(busyTimer);
  paint();
  box.hidden = false;
  busyTimer = setInterval(paint, 1000);
  $("btn-refresh").classList.add("is-busy");
  return () => {
    if (--busyDepth > 0) return;
    clearInterval(busyTimer);
    box.hidden = true;
    $("btn-refresh").classList.remove("is-busy");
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

// Filtres en icônes : Type, Manette et Synchro chacun dans son menu ; Système, Prefix, Runner et Extras
// regroupés sous « Plus de filtres » (un menu en sections)
export function renderFilters() {
  const f = state.filter;
  closeMenu();
  const base = scopedItems(), total = base.length;
  const defs = FILTERS.map((def) => {
    // Seuls les choix utiles : au moins un jeu, mais pas tous (le choix en cours reste affiché)
    const options = def.options().map((o) => [...o, base.filter((i) => matches(i, def.key, o[0])).length])
      .filter((o) => o[0] === f[def.key] || (o[4] > 0 && o[4] < total));
    if (!options.length) { f[def.key] = ""; return null; }
    if (!options.some(([v]) => v === f[def.key])) f[def.key] = "";
    return { ...def, total, options, value: f[def.key], onChoose: (value) => { f[def.key] = value; renderLibrary(); } };
  }).filter(Boolean);
  const more = defs.filter((d) => !d.glyph);
  $("filters").replaceChildren(...defs.filter((d) => d.glyph).map((d) => filterDropdown(d)),
    more.length ? filterGroupDropdown({ label: "Plus de filtres", glyph: "filter", groups: more }) : "");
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
    textContent: offline ? `${scope.client.name} est ${linkText(scope.client)} : liste des images installées indisponible. La liste complète reste affichée.`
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
      missing && plural(missing, ["absent du manager", "absents du manager"])].filter(Boolean)
      .reduce((text, part, n, parts) => text + (n === 0 ? "" : n === parts.length - 1 ? " et " : ", ") + part, "");
  };
  // Onglet : tout ce que liste Images sur le manager (images + dossiers de jeu + dossiers de travail), détail en infobulle
  const all = [...state.items, ...workItems()];
  $("count-images").textContent = all.length;
  $("count-images").title = count(all);
  $("lib-count").textContent = count(items);
  $("lib-size").textContent = total ? ` · ${bigSize(total, 2)}` : "";
  // Au-dessus du titre : la machine affichée (pastille d'état et nom), rien pour « Tous »
  const client = chosenClient();
  $("lib-client").hidden = !client;
  if (client) $("lib-client").replaceChildren(el("span", { className: `dot ${linkOf(client).key}`, ariaHidden: "true" }), el("span", { textContent: client.name }));
  // Sous la liste : le compte des lignes affichées quand un filtre en masque
  $("visible-count").textContent = visible.length === base ? "" : `${countLabel(visible.length, base)} affichés`;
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
    // Colonnes : Jeu (nom, puis version, dernière partie, manette, à compresser), Taille, Prefix, Sauvegarde, et
    // Installé sur en mode connecté ; en-têtes en icône et nom. Runner et état sont dans la fiche.
    $("thead").replaceChildren(all,
      el("span", { className: "c-name hsort" }, sortBtn("name", "Jeu"),
        sortBtn("activity", "Dernière partie", "", { first: -1, ico: "clock", bare: true, title: "Trier par dernière partie : en cours, puis la plus récente" })),
      sortBtn("size", "Taille", "r", { ico: "drive", title: "Taille de l'image ou du dossier de jeu" }),
      sortBtn("prefix", "Prefix", "c-prefix", { first: -1, ico: "folder", title: PREFIX_SIZE_TIP }),
      sortBtn("saves", "Sauvegarde", "c-saves", { ico: "save", title: connected() ? "Sauvegarde : état de la synchro, taille, dernière synchro" : "Sauvegarde : taille des sauvegardes sur ce serveur" }),
      ...(connected() ? [headLabel("monitor", "Installé sur", "c-inst")] : []));
    $("rows").replaceChildren(...stagger(visible.map((i) => (i.kind === "workdir" ? workRow(i, enter) : i.kind === "missing" ? missingRow(i, enter) : listRow(i, enter)))));
    if (!visible.length) $("rows").append(empty);
    $("grid").replaceChildren();
  }
  markCurrent();
  renderSelection();
}

// Cellule Jeu : jaquette, nom (et pastille du type de dossier), puis une ligne de faits courts en icônes :
// version (« ? » orange si inconnue), dernière partie, manette DualSense, et seulement les anomalies
function gameCell(i, art, title = i.name, facts = gameFacts(i)) {
  return el("div", { className: "iname c-name" }, art, el("div", { className: "t" }, nameRow(i, title), el("div", { className: "facts" }, ...facts)));
}

const fact = (iconName, text, cls = "", title = "") => el("span", { className: `fact ${cls}`.trim(), title }, icon(iconName, "xs"), text ? el("span", { textContent: text }) : null);

function gameFacts(i) {
  const out = [i.version ? fact("tag", i.version, "mono", "Version") : fact("tag", "?", "warn", "Version inconnue : la renseigner pour suivre les mises à jour")];
  const a = lastActivityOf(i);
  if (a.t) out.push(fact(a.text.startsWith("en cours") ? "play" : "clock", a.text.replace(/^partie /, ""), a.text.startsWith("en cours") ? "live" : "", a.title));
  if (i.hidraw) out.push(el("span", { className: "fact pad", title: "Manette : DualSense (accès direct, clé HIDRAW)", role: "img", ariaLabel: "Manette DualSense" }, icon("dualsense", "xs")));
  out.push(...rowFlags(i));
  return out;
}

// Prefix : icône du type (Wine, Proton, jeu seul) et taille du dossier saves/<jeu> ; vide s'il n'existe pas encore
const PREFIX_ICON = { wine_batocera: "windows", wine_other: "windows", wine_proton: "atom", game_only: "app", unknown: "alert" };
function prefixCell(i) {
  const title = `Prefix : ${typeLong(i.type)}${i.saves_present ? ` · ${size(i.prefix_size)} (sauvegardes, Windows de Proton, caches)` : " · pas encore créé"}`;
  const name = PREFIX_ICON[i.type];
  return el("span", { className: `prefix c-prefix${i.type === "game_only" ? " none" : ""}`, title, ariaLabel: title },
    name ? icon(name, "sm") : null, el("span", { className: "psize", textContent: i.saves_present ? size(i.prefix_size) : "" }));
}

function listRow(i, enter) {
  const row = el("div", { className: `grow item${state.selected.has(i.id) ? " selected" : ""}${enter ? " enter" : ""}` },
    selectBox(i),
    gameCell(i, thumb(i, "thumb", "image")),
    el("span", { className: "gsize", textContent: size(i.size), title: `${i.kind === "folder" ? "Dossier" : "Image"} : ${size(i.size)}` }),
    prefixCell(i),
    saveCell(i),
    connected() ? instCell(i) : null);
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
  const { label, cls } = folderState(i.folder);
  const row = el("div", { className: `grow item work${state.selected.has(i.id) ? " selected" : ""}${enter ? " enter" : ""}` },
    selectBox(i),
    gameCell(i, thumb(i.folder, "thumb", "folder"), i.folder.folder, [
      el("span", { className: `fact badge ${cls === "ok" ? "" : "violet"}`, title: `Compression : ${label}` }, icon("package", "xs"), el("span", { textContent: label.toLowerCase() })),
      i.folder.has_autorun ? null : fact("terminal", "sans autorun", "err", "Sans autorun : il sera proposé à la compression")].filter(Boolean)),
    el("span", { className: "gsize" }),
    el("span", { className: "c-prefix" }),
    el("span", { className: "c-saves" }),
    connected() ? el("span", { className: "c-inst" }) : null);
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
    gameCell(i, missingThumb(i, "thumb"), i.path, [el("span", { className: "fact badge warn", title: `Installé sur ${i.client.name}, mais pas dans la bibliothèque du manager` },
      icon("drive", "xs"), el("span", { textContent: "absent du manager" })), missingButton(i)].filter(Boolean)),
    el("span", { className: "gsize", textContent: i.size ? size(i.size) : "" }),
    el("span", { className: "c-prefix" }),
    saveCell(i),
    el("span", { className: "c-inst" }, el("span", { className: "inst-logo", title: i.client.name }, icon(machineIcon(i.client.id), "sm"))));
}

function missingCard(i) {
  return el("div", { className: "gcard missing" },
    el("div", { className: "gart" }, missingThumb(i, "gcover"), missingState(i)),
    el("div", { className: "meta" }, nameRow(i, i.path),
      el("div", { className: "sub" }, el("span", { textContent: "absent du manager", title: i.size ? size(i.size) : "" }), missingButton(i))));
}

// Ligne 2 de la cellule Jeu : les anomalies et états hors « Prêt » seulement (« Prêt » ne s'affiche pas)
function rowFlags(i) {
  const flags = [];
  const badge = (iconName, text, cls, title) => el("span", { className: `fact badge ${cls}`, title }, icon(iconName, "xs"), el("span", { textContent: text }));
  const f = i.kind === "folder" ? folderOf(i.id) : null;
  if (f?.task) { const { label } = folderState(f); flags.push(badge("package", label.toLowerCase(), "accent", `Compression : ${label}`)); }
  else if (f && toPack(f)) flags.push(badge("folder", "à compresser", "warn", "Dossier de jeu pas encore empaqueté en .wsquashfs"));
  if (f?.image_exists) flags.push(badge("check", "compressé", "", "L'image .wsquashfs de ce dossier existe : le dossier peut être supprimé (menu … de la fiche, ou corbeille de la barre de sélection)"));
  if (i.kind !== "folder" && !i.cmd) flags.push(badge("terminal", "sans autorun", "err", "Le lanceur ne sait pas quel exécutable démarrer"));
  if ((i.override || []).length) flags.push(badge("filepen", "surcharge", "warn", "Surcharge à inscrire : réglage appliqué hors de l'image"));
  if (i.state === "in_use") flags.push(badge("play", "en cours", "accent", "Jeu lancé : aucune reconstruction possible"));
  else if (i.state === "modified") flags.push(badge("clock", "tâche", "accent", "Une tâche est en file pour cette image"));
  if (i.has_old) flags.push(badge("history", ".old", "warn", "Ancienne version conservée : à supprimer ou restaurer"));
  if (i.attach) flags.push(badge("terminal", "attach", "", `Commande pendant le jeu : ${i.attach}`));
  return flags;
}

// Images absentes ou illisibles dont l'ancienne version (.old) est saine
// (coupure pendant un échange, par exemple) : remise en un clic
async function loadRecovery() {
  let damaged = [];
  try { damaged = await api("/api/recovery"); } catch { /* serveur plus ancien */ }
  $("recovery").replaceChildren(...damaged.map((d) => {
    // Retouche en place interrompue : pas d'ancienne version, la retouche est seulement annulée
    const edit = d.old.endsWith(".sb-old");
    const fix = el("button", { className: "btn danger sm", textContent: edit ? "Annuler la retouche" : "Remettre l'ancienne version" });
    fix.onclick = async () => {
      if (!confirm(edit ? `Annuler la dernière retouche de ${d.id} ?` : `Remettre l'ancienne version de ${d.id} (${size(d.old_size)}) ?`)) return;
      try {
        await api("/api/recovery/restore", { method: "POST", body: { old: d.old } });
        await loadLibrary();
      } catch (error) { alert(error.message); }
    };
    return el("div", { className: "notice err" }, icon("alert"),
      el("div", { className: "body" }, el("span", { textContent: `${d.id} : ${d.problem}. ${edit ? "La dernière retouche peut être annulée." : "L'ancienne version (.old) est intacte."}` }),
        el("div", { className: "row" }, fix)));
  }));
}

// Pastilles « À traiter » : seules celles dont le compteur est non nul ; un clic filtre, un deuxième le retire
const SPECIALS = [   // [filtre, libellés (un, plusieurs), icône, ton, test, explication]
  ["noautorun", ["sans autorun", "sans autorun"], "terminal", "err", (i) => !i.cmd && i.kind !== "missing" && i.kind !== "folder" && i.kind !== "workdir",
    "Le lanceur ne sait pas quel exécutable démarrer. Proposer un autorun depuis la fiche."],
  ["override", ["surcharge à inscrire", "surcharges à inscrire"], "filepen", "warn", (i) => (i.override || []).length > 0,
    "Un autorun temporaire attend d'être écrit dans l'image."],
  ["pack", ["dossier à compresser", "dossiers à compresser"], "package", "violet", (i) => toPack(folderOf(i.id)),
    "Dossiers de jeu pas encore empaquetés en .wsquashfs."],
  ["noversion", ["sans version", "sans version"], "tag", "accent", (i) => !i.version && i.kind !== "workdir" && i.kind !== "missing",
    "Renseigner la version pour suivre les mises à jour."],
  ["conflict", ["conflit de sauvegarde", "conflits de sauvegarde"], "alert", "warn", (i) => syncOfItem(i)?.sync.kind === "conflict",
    "Sauvegarde modifiée des deux côtés : choisir la version à garder."],
  ["sync", ["sauvegarde à synchroniser", "sauvegardes à synchroniser"], "refresh", "accent", (i) => ["send", "get"].includes(syncOfItem(i)?.sync.kind),
    "Un client a une copie en avance ou en retard."],
  ["old", ["ancienne version à trier", "anciennes versions à trier"], "history", "warn", (i) => Boolean(i.has_old),
    "Ancienne version (.old) à supprimer ou restaurer."],
  ["inuse", ["en cours", "en cours"], "play", "accent", (i) => i.state === "in_use", "Jeu lancé : aucune reconstruction possible."],
];

export function renderTodo() {
  const special = state.filter.special, items = scopedItems();
  const chips = [];
  for (const [id, [one, many], iconName, tone, test, tip] of SPECIALS) {
    const n = items.filter(test).length;
    if (!n) continue;
    const on = special === id;
    chips.push(todoChip(n, n > 1 ? many : one, iconName, tone, on, () => {
      state.filter.special = on ? "" : id;
      renderLibrary();
    }, tip));
  }
  const failed = state.tasks.filter((t) => t.status === "failed").length;
  if (failed) { const chip = todoChip(failed, `${failed > 1 ? "tâches" : "tâche"} en échec`, "alert", "err", false, openTasks); chip.title = "Tâches en échec : un clic ouvre la file des tâches."; chips.push(chip); }
  const active = SPECIALS.find((d) => d[0] === special);      // filtre actif, rappelé dans la barre
  paintTodo({ todo: "todo", clear: "filter-clear" }, chips, active ? cap(active[1][0]) : "");
}

function renderSelection() {
  // Unité : « images » tant que la sélection ne contient que des images
  const unit = [...state.selected].every((id) => { const i = state.byId?.get(id); return i && isImage(i); }) ? IMAGES : ["élément", "éléments"];
  toggleSelbar($("selection"), state.selected.size, $("sel-count"), unit);
  $("main").classList.toggle("has-selection", state.selected.size > 0);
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
  $("btn-sel-clear").onclick = () => { state.selected.clear(); $("main").classList.remove("selecting"); paintSelectMode(); renderLibrary(); };
  // Traiter en masse : affiche les cases à cocher de chaque ligne (sinon visibles au survol, ou dès qu'une
  // ligne est cochée) ; un second clic les masque et vide la sélection
  $("btn-lib-select").onclick = () => {
    const on = !$("main").classList.contains("selecting");
    $("main").classList.toggle("selecting", on);
    if (!on && state.selected.size) { state.selected.clear(); renderLibrary(); }
    paintSelectMode();
  };
}

function paintSelectMode() {
  const on = $("main").classList.contains("selecting");
  $("btn-lib-select").setAttribute("aria-pressed", String(on));
  $("btn-lib-select").classList.toggle("on", on);
}
