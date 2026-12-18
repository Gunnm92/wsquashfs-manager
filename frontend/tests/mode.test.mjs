// Mode autonome : la base. Les fonctions connectées n'existent qu'une fois le mode « connecté » lu.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { beforeEach, test } from "node:test";
import { calls, document, replies, tick } from "./dom.mjs";

const { $, state } = await import("../assets/js/core.js");
const { applyMode, connected } = await import("../assets/js/mode.js");
const { CONNECTED_VIEWS, showView } = await import("../assets/js/header.js");
const { renderLibrary } = await import("../assets/js/library.js");

const GAME = { id: "win/Jeu", name: "Jeu", system: "win", kind: "image", path: "/roms/win/Jeu.wsquashfs", size: 1000, type: "game_only",
  runner: "default", cmd: "a.exe", version: "1", state: "ok", saves_present: false, extras: [], override: [] };

replies.set("/api/library", [GAME]);
replies.set("/api/install/status", { machines: [] });
replies.set("/api/saves/status", { machines: [], games: [] });
replies.set("/api/config/machines", { machines: [] });
replies.set("/api/config/folders", { folders: [] });

const enter = (mode) => { state.config = mode && { mode }; applyMode(); };

beforeEach(() => {
  state.items = [GAME];
  state.byId = new Map([[GAME.id, GAME]]);
  enter("autonome");
  calls.length = 0;
});

test("sans configuration lue, rien de connecté n'est activé", () => {
  enter(null);
  assert.equal(connected(), false);
  assert.equal(document.body.dataset.mode, "autonome");
});

test("le mode connecté active les fonctions connectées", () => {
  enter("connecte");
  assert.equal(connected(), true);
  assert.equal(document.body.dataset.mode, "connecte");
});

for (const view of ["saves", "config"]) {
  test(`autonome : la vue ${view} n'existe pas et n'appelle pas le serveur`, async () => {
    showView(view);
    await tick();
    assert.equal(document.body.dataset.view, "images");
    assert.deepEqual(calls.filter(([, path]) => /\/api\/(config|saves)/.test(path)), []);
  });

  test(`la vue ${view} se ferme quand le manager passe en autonome`, () => {
    enter("connecte");
    showView(view);
    assert.equal(document.body.dataset.view, view);
    enter("autonome");
    assert.equal(document.body.dataset.view, "images");
  });
}

test("colonne des clients : construite en connecté, absente en autonome", () => {
  const columns = () => [$("thead"), $("rows")].map((n) => n.querySelectorAll(".c-inst").length);
  renderLibrary();
  assert.equal($("rows").children.length, 1);
  assert.deepEqual(columns(), [0, 0]);
  enter("connecte");
  renderLibrary();
  assert.deepEqual(columns(), [1, 1]);
});

test("index.html : l'onglet de chaque vue connectée est marqué data-connected, les autres non", () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const tabs = [...html.matchAll(/<button data-view="(\w+)"([^>]*)>/g)].map(([, view, attrs]) => [view, attrs.includes("data-connected")]);
  assert.ok(tabs.length >= 3);
  for (const [view, marked] of tabs) assert.equal(marked, CONNECTED_VIEWS.has(view), view);
});
