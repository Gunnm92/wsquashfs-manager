// « Images du jeu… » : onglets, choix, retour à l'automatique, envoi des seuls changements, recherche sous un autre nom.
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { calls, replies, tick } from "./dom.mjs";

const { state } = await import("../assets/js/core.js");
const { openArtset } = await import("../assets/js/art-set.js");

const BASE = { sgdb_configured: true, game: { id: 7, name: "RIDE 6" }, games: [], query: "Ride 6", default_query: "Ride 6", alias: null, sgdb_error: null, steam_error: "" };
const list = (chosen = {}, keys = ["sgdb:1", "sgdb:2"]) => ({ ...BASE, chosen, auto: keys[0] ?? null, candidates: keys.map((key) => ({ key, source: "sgdb", author: "a", score: 1 })) });
const item = { id: "win/Ride 6", name: "Ride 6", kind: "image", art: "" };
const button = (dlg, text) => dlg.querySelectorAll("button").find((b) => b.textContent === text);
const tiles = (dlg) => dlg.querySelectorAll(".art-cand");
const selected = (dlg) => tiles(dlg).findIndex((t) => t.classList.contains("selected"));
async function open(reply) {
  replies.set("/api/image/artset", reply);
  const dlg = openArtset(item);
  await tick();
  return dlg;
}

beforeEach(() => { calls.length = 0; state.byId = new Map([[item.id, item]]); });

test("sans choix : la proposition automatique est marquée, rien à enregistrer", async () => {
  const dlg = await open(list());
  assert.equal(selected(dlg), 0);
  assert.ok(button(dlg, "Enregistrer").disabled && button(dlg, "Choix automatique").disabled);
});

test("choisir une autre affiche, puis l'enregistrer", async () => {
  const dlg = await open(list());
  tiles(dlg)[1].onclick();
  assert.equal(selected(dlg), 1);
  assert.ok(!button(dlg, "Enregistrer").disabled);
  const bodies = [], { fetch } = globalThis;
  globalThis.fetch = (url, options) => { bodies.push(options?.body); return fetch(url, options); };
  try { await button(dlg, "Enregistrer").onclick(); } finally { globalThis.fetch = fetch; }
  assert.deepEqual(JSON.parse(bodies[0]), { choices: { cover: "sgdb:2" } });
});

test("revenir à l'automatique", async () => {
  const dlg = await open(list({ cover: "sgdb:2" }));
  assert.equal(selected(dlg), 1);
  button(dlg, "Choix automatique").onclick();
  assert.equal(selected(dlg), 0);
  assert.ok(!button(dlg, "Enregistrer").disabled);
  tiles(dlg)[1].onclick();                              // de nouveau le choix enregistré : plus rien à envoyer
  assert.ok(button(dlg, "Enregistrer").disabled);
});

test("choix absent de la liste : montré en premier", async () => {
  const dlg = await open(list({ cover: "sgdb:9" }));
  assert.equal(tiles(dlg).length, 3);
  assert.equal(selected(dlg), 0);
  assert.ok(tiles(dlg)[0].textContent.includes("Choix actuel"));
});

test("un autre onglet lit son type", async () => {
  const dlg = await open(list());
  button(dlg, "Logo").onclick();
  await tick();
  assert.ok(calls.some(([, path]) => path.startsWith("/api/image/artset?") && path.includes("kind=logo")));
});

test("rien de trouvé et Steam en panne : dit, sans bloquer", async () => {
  const dlg = await open({ ...list({}, []), steam_error: "Steam injoignable" });
  assert.ok(dlg.textContent.includes("Aucune image de ce type") && dlg.textContent.includes("Steam injoignable"));
});
