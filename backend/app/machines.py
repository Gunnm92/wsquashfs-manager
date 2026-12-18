"""API des clients (`machine_app`, application séparée sur le port des clients, sans

interface ni documentation) et démarrage/arrêt de son écoute HTTPS selon le mode."""

from __future__ import annotations

import logging
import threading

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import __version__, deps
from .body_limit import BodyLimit
from .config import Settings
from .services import clients as clients_svc
from .services import machine_api
from .services.errors import ManagerError

logger = logging.getLogger("wsquashfs-manager")


def _serve_machines(server: uvicorn.Server) -> None:
    try:
        server.run()
    except (SystemExit, OSError) as exc:        # port occupé, par exemple : l'interface reste
        logger.error("clients : écoute impossible (%s)", exc)


def start_machine_server(settings: Settings) -> uvicorn.Server | None:
    """Écoute HTTPS des clients (machine_port, certificat du manager) dans un thread démoniaque ;
    seulement l'API des clients (machine_app), jamais l'interface. None si désactivée."""
    if settings.machine_port <= 0:
        return None
    try:
        cert, key = clients_svc.machine_tls(settings)
    except ManagerError as exc:
        logger.error("clients : %s", exc)
        return None
    # log_config et log_level à None : uvicorn configure la journalisation pour tout le processus ;
    # « warning » ou access_log=False ici couperaient aussi les journaux de l'interface
    config = uvicorn.Config(machine_app, host=settings.machine_host, port=settings.machine_port,
                            ssl_certfile=str(cert), ssl_keyfile=str(key), log_config=None,
                            log_level=None)
    server = uvicorn.Server(config)
    threading.Thread(target=_serve_machines, args=(server,), name="machines", daemon=True).start()
    logger.info("clients : écoute HTTPS sur le port %s", settings.machine_port)
    return server


# Écoute HTTPS des clients : seulement en mode connecté ; suit le passage d'un mode à l'autre
machine_server: uvicorn.Server | None = None


machine_lock = threading.Lock()


def sync_machine_listener() -> None:
    """Démarre l'écoute des clients si le mode est connecté, l'arrête sinon. Appelé sous
    machine_lock, au démarrage et à chaque changement de mode."""
    global machine_server
    if deps.settings.mode == "connecte":
        if machine_server is None:
            machine_server = start_machine_server(deps.settings)
    elif machine_server is not None:
        machine_server.should_exit = True
        machine_server = None


# API des clients (synchro automatique) : application distincte, sur machine_port seulement,
# sans l'interface, sans documentation, avec son propre contrôle (jeton par machine)
machine_app = FastAPI(title="wsquashfs-manager (clients)", version=__version__,
                      docs_url=None, redoc_url=None, openapi_url=None)


# Corps JSON courts ; l'envoi d'archive contrôle lui-même sa taille (MAX_ARCHIVE), après le jeton
machine_app.add_middleware(BodyLimit, default=64 << 10, limits={("PUT", "/v1/saves/tar"): None})


machine_app.include_router(machine_api.build_router(lambda: deps.settings))


@machine_app.exception_handler(RequestValidationError)
def _unreadable_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Corps invalide : 400 {"detail": "requête illisible"}, comme l'agent du lanceur (pas la liste
    d'erreurs de validation de FastAPI), pour que le client Go lise le même format partout."""
    return JSONResponse(status_code=400, content={"detail": "requête illisible"})
