// Ancienne version (.old) et annulation d'une retouche en place : deux choses différentes.
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { calls, document, replies, tick } from "./dom.mjs";

const { $, state } = await import("../assets/js/core.js");
const { applyMode } = await import("../assets/js/mode.js");
const { renderLibrary } = await import("../assets/js/library.js");
const { init } = await import("../assets/js/actions.js");

init();
replies.set("/api/recovery", []);
const DELETE = "Supprimer l'ancienne version", RESTORE = "Restaurer l'ancienne version", UNDO = "Annuler la dernière modification";

function show(extra) {
  const game = { id: "win/Jeu", name: "Jeu", system: "win", kind: "image", path: "/roms/win/Jeu.wsquashfs", size: 1000, type: "game_only",
    runner: "default", cmd: "a.exe", version: "1", state: "ok", extras: [], override: [], has_old: false, can_undo: false, ...extra };
  state.items = [game];
  state.byId = new Map([[game.id, game]]);
  state.current = game;
  replies.set("/api/library", [game]);
  renderLibrary();
}

// Menu « ⋯ » de la fiche : libellé → action disponible ?
function menu() {
  $("d-more").onclick();
  const items = [...document.body.walk()].filter((n) => n.tagName === "BUTTON" && (n.role ?? n.getAttribute("role"))?.startsWith("menuitem"));
  return new Map(items.map((n) => [n.textContent.trim(), n]));
}

beforeEach(() => {
  for (const n of document.body.children.filter((c) => !c.id)) n.remove();      // menus ouverts par le test précédent
  state.config = { mode: "autonome" };
  applyMode();
  calls.length = 0;
});

test("retouche en place : rien à supprimer, seulement une annulation", async () => {
  show({ can_undo: true });
  assert.equal($("rows").textContent.includes(".old"), false);
  const items = menu();
  assert.equal(items.get(DELETE).disabled, true);
  assert.equal(items.get(RESTORE).disabled, true);
  assert.equal(items.get(UNDO).disabled, false);
  items.get(UNDO).click();
  await tick();
  assert.deepEqual(calls[0], ["POST", "/api/image/undo?id=win%2FJeu"]);
});

test("reconstruction : le vrai .old se supprime ou se restaure", () => {
  show({ has_old: true, old_size: 900 });
  assert.equal($("rows").textContent.includes(".old"), true);
  const items = menu();
  assert.equal(items.get(DELETE).disabled, false);
  assert.equal(items.get(RESTORE).disabled, false);
  assert.equal(items.get(UNDO).disabled, true);
});

test("image jamais modifiée : rien de disponible", () => {
  show({});
  const items = menu();
  for (const label of [DELETE, RESTORE, UNDO]) assert.equal(items.get(label).disabled, true, label);
});
