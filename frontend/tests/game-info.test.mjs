// Onglet « Le jeu » : champs vides masqués, langue signalée, fiche changée pendant la lecture, saisie et choix.
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { calls, replies, tick } from "./dom.mjs";

const { $, state } = await import("../assets/js/core.js");
const { init, loadGameInfo } = await import("../assets/js/detail/game-info.js");
init();

const EMPTY = { title: "Jeu", summary: null, genres: [], released: "", developers: [], publishers: [], rating: null, players: [], controller: "",
  languages: [], requirements: {}, steam: null, steam_choice: "auto", steam_online: true, steam_error: "", gamelist_mismatch: "" };
const body = () => $("g-body").textContent;
async function open(id, data) {
  state.current = { id };
  replies.set("/api/image/info", { ...EMPTY, id, ...data });
  await loadGameInfo();
}

beforeEach(() => { calls.length = 0; });

test("rien de trouvé : pas de ligne vide, de quoi écrire et chercher", async () => {
  await open("win/Rien");
  assert.equal($("g-body").querySelectorAll(".g-row").length, 0);
  for (const text of ["Aucun résumé", "Écrire un résumé", "Jeu non reconnu sur Steam", "Chercher sur Steam"]) assert.ok(body().includes(text), text);
});

test("fiche complète", async () => {
  await open("win/Hades", { summary: { text: "Défiez le dieu des morts.", lang: "fr", source: "steam" }, genres: ["Action", "RPG"], released: "17 sept. 2020",
    developers: ["Supergiant"], publishers: ["Supergiant"], rating: { value: 93, source: "Metacritic" }, players: ["Solo"], controller: "complète",
    languages: [{ name: "Anglais", audio: true }, { name: "Français", audio: false }], requirements: { minimum: ["Processeur : i5"] },
    steam: { app_id: 1, name: "Hades", url: "https://store.steampowered.com/app/1/", how: "title" } });
  for (const text of ["Action, RPG", "Studio et éditeur", "93/100 (Metacritic)", "Français : textes", "Processeur : i5", "Source : Steam", "Ce n'est pas le bon jeu ?"]) {
    assert.ok(body().includes(text), text);
  }
  assert.ok(!body().includes("en anglais"));
});

test("texte anglais et absence de français signalés", async () => {
  await open("win/En", { summary: { text: "You explore the world.", lang: "en", source: "gamelist" }, languages: [{ name: "Anglais", audio: true }], gamelist_mismatch: "" });
  assert.ok(body().includes("en anglais") && body().includes("Pas de français (Anglais)"));
});

test("gamelist.xml d'un autre jeu, Steam coupé ou en panne : dit clairement", async () => {
  await open("win/T8", { gamelist_mismatch: "Tekken 7", steam_online: false });
  assert.ok(body().includes("« Tekken 7 »") && body().includes("Steam n'est pas consulté") && !body().includes("Chercher sur Steam"));
  await open("win/T9", { steam_error: "Steam injoignable" });
  assert.ok(body().includes("Steam injoignable"));
});

test("autre fiche ouverte pendant la lecture : la réponse est ignorée", async () => {
  replies.set("/api/image/info", { ...EMPTY, id: "win/A", genres: ["Genre de A"] });
  state.current = { id: "win/A" };
  const { fetch } = globalThis;
  globalThis.fetch = (...args) => { state.current = { id: "win/B" }; return fetch(...args); };   // pendant la requête
  try { await loadGameInfo(); } finally { globalThis.fetch = fetch; }
  assert.equal(calls.length, 1);
  assert.ok(!body().includes("Genre de A"));
});

test("liste parcourue vite : seule la fiche où l'on s'arrête est lue", async () => {
  const readings = ["win/C", "win/D", "win/E"].map((id) => { state.current = { id }; return loadGameInfo(); });
  await Promise.all(readings);
  assert.deepEqual(calls.map(([, path]) => path), ["/api/image/info?id=win%2FE"]);
});

test("résumé saisi puis jeu choisi", async () => {
  await open("win/Jeu");
  replies.set("/api/image/info/summary", { ...EMPTY, id: "win/Jeu", summary: { text: "À moi", lang: "autre", source: "manual" } });
  $("gs-text").value = "À moi";
  $("gs-save").onclick();
  await tick();
  assert.ok(body().includes("À moi") && body().includes("écrit par toi") && !body().includes("autre langue"));
  replies.set("/api/image/info/games", { games: [{ app_id: 30, name: "Jeu II", url: "" }] });
  $("g-body").querySelectorAll(".linklike").at(-1).onclick();
  await tick();
  replies.set("/api/image/info/game", { ...EMPTY, id: "win/Jeu", steam: { app_id: 30, name: "Jeu II", url: "x", how: "choice" }, steam_choice: "game" });
  $("gc-list").querySelectorAll(".g-pick")[0].onclick();
  await tick();
  assert.ok(body().includes("Fiche Steam : Jeu II"));
  assert.deepEqual(calls.filter(([m]) => m === "PUT").map(([, p]) => p.split("?")[0]), ["/api/image/info/summary", "/api/image/info/game"]);
});
