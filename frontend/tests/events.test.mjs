// Interface tenue à jour par les événements des clients, jamais par une interrogation régulière (SPEC § 1).
import assert from "node:assert/strict";
import { test } from "node:test";
import { calls, replies, tick } from "./dom.mjs";

const timers = [];
globalThis.setInterval = (run, ms) => { timers.push([run, ms]); return 0; };
const { state } = await import("../assets/js/core.js");
const { act, init: initActivity, loadActivity } = await import("../assets/js/activity.js");
const { inst, init: initInstall, loadInstall } = await import("../assets/js/install.js");
const { sv, init: initSaves, loadSaves } = await import("../assets/js/saves.js");
const { syncGames, syncPlan } = await import("../assets/js/saves-ops.js");

const SAVES = "/api/saves/status", INSTALL = "/api/install/status";
const settle = async () => { for (let i = 0; i < 6; i++) await tick(); };
const reads = () => calls.map(([, p]) => p.split("?")[0]).filter((p) => p === SAVES || p === INSTALL);
const box = (ok) => ({ id: "box", name: "SteamBox", ok });
const setLinks = (saves, install) => {
  replies.set(SAVES, { machines: [box(saves)], games: [] });
  replies.set(INSTALL, { machines: [{ ...box(install), games: [], parts: [] }] });
};
const activity = (changes, live = {}) => replies.set("/api/clients/activity", { seq: 1, changes, live, controllers: {}, contacts: {}, events: [] });

state.config = { mode: "connecte" };
replies.set("/api/saves/machines", { machines: [box(true)] });
replies.set("/api/saves/archives", { archives: [] });
replies.set("/api/tasks", []);

test("sans événement, la page ne fait interroger aucun client", async () => {
  initActivity(); initInstall(); initSaves();
  setLinks(true, true); activity(0);
  await loadSaves(); await loadInstall(); await settle();
  calls.length = 0;
  document.body.dataset.view = "saves";
  for (let i = 0; i < 5; i++) { for (const [run] of timers) run(); await settle(); }
  assert.ok(calls.some(([, p]) => p.startsWith("/api/clients/activity")));
  assert.deepEqual(reads(), []);
});

test("un événement traité fait relire une fois, dans toutes les vues", async () => {
  document.body.dataset.view = "images";
  calls.length = 0;
  activity(1);
  for (let i = 0; i < 3; i++) { await loadActivity(); await settle(); }
  assert.deepEqual(reads().sort(), [INSTALL, SAVES].sort());
  assert.ok(calls.some(([, p]) => p === `${SAVES}?refresh=true`));       // un client muet il y a 10 s est interrogé
});

test("une opération en cours reporte la relecture, sans la perdre", async () => {
  sv.op = { text: "…" };
  activity(2); calls.length = 0;
  await loadActivity(); await settle();
  assert.ok(!reads().includes(SAVES));
  sv.op = null;
  await loadActivity(); await settle();
  assert.equal(reads().filter((p) => p === SAVES).length, 1);
});

test("sauvegardes et en-tête ne se contredisent plus après une lecture ratée", async () => {
  setLinks(false, true);
  await loadSaves({ chained: true }); await settle();
  assert.deepEqual([sv.machines[0].ok, inst.machines[0].ok], [false, true]);
  setLinks(true, true);
  await loadInstall(); await settle();
  assert.deepEqual([sv.machines[0].ok, inst.machines[0].ok], [true, true]);
});

test("un désaccord qui dure ne boucle pas", async () => {
  setLinks(false, true); calls.length = 0;
  await loadInstall(); await settle(); await settle();
  assert.ok(reads().length <= 2, String(reads()));
  setLinks(true, true); await loadSaves(); await settle();
});

const m = (id, stateName, action, newest = 1) => ({ id, name: id, state: stateName, action, newest, fingerprint: `${id}${newest}` });

test("Synchroniser traite aussi les copies à envoyer au manager et à en recevoir", async () => {
  sv.machines = [{ id: "box", name: "SteamBox", ok: true }, { id: "ai", name: "aibox", ok: true }, { id: "deck", name: "deck", ok: false }];
  const up = { game: "fc27", machines: [m("box", "présente", "remonter"), m("ai", "absente", "absente")] };
  const down = { game: "recu", machines: [m("ai", "présente", "descendre")] };
  const move = { game: "hyrule", machines: [m("box", "plus avancée", ""), m("ai", "en retard", "")] };
  const conflict = { game: "conflit", machines: [m("box", "présente", "conflit")] };
  const off = { game: "loin", machines: [m("deck", "injoignable", "")] };
  const all = [up, down, move, conflict, off];
  const plan = syncPlan(all);
  assert.deepEqual([plan.ups, plan.downs, plan.moves].map((l) => l.map((x) => x.g.game)), [["fc27"], ["recu"], ["hyrule"]]);
  assert.equal(syncPlan([conflict, off]).count, 0);

  // Une opération à la fois, dans l'ordre : envoi, réception, puis entre clients
  const bodies = [], real = globalThis.fetch, wait = globalThis.setTimeout;
  globalThis.setTimeout = (run, ms, ...a) => wait(run, Math.min(ms, 1), ...a);
  globalThis.fetch = async (url, o = {}) => {
    if (o.method === "POST") { bodies.push([String(url), JSON.parse(o.body)]); return { ok: true, status: 200, json: async () => ({ task: "t1" }) }; }
    if (String(url) === "/api/tasks/t1") return { ok: true, status: 200, json: async () => ({ id: "t1", status: "done", params: {} }) };
    return real(url, o);
  };
  replies.set(SAVES, { machines: sv.machines, games: all });
  syncGames(all);
  for (let i = 0; i < 40 && bodies.length < 3; i++) await settle();
  globalThis.fetch = real; globalThis.setTimeout = wait;
  assert.deepEqual(bodies, [["/api/saves/pull", { source: "box", games: ["fc27"] }],
    ["/api/saves/push", { targets: ["ai"], games: ["recu"] }],
    ["/api/saves/push", { source: "auto", targets: ["box", "ai"], games: ["hyrule"] }]]);
});
