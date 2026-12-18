// Formatage et petites fonctions pures de l'interface.
import assert from "node:assert/strict";
import { test } from "node:test";
import "./dom.mjs";

const { ago, bigSize, el, setUnavailable, size } = await import("../assets/js/core.js");
const { ansiToHtml, stripAnsi } = await import("../assets/js/mode.js");
const { spanText } = await import("../assets/js/activity.js");

test("tailles lisibles", () => {
  assert.deepEqual([0, 1500, 2e6, 1.25e9].map(size), ["0 o", "2 Ko", "2 Mo", "1,3 Go"]);
  assert.equal(bigSize(4.29e12, 2), "4,29 To");
});

test("temps écoulé", () => {
  const now = Date.now() / 1000;
  assert.deepEqual([0, now, now - 300, now - 3 * 3600, now - 800 * 86400].map(ago), ["", "à l'instant", "il y a 5 min", "il y a 3 h", "il y a 2 ans"]);
  assert.deepEqual([42, 720, 3900].map(spanText), ["42 s", "12 min", "1 h 05"]);
});

test("sortie du lanceur : le HTML est échappé, les couleurs gardées", () => {
  const html = ansiToHtml('\x1b[1;31m<img src=x onerror="alert(1)">\x1b[0m & fin');
  assert.equal(html, '<span class="ansi-b ansi-1">&lt;img src=x onerror=&quot;alert(1)&quot;&gt;</span> &amp; fin');
  assert.equal(stripAnsi("\x1b[32mok\x1b[0m"), "ok");
});

test("action impossible : grisée avec sa raison, puis rendue à l'état normal", () => {
  const b = el("button", { title: "Installer" });
  setUnavailable(b, "Aucun client");
  assert.deepEqual([b.disabled, b.title, b.getAttribute("aria-disabled")], [true, "Aucun client", "true"]);
  setUnavailable(b, "");
  assert.deepEqual([b.disabled, b.title, b.getAttribute("aria-disabled")], [false, "Installer", null]);
});
