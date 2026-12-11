// pack.js — Dossiers de jeu (`*.pc`) et de travail (`*.wine`) dans Images : données de /api/folders,
// compression (analyse et autorun, une carte par dossier), suppression vérifiée, illustrations.

import { openCover, openCoverLot } from "./art-choice.js";
import { reportSkipped } from "./actions.js";
import { api } from "./api.js";
import { forgetArt } from "./art.js";
import { $, badge, el, folderKind, helpLink, icon, size, state } from "./core.js";
import { renderLibrary } from "./library.js";
import { notice, proposalItems } from "./detail/autorun.js";
import { renderDetailHeader } from "./detail/detail.js";
import { autorunEditor } from "./detail/kv-form.js";
import { currentFolder, folderState, init as initFolderDetail, openFolder, refreshFolder } from "./folder-detail.js";
import { queued } from "./tasks.js";
import { whenOf } from "./when.js";

export { currentFolder, folderState, openFolder };

// items : réponse de /api/folders ; byId : par identifiant (celui d'un `.pc` est aussi celui de sa ligne Images)
export const pack = { items: [], byId: new Map(), loaded: false };

export async function loadFolders() {
  try {
    pack.items = await api("/api/folders");
  } catch {
    return;                               // liste des images intacte ; dossiers relus au prochain passage
  }
  pack.byId = new Map(pack.items.map((f) => [f.id, f]));
  pack.loaded = true;
  for (const id of [...state.selected]) if (!state.byId?.has(id) && !pack.byId.has(id)) state.selected.delete(id);
  renderLibrary();
  refreshFolder(pack.items);
}

export const folderOf = (id) => pack.byId.get(id);

// À compresser : pas encore d'image, pas de tâche en file
export const toPack = (f) => Boolean(f) && !f.image_exists && !f.task;

// Dossiers de travail (`*.wine`) : lignes à part dans Images (pas des jeux de la ludothèque).
// Champs neutres pour les filtres et le tri de la bibliothèque.
export function workItems() {
  return pack.items.filter((f) => f.kind === "wine").map((f) => ({
    id: f.id, kind: "workdir", folder: f, name: f.name, system: f.system, type: "wine_batocera",
    runner: "default", hidraw: false, extras: [], override: [], version: "", cmd: f.has_autorun ? "autorun.cmd" : "",
  }));
}

// Dossiers de la sélection (`.pc` et `.wine`)
export const selectedFolders = () => [...state.selected].map(folderOf).filter(Boolean);

// Illustrations écrites dans des dossiers : relues partout. Un `.pc` est affiché comme un jeu (« image »,
// « poster ») dans la liste et sa fiche, comme un dossier (« folder ») ailleurs.
export function coversWritten(list) {
  for (const f of list) for (const source of ["image", "poster", "folder", "folder-poster"]) forgetArt(f, source);
  if (list.some((f) => f.id === state.current?.id)) renderDetailHeader();
  loadFolders();
}

// Illustration d'un dossier : galerie (aperçu)
export function coverOf(f) {
  openCover(f, { dossier: true, onApplied: () => coversWritten([f]) });
}

export function coverFolders(list) {
  openCoverLot(list.map((f) => f.id), {
    dossier: true, items: new Map(list.map((f) => [f.id, f])),
    onApplied: coversWritten,
  });
}

// Supprime les dossiers déjà compressés de la liste (l'image de chacun est vérifiée avant)
export async function deleteFolders(list) {
  const ids = list.filter((f) => f.image_exists).map((f) => f.id);
  if (!ids.length) { alert("Aucun dossier sélectionné n'a encore son image .wsquashfs."); return; }
  if (!confirm(`Supprimer DÉFINITIVEMENT ${ids.length} dossier(s) déjà compressé(s) ? L'image de chacun est vérifiée avant.`)) return;
  try {
    const data = await api("/api/folders/delete", { method: "POST", body: { ids } });
    reportSkipped(data.skipped);
  } catch (error) { alert(error.message); }
  for (const id of ids) state.selected.delete(id);
  loadFolders();
}

// Revue : une carte par dossier, analysée l'une après l'autre
const review = { cards: [] };

function renderCard(card) {
  const r = card.report, node = card.node;
  const include = el("input", { type: "checkbox", checked: card.include, disabled: card.sent, title: "Inclure ce dossier" });
  include.onchange = () => { card.include = include.checked; node.classList.toggle("off", !card.include); updatePackButton(); };
  const head = el("div", { className: "head" }, include, el("strong", { textContent: card.folder.name, title: card.folder.folder }), folderKind(card.folder),
    badge(r.prefix === "none" ? "jeu seul" : `prefix ${r.prefix}${r.arch ? " " + r.arch : ""}`, r.prefix === "none" ? "" : "violet"),
    r.engine ? badge(r.engine, "info") : null,
    el("span", { className: "muted", style: "font-size:12.5px", textContent: `${size(r.size)} · ${r.file_count} fichiers` }),
    card.folder.image_exists ? badge("image déjà présente", "err") : null,
    card.sent ? badge("envoyé dans la file", "ok") : null);
  node.replaceChildren(head);
  node.classList.toggle("off", !card.include);

  const choice = el("div", { className: "row" });
  const radio = (value, label, disabled = false) => {
    const input = el("input", { type: "radio", name: `src-${card.folder.id}`, value, checked: card.source === value, disabled });
    input.onchange = () => { card.source = value; renderCard(card); updatePackButton(); };
    return el("label", {}, input, label);
  };
  choice.append(radio("existing", "Autorun existant", !r.existing), radio("generated", "Autorun proposé"),
    el("span", { className: "muted", style: "font-size:12.5px", textContent: `recommandé : ${r.recommended === "existing" ? "existant" : "proposé"}` }));
  node.append(choice);

  const left = el("div"), right = el("div");
  if (card.source === "existing" && r.existing) {
    // Autorun du dossier, modifiable : gardé tel quel (octets d'origine) s'il n'est pas touché
    const editor = autorunEditor(card.existingText, { onChange: (text) => { card.existingText = text; updatePackButton(); } });
    left.append(editor.node);
    if (r.existing.issues.length) left.append(el("ul", { className: "issues" }, ...r.existing.issues.map((i) => el("li", { className: i.level, textContent: i.message }))));
  } else {
    const select = el("select", {}, ...r.candidates.map((c) => new Option(`${c.path}  (score ${c.score}${c.bits ? `, ${c.bits} bits` : ""}${c.version ? `, v${c.version}` : ""})`, c.path)));
    select.value = r.chosen || "";
    select.onchange = () => analyzeCard(card, select.value);
    const editor = autorunEditor(card.text, { onChange: (text) => { card.text = text; updatePackButton(); } });
    left.append(r.candidates.length ? el("label", { className: "muted" }, "Exécutable ", select) : notice("err", "Aucun exécutable Windows : jeu absent ou version Linux ?"), editor.node);
    const issues = r.generated.issues;     // validation de la proposition d'origine
    if (issues.length) left.append(el("ul", { className: "issues" }, ...issues.map((i) => el("li", { className: i.level, textContent: i.message }))));
  }
  right.append(proposalItems(r.generated.items));
  if (r.generated.warnings.length) right.append(el("ul", { className: "issues" }, ...r.generated.warnings.map((w) => el("li", { textContent: w }))));
  for (const bat of r.bats) {
    right.append(el("div", { className: "muted mono", style: "font-size:12px", textContent: bat.path }), el("pre", { className: "bat", textContent: bat.content }));
    if (bat.suspicious.length) right.append(el("ul", { className: "issues" }, ...bat.suspicious.map((x) => el("li", { textContent: x }))));
  }
  if (r.excluded.length) right.append(el("details", {}, el("summary", { textContent: `${r.excluded.length} exécutable(s) écarté(s)` }),
    el("ul", { className: "items", style: "margin-top:6px" }, ...r.excluded.map((e) => el("li", { textContent: `${e.path} — ${e.reason}` })))));
  node.append(el("div", { className: "cols" }, left, right));
  if (r.link_issues?.length) node.append(el("ul", { className: "issues" },
    ...r.link_issues.map((i) => el("li", { className: i.level }, i.message, " ", helpLink("h-runner")))));
}

async function analyzeCard(card, exe = null) {
  card.node.replaceChildren(el("div", { className: "head" }, el("span", { className: "spinner" }), el("strong", { textContent: card.folder.name, title: card.folder.folder }), folderKind(card.folder), el("span", { className: "muted", textContent: "analyse…" })));
  try {
    const r = await api(`/api/folders/analyze?id=${encodeURIComponent(card.folder.id)}${exe ? `&exe=${encodeURIComponent(exe)}` : ""}`);
    card.report = r;
    card.text = r.generated.text;
    if (!exe) card.existingText = existingOrig(card);
    if (!exe) card.source = r.recommended;
    card.include = !card.folder.image_exists && !card.folder.task && (card.source === "existing" || /^CMD=/m.test(card.text));
    renderCard(card);
  } catch (error) {
    card.include = false;
    card.node.replaceChildren(notice("err", `${card.folder.name} : ${error.message}`));
  }
  updatePackButton();
}

// Autorun présent dans le dossier, tel que lu (fins de ligne normalisées comme dans l'éditeur)
const existingOrig = (card) => (card.report?.existing?.text || "").replace(/\r\n/g, "\n");
const existingEdited = (card) => card.source === "existing" && card.existingText !== existingOrig(card);

// Autorun envoyé pour un dossier : null = celui du dossier, gardé tel quel
function autorunOf(card) {
  if (card.source !== "existing") return card.text;
  return existingEdited(card) ? card.existingText : null;
}

function updatePackButton() {
  const ready = review.cards.filter((c) => c.include && !c.sent && c.report
    && (autorunOf(c) === null || /^CMD=/m.test(autorunOf(c))));
  $("p-run").disabled = ready.length === 0;
  $("p-run").replaceChildren(icon("package", "sm"), `Compresser ${ready.length} dossier(s)`);
  return ready;
}


// Fenêtre de compression : une carte par dossier, analysées l'une après l'autre
export async function openPack(list) {
  $("p-count").textContent = list.length;
  $("p-result").replaceChildren();
  review.cards = list.map((folder) => ({ folder, node: el("div", { className: "pcard" }), include: false, source: "generated", text: "" }));
  $("p-cards").replaceChildren(...review.cards.map((c) => c.node));
  updatePackButton();
  $("dlg-pack").showModal();
  for (const [index, card] of review.cards.entries()) {
    if (!$("dlg-pack").open) break;
    $("p-progress").textContent = `analyse ${index + 1}/${review.cards.length}…`;
    await analyzeCard(card);
  }
  $("p-progress").textContent = "";
}

export function init() {
  initFolderDetail({
    reload: (fetch) => (fetch ? loadFolders() : renderLibrary()),
    cover: coverOf,
    pack: (f) => openPack([f]),
  });
  $("p-delete").onchange = () => {
    if ($("p-delete").checked && !confirm("Supprimer chaque dossier une fois son image créée et vérifiée ? Sans retour possible.")) $("p-delete").checked = false;
  };
  $("p-run").onclick = async () => {
    const cards = updatePackButton();
    const items = cards.map((c) => ({ id: c.folder.id, autorun: autorunOf(c) }));
    try {
      const data = await api("/api/folders/pack", { method: "POST", body: { items, rename_wine: $("p-rename").checked, delete_source: $("p-delete").checked, when: whenOf() } });
      const skipped = data.skipped.map((s) => el("li", { textContent: `${s.id} : ${s.reason}` }));
      // Un dossier envoyé est renommé (.pc → .wine) : ne plus le renvoyer
      const refused = new Set(data.skipped.map((s) => s.id));
      for (const card of cards) {
        if (!refused.has(card.folder.id)) { card.sent = true; card.include = false; renderCard(card); }
      }
      updatePackButton();
      $("p-result").replaceChildren(notice("ok", `${data.tasks.length} compression(s) ajoutée(s) à la file.`, "check"),
        ...(skipped.length ? [el("ul", { className: "issues" }, ...skipped)] : []));
      queued();
      loadFolders();
    } catch (error) {
      $("p-result").replaceChildren(notice("err", error.message));
    }
  };
}
