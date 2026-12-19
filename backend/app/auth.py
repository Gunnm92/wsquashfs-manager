"""Authentification par jeton (mot de passe jamais renvoyé à chaque requête) et règle du
mode autonome : quelles routes touchent un client (409 en mode autonome)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
from pathlib import Path

from .config import Settings
from .services.durable import write_atomic

log = logging.getLogger("wsquashfs-manager")

SECRET_FILE = "session.key"         # dans state_dir, lisible du seul service
_secrets: dict[Path, bytes] = {}
_secret_lock = threading.Lock()


def _session_secret(settings: Settings) -> bytes:
    """Secret aléatoire de cette installation, tiré une fois puis relu au démarrage : sans lui, le jeton
    ne se calcule pas à partir d'un mot de passe deviné. Seul, il ne donne accès à rien."""
    path = settings.state_dir / SECRET_FILE
    with _secret_lock:
        if path not in _secrets:
            try:
                value = path.read_bytes()
            except OSError:
                value = b""
            if len(value) < 32:
                value = secrets.token_bytes(32)
                try:
                    write_atomic(path, value, mode=0o600)
                except OSError as exc:      # connexions valables jusqu'au prochain redémarrage seulement
                    log.warning("secret de connexion non enregistré (%s) : reconnexion à chaque redémarrage", exc)
            _secrets[path] = value
        return _secrets[path]


def token(settings: Settings) -> str:
    """Jeton de connexion, dérivé du mot de passe et du secret de l'installation : le mot de passe ne
    circule qu'à la connexion, et seul /login (essais limités) permet de le vérifier. Changer le mot
    de passe, ou effacer SECRET_FILE, déconnecte tout le monde."""
    return hmac.new(_session_secret(settings), b"wsquashfs-manager\0" + settings.password.encode(),
                    hashlib.sha256).hexdigest()


def same(a: str | bytes, b: str) -> bool:
    """Comparaison à temps constant (compare_digest refuse les str non ASCII)."""
    return hmac.compare_digest(a if isinstance(a, bytes) else a.encode(), b.encode())


# Routes du mode connecté (sauvegardes, installation, essais, lanceur et réglages des clients) :
# 409 en mode autonome. Les vignettes des sauvegardes restent servies.
CONNECTED_PREFIXES = ("/api/saves/", "/api/install", "/api/uninstall", "/api/game_host/", "/api/launcher/",
                      "/api/clients/", "/api/steam",
                      # page Configuration : réglages communs des machines et des plateformes
                      "/api/config/machines", "/api/config/folders", "/api/config/game_host")


CONNECTED_EXACT = ("/api/image/trial", "/api/image/runner", "/api/config/keys")


CONNECTED_FREE = ("/api/saves/art",)


def needs_connection(path: str) -> bool:
    if path in CONNECTED_FREE:
        return False
    return path in CONNECTED_EXACT or path.startswith(CONNECTED_PREFIXES)
