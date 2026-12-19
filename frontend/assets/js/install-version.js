// install-version.js — Le jeu d'un client est-il celui du manager ? GAME_VERSION d'abord, sinon taille de l'image.

const bare = (v) => String(v || "").trim().replace(/^v\s*(?=\d)/i, "").toLowerCase();
const shown = (v) => String(v || "").trim().replace(/^v\s*(?=\d)/i, "");
const NUMERIC = /^\d+(\.\d+)*$/;

// -1, 0 ou 1 pour deux versions faites de nombres (« 1.10 » après « 1.9 », « 1.0 » = « 1.0.0 ») ; null sinon
function compareNumbers(a, b) {
  if (!NUMERIC.test(a) || !NUMERIC.test(b)) return null;
  const [x, y] = [a, b].map((v) => v.split(".").map(BigInt));
  for (let n = 0; n < Math.max(x.length, y.length); n++) {
    const [p, q] = [x[n] ?? 0n, y[n] ?? 0n];
    if (p !== q) return p < q ? -1 : 1;
  }
  return 0;
}

// Image retouchée au manager (illustration, autorun) : le jeu peut être le même
const RETOUCHED = "L'image du manager a pu changer sans que le jeu change (illustration, autorun).";

// `i` : ligne de la bibliothèque. `copy` : le jeu sur le client, { version (undefined : pas lue), size
// (absent pour un dossier .pc), reads (l'agent sait lire les versions) }.
// → { key, label, tone: "ok" | "warn" | "muted", tip }
export function versionVerdict(i, copy) {
  const ours = bare(i.version), theirs = bare(copy.version);
  if (ours && theirs) {
    const order = ours === theirs ? 0 : compareNumbers(theirs, ours);
    const tip = `Client : ${shown(copy.version)} · manager : ${shown(i.version)}`;
    if (order === 0) return { key: "same", label: "à jour", tone: "ok", tip };
    if (order === null) return { key: "differs", label: `version différente (manager : ${shown(i.version)})`, tone: "warn", tip };
    return order < 0 ? { key: "behind", label: `pas à jour (manager : ${shown(i.version)})`, tone: "warn", tip }
      : { key: "ahead", label: `plus récente que le manager (${shown(i.version)})`, tone: "warn", tip };
  }
  const image = i.kind !== "folder" && copy.size > 0 && i.size > 0;
  if (image && copy.size === i.size) return { key: "same-size", label: "à jour", tone: "ok", tip: "Même taille d'image que sur le manager" };
  if (copy.reads && copy.version === undefined) return { key: "reading", label: "lecture de la version…", tone: "muted", tip: "Le client lit la version du jeu" };
  const why = !copy.reads ? "Lanceur du client à mettre à jour pour lire la version."
    : !ours && !theirs ? "GAME_VERSION n'est renseignée ni sur le manager ni sur le client."
    : `GAME_VERSION n'est pas renseignée ${ours ? "sur le client" : "sur le manager"}.`;
  if (image) return { key: "other-image", label: "image différente", tone: "warn", tip: `Taille différente de celle du manager. ${why} ${RETOUCHED}` };
  return { key: "unknown", label: "version inconnue", tone: "muted", tip: why };
}

// Le client n'a pas le jeu du manager : point orange sur son logo
export const isOutdated = (verdict) => verdict?.tone === "warn";
