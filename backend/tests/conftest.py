"""Isolation des tests : jamais la configuration ni la ludothèque réelles.

Les valeurs par défaut des réglages (config.json, dossier d'état, sauvegardes)
dépendent du dossier personnel et sont calculées à l'import de `app.config` :
HOME est donc remplacé ici, avant tout import de l'application, par un dossier
temporaire propre à la session de tests. Les variables WSQUASHFS_MGR_* de
l'environnement sont retirées pour la même raison.
"""

from __future__ import annotations

import os
import tempfile

_HOME = tempfile.mkdtemp(prefix="wsqfs-tests-home-")
os.environ["HOME"] = _HOME
for _name in [n for n in os.environ if n.startswith("WSQUASHFS_MGR_")]:
    del os.environ[_name]


import pytest


@pytest.fixture(autouse=True)
def _taille_des_sauvegardes_oubliee():
    """Cache de la taille des sauvegardes (scan) : propre à chaque test."""
    from app.services import scan
    scan.forget_saves()
    yield
    scan.forget_saves()


@pytest.fixture(autouse=True)
def _steam_hors_de_portee(monkeypatch):
    """Aucun test n'appelle le magasin Steam : le transport par défaut refuse tout, et rien ne reste
    d'un test à l'autre (pause après une erreur, gamelist.xml en mémoire)."""
    import httpx

    from app.services import gameinfo
    monkeypatch.setattr(gameinfo, "TRANSPORT", httpx.MockTransport(lambda request: httpx.Response(503)))
    monkeypatch.setattr(gameinfo, "_down_until", 0.0)
    gameinfo._lists.clear()
