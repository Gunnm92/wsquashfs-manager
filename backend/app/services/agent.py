"""Client de l'agent réseau (wsquashfs-launcher --agent) et du client local.

Ce module parle au lanceur : `LocalHost` lance les commandes sur le serveur
du manager ; `AgentHost` les envoie à l'agent par HTTPS (jeton, certificat
épinglé). On y trouve aussi l'association (code `wsq://`, empreinte du
certificat, échange du secret contre le jeton) et les exceptions propres à
l'agent. Les usages (essai, sauvegardes, installation) sont dans leurs modules.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import socket
import ssl
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import httpx

from ..config import Settings, saves_client_id
from .errors import ManagerError


class LocalHost:
    """Client d'essai = celle du gestionnaire : commandes lancées directement,
    sous l'utilisateur du service."""

    name = "ce serveur"

    def __init__(self, settings: Settings, timeout: float):
        self.timeout = timeout

    def exec(self, cmd: list[str]) -> tuple[int, bytes]:
        try:
            done = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, timeout=self.timeout, check=False)
        except FileNotFoundError as exc:
            return 127, f"{exc.filename}: command not found".encode()
        except subprocess.TimeoutExpired as exc:
            raise ManagerError(f"commande trop longue ({int(self.timeout)} s) : {cmd[0]}") from exc
        return done.returncode, done.stdout

    def exec_stream(self, cmd: list[str], on_stdout: Callable[[bytes], None]) -> tuple[int, bytes]:
        with tempfile.TemporaryFile() as err:
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, stdin=subprocess.DEVNULL)
            except FileNotFoundError:
                return 127, f"{cmd[0]}: command not found".encode()
            stdout = proc.stdout
            assert stdout is not None           # stdout=PIPE
            for chunk in iter(lambda: stdout.read(1 << 16), b""):
                on_stdout(chunk)
            code = proc.wait()
            err.seek(0)
            return code, err.read()

    def path_of(self, image: Path) -> str:
        return str(image)


# ------------------------------------------------------------------ agent réseau

def agent_cert_path(settings: Settings) -> Path:
    """Certificat de l'agent, épinglé à l'association (Réglages)."""
    return settings.state_dir / "agent-cert.pem"


# Hôte : nom ou IPv4, ou adresse IPv6 entre crochets ([fe80::1], comme l'écrit le lanceur)
PAIR_CODE_RE = re.compile(r"^wsq://([A-Za-z0-9_-]+)@(\[[\w:.%-]+\]|[^\s/:@#\[\]]+):(\d+)#([0-9A-Fa-f]{64})$")
DISCARD_VERSION = 16            # premier agent qui sait supprimer sans archive de sécurité (discard=1)
RENAME_VERSION = 18             # premier agent qui renomme une image installée et le contexte du jeu
STEAM_VERSION = 20              # premier agent qui ajoute un jeu installé au Steam du client
PAIR_VERSION = 7                # premier agent qui échange le secret du code contre un jeton durable
PAIR_EXPIRED = ("code d'association expiré ou déjà utilisé : relancer « wsquashfs-launcher --pair » "
                "sur le client, puis coller le nouveau code")


def parse_pair_code(code: str) -> dict:
    """Code d'association de `wsquashfs-launcher --pair` :
    wsq://SECRET@HÔTE:PORT#EMPREINTE (SHA-256 du certificat, hexadécimal). Le secret ne
    sert qu'une fois : il s'échange contre le jeton durable (pair_agent)."""
    m = PAIR_CODE_RE.match(code.strip())
    if not m:
        raise ValueError("code d'association illisible (wsq://… copié depuis « wsquashfs-launcher --pair »)")
    secret, host, port, fp = m.groups()
    return {"url": f"https://{host}:{int(port)}", "secret": secret, "fingerprint": fp.upper()}


def fingerprint_pem(pem: str) -> str:
    """Empreinte SHA-256 du certificat, au format affiché par `wsquashfs-launcher --pair`."""
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def pinned_context(pem: str) -> ssl.SSLContext:
    """Confiance = ce certificat et lui seul ; le nom d'hôte n'est pas contrôlé
    (l'empreinte confirmée à l'association en tient lieu)."""
    context = ssl.create_default_context(cadata=pem)
    context.check_hostname = False
    return context


class AgentProbeError(ManagerError):
    """Association refusée ou impossible ; `status` est le code HTTP à renvoyer."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def fetch_certificate(url: str, expected: str, timeout: float = 10) -> tuple[str, str]:
    """Certificat de l'agent à `url`, contrôlé contre l'empreinte du code d'association
    (sans deux-points). Renvoie (pem, empreinte). Aucune requête HTTP ici : un refus
    arrive avant tout envoi du secret."""
    url = url.strip().rstrip("/")
    match = re.match(r"^https://(\[[^\s/\]]+\]|[^\s/:\[\]]+):(\d+)$", url)
    if not match:
        raise AgentProbeError(422, "adresse : https://hôte:port (ex. https://192.168.1.20:8790)")
    host, port = match.group(1).strip("[]"), int(match.group(2))     # IPv6 : sans crochets pour le socket
    try:
        pem = ssl.get_server_certificate((host, port), timeout=timeout)
    except OSError as exc:
        raise AgentProbeError(502, f"agent injoignable : {exc}") from exc
    fingerprint = fingerprint_pem(pem)
    if fingerprint.replace(":", "") != expected:
        # Autre machine, ou certificat régénéré depuis le code : refus, rien n'est envoyé
        raise AgentProbeError(422, "le certificat de l'agent ne correspond pas au code d'association : "
                              "relancer « wsquashfs-launcher --pair » et copier le nouveau code")
    return pem, fingerprint


def pair_agent(url: str, secret: str, expected: str, machine_id: str, timeout: float = 15) -> dict:
    """Échange le secret d'un code d'association contre le jeton durable de ce manager
    (POST /v1/pair, protocole de l'agent version 7). Le certificat est contrôlé contre
    l'empreinte du code avant l'envoi du secret. L'agent ne rend le jeton qu'une fois.
    → {url, token, host, fingerprint, pem}. AgentProbeError (code HTTP) sinon."""
    pem, fingerprint = fetch_certificate(url, expected)
    url = url.strip().rstrip("/")
    name = f"wsquashfs-manager ({socket.gethostname()})"[:64]
    try:
        with httpx.Client(base_url=url, verify=pinned_context(pem),
                          timeout=httpx.Timeout(timeout, connect=10)) as client:
            response = client.post("/v1/pair", json={"name": name},
                                   headers={"Authorization": f"Bearer {secret}", "X-Wsq-Machine": machine_id})
    except httpx.HTTPError as exc:
        raise AgentProbeError(502, f"agent injoignable : {exc}") from exc
    if response.status_code in (404, 405):
        raise AgentProbeError(422, OLD_AGENT_MESSAGE)           # agent trop ancien : pas de /v1/pair
    if response.status_code == 401:
        raise AgentProbeError(422, PAIR_EXPIRED)                 # déjà utilisé, expiré ou faux
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail", response.text)
        except (ValueError, AttributeError):
            detail = response.text
        # 400 : identifiant de machine absent ou invalide ; 422 pour le navigateur (pas 401)
        raise AgentProbeError(422 if response.status_code == 400 else 502, f"agent : {detail}")
    try:
        data = response.json()
    except ValueError as exc:
        raise AgentProbeError(502, "réponse de l'agent illisible : relancer l'association") from exc
    if not isinstance(data, dict):
        raise AgentProbeError(502, "réponse de l'agent illisible : relancer l'association")
    version = str(data.get("version", ""))
    if not version.isdigit() or int(version) < PAIR_VERSION:
        raise AgentProbeError(422, OLD_AGENT_MESSAGE)
    token = data.get("token")
    if not isinstance(token, str) or not token:
        raise AgentProbeError(502, "réponse de l'agent sans jeton : relancer l'association")
    return {"url": url, "token": token, "host": str(data.get("host") or "").strip(),
            "fingerprint": fingerprint, "pem": pem}


class SavesBusy(ManagerError):
    """Un jeu tourne sur le client : ses sauvegardes ne se synchronisent pas maintenant."""


CONFIG_CONNECT = 4.0    # secondes : connexion à un client pour lire ou écrire ses réglages


class AgentUnreachable(ManagerError):
    """Le client ne répond pas (réseau, certificat) : l'envoi peut reprendre plus tard."""


class AgentRejected(ManagerError):
    """L'agent refuse la demande (HTTP 400) ; son message est dans str(exc)."""


class RenameConflict(ManagerError):
    """Renommage refusé par l'agent (409) ; `detail` est le motif de l'agent : « jeu monté ou en cours »,
    « envoi en cours », « cible déjà présente », « contexte déjà présent sous la nouvelle clé »."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class InstallOffset(ManagerError):
    """PUT refusé : le décalage ne correspond pas à ce que l'agent a reçu (409 « décalage »)."""

    def __init__(self, part_size: int):
        super().__init__("décalage de l'envoi différent du client")
        self.part_size = part_size


class InstallChecksum(ManagerError):
    """Empreinte de l'image installée différente de celle envoyée (422 au commit)."""


class ConfigConflict(ManagerError):
    """Fichier de réglages communs changé sur le client depuis la lecture (409)."""


CONFIG_OLD_MESSAGE = "lanceur trop ancien sur ce client : le mettre à jour"


OLD_AGENT_MESSAGE = ("agent trop ancien : wsquashfs-launcher --update sur ce client, "
                     "puis relancer son agent")
TOKEN_REFUSED = "jeton refusé : refaire l'association (wsquashfs-launcher --pair)"


def _error_body(response: httpx.Response) -> tuple[dict, str]:
    """(corps JSON d'une réponse d'erreur, son champ « detail ») ; détail "" si le corps n'est pas un
    objet JSON ou n'a pas de « detail »."""
    try:
        data = response.json()
    except ValueError:
        return {}, ""
    if not isinstance(data, dict):
        return {}, ""
    return data, str(data.get("detail", ""))


def _old_agent(response: httpx.Response, detail: str) -> bool:
    """Route inconnue : 404 ou 405 sans « detail » (réponse en texte brut du routeur Go) : agent trop
    ancien pour cette route."""
    return response.status_code in (404, 405) and not detail


class AgentHost:
    """Client d'essai = wsquashfs-agent sur le réseau (HTTPS, jeton, certificat épinglé)."""

    def __init__(self, settings: Settings, timeout: float, pem: str | None = None,
                 url: str | None = None, token: str | None = None, client_id: str | None = None):
        self.settings = settings
        self.url = (url or settings.agent_url).rstrip("/")
        if pem is None:
            cert = agent_cert_path(settings)
            if not cert.exists():
                raise ManagerError("agent non associé : associer le client (bandeau Clients de Sauvegardes)")
            pem = cert.read_text()
        self.name = f"l'agent ({self.url})"
        self.timeout = timeout
        self._client_id = client_id     # identifiant de ce manager (sauvegardes), sinon config.json
        self.client = httpx.Client(base_url=self.url, verify=pinned_context(pem),
                                   headers={"Authorization": f"Bearer {token or settings.agent_token}"},
                                   timeout=httpx.Timeout(timeout, connect=10))

    def _call(self, method: str, path: str, **kwargs) -> httpx.Response:
        headers = {**self._head(), **kwargs.pop("headers", {})}
        try:
            response = self.client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise AgentUnreachable(f"agent injoignable ({self.url}) : {exc}") from exc
        if response.status_code == 401:
            raise ManagerError(TOKEN_REFUSED)
        if response.status_code >= 400:
            _, detail = _error_body(response)
            raise ManagerError(f"agent : {detail or response.text}")
        return response

    def info(self) -> dict:
        return self._call("GET", "/v1/info").json()

    def doctor(self) -> dict:
        return self._call("GET", "/v1/doctor", timeout=120).json()

    def update(self) -> dict:
        """Mise à jour du lanceur du client (agent 11, POST /v1/update) ; l'agent se relance s'il a changé."""
        # Même traitement d'erreurs que les routes saves : un 404 en texte brut (agent < 11) donne le
        # message « agent trop ancien »
        return self._saves_request("POST", "/v1/update", timeout=330).json()

    def trial(self, rel: str, duration: int) -> tuple[dict, bytes]:
        data = self._call("POST", "/v1/trial", json={"rel": rel, "duration": duration},
                          timeout=duration + 180).json()
        shot = base64.b64decode(data["screenshot"]) if data.get("screenshot") else b""
        return data["report"], shot

    def listing(self, path: str) -> dict[str, int]:
        return self._call("GET", "/v1/runner/list", params={"path": path}).json()["entries"]

    def fetch(self, path: str, feed: Callable[[bytes], None]) -> tuple[int, bytes]:
        try:
            with self.client.stream("GET", "/v1/runner/tar", params={"path": path}, timeout=3600,
                                    headers=self._head()) as response:
                if response.status_code >= 400:
                    raise ManagerError(f"agent : copie refusée ({response.status_code})")
                for chunk in response.iter_bytes():
                    feed(chunk)
        except httpx.HTTPError as exc:
            raise ManagerError(f"agent injoignable pendant la copie : {exc}") from exc
        return 0, b""

    def rel_of(self, image: Path) -> str:
        """Chemin de l'image relatif à son dossier roms/ (l'agent le retrouve chez lui)."""
        parts = image.parts
        if "roms" not in parts:
            raise ManagerError("image hors d'un dossier roms/ : impossible à retrouver sur l'agent")
        index = len(parts) - 1 - parts[::-1].index("roms")
        return "/".join(parts[index + 1:])

    def path_of(self, image: Path) -> str:
        return self.rel_of(image)

    # ---------------------------------------------------------- sauvegardes
    # Routes /v1/saves/* (manager, services/saves_*.py). Chaque requête porte
    # X-Wsq-Machine : l'agent garde pour ce manager l'empreinte du dernier échange.

    @property
    def client_id(self) -> str:
        if self._client_id is None:
            self._client_id = saves_client_id(self.settings)
        return self._client_id

    def _head(self) -> dict:
        """En-tête X-Wsq-Machine de toute requête : le jeton est lié à cet identifiant
        (agent version 7) ; l'agent refuse un autre identifiant."""
        return {"X-Wsq-Machine": self.client_id}

    def _unreachable(self, exc: httpx.HTTPError) -> ManagerError:
        cause: BaseException | None = exc
        while cause is not None:
            if isinstance(cause, ssl.SSLCertVerificationError):
                return ManagerError(f"certificat du client différent de celui associé ({self.url}) : "
                                    "refaire l'association (wsquashfs-launcher --pair)")
            cause = cause.__cause__ or cause.__context__
        return AgentUnreachable(f"client injoignable ({self.url}) : {exc}")

    def _saves_error(self, response: httpx.Response, conflict: str | None = None) -> ManagerError:
        if response.status_code == 401:
            return ManagerError(TOKEN_REFUSED)
        _, detail = _error_body(response)
        if _old_agent(response, detail):
            return ManagerError(OLD_AGENT_MESSAGE)
        detail = detail or response.text[:200] or f"erreur {response.status_code}"
        if response.status_code == 409:
            if detail == "jeu en cours":
                return SavesBusy("jeu en cours sur le client : sauvegardes non synchronisées")
            return ManagerError(conflict or detail)
        return ManagerError(detail)

    def _saves_request(self, method: str, path: str, *, timeout: float, conflict: str | None = None,
                       headers: dict | None = None, **kwargs) -> httpx.Response:
        head = {"X-Wsq-Machine": self.client_id, **(headers or {})}
        try:
            response = self.client.request(method, path, headers=head, timeout=timeout, **kwargs)
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc
        if response.status_code >= 400:
            raise self._saves_error(response, conflict)
        return response

    def saves_list(self, timeout: float = 30) -> list[dict]:
        """Jeux du client : [{name, fingerprint, newest, state}]."""
        data = self._saves_request("GET", "/v1/saves/list", timeout=timeout).json()
        games = data.get("games") if isinstance(data, dict) else None
        if not isinstance(games, list):
            raise ManagerError(f"liste des sauvegardes illisible sur {self.url}")
        return games

    def saves_get(self, game: str, dest: Path) -> tuple[str, str | None]:
        """Archive d'un jeu, écrite (et fsync) dans `dest` ; renvoie (empreinte,
        profil). Le profil est None si le client ne l'envoie pas."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.client.stream("GET", "/v1/saves/tar", params={"game": game},
                                    headers={"X-Wsq-Machine": self.client_id}, timeout=3600) as response:
                if response.status_code >= 400:
                    response.read()
                    raise self._saves_error(response)
                fingerprint = response.headers.get("X-Wsq-Fingerprint", "")
                profile = response.headers.get("X-Wsq-Profile")
                if not fingerprint:
                    raise ManagerError("réponse sans empreinte : sauvegarde non reçue")
                with open(dest, "wb") as out:
                    out.writelines(response.iter_bytes())
                    out.flush()
                    os.fsync(out.fileno())
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc
        return fingerprint, profile

    def saves_put(self, game: str, archive: Path, profile: str | None, dir_path: str | None = None) -> dict:
        """Envoie une archive ; le client archive sa version si elle a changé
        depuis le dernier échange avec ce manager. `dir_path` : chemin d'un dossier déclaré (à
        partir du HOME du client) : un client qui ne l'a pas le déclare (X-Wsq-Dir, encodé
        en pourcentage). → {fingerprint, archived}."""
        headers = {"Content-Type": "application/gzip", "Content-Length": str(archive.stat().st_size)}
        if dir_path:
            headers["X-Wsq-Dir"] = quote(dir_path, safe="")
        if profile:
            try:
                profile.encode("ascii")
            except UnicodeEncodeError as exc:
                raise ManagerError("profil non ASCII : pas transmissible à l'agent") from exc
            headers["X-Wsq-Profile"] = profile
        with archive.open("rb") as body:
            response = self._saves_request("PUT", "/v1/saves/tar", timeout=3600, headers=headers,
                                           params={"game": game}, content=body)
        return response.json()

    def saves_delete(self, game: str, timeout: float = 120, discard: bool = False) -> dict:
        """Archive puis efface le jeu sur le client (DELETE /v1/saves/tar) → {archived, removed}.
        `discard` (agent DISCARD_VERSION) : suppression définitive, sans archive de sécurité, et les
        archives d'effacement du jeu supprimées (→ `dropped`) ; un agent plus ancien l'ignore.
        Un agent plus ancien ne connaît pas la route (404/405) : sa mise à jour est demandée."""
        params = {"game": game, **({"discard": "1"} if discard else {})}
        try:
            response = self.client.request("DELETE", "/v1/saves/tar", params=params,
                                           headers={"X-Wsq-Machine": self.client_id}, timeout=timeout)
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc
        if response.status_code in (404, 405):
            raise ManagerError("agent trop ancien : wsquashfs-launcher --update sur ce client")
        if response.status_code == 409:
            raise SavesBusy("jeu en cours sur le client : non supprimée")
        if response.status_code >= 400:
            raise self._saves_error(response)
        return response.json()

    def saves_manager_put(self, name: str, url: str, token: str, fingerprint: str, ui: str = "",
                          public: str = "") -> dict:
        """Déclare le manager à l'agent (version 9) : adresse, jeton propre à ce manager et
        empreinte SHA-256 (hexadécimal, sans « : ») de son certificat ; `ui` : adresse de
        l'interface, `public` : adresse publique (ignorées par un agent qui ne les connaît pas).
        Remplace la déclaration."""
        body = {"name": name, "url": url, "token": token, "fingerprint": fingerprint}
        if ui:
            body["ui"] = ui
        if public:
            body["public"] = public
        return self._saves_request("PUT", "/v1/saves/manager", timeout=30, json=body).json()

    # ---------------------------------------------------------- dossiers déclarés (agent v8)
    # Dossiers synchronisés comme des jeux (« dossier:<nom> »), déclarés sur le client ; leur
    # chemin est celui du client (sous son HOME, vérifié par l'agent).

    def saves_dirs(self) -> dict:
        """Dossiers déclarés : {dirs: [{name, path}], eden} (eden : dossier d'Eden, "" sinon)."""
        return self._saves_request("GET", "/v1/saves/dirs", timeout=30).json()

    def saves_dir_put(self, name: str, path: str) -> dict:
        """Déclare (ou remplace) un dossier ; l'agent refuse un chemin hors de son HOME (400)."""
        return self._saves_request("PUT", "/v1/saves/dirs", timeout=30, json={"name": name, "path": path}).json()

    def saves_dir_delete(self, name: str) -> dict:
        """Retire la déclaration (les fichiers restent sur le client)."""
        return self._saves_request("DELETE", "/v1/saves/dirs", timeout=30, params={"name": name}).json()

    def saves_ack(self, game: str, fingerprint: str) -> None:
        """Enregistre l'empreinte commune de ce jeu pour ce manager."""
        self._saves_request("POST", "/v1/saves/state", timeout=30,
                            conflict="le client a changé entre-temps : relancer la synchronisation",
                            json={"game": game, "fingerprint": fingerprint})

    # ---------------------------------------------------------- jeux installés (agent v6)
    # Routes /v1/games/* (services/install.py) : jeton seul, comme /v1/info.

    def _games(self, method: str, path: str, *, timeout: float, conflict: str | None = None,
               typed_conflict: bool = False, **kwargs) -> httpx.Response:
        headers = {**self._head(), **kwargs.pop("headers", {})}
        try:
            response = self.client.request(method, path, timeout=timeout, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc
        if response.status_code >= 400:
            raise self._games_error(response, conflict, typed_conflict)
        return response

    def _games_error(self, response: httpx.Response, conflict: str | None,
                     typed_conflict: bool = False) -> ManagerError:
        if response.status_code == 401:
            return ManagerError(TOKEN_REFUSED)
        data, detail = _error_body(response)
        if _old_agent(response, detail):
            return ManagerError(OLD_AGENT_MESSAGE)
        if response.status_code == 409:
            if detail == "décalage":
                return InstallOffset(int(data.get("part_size") or 0))
            if typed_conflict:                   # motif gardé tel quel (renommage)
                return RenameConflict(detail or "conflit sur le client")
            if conflict:
                return ManagerError(conflict)
            if "envoi" in detail:
                return ManagerError("envoi en cours sur le client : réessayer plus tard")
            return ManagerError(detail or "conflit sur le client")
        if response.status_code == 422:
            return InstallChecksum(detail or "empreinte incorrecte")
        if response.status_code == 400:
            if detail == "envoi interrompu":     # lecture du bloc coupée : l'agent garde ce qui est reçu
                return InstallOffset(int(data.get("part_size") or 0))     # reprise à partir de là
            return AgentRejected(detail or "demande refusée par l'agent")
        return ManagerError(detail or response.text[:200] or f"erreur {response.status_code}")

    def games_list(self, timeout: float = 30, refresh: bool = False) -> dict:
        """{dir, set, free, games:[{name,size,mtime}], parts:[{name,size}], system, others:[{system,name}]}.
        `refresh` : l'agent relit les autres systèmes de son dossier roms (agent 15)."""
        return self._games("GET", "/v1/games/list", timeout=timeout,
                           params={"refresh": "1"} if refresh else None).json()

    def games_set_dir(self, directory: str, timeout: float = 30) -> dict:
        """Dossier des jeux du client (« » : le dossier deviné) → {dir, set}."""
        return self._games("POST", "/v1/games/dir", timeout=timeout, json={"dir": directory}).json()

    def games_part(self, name: str, timeout: float = 30) -> dict:
        """Envoi partiel du jeu → {part_size, installed, size}."""
        return self._games("GET", "/v1/games/part", timeout=timeout, params={"name": name}).json()

    def games_put(self, name: str, offset: int, body, length: int, total: int) -> dict:
        """Un bloc de l'image à partir de `offset` ; `body` : itérable d'octets de `length` octets.
        → {part_size}."""
        headers = {"Content-Type": "application/octet-stream", "Content-Length": str(length),
                   "X-Wsq-Total-Size": str(total)}
        return self._games("PUT", "/v1/games/file", timeout=3600, headers=headers, content=body,
                           params={"name": name, "offset": str(offset)}).json()

    def games_commit(self, name: str, size: int, sha256: str) -> dict:
        """Valide l'envoi (taille et empreinte) → {name, size}."""
        return self._games("POST", "/v1/games/commit", timeout=3600,
                           json={"name": name, "size": size, "sha256": sha256}).json()

    def games_delete(self, name: str, timeout: float = 600) -> dict:
        """Désinstalle le jeu → {removed}. 409 : jeu monté ou en cours."""
        return self._games("DELETE", "/v1/games/file", timeout=timeout,
                           conflict="jeu monté ou en cours : suppression refusée",
                           params={"name": name}).json()

    def games_rename(self, src: str, dst: str, folder: bool, timeout: float = 120) -> dict:
        """Renomme le jeu installé (image, ou dossier `.pc`) et son contexte →
        {renamed, moved, from_key, to_key}. 400 : nom refusé ; 409 : le détail de l'agent est gardé
        (« jeu monté ou en cours », « envoi en cours », « cible déjà présente », « contexte déjà présent
        sous la nouvelle clé ») ; 500 : copie illisible."""
        return self._games("POST", "/v1/games/rename", timeout=timeout, typed_conflict=True,
                           json={"from": src, "to": dst, "folder": folder}).json()

    # ---------------------------------------------------------- Steam (agent v20)
    # Routes /v1/steam* (services/steam.py) : raccourcis et images des jeux installés. Un agent plus
    # ancien répond 404 sans détail : OLD_AGENT_MESSAGE.

    def steam(self, timeout: float = 30) -> dict:
        """{present, running, playing, restarting, relaunch, managed_by, error,
        shortcuts:[{name, title, appid, pending, art}]}."""
        return self._games("GET", "/v1/steam", timeout=timeout).json()

    def steam_add(self, name: str, title: str) -> dict:
        """Ajoute le jeu installé à Steam → {appid, state: done | pending}."""
        return self._games("POST", "/v1/steam/shortcut", timeout=30, json={"name": name, "title": title}).json()

    def steam_art(self, name: str, kind: str, data: bytes) -> dict:
        """Pose une image (PNG ou JPEG) d'un jeu présent dans Steam → {state}."""
        return self._games("PUT", "/v1/steam/art", timeout=120, params={"name": name, "kind": kind}, content=data,
                           headers={"Content-Type": "application/octet-stream"}).json()

    def steam_remove(self, name: str) -> dict:
        """Retire le raccourci et ses images → {removed, state}."""
        return self._games("DELETE", "/v1/steam/shortcut", timeout=30, params={"name": name}).json()

    def steam_restart(self) -> dict:
        """Ferme Steam, fait les demandes en attente, le laisse revenir → {closed, relaunch, managed_by}."""
        return self._games("POST", "/v1/steam/restart", timeout=90).json()

    # ---------------------------------------------------------- réglages communs
    # Routes /v1/config* (services/machine_config.py) : fichiers ~/.config/wsquashfs/ du client.
    # Un agent plus ancien répond 404 (sans détail) : sa mise à jour est demandée.

    def config(self, timeout: float = 30) -> dict:
        """GET /v1/config → {gpu, defaults:{path,text,sha}, optiscaler:{installed,version,template,
        overrides:{path,text,sha}}, env, hardware?}. `hardware` (matériel détaillé : cartes, modèle
        de machine, fsync, composants) n'existe que depuis l'agent 13 ; absent sur les agents 12 et
        plus anciens, qui ne l'envoient pas."""
        return self._config_request("GET", "/v1/config", timeout=timeout).json()

    def config_defaults_put(self, text: str, base_sha: str | None) -> dict:
        """Écrit defaults.autorun (texte vide : fichier supprimé) → {sha}. ConfigConflict si changé."""
        return self._config_request("PUT", "/v1/config/defaults", timeout=30,
                                    json={"text": text, "base_sha": base_sha}).json()

    def config_optiscaler_put(self, text: str, base_sha: str | None) -> dict:
        """Écrit le modèle partiel optiscaler.ini (texte vide : fichier supprimé) → {sha}."""
        return self._config_request("PUT", "/v1/config/optiscaler", timeout=30,
                                    json={"text": text, "base_sha": base_sha}).json()

    def _config_request(self, method: str, path: str, *, timeout: float, **kwargs) -> httpx.Response:
        # Délai de connexion court : un client éteint ou en veille (souvent : Steam Deck) ne répond pas du
        # tout, la page Configuration ne doit pas l'attendre ; allumé, il répond en moins d'une seconde.
        try:
            response = self.client.request(method, path, headers=self._head(),
                                           timeout=httpx.Timeout(timeout, connect=CONFIG_CONNECT), **kwargs)
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc
        if response.status_code >= 400:
            raise self._config_error(response)
        return response

    def _config_error(self, response: httpx.Response) -> ManagerError:
        if response.status_code == 401:
            return ManagerError(TOKEN_REFUSED)
        _, detail = _error_body(response)
        if _old_agent(response, detail):
            return ManagerError(CONFIG_OLD_MESSAGE)
        if response.status_code == 409:
            return ConfigConflict(detail or "fichier modifié entre-temps : recharger")
        return ManagerError(detail or response.text[:200] or f"erreur {response.status_code}")
