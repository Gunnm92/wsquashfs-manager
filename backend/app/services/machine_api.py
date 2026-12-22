"""API des clients pour la synchro automatique des sauvegardes (services/saves_*.py).

Le manager écoute en HTTPS sur machine_port (main.py) et ne sert que ce routeur, jamais
l'interface. Il parle le même protocole que l'agent de wsquashfs-launcher (routes
/v1/saves/*), pour que le lanceur le traite comme un pair de --sync.

Chaque requête porte :
- `Authorization: Bearer <jeton>` : jeton donné au client par declare_manager ; seule
  son empreinte SHA-256 est gardée (config.json). Le jeton identifie le client ;
- `X-Wsq-Machine` : identifiant de synchro du lanceur, contrôlé seulement.

Les erreurs ont le format de l'agent, {"detail": "<texte>"}, y compris un corps invalide
(400, voir machines.py). Routes : GET /v1/info, POST /v1/events (activité, activity.py), GET /v1/saves/list, GET et PUT /v1/saves/tar?game=,
POST /v1/saves/state. Les états par machine sont dans meta.json de la réserve du jeu. Le nom reçu
d'un client (clé d'un lanceur 17, nom de son dossier pour un plus ancien) désigne le contexte de sa
clé (saves_keys.resolve_game).
Après un envoi réussi, les autres clients en retard (synchro auto) reçoivent la version du
manager (sync_events.request, en arrière-plan).
"""

import hashlib
import hmac
import os
import re
import socket
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, BinaryIO, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from ..config import Settings, saves_machines
from . import (
    activity,
    saves_archive,
    saves_keys,
    saves_measure,
    saves_store,
    saves_sync,
    sync_events,
)
from . import saves as saves_svc

MAX_ARCHIVE = 2 << 30               # 2 Gio, comme les envois vers l'agent
GZIP_MAGIC = b"\x1f\x8b"
_MACHINE_HEADER = re.compile(r"[A-Za-z0-9_-]{1,64}")
_FINGERPRINT = re.compile(r"[0-9A-Fa-f]{64}")


def _background(target, *args, **kwargs) -> None:
    """Lance `target` dans un thread démoniaque : la réponse au client n'attend pas."""
    threading.Thread(target=target, args=args, kwargs=kwargs, name="synchro-auto", daemon=True).start()


class EventBody(BaseModel):
    """Envoyé par le lanceur : partie lancée ou terminée (agent 11), client de retour (`online`,
    agent 23, sans jeu)."""
    event: Literal["start", "exit", "online"]
    game: str = Field(default="", max_length=200)
    at: int | None = None
    started: int | None = None
    code: int | None = None
    controllers: list[dict] | None = Field(default=None, max_length=32)


class StateBody(BaseModel):
    game: str = Field(max_length=200)
    fingerprint: str = Field(min_length=1, max_length=128)


def _int_or(value: str, default: int) -> int:
    """Entier positif d'un en-tête (taille, date en secondes), sinon `default`."""
    return int(value) if value.isdigit() and len(value) <= 18 else default


def _flush_sync(out: BinaryIO) -> None:
    """Archive reçue sur le disque avant d'être rangée."""
    out.flush()
    os.fsync(out.fileno())


def _check_game(game: str) -> None:
    if not saves_svc.valid_game(game):
        raise HTTPException(status_code=400, detail="jeu invalide")


def build_router(settings_of: Callable[[], Settings]) -> APIRouter:
    """Routeur de l'API des clients ; `settings_of` donne les réglages à chaque requête."""
    router = APIRouter()

    def caller(request: Request) -> dict:
        """Machine appelante : jeton reconnu (401), puis en-tête X-Wsq-Machine (400)."""
        auth = request.headers.get("authorization", "")
        token = auth[len("Bearer "):] if auth.startswith("Bearer ") else ""
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        found = None
        for machine in saves_machines(settings_of()):
            stored = machine.get("manager_token_sha256")
            if token and isinstance(stored, str) and hmac.compare_digest(stored, digest):
                found = machine
        if found is None:
            raise HTTPException(status_code=401, detail="jeton refusé")
        if not _MACHINE_HEADER.fullmatch(request.headers.get("x-wsq-machine", "")):
            raise HTTPException(status_code=400, detail="identifiant de machine absent ou invalide")
        activity.contact(settings_of(), found["id"], request.client.host if request.client else "")
        return found

    Machine = Annotated[dict, Depends(caller)]

    def body_of(model: type[BaseModel]):
        """Corps JSON lu après le contrôle du jeton (un corps en paramètre de route serait lu avant,
        même sans jeton). Invalide : 400, comme l'agent."""
        async def read(request: Request, machine: Machine):
            try:
                return model.model_validate_json(await request.body())
            except ValidationError:
                raise HTTPException(status_code=400, detail="requête illisible") from None
        return Depends(read)

    @router.get("/v1/info")
    def info(machine: Machine):
        # Adresses du manager : un client qui n'a pas d'agent en marche les relit ici (réveil)
        settings = settings_of()
        return {"host": socket.gethostname(), "version": "manager", "url": settings.machine_url,
                "public": settings.public_url}

    @router.post("/v1/events")
    def events(machine: Machine, body: Annotated[EventBody, body_of(EventBody)]):
        """Partie lancée ou terminée sur ce client (activity.py) ; l'interface la lit ensuite. Client de
        retour ou partie finie : ce client est mis à jour en arrière-plan (sync_events.py)."""
        settings = settings_of()
        if body.event != "online":
            _check_game(body.game)
            activity.record(settings, machine, body.model_dump())
        if body.event != "start":
            _background(sync_events.catch_up, settings, machine["id"])
        return {"ok": True}

    @router.get("/v1/saves/list")
    def saves_list(machine: Machine):
        settings = settings_of()
        games = []
        for name in saves_store.reserve_games(settings):
            meta = saves_store.reserve_meta(settings, name) or {}
            with saves_store.STORE_LOCK:        # mesurée une fois (puis gardée dans meta.json)
                measure = saves_store.current_measure(settings, name)
            games.append({"name": name, "fingerprint": str(meta.get("fingerprint") or ""),
                          "newest": int(meta.get("newest") or 0), "size": int(meta.get("size") or 0),
                          "content": saves_store.current_content(settings, name),
                          "state": saves_store.machine_state(settings, name, machine["id"]),
                          **({"game_size": measure.size, "game_newest": measure.newest,
                              "game_content": measure.content} if measure is not None else {}),
                          **({"dir": meta["dir"]} if saves_svc.clean_dir(meta.get("dir")) else {})})
        return {"games": games}

    @router.get("/v1/saves/tar")
    def saves_tar(machine: Machine, game: str = ""):
        settings = settings_of()
        _check_game(game)
        game = saves_keys.resolve_game(settings, game, exact=False)
        current = saves_store.reserve_dir(settings, game) / saves_store.CURRENT
        meta = saves_store.reserve_meta(settings, game) or {}
        if not current.is_file() or not meta.get("fingerprint"):
            raise HTTPException(status_code=404, detail="aucune sauvegarde pour ce jeu")
        headers = {"X-Wsq-Fingerprint": str(meta["fingerprint"])}
        if meta.get("profile"):
            headers["X-Wsq-Profile"] = str(meta["profile"])
        return FileResponse(current, media_type="application/gzip", headers=headers)

    @router.put("/v1/saves/tar")
    async def saves_put(request: Request, machine: Machine, game: str = ""):
        settings = settings_of()
        _check_game(game)
        fingerprint = request.headers.get("x-wsq-fingerprint", "")
        if not _FINGERPRINT.fullmatch(fingerprint):
            raise HTTPException(status_code=400, detail="empreinte absente ou invalide (X-Wsq-Fingerprint)")
        profile = request.headers.get("x-wsq-profile") or None
        if profile is not None:
            try:
                profile.encode("ascii")
            except UnicodeEncodeError:
                raise HTTPException(status_code=400, detail="profil non ASCII") from None
        content = request.headers.get("x-wsq-content", "")      # empreinte de contenu (agent version 10)
        if content and not _FINGERPRINT.fullmatch(content):
            raise HTTPException(status_code=400, detail="empreinte de contenu invalide (X-Wsq-Content)")
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_ARCHIVE:
            raise HTTPException(status_code=413, detail="archive trop volumineuse")
        # Tout ce qui attend le disque ou STORE_LOCK (écriture, fsync, décision, rangement) passe par
        # un thread : sur la boucle d'événements, un envoi bloquerait les requêtes des autres clients.
        files_size_header = request.headers.get("x-wsq-size", "")
        newest_header = request.headers.get("x-wsq-newest", "")
        dir_path = unquote(request.headers.get("x-wsq-dir", "")) or None
        if dir_path is not None and saves_svc.clean_dir(dir_path) is None:
            raise HTTPException(status_code=400, detail="dossier invalide (X-Wsq-Dir)")
        # Rangé sous la clé du nom donné (relevé de la réserve et de la bibliothèque : hors de la boucle)
        received = game
        game = await run_in_threadpool(saves_keys.resolve_game, settings, game, False)
        # Contexte créé par cet envoi : le nom reçu devient son nom d'affichage (jamais la clé à l'écran)
        identity = {"name": received} if received != game and not received.startswith(
            (saves_svc.DIR_PREFIX, saves_svc.SWITCH_PREFIX)) else None

        def open_part() -> tuple[Path, BinaryIO]:
            folder = saves_store.reserve_dir(settings, game)
            folder.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(dir=folder, prefix="upload-", suffix=".part")
            return Path(name), os.fdopen(fd, "wb")

        def store(part: Path, size: int) -> tuple[dict, dict | None]:
            """Décision et rangement de l'archive reçue : (réponse, synchro auto à lancer ou None)."""
            # Taille des fichiers de sauvegarde et date du plus récent, envoyées par le lanceur (comme
            # les donne la liste d'un agent), gardées pour l'affichage ; à défaut, la taille de l'archive
            # et une date inconnue (0 : jamais l'heure de réception, qui ferait gagner la copie). La
            # décision se fait sur la partie mesurée dans l'archive (sans journaux ni caches).
            files_size = _int_or(files_size_header, size)
            newest = _int_or(newest_header, 0)
            measure = saves_measure.measure_archive(part)
            with saves_store.STORE_LOCK:      # un envoi à la fois dans la réserve (pas d'entrelacement)
                if saves_archive.is_archived(settings, game):
                    # Jeu archivé (vérifié sous le verrou que prend l'archivage) : la copie d'un client
                    # en retard est ignorée sans erreur, rien n'est recréé dans la réserve
                    return {"fingerprint": fingerprint, "archived": "", "same": True}, None
                meta = saves_store.reserve_meta(settings, game) or {}
                created = not meta              # contexte créé par cet envoi : seul cas où le nom reçu est noté
                current = saves_store.current_fingerprint(settings, game)
                manager = saves_store.current_measure(settings, game) if current else None
                both = measure is not None and manager is not None
                action = saves_sync.decide(
                    saves_store.machine_state(settings, game, machine["id"]), fingerprint, current,
                    client_newest=measure.newest if both and measure else newest,
                    manager_newest=manager.newest if both and manager else int(meta.get("newest") or 0),
                    client_content=measure.content if both and measure else content,
                    manager_content=manager.content if both and manager else saves_store.current_content(settings, game),
                    client_size=measure.size if measure is not None else None,
                    manager_size=manager.size if manager is not None else None)
                if action == "rien":        # copie sans partie (journaux, caches) et rien ici : rien à garder
                    return {"fingerprint": fingerprint, "archived": "", "same": True}, None
                if action == "conflit":     # les deux ont changé : la copie est rangée à part, rien n'est remplacé
                    stored = saves_store.store_conflict(
                        settings, game, part, machine_id=machine["id"], fingerprint=fingerprint,
                        newest=newest, size=files_size, source=machine["name"], content=content,
                        profile=profile, dir_path=dir_path, measure=measure)
                    return {"fingerprint": fingerprint, "archived": "", "conflict": True,
                            "version": stored["name"]}, None
                if action == "à jour":      # même contenu : rien n'est écrit, seule la base est notée
                    saves_store.record_state(settings, game, machine["id"], current)
                    return {"fingerprint": current, "archived": "", "same": True}, None
                if action == "descendre":   # copie en retard sur celle du manager : rien n'est remplacé
                    # Ce client va recevoir la version du manager (pas d'exclusion) : sa copie, que le
                    # manager n'a peut-être pas, est d'abord gardée dans l'historique
                    saves_store.store_history(settings, game, part, fingerprint=fingerprint, newest=newest,
                                              size=files_size, source=machine["name"], profile=profile,
                                              content=content, dir_path=dir_path, measure=measure)
                    return {"fingerprint": current, "archived": "", "behind": True}, {}
                _, archived = saves_store.store_archived(settings, game, part, fingerprint=fingerprint,
                                                       newest=newest, size=files_size, profile=profile,
                                                       source=machine["name"], dir_path=dir_path,
                                                       content=content, identity=identity if created else None,
                                                       measure=measure)
                saves_store.record_state(settings, game, machine["id"], fingerprint)
            # Les autres clients en retard (synchro auto) reçoivent cette version
            return {"fingerprint": fingerprint, "archived": archived}, {"exclude": {machine["id"]}}

        try:
            part, out = await run_in_threadpool(open_part)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"écriture dans le manager impossible : {exc}") from exc
        size, head = 0, b""
        try:
            with out:
                async for chunk in request.stream():
                    head = (head + chunk)[:2]
                    size += len(chunk)
                    if size > MAX_ARCHIVE:
                        raise HTTPException(status_code=413, detail="archive trop volumineuse")
                    await run_in_threadpool(out.write, chunk)
                await run_in_threadpool(_flush_sync, out)
            if size == 0 or head != GZIP_MAGIC:
                raise HTTPException(status_code=400, detail="archive refusée : pas un tar.gz")
            response, push = await run_in_threadpool(store, part, size)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"écriture dans le manager impossible : {exc}") from exc
        finally:
            part.unlink(missing_ok=True)
        if push is not None:                                    # sans retarder la réponse
            _background(sync_events.request, settings, [game], **push)
        return response

    @router.post("/v1/saves/state")
    def saves_state(machine: Machine, body: Annotated[StateBody, body_of(StateBody)]):
        settings = settings_of()
        _check_game(body.game)
        game = saves_keys.resolve_game(settings, body.game, exact=False)
        # Sous STORE_LOCK : contrôle et écriture d'un bloc, et record_state (lecture-écriture de
        # meta.json) ne peut plus remettre l'ancienne empreinte par-dessus un envoi concurrent
        with saves_store.STORE_LOCK:
            current = saves_store.current_fingerprint(settings, game)
            if not current:             # rien dans la réserve pour ce jeu : comme l'agent, 404
                raise HTTPException(status_code=404, detail="aucune sauvegarde pour ce jeu")
            if current.lower() != body.fingerprint.lower():
                raise HTTPException(status_code=409, detail="la version du manager a changé entre-temps : "
                                                            "relancer la synchronisation")
            saves_store.record_state(settings, game, machine["id"], body.fingerprint)
        return {"fingerprint": body.fingerprint}

    return router
