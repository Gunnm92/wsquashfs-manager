// Thèmes : choix retenu par navigateur, une palette par thème, lisibilité, et aucune couleur en dur dans les vues.
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { beforeEach, test } from "node:test";
import { document } from "./dom.mjs";

const { $, storage } = await import("../assets/js/core.js");
const { THEMES, applyTheme, currentTheme, init } = await import("../assets/js/theme.js");

const ids = THEMES.map((t) => t.id);
const root = document.documentElement;
const cards = () => $("st-themes").children;
const checked = () => cards().filter((c) => c.getAttribute("aria-checked") === "true").map((c) => c.dataset.theme);

beforeEach(() => { storage.set("wsfs-theme", null); delete root.dataset.theme; init(); });

test("choisir un thème l'applique tout de suite et le retient", () => {
  cards().find((c) => c.dataset.theme === "nord").click();
  assert.equal(root.dataset.theme, "nord");
  assert.equal(storage.get("wsfs-theme"), "nord");
  assert.deepEqual(checked(), ["nord"]);
});

test("Nuit, le thème de base, ne laisse ni attribut ni valeur retenue", () => {
  applyTheme("clair");
  applyTheme("nuit");
  assert.equal(root.dataset.theme, undefined);
  assert.equal(storage.get("wsfs-theme"), null);
  assert.deepEqual(checked(), ["nuit"]);
});

test("au démarrage, le thème retenu est repris ; un thème inconnu ramène à Nuit", () => {
  storage.set("wsfs-theme", "retro");
  init();
  assert.equal(currentTheme(), "retro");
  storage.set("wsfs-theme", "disparu");
  root.dataset.theme = "disparu";         // posé par le script de tête de index.html
  init();
  assert.equal(currentTheme(), "nuit");
  assert.equal(root.dataset.theme, undefined);
});

test("au clavier, les flèches passent d'un thème à l'autre ; un seul est dans l'ordre de tabulation", () => {
  const press = (key) => $("st-themes").listeners.keydown.at(-1)({ key, preventDefault() {} });
  press("ArrowRight");
  assert.equal(currentTheme(), ids[1]);
  press("ArrowLeft"); press("ArrowLeft");
  assert.equal(currentTheme(), ids.at(-1));
  assert.deepEqual(cards().filter((c) => c.tabIndex === 0).map((c) => c.dataset.theme), [ids.at(-1)]);
});

// ------------------------------------------------------------------ feuilles de style

const css = (name) => readFileSync(new URL(`../assets/css/${name}`, import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const rules = (text) => [...text.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => ({
  selector: selector.trim(),
  vars: Object.fromEntries([...body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)].map(([, k, v]) => [k, v.trim()])),
}));
const themeRules = rules(css("themes.css"));
const own = (id) => themeRules.filter((r) => r.selector === `[data-theme="${id}"]`);
const shared = themeRules.filter((r) => r.selector.startsWith("[data-theme]"));
const tokensOf = (id) => Object.assign({}, ...rules(css("tokens.css")).map((r) => r.vars),
  ...(id === "nuit" ? [] : [...shared, ...own(id)].map((r) => r.vars)));

// Valeur calculée d'un jeton : [r, v, b], mélanges color-mix() compris
function color(vars, value) {
  const text = value.replace(/var\((--[\w-]+)\)/g, (_, k) => { assert.ok(k in vars, `${k} non défini`); return vars[k]; });
  if (text !== value) return color(vars, text);
  if (/^#[0-9a-f]{6}$/i.test(text)) return [1, 3, 5].map((i) => parseInt(text.slice(i, i + 2), 16));
  const inner = /^color-mix\(in srgb,\s*(.*)\)$/.exec(text)?.[1];
  assert.ok(inner, `couleur non reconnue : ${text}`);
  const at = [...inner].reduce((s, c, i) => ({ depth: s.depth + (c === "(") - (c === ")"), cut: s.cut ?? (c === "," && !s.depth ? i : null) }), { depth: 0, cut: null }).cut;
  const [, first, share] = /^(.*)\s+([\d.]+)%$/.exec(inner.slice(0, at).trim());
  const a = color(vars, first), b = color(vars, inner.slice(at + 1).trim());
  return a.map((v, i) => (v * share + b[i] * (100 - share)) / 100);
}
const light = (c) => c.map((v) => v / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
  .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
const contrast = (a, b) => { const [x, y] = [light(a), light(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };

test("chaque thème proposé a sa palette, et chaque palette est proposée", () => {
  const styled = [...new Set(themeRules.map((r) => /^\[data-theme="([\w-]+)"\]$/.exec(r.selector)?.[1]).filter(Boolean))];
  assert.deepEqual(styled.sort(), ids.filter((id) => id !== "nuit").sort());
});

for (const id of ids) {
  test(`${id} : textes, accents et états lisibles`, () => {
    const vars = tokensOf(id), low = [];
    const check = (front, back, min) => {
      const ratio = contrast(color(vars, front.startsWith("#") ? front : `var(${front})`), color(vars, `var(${back})`));
      if (ratio < min) low.push(`${front} sur ${back} : ${ratio.toFixed(2)} < ${min}`);
    };
    for (const back of ["--bg", "--surface", "--s2", "--s3"]) {
      check("--text", back, 7);
      check("--muted", back, 4.5);
      check("--faint", back, back === "--s3" ? 3 : 4.5);
    }
    check("--bg", "--accent", 4.5);
    check("#ffffff", "--accent-600", 4.5);
    check("#ffffff", "--accent-600-hover", id === "nuit" ? 3 : 4.5);     // Nuit : couleurs d'origine, gardées
    for (const a of ["--accent", "--accent2"]) {
      check(a, "--surface", 4.5);
      check(`${a}-400`, "--surface", 4.5);
      for (const n of ["200", "300"]) check(`${a}-${n}`, `${a}-900`, 4.5);
    }
    for (const s of ["--ok", "--warn", "--err"]) { check(s, "--surface", 4.5); check(s, `${s}-900`, 4.5); }
    check("--err-200", "--err-900", 4.5);
    check("--edit", "--edit-900", 4.5);
    for (let n = 1; n <= 6; n++) check(`--ansi-${n}`, "--bg", 4.5);
    assert.deepEqual(low, []);
  });
}

test("les vues prennent toutes leurs couleurs dans les jetons", () => {
  // Blanc sur --accent-600 (toujours foncé ; texte, filet, bouton d'interrupteur) et bleu du logo Windows : les mêmes dans tous les thèmes
  const allowed = [/(color|background): #fff\b/, /1px solid rgba\(255, 255, 255, \.18\)/, /#3a96dd/];
  const files = ["base.css", "components.css", "aicons.css", ...readdirSync(new URL("../assets/css/views/", import.meta.url)).map((f) => `views/${f}`)];
  const found = files.flatMap((f) => css(f).split(/[;{}]/).map((d) => d.trim())
    .filter((d) => /:.*(#[0-9a-f]{3,8}\b|\b(rgb|hsl)a?\()/i.test(d) && !allowed.some((a) => a.test(d))).map((d) => `${f} : ${d}`));
  assert.deepEqual(found, []);
});
