// image-delete.js — Suppression d'images (#dlg-image-delete) : l'aperçu du serveur liste, par image, les
// fichiers supprimés définitivement, les seuls clients où le jeu est installé (désinstallé), les clients
// hors ligne (à leur retour) et l'archivage des sauvegardes ; une image refusée l'est avec sa raison.

import { reportSkipped } from "./actions.js";
import { api } from "./api.js";
import { $, el, icon, size, state, toast } from "./core.js";
import { closeDetail } from "./detail/detail.js";
import { machineOf } from "./install.js";
import { loadLibrary } from "./library.js";
import { queued } from "./tasks.js";

let idIds = [];

const line = (iconName, label, detail) => el("li", {}, icon(iconName, "sm"),
  el("span", {}, el("b", { textContent: label }), detail ? el("small", { textContent: ` — ${detail}` }) : ""));

function itemNode(item) {
  const total = item.files.reduce((n, f) => n + f.size, 0);
  const rows = [line("trash", `${item.files.length} fichier(s), ${size(total)}`, item.files.map((f) => f.name).join(", "))];
  if (item.installed.length) rows.push(line("monitor", "Désinstallé de", item.installed.map((m) => m.name).join(", ")));
  const steam = item.installed.filter((m) => machineOf(m.id)?.steam?.games[`${item.name}.wsquashfs`]);
  if (steam.length) rows.push(line("gamepad", "Retiré du Steam de", steam.map((m) => m.name).join(", ")));
  if (item.offline.length) rows.push(line("clock", "Hors ligne", `${item.offline.map((m) => m.name).join(", ")} : désinstallé à son retour s'il l'a`));
  rows.push(line("archive", "Sauvegardes", item.saves ? "archivées (restaurables si l'image revient)" : "aucune sur le manager"));
  return el("div", { className: "id-item" + (item.refusal ? " refused" : "") },
    el("p", { className: "dlg-intro" }, el("b", { textContent: item.name }),
      item.refusal ? el("span", { className: "id-refusal", textContent: ` — gardée : ${item.refusal}` }) : ""),
    item.refusal ? "" : el("ul", { className: "sa-erase" }, ...rows));
}

// `images` : éléments de la bibliothèque (images .wsquashfs)
export async function openImageDelete(images) {
  if (!images.length) return;
  let items;
  try {
    items = (await api("/api/image/delete/preview", { method: "POST", body: { ids: images.map((i) => i.id) } })).items;
  } catch (error) {
    alert(error.message);
    return;
  }
  idIds = items.filter((i) => !i.refusal).map((i) => i.id);
  const n = items.length;
  $("dlg-image-delete").querySelector("h2").textContent = n === 1 ? `Supprimer « ${items[0].name} » ?` : `Supprimer ${n} images ?`;
  $("id-items").replaceChildren(...items.map(itemNode));
  $("id-run").disabled = !idIds.length;
  $("dlg-image-delete").showModal();
}

async function run() {
  const ids = idIds;
  $("dlg-image-delete").close();
  if (state.current && ids.includes(state.current.id)) closeDetail();    // la fiche d'une image qui disparaît
  try {
    const data = await api("/api/image/delete", { method: "POST", body: { ids } });
    reportSkipped(data.skipped);
    if (data.tasks.length) queued(`Suppression ajoutée à la file (${data.tasks.length})`);
  } catch (error) {
    toast(error.message, "alert", true);
  }
  loadLibrary();
}

export function init() {
  $("id-run").onclick = run;
}
