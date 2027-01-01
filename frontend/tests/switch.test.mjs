// Jeux Switch de l'onglet Sauvegardes : icône de console Switch ou Switch 2.
import assert from "node:assert/strict";
import { test } from "node:test";
import "./dom.mjs";

const { consoleMark } = await import("../assets/js/saves.js");

test("un jeu Switch porte l'icône de sa console, un autre jeu aucune", () => {
  const [one] = consoleMark({ kind: "switch", system: "switch" });
  const [two] = consoleMark({ kind: "switch", system: "switch2" });
  assert.equal(one.title, "Nintendo Switch");
  assert.equal(two.title, "Nintendo Switch 2");
  assert.deepEqual(consoleMark({ kind: "jeu", system: "win" }), []);
  assert.deepEqual(consoleMark({ kind: "dossier", system: "" }), []);
});
