// config.js — Configuration : réglages communs du lanceur, en couches comme le lanceur les lit.
// Le client choisi en haut de page donne la couche « machine » (fichiers chez son agent) ; le menu
// Plateforme donne la couche « plateforme » (_defaults.autorun et _optiscaler.ini du dossier du système),
// avec en regard la valeur héritée de la machine. « Toutes les plateformes » : on règle la machine.
// Enregistrer : aperçu des changements, puis confirmation.

import { api } from "./api.js";
import { $, el, emptyState, helpLink, icon, state, storage, toast, withTip } from "./core.js";
import { notice } from "./detail/autorun.js";
import { filterDropdown } from "./menu.js";
import { connected } from "./mode.js";
import { iniBody, iniDirty, iniPreset, optiscalerDraft, optiscalerNode } from "./config-optiscaler.js";

const PLATFORM_KEY = "wsfs-config-platform";

const cfg = {
  keys: null,            // /api/config/keys : groupes, aide, préréglages
  machines: [],          // clients associés (GPU, OptiScaler)
  folders: [],           // plateformes
  platform: "",          // plateforme choisie ("" : toutes → couche machine)
  scopeSig: "",          // portée de la fiche affichée
  scope: null,           // { kind: "machine" | "folder", id, machine }
  view: null,            // fiche lue
  inherit: null,         // fiche de la machine, pour les valeurs héritées d'une plateforme
  values: {},            // réglages du lanceur : { CLÉ: valeur }
  raw: null,             // texte brut du defaults.autorun, null : formulaire
  ini: null,             // brouillon OptiScaler
  loaded: false,
};

const GROUP_KEYS = () => cfg.keys.groups.flatMap((g) => g.keys.map((k) => k.key));

// Client de l'en-tête retenu pour la machine (null : « Tous », mode autonome ou client inconnu)
function chosenMachine() {
  if (!connected() || state.client === "all") return null;
  return cfg.machines.find((m) => m.id === state.client) ?? null;
}

function scopeOf() {
  const machine = chosenMachine();
  if (cfg.platform) return { kind: "folder", id: cfg.platform, machine };
  return machine ? { kind: "machine", id: machine.id, machine } : null;
}

const sigOf = (scope) => (scope ? `${scope.kind}:${scope.id}:${scope.machine?.id ?? ""}` : "");

function base(scope = cfg.scope) {
  return scope.kind === "machine" ? `/api/config/machines/${encodeURIComponent(scope.id)}`
    : `/api/config/folders/${encodeURIComponent(scope.id)}`;
}
const machineQuery = () => (cfg.scope?.kind === "folder" && cfg.scope.machine ? `machine=${encodeURIComponent(cfg.scope.machine.id)}` : "");
const withQuery = (path, ...parts) => {
  const q = parts.filter(Boolean).join("&");
  return q ? `${path}?${q}` : path;
};

const gpuText = (gpu) => (gpu ? [gpu.nvidia && "NVIDIA", gpu.amd && "AMD"].filter(Boolean).join(" + ") || "GPU non reconnu" : "");

// ------------------------------------------------------------------ chargement

export async function loadConfig() {
  if (!cfg.loaded) $("c-body").replaceChildren(busy("Lecture des clients et des plateformes…"));
  try {
    cfg.keys ??= await api("/api/config/keys");
    const [machines, folders] = await Promise.all([api("/api/config/machines?probe=false"), api("/api/config/folders")]);
    cfg.machines = machines.machines;
    cfg.folders = folders.folders;
    cfg.loaded = true;
  } catch (error) {
    $("c-body").replaceChildren(notice("err", error.message));
    return;
  }
  if (!cfg.platform) cfg.platform = storage.get(PLATFORM_KEY) || "";
  if (cfg.platform && !cfg.folders.some((f) => f.id === cfg.platform)) cfg.platform = "";
  cfg.scopeSig = "";            // relue : un autre onglet a pu écrire
  paintConfig();
}

// Redessine la page : appelée au chargement, au changement de plateforme et de client (en-tête)
export function paintConfig() {
  if (!cfg.loaded || document.body.dataset.view !== "config") return;
  paintFilters();
  const scope = scopeOf();
  const sig = sigOf(scope);
  if (sig === cfg.scopeSig) return;
  if (cfg.view && dirty()) toast("Modifications non enregistrées abandonnées", "alert");
  cfg.scopeSig = sig;
  cfg.scope = scope;
  cfg.view = null;
  if (!scope) { paintEmpty(); return; }
  openScope();
}

function paintFilters() {
  const options = cfg.folders.map((f) => [f.id, f.defaults || f.optiscaler ? "check" : null, "t-accent", f.system, null]);
  $("c-filters").replaceChildren(...(cfg.folders.length ? [filterDropdown({
    label: "Plateforme", all: "Toutes les plateformes", total: null, options, value: cfg.platform,
    onChoose: (value) => {
      if (value !== cfg.platform && dirty() && !confirm("Changer de plateforme sans enregistrer les modifications ?")) return;
      cfg.platform = value;
      storage.set(PLATFORM_KEY, value);
      cfg.view = null;          // l'abandon vient d'être accepté
      paintConfig();
    } })] : []));
}

function paintEmpty() {
  $("c-actions").hidden = true;
  const hasClients = connected() && cfg.machines.length;
  $("c-summary").textContent = "";
  $("c-body").replaceChildren(hasClients
    ? emptyState("monitor", "Sélectionne un client", "Choisis un client en haut de page pour régler sa machine, ou une plateforme dans le menu.")
    : emptyState("folder", "Choisis une plateforme", "Les réglages d'une plateforme s'écrivent à côté de ses images (_defaults.autorun)."));
}

const busy = (text) => el("div", { className: "notice info", role: "status" }, el("span", { className: "spinner" }), el("span", { textContent: text }));

// Client éteint ou hors réseau : cas normal (chaque client fonctionne sans le manager), pas une panne
function offline(machine, detail) {
  const retry = el("button", { type: "button", className: "btn secondary sm" }, icon("refresh", "sm"), el("span", { textContent: "Réessayer" }));
  retry.onclick = () => { cfg.scopeSig = ""; paintConfig(); };
  const box = emptyState("wifi", `${machine.name} est hors ligne`,
    "Ses réglages s'affichent quand il est allumé, sur le même réseau, avec son lanceur en marche (wsquashfs-launcher --agent). "
    + "Il fonctionne normalement sans le manager : ses jeux se lancent et ses réglages restent ceux qu'il a.");
  box.append(retry, el("details", { className: "muted fine" }, el("summary", { textContent: "Détail" }), el("span", { textContent: detail })));
  return box;
}

async function openScope() {
  const scope = cfg.scope, sig = cfg.scopeSig;
  $("c-actions").hidden = true;
  $("c-body").replaceChildren(busy(scope.kind === "machine" ? `Lecture de ${scope.machine.name}…` : "Lecture…"));
  let view, inherit = null;
  try {
    [view, inherit] = await Promise.all([
      api(withQuery(base(scope), scope.kind === "folder" && scope.machine ? `machine=${encodeURIComponent(scope.machine.id)}` : "")),
      scope.kind === "folder" && scope.machine ? api(base({ kind: "machine", id: scope.machine.id })).catch(() => null) : null,
    ]);
  } catch (error) {
    if (sig !== cfg.scopeSig) return;
    $("c-body").replaceChildren(error.status === 502 && scope.kind === "machine" ? offline(scope.machine, error.message)
      : notice("err", error.message));
    return;
  }
  if (sig !== cfg.scopeSig) return;        // un autre choix entre-temps
  cfg.view = view;
  cfg.inherit = inherit;
  cfg.values = { ...view.defaults.values };
  cfg.raw = null;
  cfg.ini = optiscalerDraft(view.optiscaler);
  paint();
}

// ------------------------------------------------------------------ page

function dirtyDefaults() {
  const v = cfg.view;
  if (!v) return false;
  if (cfg.raw !== null) return cfg.raw !== v.defaults.text;
  return GROUP_KEYS().some((k) => (cfg.values[k] ?? "") !== (v.defaults.values[k] ?? ""));
}

const dirty = () => dirtyDefaults() || Boolean(cfg.ini && iniDirty(cfg.ini));

function paint() {
  const v = cfg.view, scope = cfg.scope;
  if (scope.kind === "machine") {
    const opti = v.optiscaler.installed ? `OptiScaler ${v.optiscaler.version}`.trim() : "OptiScaler non installé";
    // Résumé du matériel détecté par le lanceur (« Steam Deck OLED · GPU intégré · fsync ») si présent
    $("c-summary").textContent = `${v.machine.name} · ${[v.hardware?.summary || gpuText(v.gpu), opti].filter(Boolean).join(" · ")}`;
  } else {
    $("c-summary").textContent = `Plateforme ${v.folder.system}${scope.machine ? ` · valeurs héritées de ${scope.machine.name}` : ""}`;
  }
  const nodes = [];
  const intro = scope.kind === "machine"
    ? `Réglages de ${v.machine.name} pour toutes les plateformes. Une plateforme ou un jeu peut les remplacer.`
    : `Réglages de la plateforme ${v.folder.system}, écrits à côté de ses images : ils remplacent ceux de la machine.`;
  nodes.push(el("p", { className: "muted fine", textContent: intro }));
  for (const text of new Set([...v.warnings.lanceur])) nodes.push(notice("info", text));
  const profile = profileSection();
  if (profile) nodes.push(profile);
  // Deux onglets, Lanceur et OptiScaler : un seul enregistrement pour les deux (barre du bas)
  cfg.tab ??= storage.get(TAB_KEY) === "optiscaler" ? "optiscaler" : "lanceur";
  nodes.push(tabBar());
  nodes.push(cfg.tab === "optiscaler"
    ? el("section", { className: "cfg-sec", role: "tabpanel" }, ...optiscalerNodes())
    : el("section", { className: "cfg-sec", role: "tabpanel" }, ...lanceurNodes()));
  $("c-body").replaceChildren(...nodes);
  $("c-actions").hidden = false;
  refreshSave();
}

const TAB_KEY = "wsq-config-tab";
const TABS = [["lanceur", "Lanceur", () => dirtyDefaults()], ["optiscaler", "OptiScaler", () => Boolean(cfg.ini && iniDirty(cfg.ini))]];

// Onglets : un point signale l'onglet qui a des modifications non enregistrées
function tabBar() {
  return el("div", { className: "pills cfg-tabs", role: "tablist" }, ...TABS.map(([id, label]) => {
    const b = el("button", { type: "button", role: "tab", className: cfg.tab === id ? "on" : "", "aria-selected": String(cfg.tab === id) },
      el("span", { textContent: label }), el("span", { className: "cfg-tabdot", hidden: true, title: "Modifications non enregistrées" }));
    b.dataset.tab = id;
    b.onclick = () => {
      if (cfg.tab === id) return;
      cfg.tab = id;
      storage.set(TAB_KEY, id);
      paint();
    };
    return b;
  }));
}

function refreshSave() {
  for (const [id, , isDirty] of TABS) {
    const dot = document.querySelector(`.cfg-tabs [data-tab="${id}"] .cfg-tabdot`);
    if (dot) dot.hidden = !isDirty();
  }
  const d = dirty();
  $("c-save").disabled = !d;
  $("c-reset").disabled = !d;
  $("c-dirty").textContent = d ? "Modifications non enregistrées" : "";
}

// ------------------------------------------------------------------ lanceur

function lanceurNodes() {
  if (cfg.raw !== null) {
    const area = el("textarea", { rows: 12, spellcheck: false, value: cfg.raw });
    area.oninput = () => { cfg.raw = area.value; refreshSave(); };
    return [area, el("div", { className: "cfg-tools" }, rawToggle())];
  }
  // Clés avancées : repliées à la fin de la section ; ouvertes si l'une d'elles est réglée
  const groups = cfg.keys.groups.map((group) => {
    const rows = group.keys.filter((item) => !item.advanced).map((item) => keyRow(item));
    return rows.length ? el("div", { className: "cfg-group" }, el("p", { className: "dsec", textContent: group.title }), ...rows) : null;
  }).filter(Boolean);
  const advanced = cfg.keys.groups.flatMap((group) => group.keys.filter((item) => item.advanced));
  const nodes = [el("div", { className: "cfg-cols" }, ...groups), el("div", { className: "cfg-tools" }, rawToggle())];
  if (advanced.length) {
    const set = advanced.filter((item) => (cfg.values[item.key] ?? "") !== "").length;
    nodes.push(el("details", { className: "cfg-more", open: set > 0 },
      el("summary", {}, el("span", { textContent: "Avancé : à ne toucher que pour un jeu précis" }),
        el("small", { className: "muted", textContent: set ? `${set} réglée${set > 1 ? "s" : ""}` : "aucune réglée" })),
      el("div", { className: "cfg-group cfg-cols2" }, ...advanced.map((item) => keyRow(item)))));
  }
  return nodes;
}

// Valeur héritée de la machine pour une plateforme (fichier ou variable WSQUASHFS_*), sinon défaut du lanceur
function inherited(key) {
  const m = cfg.inherit, name = cfg.scope.machine?.name;
  if (cfg.scope.kind !== "folder" || !m) return "";
  const env = m.env?.find((e) => e.key === key);
  if (env) return `hérité de ${name} (${env.var})`;
  const value = m.defaults.values[key];
  return value ? `hérité : ${value} (${name})` : "";
}

// Valeur par défaut du lanceur, lisible (« Par défaut : aucun » si vide)
const defaultText = (item) => `Par défaut : ${item.default ? (item.values?.[item.default] ?? item.default) : "aucun"}`;

function keyRow(item) {
  const current = cfg.values[item.key] ?? "";
  const envVar = cfg.scope.kind === "machine" ? cfg.view.env?.find((e) => e.key === item.key) : null;
  const fallback = inherited(item.key) || defaultText(item);
  let control;
  if (item.choices.length) {
    const options = [...new Set([...item.choices, ...(current && !item.choices.includes(current) ? [current] : [])])];
    control = el("select", {}, new Option(fallback, ""), ...options.map((o) => new Option(item.values?.[o] ?? o, o)));
    control.value = current;
    control.onchange = () => { cfg.values[item.key] = control.value; refreshSave(); };
  } else {
    control = el("input", { value: current, placeholder: fallback, spellcheck: false, autocomplete: "off" });
    control.oninput = () => { cfg.values[item.key] = control.value.trim(); refreshSave(); };
  }
  return el("div", { className: "cfg-kv" },
    el("label", { className: "cfg-k", title: item.help },
      el("span", { className: "cfg-kt" }, el("b", { textContent: item.label || item.key }), el("code", { textContent: item.key })),
      item.what ? el("small", { className: "muted", textContent: item.what }) : null,
      item.when ? el("small", { className: "cfg-when", textContent: item.when }) : null),
    control,
    el("span", { className: "cfg-end" },
      recommendChip(item, current),
      envVar ? el("span", { className: "chip plain t-err", title: `La variable ${envVar.var} posée sur le client l'emporte sur ce fichier`,
        textContent: envVar.var }) : null,
      helpLink(`hk-${item.key}`, "Aide")));
}

// « Conseillé » : la valeur du profil recommandé pour ce client, si elle diffère de la valeur effective
function recommendChip(item, current) {
  const rec = cfg.view.presets?.find((p) => p.recommended);
  if (!item.graphic || !rec || rec.values?.[item.key] === undefined) return null;
  const want = rec.values[item.key] || item.default || "";
  if (want === (current || item.default || "")) return null;
  return el("span", { className: "chip plain t-ok", title: `Valeur du profil ${rec.label} conseillé pour ce client`,
    textContent: `Conseillé : ${want ? (item.values?.[want] ?? want) : "aucun"}` });
}

// ------------------------------------------------------------------ profils

const allItems = () => cfg.keys.groups.flatMap((g) => g.keys);
const itemOf = (key) => allItems().find((k) => k.key === key);
const valueText = (key, value) => (value === "" ? "défaut du lanceur" : (itemOf(key)?.values?.[value] ?? value));

// Profils : cartes qui remplissent le formulaire (rien n'est écrit avant « Enregistrer »)
function profileSection() {
  const presets = cfg.view.presets || [];
  if (!presets.length) return null;
  const prof = cfg.view.profile || null;
  const addon = presets.find((p) => p.addon && p.ini?.length);
  const nodes = [
    profileStatus(prof),
    el("p", { className: "muted fine", textContent: "Choisis un profil selon l'usage de cette machine : il remplit le formulaire ci-dessous, rien n'est écrit avant « Enregistrer »." }),
    el("div", { className: "cfg-pgrid" }, ...presets.filter((p) => !p.addon).map((p) => profileCard(p, prof))),
  ];
  if (addon) nodes.push(addonToggle(addon));
  return el("section", { className: "cfg-profile" }, ...nodes);
}

// État du profil d'après les réglages ENREGISTRÉS (serveur), pas le formulaire
function profileStatus(prof) {
  const folder = cfg.scope.kind === "folder";
  const lead = folder ? "Profil de cette plateforme" : "Profil en place";
  const parts = [];
  if (!prof?.label) parts.push(folder ? `${lead} : personnalisé` : "Personnalisé");
  else if (prof.exact) parts.push(`${lead} : `, el("b", { textContent: prof.label }));
  else parts.push(folder ? `${lead} : personnalisé, proche de ` : "Personnalisé, proche de ", el("b", { textContent: prof.label }));
  if (prof?.addons?.includes("framegen")) parts.push(" + Génération d'images");
  const gaps = prof?.gaps || [];
  if (prof?.label && !prof.exact && gaps.length) {
    const n = gaps.length;
    parts.push(withTip(el("span", { textContent: ` · ${n} écart${n > 1 ? "s" : ""}` }), "Écarts avec le profil",
      gaps.map((g) => `${g.label} : ${g.actual} au lieu de ${g.expected}`)));
  }
  if (dirty()) parts.push(el("span", { className: "muted", textContent: " (avant tes modifications)" }));
  return el("p", { className: "cfg-pstatus" }, ...parts);
}

function profileCard(p, prof) {
  const current = Boolean(prof?.exact && prof.id === p.id);
  const lines = [
    ...Object.entries(p.values || {}).map(([k, v]) => `${itemOf(k)?.label || k} : ${valueText(k, v)}`),
    ...(p.ini || []).map((i) => `[${i.section}] ${i.key}=${i.value}`),
  ];
  const chips = [
    p.recommended ? el("span", { className: "chip plain t-ok", textContent: "Recommandé pour ce client" }) : null,
    current ? el("span", { className: "chip plain t-accent", textContent: "En place" }) : null,
  ].filter(Boolean);
  const card = el("button", { type: "button",
    className: `cfg-pcard${current ? " is-current" : ""}${p.recommended ? " is-rec" : ""}`,
    disabled: !p.available || cfg.raw !== null },
    el("b", { textContent: p.label }),
    el("small", { className: "muted", textContent: p.pitch || "" }),
    p.note ? el("small", { className: "cfg-pnote", textContent: p.note }) : null,
    !p.available && p.reason ? el("small", { className: "cfg-pnote", textContent: p.reason }) : null,
    chips.length ? el("span", { className: "cfg-pchips" }, ...chips) : null);
  if (p.available) withTip(card, p.label, lines.length ? lines : ["Aucun changement"], false);
  else card.title = p.reason || "";
  card.onclick = () => applyProfile(p);
  return card;
}

// Remplit le formulaire : chaque clé graphique prend la valeur du profil (ou le défaut), puis les entrées OptiScaler
function applyProfile(p) {
  for (const item of allItems().filter((k) => k.graphic)) cfg.values[item.key] = p.values?.[item.key] ?? "";
  for (const i of p.ini || []) iniPreset(cfg.ini, i.section, i.key, i.value);
  toast(`Profil ${p.label} appliqué au formulaire : vérifie puis enregistre`);
  paint();
}

// Génération d'images (FSR 3) : bascule d'aspect, pressée si ses entrées OptiScaler sont déjà en place
function addonToggle(p) {
  const on = p.ini.every((i) => cfg.ini.values[i.section]?.[i.key] === i.value);
  const b = el("button", { type: "button", className: `btn secondary sm${on ? " is-on" : ""}`,
    disabled: !p.available || cfg.raw !== null, title: p.available ? "" : (p.reason || ""), "aria-pressed": String(on) },
    el("span", { textContent: "Génération d'images (FSR 3)" }));
  b.onclick = () => {
    for (const i of p.ini) iniPreset(cfg.ini, i.section, i.key, i.value);
    toast("Génération d'images appliquée au formulaire : vérifie puis enregistre");
    paint();
  };
  return el("div", { className: "cfg-addon" }, b, el("small", { className: "muted", textContent: p.pitch || "" }));
}

// Bascule formulaire / texte brut : pas au milieu d'une modification (elle serait perdue)
function rawToggle() {
  const on = cfg.raw !== null;
  const b = el("button", { type: "button", className: "btn bare sm", disabled: !on && dirtyDefaults(),
    title: "Éditer le fichier tel quel (après enregistrement ou annulation)" },
    el("span", { textContent: on ? "Formulaire" : "Texte brut" }));
  b.onclick = () => {
    cfg.raw = on ? null : cfg.view.defaults.text;
    paint();
  };
  return b;
}

// ------------------------------------------------------------------ OptiScaler

// Valeurs du modèle partiel de la machine, pour les montrer en regard d'une plateforme
function inheritedIni() {
  const sections = cfg.scope.kind === "folder" ? cfg.inherit?.optiscaler?.sections : null;
  const out = {};
  for (const s of sections || []) for (const k of s.keys) if (k.override) (out[s.name] ??= {})[k.key] = k.value;
  return out;
}

function optiscalerNodes() {
  const v = cfg.view, scope = cfg.scope, nodes = [];
  if (scope.kind === "machine" && !v.optiscaler.installed) {
    return [notice("info", `OptiScaler n'est pas installé sur ${v.machine.name} : wsquashfs-launcher --setup optiscaler.`)];
  }
  for (const text of v.warnings.optiscaler) if (!v.warnings.lanceur.includes(text)) nodes.push(notice("info", text));
  nodes.push(optiscalerNode(cfg.ini, refreshSave, paint, { inherited: inheritedIni(), from: scope.machine?.name ?? "" }));
  return nodes;
}

// ------------------------------------------------------------------ enregistrement

// Aperçu de chaque fichier modifié, confirmation, puis écriture (409 : la page est relue)
async function save() {
  const v = cfg.view, jobs = [];
  if (dirtyDefaults()) {
    const body = cfg.raw !== null ? { text: cfg.raw, base_sha: v.defaults.sha }
      : { values: Object.fromEntries(GROUP_KEYS().map((k) => [k, cfg.values[k] ?? ""])), base_sha: v.defaults.sha };
    jobs.push({ label: "Réglages du lanceur", path: `${base()}/defaults`, query: "", body });
  }
  if (cfg.ini && iniDirty(cfg.ini)) {
    jobs.push({ label: "OptiScaler.ini", path: `${base()}/optiscaler`, query: machineQuery(), body: iniBody(cfg.ini, v.optiscaler.sha) });
  }
  if (!jobs.length) return;
  let previews;
  try {
    previews = await Promise.all(jobs.map((j) => api(withQuery(j.path, "preview=1", j.query), { method: "PUT", body: j.body })));
  } catch (error) {
    toast(error.message, "alert", true);
    return;
  }
  const changes = jobs.map((job, i) => ({ ...job, diff: previews[i].diff })).filter((c) => c.diff);
  if (!changes.length) { toast("Aucun changement à enregistrer"); return; }
  if (!(await confirmSave(changes))) return;
  try {
    for (const change of changes) await api(withQuery(change.path, change.query), { method: "PUT", body: change.body });
    toast("Réglages enregistrés");
  } catch (error) {
    toast(error.message, "alert", true);
  }
  cfg.view = null;
  await loadConfig();
}

// Fenêtre d'aperçu : diff de chaque fichier ; résout true si l'utilisateur confirme
function confirmSave(changes) {
  const dlg = $("dlg-config");
  $("dc-body").replaceChildren(...changes.map((c) => el("div", { className: "cfg-diff" },
    el("p", { className: "dsec", textContent: c.label }), el("pre", { className: "cfg-pre", textContent: c.diff }))));
  let answer = false;
  $("dc-ok").onclick = () => { answer = true; dlg.close(); };
  $("dc-cancel").onclick = () => dlg.close();
  return new Promise((resolve) => {
    dlg.addEventListener("close", () => resolve(answer), { once: true });
    dlg.showModal();
  });
}

export function init() {
  $("c-reset").onclick = () => {
    if (!dirty() || !confirm("Abandonner les modifications ?")) return;
    cfg.scopeSig = "";
    cfg.view = null;
    paintConfig();
  };
  $("c-save").onclick = save;
}
