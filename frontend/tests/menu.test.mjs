// Menus d'actions : le clic qui ouvre un menu ne doit pas le refermer aussitôt.
import assert from "node:assert/strict";
import { test } from "node:test";
import { document } from "./dom.mjs";

const { el } = await import("../assets/js/core.js");
const { closeOnOutsideClick, menus, openMenuNode } = await import("../assets/js/menu.js");

// Le clic sur le déclencheur remonte jusqu'au document : le gestionnaire global le voit après
// l'ouverture (bouton « Plateforme » des réglages de lancement, hors d'un .dd, 21/12/2026).
test("le clic qui ouvre un menu hors d'un .dd ne le referme pas", () => {
  const trigger = el("button", { type: "button", "aria-haspopup": "menu" });
  const wrap = el("span", { className: "cfg-plat" }, trigger);
  const outside = el("button", { type: "button" });
  document.body.append(wrap, outside);
  const item = el("button", { type: "button", className: "menu-item" });
  openMenuNode(wrap, [item], trigger);
  closeOnOutsideClick({ target: trigger });
  assert.ok(menus.open, "le menu doit rester ouvert après le clic qui l'ouvre");
  closeOnOutsideClick({ target: item });
  assert.ok(menus.open, "un clic dans le menu ne le referme pas");
  closeOnOutsideClick({ target: outside });
  assert.equal(menus.open, null, "un clic ailleurs le referme");
});
