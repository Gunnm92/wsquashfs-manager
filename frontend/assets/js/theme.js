// theme.js — Thème de l'interface (Réglages › Apparence) : galerie, choix appliqué au clic et retenu sur ce navigateur.
// Les couleurs sont dans css/themes.css ; ici, seulement la liste proposée. Nuit est le thème de base
// (css/tokens.css) : ni attribut data-theme, ni valeur retenue. index.html pose l'attribut avant le premier
// affichage, avec la même clé.

import { $, el, icon, storage } from "./core.js";

const THEME_KEY = "wsfs-theme";

export const THEMES = [
  { id: "nuit", name: "Nuit" },
  { id: "oled", name: "Noir OLED" },
  { id: "clair", name: "Clair" },
  { id: "nord", name: "Nord" },
  { id: "retro", name: "Rétro" },
  { id: "prune", name: "Prune" },
];

const BASE = THEMES[0].id;

export const currentTheme = () => document.documentElement.dataset.theme ?? BASE;

export function applyTheme(id) {
  const known = THEMES.some((t) => t.id === id) ? id : BASE;
  const root = document.documentElement;
  if (known === BASE) delete root.dataset.theme;
  else root.dataset.theme = known;
  storage.set(THEME_KEY, known === BASE ? null : known);
  // Barre du navigateur sur téléphone : la couleur du fond de la page
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", getComputedStyle(root).getPropertyValue("--bg").trim());
  for (const card of $("st-themes").children) {
    const on = card.dataset.theme === known;
    card.setAttribute("aria-checked", String(on));
    card.tabIndex = on ? 0 : -1;
  }
}

// Vignette : la carte porte data-theme, elle se dessine donc avec les couleurs de son propre thème
function themeCard({ id, name }) {
  const card = el("button", { type: "button", role: "radio", className: "th-card", "data-theme": id },
    el("span", { className: "th-pic", "aria-hidden": "true" },
      el("span", { className: "th-bar" }, el("i", { className: "th-logo" }), el("i", { className: "th-line" })),
      el("span", { className: "th-row" }, el("i", { className: "th-line" }), el("i", { className: "th-dot" })),
      el("span", { className: "th-row" }, el("i", { className: "th-line short" }), el("i", { className: "th-dot two" }))),
    el("span", { className: "th-name" }, name, icon("check", "sm")));
  card.onclick = () => applyTheme(id);
  return card;
}

const STEPS = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };

export function init() {
  const box = $("st-themes");
  box.replaceChildren(...THEMES.map(themeCard));
  box.addEventListener("keydown", (event) => {
    const step = STEPS[event.key];
    if (!step) return;
    event.preventDefault();
    const at = THEMES.findIndex((t) => t.id === currentTheme());
    const next = (at + step + THEMES.length) % THEMES.length;
    applyTheme(THEMES[next].id);
    box.children[next].focus();
  });
  applyTheme(storage.get(THEME_KEY));
}
