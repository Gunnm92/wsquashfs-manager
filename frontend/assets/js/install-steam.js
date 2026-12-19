// install-steam.js — Un jeu est-il dans le Steam d'un client ? (champ `steam` de /api/install/status)

// Nom proposé pour Steam : celui du jeu, sans les parenthèses ni les crochets du fichier (comme services/steam.py)
export const steamTitle = (name) => name.replace(/\s*[([].*?[)\]]/g, "").split(/\s+/).filter(Boolean).join(" ") || name;

const WAITING = { add: "ajout à Steam", art: "images de Steam", remove: "retrait de Steam" };
const PENDING = { add: "dans Steam à sa fermeture", update: "Steam mis à jour à sa fermeture", remove: "quitte Steam à sa fermeture" };

// État du jeu `file` dans le Steam du client `m` (état de /api/install/status, ou dernier état connu hors ligne).
// key : in, pending, waiting, out, old (lanceur à mettre à jour), none (pas de Steam) ; label : texte de la fiche, « » si rien à dire
export function steamState(m, file) {
  const waiting = m.steam_waiting?.[file];
  if (waiting) return { key: "waiting", tone: "muted", label: `${WAITING[waiting]} ${m.ok ? "quand le lanceur sera à jour" : "à son retour"}` };
  if (!m.ok) return m.known?.steam?.includes(file) ? { key: "in", tone: "ok", label: "dans Steam" } : { key: "out", label: "" };
  if (!m.steam) return { key: "old", label: "" };
  if (!m.steam.present) return { key: "none", label: "" };
  const game = m.steam.games[file];
  if (!game) return { key: "out", label: "" };
  return game.pending ? { key: "pending", tone: "warn", label: PENDING[game.pending] || PENDING.update } : { key: "in", tone: "ok", label: "dans Steam" };
}

// Raison qui empêche de redémarrer Steam sur ce client ; « » : possible
export const restartReason = (m) => m.steam?.restarting ? "Redémarrage de Steam en cours" : m.steam?.playing ? "Un jeu est en cours sur ce client" : "";
