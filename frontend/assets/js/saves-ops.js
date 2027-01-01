// saves-ops.js — Sauvegardes : appairage, suppression, synchronisation et copies.

import { api } from "./api.js";
import { $, cap, el, icon, size, toast, when } from "./core.js";
import { notice } from "./detail/autorun.js";
import { showView } from "./header.js";
import { AUTO, PRESENT_STATES, RESERVE, archiveReason, busy, gameLabel, labelOfKey, lateIn, loadSaves, machineName, names, osIcon, paintSavesView, paintStatus, pushTargets, reachableIds, stateOf, suggestedOf, sv } from "./saves.js";
import { onMachine } from "./saves-machines.js";
import { TASK_STATES, refreshTasks } from "./tasks.js";

// Appairage : même code wsq:// que l'agent ; l'erreur reste dans le dialogue
function setPairError(text) {
  $("pair-err").textContent = text || "";
  $("pair-err").hidden = !text;
}

export function openPair() {
  $("pair-code").value = "";
  setPairError("");
  $("dlg-pair").showModal();
  $("pair-code").focus();
}

// Suppression des sauvegardes (#dlg-save-delete) : une case par client joignable et une pour le
// manager ; pré-cochée si un des jeux y a une sauvegarde, sinon grisée. Valider : tâche « saves ».
let sdGames = [];

// `only` : client (ou « manager ») seul coché au départ, depuis la fiche d'un jeu ; sinon tout ce qui a une copie
export function openSaveDelete(games, only = null) {
  sdGames = games;
  const gameNames = games.map(gameLabel);
  const total = gameNames.length;
  const shownNames = gameNames.slice(0, 3).map((n) => `« ${n} »`).join(", ");
  const rest = total - 3;
  $("sd-games").textContent = `${total} jeu${total > 1 ? "x" : ""} : ${shownNames}${rest > 0 ? ` et ${rest} autre${rest > 1 ? "s" : ""}` : ""}`;
  const row = (id, label, count, iconNode, detail) => {
    const box = el("input", { type: "checkbox", checked: count > 0 && (!only || id === only), disabled: count === 0 });
    box.dataset.id = id;
    box.onchange = sdRefresh;
    return el("label", { className: `sd-row${count ? "" : " none"}` }, box, iconNode,
      el("span", {}, el("b", { textContent: label }),
        el("small", { textContent: count ? (count === total ? "tous les jeux" : `${count} jeu${count > 1 ? "x" : ""} sur ${total}`) : "aucune sauvegarde de ces jeux" })));
  };
  const machines = sv.machines.filter((m) => m.ok).map((m) =>
    row(m.id, m.name, games.filter((g) => PRESENT_STATES.has(stateOf(g, m.id)?.state)).length, osIcon(m.icon, "sm")));
  const manager = row("manager", "Manager", games.filter((g) => g.reserve).length, icon("server", "sm"));
  $("sd-targets").replaceChildren(...machines, manager);
  sdRefresh();
  $("dlg-save-delete").showModal();
}

// Le bouton reste désactivé tant que rien n'est coché (ou pendant une opération)
function sdRefresh() {
  $("sd-run").disabled = busy() || !$("sd-targets").querySelector("input:checked");
}

// Suit une tâche de la file jusqu'à sa fin : onEnd(tâche) ou onEnd(null, message) ; onTick à chaque relevé
async function followTask(taskId, onEnd, onTick = null) {
  let misses = 0;
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    let task;
    try {
      task = await api(`/api/tasks/${taskId}`);
      misses = 0;
    } catch {
      if (++misses >= 10) { onEnd(null, "suivi interrompu : la tâche reste visible dans la file de tâches"); return; }
      continue;
    }
    if (task.status !== "pending" && task.status !== "running") { onEnd(task); return; }
    onTick?.(task);
  }
}

// Lignes d'un résultat : pull → results ; push → results ; push_from / push_auto → pull + push
function syncItems(task) {
  const r = task?.params?.result;
  if (!r) return null;
  // Départage ou restauration : sa propre ligne d'abord, puis les envois qui ont suivi
  const own = [r.resolve, r.restore].filter(Boolean).map((d) => ({ game: task.params.game, ok: d.ok, message: d.message }));
  if (r.pull || r.push) return [...own, ...(r.pull?.results || []), ...(r.push?.results || [])];
  return r.results || [];
}

const syncFailed = (items) => items.filter((item) => !item.ok);

// Résultat : ✓ / ✗ par jeu et client ; failuresOnly : les échecs détaillés, les réussites en compte
export function syncResultNode(task, failuresOnly = false) {
  const items = syncItems(task);
  if (items === null) return notice("err", task?.error || `Tâche ${TASK_STATES[task?.status]?.[1] || "sans résultat"}.`);
  if (!items.length) return notice("info", "Rien à faire.");
  const failed = syncFailed(items);
  const deferred = items.filter((item) => item.deferred).length;
  const shown = failuresOnly ? failed : items;
  // Suppression : le message dit déjà où (« supprimée sur <client> ») et si c'est archivé
  const removal = task?.params?.op === "delete";
  const rows = shown.slice(0, 40).map((item) => {
    // « envoyée vers <client> » : le nom du client est déjà affiché à côté
    const message = item.machine && !removal ? item.message.replace(` vers ${item.machine}`, "") : item.message;
    const where = item.machine && !removal ? ` → ${item.machine}` : "";
    const archived = item.archived && !removal ? " · version précédente archivée" : "";
    // Reportée (client hors ligne, jeu en cours) : faite à son retour, ni réussite ni échec
    const mark = item.deferred ? "↻" : item.ok ? "✓" : "✗";
    return el("li", { className: item.deferred ? "muted" : item.ok ? "ok" : "err",
      textContent: `${mark} ${labelOfKey(item.game)}${where} : ${message}${archived}` });
  });
  if (shown.length > 40) rows.push(el("li", { className: "muted", textContent: `… ${shown.length - 40} de plus` }));
  return el("div", { className: `sync-res${failed.length ? " err" : ""}` },
    el("strong", { textContent: failed.length ? `${failed.length} échec(s) sur ${items.length}`
      : `${items.length} opération(s) réussie(s)${deferred ? `, dont ${deferred} reportée(s) au retour du client` : ""}` }),
    shown.length ? el("ul", { className: "sync-list" }, ...rows) : el("p", { className: "muted", textContent: "Aucun échec." }));
}

// Une opération : POST (tâche « saves ») puis suivi ; à la fin, résultat et état relu
// onEnd(task, error) : appelé à la fin, après la relecture (Images : notification du résultat)
export async function runSaveOp(path, body, onEnd = null) {
  sv.result = null;
  sv.op = { text: "Démarrage…" };
  paintSavesView();
  let taskId;
  try {
    ({ task: taskId } = await api(path, { method: "POST", body }));
  } catch (error) {
    sv.op = null;
    sv.result = { task: null, error: error.message };
    paintSavesView();
    onEnd?.(null, error.message);
    return;
  }
  refreshTasks();
  followTask(taskId, (task, error) => {
    sv.op = null;
    sv.result = { task, error };
    refreshTasks();
    loadSaves();
    onEnd?.(task, error);
  }, (task) => {
    sv.op = { text: cap(task.phase || "En cours…") };
    paintStatus();
  });
}

// Archivage (#dlg-save-archive) : le dialogue liste ce qui sera effacé (copies des clients, copie du manager
// et ses versions) ; valider lance la tâche « saves » (op archive). Les jeux refusés le sont avec leur raison.
let saGames = [];

export function openSaveArchive(games) {
  saGames = games.filter((g) => !archiveReason(g));
  if (!saGames.length) return;
  const total = saGames.length;
  const shown = saGames.slice(0, 3).map((g) => `« ${gameLabel(g)} »`).join(", ");
  $("sa-games").textContent = `${total} jeu${total > 1 ? "x" : ""} : ${shown}${total > 3 ? ` et ${total - 3} autre${total > 4 ? "s" : ""}` : ""}`;
  const holders = new Map();      // client → nombre de jeux dont il a une copie
  for (const g of saGames) for (const s of g.machines) if (PRESENT_STATES.has(s.state)) holders.set(s.id, (holders.get(s.id) || 0) + 1);
  const count = (n) => n === total ? (total > 1 ? "tous les jeux" : "") : `${n} jeu${n > 1 ? "x" : ""} sur ${total}`;
  const line = (iconNode, label, detail) => el("li", {}, iconNode, el("span", {}, el("b", { textContent: label }), detail ? el("small", { textContent: ` — ${detail}` }) : ""));
  const osOf = (id) => sv.machines.find((m) => m.id === id)?.icon;
  // Gardé : la copie du manager de chaque jeu (date de la partie, client qui l'a envoyée)
  $("sa-keep").replaceChildren(...saGames.slice(0, 6).map((g) => line(icon("archive", "sm"), gameLabel(g),
    [g.reserve?.newest ? `partie du ${when(g.reserve.newest)}` : "", g.reserve?.source ? `envoyée par ${g.reserve.source}` : "",
      g.reserve?.size ? size(g.reserve.size) : ""].filter(Boolean).join(", "))),
    ...(saGames.length > 6 ? [el("li", { className: "more", textContent: `… et ${saGames.length - 6} autre(s)` })] : []));
  $("sa-erase").replaceChildren(
    ...[...holders].map(([id, n]) => line(osIcon(osOf(id), "sm"), `La copie de ${machineName(id)}`, [count(n), "sans copie de secours sur le client"].filter(Boolean).join(", "))),
    line(icon("server", "sm"), "La copie du manager", "et ses versions précédentes, remplacées par l'archive"));
  $("sa-run").disabled = busy();
  $("dlg-save-archive").showModal();
}

// Suppression définitive d'une archive (section « Archives ») : dialogue #dlg-archive-delete
let adGame = "", adLabel = "";

// `game` : la clé de l'archive ; `label` : son nom affiché
export function deleteArchive(game, label = game) {
  adGame = game;
  adLabel = label;
  $("ad-text").textContent = `Supprimer définitivement l'archive de ${label} ? Ses sauvegardes seront perdues.`;
  $("dlg-archive-delete").showModal();
}

async function runDeleteArchive() {
  const game = adGame, label = adLabel;
  $("dlg-archive-delete").close();
  try {
    await api("/api/saves/archives/delete", { method: "POST", body: { game } });
    toast(`Archive supprimée : ${label}`);
  } catch (error) {
    toast(`Archive de ${label} : ${error.message}`, "alert", true);
  }
  loadSaves();
}

const ARCHIVED = "La version écrasée sur chaque client est archivée.";

// Cibles d'une copie du manager vers les clients : joignables, qui ont le jeu, pas déjà à sa version
export const reachManagerTargets = (g) => reachableIds().filter((id) => onMachine(g, id) && (!g.reserve || stateOf(g, id)?.fingerprint !== g.reserve.fingerprint));

// Copie vers le manager : depuis `source` (un client, ou AUTO : la suggérée, jeu par jeu)
export function pullGames(games, source) {
  const names = games.map((g) => g.game);
  if (!names.length || source === RESERVE) return;
  runSaveOp("/api/saves/pull", { source, games: names });
}

export function pushFrom(g, sourceId, targets) {
  if (!targets.length) return;
  if (!confirm(`Sync « ${gameLabel(g)} » : ${machineName(sourceId)} → ${names(targets)}.\n\n${ARCHIVED}`)) return;
  runSaveOp("/api/saves/push", { source: sourceId, targets, games: [g.game] });
}

// Copie du manager (sans source) vers des clients, après confirmation
export function pushManager(g, targets) {
  if (!targets.length || !confirm(`Sync « ${gameLabel(g)} » : Manager → ${names(targets)}.\n\n${ARCHIVED}`)) return;
  runSaveOp("/api/saves/push", { targets, games: [g.game] });
}

export function pushReserve(g) { pushManager(g, reachManagerTargets(g)); }

export function pushSelection() {
  const games = sv.games.filter((g) => sv.selected.has(g.game));
  const targets = pushTargets();
  if (!games.length || !targets.length) return;
  const idsOf = (list) => list.map((g) => g.game);
  let body, lines;
  if (sv.source === RESERVE) {
    const onManager = games.filter((g) => g.reserve);
    if (!onManager.length) { toast("Aucun jeu sélectionné n'est sur le manager.", "alert", true); return; }
    body = { targets, games: idsOf(onManager) };
    lines = [`${onManager.length > 1 ? `${onManager.length} jeux` : `« ${gameLabel(onManager[0])} »`} : Manager → ${names(targets)}.`];
    if (onManager.length < games.length) lines.push(`${games.length - onManager.length} jeu(x) absent(s) du manager, ignoré(s).`);
  } else if (sv.source === AUTO) {
    // Chaque jeu depuis sa suggérée ; les jeux identiques ne sont pas transférés
    // Cibles qui n'ont pas la version de la source (absentes ou plus anciennes)
    const moves = games.map((g) => {
      const from = suggestedOf(g);
      const to = from ? targets.filter((id) => lateIn(g).includes(id)) : [];
      return { g, from, to };
    }).filter((x) => x.to.length);
    if (!moves.length) { toast("Rien à synchroniser : aucun client coché n'a ces jeux dans une version en retard.", "info"); return; }
    body = { source: AUTO, targets, games: idsOf(games) };
    lines = moves.map(({ g, from, to }) => `Sync « ${gameLabel(g)} » : ${from.name} → ${names(to)}.`);
    if (moves.length < games.length) lines.push(`${games.length - moves.length} jeu(x) déjà à jour, ignoré(s).`);
    lines.push("Les clients qui n'ont pas le jeu ne sont pas touchés.");
  } else {
    const dest = targets.filter((id) => id !== sv.source);
    body = { source: sv.source, targets, games: idsOf(games) };
    lines = [`${games.length > 1 ? `${games.length} jeux` : `« ${gameLabel(games[0])} »`} : ${machineName(sv.source)} → ${names(dest)}.`,
      "Source choisie : les cibles reçoivent ses sauvegardes, même si elles n'ont pas encore le jeu."];
  }
  if (!confirm(`${lines.join("\n")}\n\n${ARCHIVED}`)) return;
  runSaveOp("/api/saves/push", body);
}

// Synchro depuis Images (barre de sélection, fiche) et « Tout synchroniser » : chaque jeu depuis sa version la
// plus avancée vers les clients joignables qui l'ont en retard (règle de « La plus avancée »). Les clients sans
// le jeu ne sont pas touchés ; source et cibles manuelles restent dans Sauvegardes.
const syncMoves = (games) => games.map((g) => ({ g, from: suggestedOf(g), to: lateIn(g).filter((id) => reachableIds().includes(id)) }))
  .filter((x) => x.from && x.to.length);

export const NOTHING_TO_SYNC = "Rien à synchroniser : le manager et les clients joignables ont déjà la version la plus avancée";

// Tout ce que « Synchroniser » doit faire : copies entre clients (moves), puis pour les autres jeux ce que le
// backend a décidé (`action`) : envoi au manager (ups), réception du manager (downs). Un conflit se départage à la main.
export function syncPlan(games) {
  const moves = syncMoves(games), moved = new Set(moves.map((m) => m.g.game));
  const ups = [], downs = [];
  for (const g of games) {
    if (moved.has(g.game)) continue;
    const here = g.machines.filter((s) => reachableIds().includes(s.id));
    if (g.conflicts?.length || here.some((s) => s.action === "conflit")) continue;
    const from = here.filter((s) => s.action === "remonter").sort((a, b) => (b.newest || 0) - (a.newest || 0))[0];
    const to = here.filter((s) => s.action === "descendre").map((s) => s.id);
    if (from) ups.push({ g, from });
    else if (to.length) downs.push({ g, to });
  }
  return { moves, ups, downs, count: moves.length + ups.length + downs.length };
}

// Opérations d'un plan : une par source (envois au manager) et par groupe de cibles (réceptions)
function planSteps({ moves, ups, downs }) {
  const group = (list, key) => {
    const out = new Map();
    for (const x of list) out.set(key(x), [...(out.get(key(x)) || []), x]);
    return [...out.values()];
  };
  const idsOf = (list) => list.map((x) => x.g.game);
  return [
    ...group(ups, (x) => x.from.id).map((list) => ["/api/saves/pull", { source: list[0].from.id, games: idsOf(list) }]),
    ...group(downs, (x) => x.to.join()).map((list) => ["/api/saves/push", { targets: list[0].to, games: idsOf(list) }]),
    ...(moves.length ? [["/api/saves/push", { source: AUTO, targets: reachableIds(), games: idsOf(moves) }]] : []),
  ];
}

export function syncGames(games) {
  if (busy()) { toast("Une opération sur les sauvegardes est déjà en cours.", "alert", true); return; }
  const plan = syncPlan(games);
  if (!plan.count) { toast(`${NOTHING_TO_SYNC}.`, "info"); return; }
  const all = [...plan.ups.map(({ g, from }) => `« ${gameLabel(g)} » : ${from.name} → Manager`),
    ...plan.downs.map(({ g, to }) => `« ${gameLabel(g)} » : Manager → ${names(to)}`),
    ...plan.moves.map(({ g, from, to }) => `« ${gameLabel(g)} » : ${from.name} → ${names(to)}`)];
  const lines = all.slice(0, 12);
  if (all.length > 12) lines.push(`… et ${all.length - 12} autre(s)`);
  if (!confirm(`Synchroniser ${plan.count > 1 ? `${plan.count} jeux` : "ce jeu"} (version la plus avancée) :\n${lines.join("\n")}\n\nChaque version remplacée est gardée.`)) return;
  toast("Synchronisation lancée : suivie dans les tâches");
  const steps = planSteps(plan), failures = [];
  const next = () => {                       // une opération à la fois : la suivante part à la fin de la précédente
    const step = steps.shift();
    if (step) {
      runSaveOp(...step, (task, error) => {
        if (error || task?.status !== "done") failures.push(error || task?.error || "opération non terminée");
        next();
      });
    } else if (failures.length) toast(`Synchronisation : ${failures.join(" ; ")}`, "alert", true);
    else toast("Synchronisation terminée", "check");
  };
  next();
}

// Ouvre l'onglet filtré sur un jeu (liste des images, fiche)
export function openSavesFor(game) {
  sv.todo = "";
  $("s-search").value = game;
  showView("saves");
  window.scrollTo(0, 0);
}

export function init() {
  $("s-empty-settings").onclick = () => { showView("settings").then(() => $("st-clients").scrollIntoView({ block: "start" })); };
  $("pair-save").onclick = async () => {
    const code = $("pair-code").value.trim(), button = $("pair-save");
    if (!code) { setPairError("Colle le code wsq:// affiché par wsquashfs-launcher --pair."); return; }
    button.disabled = true;
    setPairError("");
    try {
      const r = await api("/api/saves/machines", { method: "POST", body: { code } });
      $("dlg-pair").close();
      toast(r.replaced ? `Client mis à jour : ${r.name}` : `Client associé : ${r.name}`);
      loadSaves();
    } catch (error) {
      setPairError(error.message);
    } finally {
      button.disabled = false;
    }
  };
  $("pair-code").addEventListener("keydown", (event) => { if (event.key === "Enter") $("pair-save").click(); });
  $("ad-run").onclick = runDeleteArchive;
  $("sa-run").onclick = () => {
    if (!saGames.length) return;
    $("dlg-save-archive").close();
    runSaveOp("/api/saves/archive", { games: saGames.map((g) => g.game) });
  };
  $("sd-run").onclick = () => {
    const checked = [...$("sd-targets").querySelectorAll("input:checked")].map((box) => box.dataset.id);
    const manager = checked.includes("manager");
    const machines = checked.filter((id) => id !== "manager");
    if (!machines.length && !manager) return;
    $("dlg-save-delete").close();
    runSaveOp("/api/saves/delete", { games: sdGames.map((g) => g.game), machines, manager });
  };
}
