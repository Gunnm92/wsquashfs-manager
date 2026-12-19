// Steam des clients : état affiché dans la fiche, fenêtre « Ajouter à Steam… », redémarrage, cases d'installation.
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { calls, document, replies, tick } from "./dom.mjs";

const { $, state, storage } = await import("../assets/js/core.js");
const { applyMode } = await import("../assets/js/mode.js");
const { inst, renderInstBox } = await import("../assets/js/install.js");
const { steamState, steamTitle } = await import("../assets/js/install-steam.js");
const { openSteam, steamTargets } = await import("../assets/js/steam-dialog.js");

const GAME = { id: "win/Ride 6", name: "Ride 6 (2026)", system: "win", kind: "image", path: "/roms/win/Ride 6.wsquashfs", size: 1000, version: "1.0" };
const OTHER = { ...GAME, id: "win/Autre", name: "Autre", path: "/roms/win/Autre.wsquashfs" };
const FILE = "Ride 6.wsquashfs";
const STEAM = { present: true, running: false, playing: false, restarting: false, relaunch: true, managed_by: "", error: "", games: {} };
const client = (id, extra = {}) => ({ id, name: id, ok: true, system: "win", games: [FILE], folders: [], others: [], parts: [], sizes: { [FILE]: 1000 },
  versions: { [FILE]: "1.0" }, reads_versions: true, known: null, steam: STEAM, steam_waiting: {}, ...extra });
const withGame = (pending = "", extra = {}) => ({ ...STEAM, ...extra, games: { [FILE]: { title: "Ride 6", pending, art: [] } } });
const offline = (steam) => ({ ok: false, games: [], steam: null, known: { at: 1, system: "win", reads_versions: true, games: { [FILE]: { size: 1000, version: "1.0" } }, steam } });
const button = (node, text) => node.querySelectorAll("button").find((b) => b.textContent === text);

const bodies = [];
function open(machines, items = [GAME]) {
  inst.machines = machines;
  inst.loaded = true;
  replies.set("/api/install/status", { machines });
  replies.set("/api/steam", { task: "t1" });
  return openSteam(items);
}
async function posting(run) {
  const { fetch } = globalThis;
  globalThis.fetch = (url, options) => { if (options?.method === "POST") bodies.push(JSON.parse(options.body ?? "null")); return fetch(url, options); };
  try { await run(); await tick(); } finally { globalThis.fetch = fetch; }
}
replies.set("/api/tasks", []);
beforeEach(() => { state.current = null; calls.length = 0; bodies.length = 0; state.items = [GAME, OTHER]; state.byId = new Map(state.items.map((i) => [i.id, i])); applyMode("connecte"); });

const CASES = [
  ["ajouté", client("a", { steam: withGame() }), "in", "dans Steam"],
  ["pas ajouté", client("a"), "out", ""],
  ["attend la fermeture", client("a", { steam: withGame("add") }), "pending", "dans Steam à sa fermeture"],
  ["retrait en attente", client("a", { steam: withGame("remove") }), "pending", "quitte Steam à sa fermeture"],
  ["sans Steam", client("a", { steam: { ...STEAM, present: false } }), "none", ""],
  ["lanceur ancien", client("a", { steam: null }), "old", ""],
  ["lanceur ancien, demande gardée", client("a", { steam: null, steam_waiting: { [FILE]: "add" } }), "waiting", "ajout à Steam quand le lanceur sera à jour"],
  ["hors ligne, déjà ajouté", client("a", offline([FILE])), "in", "dans Steam"],
  ["hors ligne, demande gardée", client("a", { ...offline([]), steam_waiting: { [FILE]: "add" } }), "waiting", "ajout à Steam à son retour"],
  ["hors ligne, état gardé avant l'agent 20", client("a", offline(undefined)), "out", ""],
];
for (const [name, m, key, label] of CASES) {
  test(`état : ${name}`, () => { const s = steamState(m, FILE); assert.equal(s.key, key); assert.equal(s.label, label); });
}

test("nom proposé : sans les parenthèses du fichier", () => {
  assert.equal(steamTitle("F1 22 (2022) [v1.2]"), "F1 22");
  assert.equal(steamTitle("(2022)"), "(2022)");
});

test("fiche : « dans Steam », et Redémarrer Steam seulement quand quelque chose attend", () => {
  state.current = GAME;
  inst.loaded = true;
  inst.machines = [client("salon", { steam: withGame() })];
  renderInstBox();
  assert.match($("d-inst-where").textContent, /dans Steam/);
  assert.equal(button($("d-inst-where"), "Redémarrer Steam"), undefined);
  inst.machines = [client("salon", { steam: withGame("add", { running: true, playing: true }) })];
  renderInstBox();
  const restart = button($("d-inst-where"), "Redémarrer Steam");
  assert.equal(restart.getAttribute("aria-disabled"), "true");      // un jeu tourne
});

test("fenêtre : clients cochés d'office, nom modifié, une demande par client", async () => {
  const dlg = open([client("salon"), client("bureau", { steam: { ...STEAM, running: true } }), client("deck", offline([])), client("srm", { steam: withGame() }), client("vide", { games: [] })]);
  const boxes = dlg.querySelectorAll("input").filter((b) => b.type === "checkbox");
  assert.deepEqual(boxes.map((b) => [b.checked, b.disabled]), [[true, false], [true, false], [false, false], [false, true]]);   // « vide » n'a pas le jeu
  assert.match(dlg.textContent, /Steam est ouvert/);
  assert.match(dlg.textContent, /Hors ligne : fait à son retour/);
  const name = dlg.querySelectorAll("input").find((b) => b.type === "text");
  assert.equal(name.value, "Ride 6");
  name.value = " RIDE 6 ";
  name.oninput();
  await posting(() => button(dlg, "Ajouter à Steam").onclick());
  assert.deepEqual(bodies, ["salon", "bureau"].map((id) => ({ op: "add", machines: [id], games: [{ id: GAME.id, title: "RIDE 6" }] })));
});

test("fenêtre : sans nom, rien ne part", () => {
  const dlg = open([client("salon")]);
  const name = dlg.querySelectorAll("input").find((b) => b.type === "text");
  name.value = " ";
  name.oninput();
  assert.equal(button(dlg, "Ajouter à Steam").getAttribute("aria-disabled"), "true");
});

test("fenêtre : jeu déjà dans Steam, seules ses images se mettent à jour, sur demande", async () => {
  const dlg = open([client("salon", { steam: withGame() })]);
  assert.match(dlg.textContent, /déjà dans Steam/);
  assert.equal(button(dlg, "Ajouter à Steam").getAttribute("aria-disabled"), "true");
  await posting(() => button(dlg, "Mettre à jour les images").onclick());
  assert.deepEqual(bodies, [{ op: "art", machines: ["salon"], games: [{ id: GAME.id, title: "" }] }]);
});

test("sélection : chaque client ne reçoit que les jeux qu'il a", () => {
  inst.machines = [client("salon"), client("bureau", { games: [FILE, "Autre.wsquashfs"] }), client("vide", { games: [] })];
  assert.deepEqual(steamTargets([GAME, OTHER]).map((t) => [t.m.id, t.todo.length]), [["salon", 1], ["bureau", 2]]);
});

test("fenêtre de plusieurs jeux : ceux installés nulle part sont masqués et ne partent pas", async () => {
  const third = { ...GAME, id: "win/Nulle part", name: "Nulle part", path: "/roms/win/Nulle part.wsquashfs" };
  const dlg = open([client("salon", { games: [FILE, "Autre.wsquashfs"] })], [GAME, OTHER, third]);
  assert.deepEqual(dlg.querySelectorAll(".st-game").map((r) => r.hidden), [false, false, true]);
  assert.equal(dlg.querySelector("h2").textContent, "Ajouter 2 jeux à Steam");
  await posting(() => button(dlg, "Ajouter à Steam").onclick());
  assert.deepEqual(bodies.map((b) => b.games.map((g) => g.id)), [[GAME.id, OTHER.id]]);
});

test("installation : la case est retenue, le nom n'est demandé que pour un seul jeu", async () => {
  const { init, openInstall } = await import("../assets/js/install-dialog.js");
  init();
  for (const id of ["in-run", "un-run"]) $(id).textContent = "";
  $("dlg-install").append(document.createElement("h2"));
  inst.machines = [client("salon", { games: [], free: 1e12 })];
  inst.loaded = true;
  replies.set("/api/install/status", { machines: inst.machines });
  replies.set("/api/install", { tasks: ["t1"] });
  openInstall([GAME]);
  assert.equal($("in-steam").checked, false);
  assert.equal($("in-steam-name").hidden, true);
  $("in-steam").checked = true;
  $("in-steam").onchange();
  assert.equal($("in-steam-name").hidden, false);
  assert.equal($("in-steam-title").value, "Ride 6");
  await posting(() => $("in-run").onclick());
  assert.deepEqual(bodies[0], { ids: [GAME.id], machines: ["salon"], steam: true, steam_title: "Ride 6" });
  openInstall([GAME, OTHER]);
  assert.equal($("in-steam").checked, true);
  assert.equal($("in-steam-name").hidden, true);
  storage.set("wsfs-install-steam", "0");
});
