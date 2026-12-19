// Le jeu d'un client est-il à jour ? Tableau des verdicts, puis affichage dans la fiche et la liste.
import assert from "node:assert/strict";
import { test } from "node:test";
import { document, replies } from "./dom.mjs";

const { $, state } = await import("../assets/js/core.js");
const { applyMode } = await import("../assets/js/mode.js");
const { versionVerdict } = await import("../assets/js/install-version.js");
const { inst, instCell, instPins, renderInstBox } = await import("../assets/js/install.js");

replies.set("/api/install/status", { machines: [] });

const GAME = { id: "win/Jeu", name: "Jeu", system: "win", kind: "image", path: "/roms/win/Jeu.wsquashfs", size: 1000, version: "v1.4.0" };
const FOLDER = { ...GAME, id: "win/Jeu.pc", kind: "folder", path: "/roms/win/Jeu.pc" };

const CASES = [
  ["identiques, sans « v » ni casse", "v1.4.0 GOG", { version: "1.4.0 gog", size: 5, reads: true }, "same"],
  ["zéros de fin", "1.4", { version: "1.4.0", size: 5, reads: true }, "same"],
  ["client plus ancien", "1.10", { version: "1.9", size: 1000, reads: true }, "behind"],
  ["client plus récent", "1.4.0", { version: "1.5", size: 1000, reads: true }, "ahead"],
  ["pas comparables", "1.2.0 Build 9", { version: "1.2.0 Build 8", size: 1000, reads: true }, "differs"],
  ["grands nombres", "100000000000000000002", { version: "100000000000000000001", reads: true }, "behind"],
  ["sans version, même taille", "", { version: "", size: 1000, reads: true }, "same-size"],
  ["sans version, autre taille", "", { version: "", size: 999, reads: true }, "other-image"],
  ["version au manager seulement, même taille", "1.4", { version: "", size: 1000, reads: true }, "same-size"],
  ["pas encore lue", "1.4", { size: 999, reads: true }, "reading"],
  ["agent 18, même taille", "1.4", { size: 1000, reads: false }, "same-size"],
  ["agent 18, autre taille", "1.4", { size: 999, reads: false }, "other-image"],
];
for (const [name, version, copy, key] of CASES) {
  test(`verdict : ${name}`, () => assert.equal(versionVerdict({ ...GAME, version }, copy).key, key));
}

test("verdict : dossier .pc, la taille ne compte pas", () => {
  assert.equal(versionVerdict({ ...FOLDER, version: "" }, { version: "", size: null, reads: true }).key, "unknown");
  assert.equal(versionVerdict(FOLDER, { version: "1.4.0", size: null, reads: true }).key, "same");
});

test("agent 18 : l'infobulle dit de mettre le lanceur à jour", () => {
  assert.match(versionVerdict(GAME, { size: 1, reads: false }).tip, /Lanceur du client à mettre à jour/);
});

const machine = (id, more) => ({ id, name: id, ok: true, message: "", games: [], folders: [], parts: [], others: [], sizes: {}, hidden: [],
  system: "win", versions: {}, reads_versions: true, known: null, ...more });
const FILE = "Jeu.wsquashfs";

function setup(machines, game = GAME) {
  state.config = { mode: "connecte" };
  state.items = [game];
  state.byId = new Map([[game.id, game]]);
  state.current = game;
  Object.assign(inst, { machines, loaded: true, error: "" });
  applyMode();
}

test("fiche : une ligne par client, hors ligne au dernier état connu", () => {
  setup([
    machine("aibox", { games: [FILE], sizes: { [FILE]: 1000 }, versions: { [FILE]: "1.4.0" } }),
    machine("salon", { games: [FILE], sizes: { [FILE]: 900 }, versions: { [FILE]: "1.3.2" } }),
    machine("deck", { ok: false, system: null, known: { at: 1765540000, system: "win", reads_versions: true, games: { [FILE]: { size: 900, version: "1.3" } } } }),
    machine("vide", {}),
  ]);
  renderInstBox();
  const rows = $("d-inst-where").querySelectorAll(".inst-row").map((r) => r.textContent);
  assert.equal(rows.length, 3);
  assert.match(rows[0], /aibox.*1\.4\.0.*à jour/);
  assert.match(rows[1], /salon.*1\.3\.2.*pas à jour \(manager : 1\.4\.0\)/);
  assert.match(rows[2], /deck.*1\.3.*pas à jour.*vu le 12\/12/);
});

test("fiche : jeu hors du dossier d'installation, présent mais sans verdict", () => {
  setup([machine("aibox", { system: "non-steam", others: [{ system: "win", name: FILE }] })]);
  renderInstBox();
  const [row] = $("d-inst-where").querySelectorAll(".inst-row");
  assert.match(row.textContent, /aibox.*non comparée/);
  assert.equal(instCell(GAME).querySelectorAll(".outdated").length, 0);
});

test("fiche d'un dossier .pc : versions montrées, sans installer ni désinstaller", () => {
  setup([machine("aibox", { folders: ["Jeu.pc"], versions: { "Jeu.pc": "1.3" } })], FOLDER);
  renderInstBox();
  assert.equal($("d-inst").hidden, false);
  assert.equal($("d-inst-acts").hidden, true);
  assert.match($("d-inst-where").textContent, /pas à jour/);
});

test("liste et jaquettes : point sur le logo du client en retard seulement", () => {
  setup([
    machine("aibox", { games: [FILE], sizes: { [FILE]: 1000 }, versions: { [FILE]: "1.4.0" } }),
    machine("salon", { games: [FILE], sizes: { [FILE]: 900 }, versions: { [FILE]: "1.3" } }),
  ]);
  for (const node of [instCell(GAME), instPins(GAME)]) {
    assert.equal(node.querySelectorAll(".outdated").length, 1);
    assert.match(node.title, /salon : pas à jour/);
  }
  assert.ok(document);
});
