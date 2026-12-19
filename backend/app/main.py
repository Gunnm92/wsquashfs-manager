"""wsquashfs-manager — application FastAPI (SPEC § 5).


Ce module ne garde que : création de l'application, démarrage et arrêt (lifespan),
middlewares (mode autonome, mot de passe) et montage des routeurs de `app/routes/`.
L'ordre d'inclusion des routeurs suit celui des routes d'origine."""

from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import __version__, auth, background, deps, machines, task_submit
from .body_limit import BodyLimit
from .config import Settings
from .routes import (
    artset,
    assets,
    clients,
    folders,
    game_host,
    game_info,
    images,
    install,
    library,
    mass,
    saves,
    steam,
    tasks,
)
from .routes import config as config_routes
from .routes import (
    settings as settings_routes,
)
from .services import archive_watch
from .services.tasks import QueueLocked

logger = logging.getLogger("wsquashfs-manager")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        deps.queue.lock()
    except QueueLocked as exc:
        raise SystemExit(f"wsquashfs-manager déjà lancé : {exc}") from exc
    deps.queue.load()
    deps.queue.start()
    purge = threading.Thread(target=background.purge_loop, name="purge-old", daemon=True)
    purge.start()
    with machines.machine_lock:
        machines.sync_machine_listener()
    auto_push = threading.Thread(target=background.auto_push_loop, name="synchro-auto-boucle", daemon=True)
    auto_push.start()
    archive_watch.start(lambda: deps.settings, background.submit_archive)
    yield
    archive_watch.stop()
    background.background_stop.set()
    with machines.machine_lock:
        if machines.machine_server is not None:
            machines.machine_server.should_exit = True
    auto_push.join(timeout=10)
    purge.join(timeout=10)
    deps.queue.stop()


app = FastAPI(title="wsquashfs-manager", version=__version__, lifespan=lifespan)


SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


# Jamais affichée dans un cadre d'une autre page : sinon un site piégé pourrait faire cliquer, à
# l'insu de l'utilisateur, sur « Revenir à l'ancienne » ou « Reconstruire » (le jeton de connexion
# est gardé dans le navigateur, l'interface encadrée serait donc connectée).
FRAME_HEADERS = {"X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'"}


@app.middleware("http")
async def no_framing(request: Request, call_next):
    response = await call_next(request)
    for name, value in FRAME_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


@app.middleware("http")
async def autonome_guard(request: Request, call_next):
    if deps.settings.mode == "autonome" and auth.needs_connection(request.url.path):
        return JSONResponse({"detail": task_submit.MODE_AUTONOME_DETAIL}, status_code=409)
    return await call_next(request)


@app.middleware("http")
async def simple_auth(request: Request, call_next):
    if not deps.settings.password:
        # Sans mot de passe, une page d'un autre site peut envoyer une requête « simple »
        # (POST sans corps JSON, DELETE…) au manager. Un en-tête personnalisé ne part jamais
        # d'une autre origine sans requête préalable (CORS), que le manager n'accepte pas :
        # l'exiger sur les écritures suffit. L'interface l'envoie toujours (vide ici).
        if request.method not in SAFE_METHODS and "x-wsfs-token" not in request.headers:
            return JSONResponse({"detail": "en-tête X-Wsfs-Token requis (requête d'un autre site ?)"},
                                status_code=403)
        return await call_next(request)
    # Fichiers de l'interface (styles, script, aide, polices) : rien de privé
    if request.url.path in ("/", "/login", "/healthz", "/custom.css") or request.url.path.startswith("/assets/"):
        return await call_next(request)
    # Starlette décode les en-têtes en latin-1 : on retrouve les octets reçus.
    # Une HTTPException levée dans un middleware donnerait une erreur 500.
    token = request.headers.get("x-wsfs-token", "").encode("latin-1")
    if not auth.same(token, auth.token(deps.settings)):
        return JSONResponse({"detail": "mot de passe invalide"}, status_code=401)
    return await call_next(request)


# Aucune route de l'interface ne reçoit de gros fichier (réglages, autorun, listes d'identifiants) ;
# /login est lu avant tout contrôle. Ajouté en dernier : s'applique avant les autres.
app.add_middleware(BodyLimit, default=4 << 20, limits={("POST", "/login"): 64 << 10})


# Routeurs : l'ordre d'inclusion suit celui des routes d'origine
app.include_router(settings_routes.router)
app.include_router(game_host.router)
app.include_router(library.router)
app.include_router(images.router)
app.include_router(game_info.router)
app.include_router(artset.router)
app.include_router(mass.router)
app.include_router(folders.router)
app.include_router(tasks.router)
app.include_router(saves.router)
app.include_router(clients.router)
app.include_router(install.router)
app.include_router(steam.router)
app.include_router(assets.router)
app.include_router(config_routes.router)


def check_access(settings: Settings) -> None:
    """Écoute réseau sans mot de passe : refusée, sauf renoncement explicite
    (WSQUASHFS_MGR_ALLOW_NO_PASSWORD=1, réseau de confiance)."""
    local = settings.host in ("127.0.0.1", "localhost", "::1")
    if local or settings.password:
        return
    if not settings.allow_no_password:
        raise SystemExit("Écoute réseau sans mot de passe refusée : poser "
                         "WSQUASHFS_MGR_PASSWORD (l'application réécrit les images), "
                         "ou WSQUASHFS_MGR_ALLOW_NO_PASSWORD=1 sur un réseau de confiance.")
    logger.warning("écoute sur %s sans mot de passe : tout le réseau peut modifier les images",
                   settings.host)


def run() -> None:
    # Journaux de l'application (purge des .old, synchro, tâches…) : sans handler, seuls les
    # avertissements sortaient. Les journaux d'uvicorn ont leurs propres handlers.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s: %(message)s")
    check_access(deps.settings)
    # Derrière un proxy déclaré, request.client est l'adresse du navigateur (X-Forwarded-For) : la limite
    # d'essais de /login ne bloque plus tout le monde à la fois. Sinon l'en-tête n'est pas cru.
    uvicorn.run(app, host=deps.settings.host, port=deps.settings.port,
                forwarded_allow_ips=deps.settings.trusted_proxies or None)
