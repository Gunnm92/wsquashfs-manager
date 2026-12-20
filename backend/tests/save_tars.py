"""Vraies archives de sauvegardes pour les tests (tar.gz comme celles du lanceur) : la mesure de la
partie (saves_measure) les lit, contrairement aux archives factices des faux agents."""

from __future__ import annotations

import gzip
import io
import tarfile

LAYTON_LOG = "_profil_/AppData/Local/Epic Games/Epic Online Services/Bootstrapper/Logs/EOSBootstrapper.log"
LAYTON_SAVE = ("_profil_/AppData/LocalLow/LEVEL5 Inc_/Professor Layton and the New World of Steam/"
               "Remote/Users/76561197960287777/Save0.sav")


def save_tar(files: dict[str, tuple[bytes, int]]) -> bytes:
    """tar.gz des fichiers {chemin: (contenu, date en s)} ; mêmes fichiers, mêmes octets (en-tête gzip
    daté de 0)."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, (data, mtime) in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), mtime
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(out.getvalue(), mtime=0)


def only_log(mtime: int, text: bytes = b"EOS bootstrapper log " * 300) -> bytes:
    """Copie d'un premier lancement : seulement le journal EOS (cas Layton, Steam Deck)."""
    return save_tar({LAYTON_LOG: (text, mtime)})


def real_game(mtime: int, size: int = 29635, log_mtime: int | None = None) -> bytes:
    """Copie avec une vraie partie (et un journal plus ancien)."""
    return save_tar({LAYTON_SAVE: (b"S" * size, mtime), LAYTON_LOG: (b"old log", log_mtime or mtime)})
