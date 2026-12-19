// art-set.js — « Images du jeu… » : affiche, bannière, fond, logo et icône (GET/PUT /api/image/artset).
// L'affiche choisie remplace celle des tuiles ; les cinq partent avec le jeu quand il est ajouté à Steam.
// Rien n'est écrit dans l'image .wsquashfs : l'icône intégrée se change dans art-choice.js.

import { api } from "./api.js";
import { dialogHead, gallery, nameSearch, newDialog } from "./art-choice.js";
import { el, state, toast } from "./core.js";
import { notice } from "./detail/autorun.js";
import { renderLibrary } from "./library.js";

export const KINDS = [["cover", "Affiche"], ["banner", "Bannière"], ["hero", "Fond"], ["logo", "Logo"], ["icon", "Icône"]];
const HINTS = {
  cover: "Tuiles de la bibliothèque du manager, et bibliothèque de Steam.",
  banner: "Steam : dernier jeu lancé, en grand.",
  hero: "Steam : haut de la page du jeu.",
  logo: "Steam : titre posé sur le fond.",
  icon: "Steam : listes et barre des tâches. L'icône intégrée à l'image ne change pas.",
};

export function openArtset(item, kind = "cover") {
  const picks = {};                            // choix non enregistrés : { type: clé, ou null (automatique) }
  let chosen = {}, seq = 0;
  const dlg = newDialog("art-dlg art-set");
  const url = (params, path = "") => `/api/image/artset${path}?${new URLSearchParams({ id: item.id, ...params })}`;
  const tabs = new Map(KINDS.map(([k, label]) => {
    const b = el("button", { type: "button", role: "tab", className: "art-tab" }, el("span", { textContent: label }));
    b.onclick = () => { if (k !== kind) { kind = k; load(); } };
    return [k, b];
  }));
  const msg = el("div", { className: "art-msg" });
  const nameBox = el("div", { className: "art-name-box", hidden: true });
  const other = el("details", { className: "art-other", hidden: true }, el("summary", { textContent: "Ce n'est pas le bon jeu ?" }), nameBox);
  const box = el("div", { className: "art-galbox" });
  const hint = el("p", { className: "muted art-hint" });
  const auto = el("button", { type: "button", className: "btn secondary", textContent: "Choix automatique" });
  const cancel = el("button", { type: "button", className: "btn secondary", textContent: "Annuler" });
  const save = el("button", { type: "button", className: "btn primary", textContent: "Enregistrer", disabled: true });
  cancel.onclick = () => dlg.close();

  const current = (k) => k in picks ? picks[k] : chosen[k] ?? null;
  const changes = () => Object.fromEntries(Object.entries(picks).filter(([k, key]) => key !== (chosen[k] ?? null)));
  let paintTiles = () => {};
  const refresh = () => {
    for (const [k, b] of tabs) {
      b.setAttribute("aria-selected", String(k === kind));
      b.classList.toggle("on", k === kind);
      b.classList.toggle("picked", current(k) !== null);
      b.title = current(k) === null ? "Choix automatique" : "Choisie par toi";
    }
    hint.textContent = HINTS[kind];
    auto.disabled = current(kind) === null;
    save.disabled = !Object.keys(changes()).length;
    paintTiles();
  };
  auto.onclick = () => { picks[kind] = null; refresh(); };

  async function load(extra = {}, searched = false) {
    const mine = ++seq, asked = kind;
    paintTiles = () => {};
    refresh();
    msg.replaceChildren();
    nameBox.toggleAttribute("inert", true);
    box.replaceChildren(el("div", { className: "notice info" }, el("span", { className: "spinner" }), el("span", { textContent: "Recherche des images…" })));
    let d;
    try {
      d = await api(url({ kind: asked, ...extra }), { timeout: 90000 });
    } catch (error) {
      if (mine === seq) { nameBox.toggleAttribute("inert", false); box.replaceChildren(notice("err", error.message)); }
      return;
    }
    if (mine !== seq) return;
    nameBox.toggleAttribute("inert", false);
    if ("q" in extra) for (const k of Object.keys(picks)) delete picks[k];   // images d'un autre jeu
    chosen = d.chosen;
    for (const [source, error] of [["SteamGridDB", d.sgdb_error], ["Steam", d.steam_error]]) {
      if (error) msg.append(notice("err", error.startsWith(source) ? error : `${source} : ${error}`));
    }
    if (!d.sgdb_configured) msg.append(notice("info", "Sans clé SteamGridDB (Réglages › Illustrations), seules les images de Steam sont proposées."));
    nameSearch(nameBox, d, load, { searched, dossier: item.kind === "folder" });
    other.hidden = !d.sgdb_configured;
    if (d.sgdb_configured && !d.game && !d.sgdb_error) other.open = true;
    // Choix en cours absent de la liste (recherche sous un autre nom depuis) : montré en premier
    const now = chosen[kind];
    const list = now && !d.candidates.some((c) => c.key === now) ? [{ key: now, source: "chosen" }, ...d.candidates] : d.candidates;
    if (!list.length) { box.replaceChildren(notice("info", "Aucune image de ce type pour ce jeu. Essaie un autre nom.")); refresh(); return; }
    const candidates = list.map((c) => ({ ...c, thumb: url({ kind, key: c.key, size: "thumb" }, "/candidate"), full: url({ kind, key: c.key, size: "full" }, "/candidate") }));
    const g = gallery({ candidates, preferred: d.auto }, null, (key) => { picks[kind] = key; refresh(); });
    g.node.dataset.kind = kind;
    box.replaceChildren(g.node);
    paintTiles = () => g.paint(current(kind) ?? d.auto);
    refresh();
  }

  save.onclick = async () => {
    save.disabled = true;
    try {
      const r = await api(url({}), { method: "PUT", body: { choices: changes() }, timeout: 180000 });
      const now = state.byId.get(item.id);
      if (now && now.art !== r.art) { now.art = r.art; renderLibrary(); }
      toast("Images enregistrées");
      dlg.close();
    } catch (error) {
      msg.replaceChildren(notice("err", error.message));
      save.disabled = false;
    }
  };

  dlg.append(dialogHead(`Images de ${item.name}`, dlg), el("div", { className: "art-tabs", role: "tablist" }, ...tabs.values()),
    hint, msg, box, other, el("div", { className: "dlg-foot" }, auto, el("span", { className: "spacer" }), cancel, save));
  dlg.showModal();
  load();
  return dlg;
}
