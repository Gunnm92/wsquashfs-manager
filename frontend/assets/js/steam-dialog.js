// steam-dialog.js — « Ajouter à Steam… » : affiche et nom de chaque jeu, clients où il est installé ; redémarrage
// de Steam sur un client. Les cinq images (art-set.js) partent avec le jeu.

import { api } from "./api.js";
import { dialogHead, newDialog } from "./art-choice.js";
import { openArtset } from "./art-set.js";
import { thumb } from "./art.js";
import { badge, el, icon, setUnavailable, toast } from "./core.js";
import { notice } from "./detail/autorun.js";
import { imageFile, inInstallDir, inst, lastKnown, loadInstall, machineIcon } from "./install.js";
import { restartReason, steamState, steamTitle } from "./install-steam.js";
import { refreshTasks } from "./tasks.js";

// Clients qui ont au moins un de ces jeux : { m, todo (à ajouter), known (déjà dans Steam), state (du premier) }
export function steamTargets(items) {
  return inst.machines.map((m) => {
    const view = m.ok ? m : lastKnown(m);
    const here = view ? items.filter((i) => inInstallDir(view, i)) : [];
    const of = (...keys) => here.filter((i) => keys.includes(steamState(m, imageFile(i)).key));
    return { m, here, todo: of("out", "old"), known: of("in"), later: of("pending", "waiting") };
  }).filter((t) => t.here.length);
}

const later = (m) => !m.ok ? "Hors ligne : fait à son retour." : !m.steam ? "Lanceur à mettre à jour : fait ensuite."
  : m.steam.running ? "Steam est ouvert : fait à sa fermeture, ou avec « Redémarrer Steam »." : "";

export function openSteam(items) {
  const titles = new Map(items.map((i) => [i.id, steamTitle(i.name)]));
  let picked = null, busy = false;
  const dlg = newDialog("small steam-dlg");
  const rows = new Map(items.map((i) => {
    const input = el("input", { type: "text", value: titles.get(i.id), maxLength: 200, "aria-label": `Nom de ${i.name} dans Steam` });
    input.oninput = () => { titles.set(i.id, input.value); paint(); };
    return [i, el("div", { className: "st-game" }, thumb(i, "st-cover", "poster"),
      el("div", { className: "st-name" }, input,
        el("button", { type: "button", className: "linklike", textContent: "Choisir les images…", onclick: () => { dlg.close(); openArtset(i); } })))];
  }));
  const games = el("div", { className: "st-games" }, ...rows.values());
  const status = el("div"), list = el("div", { className: "in-targets" });
  const run = el("button", { type: "button", className: "btn primary" }, icon("plus", "sm"), "Ajouter à Steam");
  const cancel = el("button", { type: "button", className: "btn secondary", textContent: "Annuler", onclick: () => dlg.close() });

  async function send(op, jobs) {
    busy = true;
    paint();
    try {
      for (const { m, games: chosen } of jobs) {
        await api("/api/steam", { method: "POST", body: { op, machines: [m.id], games: chosen.map((i) => ({ id: i.id, title: op === "add" ? titles.get(i.id).trim() : "" })) } });
      }
      toast(op === "add" ? "Ajout à Steam lancé" : "Mise à jour des images lancée", "gamepad");
      dlg.close();
      refreshTasks();
    } catch (error) {
      busy = false;
      toast(error.message, "alert", true);
      paint();
    }
  }

  function paint() {
    const targets = steamTargets(items);
    // Seuls les jeux installés quelque part sont montrés : les autres ne peuvent pas aller dans Steam
    const shown = targets.length ? items.filter((i) => targets.some((t) => t.here.includes(i))) : items;
    for (const [i, row] of rows) row.hidden = !shown.includes(i);
    dlg.querySelector("h2").textContent = shown.length === 1 ? "Ajouter à Steam" : `Ajouter ${shown.length} jeux à Steam`;
    const ready = targets.filter((t) => t.todo.length);
    // Cochés d'office : les clients qui répondent et dont le lanceur est à jour
    picked = new Set([...(picked ?? ready.filter((t) => t.m.ok && t.m.steam).map((t) => t.m.id))].filter((id) => ready.some((t) => t.m.id === id)));
    status.replaceChildren(...(inst.error ? [notice("err", `États des clients indisponibles : ${inst.error}`)]
      : !inst.loaded ? [el("div", { className: "notice info" }, el("span", { className: "spinner" }), el("span", { textContent: "Lecture des clients…" }))]
      : !targets.length ? [notice("info", `${items.length > 1 ? "Ces jeux ne sont installés" : "Ce jeu n'est installé"} sur aucun client : « Installer sur… » d'abord, avec la case « Ajouter aussi à Steam ».`)] : []));
    list.replaceChildren(...targets.map(({ m, here, todo, known, later: waiting }) => {
      const id = `st-${m.id.replace(/\W/g, "_")}`;
      const box = el("input", { type: "checkbox", id, checked: picked.has(m.id), disabled: !todo.length || busy });
      box.onchange = () => { box.checked ? picked.add(m.id) : picked.delete(m.id); paint(); };
      const many = shown.length > 1;
      const chips = [
        known.length ? badge(many ? `${known.length} déjà dans Steam` : "déjà dans Steam", "ok") : null,
        waiting.length ? badge(many ? `${waiting.length} en attente` : steamState(m, imageFile(waiting[0])).label, "info") : null,
        shown.length > here.length ? badge(`${shown.length - here.length} pas installé${shown.length - here.length > 1 ? "s" : ""}`, "") : null,
      ].filter(Boolean);
      const note = m.steam?.error || (todo.length ? later(m) : "");
      const update = known.length && m.ok && m.steam ? el("button", { type: "button", className: "linklike", disabled: busy,
        title: "Remplace les images de ce jeu dans Steam par celles du manager ; son nom et ses réglages Steam restent",
        textContent: many ? `Mettre à jour les images (${known.length})` : "Mettre à jour les images", onclick: () => send("art", [{ m, games: known }]) }) : null;
      return el("div", { className: `in-row${todo.length ? "" : " none"}${update ? " has-act" : ""}` }, box, icon(machineIcon(m.id), "sm"),
        el("div", { className: "in-body" }, el("div", { className: "in-head" }, el("label", { htmlFor: id, className: "in-name", textContent: m.name }), ...chips),
          note ? el("div", { className: "in-meta", textContent: note }) : "", update || ""));
    }));
    const empty = shown.some((i) => !titles.get(i.id).trim());
    setUnavailable(run, busy ? "Envoi en cours" : empty ? "Un jeu n'a pas de nom" : !picked.size ? "Aucun client à qui ajouter ce jeu" : "");
  }
  run.onclick = () => send("add", steamTargets(items).filter((t) => picked.has(t.m.id)).map((t) => ({ m: t.m, games: t.todo })));

  dlg.append(dialogHead("Ajouter à Steam", dlg), games, status, list,
    el("p", { className: "dlg-intro sd-note", textContent: "Le jeu part avec son affiche, sa bannière, son fond, son logo et son icône, dans la collection « WSquash ». Un jeu déjà dans Steam n'est pas modifié." }),
    el("div", { className: "dlg-foot" }, el("span", { className: "spacer" }), cancel, run));
  paint();
  dlg.showModal();
  loadInstall().then(() => { if (dlg.isConnected) paint(); });
  return dlg;
}

// Ferme Steam sur un client pour faire les ajouts en attente, puis le laisse revenir
export async function restartSteam(m, button) {
  const back = m.steam?.relaunch === false ? `Il a été ouvert par ${m.steam.managed_by} : il sera fermé, à toi de le rouvrir.` : "Il se ferme, puis se rouvre seul.";
  if (restartReason(m) || !confirm(`Redémarrer Steam sur ${m.name} ?\n\n${back} Les jeux en attente y sont ajoutés.`)) return;
  button.disabled = true;
  try {
    const r = await api(`/api/steam/machines/${encodeURIComponent(m.id)}/restart`, { method: "POST", timeout: 100000 });
    toast(r.relaunch ? `Steam redémarre sur ${m.name}` : r.closed ? `Steam fermé sur ${m.name} : à rouvrir là-bas` : `Steam était déjà fermé sur ${m.name}`, "check");
  } catch (error) {
    button.disabled = false;
    toast(error.message, "alert", true);
  }
  loadInstall();
}
