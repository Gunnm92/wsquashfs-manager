// detail/game-info.js — Onglet « Le jeu » : résumé, identité, joueurs, langues et configuration requise
// (GET /api/image/info), résumé saisi à la main et choix du jeu sur Steam.

import { api } from "../api.js";
import { $, el, icon, state, toast } from "../core.js";
import { notice } from "./autorun.js";

const game = { data: null, seq: 0, results: [] };

const url = (id, path = "") => `/api/image/info${path}?id=${encodeURIComponent(id)}`;
const link = (text, action) => { const b = el("button", { type: "button", className: "linklike", textContent: text }); b.onclick = action; return b; };
const SOURCES = { gamelist: "gamelist.xml", steam: "Steam", manual: "écrit par toi" };
const FOREIGN = { en: "en anglais", autre: "dans une autre langue" };

const PAUSE = 250;          // ms avant de lire une fiche : parcourir vite la liste n'interroge pas Steam à chaque jeu

// Lecture à l'ouverture de l'onglet, le premier de la fiche ; une réponse arrivée après le passage à une autre fiche est ignorée
export async function loadGameInfo() {
  const id = state.current?.id;
  if (!id) return;
  if (game.data?.id === id) paint();          // déjà lue : montrée tout de suite, puis relue (cache du serveur)
  else {
    game.data = null;
    $("g-body").replaceChildren(el("p", { className: "dnote" }, el("span", { className: "spinner" }), "Recherche des informations du jeu…"));
    await new Promise((done) => setTimeout(done, PAUSE));
    if (state.current?.id !== id) return;
  }
  await update(id, () => api(url(id), { timeout: 90000 }));
}

// Envoie une demande et affiche la fiche rendue ; vrai si elle a réussi
async function update(id, request) {
  const mine = ++game.seq;
  try {
    const data = await request();
    if (mine === game.seq && state.current?.id === id) { game.data = data; paint(); }
    return true;
  } catch (error) {
    if (mine !== game.seq || state.current?.id !== id) return false;
    if (game.data) toast(error.message, "alert", true);
    else $("g-body").replaceChildren(notice("err", `Lecture impossible : ${error.message}`));
    return false;
  }
}

function summaryNode(d) {
  const s = d.summary;
  if (!s) {
    return el("div", { className: "g-summary" }, el("p", { className: "muted", textContent: "Aucun résumé trouvé pour ce jeu." }),
      el("div", { className: "g-src" }, link("Écrire un résumé", openSummary)));
  }
  const text = el("p", { className: "g-text", textContent: s.text });
  // Texte long : coupé à quelques lignes, à déplier
  const long = s.text.length > 420 || s.text.split("\n").length > 7;
  text.classList.toggle("clamp", long);
  const more = long ? link("Lire la suite", () => { more.textContent = text.classList.toggle("clamp") ? "Lire la suite" : "Réduire"; }) : null;
  return el("div", { className: "g-summary" }, text, el("div", { className: "g-src" }, more,
    FOREIGN[s.lang] && s.source !== "manual" ? el("span", { className: "chip plain t-accent", textContent: FOREIGN[s.lang] }) : null,
    el("span", { className: "muted", textContent: `Source : ${SOURCES[s.source]}` }), link("Modifier", openSummary)));
}

// Français disponible (voix, textes) ou non ; les autres langues en infobulle
function languagesNode(list) {
  const fr = list.find((l) => /^fran[cç]ais|^french/i.test(l.name));
  const others = list.filter((l) => l !== fr).map((l) => l.name + (l.audio ? " (voix)" : "")).join(", ");
  return el("span", { className: fr ? "" : "warn", title: others ? `Autres langues : ${others}` : "",
    textContent: fr ? `Français : ${fr.audio ? "voix et textes" : "textes"}` : `Pas de français (${list.slice(0, 3).map((l) => l.name).join(", ")}${list.length > 3 ? "…" : ""})` });
}

function requirementsNode(req) {
  const part = (title, lines) => lines ? [el("h4", { textContent: title }), el("ul", {}, ...lines.map((l) => el("li", { textContent: l })))] : [];
  return el("details", { className: "g-req" }, el("summary", { textContent: "Configuration requise" }),
    ...part("Minimale", req.minimum), ...part("Recommandée", req.recommended));
}

// Jeu retenu sur Steam, et de quoi le corriger
function steamNode(d) {
  const line = el("p", { className: "g-steam" });
  if (d.steam) {
    line.append("Fiche Steam : ", el("a", { href: d.steam.url, target: "_blank", rel: "noopener noreferrer", textContent: d.steam.name }));
  } else {
    line.append(d.steam_choice === "none" ? "Sans fiche Steam, à ta demande." : !d.steam_online ? "Steam n'est pas consulté (Réglages › Fiche du jeu)."
      : d.steam_error ? d.steam_error : "Jeu non reconnu sur Steam.");
  }
  if (d.steam_online) line.append(d.steam ? " · " : " ", link(d.steam ? "Ce n'est pas le bon jeu ?" : "Chercher sur Steam", openChoice));
  return line;
}

function paint() {
  const d = game.data;
  const row = (label, value) => value && (value instanceof Node || value.length)
    ? el("div", { className: "g-row" }, el("span", { className: "k", textContent: label }),
      el("span", { className: "v" }, value instanceof Node ? value : Array.isArray(value) ? value.join(", ") : value)) : null;
  const same = d.developers.join() === d.publishers.join();
  $("g-body").replaceChildren(...[summaryNode(d),
    d.gamelist_mismatch ? notice("info", `gamelist.xml décrit « ${d.gamelist_mismatch} » : sans doute un autre jeu, ses informations sont ignorées.`) : null,
    el("div", { className: "g-rows" },
      row("Genres", d.genres), row("Sortie", d.released),
      row(same ? "Studio et éditeur" : "Studio", d.developers), same ? null : row("Éditeur", d.publishers),
      row("Note", d.rating ? `${d.rating.value}/100 (${d.rating.source})` : ""),
      row("Joueurs", d.players), row("Manette", d.controller ? `prise en charge ${d.controller}` : ""),
      row("Langues", d.languages.length ? languagesNode(d.languages) : "")),
    Object.keys(d.requirements).length ? requirementsNode(d.requirements) : null,
    steamNode(d)].filter(Boolean));
}

// ------------------------------------------------------------------ résumé écrit à la main

function openSummary() {
  const s = game.data.summary;
  $("gs-text").value = s?.text || "";
  $("gs-reset").hidden = s?.source !== "manual";
  $("dlg-game-summary").showModal();
}

async function saveSummary(text) {
  const { id } = game.data;
  $("dlg-game-summary").close();
  if (await update(id, () => api(url(id, "/summary"), { method: "PUT", body: { text } }))) {
    toast(text.trim() ? "Résumé enregistré" : "Retour au résumé trouvé");
  }
}

// ------------------------------------------------------------------ choix du jeu

function openChoice() {
  const d = game.data;
  $("gc-q").value = d.steam?.name || d.title;
  $("gc-auto").hidden = d.steam_choice === "auto";
  $("gc-none").hidden = d.steam_choice === "none";
  $("gc-list").replaceChildren();
  $("dlg-game-choice").showModal();
  searchGames();
}

async function searchGames() {
  const { id } = game.data, q = $("gc-q").value.trim(), list = $("gc-list");
  if (!q) return;
  const say = (text) => list.replaceChildren(el("p", { className: "dlg-intro", textContent: text }));
  say("Recherche…");
  try {
    const { games } = await api(`${url(id, "/games")}&q=${encodeURIComponent(q)}`, { timeout: 60000 });
    if (game.data?.id !== id || $("gc-q").value.trim() !== q) return;
    if (!games.length) { say("Aucun jeu trouvé. Essayer un nom plus court."); return; }
    list.replaceChildren(...games.map((g) => {
      const pick = el("button", { type: "button", className: "g-pick" }, el("span", { textContent: g.name }),
        g.app_id === game.data.steam?.app_id ? icon("check", "sm") : "");
      pick.onclick = () => choose("PUT", { app_id: g.app_id });
      return pick;
    }));
  } catch (error) {
    say(error.message);
  }
}

async function choose(method, body) {
  const { id } = game.data;
  $("dlg-game-choice").close();
  await update(id, () => api(url(id, "/game"), { method, body, timeout: 90000 }));
}

export function init() {
  $("gs-save").onclick = () => saveSummary($("gs-text").value);
  $("gs-reset").onclick = () => saveSummary("");
  $("gc-form").addEventListener("submit", (event) => { event.preventDefault(); searchGames(); });
  $("gc-auto").onclick = () => choose("DELETE");
  $("gc-none").onclick = () => choose("PUT", { app_id: null });
}
