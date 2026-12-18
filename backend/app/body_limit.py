"""Taille maximale du corps des requêtes (413), appliquée avant toute lecture par l'application :
un corps est sinon gardé en entier en mémoire, même pour une requête sans mot de passe ni jeton."""

from __future__ import annotations

from collections.abc import Mapping

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class _TooLarge(Exception):
    """Corps plus long que la limite (arrête la lecture en cours)."""


class BodyLimit:
    """`default` octets par requête ; `limits` : autre limite par (méthode, chemin), None = sans
    limite ici (route qui contrôle elle-même ce qu'elle reçoit)."""

    def __init__(self, app: ASGIApp, default: int,
                 limits: Mapping[tuple[str, str], int | None] | None = None):
        self.app, self.default, self.limits = app, default, dict(limits or {})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limits.get((scope["method"], scope["path"]), self.default)
        if limit is None:
            await self.app(scope, receive, send)
            return
        refusal = JSONResponse({"detail": "requête trop volumineuse"}, status_code=413)
        declared = next((v for k, v in scope["headers"] if k == b"content-length"), b"")
        if declared.isdigit() and int(declared) > limit:
            await refusal(scope, receive, send)
            return

        read, exceeded, started = 0, False, False

        async def bounded_receive() -> Message:
            nonlocal read, exceeded
            message = await receive()
            read += len(message.get("body", b""))
            if read > limit:                    # longueur absente (envoi par morceaux) ou fausse
                exceeded = True
                raise _TooLarge
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if exceeded and not started:        # réponse d'erreur de l'application : remplacée plus bas
                return
            started = True
            await send(message)

        try:
            await self.app(scope, bounded_receive, guarded_send)
        except Exception:
            if not exceeded:
                raise
        if exceeded and not started:
            await refusal(scope, receive, send)
