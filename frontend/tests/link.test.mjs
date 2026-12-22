// État de liaison d'un client : en ligne, à distance (il appelle, le manager ne peut pas le joindre), hors ligne.
import assert from "node:assert/strict";
import { test } from "node:test";
import "./dom.mjs";

const { act, linkOf, linkText } = await import("../assets/js/activity.js");

test("à distance seulement pour un appel récent venu d'Internet", () => {
  const now = Math.floor(Date.now() / 1000);
  act.contacts = { deck: { at: now - 300, away: true }, vieux: { at: now - 7200, away: true }, maison: { at: now - 300, away: false } };
  assert.deepEqual(["deck", "vieux", "maison", "jamais"].map((id) => linkText({ id, ok: false })),
    ["à distance, vu il y a 5 min", "hors ligne, vu il y a 2 h", "hors ligne, vu il y a 5 min", "hors ligne"]);
  assert.deepEqual([linkOf({ id: "deck", ok: true }).key, linkOf({ id: "deck", ok: false }).key], ["ok", "away"]);
});
