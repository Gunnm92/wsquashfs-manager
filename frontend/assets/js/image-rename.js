// image-rename.js — Renommage d'une image ou d'un dossier de jeu (#dlg-image-rename) : l'aperçu du serveur
// liste les fichiers renommés, le cas (la clé des sauvegardes change ou non), les clients renommés, les
// clients hors ligne (à leur retour), les lanceurs à mettre à jour et les autres copies non renommées ; un nom
// refusé l'est avec sa raison.

import { api } from "./api.js";
import { $, el, icon, state, toast } from "./core.js";
import { closeDetail } from "./detail/detail.js";
import { loadLibrary } from "./library.js";
import { queued } from "./tasks.js";

const DEBOUNCE = 400;
const CASES = {
  forme: "Retouche de forme : tout suit",
  steam: "Numéro Steam : tout suit",
};

let current = null;     // élément en cours de renommage
let timer = 0;
let seq = 0;            // une réponse d'aperçu plus ancienne que la saisie courante est ignorée
let pending = false;    // une demande d'aperçu est attendue
let preview = null;     // dernier aperçu reçu pour la saisie courante
let failure = "";       // erreur de la dernière demande d'aperçu

const line = (iconName, label, detail) => el("li", {}, icon(iconName, "sm"),
  el("span", {}, el("b", { textContent: label }), detail ? el("small", { textContent: ` — ${detail}` }) : ""));
const names = (list) => list.map((m) => m.name).join(", ");
const caseText = (p) => p.case === "contexte"
  ? `Changement de nom : sauvegardes déplacées de ${p.from_key} vers ${p.to_key}`
  : CASES[p.case] || p.case;

function previewNodes(p) {
  if (p.refusal) return [el("p", { className: "id-refusal", textContent: `Refusé : ${p.refusal}` })];
  const renamed = p.installed.filter((m) => !p.old_agents.some((o) => o.id === m.id));
  const rows = [
    line("file", `${p.files.length} fichier(s)`, p.files.map((f) => `${f.from} → ${f.to}`).join(", ")),
    line("check", caseText(p)),
  ];
  if (renamed.length) rows.push(line("monitor", "Clients renommés", names(renamed)));
  if (p.offline.length) rows.push(line("clock", "Hors ligne", `${names(p.offline)} : renommé à leur retour`));
  if (p.old_agents.length) rows.push(line("alert", names(p.old_agents), "lanceur à mettre à jour : renommé après sa mise à jour"));
  if (p.other_copies.length) rows.push(line("alert", names(p.other_copies), "copie installée sous un autre nom : non renommée"));
  return [el("ul", { className: "sa-erase" }, ...rows)];
}

function paint() {
  const name = $("ir-name").value.trim();
  let nodes;
  if (!name) nodes = [el("p", { className: "dlg-intro", textContent: "Saisis un nom." })];
  else if (name === current.name) nodes = [el("p", { className: "dlg-intro", textContent: "Nom inchangé." })];
  else if (pending) nodes = [el("p", { className: "dlg-intro", textContent: "Aperçu…" })];
  else if (failure) nodes = [el("p", { className: "id-refusal", textContent: failure })];
  else nodes = preview ? previewNodes(preview) : [];
  $("ir-preview").replaceChildren(...nodes);
  $("ir-run").disabled = pending || !preview || !!preview.refusal;
}

async function fetchPreview() {
  const mine = seq;
  const body = { id: current.id, name: $("ir-name").value.trim() };
  try {
    const data = await api("/api/image/rename/preview", { method: "POST", body });
    if (mine !== seq) return;
    preview = data;
    failure = "";
  } catch (error) {
    if (mine !== seq) return;
    preview = null;
    failure = error.message;
  }
  pending = false;
  paint();
}

function onInput() {
  clearTimeout(timer);
  seq++;
  preview = null;
  failure = "";
  const name = $("ir-name").value.trim();
  pending = !!name && name !== current.name;
  if (pending) timer = setTimeout(fetchPreview, DEBOUNCE);
  paint();
}

// `item` : élément de la bibliothèque (image .wsquashfs ou dossier de jeu .pc)
export function openImageRename(item) {
  current = item;
  clearTimeout(timer);
  seq++;
  pending = false;
  preview = null;
  failure = "";
  $("dlg-image-rename").querySelector("h2").textContent = `Renommer « ${item.name} »`;
  $("ir-name").value = item.name;
  paint();
  $("dlg-image-rename").showModal();
}

async function run() {
  const id = current.id;
  const name = $("ir-name").value.trim();
  $("dlg-image-rename").close();
  try {
    await api("/api/image/rename", { method: "POST", body: { id, name } });
    queued("Renommage ajouté à la file de tâches");
    if (state.current && state.current.id === id) closeDetail();    // la fiche d'une image qui change de nom
  } catch (error) {
    toast(error.message, "alert", true);
  }
  loadLibrary();
}

export function init() {
  $("ir-name").oninput = onInput;
  $("ir-run").onclick = run;
}
