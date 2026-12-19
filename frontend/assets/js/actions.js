// actions.js — Vérification, essai et sauvegardes de la fiche, info-bulle.

import { openCover, openCoverLot } from "./art-choice.js";
import { openArtset } from "./art-set.js";
import { openImageDelete } from "./image-delete.js";
import { openImageRename } from "./image-rename.js";
import { openInstall } from "./install-dialog.js";
import { isWsq, selectedIds } from "./install.js";
import { openSteam } from "./steam-dialog.js";
import { api } from "./api.js";
import { $, KEEP_NOTE, el, helpLink, icon, setUnavailable, size, state, storage, toast, withBusy } from "./core.js";
import { notice } from "./detail/autorun.js";
import { TRIAL_DURS, isDossier, oldAction, paintTrial, setAutorunEdit, showTab, syncLine, trialPrefs } from "./detail/detail.js";
import { loadLibrary } from "./library.js";
import { openMenuNode } from "./menu.js";
import { connected, hostName, hostOn, stripAnsi } from "./mode.js";
import { SYNC_TEXT, busy as savesBusy, saveGameOf, saveRowsOf, syncOfItem } from "./saves.js";
import { menuItem } from "./saves-machines.js";
import { openSavesFor, syncGames, syncMoves } from "./saves-ops.js";
import { coverOf, coversWritten, deleteFolders, folderOf, openPack, toPack } from "./pack.js";
import { queued } from "./tasks.js";
import { whenButton, whenOf } from "./when.js";

export function reportSkipped(skipped) {
  if (skipped.length) alert(skipped.map((s) => `${s.id} : ${s.reason}`).join("\n"));
}

async function verify(ids) {
  const data = await api("/api/mass/verify", { method: "POST", body: { ids } });
  reportSkipped(data.skipped);
  queued("Vérification ajoutée à la file");
}

async function resetSaves(ids) {
  const names = ids.filter((id) => state.byId.get(id)?.saves_present);
  if (!names.length) { alert("Aucune image sélectionnée n'a de sauvegardes."); return; }
  if (!confirm(`Réinitialiser les sauvegardes de ${names.length} jeu(x) ? Elles sont renommées en <jeu>.avant-<date>, pas supprimées.`)) return;
  const data = await api("/api/mass/saves/reset", { method: "POST", body: { ids: names } });
  reportSkipped(data.skipped);
  toast("Sauvegardes mises de côté", "save");
  await loadLibrary();
}

async function runTrial(duration) {
  if (!confirm(`Lancer « ${state.current.name} » sur ${hostName()} pendant ${duration} s ? Le jeu s'affiche sur l'écran de la session : ne rien lancer pendant ce temps. Il est ensuite arrêté.`)) return;
  try {
    await api(`/api/image/trial?id=${encodeURIComponent(state.current.id)}`, { method: "POST", body: { duration, when: "now" } });
    queued("Lancement d'essai ajouté à la file");
  } catch (error) { alert(error.message); }
}

// Action sur un jeu de la fiche (save, sync) : résultat par jeu dans un toast.
async function gameSaveAction(button, body, label, doneText) {
  button.disabled = true;
  try {
    const r = await withBusy(button, () => api("/api/game_host/maintenance", { method: "POST", timeout: 900000, body }));
    // Lignes de résultat par jeu : « ␣␣✓ Jeu  message » (– ignoré, ✗ échec, → état).
    const plain = stripAnsi(r.output || "");
    const out = plain.split("\n").filter((l) => /^  [✓–✗→] /.test(l)).map((l) => l.trim()).join("\n");
    if (r.code !== 0) alert(`${label} : ${plain.trim() || `code ${r.code}`}`);
    else toast(out || doneText, "save");
  } catch (error) { alert(error.message); } finally { button.disabled = false; }
}

// Copie des sauvegardes du client d'essai (menu « … » de la fiche)
function copySaves() {
  gameSaveAction($("d-more"), { action: "save", id: state.current.id }, "Copie des sauvegardes", "Sauvegardes copiées");
}

// Onglet Sauveg. de la fiche : tailles, état de synchro (client choisi en haut, ou tous), où sont les copies,
// l'action proposée (Envoyer au manager, Récupérer, Départager…) et Synchroniser ; le reste est dans Sauvegardes.
export function paintSaves() {
  const i = state.current;
  if (!i) return;
  const r = syncOfItem(i), g = r?.g;
  $("s-size").textContent = i.saves_present ? size(i.saves_size) : g?.reserve ? size(g.reserve.size) : "Aucune";
  $("s-size").title = i.saves_present ? "Sauvegardes seules : le périmètre synchronisé" : g?.reserve ? "Copie du manager (aucune sur ce manager-ci)" : "";
  $("s-sync").textContent = g ? syncLine(g) : connected() ? "Pas encore de copie sur un client" : "";
  $("s-sizes").textContent = i.saves_present ? `Prefix du jeu : ${size(i.prefix_size)} · ${i.kind === "folder" ? "dossier" : "image"} : ${size(i.size)}` : "";
  $("s-sizes").hidden = !i.saves_present;
  const st = $("s-state");
  st.className = r ? r.sync.kind : "";
  st.replaceChildren(...(r ? [el("span", { textContent: SYNC_TEXT[r.sync.kind] })] : []));
  st.title = r ? r.sync.title : "";
  const act = $("s-act");
  act.hidden = !r?.sync.button;
  if (r?.sync.button) {
    act.replaceChildren(icon(r.sync.kind === "conflict" ? "alert" : "sync", "sm"), r.sync.button);
    act.onclick = () => r.sync.act();
    setUnavailable(act, savesBusy() ? "Une opération sur les sauvegardes est déjà en cours" : "");
  }
  paintSyncButtons();
  $("s-where-box").hidden = !connected() || !g;
  $("s-where").replaceChildren(...(g ? saveRowsOf(g) : []));
  setUnavailable($("s-reset"), i.saves_present ? "" : NO_SAVES);
}

// Synchroniser (actions de la fiche et onglet Sauvegardes) : grisé avec sa raison quand il n'y a rien à faire
export function paintSyncButtons() {
  const i = state.current;
  if (!i) return;
  const g = syncOfItem(i)?.g;
  const reason = !g ? "Aucune sauvegarde partagée pour ce jeu" : savesBusy() ? "Une opération sur les sauvegardes est déjà en cours"
    : syncMoves([g]).length ? "" : "Déjà à jour : les clients joignables ont la version la plus avancée";
  for (const id of ["s-sync-btn", "d-sync"]) setUnavailable($(id), reason);
}

const NO_SAVES = "Aucune sauvegarde pour ce jeu";
const NO_OLD = "Aucune ancienne version (.old) pour ce jeu";
const NO_UNDO = "Rien à annuler : pas de retouche en place récente (7 jours), ou image modifiée depuis";
// Raison d'une action qui a besoin du client d'essai (vide : il est choisi)
const trialReason = () => hostOn() ? "" : "Aucun client d'essai : choisir un client (menu d'un client, « Utiliser pour les essais »)";

async function applyRelink(id, sug, button) {
  if (!confirm(`Modifier « ${state.current.name} » : réécrire ${sug.rewritten} lien(s) en relatif. ${KEEP_NOTE}`)) return;
  button.disabled = true;
  try {
    await api(`/api/image/relink?id=${encodeURIComponent(id)}`, { method: "POST", body: { when: whenOf() } });
    button.replaceChildren(icon("check", "sm"), "Envoyé dans la file");
    queued();
  } catch (error) {
    button.disabled = false;
    alert(error.message);
  }
}

async function applyRunner(id, sug, button) {
  const what = sug.action === "join"
    ? `copier ${sug.runner} (${size(sug.size)}) dans runners/${sug.dest}/ et poser ${sug.key}=${sug.dest}`
    : `copier ${sug.sub} de ${sug.runner} (${size(sug.size)}) dans runners/${sug.dest}/`;
  if (!confirm(`Reconstruire « ${state.current.name} » : ${what}, ${sug.rewritten} lien(s) réécrit(s). L'original est gardé en .old.`)) return;
  button.disabled = true;
  try {
    await api(`/api/image/runner?id=${encodeURIComponent(id)}`, { method: "POST", body: {
      source: sug.source, sub: sug.sub, dest: sug.dest, set_key: sug.set_key, when: whenOf() } });
    button.replaceChildren(icon("check", "sm"), "Envoyé dans la file");
    queued();
  } catch (error) {
    button.disabled = false;
    alert(error.message);
  }
}

export function init() {
  // Essai, vérification, « … » et illustration : deux actions visibles, le reste dans les menus
  $("d-trial").onclick = () => withBusy($("d-trial"), () => runTrial(trialPrefs.seconds));
  $("d-trial-pick").onclick = () => openMenuNode($("d-trial-wrap"), [
    el("div", { className: "dd-sub", textContent: "Durée de l'essai" }),
    ...TRIAL_DURS.map(([s, label]) => menuItem(label, "flask", () => {
      trialPrefs.seconds = s; storage.set("wsfs-trial-duration", String(s)); paintTrial();
    }, { checked: s === trialPrefs.seconds })),
  ]);
  $("d-verify").onclick = () => withBusy($("d-verify"), () => verify([state.current.id]).catch((error) => alert(error.message)));
  $("d-cover-menu").onclick = () => openMenuNode($("d-cover-menu").parentElement, [
    menuItem("Images du jeu…", "image", () => openArtset(state.current)),
    menuItem(`Icône intégrée ${isDossier() ? "au dossier" : "à l'image"}…`, "file", () => (isDossier() ? coverOf : openCover)(state.current)),
  ], $("d-cover-menu"));
  $("d-more").onclick = () => {
    const i = state.current;
    // Un dossier de jeu n'a ni nouvelle version, ni ancienne version (.old). L'illustration se change par le badge
    // de la jaquette, pas ici. Installer : une image .wsquashfs, en mode connecté (clients associés)
    const imageOnly = isDossier(i) ? [] : [
      ...(connected() && isWsq(i) ? [menuItem("Installer sur…", "install", () => openInstall([i]))] : []),
      menuItem("Nouvelle version…", "upload", () => showTab("version")),
      setUnavailable(menuItem("Supprimer l'ancienne version", "archive-x", () => oldAction("validate", `Supprimer définitivement l'ancienne version de « ${i.name} » (.old) ?`)), i.has_old ? "" : NO_OLD),
      setUnavailable(menuItem("Restaurer l'ancienne version", "undo", () => oldAction("restore", "Remettre l'ancienne version à la place de l'image actuelle (.old) ? La reconstruction sera perdue.")), i.has_old ? "" : NO_OLD),
      setUnavailable(menuItem("Annuler la dernière modification", "history", () => oldAction("undo", `Annuler la dernière modification de « ${i.name} » ? L'image redevient telle qu'elle était juste avant ; la modification est perdue.`)), i.can_undo ? "" : NO_UNDO),
      ...(connected() && isWsq(i) ? [menuItem("Supprimer l'image…", "trash", () => openImageDelete([i]), { danger: true })] : []),
    ];
    // Dossier de jeu : compression en image .wsquashfs, puis suppression du dossier (image vérifiée avant)
    const f = isDossier(i) ? folderOf(i.id) : null;
    const folderOnly = f ? [
      setUnavailable(menuItem("Compresser en image…", "package", () => openPack([f])),
        toPack(f) ? "" : f.task ? "Compression déjà en file" : "L'image .wsquashfs de ce dossier existe déjà"),
      setUnavailable(menuItem("Supprimer le dossier (déjà compressé)", "trash", () => deleteFolders([f]), { danger: true }),
        f.image_exists ? "" : "Pas encore d'image .wsquashfs pour ce dossier"),
    ] : [];
    openMenuNode($("d-more").parentElement, [
      menuItem("Modifier l'autorun", "pen", () => { showTab("autorun"); if (state.tab === "autorun") setAutorunEdit(true); }),
      menuItem("Renommer…", "pen", () => openImageRename(i)),
      ...(connected() ? [menuItem("Ajouter à Steam…", "gamepad", () => openSteam([i]))] : []),
      ...imageOnly,
      ...folderOnly,
      ...(connected() ? [setUnavailable(menuItem("Copier les sauvegardes", "save", () => copySaves()), trialReason() || (i.saves_present ? "" : NO_SAVES))] : []),
      setUnavailable(menuItem("Réinitialiser les sauvegardes", "trash", () => resetSaves([i.id]).catch((error) => alert(error.message)), { danger: true }), i.saves_present ? "" : NO_SAVES),
    ], $("d-more"));
  };
  $("s-open").onclick = () => openSavesFor(state.current.name);    // nom de l'image, jamais la clé
  $("s-sync-btn").onclick = () => { const g = saveGameOf(state.current); if (g) syncGames([g]); };
  $("d-sync").onclick = () => { const g = saveGameOf(state.current); if (g) syncGames([g]); };
  $("s-reset").onclick = () => resetSaves([state.current.id]).catch((error) => alert(error.message));
  $("btn-verify").onclick = () => withBusy($("btn-verify"), () => verify(selectedIds()).catch((error) => alert(error.message)));
  // Illustrations de la sélection : un aperçu par image, validé ensemble (ajout ou remplacement)
  $("btn-cover").onclick = () => openCoverLot(selectedIds(), { onApplied: coversWritten });
  $("btn-cover-replace").onclick = () => openCoverLot(selectedIds(), { onApplied: coversWritten });
  $("btn-saves-reset").onclick = () => resetSaves(selectedIds()).catch((error) => alert(error.message));
  // Info-bulle : délégation sur tout élément [data-tip], positionnée sous lui
  {
    const tip = $("tip");
    const show = (target) => {
      tip.replaceChildren(el("strong", { textContent: target.dataset.tipTitle || "" }),
        ...target.dataset.tip.split("\n").filter(Boolean).map((line) => el("span", { className: /^[A-Z_]+=/.test(line) ? "code" : "", textContent: line })));
      tip.hidden = false;
      const r = target.getBoundingClientRect(), t = tip.getBoundingClientRect();
      const left = Math.min(Math.max(8, r.left), innerWidth - t.width - 8);
      const below = r.bottom + 6 + t.height < innerHeight;
      tip.style.left = `${left}px`;
      tip.style.top = `${below ? r.bottom + 6 : r.top - t.height - 6}px`;
    };
    const hide = () => { tip.hidden = true; };
    for (const type of ["mouseover", "focusin"]) document.addEventListener(type, (event) => {
      const target = event.target.closest?.("[data-tip]");
      target ? show(target) : hide();
    });
    for (const type of ["mouseout", "focusout"]) document.addEventListener(type, (event) => {
      if (event.target.closest?.("[data-tip]") && !event.relatedTarget?.closest?.("[data-tip]")) hide();
    });
    addEventListener("scroll", hide, true);
    document.addEventListener("keydown", (event) => { if (event.key === "Escape") hide(); });
  }
  // Liens du runner : constat et réparation proposée (runner du client d'essai joint ou complété)
  $("d-links").onclick = async () => {
    const id = state.current.id, box = $("d-links-result");
    box.className = "msg";
    box.replaceChildren(el("span", { className: "row" }, el("span", { className: "spinner" }), `analyse de l'image${hostOn() ? ` et des runners de ${hostName()}` : ""}…`));
    $("d-links").disabled = true;
    try {
      const r = await api(`/api/image/links?id=${encodeURIComponent(id)}`);
      if (state.current?.id !== id) return;
      if (!r.issues.length) {
        box.replaceChildren(notice("ok", "Aucun lien vers un runner hors de l'image ou absent : image autonome.", "check"));
        return;
      }
      box.replaceChildren(
        el("ul", { className: "issues" }, ...r.issues.map((i) => el("li", { className: i.level }, i.message, " ", helpLink("h-runner")))),
        ...r.suggestions.map((sug) => {
          const label = { join: "Joindre le runner", complete: "Compléter le runner", relink: "Réécrire les liens" }[sug.action];
          const apply = el("button", {}, icon("clip", "sm"), label);
          apply.onclick = () => (sug.action === "relink" ? applyRelink : applyRunner)(id, sug, apply);
          return el("div", { className: "suggestion" },
            el("strong", { textContent: sug.title }),
            el("p", { textContent: `${sug.detail}. ${sug.rewritten ? `${sug.rewritten} lien(s) réécrit(s) en relatif, ` : ""}${sug.repaired} réparé(s), ${sug.remaining} restant(s) ; ${size(sug.size)} ajoutés à l'image (avant compression).` }),
            ...(sug.warnings || []).map((w) => notice("", w, "alert")),
            el("div", { className: "split", style: "margin-top:8px" }, apply, whenButton()));
        }),
        ...(r.suggestions.length ? [] : [r.steambox_error
          ? (!connected() ? notice("info", "Mode autonome : la réparation par runner du client d'essai est désactivée (Réglages › Mode).")
            : hostOn() ? notice("err", `Réparation impossible, ${hostName()} injoignable : ${r.steambox_error}`)
            : notice("", "Réparation automatique indisponible : elle reprend un runner installé sur le client d'essai (menu d'un client, « Utiliser pour les essais »). Sinon, joindre le runner à la main (voir l'aide).", "info"))
          : el("p", { className: "muted", textContent: `Aucun runner de ${hostName()} ne contient les fichiers visés : joindre le runner à la main (voir l'aide).` })]));
    } catch (error) {
      box.replaceChildren(notice("err", error.message));
    } finally {
      $("d-links").disabled = false;
    }
  };
}
