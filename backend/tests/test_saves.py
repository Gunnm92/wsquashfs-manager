"""Manager de sauvegardes : machines (association, icônes), manager (rotation), pull, push,
push_from, suppression (machines, manager), états (taille, suggestion), tâche et API.

De faux wsquashfs-agent tournent dans des threads, en HTTPS avec un certificat
auto-signé par machine (test ignoré sans openssl). Ils gardent les sauvegardes
en mémoire et journalisent chaque requête (en-tête X-Wsq-Machine, corps).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import background, deps, library_index, machines, main
from app.config import (
    Settings,
    get_settings,
    save_machine_url,
    save_saves_machines,
    save_saves_order,
    saves_client_id,
    saves_machines,
    set_saves_machine_field,
)
from app.models import Task
from app.services import (
    clients,
    machine_api,
    saves,
    saves_actions,
    saves_keys,
    saves_measure,
    saves_status,
    saves_store,
    saves_sync,
)
from app.services.agent import (
    OLD_AGENT_MESSAGE,
    AgentHost,
    AgentProbeError,
    SavesBusy,
    agent_cert_path,
    fingerprint_pem,
)
from app.services.errors import ManagerError
from app.services.jobs import Job
from app.services.tasks import TaskQueue
from tests import contract_check as cc
from tests.save_tars import save_tar

TOKEN = "jeton-saves"                 # jeton durable de l'agent (rendu par /v1/pair, jamais dans un code)
SECRET = "secret-du-code"             # secret d'un code d'association : usage unique


def fp_of(data: bytes) -> str:
    return "F" + hashlib.sha256(data).hexdigest()[:12].upper()


def make_cert(tmp: Path) -> tuple[Path, Path]:
    tmp.mkdir(parents=True, exist_ok=True)
    cert, key = tmp / "cert.pem", tmp / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-keyout", str(key), "-out", str(cert), "-days", "2", "-subj", "/CN=test",
                    "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cert, key


def pair_reply(st: dict, headers) -> tuple[int, dict | None]:
    """Faux agent version 7, POST /v1/pair : le secret du code s'échange une seule fois
    contre le jeton durable, lié à l'identifiant X-Wsq-Machine de l'association."""
    st["pairs"].append({"auth": headers.get("Authorization"), "machine": headers.get("X-Wsq-Machine")})
    if st["old_pair"]:
        return 404, None                                   # agent version 6 : pas de route
    if headers.get("Authorization") != f"Bearer {st['secret']}" or not st["pair_open"]:
        return 401, {"detail": "code d'association expiré ou déjà utilisé : relancer --pair"}
    if not headers.get("X-Wsq-Machine"):
        return 400, {"detail": "identifiant de machine absent"}
    st["pair_open"] = False
    st["bound"] = headers.get("X-Wsq-Machine")
    return 200, {"token": st["token"], "host": st["host"], "version": "7"}


def auth_ok(st: dict, headers) -> bool:
    """Jeton durable, et identifiant lié à l'association (agent version 7)."""
    if headers.get("Authorization") != f"Bearer {st['token']}":
        return False
    return st["bound"] is None or headers.get("X-Wsq-Machine") == st["bound"]


class SavesAgent(BaseHTTPRequestHandler):
    """Faux agent : `st` (propre à chaque serveur) porte l'état et le journal."""

    protocol_version = "HTTP/1.0"
    st: ClassVar[dict] = {}

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="application/json", headers=None, contract=True):
        # Le faux agent ne doit pas pouvoir diverger du vrai : chaque réponse est contrôlée (contrat).
        # contract=False : panne injectée par un test (réponse que le vrai agent ne rend pas).
        if contract:
            cc.record(cc.check_response(self.command, self.path, code, {"content-type": ctype, **(headers or {})}, body))
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _record(self, method: str, path: str, **extra):
        self.st["log"].append({"method": method, "path": path,
                               "machine": self.headers.get("X-Wsq-Machine"), **extra})

    def _measure(self, name: str, game: dict) -> dict:
        """game_size, game_newest, game_content (agent 21) : mesure donnée par le test, sinon celle de
        l'archive si elle est lisible ; rien pour un agent plus ancien."""
        if int(self.st["version"]) < 21 or game.get("gone"):
            return {}
        given = self.st["measures"].get(name)
        if given is None:
            with tempfile.NamedTemporaryFile(suffix=".tar.gz") as f:
                f.write(game["data"])
                f.flush()
                found = saves_measure.measure_archive(Path(f.name))
            given = (found.size, found.newest, found.content) if found else None
        if given is None:
            return {}
        return {"game_size": given[0], "game_newest": given[1], "game_content": given[2]}

    def _auth(self) -> bool:
        if not auth_ok(self.st, self.headers):
            self._send(401, b'{"detail":"jeton refuse"}')
            return False
        return True

    def do_GET(self):
        url = urlsplit(self.path)
        self._record("GET", url.path)
        cc.record(cc.check_request(self.command, self.path, self.headers))
        if not self._auth():
            return
        if url.path == "/v1/info":
            if self.st["info_fail"]:
                return self._send(500, b'{"detail":"info indisponible"}', contract=False)
            # Tous les champs du vrai agent (contrat) : un agent plus ancien en a moins, mais le faux
            # agent suit celui de la version courante ; manager_ui absent si le test le demande.
            info = {"version": self.st["version"], "host": self.st["host"], "user": "arcade",
                    "launcher": "/usr/bin/wsquashfs-launcher", "roms": ["/home/arcade/roms"],
                    "session_process": "emulationstation", "os": self.st["os"],
                    "games_dir": "/home/arcade/Games", "games_dir_set": False, "auto": self.st["auto"],
                    "manager": self.st["manager_fp"], "manager_ui": self.st["manager_ui"] or "",
                    "build": "", "playing": [], "controllers": []}
            if self.st["manager_ui"] is None:
                del info["manager_ui"]
            # sans manager_ui : agent d'avant la version 10, hors du contrat courant
            return self._send(200, json.dumps(info).encode(), contract=self.st["manager_ui"] is not None)
        if url.path == "/v1/saves/list":
            if self.st.get("no_saves_routes"):         # agent v2 : route inconnue du routeur Go
                return self._send(404, b"404 page not found\n", ctype="text/plain; charset=utf-8")
            games = [{"name": name, "fingerprint": "" if g.get("gone") else fp_of(g["data"]),
                      "newest": g["newest"], "size": g["size"], "state": self.st.get("states", {}).get(name, ""),
                      "content": self.st["contents"].get(name, ""),
                      **self._measure(name, g),
                      **({"label": self.st["labels"][name]} if name in self.st["labels"] else {}),
                      **({"appid": self.st["appids"][name]} if name in self.st["appids"] else {}),
                      **({"dir": self.st["dirpaths"][name]} if name in self.st["dirpaths"] else {})}
                     for name, g in sorted(self.st["games"].items())]
            return self._send(200, json.dumps({"games": games}).encode())
        if url.path == "/v1/saves/dirs":
            if self.st["no_dirs"]:                      # agent v7 : route inconnue du routeur Go
                return self._send(404, b"404 page not found\n", ctype="text/plain; charset=utf-8")
            return self._send(200, json.dumps({"dirs": self.st["dirs"], "eden": ""}).encode())
        if url.path == "/v1/saves/tar":
            game = parse_qs(url.query).get("game", [""])[0]
            if game in self.st["busy"]:
                return self._send(409, b'{"detail":"jeu en cours"}')
            if game not in self.st["games"]:
                return self._send(404, b'{"detail":"aucune sauvegarde"}')
            entry = self.st["games"][game]
            headers = {"X-Wsq-Fingerprint": fp_of(entry["data"])}
            if entry.get("profile"):
                headers["X-Wsq-Profile"] = entry["profile"]
            return self._send(200, entry["data"], "application/gzip", headers)
        self._send(404, b'{"detail":"route inconnue"}')

    def do_PUT(self):
        url = urlsplit(self.path)
        if url.path == "/v1/saves/manager":
            self._record("PUT", url.path)
            if not self._auth():
                return
            if self.st["no_manager"]:                   # agent sans la déclaration du manager
                return self._send(404, b"404 page not found\n", ctype="text/plain; charset=utf-8")
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            cc.record(cc.check_request(self.command, self.path, self.headers, raw))
            body = json.loads(raw or b"{}")
            self.st["manager"] = body
            self.st["manager_fp"] = body.get("fingerprint", "")
            if self.st["manager_ui"] is not None:      # agent qui rend manager_ui dans /v1/info
                self.st["manager_ui"] = body.get("ui", "")
            return self._send(200, json.dumps({"manager": body.get("fingerprint", "").upper(),
                                               "auto": self.st["auto"]}).encode())
        if url.path == "/v1/saves/dirs":
            self._record("PUT", url.path)
            if not self._auth():
                return
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            cc.record(cc.check_request(self.command, self.path, self.headers, raw))
            body = json.loads(raw or b"{}")
            if str(body.get("path", "")).startswith(("/", "..")):      # hors du HOME de la machine
                return self._send(400, b'{"detail":"le dossier doit etre un sous-dossier de HOME"}')
            self.st["dirs"] = [d for d in self.st["dirs"] if d["name"] != body["name"]] + [
                {"name": body["name"], "path": body["path"]}]
            return self._send(200, json.dumps({"dirs": self.st["dirs"], "eden": ""}).encode())
        game = parse_qs(url.query).get("game", [""])[0]
        profile = self.headers.get("X-Wsq-Profile")
        self._record("PUT", url.path, game=game, profile=profile, dir=self.headers.get("X-Wsq-Dir"))
        if not self._auth():
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        cc.record(cc.check_request(self.command, self.path, self.headers, body))
        if game in self.st["busy"]:
            return self._send(409, b'{"detail":"jeu en cours"}')
        if length > self.st.get("max", 1 << 30):
            return self._send(413, b'{"detail":"archive trop volumineuse"}')
        if not body.startswith((b"GZ", b"\x1f\x8b")):
            return self._send(400, b'{"detail":"archive refusee"}')
        previous = self.st["games"].get(game)
        archived = previous is not None and fp_of(previous["data"]) != fp_of(body)
        self.st["games"][game] = {"data": body, "profile": profile, "newest": self.st.get("now", 1000),
                                  "size": len(body)}
        self.st["archived"] += [game] if archived else []
        self._send(200, json.dumps({"fingerprint": fp_of(body),
                                               "archived": f"/saves/backups/{game}.tar.gz" if archived else ""}).encode())

    def do_DELETE(self):
        url = urlsplit(self.path)
        game = parse_qs(url.query).get("game", [""])[0]
        self._record("DELETE", url.path, game=game)
        cc.record(cc.check_request(self.command, self.path, self.headers))
        if not self._auth():
            return
        if url.path == "/v1/saves/dirs":
            name = parse_qs(url.query).get("name", [""])[0]
            if all(d["name"] != name for d in self.st["dirs"]):
                return self._send(404, b'{"detail":"dossier inconnu"}')
            self.st["dirs"] = [d for d in self.st["dirs"] if d["name"] != name]
            return self._send(200, json.dumps({"dirs": self.st["dirs"], "eden": ""}).encode())
        if url.path != "/v1/saves/tar":
            return self._send(404, b'{"detail":"route inconnue"}')
        if self.st["old_status"]:                       # agent plus ancien : route absente
            # routeur Go : réponse texte, sans « detail »
            return self._send(self.st["old_status"], b"route inconnue\n", ctype="text/plain; charset=utf-8")
        if game in self.st["busy"]:
            return self._send(409, b'{"detail":"jeu en cours"}')
        # discard=1 (agent 16) : suppression définitive, pas d'archive de sécurité, `dropped` rendu.
        # Un agent plus ancien ignore le paramètre (pas de `dropped`).
        discard = parse_qs(url.query).get("discard", [""])[0] == "1" and int(self.st["version"]) >= 16
        if discard:
            self.st["log"][-1]["discard"] = True
        dropped = {"dropped": self.st.get("drop", 0)} if discard else {}
        if game not in self.st["games"]:
            return self._send(200, json.dumps({"archived": "", "removed": 0, **dropped}).encode())
        del self.st["games"][game]
        self.st["deleted"].append(game)
        archived = "" if discard else f"/saves/archive/{game}"
        self._send(200, json.dumps({"archived": archived, "removed": 1, **dropped}).encode())

    def do_POST(self):
        url = urlsplit(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        body = json.loads(raw or b"{}")
        self._record("POST", url.path, body=body)
        cc.record(cc.check_request(self.command, self.path, self.headers, raw))
        if url.path == "/v1/pair":
            code, payload = pair_reply(self.st, self.headers)
            if payload is None:
                return self._send(code, b"404 page not found\n", "text/plain; charset=utf-8")
            return self._send(code, json.dumps(payload).encode())
        if not self._auth():
            return
        if url.path == "/v1/saves/state":
            if body.get("game") in self.st["conflict"]:
                return self._send(409, b'{"detail":"machine modifiee entre-temps"}')
            return self._send(200, json.dumps({"fingerprint": body.get("fingerprint", "")}).encode())
        self._send(404, b'{"detail":"route inconnue"}')


def fake_game(spec: tuple) -> dict:
    """Jeu d'un faux agent : (données, profil, newest) ou (données, profil, newest, taille).
    Sans taille, la taille est celle des données."""
    data, profile, newest, *rest = spec
    return {"data": data, "profile": profile, "newest": newest,
            "size": rest[0] if rest else len(data)}


@pytest.fixture
def agents(tmp_path):
    """Fabrique de faux agents (un par machine) ; arrêtés à la fin du test.
    `os_name` : système renvoyé par /v1/info ; `info_fail` : /v1/info en erreur ;
    `old_status` : code de réponse de DELETE /v1/saves/tar (agent plus ancien : 404 ou 405) ;
    `secret` : secret du code d'association ; `old_pair` : agent sans /v1/pair (version 6) ;
    `version` : version annoncée par /v1/info ; `auto` : synchro automatique activée ;
    `no_manager` : agent sans PUT /v1/saves/manager (avant la version 9) ; `appids` : numéro Steam
    de chaque jeu dans la liste (agent 17)."""
    if not shutil.which("openssl"):
        pytest.skip("openssl absent")
    servers = []

    def make(host: str, games=None, busy=(), conflict=(), now=1000, token=TOKEN, cert_dir=None,
             os_name="linux", info_fail=False, old_status=None, no_saves_routes=False,
             secret=SECRET, old_pair=False, labels=None, dirs=None, no_dirs=False, dirpaths=None,
             version="4", auto=False, no_manager=False, contents=None, appids=None, measures=None):
        cert, key = make_cert(tmp_path / (cert_dir or host))
        st = {"host": host, "token": token, "busy": set(busy), "conflict": set(conflict),
              "now": now, "archived": [], "log": [], "os": os_name, "info_fail": info_fail,
              "old_status": old_status, "deleted": [], "no_saves_routes": no_saves_routes,
              "secret": secret, "pair_open": True, "old_pair": old_pair, "pairs": [], "bound": None,
              "labels": dict(labels or {}), "dirs": list(dirs or []), "no_dirs": no_dirs,
              "dirpaths": dict(dirpaths or {}), "contents": dict(contents or {}), "appids": dict(appids or {}),
              "measures": dict(measures or {}), "version": version, "auto": auto, "no_manager": no_manager, "manager": None, "manager_fp": "", "manager_ui": None,
              "games": {name: fake_game(spec) for name, spec in (games or {}).items()}}
        handler = type("H", (SavesAgent,), {"st": st})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert), str(key))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        pem = cert.read_text()
        return {"url": f"https://127.0.0.1:{server.server_address[1]}", "port": server.server_address[1],
                "pem": pem, "fp": fingerprint_pem(pem).replace(":", ""), "st": st, "host": host}

    yield make
    for server in servers:
        server.shutdown()
        server.server_close()
    assert not (found := cc.take_violations()), found    # le faux agent a divergé du contrat


def make_settings(tmp: Path, **kw) -> Settings:
    # Pas de serveur pour les machines dans les tests (machine_port 0)
    kw.setdefault("machine_port", 0)
    settings = Settings(state_dir=tmp / "state", runtime_config_file=tmp / "config.json", **kw)
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    return settings


def associate(settings: Settings, agent: dict) -> dict:
    """Association avec un code neuf (`wsquashfs-launcher --pair` relancé sur la machine)."""
    agent["st"]["pair_open"] = True
    return clients.add_machine(settings, f"wsq://{SECRET}@127.0.0.1:{agent['port']}#{agent['fp']}")


def refused(settings: Settings, code: str) -> AgentProbeError:
    """Association refusée : l'exception (avec son code HTTP et son message)."""
    with pytest.raises(AgentProbeError) as info:
        clients.add_machine(settings, code)
    return info.value


def machine_ids(settings: Settings) -> dict[str, str]:
    """Nom → identifiant des machines enregistrées."""
    return {m["name"]: m["id"] for m in clients.machine_rows(settings)}


def gz(text: str) -> bytes:
    return b"GZ" + text.encode()


def part_with(settings: Settings, game: str, data: bytes) -> Path:
    d = saves_store.reserve_dir(settings, game)
    d.mkdir(parents=True, exist_ok=True)
    part = d / "test.part"
    part.write_bytes(data)
    return part


# ------------------------------------------------------------------ noms et configuration

def test_game_names_are_derived_like_the_image_stem():
    assert saves.game_name("Jeu.wsquashfs") == "Jeu"
    assert saves.game_name("Jeu.PC.wsquashfs") == "Jeu"
    assert saves.game_name("Jeu.pc") == "Jeu"
    assert saves.game_name("Jeu Deux.wsquashfs") == "Jeu Deux"


@pytest.mark.parametrize("name", ["../x", "a/b", "a\\b", ".cache", "", "a..b", "x\x00y", "x" * 201])
def test_invalid_game_names_are_refused(name):
    assert not saves.valid_game(name)
    with pytest.raises(ManagerError, match="nom de jeu invalide"):
        saves.check_game(name)


def test_client_id_is_created_once(tmp_path):
    settings = make_settings(tmp_path)
    first = saves_client_id(settings)
    assert len(first) == 32 and saves_client_id(settings) == first
    assert json.loads((tmp_path / "config.json").read_text())["saves_client_id"] == first


# ------------------------------------------------------------------ association

def test_association_names_the_machine_and_hides_secrets(agents, tmp_path):
    steambox = agents("steambox")
    settings = make_settings(tmp_path)
    added = associate(settings, steambox)
    assert added["name"] == "steambox" and added["replaced"] is False
    rows = clients.machine_rows(settings)
    assert [r["name"] for r in rows] == ["steambox"]
    text = json.dumps({"added": added, "rows": rows})
    assert TOKEN not in text and "BEGIN CERTIFICATE" not in text
    assert set(rows[0]) == {"id", "name", "url", "fingerprint", "kind", "removable", "icon", "manager_url"}
    assert rows[0]["icon"] is None                       # pas d'icône choisie : détection


def test_same_fingerprint_or_same_url_replaces(agents, tmp_path):
    steambox = agents("steambox")
    settings = make_settings(tmp_path)
    first = associate(settings, steambox)
    again = associate(settings, steambox)
    assert again["replaced"] is True and again["id"] == first["id"]
    assert len(saves_machines(settings)) == 1
    # même adresse, autre certificat (agent réinstallé) : remplacement, identifiant gardé
    machines = saves_machines(settings)
    machines[0]["pem"] = agents("autre", cert_dir="autre")["pem"]
    save_saves_machines(settings, machines)
    third = associate(settings, steambox)
    assert third["replaced"] is True and third["id"] == first["id"] and len(saves_machines(settings)) == 1


def test_wrong_fingerprint_or_secret_is_refused(agents, tmp_path):
    steambox = agents("steambox")
    settings = make_settings(tmp_path)
    with pytest.raises(ManagerError, match="ne correspond pas"):
        clients.add_machine(settings, f"wsq://{SECRET}@127.0.0.1:{steambox['port']}#{'AB' * 32}")
    bad = agents("refusee", secret="autre-code")
    assert refused(settings, f"wsq://{SECRET}@127.0.0.1:{bad['port']}#{bad['fp']}").status == 422
    assert saves_machines(settings) == []


def test_wrong_fingerprint_is_refused_before_the_secret_is_sent(agents, tmp_path):
    steambox = agents("steambox")
    settings = make_settings(tmp_path)
    with pytest.raises(ManagerError, match="ne correspond pas"):
        clients.add_machine(settings, f"wsq://{SECRET}@127.0.0.1:{steambox['port']}#{'AB' * 32}")
    assert steambox["st"]["pairs"] == [] and steambox["st"]["log"] == []      # rien n'est parti
    assert saves_machines(settings) == []


def test_association_stores_the_durable_token_never_the_secret(agents, tmp_path):
    steambox = agents("steambox")
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    machine = saves_machines(settings)[0]
    assert machine["token"] == TOKEN and SECRET not in json.dumps(machine)
    assert SECRET not in (tmp_path / "config.json").read_text()
    assert steambox["st"]["pairs"] == [{"auth": f"Bearer {SECRET}", "machine": saves_client_id(settings)}]


def test_used_code_is_refused_and_nothing_changes(agents, tmp_path):
    steambox = agents("steambox")
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    before = saves_machines(settings)
    error = refused(settings, f"wsq://{SECRET}@127.0.0.1:{steambox['port']}#{steambox['fp']}")
    assert error.status == 422 and "expiré ou déjà utilisé" in str(error) and "--pair" in str(error)
    assert saves_machines(settings) == before                  # rien d'enregistré à la place


def test_old_agent_gets_the_update_message(agents, tmp_path):
    old = agents("vieux", old_pair=True)
    settings = make_settings(tmp_path)
    error = refused(settings, f"wsq://{SECRET}@127.0.0.1:{old['port']}#{old['fp']}")
    assert error.status == 422 and str(error) == OLD_AGENT_MESSAGE
    assert saves_machines(settings) == []


def test_unreachable_agent_at_association(tmp_path):
    settings = make_settings(tmp_path)
    error = refused(settings, f"wsq://{SECRET}@127.0.0.1:1#{'AB' * 32}")
    assert error.status == 502 and saves_machines(settings) == []


def test_game_host_listed_first_unless_same_url(agents, tmp_path):
    host = agents("sb-agent")
    settings = make_settings(tmp_path, game_host="agent", agent_url=host["url"], agent_token=TOKEN)
    (settings.state_dir / "agent-cert.pem").write_text(host["pem"])
    rows = clients.machine_rows(settings)
    assert rows[0]["id"] == "game-host" and rows[0]["removable"] is False
    assert rows[0]["fingerprint"] == fingerprint_pem(host["pem"])
    with pytest.raises(ValueError, match="non supprimable"):
        clients.remove_machine(settings, "game-host")
    # la même adresse enregistrée dans la liste : elle remplace la ligne d'office
    associate(settings, host)
    rows = clients.machine_rows(settings)
    assert [r["id"] for r in rows] != ["game-host"] and len(rows) == 1


def test_remove_machine(agents, tmp_path):
    steambox = agents("steambox")
    settings = make_settings(tmp_path)
    added = associate(settings, steambox)
    clients.remove_machine(settings, added["id"])
    assert saves_machines(settings) == []
    with pytest.raises(KeyError):
        clients.remove_machine(settings, added["id"])


# ------------------------------------------------------------------ client (AgentHost)

def test_requests_carry_the_client_identifier(agents, tmp_path):
    steambox = agents("steambox", games={"Jeu": (gz("a"), "wine", 5)})
    settings = make_settings(tmp_path)
    host = AgentHost(settings, 10, pem=steambox["pem"], url=steambox["url"], token=TOKEN, client_id="cafe" * 8)
    assert host.saves_list()[0]["name"] == "Jeu"
    host.saves_ack("Jeu", "FX")
    assert [e["machine"] for e in steambox["st"]["log"]] == ["cafe" * 8, "cafe" * 8]


def test_busy_game_raises_savesbusy(agents, tmp_path):
    steambox = agents("steambox", games={"Jeu": (gz("a"), None, 5)}, busy={"Jeu"})
    host = AgentHost(make_settings(tmp_path), 10, pem=steambox["pem"], url=steambox["url"], token=TOKEN)
    with pytest.raises(SavesBusy, match="jeu en cours"):
        host.saves_get("Jeu", tmp_path / "x.part")


def test_saves_errors_are_clear(agents, tmp_path):
    steambox = agents("steambox")
    settings = make_settings(tmp_path)
    bad_token = AgentHost(settings, 10, pem=steambox["pem"], url=steambox["url"], token="faux")
    with pytest.raises(ManagerError, match="jeton refusé : refaire l'association"):
        bad_token.saves_list()
    other = agents("autre", cert_dir="autre-cert")
    wrong_cert = AgentHost(settings, 10, pem=other["pem"], url=steambox["url"], token=TOKEN)
    with pytest.raises(ManagerError, match="certificat du client différent"):
        wrong_cert.saves_list()
    closed = AgentHost(settings, 2, pem=steambox["pem"], url="https://127.0.0.1:1", token=TOKEN)
    with pytest.raises(ManagerError, match="injoignable"):
        closed.saves_list()


# ------------------------------------------------------------------ réserve

def test_store_writes_current_and_meta(tmp_path):
    settings = make_settings(tmp_path)
    part = part_with(settings, "jeu", gz("v1"))
    meta = saves_store.store(settings, "jeu", part, fingerprint="F1", newest=42, size=1234,
                       profile="wine-tkg", source="steambox")
    d = saves_store.reserve_dir(settings, "jeu")
    assert (d / "current.tar.gz").read_bytes() == gz("v1") and not part.exists()
    stored = json.loads((d / "meta.json").read_text())
    assert stored == meta and stored["fingerprint"] == "F1" and stored["newest"] == 42
    assert stored["size"] == 1234
    assert stored["source"] == "steambox" and stored["profile"] == "wine-tkg"
    assert stored["fetched_at"].endswith("+00:00")
    assert saves_store.reserve_games(settings) == ["jeu"]


def test_rotation_keeps_the_three_most_recent_versions(tmp_path):
    settings = make_settings(tmp_path)
    versions = [gz(f"v{i}") for i in range(5)]
    for i, data in enumerate(versions):
        part = part_with(settings, "jeu", data)
        saves_store.store(settings, "jeu", part, fingerprint=fp_of(data), newest=i, size=len(data), profile=None,
                    source="s")
    d = saves_store.reserve_dir(settings, "jeu")
    archived = saves_store.archives(settings, "jeu")
    assert len(archived) == 3
    assert [(d / f"{name}.tar.gz").read_bytes() for name in archived] == [versions[3], versions[2], versions[1]]
    assert all((d / f"{name}.json").is_file() for name in archived)
    assert (d / "current.tar.gz").read_bytes() == versions[4]
    assert json.loads((d / "meta.json").read_text())["fingerprint"] == fp_of(versions[4])


def test_same_version_is_not_archived(tmp_path):
    settings = make_settings(tmp_path)
    data = gz("same")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint="F", newest=1,
                size=1, profile=None, source="s")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint="F", newest=2,
                size=1, profile=None, source="s")
    assert saves_store.archives(settings, "jeu") == []
    assert saves_store.reserve_meta(settings, "jeu")["newest"] == 2


def test_store_refuses_invalid_game_name(tmp_path):
    settings = make_settings(tmp_path)
    part = tmp_path / "x.part"
    part.write_bytes(gz("x"))
    with pytest.raises(ManagerError, match="nom de jeu invalide"):
        saves_store.store(settings, "../evasion", part, fingerprint="F", newest=1, size=1, profile=None, source="s")
    assert not (settings.state_dir / "evasion").exists()


# ------------------------------------------------------------------ pull

def test_pull_stores_each_game_and_acks(agents, tmp_path):
    steambox = agents("steambox", games={"Alpha": (gz("a"), "wine-tkg", 300, 4096),
                                         "Beta": (gz("b"), None, 200)})
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    source = machine_ids(settings)["steambox"]
    result = saves_sync.pull(settings, source, None)
    assert [r["game"] for r in result["results"]] == ["alpha", "beta"]          # rangés sous leur clé
    assert all(r["ok"] for r in result["results"])
    assert saves_store.reserve_dir(settings, "alpha").joinpath("current.tar.gz").read_bytes() == gz("a")
    assert saves_store.reserve_meta(settings, "alpha")["newest"] == 300
    assert saves_store.reserve_meta(settings, "alpha")["size"] == 4096          # taille de la liste, gardée
    assert saves_store.reserve_meta(settings, "beta")["size"] == len(gz("b"))   # à défaut, celle des données
    assert saves_store.reserve_meta(settings, "alpha")["source"] == "steambox"
    assert saves_store.reserve_meta(settings, "alpha")["name"] == "Alpha"       # nom donné par le client noté
    acks = [e for e in steambox["st"]["log"] if e["path"] == "/v1/saves/state"]
    assert [a["body"] for a in acks] == [{"game": "Alpha", "fingerprint": fp_of(gz("a"))},
                                         {"game": "Beta", "fingerprint": fp_of(gz("b"))}]
    saves_calls = [e for e in steambox["st"]["log"] if e["path"].startswith("/v1/saves")]
    assert {e["machine"] for e in saves_calls} == {saves_client_id(settings)}


def test_pull_reports_busy_and_missing_games_per_game(agents, tmp_path):
    steambox = agents("steambox", games={"Alpha": (gz("a"), None, 1)}, busy={"Occupe"})
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    source = machine_ids(settings)["steambox"]
    steambox["st"]["games"]["Occupe"] = fake_game((gz("o"), None, 2))
    result = saves_sync.pull(settings, source, ["Alpha", "Occupe", "Absent"])
    by_game = {r["game"]: r for r in result["results"]}
    assert by_game["alpha"]["ok"] is True
    assert by_game["occupe"]["ok"] is False and "jeu en cours" in by_game["occupe"]["message"]
    assert by_game["absent"]["ok"] is False and "aucune sauvegarde" in by_game["absent"]["message"]
    assert saves_store.reserve_meta(settings, "occupe") is None


# ------------------------------------------------------------------ push

def test_push_to_two_targets_one_busy(agents, tmp_path):
    a = agents("a-machine")
    b = agents("b-machine", busy={"Jeu"})
    settings = make_settings(tmp_path)
    associate(settings, a)
    associate(settings, b)
    ids = machine_ids(settings)
    data = gz("reserve")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint=fp_of(data), newest=9,
                size=len(data), profile="proton", source="x", identity={"name": "Jeu"})
    result = saves_sync.push(settings, [ids["a-machine"], ids["b-machine"]], ["Jeu"])
    by_machine = {r["machine"]: r for r in result["results"]}
    assert by_machine["a-machine"]["ok"] is True and by_machine["a-machine"]["archived"] is False
    assert by_machine["b-machine"]["ok"] is False and "jeu en cours" in by_machine["b-machine"]["message"]
    put = next(e for e in a["st"]["log"] if e["method"] == "PUT")
    assert put["machine"] == saves_client_id(settings) and put["profile"] == "proton"
    assert a["st"]["games"]["Jeu"]["data"] == data
    assert [e["body"] for e in a["st"]["log"] if e["path"] == "/v1/saves/state"] == [
        {"game": "Jeu", "fingerprint": fp_of(data)}]


def test_push_archives_on_target_when_it_changed(agents, tmp_path):
    a = agents("a-machine", games={"Jeu": (gz("ancien"), None, 1)})
    settings = make_settings(tmp_path)
    associate(settings, a)
    data = gz("nouveau")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint=fp_of(data), newest=9,
                size=len(data), profile=None, source="x")
    result = saves_sync.push(settings, [machine_ids(settings)["a-machine"]], ["Jeu"])
    assert result["results"][0]["archived"] is True and a["st"]["archived"] == ["Jeu"]


def test_push_from_pulls_then_pushes_what_was_received(agents, tmp_path):
    source = agents("source", games={"G1": (gz("g1"), None, 500), "G2": (gz("g2"), None, 400)})
    a = agents("cible-a")
    b = agents("cible-b", busy={"G2"})
    settings = make_settings(tmp_path)
    associate(settings, source)
    associate(settings, a)
    associate(settings, b)
    ids = machine_ids(settings)
    result = saves_sync.push_from(settings, ids["source"], [ids["cible-a"], ids["cible-b"]], None)
    assert [r["ok"] for r in result["pull"]["results"]] == [True, True]
    pushed = {(r["game"], r["machine"]): r["ok"] for r in result["push"]["results"]}
    assert pushed == {("g1", "cible-a"): True, ("g1", "cible-b"): True,
                      ("g2", "cible-a"): True, ("g2", "cible-b"): False}
    assert a["st"]["games"]["G2"]["data"] == gz("g2")          # nom d'affichage noté : celui de la source


def test_push_from_sends_nothing_when_pull_failed(agents, tmp_path):
    source = agents("source", busy={"G1"}, games={"G1": (gz("g"), None, 1)})
    a = agents("cible-a")
    settings = make_settings(tmp_path)
    associate(settings, source)
    associate(settings, a)
    ids = machine_ids(settings)
    result = saves_sync.push_from(settings, ids["source"], [ids["cible-a"]], ["G1"])
    assert result["push"] == {"results": []}
    assert not [e for e in a["st"]["log"] if e["method"] == "PUT"]


def test_failed_push_marks_the_task_failed_with_its_result(agents, tmp_path):
    a = agents("a-machine", busy={"Jeu"})
    settings = make_settings(tmp_path)
    associate(settings, a)
    data = gz("r")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint=fp_of(data), newest=1,
                size=len(data), profile=None, source="x", identity={"name": "Jeu"})
    task = Task(id="t1", kind="saves", params={"op": "push", "targets": [machine_ids(settings)["a-machine"]],
                                               "games": ["Jeu"]})
    with pytest.raises(ManagerError, match="1 échec"):
        saves_actions.run_saves(settings, task, Job())
    assert task.params["result"]["results"][0]["ok"] is False


def test_push_auto_takes_each_game_from_its_most_recent_machine(agents, tmp_path):
    # A : la plus récente est m1 ; B : la plus récente est m2 (sources différentes)
    # Tailles égales : la plus récente l'emporte (la taille est testée à part)
    m1 = agents("m1", games={"A": (gz("a-new"), None, 300, 50), "B": (gz("b-old"), None, 100, 50)})
    m2 = agents("m2", games={"B": (gz("b-new"), None, 900, 50)})
    m3 = agents("m3", games={"A": (gz("a-old"), None, 10, 50)})
    settings = make_settings(tmp_path)
    associate(settings, m1)
    associate(settings, m2)
    associate(settings, m3)
    ids = machine_ids(settings)
    result = saves_actions.push_auto(settings, [ids["m1"], ids["m2"], ids["m3"]], None)
    pushed = {(r["game"], r["machine"]): r["ok"] for r in result["push"]["results"]
              if r["machine"] and r["message"].startswith("envoyée")}
    # A part de m1 vers m3 ; B part de m2 vers m1. Les machines sans le jeu (m2 pour A,
    # m3 pour B) ne reçoivent rien : absent n'est pas une différence
    assert pushed == {("a", "m3"): True, ("b", "m1"): True}
    skipped = {(r["game"], r["machine"]) for r in result["push"]["results"] if r["message"].startswith("absente")}
    assert skipped == {("a", "m2"), ("b", "m3")}
    assert m3["st"]["games"]["A"]["data"] == gz("a-new")
    assert m1["st"]["games"]["B"]["data"] == gz("b-new")
    assert "A" not in m2["st"]["games"] and "B" not in m3["st"]["games"]
    # Les sources ne reçoivent rien d'elles-mêmes
    assert not [e for e in m1["st"]["log"] if e["method"] == "PUT" and e["game"] == "A"]
    assert not [e for e in m2["st"]["log"] if e["method"] == "PUT" and e["game"] == "B"]


def test_push_auto_skips_identical_and_reserve_only_games(agents, tmp_path):
    m1 = agents("m1", games={"A": (gz("a-new"), None, 300), "C": (gz("c"), None, 50)})
    m2 = agents("m2", games={"A": (gz("a-old"), None, 10), "C": (gz("c"), None, 40)})
    settings = make_settings(tmp_path)
    associate(settings, m1)
    associate(settings, m2)
    data = gz("reserve")
    saves_store.store(settings, "D", part_with(settings, "D", data), fingerprint=fp_of(data), newest=7,
                size=len(data), profile=None, source="m1")
    ids = machine_ids(settings)
    result = saves_actions.push_auto(settings, [ids["m1"], ids["m2"]], None)
    by_game = {r["game"]: r for r in result["push"]["results"] if not r["machine"]}
    assert by_game["c"]["ok"] is True and by_game["c"]["message"] == "déjà identiques"
    assert by_game["D"]["ok"] is True and by_game["D"]["message"] == "aucun client ne l'a : rien à pousser"
    # Aucun transfert pour C ni D : seul A part de m1 vers m2
    assert not [e for e in m1["st"]["log"] + m2["st"]["log"] if e["method"] == "PUT" and e["game"] in ("C", "D")]
    assert [(r["game"], r["machine"]) for r in result["push"]["results"] if r["machine"]] == [("a", "m2")]
    assert m2["st"]["games"]["A"]["data"] == gz("a-new")


def test_push_auto_reports_a_game_whose_only_target_is_its_source(agents, tmp_path):
    m1 = agents("m1", games={"A": (gz("a-new"), None, 300)})
    m2 = agents("m2", games={"A": (gz("a-old"), None, 10)})
    settings = make_settings(tmp_path)
    associate(settings, m1)
    associate(settings, m2)
    ids = machine_ids(settings)
    result = saves_actions.push_auto(settings, [ids["m1"]], None)
    assert result["push"]["results"] == [{"game": "a", "machine": "", "machine_id": "", "ok": True,
                                          "message": "aucune cible joignable autre que la source",
                                          "archived": None}]
    assert not [e for e in m1["st"]["log"] + m2["st"]["log"] if e["method"] == "PUT"]

def test_push_auto_skips_an_absent_machine_and_an_identical_one(agents, tmp_path):
    m1 = agents("m1", games={"A": (gz("a"), None, 300)})
    m2 = agents("m2", games={"A": (gz("a"), None, 300)})     # même version que m1
    m3 = agents("m3")                                       # joignable, sans le jeu
    settings = make_settings(tmp_path)
    associate(settings, m1)
    associate(settings, m2)
    associate(settings, m3)
    ids = machine_ids(settings)
    result = saves_actions.push_auto(settings, [ids["m2"], ids["m3"]], ["A"])
    # m1 et m2 identiques, m3 sans le jeu : rien à synchroniser
    assert [(r["game"], r["ok"], r["message"]) for r in result["push"]["results"]] == [("a", True, "déjà identiques")]
    assert "A" not in m3["st"]["games"]
    assert not [e for e in m2["st"]["log"] + m3["st"]["log"] if e["method"] == "PUT"]


def test_push_from_an_explicit_source_installs_on_an_absent_machine(agents, tmp_path):
    m1 = agents("m1", games={"A": (gz("a"), None, 300)})
    m2 = agents("m2")                                       # joignable, sans le jeu
    settings = make_settings(tmp_path)
    associate(settings, m1)
    associate(settings, m2)
    ids = machine_ids(settings)
    result = saves_sync.push_from(settings, ids["m1"], [ids["m2"]], ["A"])
    assert [r["ok"] for r in result["push"]["results"]] == [True]
    assert m2["st"]["games"]["A"]["data"] == gz("a")

def test_push_auto_task_result_is_kept_and_reported(agents, tmp_path):
    m1 = agents("m1", games={"A": (gz("a-new"), None, 300)})
    m2 = agents("m2", games={"A": (gz("a-old"), None, 10)}, busy={"A"})
    settings = make_settings(tmp_path)
    associate(settings, m1)
    associate(settings, m2)
    ids = machine_ids(settings)
    task = Task(id="t2", kind="saves", params={"op": "push_auto", "targets": [ids["m1"], ids["m2"]],
                                               "games": None})
    with pytest.raises(ManagerError, match="1 échec"):
        saves_actions.run_saves(settings, task, Job())
    assert task.params["result"]["push"]["results"][0]["ok"] is False


# ------------------------------------------------------------------ états

def test_status_labels_and_one_listing_per_machine(agents, tmp_path):
    m1 = agents("m1", games={"Jeu": (gz("x"), None, 300), "Autre": (gz("q"), None, 5)})
    m2 = agents("m2", games={"Jeu": (gz("y"), None, 200)})
    m3 = agents("m3", games={"Jeu": (gz("z"), None, 250)})
    m4 = agents("m4", games={"Autre": (gz("q"), None, 5)})
    settings = make_settings(tmp_path)
    associate(settings, m1)
    associate(settings, m2)
    associate(settings, m3)
    associate(settings, m4)
    # m1 : même version que m4 pour « Autre » ; m5 : adresse fermée
    save_saves_machines(settings, saves_machines(settings) + [
        {"id": "morte", "name": "morte", "url": "https://127.0.0.1:1", "token": TOKEN,
         "pem": m1["pem"]}])
    status = saves_status.status(settings)
    jeu = next(g for g in status["games"] if g["game"] == "jeu")
    labels = {s["name"]: s["state"] for s in jeu["machines"]}
    # Tailles égales (3 octets) : m1 a la date la plus récente (300), c'est la source suggérée
    assert labels == {"m1": "plus avancée", "m2": "en retard", "m3": "en retard",
                      "m4": "absente", "morte": "injoignable"}
    assert (jeu["check"], jeu["check_by"]) == (False, "")
    assert jeu["label"] == "Jeu"                     # nom donné par les clients (pas d'image)
    autre = next(g for g in status["games"] if g["game"] == "autre")
    # m1 et m4 ont la même version : « identique », même si m2 et m3 ne l'ont pas
    assert {s["name"]: s["state"] for s in autre["machines"]} == {
        "m1": "identique", "m2": "absente", "m3": "absente", "m4": "identique", "morte": "injoignable"}
    assert all(len([e for e in m["st"]["log"] if e["path"] == "/v1/saves/list"]) == 1
               for m in (m1, m2, m3, m4))
    dead = next(s for s in jeu["machines"] if s["name"] == "morte")
    assert dead["message"]
    assert [m["name"] for m in status["machines"] if not m["ok"]] == ["morte"]


def test_status_reports_reserve_and_single_game(agents, tmp_path):
    m1 = agents("m1", games={"Jeu": (gz("x"), None, 300)})
    m2 = agents("m2")                       # joignable, sans le jeu
    settings = make_settings(tmp_path)
    associate(settings, m1)
    associate(settings, m2)
    data = gz("reserve")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint=fp_of(data), newest=7,
                size=777, profile=None, source="m1")
    status = saves_status.status(settings, ["Jeu"])
    assert [g["game"] for g in status["games"]] == ["jeu"]     # nom d'affichage : rattaché à sa clé
    assert status["games"][0]["reserve"]["fingerprint"] == fp_of(data)
    assert status["games"][0]["reserve"]["archives"] == 0
    assert status["games"][0]["reserve"]["size"] == 777
    # seule machine à avoir le jeu : « présente » (rien à comparer) ; sans le jeu : « absente »
    assert {s["name"]: s["state"] for s in status["games"][0]["machines"]} == {"m1": "présente", "m2": "absente"}
    assert status["games"][0]["check"] is False


# ------------------------------------------------------------------ suppression

def delete_machine_ids(settings, *names):
    ids = machine_ids(settings)
    return [ids[name] for name in names]


def test_saves_delete_discard_sends_the_parameter(agents, tmp_path):
    """Suppression définitive (agent 16) : `discard=1` envoyé, aucune archive de sécurité ; sans
    discard, la requête reste celle d'avant (pas de paramètre)."""
    deck = agents("steamdeck", games={"Jeu": (gz("a"), None, 5), "Autre": (gz("b"), None, 6)}, version="16")
    settings = make_settings(tmp_path)
    associate(settings, deck)
    host = clients.open_machine(settings, machine_ids(settings)["steamdeck"], timeout=10)
    reply = host.saves_delete("Jeu", discard=True)
    assert reply["archived"] == "" and reply["dropped"] == 0
    host.saves_delete("Autre")
    deletes = [e for e in deck["st"]["log"] if e["method"] == "DELETE"]
    assert [(e["game"], e.get("discard", False)) for e in deletes] == [("Jeu", True), ("Autre", False)]


def test_delete_on_a_machine_archives_and_removes_it(agents, tmp_path):
    steambox = agents("steambox", games={"Jeu": (gz("a"), None, 5), "Autre": (gz("b"), None, 6)})
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    result = saves_sync.delete(settings, delete_machine_ids(settings, "steambox"), ["Jeu"], manager=False)
    assert result["results"] == [{"game": "jeu", "machine": "steambox", "machine_id": machine_ids(settings)["steambox"],
                                  "ok": True, "message": "supprimée sur steambox (archivée)", "archived": True}]
    assert steambox["st"]["deleted"] == ["Jeu"] and "Jeu" not in steambox["st"]["games"]
    assert "Autre" in steambox["st"]["games"]                       # les autres jeux ne bougent pas
    log = [e for e in steambox["st"]["log"] if e["method"] == "DELETE"]
    assert log == [{"method": "DELETE", "path": "/v1/saves/tar", "machine": saves_client_id(settings), "game": "Jeu"}]
    # le jeu n'est plus listé sur la machine : absent, pas présent
    jeu = saves_status.status(settings, ["Jeu"])["games"][0]
    assert {s["name"]: s["state"] for s in jeu["machines"]} == {"steambox": "absente"}


def test_delete_on_a_machine_without_the_game_is_a_noop(agents, tmp_path):
    steambox = agents("steambox")
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    result = saves_sync.delete(settings, delete_machine_ids(settings, "steambox"), ["Jeu"], manager=False)
    assert result["results"][0]["ok"] is True
    assert result["results"][0]["message"] == "rien à supprimer sur steambox"
    assert result["results"][0]["archived"] is None


def test_delete_on_the_manager_keeps_the_current_version_as_dated(tmp_path):
    settings = make_settings(tmp_path)
    data = gz("courante")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", gz("ancienne")), fingerprint=fp_of(gz("ancienne")),
                newest=1, size=8, profile="wine", source="x")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint=fp_of(data), newest=2,
                size=len(data), profile="wine", source="x")
    d = saves_store.reserve_dir(settings, "jeu")
    result = saves_sync.delete(settings, [], ["Jeu"], manager=True)
    entry = result["results"][0]
    assert (entry["game"], entry["machine"], entry["machine_id"], entry["ok"]) == ("jeu", "Manager", "manager", True)
    assert entry["message"] == "supprimée du manager (version archivée)" and entry["archived"] is True
    assert not (d / "current.tar.gz").exists() and not (d / "meta.json").exists()
    assert saves_store.reserve_games(settings) == []
    archived = saves_store.archives(settings, "jeu")
    assert len(archived) == 2
    # la version datée garde l'archive et les informations de la version retirée
    assert (d / f"{archived[0]}.tar.gz").read_bytes() == data
    assert json.loads((d / f"{archived[0]}.json").read_text())["fingerprint"] == fp_of(data)


def test_manager_removal_rotates_to_three_dated_versions(tmp_path):
    settings = make_settings(tmp_path)
    versions = [gz(f"v{i}") for i in range(4)]
    for i, data in enumerate(versions):
        saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint=fp_of(data), newest=i,
                    size=len(data), profile=None, source="s")
    assert len(saves_store.archives(settings, "jeu")) == 3
    saves_store.remove_from_manager(settings, "jeu")
    d = saves_store.reserve_dir(settings, "jeu")
    archived = saves_store.archives(settings, "jeu")
    assert len(archived) == 3
    assert [(d / f"{name}.tar.gz").read_bytes() for name in archived] == [versions[3], versions[2], versions[1]]


def test_delete_on_the_manager_of_an_absent_game_is_ok(tmp_path):
    settings = make_settings(tmp_path)
    result = saves_sync.delete(settings, [], ["Absent"], manager=True)
    assert result["results"] == [{"game": "absent", "machine": "Manager", "machine_id": "manager", "ok": True,
                                  "message": "pas sur le manager", "archived": None}]


def test_delete_on_a_machine_and_the_manager(agents, tmp_path):
    steambox = agents("steambox", games={"Jeu": (gz("a"), None, 5)})
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    data = gz("reserve")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint=fp_of(data), newest=9,
                size=len(data), profile=None, source="steambox")
    result = saves_sync.delete(settings, delete_machine_ids(settings, "steambox"), ["Jeu"], manager=True)
    by_machine = {r["machine"]: r for r in result["results"]}
    assert set(by_machine) == {"steambox", "Manager"}
    assert all(r["ok"] for r in result["results"])
    assert "Jeu" not in steambox["st"]["games"]
    assert saves_store.reserve_games(settings) == [] and len(saves_store.archives(settings, "jeu")) == 1


def test_delete_busy_game_fails_on_that_machine_only(agents, tmp_path):
    busy = agents("occupee", games={"Jeu": (gz("a"), None, 5)}, busy={"Jeu"})
    free = agents("libre", games={"Jeu": (gz("b"), None, 5)})
    settings = make_settings(tmp_path)
    associate(settings, busy)
    associate(settings, free)
    ids = delete_machine_ids(settings, "occupee", "libre")
    result = saves_sync.delete(settings, ids, ["Jeu"], manager=False)
    by_machine = {r["machine"]: r for r in result["results"]}
    assert by_machine["occupee"]["ok"] is False
    assert by_machine["occupee"]["message"] == "jeu en cours sur occupee : non supprimée"
    assert by_machine["libre"]["ok"] is True
    assert "Jeu" in busy["st"]["games"] and "Jeu" not in free["st"]["games"]


@pytest.mark.parametrize("status", [404, 405])
def test_old_agent_gets_a_clear_message(agents, tmp_path, status):
    old = agents("vieux", games={"Jeu": (gz("a"), None, 5)}, old_status=status)
    settings = make_settings(tmp_path)
    associate(settings, old)
    result = saves_sync.delete(settings, delete_machine_ids(settings, "vieux"), ["Jeu"], manager=False)
    assert result["results"][0]["ok"] is False
    assert result["results"][0]["message"] == "agent trop ancien : wsquashfs-launcher --update sur ce client"
    assert "Jeu" in old["st"]["games"]


def test_delete_unreachable_machine_fails_for_each_game(agents, tmp_path):
    steambox = agents("steambox", games={"A": (gz("a"), None, 5), "B": (gz("b"), None, 5)})
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    save_saves_machines(settings, saves_machines(settings) + [
        {"id": "morte", "name": "morte", "url": "https://127.0.0.1:1", "token": TOKEN, "pem": steambox["pem"]}])
    result = saves_sync.delete(settings, ["morte"], ["A", "B"], manager=False)
    assert [r["ok"] for r in result["results"]] == [False, False]
    assert all("injoignable" in r["message"] for r in result["results"])


def test_delete_refuses_invalid_game_name(tmp_path):
    settings = make_settings(tmp_path)
    with pytest.raises(ManagerError, match="nom de jeu invalide"):
        saves_sync.delete(settings, [], ["../x"], manager=True)


def test_delete_task_reports_partial_failure(agents, tmp_path):
    busy = agents("occupee", games={"Jeu": (gz("a"), None, 5)}, busy={"Jeu"})
    settings = make_settings(tmp_path)
    associate(settings, busy)
    task = Task(id="t9", kind="saves", params={"op": "delete", "machines": delete_machine_ids(settings, "occupee"),
                                               "games": ["Jeu"], "manager": False})
    with pytest.raises(ManagerError, match="1 échec"):
        saves_actions.run_saves(settings, task, Job())
    assert task.params["result"]["results"][0]["ok"] is False


def test_delete_task_succeeds_on_manager_only(tmp_path):
    settings = make_settings(tmp_path)
    data = gz("r")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint=fp_of(data), newest=1,
                size=len(data), profile=None, source="x")
    task = Task(id="t10", kind="saves", params={"op": "delete", "machines": [], "games": ["Jeu"], "manager": True})
    message = saves_actions.run_saves(settings, task, Job())
    assert message == "1 opération(s) réussie(s) sur le manager"
    assert saves_store.reserve_games(settings) == []


def test_fingerprint_less_entry_counts_as_absent(agents, tmp_path):
    steambox = agents("steambox", games={"Jeu": (gz("a"), None, 5)})
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    steambox["st"]["games"]["Jeu"]["gone"] = True            # listé, sans empreinte
    jeu = saves_status.status(settings, ["Jeu"])["games"][0]
    assert {s["name"]: s["state"] for s in jeu["machines"]} == {"steambox": "absente"}
    # une copie complète ne prend pas le jeu supprimé
    result = saves_sync.pull(settings, machine_ids(settings)["steambox"], None)
    assert result["results"] == []


# ------------------------------------------------------------------ API

@pytest.fixture
def api(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    settings.mode = "connecte"                  # API des machines : hors mode autonome
    queue = TaskQueue(tmp_path / "state" / "tasks.json", deps.queue.handlers)
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(deps, "queue", queue)
    image = SimpleNamespace(path=Path("/roms/arcade/Jeu.pc.wsquashfs"), save_key="jeu")     # clé du scan

    def find_image(settings, image_id):
        if image_id == "arcade/Jeu":
            return image
        raise HTTPException(status_code=404, detail=f"image inconnue : {image_id}")

    monkeypatch.setattr(library_index, "find_image", find_image)
    return TestClient(main.app, headers={"x-wsfs-token": ""}), settings, queue


def test_api_machines_codes_and_secrets(agents, api):
    client, _settings, _ = api
    steambox = agents("steambox")
    code = f"wsq://{SECRET}@127.0.0.1:{steambox['port']}#{steambox['fp']}"
    response = client.post("/api/saves/machines", json={"code": code})
    assert response.status_code == 200 and response.json()["name"] == "steambox"
    listed = client.get("/api/saves/machines").json()
    assert [m["name"] for m in listed["machines"]] == ["steambox"]
    for text in (response.text, client.get("/api/saves/machines").text):
        assert TOKEN not in text and SECRET not in text and "BEGIN CERTIFICATE" not in text
    assert client.post("/api/saves/machines", json={"code": "n'importe quoi"}).status_code == 422
    machine_id = listed["machines"][0]["id"]
    assert client.delete(f"/api/saves/machines/{machine_id}").status_code == 200
    assert client.delete(f"/api/saves/machines/{machine_id}").status_code == 404


def test_api_used_code_gives_422_with_the_message(agents, api):
    client, _settings, _ = api
    steambox = agents("steambox")
    code = f"wsq://{SECRET}@127.0.0.1:{steambox['port']}#{steambox['fp']}"
    assert client.post("/api/saves/machines", json={"code": code}).status_code == 200
    again = client.post("/api/saves/machines", json={"code": code})
    assert again.status_code == 422 and "expiré ou déjà utilisé" in again.json()["detail"]
    assert len(client.get("/api/saves/machines").json()["machines"]) == 1


def test_api_old_agent_is_422_not_401(agents, api):
    client, _settings, _ = api
    old = agents("vieux", old_pair=True)
    response = client.post("/api/saves/machines", json={"code": f"wsq://{SECRET}@127.0.0.1:{old['port']}#{old['fp']}"})
    assert response.status_code == 422 and response.json()["detail"] == OLD_AGENT_MESSAGE


def test_api_game_host_is_chosen_by_machine_id_from_a_code(agents, api):
    """Réglages : le code s'associe (Sauvegardes), puis la machine est choisie par son identifiant ;
    aucun jeton ne sort de l'API, et le mode agent sans machine associée est refusé."""
    client, settings, _ = api
    steambox = agents("steambox")
    assert client.put("/api/config/game_host", json={"game_host": "agent"}).status_code == 422
    added = client.post("/api/saves/machines",
                        json={"code": f"wsq://{SECRET}@127.0.0.1:{steambox['port']}#{steambox['fp']}"}).json()
    config = client.put("/api/config/game_host/machine", json={"id": added["id"]})
    assert config.status_code == 200 and config.json()["game_host"] == "agent"
    assert settings.agent_token == TOKEN and TOKEN not in config.text
    assert "agent_token" not in config.json() and "agent_token_set" not in config.json()
    assert client.get("/api/config").status_code == 200 and TOKEN not in client.get("/api/config").text
    # Le mode agent se garde une fois associé ; l'ancienne sonde n'existe plus
    assert client.put("/api/config/game_host", json={"game_host": "local"}).status_code == 200
    assert client.put("/api/config/game_host", json={"game_host": "agent"}).status_code == 200
    assert client.post("/api/config/agent/probe", json={"code": "wsq://x@h:1#AB"}).status_code == 404


def test_api_requests_carry_the_pairing_identifier(agents, api):
    client, settings, _ = api
    steambox = agents("steambox", games={"Jeu": (gz("a"), "wine", 5)})
    client.post("/api/saves/machines",
                json={"code": f"wsq://{SECRET}@127.0.0.1:{steambox['port']}#{steambox['fp']}"})
    assert client.get("/api/saves/status").status_code == 200
    machines = {entry["machine"] for entry in steambox["st"]["log"]}
    assert machines == {saves_client_id(settings)}           # association et suite : même identifiant


def test_api_game_host_cannot_be_deleted(agents, api):
    client, settings, _ = api
    host = agents("sb")
    settings.game_host, settings.agent_url, settings.agent_token = "agent", host["url"], TOKEN
    (settings.state_dir / "agent-cert.pem").write_text(host["pem"])
    assert client.get("/api/saves/machines").json()["machines"][0]["id"] == "game-host"
    assert client.delete("/api/saves/machines/game-host").status_code == 422


def test_api_status_for_one_image(agents, api):
    client, settings, _ = api
    m1 = agents("m1", games={"Jeu": (gz("x"), None, 1)})
    associate(settings, m1)
    data = client.get("/api/saves/status", params={"id": "arcade/Jeu"}).json()
    assert [g["game"] for g in data["games"]] == ["jeu"]          # la clé de l'image
    assert client.get("/api/saves/status", params={"id": "arcade/Absent"}).status_code == 404
    assert len(client.get("/api/saves/status").json()["games"]) == 1


def test_api_validation_codes(agents, api):
    client, settings, _ = api
    m1 = agents("m1")
    associate(settings, m1)
    mid = machine_ids(settings)["m1"]
    assert client.post("/api/saves/pull", json={"source": "inconnue", "all": True}).status_code == 404
    assert client.post("/api/saves/pull", json={"source": mid}).status_code == 422
    assert client.post("/api/saves/pull", json={"source": mid, "all": True, "games": ["Jeu"]}).status_code == 422
    assert client.post("/api/saves/pull", json={"source": mid, "games": ["../x"]}).status_code == 422
    assert client.post("/api/saves/pull", json={"source": mid, "games": [".cache"]}).status_code == 422
    assert client.post("/api/saves/push", json={"targets": [mid, mid], "all": True}).status_code == 422
    assert client.post("/api/saves/push", json={"targets": ["inconnue"], "all": True}).status_code == 404
    assert client.post("/api/saves/push", json={"source": mid, "targets": [mid], "all": True}).status_code == 422
    assert client.post("/api/saves/push", json={"targets": [mid], "all": True}).status_code == 422   # réserve vide
    assert client.post("/api/saves/push", json={"targets": [mid], "games": ["Jeu"]}).status_code == 422


def test_api_pull_and_push_queue_tasks(agents, api):
    client, settings, queue = api
    m1, m2 = agents("m1", games={"Jeu": (gz("x"), None, 1)}), agents("m2")
    associate(settings, m1)
    associate(settings, m2)
    ids = machine_ids(settings)
    pulled = client.post("/api/saves/pull", json={"source": ids["m1"], "games": ["Jeu"]})
    assert pulled.status_code == 200
    task = client.get(f"/api/tasks/{pulled.json()['task']}").json()
    assert task["kind"] == "saves" and task["params"]["op"] == "pull"
    assert task["params"]["games"] == ["jeu"] and task["image"] is None
    data = gz("reserve")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint=fp_of(data), newest=1,
                size=len(data), profile=None, source="m1")
    pushed = client.post("/api/saves/push", json={"targets": [ids["m2"]], "games": ["Jeu"]})
    assert pushed.status_code == 200
    assert client.get(f"/api/tasks/{pushed.json()['task']}").json()["params"]["op"] == "push"
    assert queue.get(pushed.json()["task"]) is not None


def test_api_push_auto_queues_one_task_without_reserve(agents, api):
    client, settings, _queue = api
    m1, m2 = agents("m1", games={"Jeu": (gz("x"), None, 5)}), agents("m2", games={"Jeu": (gz("y"), None, 1)})
    associate(settings, m1)
    associate(settings, m2)
    ids = machine_ids(settings)
    # Pas de réserve : « auto » ne l'exige pas
    response = client.post("/api/saves/push", json={"source": "auto", "targets": [ids["m1"], ids["m2"]],
                                                    "games": ["Jeu"]})
    assert response.status_code == 200
    task = client.get(f"/api/tasks/{response.json()['task']}").json()
    assert task["params"]["op"] == "push_auto" and task["params"]["games"] == ["jeu"]
    # Un jeu sans image dans la bibliothèque (installé sur une seule machine) est accepté
    assert client.post("/api/saves/push", json={"source": "auto", "targets": [ids["m1"]],
                                                "games": ["Seulement sur aibox"]}).status_code == 200


def test_pull_auto_takes_each_game_from_its_newest_machine(agents, tmp_path):
    m1 = agents("m1", games={"A": (gz("a-new"), None, 300), "B": (gz("b"), None, 5)})
    m2 = agents("m2", games={"A": (gz("a-old"), None, 10), "B": (gz("b"), None, 4)})
    settings = make_settings(tmp_path)
    associate(settings, m1)
    associate(settings, m2)
    result = saves_actions.pull_auto(settings, ["A", "B", "C"])
    by_game = {r["game"]: r for r in result["results"]}
    assert by_game["a"]["ok"] is True and by_game["b"]["ok"] is True
    assert by_game["c"]["ok"] is False and "absent" in by_game["c"]["message"]
    # A vient de m1 (la plus récente), jamais de m2 ; B (identique) vient de la première machine
    assert saves_store.reserve_dir(settings, "a").joinpath(saves_store.CURRENT).read_bytes() == gz("a-new")
    assert [e["game"] for e in m2["st"]["log"] if e["method"] == "GET" and e["path"] == "/v1/saves/tar"] == []
    assert [e for e in m1["st"]["log"] if e["path"] == "/v1/saves/tar"] != []


def test_api_pull_auto_queues_a_pull_task(agents, api):
    client, settings, _ = api
    m1 = agents("m1", games={"Jeu": (gz("x"), None, 1)})
    associate(settings, m1)
    response = client.post("/api/saves/pull", json={"source": "auto", "games": ["Jeu"]})
    assert response.status_code == 200
    task = client.get(f"/api/tasks/{response.json()['task']}").json()
    assert task["params"]["op"] == "pull_auto" and task["params"]["games"] == ["jeu"]


# ------------------------------------------------------------------ suggestion : taille proche, puis date

def test_best_orders_by_size_then_date():
    states = [{"state": "présente", "name": "a", "size": 10, "newest": 900},
              {"state": "plus avancée", "name": "b", "size": 20, "newest": 1},
              {"state": "absente", "name": "c", "size": 99, "newest": 99},
              {"state": "injoignable", "name": "d", "size": 99, "newest": 99}]
    assert saves_sync.best(states)["name"] == "b"
    assert saves_sync.best([s for s in states if s["state"] in ("absente", "injoignable")]) is None


def test_best_prefers_the_newest_when_sizes_are_close():
    # aibox plus lourde de quelques octets mais plus ancienne : SteamBox (plus récente) gagne
    states = [{"state": "présente", "name": "aibox", "size": 1_048_900, "newest": 100},
              {"state": "présente", "name": "SteamBox", "size": 1_048_576, "newest": 200}]
    assert saves_sync.best(states)["name"] == "SteamBox"
    # à la limite de la tolérance (10 %) : encore proche ; au-delà : la plus lourde
    states[1]["size"] = 944_010
    assert saves_sync.best(states)["name"] == "SteamBox"
    states[1]["size"] = 900_000
    assert saves_sync.best(states)["name"] == "aibox"


def test_best_weighs_the_game_not_the_logs_and_caches():
    # Castlevania : le Deck a la partie (1 Mo), SteamBox une copie plus récente gonflée de caches
    states = [{"state": "présente", "name": "steamdeck", "size": 1_070_000, "weight": 1_061_205, "newest": 100},
              {"state": "présente", "name": "SteamBox", "size": 3_000_000, "weight": 231_525, "newest": 200}]
    assert saves_sync.best(states)["name"] == "steamdeck"
    # un ancien agent ne donne pas le poids de la partie : retour à la taille pour tous
    del states[1]["weight"]
    assert saves_sync.best(states)["name"] == "SteamBox"


def test_suggestion_prefers_the_heavier_even_when_older(agents, tmp_path):
    heavy = agents("heavy", games={"Jeu": (gz("lourd"), None, 100, 900)})
    recent = agents("recent", games={"Jeu": (gz("leger"), None, 300, 500)})
    settings = make_settings(tmp_path)
    associate(settings, heavy)
    associate(settings, recent)
    jeu = saves_status.status(settings, ["Jeu"])["games"][0]
    assert {s["name"]: s["state"] for s in jeu["machines"]} == {"heavy": "plus avancée", "recent": "en retard"}
    assert {s["name"]: s["size"] for s in jeu["machines"]} == {"heavy": 900, "recent": 500}
    # la suggérée (heavy) n'a pas la date la plus récente : à vérifier, « recent » la donne
    assert (jeu["check"], jeu["check_by"]) == (True, "recent")


def test_equal_size_falls_back_to_the_date(agents, tmp_path):
    old = agents("old", games={"Jeu": (gz("a"), None, 100, 500)})
    new = agents("new", games={"Jeu": (gz("b"), None, 300, 500)})
    settings = make_settings(tmp_path)
    associate(settings, old)
    associate(settings, new)
    jeu = saves_status.status(settings, ["Jeu"])["games"][0]
    assert {s["name"]: s["state"] for s in jeu["machines"]} == {"old": "en retard", "new": "plus avancée"}
    assert (jeu["check"], jeu["check_by"]) == (False, "")


def test_identical_machines_are_labelled_identical(agents, tmp_path):
    a = agents("a", games={"Jeu": (gz("same"), None, 100, 500)})
    b = agents("b", games={"Jeu": (gz("same"), None, 100, 500)})
    settings = make_settings(tmp_path)
    associate(settings, a)
    associate(settings, b)
    jeu = saves_status.status(settings, ["Jeu"])["games"][0]
    assert {s["name"]: s["state"] for s in jeu["machines"]} == {"a": "identique", "b": "identique"}
    assert (jeu["check"], jeu["check_by"]) == (False, "")


def test_push_auto_takes_the_heaviest_machine(agents, tmp_path):
    heavy = agents("heavy", games={"Jeu": (gz("lourd"), None, 100, 900)})
    recent = agents("recent", games={"Jeu": (gz("leger"), None, 300, 500)})
    target = agents("cible", games={"Jeu": (gz("vieux"), None, 50, 100)})
    settings = make_settings(tmp_path)
    for m in (heavy, recent, target):
        associate(settings, m)
    ids = machine_ids(settings)
    result = saves_actions.push_auto(settings, [ids["cible"]], None)
    pushed = [(r["game"], r["machine"], r["ok"]) for r in result["push"]["results"] if r["machine"]]
    assert pushed == [("jeu", "cible", True)]
    assert target["st"]["games"]["Jeu"]["data"] == gz("lourd")
    assert not [e for e in heavy["st"]["log"] + recent["st"]["log"] if e["method"] == "PUT"]


# ------------------------------------------------------------------ système et icônes

def test_machines_carry_os_and_detected_icon(agents, tmp_path):
    steamos = agents("sb", os_name="steamos")
    unknown = agents("truc", os_name="fedora")
    settings = make_settings(tmp_path)
    associate(settings, steamos)
    associate(settings, unknown)
    machines = {m["name"]: m for m in saves_status.status(settings)["machines"]}
    assert (machines["sb"]["os"], machines["sb"]["icon"], machines["sb"]["icon_set"]) == ("steamos", "steamos", False)
    # système inconnu des icônes : icône « linux », le système reste affiché
    assert (machines["truc"]["os"], machines["truc"]["icon"], machines["truc"]["icon_set"]) == ("fedora", "linux", False)


def test_failed_info_keeps_the_machine_reachable(agents, tmp_path):
    m = agents("m", games={"Jeu": (gz("x"), None, 5)})
    settings = make_settings(tmp_path)
    associate(settings, m)
    m["st"]["info_fail"] = True                 # /v1/info en erreur, /v1/saves/list répond
    status = saves_status.status(settings)
    machine = status["machines"][0]
    assert machine["ok"] is True and (machine["os"], machine["icon"]) == ("", "linux")
    assert status["games"][0]["machines"][0]["state"] == "présente"


def test_chosen_icon_wins_over_detection_and_can_be_reset(agents, tmp_path):
    sb = agents("sb", os_name="steamos")
    settings = make_settings(tmp_path)
    associate(settings, sb)
    mid = machine_ids(settings)["sb"]
    assert clients.set_icon(settings, mid, "batocera") == {"id": mid, "icon": "batocera", "icon_set": True}
    row = saves_status.status(settings)["machines"][0]
    assert (row["os"], row["icon"], row["icon_set"]) == ("steamos", "batocera", True)
    assert clients.machine_rows(settings)[0]["icon"] == "batocera"
    clients.set_icon(settings, mid, None)
    row = saves_status.status(settings)["machines"][0]
    assert (row["icon"], row["icon_set"]) == ("steamos", False)
    # l'icône choisie survit à une nouvelle association de la même machine
    clients.set_icon(settings, mid, "linux")
    associate(settings, sb)
    assert clients.machine_rows(settings)[0]["icon"] == "linux"


def test_game_host_icon_is_read_back_from_config(tmp_path, monkeypatch):
    from app.config import get_settings

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"saves_game_host_icon": "steamos"}))
    monkeypatch.setenv("WSQUASHFS_MGR_RUNTIME_CONFIG_FILE", str(cfg))
    assert get_settings().saves_game_host_icon == "steamos"
    cfg.write_text(json.dumps({"saves_game_host_icon": "inconnue"}))     # valeur inconnue : ignorée
    assert get_settings().saves_game_host_icon is None


def test_api_patch_icon(agents, api):
    client, settings, _ = api
    sb = agents("sb", os_name="steamos")
    associate(settings, sb)
    mid = machine_ids(settings)["sb"]
    response = client.patch(f"/api/saves/machines/{mid}", json={"icon": "batocera"})
    assert response.status_code == 200 and response.json() == {"id": mid, "icon": "batocera", "icon_set": True}
    assert client.get("/api/saves/machines").json()["machines"][0]["icon"] == "batocera"
    response = client.patch(f"/api/saves/machines/{mid}", json={"icon": None})
    assert response.status_code == 200 and response.json()["icon_set"] is False
    assert client.get("/api/saves/status").json()["machines"][0]["icon"] == "steamos"
    assert client.patch(f"/api/saves/machines/{mid}", json={"icon": "windows"}).status_code == 400
    assert client.patch("/api/saves/machines/inconnue", json={"icon": "linux"}).status_code == 404
    assert client.patch("/api/saves/machines/inconnue", json={"icon": None}).status_code == 404


def test_api_patch_icon_of_the_game_host(agents, api):
    client, settings, _ = api
    host = agents("sb", os_name="steamos")
    settings.game_host, settings.agent_url, settings.agent_token = "agent", host["url"], TOKEN
    (settings.state_dir / "agent-cert.pem").write_text(host["pem"])
    config = settings.runtime_config_file
    assert client.patch("/api/saves/machines/game-host", json={"icon": "batocera"}).status_code == 200
    assert json.loads(config.read_text())["saves_game_host_icon"] == "batocera"
    assert settings.saves_game_host_icon == "batocera"
    row = client.get("/api/saves/status").json()["machines"][0]
    assert (row["id"], row["icon"], row["icon_set"]) == ("game-host", "batocera", True)
    assert client.patch("/api/saves/machines/game-host", json={"icon": None}).status_code == 200
    assert json.loads(config.read_text())["saves_game_host_icon"] is None
    assert client.patch("/api/saves/machines/game-host", json={"icon": "inconnue"}).status_code == 400
    assert settings.saves_game_host_icon is None


def test_api_delete_validation_codes(agents, api):
    client, settings, _ = api
    m1 = agents("m1")
    associate(settings, m1)
    mid = machine_ids(settings)["m1"]
    post = lambda body: client.post("/api/saves/delete", json=body)
    assert post({"games": [], "machines": [mid]}).status_code == 422              # jeu obligatoire
    assert post({"games": ["../x"], "machines": [mid]}).status_code == 422
    assert post({"games": ["Jeu", "Jeu"], "machines": [mid]}).status_code == 422   # jeu en double
    assert post({"games": ["Jeu"], "machines": [mid, mid]}).status_code == 422     # machine en double
    assert post({"games": ["Jeu"], "machines": []}).status_code == 422             # ni machine ni manager
    assert post({"games": ["Jeu"]}).status_code == 422
    assert post({"games": ["Jeu"], "machines": ["inconnue"]}).status_code == 404
    assert post({"games": ["Jeu"], "machines": [mid], "manager": "pas un booléen"}).status_code == 422


def test_api_delete_queues_one_task(agents, api):
    client, settings, queue = api
    m1, m2 = agents("m1", games={"Jeu": (gz("x"), None, 1)}), agents("m2")
    associate(settings, m1)
    associate(settings, m2)
    ids = machine_ids(settings)
    response = client.post("/api/saves/delete", json={"games": ["Jeu", "Autre"], "machines": [ids["m1"]],
                                                      "manager": True})
    assert response.status_code == 200
    task = client.get(f"/api/tasks/{response.json()['task']}").json()
    assert task["kind"] == "saves" and task["image"] is None
    assert task["params"] == {"op": "delete", "machines": [ids["m1"]], "games": ["jeu", "autre"], "manager": True}
    assert "1 client" in task["title"] and "manager" in task["title"]
    manager_only = client.post("/api/saves/delete", json={"games": ["Jeu"], "machines": [], "manager": True})
    assert manager_only.status_code == 200
    assert client.get(f"/api/tasks/{manager_only.json()['task']}").json()["params"]["machines"] == []
    assert queue.get(response.json()["task"]) is not None



def test_status_names_an_agent_too_old_for_saves(agents, tmp_path):
    # Agent d'avant la synchro (v2) : /v1/saves/list répond le 404 texte du routeur Go
    old = agents("steamdeck", no_saves_routes=True)
    settings = make_settings(tmp_path)
    associate(settings, old)
    machine = saves_status.status(settings)["machines"][0]
    assert machine["ok"] is False
    assert "agent trop ancien" in machine["message"] and "--update" in machine["message"]


# ------------------------------------------------------------------ machine d'essai choisie parmi les associées

def test_associated_machine_becomes_the_game_host(agents, api):
    client, settings, _ = api
    aibox = agents("aibox")
    associate(settings, aibox)
    mid = machine_ids(settings)["aibox"]
    config = client.put("/api/config/game_host/machine", json={"id": mid}).json()
    assert config["game_host"] == "agent" and config["agent_url"] == aibox["url"]
    assert config["game_host_machine"] == mid
    # Même certificat épinglé que l'association : la machine d'essai répond sans nouveau code
    assert agent_cert_path(settings).read_text().strip() == aibox["pem"].strip()
    assert AgentHost(settings, 15).info()["host"] == "aibox"
    # Pas de doublon « machine d'essai » dans la liste : même adresse que la machine associée
    assert [r["id"] for r in clients.machine_rows(settings)] == [mid]
    assert client.put("/api/config/game_host/machine", json={"id": "inconnue"}).status_code == 404
    assert client.put("/api/config/game_host/machine", json={"id": clients.GAME_HOST_ID}).status_code == 404


def test_forgetting_the_game_host_machine_leaves_no_ghost(agents, api):
    """Oublier la machine choisie comme machine d'essai : plus de « machine d'essai (adresse) »
    injoignable dans la liste ; la machine d'essai est désactivée. Une autre machine oubliée ne touche pas à la machine d'essai."""
    client, settings, _ = api
    aibox, deck = agents("aibox"), agents("deck")
    associate(settings, aibox)
    associate(settings, deck)
    ids = machine_ids(settings)
    client.put("/api/config/game_host/machine", json={"id": ids["aibox"]})
    assert client.delete(f"/api/saves/machines/{ids['deck']}").status_code == 200
    config = client.get("/api/config").json()
    assert config["game_host"] == "agent" and config["game_host_machine"] == ids["aibox"]
    assert client.delete(f"/api/saves/machines/{ids['aibox']}").status_code == 200
    assert client.get("/api/saves/machines").json()["machines"] == []
    config = client.get("/api/config").json()
    assert config["game_host"] == "off"
    assert settings.agent_url == "" and settings.agent_token == ""


# ------------------------------------------------------------------ dossiers déclarés et Switch (agent v8)

def test_status_names_folders_and_switch_games(agents, api):
    """Un dossier déclaré et un jeu Switch arrivent comme des jeux, avec leur nom lisible (celui de
    la machine, sinon déduit) et leur nature ; un jeu Windows garde son nom."""
    client, settings, _ = api
    aibox = agents("aibox", games={"dossier:hookshot": (b"GZh", "", 900), "switch:0100F2C0115B6000": (b"GZz", "", 900),
                                   "Hollow Knight": (b"GZk", "deck", 900)},
                   labels={"dossier:hookshot": "hookshot"})
    deck = agents("deck", games={"switch:0100F2C0115B6000": (b"GZz2", "", 800)},
                  labels={"switch:0100F2C0115B6000": "Switch · Zelda TOTK"})
    associate(settings, aibox)
    associate(settings, deck)
    games = {g["game"]: g for g in client.get("/api/saves/status").json()["games"]}
    assert (games["dossier:hookshot"]["label"], games["dossier:hookshot"]["kind"]) == ("hookshot", "dossier")
    assert (games["switch:0100F2C0115B6000"]["label"], games["switch:0100F2C0115B6000"]["kind"]) == (
        "Zelda TOTK", "switch")                 # sans « Switch · » : le tableau a sa section
    assert (games["hollowknight"]["label"], games["hollowknight"]["kind"]) == ("Hollow Knight", "jeu")   # clé, nom affiché
    # Sans nom donné par une machine : déduit du nom
    assert saves_status.label_of("switch:0100000000010000", [None, {}]) == "0100000000010000"
    assert saves_status.label_of("dossier:retroarch", []) == "retroarch"


def test_api_machine_dirs_are_declared_through_the_agent(agents, api):
    """Le manager déclare, liste et retire les dossiers d'une machine par son agent ; le refus de
    l'agent (chemin hors HOME) remonte en 422 avec son message ; machine inconnue : 404."""
    client, settings, _ = api
    aibox = agents("aibox")
    associate(settings, aibox)
    mid = machine_ids(settings)["aibox"]
    assert client.get(f"/api/saves/machines/{mid}/dirs").json() == {"dirs": [], "eden": ""}
    reply = client.put(f"/api/saves/machines/{mid}/dirs",
                       json={"name": "hookshot", "path": ".local/share/hookshot/save"})
    assert reply.status_code == 200
    assert reply.json()["dirs"] == [{"name": "hookshot", "path": ".local/share/hookshot/save"}]
    refused = client.put(f"/api/saves/machines/{mid}/dirs", json={"name": "etc", "path": "/etc"})
    assert refused.status_code == 422 and "HOME" in refused.json()["detail"]
    assert client.delete(f"/api/saves/machines/{mid}/dirs", params={"name": "hookshot"}).json()["dirs"] == []
    assert client.delete(f"/api/saves/machines/{mid}/dirs", params={"name": "hookshot"}).status_code == 422
    assert client.get("/api/saves/machines/inconnue/dirs").status_code == 404


def test_api_dir_is_propagated_to_chosen_clients(agents, api):
    """Déclarer un dossier sur un client puis sur les clients cochés (`also`) : ceux-ci reçoivent le
    chemin retenu par le premier, à partir de leur HOME, et remplacent leur ancien chemin ; un
    client non coché garde le sien ; un client inconnu est signalé sans bloquer les autres."""
    client, settings, _ = api
    steambox, aibox, deck = agents("steambox"), agents("aibox"), agents("deck")
    for agent in (steambox, aibox, deck):
        associate(settings, agent)
    ids = machine_ids(settings)
    old = {"name": "Zelda", "path": ".local/share/hookshot/save"}
    aibox["st"]["dirs"] = [dict(old)]
    deck["st"]["dirs"] = [dict(old)]
    reply = client.put(f"/api/saves/machines/{ids['steambox']}/dirs",
                       json={"name": "Zelda", "path": ".local/share/longshot/save",
                             "also": [ids["aibox"], "inconnue"]})
    assert reply.status_code == 200
    body = reply.json()
    assert body["dirs"] == [{"name": "Zelda", "path": ".local/share/longshot/save"}]
    assert [(o["id"], o["ok"]) for o in body["others"]] == [(ids["aibox"], True), ("inconnue", False)]
    assert aibox["st"]["dirs"] == [{"name": "Zelda", "path": ".local/share/longshot/save"}]
    assert deck["st"]["dirs"] == [old]                       # non coché : inchangé
    listed = {m["name"]: m for m in client.get("/api/saves/dirs").json()["machines"]}
    assert listed["aibox"]["ok"] and listed["aibox"]["dirs"] == aibox["st"]["dirs"]
    assert listed["deck"]["dirs"] == [old]


def test_api_dir_outside_home_is_not_propagated(agents, api, monkeypatch):
    """Chemin retenu hors du HOME du premier client (absolu) : rien n'est envoyé aux autres."""
    client, settings, _ = api
    steambox, aibox = agents("steambox"), agents("aibox")
    for agent in (steambox, aibox):
        associate(settings, agent)
    ids = machine_ids(settings)
    real = clients.machine_dirs
    monkeypatch.setattr(clients, "machine_dirs", lambda s, mid, change=(): (
        {"dirs": [{"name": "x", "path": "/mnt/x"}], "eden": ""} if mid == ids["steambox"] else real(s, mid, change)))
    body = client.put(f"/api/saves/machines/{ids['steambox']}/dirs",
                      json={"name": "x", "path": "/mnt/x", "also": [ids["aibox"]]}).json()
    assert body["others"][0]["ok"] is False and "hors du dossier personnel" in body["others"][0]["message"]
    assert aibox["st"]["dirs"] == []


def test_api_machine_dirs_on_an_older_agent(agents, api):
    """Agent v7 (route inconnue) : mise à jour demandée."""
    client, settings, _ = api
    old = agents("old", no_dirs=True)
    associate(settings, old)
    reply = client.get(f"/api/saves/machines/{machine_ids(settings)['old']}/dirs")
    assert reply.status_code == 422 and "--update" in reply.json()["detail"]


def test_api_switch_artwork_from_batocera_gamelist(api, tmp_path):
    """Jaquette d'un jeu Switch : fiche du gamelist.xml de roms/switch dont le chemin porte le
    TitleID (ou celui de sa mise à jour …800) ; un média qui sort du dossier est ignoré ; un
    dossier déclaré ou un TitleID inconnu n'a pas d'illustration (404)."""
    client, settings, _ = api
    roms = tmp_path / "roms"
    (roms / "switch" / "covers").mkdir(parents=True)
    (roms / "switch" / "covers" / "Zelda.png").write_bytes(b"\x89PNG\r\n\x1a\nzelda")
    (roms / "switch" / "covers" / "Crash.png").write_bytes(b"\x89PNG\r\n\x1a\ncrash")
    (tmp_path / "secret.png").write_bytes(b"\x89PNG\r\n\x1a\nsecret")
    (roms / "switch" / "gamelist.xml").write_text(
        "<gameList>"
        "<game><path>./Zelda TOTK [0100F2C0115B6000][v0].xci</path><thumbnail>./covers/Zelda.png</thumbnail></game>"
        "<game><path>./Crash [0100F9F00C696800][v196608].nsp</path><boxart>./covers/Crash.png</boxart></game>"
        "<game><path>./Evasion [0100000000AAA000].nsp</path><image>../../secret.png</image></game>"
        "</gameList>")
    settings.roms_roots = [str(roms)]
    reply = client.get("/api/saves/art", params={"game": "switch:0100F2C0115B6000"})
    assert reply.status_code == 200 and reply.content.endswith(b"zelda") and reply.headers["x-art-kind"] == "es"
    assert client.get("/api/saves/art", params={"game": "switch:0100F9F00C696000"}).content.endswith(b"crash")
    for game in ("switch:0100000000AAA000", "switch:0100000000BBB000", "dossier:hookshot", "switch:../x"):
        assert client.get("/api/saves/art", params={"game": game}).status_code == 404, game


def test_status_gives_the_batocera_system_of_each_game(agents, api, tmp_path):
    """Chaque jeu porte le système (dossier sous roms/) de son image .wsquashfs ou .squashfs, pour
    ranger l'onglet par plateforme ; « win » d'abord si le nom est dans plusieurs systèmes ; sans
    image trouvée : "" ; un jeu Switch ou un dossier n'en a pas."""
    client, settings, _ = api
    roms = tmp_path / "roms"
    for rel in ("win/Tekken 8.wsquashfs", "type-x2/Chase H.Q. 2.squashfs", "arcadepc/DCOP (demul).wsquashfs",
                "arcadepc/Tekken 8.wsquashfs", "snes/Mario.sfc", "unis/After Dark (demul).wsquashfs",
                "nesicax/Battle Fantasia (NESiCAxLive).squashfs", "type-x2/Battle Fantasia Offline Edition.squashfs",
                "unis/Doublon (demul).wsquashfs", "segaer/Doublon [v2].wsquashfs"):
        (roms / rel).parent.mkdir(parents=True, exist_ok=True)
        (roms / rel).write_bytes(b"x")
    settings.roms_roots = [str(roms)]
    aibox = agents("aibox", games={name: (b"GZ" + name.encode(), "", 900) for name in
                                   ("Tekken 8", "Chase H.Q. 2", "DCOP (demul)", "Inconnu", "Mario", "switch:0100F2C0115B6000",
                                    "After Dark", "Battle Fantasia", "Doublon")})
    associate(settings, aibox)
    systems = {g["game"]: g["system"] for g in client.get("/api/saves/status").json()["games"]}
    # Lignes par clé : un nom d'ancien agent (sans système) va à la seule clé préfixée qui porte son nom
    # technique (DCOP, After Dark) ; deux clés possibles (Doublon) : la sienne, sans système. Système :
    # celui de la clé, sinon nom rapproché s'il ne désigne qu'un système (Chase H.Q. 2, Battle Fantasia)
    assert systems == {"tekken8": "win", "chasehq2": "type-x2", "arcadepcdcop": "arcadepc",
                       "inconnu": "", "mario": "", "switch:0100F2C0115B6000": "", "unisafterdark": "unis",
                       "battlefantasia": "nesicax", "doublon": ""}


# ------------------------------------------------------------------ déclaration du manager (agent v9)

MANAGER_URL = "https://192.168.1.10:8790"


def test_association_declares_the_manager_when_its_address_is_set(agents, tmp_path):
    """Agent version 9 et adresse du manager réglée : déclaration à l'association. L'agent reçoit
    un jeton neuf, l'empreinte du certificat du manager (sans « : ») et son adresse ; le manager
    ne garde que l'empreinte SHA-256 du jeton."""
    settings = make_settings(tmp_path, machine_url=MANAGER_URL)
    steambox = agents("steambox", version="9")
    associate(settings, steambox)
    declared = steambox["st"]["manager"]
    assert declared["url"] == MANAGER_URL
    assert declared["fingerprint"] == clients.manager_fingerprint(settings).replace(":", "")
    assert len(declared["fingerprint"]) == 64 and declared["fingerprint"] == declared["fingerprint"].upper()
    assert declared["name"].startswith("wsquashfs-manager (")
    assert declared["ui"] == f"http://192.168.1.10:{settings.port}"     # interface, pour --tray
    machine = saves_machines(settings)[0]
    assert machine["manager_token_sha256"] == hashlib.sha256(declared["token"].encode()).hexdigest()
    assert declared["token"] not in json.dumps(clients.machine_rows(settings))
    assert declared["token"] not in (tmp_path / "config.json").read_text()    # seule l'empreinte est écrite
    assert ("PUT", "/v1/saves/manager") in [(e["method"], e["path"]) for e in steambox["st"]["log"]]


def test_no_declaration_without_manager_address(agents, tmp_path):
    settings = make_settings(tmp_path)
    steambox = agents("steambox", version="9")
    associate(settings, steambox)
    assert steambox["st"]["manager"] is None
    assert "manager_token_sha256" not in saves_machines(settings)[0]


def test_older_agent_is_not_declared_and_association_holds(agents, tmp_path):
    settings = make_settings(tmp_path, machine_url=MANAGER_URL)
    steambox = agents("steambox", version="8")
    machine = associate(settings, steambox)
    assert steambox["st"]["manager"] is None
    assert machine["name"] == "steambox"
    assert saves_machines(settings)[0].get("manager_token_sha256") is None


def test_failed_declaration_keeps_the_association(agents, tmp_path, caplog):
    settings = make_settings(tmp_path, machine_url=MANAGER_URL)
    steambox = agents("steambox", version="9", no_manager=True)
    machine = associate(settings, steambox)
    assert machine["name"] == "steambox" and len(clients.machine_rows(settings)) == 1
    assert saves_machines(settings)[0].get("manager_token_sha256") is None
    assert "n'a pas pu s'y déclarer" in caplog.text


def test_status_declares_the_manager_once_and_reports_auto(agents, tmp_path):
    """Machine associée avant l'adresse du manager : le premier état la déclare, les suivants
    non (l'agent annonce l'empreinte déclarée). La pastille « auto » vient de /v1/info."""
    settings = make_settings(tmp_path)
    steambox = agents("steambox", version="9", auto=True)
    associate(settings, steambox)
    settings.machine_url = MANAGER_URL
    machine = saves_status.status(settings)["machines"][0]
    assert machine["auto"] is True
    assert steambox["st"]["manager"]["url"] == MANAGER_URL
    saves_status.status(settings)
    puts = [e for e in steambox["st"]["log"] if e["path"] == "/v1/saves/manager"]
    assert len(puts) == 1


def test_status_declares_again_when_the_ui_address_is_missing(agents, tmp_path):
    """Déclaration antérieure à l'adresse d'interface (« Ouvrir le manager » absent de --tray) :
    l'agent annonce manager_ui vide, l'état redéclare une fois ; un agent sans manager_ui n'est
    pas redéclaré à chaque état (test précédent)."""
    settings = make_settings(tmp_path, machine_url=MANAGER_URL)
    aibox = agents("aibox", version="10")
    aibox["st"]["manager_ui"] = ""
    associate(settings, aibox)
    aibox["st"]["manager_ui"] = ""                  # ancienne déclaration, sans ui
    saves_status.status(settings)
    assert aibox["st"]["manager_ui"] == f"http://192.168.1.10:{settings.port}"
    saves_status.status(settings)
    puts = [e for e in aibox["st"]["log"] if e["path"] == "/v1/saves/manager"]
    assert len(puts) == 2                           # association, puis une seule redéclaration


def test_status_leaves_older_agents_alone(agents, tmp_path):
    settings = make_settings(tmp_path, machine_url=MANAGER_URL)
    steambox = agents("steambox", version="8")
    associate(settings, steambox)
    machine = saves_status.status(settings)["machines"][0]
    assert machine["ok"] is True and machine["auto"] is False
    assert steambox["st"]["manager"] is None


def test_manager_url_is_checked(tmp_path):
    settings = make_settings(tmp_path)
    for bad in ("http://192.168.1.10:8790", "https://192.168.1.10", "https://hôte:0", "192.168.1.10:8790"):
        with pytest.raises(ValueError):
            save_machine_url(settings, bad)
    save_machine_url(settings, f"{MANAGER_URL}/")
    assert settings.machine_url == MANAGER_URL
    save_machine_url(settings, "")
    assert settings.machine_url == ""


def test_status_survives_a_missing_certificate(agents, tmp_path, monkeypatch):
    """Sans openssl, pas de certificat du manager : pas de déclaration, mais l'état reste affiché."""
    settings = make_settings(tmp_path)
    steambox = agents("steambox", version="9")
    associate(settings, steambox)
    settings.machine_url = MANAGER_URL
    monkeypatch.setattr(clients.shutil, "which", lambda name: None)
    machine = saves_status.status(settings)["machines"][0]
    assert machine["ok"] is True
    assert steambox["st"]["manager"] is None


def test_new_manager_address_is_declared_again(agents, tmp_path):
    """Adresse du manager changée : redéclarée aux machines associées joignables (une machine
    injoignable est ignorée)."""
    settings = make_settings(tmp_path, machine_url=MANAGER_URL)
    steambox = agents("steambox", version="9")
    associate(settings, steambox)
    settings.machine_url = "https://10.0.0.9:8790"
    assert clients.redeclare_manager(settings) == [machine_ids(settings)["steambox"]]
    assert steambox["st"]["manager"]["url"] == "https://10.0.0.9:8790"



def test_declared_dir_path_travels_with_the_save(agents, api):
    """Un dossier déclaré sur une machine se propage comme une sauvegarde : le manager garde son
    chemin (liste de l'agent) et le transmet en l'envoyant à une machine qui ne l'a pas (X-Wsq-Dir,
    encodé), qui le déclarera à la réception."""
    _client, settings, _ = api
    name = "dossier:Zelda Ocarina Of Time"
    steambox = agents("steambox", games={name: (b"GZz", "", 900)}, dirpaths={name: ".local/share/hookshot/save é"})
    aibox = agents("aibox")
    associate(settings, steambox)
    associate(settings, aibox)
    ids = machine_ids(settings)
    result = saves_sync.push_from(settings, ids["steambox"], [ids["aibox"]], [name])
    assert result["push"]["results"][0]["ok"], result
    assert saves_store.reserve_meta(settings, name)["dir"] == ".local/share/hookshot/save é"
    sent = [e for e in aibox["st"]["log"] if e["method"] == "PUT" and e["path"] == "/v1/saves/tar"]
    assert sent and unquote(sent[0]["dir"]) == ".local/share/hookshot/save é"
    assert sent[0]["dir"].isascii()                 # en-tête HTTP : encodé en pourcentage


# ------------------------------------------------------------------ mise à jour automatique

def store_manager_version(settings: Settings, game: str, data: bytes) -> str:
    """Version courante du manager (réserve), empreinte au format des faux agents."""
    saves_store.store(settings, game, part_with(settings, game, data), fingerprint=fp_of(data), newest=900,
                size=len(data), profile=None, source="manager")
    return fp_of(data)


def writes(agent: dict) -> list[dict]:
    """Requêtes qui modifient la machine (envoi, état, suppression) depuis le dernier nettoyage du journal."""
    return [e for e in agent["st"]["log"] if e["method"] in ("PUT", "POST", "DELETE")]


def test_behind_pushes_the_manager_version_to_an_auto_machine_that_is_behind(agents, tmp_path):
    b = agents("b-machine", games={"Jeu": (gz("v1"), None, 100)}, auto=True)
    settings = make_settings(tmp_path)
    associate(settings, b)
    bid = machine_ids(settings)["b-machine"]
    b["st"]["log"].clear()
    saves_store.record_state(settings, "jeu", bid, fp_of(gz("v1")))
    current = store_manager_version(settings, "jeu", gz("v2"))
    results = saves_sync.sync_auto(settings)
    assert [(r["action"], r["machine"], r["ok"]) for r in results] == [("poussée", "b-machine", True)]
    assert b["st"]["games"]["Jeu"]["data"] == gz("v2")
    assert saves_store.machine_state(settings, "jeu", bid) == current
    put = next(e for e in b["st"]["log"] if e["method"] == "PUT")
    assert put["machine"] == saves_client_id(settings) and put["game"] == "Jeu"
    # l'agent est informé de l'empreinte commune (POST /v1/saves/state, faite par l'envoi)
    assert [e["body"] for e in b["st"]["log"] if e["path"] == "/v1/saves/state"] == [
        {"game": "Jeu", "fingerprint": current}]
    journal = (settings.state_dir / "history.jsonl").read_text(encoding="utf-8")
    assert "mise à jour auto" in journal and '"status":"done"' in journal


def test_behind_never_overwrites_a_machine_changed_locally(agents, tmp_path):
    b = agents("b-machine", games={"Jeu": (gz("local"), None, 500)}, auto=True)
    settings = make_settings(tmp_path)
    associate(settings, b)
    bid = machine_ids(settings)["b-machine"]
    b["st"]["log"].clear()
    saves_store.record_state(settings, "jeu", bid, fp_of(gz("autre")))
    store_manager_version(settings, "jeu", gz("v2"))
    results = saves_sync.sync_auto(settings)
    assert [r["action"] for r in results] == ["conflit"]
    assert not writes(b) and b["st"]["games"]["Jeu"]["data"] == gz("local")
    assert saves_store.machine_state(settings, "jeu", bid) == fp_of(gz("autre"))
    status = saves_status.status(settings, ["Jeu"])
    assert status["games"][0]["conflict"] is True
    assert next(s for s in status["games"][0]["machines"] if s["id"] == bid)["conflict"] is True


def test_behind_with_unknown_base_pushes_the_heavier_manager_version(agents, tmp_path):
    """Base inconnue : règle de la taille. La partie du manager (1000 o) est nettement plus lourde que
    celle du client (100 o, mesurée après téléchargement) : elle est poussée."""
    local, v2 = tgz("local", 100, 500), tgz("v2", 1000, 400)
    b = agents("b-machine", games={"Jeu": (local, None, 500)}, auto=True)
    settings = make_settings(tmp_path)
    associate(settings, b)
    b["st"]["log"].clear()
    store_manager_version(settings, "jeu", v2)
    results = saves_sync.sync_auto(settings)
    assert [r["action"] for r in results] == ["poussée"]
    assert b["st"]["games"]["Jeu"]["data"] == v2
    assert saves_status.status(settings, ["Jeu"])["games"][0]["machines"][0]["action"] == "à jour"


def test_behind_never_touches_a_machine_without_auto(agents, tmp_path):
    b = agents("b-machine", games={"Jeu": (gz("v1"), None, 100)}, auto=False)
    settings = make_settings(tmp_path)
    associate(settings, b)
    bid = machine_ids(settings)["b-machine"]
    b["st"]["log"].clear()
    saves_store.record_state(settings, "jeu", bid, fp_of(gz("v1")))
    store_manager_version(settings, "jeu", gz("v2"))
    assert saves_sync.sync_auto(settings) == []
    assert not writes(b) and b["st"]["games"]["Jeu"]["data"] == gz("v1")
    status = saves_status.status(settings, ["Jeu"])
    assert status["games"][0]["conflict"] is False


def test_behind_reports_a_busy_machine_and_retries_it_later(agents, tmp_path):
    b = agents("b-machine", games={"Jeu": (gz("v1"), None, 100)}, auto=True, busy={"Jeu"})
    settings = make_settings(tmp_path)
    associate(settings, b)
    bid = machine_ids(settings)["b-machine"]
    saves_store.record_state(settings, "jeu", bid, fp_of(gz("v1")))
    current = store_manager_version(settings, "jeu", gz("v2"))
    results = saves_sync.sync_auto(settings)                       # pas d'exception
    assert [(r["action"], r["ok"]) for r in results] == [("jeu en cours", False)]
    assert saves_store.machine_state(settings, "jeu", bid) == fp_of(gz("v1"))
    b["st"]["busy"].clear()                                     # le jeu est fermé : au passage suivant
    assert [r["action"] for r in saves_sync.sync_auto(settings)] == ["poussée"]
    assert saves_store.machine_state(settings, "jeu", bid) == current


def test_behind_does_not_push_again_when_the_machine_reports_another_fingerprint(agents, tmp_path):
    """Après un envoi, la machine donne une empreinte différente de celle du manager : pas de nouvel
    envoi au passage suivant (pas de boucle) ; sa copie (qui paraît en avance) remonte une fois sur
    le manager, puis tout est stable."""
    b = agents("b-machine", games={"Jeu": (gz("v1"), None, 100)}, auto=True)
    settings = make_settings(tmp_path)
    associate(settings, b)
    bid = machine_ids(settings)["b-machine"]
    saves_store.record_state(settings, "jeu", bid, fp_of(gz("v1")))
    data = gz("v2")
    saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint="A" * 64, newest=900,
                size=len(data), profile=None, source="manager")
    assert [r["action"] for r in saves_sync.sync_auto(settings)] == ["poussée"]
    b["st"]["log"].clear()
    assert [r["action"] for r in saves_sync.sync_auto(settings)] == ["remontée"]
    assert not [e for e in writes(b) if e["method"] == "PUT"]
    assert saves_sync.sync_auto(settings) == []
    assert not [e for e in writes(b) if e["method"] == "PUT"]


def test_behind_ignores_a_machine_without_the_game(agents, tmp_path):
    b = agents("b-machine", games={}, auto=True)
    settings = make_settings(tmp_path)
    associate(settings, b)
    bid = machine_ids(settings)["b-machine"]
    b["st"]["log"].clear()
    store_manager_version(settings, "jeu", gz("v2"))
    assert saves_sync.sync_auto(settings) == []
    assert not writes(b) and saves_store.machine_state(settings, "jeu", bid) == ""


def test_behind_records_a_machine_that_already_has_the_version(agents, tmp_path):
    b = agents("b-machine", games={"Jeu": (gz("v2"), None, 100)}, auto=True)
    settings = make_settings(tmp_path)
    associate(settings, b)
    bid = machine_ids(settings)["b-machine"]
    b["st"]["log"].clear()
    current = store_manager_version(settings, "jeu", gz("v2"))
    assert saves_sync.sync_auto(settings) == []
    assert not writes(b) and saves_store.machine_state(settings, "jeu", bid) == current


def test_behind_skips_a_pass_while_another_one_runs(agents, tmp_path):
    b = agents("b-machine", games={"Jeu": (gz("v1"), None, 100)}, auto=True)
    settings = make_settings(tmp_path)
    associate(settings, b)
    b["st"]["log"].clear()
    store_manager_version(settings, "jeu", gz("v2"))
    saves_sync.BEHIND_LOCK.acquire()
    try:
        assert saves_sync.sync_auto(settings) == []
    finally:
        saves_sync.BEHIND_LOCK.release()
    assert not writes(b)


def test_put_from_a_pushes_to_b_but_not_back_to_a(agents, tmp_path, monkeypatch):
    a = agents("a-machine", games={"Jeu": (gz("a-old"), None, 100)}, auto=True)
    b = agents("b-machine", games={"Jeu": (gz("b-old"), None, 100)}, auto=True)
    settings = make_settings(tmp_path)
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(machine_api, "_background", lambda target, *args, **kwargs: target(*args, **kwargs))
    monkeypatch.setattr(machine_api, "GZIP_MAGIC", b"GZ")          # les faux agents ne connaissent que « GZ »
    associate(settings, a)
    associate(settings, b)
    ids = machine_ids(settings)
    # A se déclare au manager avec son jeton (seule son empreinte est gardée)
    set_saves_machine_field(settings, ids["a-machine"], "manager_token_sha256",
                            hashlib.sha256(b"jeton-a").hexdigest())
    saves_store.record_state(settings, "jeu", ids["b-machine"], fp_of(gz("b-old")))
    a["st"]["log"].clear()
    b["st"]["log"].clear()
    data = gz("a-new")
    response = TestClient(machines.machine_app).put(
        "/v1/saves/tar", params={"game": "Jeu"}, content=data,
        headers={"Authorization": "Bearer jeton-a", "X-Wsq-Machine": "a-sync", "Content-Type": "application/gzip",
                 "X-Wsq-Fingerprint": hashlib.sha256(data).hexdigest()})
    assert response.status_code == 200
    assert b["st"]["games"]["Jeu"]["data"] == data                  # poussée vers B
    # état de B : l'empreinte du manager (celle envoyée par A)
    assert saves_store.machine_state(settings, "jeu", ids["b-machine"]) == hashlib.sha256(data).hexdigest()
    assert not [e for e in a["st"]["log"] if e["path"] == "/v1/saves/list" or e["method"] == "PUT"]


def test_auto_push_interval_is_checked_saved_and_read_back(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    monkeypatch.setattr(deps, "settings", settings)
    client = TestClient(main.app, headers={"x-wsfs-token": ""})
    assert client.get("/api/config").json()["auto_push_interval"] == 120
    for bad in (-1, 86401):
        assert client.put("/api/config/auto_push", json={"seconds": bad}).status_code == 422
    assert client.put("/api/config/auto_push", json={"seconds": 0}).json()["auto_push_interval"] == 0
    assert json.loads(settings.runtime_config_file.read_text())["auto_push_interval"] == 0
    monkeypatch.setenv("WSQUASHFS_MGR_RUNTIME_CONFIG_FILE", str(settings.runtime_config_file))
    assert get_settings().auto_push_interval == 0


def test_auto_push_loop_runs_each_interval_until_shutdown(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    settings.auto_push_interval = 1
    settings.mode = "connecte"
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(background, "background_stop", threading.Event())
    calls = []
    monkeypatch.setattr(saves_sync, "sync_auto", lambda s, *a, **k: calls.append(s) or [])
    thread = threading.Thread(target=background.auto_push_loop, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not calls and time.monotonic() < deadline:
        time.sleep(0.05)
    background.background_stop.set()
    thread.join(timeout=5)
    assert calls == [settings] and not thread.is_alive()


def test_auto_push_loop_does_nothing_when_disabled(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    settings.auto_push_interval = 0
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(background, "background_stop", threading.Event())
    monkeypatch.setattr(background, "AUTO_PUSH_IDLE", 0.02)
    calls = []
    monkeypatch.setattr(saves_sync, "sync_auto", lambda s, *a, **k: calls.append(s) or [])
    thread = threading.Thread(target=background.auto_push_loop, daemon=True)
    thread.start()
    time.sleep(0.3)
    background.background_stop.set()
    thread.join(timeout=5)
    assert calls == [] and not thread.is_alive()


def test_put_does_not_push_when_auto_push_is_off(agents, tmp_path, monkeypatch):
    a = agents("a-machine", auto=True)
    b = agents("b-machine", games={"Jeu": (gz("b-old"), None, 100)}, auto=True)
    settings = make_settings(tmp_path, auto_push_interval=0)
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(machine_api, "_background", lambda target, *args, **kwargs: target(*args, **kwargs))
    monkeypatch.setattr(machine_api, "GZIP_MAGIC", b"GZ")
    associate(settings, a)
    associate(settings, b)
    ids = machine_ids(settings)
    set_saves_machine_field(settings, ids["a-machine"], "manager_token_sha256", hashlib.sha256(b"jeton-a").hexdigest())
    saves_store.record_state(settings, "jeu", ids["b-machine"], fp_of(gz("b-old")))   # B est en retard
    data = gz("a-new")
    response = TestClient(machines.machine_app).put(
        "/v1/saves/tar", params={"game": "Jeu"}, content=data,
        headers={"Authorization": "Bearer jeton-a", "X-Wsq-Machine": "a-sync", "Content-Type": "application/gzip",
                 "X-Wsq-Fingerprint": hashlib.sha256(data).hexdigest()})
    assert response.status_code == 200
    assert not [e for e in b["st"]["log"] if e["method"] == "PUT"] and b["st"]["games"]["Jeu"]["data"] == gz("b-old")


def test_manager_ui_url_given_to_the_machines(tmp_path):
    """Adresse de l'interface déclarée aux machines : ui_url si réglée (proxy), sinon l'hôte de
    machine_url sur le port de l'interface ; rien sans adresse du manager."""
    assert clients.manager_ui_url(make_settings(tmp_path)) == ""
    settings = make_settings(tmp_path, machine_url="https://10.1.1.1:8790")
    assert clients.manager_ui_url(settings) == f"http://10.1.1.1:{settings.port}"
    settings.ui_url = "https://wsq.example.lan/"
    assert clients.manager_ui_url(settings) == "https://wsq.example.lan/"


HEX_A, HEX_B, HEX_C = "ab" * 32, "cd" * 32, "ef" * 32


@pytest.mark.parametrize(("base", "client", "manager", "cn", "mn", "action"), [
    ("", "", "", 0, 0, "rien"),                              # ni l'un ni l'autre
    ("x", "", "", 0, 0, "rien"),
    ("x", "", "AB", 0, 0, "absente"),                        # le client n'a pas le jeu
    ("", "", "AB", 9, 1, "absente"),
    ("", "cd", "", 0, 0, "remonter"),                        # le manager n'a pas le jeu
    ("ef", "cd", "", 0, 0, "remonter"),
    ("", "ab", "AB", 0, 0, "à jour"),                        # même empreinte (casse ignorée)
    ("ab", "AB", "ab", 0, 0, "à jour"),
    ("zz", "ab", "AB", 0, 0, "à jour"),
    ("ab", "cd", "ab", 0, 0, "remonter"),                    # client en avance
    ("AB", "cd", "ab", 0, 0, "remonter"),
    ("cd", "CD", "ab", 0, 0, "descendre"),                   # client en retard
    ("cd", "cd", "AB", 9, 1, "descendre"),
    ("ef", "cd", "ab", 9, 1, "conflit"),                     # les deux ont changé
    ("EF", "cd", "AB", 0, 0, "conflit"),
    ("", "cd", "ab", 10, 5, "conflit"),                      # base inconnue, tailles inconnues : jamais
    ("", "cd", "ab", 4, 5, "conflit"),                       # la date seule (règle de la taille :
    ("", "cd", "ab", 5, 5, "conflit"),                       # contract/cases/sync-decisions.yaml)
])
def test_decide_three_way_table(base, client, manager, cn, mn, action):
    assert saves_sync.decide(base, client, manager, client_newest=cn, manager_newest=mn) == action


def test_decide_equal_content_is_a_false_conflict():
    kw = {"client_newest": 1, "manager_newest": 9}
    assert saves_sync.decide("ef", "cd", "ab", **kw, client_content="C1", manager_content="c1") == "à jour"
    assert saves_sync.decide("", "cd", "ab", **kw, client_content="C1", manager_content="C1") == "à jour"
    assert saves_sync.decide("ef", "cd", "ab", **kw, client_content="C1", manager_content="C2") == "conflit"
    assert saves_sync.decide("ef", "cd", "ab", **kw, client_content="", manager_content="") == "conflit"
    assert saves_sync.decide("ef", "cd", "ab", **kw, client_content="C1", manager_content="") == "conflit"


def test_decide_replaces_behind_action():
    assert not hasattr(saves, "behind_action")


def tgz(text: str, size: int, mtime: int) -> bytes:
    """Vraie archive (mesurable) : une sauvegarde de `size` octets datée `mtime`."""
    return save_tar({f"_profil_/Documents/{text}.sav": ((text * size)[:size].encode(), mtime)})


def store_data(settings, game, data: bytes, newest=900) -> str:
    saves_store.store(settings, game, part_with(settings, game, data), fingerprint=fp_of(data), newest=newest,
                      size=len(data), profile=None, source="manager")
    return fp_of(data)


def store_v(settings, game, text, newest=900, content=""):
    data = gz(text)
    saves_store.store(settings, game, part_with(settings, game, data), fingerprint=fp_of(data), newest=newest,
                size=len(data), profile=None, source="manager", content=content)
    return fp_of(data)


def one_auto(agents, tmp_path, games, **kw):
    b = agents("b-machine", games=games, auto=True, **kw)
    settings = make_settings(tmp_path)
    associate(settings, b)
    return b, settings, machine_ids(settings)["b-machine"]


def test_sync_false_conflict_with_equal_content_is_resolved_silently(agents, tmp_path):
    b, settings, bid = one_auto(agents, tmp_path, {"Jeu": (gz("local"), None, 500)}, contents={"Jeu": "C" * 64})
    store_v(settings, "jeu", "manager", content="c" * 64)
    saves_store.record_state(settings, "jeu", bid, "autre")
    b["st"]["log"].clear()
    assert saves_sync.sync_auto(settings) == []
    assert saves_store.machine_state(settings, "jeu", bid) == fp_of(gz("manager"))
    assert saves_store.conflict_versions(settings, "jeu") == [] and not writes(b)
    assert b["st"]["games"]["Jeu"]["data"] == gz("local")
    assert saves_store.current_content(settings, "jeu") == "c" * 64


def test_sync_ahead_client_goes_up_then_down_to_the_other_in_the_same_pass(agents, tmp_path):
    a = agents("a-machine", games={"Jeu": (gz("v2"), None, 950)}, auto=True)
    b = agents("b-machine", games={"Jeu": (gz("v1"), None, 100)}, auto=True)
    settings = make_settings(tmp_path)
    associate(settings, a)
    associate(settings, b)
    ids = machine_ids(settings)
    v1 = store_v(settings, "jeu", "v1")
    for name in ("a-machine", "b-machine"):
        saves_store.record_state(settings, "jeu", ids[name], v1)
    results = saves_sync.sync_auto(settings)
    assert [(r["action"], r["machine"], r["ok"]) for r in results] == [
        ("remontée", "a-machine", True), ("poussée", "b-machine", True)]
    v2 = fp_of(gz("v2"))
    assert saves_store.current_fingerprint(settings, "jeu") == v2
    assert b["st"]["games"]["Jeu"]["data"] == gz("v2")
    assert [saves_store.machine_state(settings, "jeu", ids[n]) for n in ("a-machine", "b-machine")] == [v2, v2]
    assert len(saves_store.archives(settings, "jeu")) == 1               # l'ancienne version du manager
    journal = (settings.state_dir / "history.jsonl").read_text(encoding="utf-8")
    assert "remontée" in journal and "poussée" in journal
    assert saves_sync.sync_auto(settings) == []                         # stable


def test_sync_true_conflict_keeps_the_client_copy_aside_without_touching_anything(agents, tmp_path):
    b, settings, bid = one_auto(agents, tmp_path, {"Jeu": (gz("local"), None, 500)})
    v1 = fp_of(gz("v1"))
    saves_store.record_state(settings, "jeu", bid, v1)
    current = store_v(settings, "jeu", "v2")
    b["st"]["log"].clear()
    first = saves_sync.sync_auto(settings)
    assert [(r["action"], r["ok"]) for r in first] == [("conflit", False)] and "à départager" in first[0]["message"]
    versions = saves_store.conflict_versions(settings, "jeu")
    assert len(versions) == 1 and versions[0]["machine_id"] == bid
    assert versions[0]["fingerprint"] == fp_of(gz("local")) and versions[0]["name"].endswith(f"-conflit-{bid}")
    d = saves_store.reserve_dir(settings, "jeu")
    assert (d / "current.tar.gz").read_bytes() == gz("v2") and saves_store.current_fingerprint(settings, "jeu") == current
    assert versions[0]["path"].read_bytes() == gz("local")
    assert saves_store.machine_state(settings, "jeu", bid) == v1
    assert b["st"]["games"]["Jeu"]["data"] == gz("local") and not writes(b)
    journal_size = (settings.state_dir / "history.jsonl").stat().st_size
    second = saves_sync.sync_auto(settings)                              # pas de doublon, pas de nouvelle entrée
    assert [r["action"] for r in second] == ["conflit"]
    assert len(saves_store.conflict_versions(settings, "jeu")) == 1
    assert (settings.state_dir / "history.jsonl").stat().st_size == journal_size
    # jamais élaguée, et absente des versions datées
    for n in range(6):
        store_v(settings, "jeu", f"w{n}")
    assert len(saves_store.archives(settings, "jeu")) == saves_store.KEEP_ARCHIVES
    assert len(saves_store.conflict_versions(settings, "jeu")) == 1 and versions[0]["path"].exists()
    status = saves_status.status(settings, ["Jeu"])["games"][0]
    assert status["conflict"] is True
    assert [c["machine_id"] for c in status["conflicts"]] == [bid]


def test_sync_game_missing_from_the_manager_comes_up(agents, tmp_path):
    _b, settings, bid = one_auto(agents, tmp_path, {"Jeu": (gz("seul"), None, 500)})
    results = saves_sync.sync_auto(settings)
    assert [(r["game"], r["action"], r["ok"]) for r in results] == [("jeu", "remontée", True)]
    assert saves_store.reserve_games(settings) == ["jeu"]
    assert saves_store.machine_state(settings, "jeu", bid) == fp_of(gz("seul"))


def agent_put(settings, monkeypatch, agent_id, data, **headers):
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(machine_api, "_background", lambda target, *args, **kwargs: target(*args, **kwargs))
    monkeypatch.setattr(machine_api, "GZIP_MAGIC", b"GZ")
    set_saves_machine_field(settings, agent_id, "manager_token_sha256", hashlib.sha256(b"jeton-a").hexdigest())
    return TestClient(machines.machine_app).put(
        "/v1/saves/tar", params={"game": "Jeu"}, content=data,
        headers={"Authorization": "Bearer jeton-a", "X-Wsq-Machine": "a-sync", "Content-Type": "application/gzip",
                 "X-Wsq-Fingerprint": hashlib.sha256(data).hexdigest(), **headers})


def test_agent_upload_in_conflict_is_kept_aside(agents, tmp_path, monkeypatch):
    _a, settings, aid = one_auto(agents, tmp_path, {})
    store_v(settings, "jeu", "manager")
    saves_store.record_state(settings, "jeu", aid, fp_of(gz("ancien")))
    data = gz("a-new")
    response = agent_put(settings, monkeypatch, aid, data, **{"X-Wsq-Content": "d" * 64, "X-Wsq-Newest": "5"})
    assert response.status_code == 200 and response.json()["conflict"] is True
    assert saves_store.reserve_dir(settings, "jeu").joinpath("current.tar.gz").read_bytes() == gz("manager")
    versions = saves_store.conflict_versions(settings, "jeu")
    assert [(v["machine_id"], v["content"]) for v in versions] == [(aid, "d" * 64)]
    assert versions[0]["path"].read_bytes() == data
    assert saves_store.machine_state(settings, "jeu", aid) == fp_of(gz("ancien"))
    again = agent_put(settings, monkeypatch, aid, data)             # même copie : pas de doublon
    assert again.json()["conflict"] is True and len(saves_store.conflict_versions(settings, "jeu")) == 1
    assert agent_put(settings, monkeypatch, aid, data, **{"X-Wsq-Content": "zz"}).status_code == 400


def test_agent_upload_behind_replaces_nothing_and_triggers_a_push(agents, tmp_path, monkeypatch):
    a, settings, aid = one_auto(agents, tmp_path, {"Jeu": (gz("ancien"), None, 100)})
    old = hashlib.sha256(gz("ancien")).hexdigest()               # empreinte envoyée par agent_put
    saves_store.record_state(settings, "jeu", aid, old)
    manager = store_v(settings, "jeu", "manager")
    archives_before = saves_store.archives(settings, "jeu")
    a["st"]["log"].clear()
    settings.auto_push_interval = 0                                # synchro lancée à la main plus bas
    response = agent_put(settings, monkeypatch, aid, gz("ancien"))
    assert response.status_code == 200 and response.json() == {"fingerprint": manager, "archived": "", "behind": True}
    d = saves_store.reserve_dir(settings, "jeu")
    assert (d / "current.tar.gz").read_bytes() == gz("manager")
    # La copie du client, qui va être remplacée, est gardée dans l'historique (une seule fois)
    [kept] = [n for n in saves_store.archives(settings, "jeu") if n not in archives_before]
    assert (d / f"{kept}.tar.gz").read_bytes() == gz("ancien")
    assert saves_store.conflict_versions(settings, "jeu") == []
    settings.auto_push_interval = 120
    calls = []
    monkeypatch.setattr(saves_sync, "sync_auto", lambda *args, **kw: calls.append((args[1:], kw)) or [])
    agent_put(settings, monkeypatch, aid, gz("ancien"))
    assert calls == [((['jeu'],), {})]                            # lancée sans exclure ce client


def test_agent_upload_same_content_writes_nothing_but_the_base(agents, tmp_path, monkeypatch):
    _a, settings, aid = one_auto(agents, tmp_path, {})
    manager = store_v(settings, "jeu", "manager", content="c" * 64)
    saves_store.record_state(settings, "jeu", aid, "autre")
    response = agent_put(settings, monkeypatch, aid, gz("differente"), **{"X-Wsq-Content": "C" * 64})
    assert response.json() == {"fingerprint": manager, "archived": "", "same": True}
    assert saves_store.reserve_dir(settings, "jeu").joinpath("current.tar.gz").read_bytes() == gz("manager")
    assert saves_store.archives(settings, "jeu") == [] and saves_store.conflict_versions(settings, "jeu") == []
    assert saves_store.machine_state(settings, "jeu", aid) == manager
    assert saves_store.reserve_meta(settings, "jeu")["fingerprint"] == manager


def test_agent_upload_ahead_stores_content(agents, tmp_path, monkeypatch):
    _a, settings, aid = one_auto(agents, tmp_path, {})
    v1 = store_v(settings, "jeu", "v1")
    saves_store.record_state(settings, "jeu", aid, v1)
    data = gz("v2")
    response = agent_put(settings, monkeypatch, aid, data, **{"X-Wsq-Content": "e" * 64})
    assert response.status_code == 200 and "conflict" not in response.json()
    assert saves_store.current_content(settings, "jeu") == "e" * 64
    assert saves_store.conflict_versions(settings, "jeu") == []


def make_conflict(settings, game, machine_id, text, fingerprint=None):
    return saves_store.store_conflict(settings, game, part_with(settings, game, gz(text)), machine_id=machine_id,
                                fingerprint=fingerprint or fp_of(gz(text)), newest=700, size=3,
                                source="steamdeck", content="k" * 64)


def test_resolve_keep_manager_archives_the_conflict_versions(tmp_path):
    settings = make_settings(tmp_path)
    current = store_v(settings, "jeu", "manager")
    made = make_conflict(settings, "jeu", "m1", "client")
    assert made["created"] and not make_conflict(settings, "jeu", "m1", "client")["created"]
    result = saves_actions.resolve(settings, "jeu", "manager")
    assert result["ok"] and saves_store.conflict_versions(settings, "jeu") == []
    assert saves_store.current_fingerprint(settings, "jeu") == current
    assert len(saves_store.archives(settings, "jeu")) == 1
    d = saves_store.reserve_dir(settings, "jeu")
    assert (d / f"{saves_store.archives(settings, 'jeu')[0]}.tar.gz").read_bytes() == gz("client")
    assert saves_store.machine_state(settings, "jeu", "m1") == fp_of(gz("client"))    # il descendra à la synchro


def test_resolve_keep_a_conflict_version_makes_it_current(tmp_path):
    settings = make_settings(tmp_path)
    store_v(settings, "jeu", "manager")
    first = make_conflict(settings, "jeu", "m1", "client1")
    make_conflict(settings, "jeu", "m2", "client2")
    saves_actions.resolve(settings, "jeu", first["name"])
    d = saves_store.reserve_dir(settings, "jeu")
    assert (d / "current.tar.gz").read_bytes() == gz("client1")
    assert saves_store.current_fingerprint(settings, "jeu") == fp_of(gz("client1"))
    assert saves_store.current_content(settings, "jeu") == "k" * 64
    assert saves_store.conflict_versions(settings, "jeu") == []
    datas = sorted((d / f"{n}.tar.gz").read_bytes() for n in saves_store.archives(settings, "jeu"))
    assert datas == [gz("client2"), gz("manager")]                  # ancienne courante + version écartée
    assert saves_store.machine_state(settings, "jeu", "m2") == fp_of(gz("client2"))
    with pytest.raises(ManagerError, match="inconnue"):
        saves_actions.resolve(settings, "jeu", "n'existe-pas")


def test_resolve_task_pushes_to_clients_that_are_behind(agents, tmp_path):
    a = agents("a-machine", games={"Jeu": (gz("client"), None, 700)}, auto=True)
    b = agents("b-machine", games={"Jeu": (gz("manager"), None, 100)}, auto=True)
    settings = make_settings(tmp_path)
    associate(settings, a)
    associate(settings, b)
    ids = machine_ids(settings)
    manager = store_v(settings, "jeu", "manager")
    saves_store.record_state(settings, "jeu", ids["a-machine"], fp_of(gz("ancien")))
    saves_store.record_state(settings, "jeu", ids["b-machine"], manager)
    saves_sync.sync_auto(settings)                                       # vrai conflit pour A
    [_version] = saves_store.conflict_versions(settings, "jeu")
    task = Task(id="r1", kind="saves", params={"op": "resolve", "game": "Jeu", "keep": "manager", "push": True})
    saves_actions.run_saves(settings, task, Job())
    assert a["st"]["games"]["Jeu"]["data"] == gz("manager")         # A descend
    assert b["st"]["games"]["Jeu"]["data"] == gz("manager")
    assert saves_store.conflict_versions(settings, "jeu") == []


def test_resolve_keep_manager_without_stored_version_sends_it_to_the_client(agents, tmp_path):
    manager = tgz("manager", 1000, 400)
    b, settings, _bid = one_auto(agents, tmp_path, {"Jeu": (tgz("local", 100, 500), None, 500)}, version="21")
    store_data(settings, "jeu", manager)                             # base inconnue, partie plus légère
    row = saves_status.status(settings, ["Jeu"])["games"][0]
    assert row["machines"][0]["action"] == "descendre" and row["conflicts"] == [] and not row["conflict"]
    task = Task(id="r2", kind="saves", params={"op": "resolve", "game": "Jeu", "keep": "manager", "push": True})
    saves_actions.run_saves(settings, task, Job())
    assert b["st"]["games"]["Jeu"]["data"] == manager             # poussée par la tâche (action « descendre »)
    after = saves_status.status(settings, ["Jeu"], refresh=True)["games"][0]
    assert after["machines"][0]["action"] == "à jour" and not after["conflict"]


def test_resolve_keep_manager_leaves_an_older_client_to_the_push(agents, tmp_path):
    """Pas de conflit (base inconnue, partie plus légère) : le départage ne marque rien ; le client est
    « en retard » et c'est la poussée (descendre) qui lui envoie la version du manager."""
    _b, settings, bid = one_auto(agents, tmp_path, {"Jeu": (tgz("local", 100, 500), None, 500)}, version="21")
    store_data(settings, "jeu", tgz("manager", 1000, 400))
    result = saves_actions.resolve(settings, "jeu", "manager")
    assert result["ok"] and result["behind"] == []
    assert saves_store.machine_state(settings, "jeu", bid) == ""
    assert saves_status.status(settings, ["Jeu"])["games"][0]["machines"][0]["action"] == "descendre"


def test_resolve_keep_client_makes_its_copy_current(agents, tmp_path):
    _b, settings, bid = one_auto(agents, tmp_path, {"Jeu": (gz("local"), None, 500)})
    store_v(settings, "jeu", "manager")
    result = saves_actions.resolve(settings, "jeu", f"client:{bid}")
    assert result["ok"] and "retenue" in result["message"]
    d = saves_store.reserve_dir(settings, "jeu")
    assert (d / "current.tar.gz").read_bytes() == gz("local")
    assert [(d / f"{n}.tar.gz").read_bytes() for n in saves_store.archives(settings, "jeu")] == [gz("manager")]
    assert saves_store.machine_state(settings, "jeu", bid) == fp_of(gz("local"))
    after = saves_status.status(settings, ["Jeu"], refresh=True)["games"][0]
    assert after["machines"][0]["action"] == "à jour" and not after["conflict"]


def test_resolve_keep_client_needs_a_reachable_client_with_the_game(agents, tmp_path):
    b, settings, bid = one_auto(agents, tmp_path, {})
    store_v(settings, "jeu", "manager")
    with pytest.raises(ManagerError, match="n'a pas ce jeu"):
        saves_actions.resolve(settings, "jeu", f"client:{bid}")
    with pytest.raises(ManagerError, match="client inconnu"):
        saves_actions.resolve(settings, "jeu", "client:inconnu")
    b["st"]["token"] = "autre"
    with pytest.raises(ManagerError, match="injoignable"):
        saves_actions.resolve(settings, "jeu", f"client:{bid}")


def test_resolve_with_nothing_to_settle_is_ok(agents, tmp_path):
    _b, settings, _bid = one_auto(agents, tmp_path, {"Jeu": (gz("manager"), None, 900)})
    store_v(settings, "jeu", "manager")
    result = saves_actions.resolve(settings, "jeu", "manager")
    assert result["ok"] and result["message"] == "rien à départager"


def test_api_resolve_refuses_an_unknown_client(api):
    client, settings, _ = api
    store_v(settings, "jeu", "manager")
    response = client.post("/api/saves/resolve", json={"game": "Jeu", "keep": "client:fantome"})
    assert response.status_code == 422 and "client inconnu" in response.json()["detail"]


def test_client_declared_base_is_the_fallback(agents, tmp_path):
    b, settings, bid = one_auto(agents, tmp_path, {"Jeu": (gz("local"), None, 500)})
    manager = store_v(settings, "jeu", "manager")
    meta_path = saves_store.reserve_dir(settings, "jeu") / "meta.json"
    before = meta_path.read_bytes()
    b["st"]["states"] = {"Jeu": manager}                            # le client déclare avoir eu la version du manager
    machine = saves_status.status(settings, ["Jeu"])["games"][0]["machines"][0]
    assert (machine["action"], machine["base_source"]) == ("remonter", "client")
    assert meta_path.read_bytes() == before                         # status n'écrit rien
    assert saves_store.machine_state(settings, "jeu", bid) == ""
    b["st"]["states"] = {"Jeu": fp_of(gz("local"))}                 # client non modifié, manager différent
    machine = saves_status.status(settings, ["Jeu"])["games"][0]["machines"][0]
    assert (machine["action"], machine["base_source"]) == ("descendre", "client")
    b["st"]["states"] = {}                                          # base inconnue, copies non mesurées :
    machine = saves_status.status(settings, ["Jeu"])["games"][0]["machines"][0]
    assert (machine["action"], machine["base_source"]) == ("conflit", "")      # jamais la date seule


def test_manager_base_wins_over_the_client_declared_one(agents, tmp_path):
    b, settings, bid = one_auto(agents, tmp_path, {"Jeu": (gz("local"), None, 500)})
    manager = store_v(settings, "jeu", "manager")
    saves_store.record_state(settings, "jeu", bid, fp_of(gz("local")))    # le manager : client non modifié
    b["st"]["states"] = {"Jeu": manager}                            # le client dirait l'inverse
    machine = saves_status.status(settings, ["Jeu"])["games"][0]["machines"][0]
    assert (machine["action"], machine["base_source"]) == ("descendre", "manager")


def test_sync_auto_uses_the_client_declared_base(agents, tmp_path):
    b, settings, bid = one_auto(agents, tmp_path, {"Jeu": (gz("local"), None, 500)})
    manager = store_v(settings, "jeu", "manager")
    b["st"]["states"] = {"Jeu": manager}
    [result] = saves_sync.sync_auto(settings)
    assert result["action"] == "remontée" and saves_store.conflict_versions(settings, "jeu") == []
    assert saves_store.current_fingerprint(settings, "jeu") == fp_of(gz("local"))
    assert saves_store.machine_state(settings, "jeu", bid) == fp_of(gz("local"))


def test_status_exposes_action_content_and_conflicts(agents, tmp_path):
    _b, settings, bid = one_auto(agents, tmp_path, {"Jeu": (gz("v1"), None, 100), "Autre": (gz("x"), None, 5)},
                                contents={"Jeu": "c" * 64})
    v1 = store_v(settings, "jeu", "v1")
    saves_store.record_state(settings, "jeu", bid, v1)
    store_v(settings, "jeu", "v2")
    games = {g["game"]: g for g in saves_status.status(settings)["games"]}
    machine = games["jeu"]["machines"][0]
    assert (machine["action"], machine["content"], machine["conflict"]) == ("descendre", "c" * 64, False)
    assert games["jeu"]["conflicts"] == []
    assert games["autre"]["machines"][0]["action"] == "remonter"
    made = make_conflict(settings, "jeu", bid, "copie")
    jeu = saves_status.status(settings, ["Jeu"])["games"][0]
    assert jeu["conflict"] is True and jeu["machines"][0]["conflict"] is True
    assert jeu["conflicts"] == [{"name": made["name"], "machine_id": bid, "source": "steamdeck", "newest": 700,
                                 "size": 3, "fingerprint": fp_of(gz("copie"))}]


def test_status_skips_an_unreachable_client_for_a_while(agents, tmp_path):
    b, settings, _bid = one_auto(agents, tmp_path, {"Jeu": (gz("v1"), None, 100)})
    b["st"]["token"] = "autre"                                      # refuse désormais : injoignable
    first = saves_status.status(settings)
    assert first["machines"][0]["ok"] is False and first["machines"][0]["message"]
    b["st"]["log"].clear()
    second = saves_status.status(settings)
    assert not b["st"]["log"]                                       # sautée : aucune requête
    assert second["machines"][0]["ok"] is False and second["machines"][0]["message"] == first["machines"][0]["message"]
    saves_status.status(settings, refresh=True)
    assert b["st"]["log"]                                           # refresh la contourne
    b["st"]["token"] = TOKEN
    assert saves_status.status(settings, refresh=True)["machines"][0]["ok"] is True
    assert saves_status.status(settings)["machines"][0]["ok"] is True      # la réussite efface le cache


def test_api_resolve_validates_the_version(api):
    client, settings, _queue = api
    store_v(settings, "jeu", "manager")
    made = make_conflict(settings, "jeu", "m1", "client")
    assert client.post("/api/saves/resolve", json={"game": "Jeu", "keep": "inconnue"}).status_code == 422
    assert client.post("/api/saves/resolve", json={"game": "../x", "keep": "manager"}).status_code == 422
    response = client.post("/api/saves/resolve", json={"game": "Jeu", "keep": made["name"], "push": False})
    assert response.status_code == 200 and "task" in response.json()


def test_steambox_icon_can_be_chosen(agents, tmp_path):
    sb = agents("sb", os_name="steamos")
    settings = make_settings(tmp_path)
    associate(settings, sb)
    mid = machine_ids(settings)["sb"]
    assert clients.set_icon(settings, mid, "steambox")["icon"] == "steambox"
    assert clients.machine_rows(settings)[0]["icon"] == "steambox"


def test_client_order_is_saved_and_applied_to_rows(agents, tmp_path):
    first, second = agents("alpha"), agents("beta")
    settings = make_settings(tmp_path)
    associate(settings, first)
    associate(settings, second)
    ids = machine_ids(settings)
    assert [r["name"] for r in clients.machine_rows(settings)] == ["alpha", "beta"]
    assert clients.set_machine_order(settings, [ids["beta"], ids["alpha"]]) == [ids["beta"], ids["alpha"]]
    assert [r["name"] for r in clients.machine_rows(settings)] == ["beta", "alpha"]
    assert [m["name"] for m in saves_status.status(settings)["machines"]] == ["beta", "alpha"]
    # un client absent de l'ordre enregistré passe en dernier
    save_saves_order(settings, [ids["beta"]])
    assert [r["name"] for r in clients.machine_rows(settings)] == ["beta", "alpha"]


def test_client_order_must_list_each_client_once(agents, tmp_path):
    settings = make_settings(tmp_path)
    associate(settings, agents("alpha"))
    associate(settings, agents("beta"))
    ids = machine_ids(settings)
    with pytest.raises(ValueError):
        clients.set_machine_order(settings, [ids["alpha"]])                    # incomplet
    with pytest.raises(ValueError):
        clients.set_machine_order(settings, [ids["alpha"], ids["alpha"]])      # doublon
    with pytest.raises(ValueError):
        clients.set_machine_order(settings, [ids["alpha"], "inconnu"])        # inconnu


def test_record_state_date_la_synchro_et_synced_times_prend_la_plus_recente(tmp_path, monkeypatch):
    """Dernière synchro : datée par client à chaque échange noté ; celle du jeu est la plus récente,
    à défaut la dernière réception par le manager (échanges notés avant ces dates)."""
    settings = make_settings(tmp_path)
    store_manager_version(settings, "jeu", gz("v1"))
    by_machine, last = saves_store.synced_times(settings, "jeu")
    assert by_machine == {} and last > 0                        # fetched_at de la version reçue
    monkeypatch.setattr(saves_store.time, "time", lambda: 2_000_000_000)
    saves_store.record_state(settings, "jeu", "aaaa0001", fp_of(gz("v1")))
    monkeypatch.setattr(saves_store.time, "time", lambda: 2_000_000_500)
    saves_store.record_state(settings, "jeu", "bbbb0002", fp_of(gz("v1")))
    assert saves_store.synced_times(settings, "jeu") == ({"aaaa0001": 2_000_000_000, "bbbb0002": 2_000_000_500}, 2_000_000_500)
    assert saves_store.synced_times(settings, "Absent") == ({}, 0)


def test_reserve_dir_hors_state(tmp_path):
    """WSQUASHFS_MGR_RESERVE_DIR : la réserve quitte state_dir (montage /backup du conteneur)."""
    base = Settings(state_dir=tmp_path / "state", runtime_config_file=tmp_path / "config.json")
    assert saves_store.reserve_root(base) == tmp_path / "state" / saves_store.RESERVE_DIR
    moved = Settings(state_dir=tmp_path / "state", runtime_config_file=tmp_path / "config.json",
                     reserve_dir=tmp_path / "backup")
    assert saves_store.reserve_dir(moved, "Jeu") == tmp_path / "backup" / "Jeu"


def _three_versions(settings):
    for i in range(3):
        data = gz(f"v{i}")
        saves_store.store(settings, "jeu", part_with(settings, "jeu", data), fingerprint=f"F{i}", newest=100 + i,
                          size=len(data), profile=None, source=f"client{i}")
    saves_store.record_state(settings, "jeu", "steambox", "F2")


def test_restore_version_swaps_and_keeps_current_archived(tmp_path):
    settings = make_settings(tmp_path)
    _three_versions(settings)
    versions = saves_store.archive_versions(settings, "jeu")
    assert [v["newest"] for v in versions] == [101, 100] and versions[0]["source"] == "client1"
    assert versions[0]["archived_at"] > 0
    oldest = versions[-1]["name"]
    done = saves_store.restore_version(settings, "jeu", oldest)
    d = saves_store.reserve_dir(settings, "jeu")
    assert done["ok"] and done["archived"]
    assert (d / "current.tar.gz").read_bytes() == gz("v0")
    meta = saves_store.reserve_meta(settings, "jeu")
    assert meta["fingerprint"] == "F0" and meta["newest"] == 100 and meta["restored_from"] == oldest
    assert meta["states"] == {"steambox": "F2"}            # états d'aujourd'hui : steambox paraît en retard
    after = saves_store.archive_versions(settings, "jeu")
    assert sorted(v["newest"] for v in after) == [101, 102]  # l'ancienne courante est archivée, rien de perdu
    assert not (d / f"{oldest}.tar.gz").exists() and not (d / f"{oldest}.json").exists()
    back = next(v["name"] for v in after if v["newest"] == 102)
    saves_store.restore_version(settings, "jeu", back)        # et on peut revenir en arrière
    assert (d / "current.tar.gz").read_bytes() == gz("v2")


def test_restore_version_unknown_is_refused(tmp_path):
    settings = make_settings(tmp_path)
    _three_versions(settings)
    with pytest.raises(ManagerError, match="version inconnue"):
        saves_store.restore_version(settings, "jeu", "20000101-000000")
    assert saves_store.reserve_meta(settings, "jeu")["fingerprint"] == "F2"


def test_api_versions_and_restore(api):
    client, settings, _queue = api
    _three_versions(settings)
    listed = client.get("/api/saves/versions", params={"game": "Jeu"}).json()["versions"]
    assert len(listed) == 2
    bad = client.post("/api/saves/restore", json={"game": "Jeu", "version": "20000101-000000"})
    assert bad.status_code == 422 and "version inconnue" in bad.json()["detail"]
    ok = client.post("/api/saves/restore", json={"game": "Jeu", "version": listed[1]["name"], "push": False})
    assert ok.status_code == 200 and ok.json()["task"]


# ------------------------------------------------------------------ sauvegardes par clé (règle de nommage)

def keyed_reserve(settings: Settings, key: str, data: bytes, name: str = "", appid: str = "") -> None:
    """Contexte `key` de la réserve (après migration) : version courante et identité."""
    saves_store.store(settings, key, part_with(settings, key, data), fingerprint=fp_of(data), newest=9,
                      size=len(data), profile=None, source="x")
    meta = saves_store.reserve_meta(settings, key)
    meta.update({k: v for k, v in (("name", name), ("appid", appid)) if v})
    (saves_store.reserve_dir(settings, key) / saves_store.META).write_text(json.dumps(meta), encoding="utf-8")


def library(settings: Settings, tmp: Path, *images: str) -> None:
    """Bibliothèque roms/win avec ces images (fichiers vides suffisent au relevé des noms)."""
    win = tmp / "roms" / "win"
    win.mkdir(parents=True, exist_ok=True)
    for image in images:
        (win / image).write_bytes(b"img")
    settings.roms_dirs = [str(tmp / "roms")]


def test_old_agent_with_old_name_groups_with_key_and_is_addressed_by_its_name(agents, tmp_path):
    # Steam Deck hors ligne de retour, agent 16, dossier encore à l'ancien nom : même contexte que la
    # clé, et chaque appel lui renvoie son propre nom (c'est celui de son dossier)
    deck = agents("steamdeck", games={"Split Fiction": (gz("deck"), None, 5)}, version="16")
    settings = make_settings(tmp_path)
    associate(settings, deck)
    deck_id = machine_ids(settings)["steamdeck"]
    keyed_reserve(settings, "splitfiction", gz("reserve"), name="Split Fiction")
    [row] = saves_status.status(settings, refresh=True)["games"]
    assert row["game"] == "splitfiction" and row["label"] == "Split Fiction"
    [state] = row["machines"]
    assert state["state"] == "présente" and state["fingerprint"] == fp_of(gz("deck"))
    result = saves_sync.push(settings, [deck_id], ["splitfiction"])
    assert all(r["ok"] for r in result["results"]), result
    puts = [e["game"] for e in deck["st"]["log"] if e["method"] == "PUT"]
    acks = [e["body"]["game"] for e in deck["st"]["log"] if e["path"] == "/v1/saves/state"]
    assert puts == ["Split Fiction"] and acks == ["Split Fiction"]
    assert set(deck["st"]["games"]) == {"Split Fiction"}               # pas de second dossier « splitfiction »
    deck["st"]["games"]["Split Fiction"] = fake_game((gz("partie"), None, 50))
    pulled = saves_sync.pull(settings, deck_id, ["splitfiction"])
    assert [r["game"] for r in pulled["results"]] == ["splitfiction"] and pulled["results"][0]["ok"]
    assert saves_store.reserve_games(settings) == ["splitfiction"]      # GET « Split Fiction » : sinon 404
    assert (saves_store.reserve_dir(settings, "splitfiction") / "current.tar.gz").read_bytes() == gz("partie")


def test_old_agent_delete_and_legacy_ui_name_use_the_key(agents, tmp_path):
    deck = agents("steamdeck", games={"Split Fiction": (gz("deck"), None, 5)}, version="16")
    settings = make_settings(tmp_path)
    associate(settings, deck)
    keyed_reserve(settings, "splitfiction", gz("reserve"), name="Split Fiction")
    # une page restée ouverte envoie encore le nom d'affichage : résolu vers la clé
    result = saves_sync.delete(settings, [machine_ids(settings)["steamdeck"]], ["Split Fiction"], manager=True)
    assert [r["game"] for r in result["results"]] == ["splitfiction", "splitfiction"]
    assert [e["game"] for e in deck["st"]["log"] if e["method"] == "DELETE"] == ["Split Fiction"]
    assert saves_store.current_fingerprint(settings, "splitfiction") == ""


def test_agent_17_listing_by_key(agents, tmp_path):
    box = agents("steambox", games={"splitfiction": (gz("box"), None, 5)}, version="17",
                 labels={"splitfiction": "Split Fiction"}, appids={"splitfiction": "42"})
    settings = make_settings(tmp_path)
    library(settings, tmp_path, "Split Fiction (2025).wsquashfs")
    associate(settings, box)
    [row] = saves_status.status(settings, refresh=True)["games"]
    assert row["game"] == "splitfiction" and row["label"] == "Split Fiction (2025)"    # nom de l'image
    assert row["machines"][0]["state"] == "présente" and row["image"] is True
    pulled = saves_sync.pull(settings, machine_ids(settings)["steambox"], None)
    assert [r["game"] for r in pulled["results"]] == ["splitfiction"]
    assert saves_store.reserve_meta(settings, "splitfiction")["appid"] == "42"         # identité notée


def test_agent_17_label_when_no_image(agents, tmp_path):
    box = agents("steambox", games={"splitfiction": (gz("box"), None, 5)}, version="17",
                 labels={"splitfiction": "Split Fiction"})
    settings = make_settings(tmp_path)
    associate(settings, box)
    [row] = saves_status.status(settings, refresh=True)["games"]
    assert row["game"] == "splitfiction" and row["label"] == "Split Fiction"


def test_appid_groups_two_names(agents, tmp_path):
    one = agents("steambox", games={"splitfiction": (gz("a"), None, 5)}, version="17",
                 labels={"splitfiction": "Split Fiction"}, appids={"splitfiction": "42"})
    two = agents("aibox", games={"splitfictionfriendspass": (gz("b"), None, 6)}, version="17",
                 labels={"splitfictionfriendspass": "Split Fiction Friend's Pass"},
                 appids={"splitfictionfriendspass": "42"})
    settings = make_settings(tmp_path)
    associate(settings, one)
    associate(settings, two)
    [row] = saves_status.status(settings, refresh=True)["games"]
    assert row["game"] == "splitfiction"
    assert sorted(m["state"] for m in row["machines"]) == ["en retard", "plus avancée"]
    # chaque client reçoit le nom qu'il a lui-même listé (son dossier), pas la clé du groupe
    saves_sync.pull(settings, machine_ids(settings)["steambox"], ["splitfiction"])     # numéro 42 noté
    assert saves_store.reserve_meta(settings, "splitfiction")["appid"] == "42"
    saves_sync.push(settings, [machine_ids(settings)["aibox"]], ["splitfiction"])
    assert [e["game"] for e in two["st"]["log"] if e["method"] == "PUT"] == ["splitfictionfriendspass"]


def test_appid_carried_by_the_reserve_groups_an_agent_17_name(agents, tmp_path):
    box = agents("steambox", games={"splitfictionfriendspass": (gz("b"), None, 6)}, version="17",
                 appids={"splitfictionfriendspass": "42"})
    settings = make_settings(tmp_path)
    associate(settings, box)
    keyed_reserve(settings, "splitfiction", gz("reserve"), name="Split Fiction", appid="42")
    [row] = saves_status.status(settings, refresh=True)["games"]
    assert row["game"] == "splitfiction" and row["label"] == "Split Fiction"


def put_as(settings, monkeypatch, agent_id: str, game: str, data: bytes):
    """Envoi d'un lanceur (machine_api PUT /v1/saves/tar) sous le nom `game`."""
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(machine_api, "_background", lambda target, *args, **kwargs: None)
    monkeypatch.setattr(machine_api, "GZIP_MAGIC", b"GZ")
    set_saves_machine_field(settings, agent_id, "manager_token_sha256", hashlib.sha256(b"jeton-a").hexdigest())
    return TestClient(machines.machine_app).put(
        "/v1/saves/tar", params={"game": game}, content=data,
        headers={"Authorization": "Bearer jeton-a", "X-Wsq-Machine": "a-sync", "Content-Type": "application/gzip",
                 "X-Wsq-Fingerprint": hashlib.sha256(data).hexdigest()})


def test_put_of_an_appid_grouped_name_goes_to_its_key_without_a_ghost(agents, tmp_path, monkeypatch):
    # Le lanceur 17 n'envoie pas de numéro Steam : le regroupement par numéro est retenu (alias du
    # contexte) pour que ses envois rejoignent la clé, sans contexte fantôme
    one = agents("steambox", games={"splitfiction": (gz("a"), None, 5)}, version="17",
                 labels={"splitfiction": "Split Fiction"}, appids={"splitfiction": "42"})
    two = agents("aibox", games={"splitfictionfriendspass": (gz("b"), None, 6)}, version="17",
                 labels={"splitfictionfriendspass": "Split Fiction Friend's Pass"},
                 appids={"splitfictionfriendspass": "42"})
    settings = make_settings(tmp_path)
    associate(settings, one)
    associate(settings, two)
    ids = machine_ids(settings)
    saves_sync.pull(settings, ids["steambox"], ["splitfiction"])
    saves_status.status(settings, refresh=True)
    assert saves_store.reserve_meta(settings, "splitfiction")["aliases"] == ["splitfictionfriendspass"]
    response = put_as(settings, monkeypatch, ids["aibox"], "splitfictionfriendspass", gz("partie"))
    assert response.status_code == 200, response.text
    assert saves_store.reserve_games(settings) == ["splitfiction"]
    [row] = saves_status.status(settings, refresh=True)["games"]
    assert row["game"] == "splitfiction" and row["label"] == "Split Fiction"
    assert saves_store.reserve_meta(settings, "splitfiction")["name"] == "Split Fiction"   # l'alias n'est pas un libellé


def test_placeholder_appids_never_group(tmp_path):
    settings = make_settings(tmp_path)
    resolver = saves_keys.Resolver(settings)
    resolver.learn([{"jeuun": {"appid": "480"}, "jeudeux": {"appid": "480"}, "trois": {"appid": "abc"}}])
    assert resolver.identities == {}
    assert resolver.group({"jeuun": {"appid": "480"}, "jeudeux": {"appid": "480"}}).keys() == {"jeuun", "jeudeux"}


def test_disambiguated_name_is_never_an_alias(tmp_path):
    # foo (numéro 42) et foo99 (numéro 99) : deux jeux. Un client « foo » au numéro 99 va à foo99 par
    # la règle 3 ; ce n'est pas un alias, le vrai foo garde son nom
    settings = make_settings(tmp_path)
    keyed_reserve(settings, "foo", gz("a"), appid="42")
    keyed_reserve(settings, "foo99", gz("b"), appid="99")
    resolver = saves_keys.Resolver(settings)
    assert set(resolver.group({"foo": {"appid": "99", "fingerprint": "F"}})) == {"foo99"}
    resolver.remember()
    assert "aliases" not in saves_store.reserve_meta(settings, "foo99")
    assert saves_keys.Resolver(settings).key_of("foo", "42") == "foo"
    assert saves_keys.resolve_game(settings, "foo", exact=False) == "foo"


def test_alias_never_overrides_an_explicit_appid_or_a_known_key(tmp_path):
    settings = make_settings(tmp_path)
    keyed_reserve(settings, "splitfiction", gz("a"), name="Split Fiction", appid="42")
    keyed_reserve(settings, "othergame", gz("b"))
    meta = saves_store.reserve_meta(settings, "splitfiction") | {"aliases": ["splitfictionfriendspass", "Other Game"]}
    (saves_store.reserve_dir(settings, "splitfiction") / saves_store.META).write_text(json.dumps(meta), encoding="utf-8")
    resolver = saves_keys.Resolver(settings)
    assert resolver.key_of("splitfictionfriendspass") == "splitfiction"
    assert resolver.key_of("splitfictionfriendspass", "77") == "splitfictionfriendspass"   # autre numéro : pas l'alias
    assert resolver.key_of("Other Game") == "othergame"                     # nom technique d'une clé existante


def test_old_agent_arcade_and_pc_names_stay_separate(tmp_path):
    # Version PC (roms/win) et version arcade (roms/segaalls, « (APM3) ») du même jeu : même nom
    # technique sans système. Le nom exact d'une image désigne sa clé : jamais la clé de l'autre
    settings = make_settings(tmp_path)
    library(settings, tmp_path, "Blade Strangers.wsquashfs")
    arcade = tmp_path / "roms" / "segaalls"
    arcade.mkdir()
    (arcade / "Blade Strangers (APM3).wsquashfs").write_bytes(b"img")
    resolver = saves_keys.Resolver(settings)
    grouped = resolver.group({"Blade Strangers": {"newest": 100}, "Blade Strangers (APM3)": {"newest": 200}})
    assert {k: v["client"] for k, v in grouped.items()} == {
        "bladestrangers": "Blade Strangers", "segaallsbladestrangers": "Blade Strangers (APM3)"}
    assert resolver.key_of("Blade Strangers (APM3)") == "segaallsbladestrangers"
    assert resolver.key_of("Blade Strangers") == "bladestrangers"
    assert resolver.key_of("bladestrangers") == "bladestrangers"            # une clé reste elle-même


def test_parallel_pulls_of_the_same_game_do_not_mix(tmp_path):
    """Deux clients récupérés en même temps : chaque archive reste entière."""
    settings = Settings(saves_dir=tmp_path / "saves", roms_dirs=[], state_dir=tmp_path / "state")
    both = threading.Barrier(2, timeout=10)

    class Host:
        def __init__(self, data: bytes):
            self.data = data

        def saves_get(self, game, dest):
            with open(dest, "wb") as out:
                both.wait()                     # les deux fichiers sont ouverts
                out.write(self.data)
                out.flush()
                both.wait()                     # les deux sont écrits avant le premier rangement
            return hashlib.sha256(self.data).hexdigest(), None

        def saves_ack(self, *args):
            pass

    results = {}

    def pull(name, data):
        results[name] = saves_sync.pull_one(settings, Host(data), name, "jeu", {"newest": 1, "size": len(data)})

    threads = [threading.Thread(target=pull, args=a) for a in (("a", b"A" * 1000), ("b", b"B" * 5000))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert all(r["ok"] for r in results.values()), results
    folder = saves_store.reserve_dir(settings, "jeu")
    stored = (folder / "current.tar.gz").read_bytes()
    assert saves_store.reserve_meta(settings, "jeu")["fingerprint"] == hashlib.sha256(stored).hexdigest()
    assert not list(folder.glob("*.part"))


# ------------------------------------------------------------------ déclaration du manager : jetons concordants

class _DeclaredHost:
    """Agent qui garde le dernier jeton reçu ; `slow` : première réponse lente, `lost` : réponse perdue."""
    def __init__(self, slow: float = 0, lost: int = 0):
        self.token, self.calls, self.slow, self.lost = "", 0, slow, lost
        self.lock = threading.Lock()

    def saves_manager_put(self, name, url, token, fingerprint, ui=""):
        with self.lock:
            self.calls += 1
            call, self.token = self.calls, token
        if call == 1:
            time.sleep(self.slow)
        if call <= self.lost:
            raise ManagerError("délai dépassé")


def _declaring(tmp_path, monkeypatch, host) -> Settings:
    settings = make_settings(tmp_path, machine_url=MANAGER_URL)
    save_saves_machines(settings, [{"id": "a", "name": "A", "url": "https://x:1", "token": "t", "pem": "p"}])
    monkeypatch.setattr(clients, "open_machine", lambda *a, **k: host)
    monkeypatch.setattr(clients, "manager_fingerprint", lambda *a, **k: "AA")
    return settings


def _recognised(settings, host) -> bool:
    return hashlib.sha256(host.token.encode()).hexdigest() == saves_machines(settings)[0].get("manager_token_sha256")


def test_parallel_declarations_leave_matching_tokens(tmp_path, monkeypatch):
    host = _DeclaredHost(slow=0.3)
    settings = _declaring(tmp_path, monkeypatch, host)
    threads = [threading.Thread(target=clients.declare_manager, args=(settings, "a", {"version": "18"}))
               for _ in range(2)]
    threads[0].start()
    time.sleep(0.1)
    threads[1].start()
    for t in threads:
        t.join(timeout=10)
    assert host.calls == 2 and _recognised(settings, host)


def test_lost_answer_is_declared_again(tmp_path, monkeypatch):
    """L'agent a pris le jeton mais sa réponse s'est perdue : le relevé suivant redéclare, même si
    l'agent annonce déjà la bonne empreinte."""
    host = _DeclaredHost(lost=1)
    settings = _declaring(tmp_path, monkeypatch, host)
    info = {"version": "18", "manager": "AA"}
    row = {"id": "a", "name": "A", "kind": "saved"}
    with pytest.raises(ManagerError):
        clients.declare_manager(settings, "a", info)
    assert not _recognised(settings, host)
    clients.ensure_declared(settings, row, info, "AA")
    assert host.calls == 2 and _recognised(settings, host)
    clients.ensure_declared(settings, row, info, "AA")              # tout concorde : plus rien à envoyer
    assert host.calls == 2


def test_client_keeps_its_own_manager_address(agents, tmp_path):
    """Steam Deck hors de chez soi : son adresse publique passe avant l'adresse commune, survit à une
    réassociation, et lui est redéclarée au premier état après un changement fait en son absence."""
    settings = make_settings(tmp_path, machine_url=MANAGER_URL)
    deck, steambox = agents("steamdeck", version="9"), agents("steambox", version="9")
    deck_id = associate(settings, deck)["id"]
    associate(settings, steambox)
    assert clients.set_manager_url(settings, deck_id, " 203.0.113.7 ") == "https://203.0.113.7:8790"
    assert deck["st"]["manager"]["url"] == MANAGER_URL              # pas encore joint
    saves_status.status(settings)
    assert deck["st"]["manager"]["url"] == "https://203.0.113.7:8790"
    assert steambox["st"]["manager"]["url"] == MANAGER_URL
    count = len([e for e in deck["st"]["log"] if e["path"] == "/v1/saves/manager"])
    saves_status.status(settings)
    assert len([e for e in deck["st"]["log"] if e["path"] == "/v1/saves/manager"]) == count     # une seule fois
    clients.redeclare_manager(settings)
    assert deck["st"]["manager"]["url"] == "https://203.0.113.7:8790"
    associate(settings, deck)
    assert deck["st"]["manager"]["url"] == "https://203.0.113.7:8790"
    assert clients.set_manager_url(settings, deck_id, "") == ""
    saves_status.status(settings)
    assert deck["st"]["manager"]["url"] == MANAGER_URL


def test_own_manager_address_is_checked(agents, tmp_path):
    settings = make_settings(tmp_path)
    deck_id = associate(settings, agents("steamdeck", version="9"))["id"]
    with pytest.raises(ValueError, match="d'abord"):
        clients.set_manager_url(settings, deck_id, "203.0.113.7")
    settings.machine_url = MANAGER_URL
    for bad in ("http://203.0.113.7:8790", "https://a b", "https://hote/chemin", "hote:0"):
        with pytest.raises(ValueError):
            clients.set_manager_url(settings, deck_id, bad)
    with pytest.raises(KeyError):
        clients.set_manager_url(settings, "absent", "203.0.113.7")
    assert clients.set_manager_url(settings, deck_id, "https://jeux.example:443/") == "https://jeux.example:443"


def test_api_sets_the_manager_address_of_one_client(agents, api):
    client, settings, _ = api
    settings.machine_url = MANAGER_URL
    deck = agents("steamdeck", version="9")
    deck_id = associate(settings, deck)["id"]
    path = f"/api/saves/machines/{deck_id}/manager_url"
    assert client.put(path, json={"url": "203.0.113.7"}).json() == {
        "id": deck_id, "manager_url": "https://203.0.113.7:8790"}
    deadline = time.monotonic() + 10
    while deck["st"]["manager"]["url"] == MANAGER_URL and time.monotonic() < deadline:
        time.sleep(0.05)
    assert deck["st"]["manager"]["url"] == "https://203.0.113.7:8790"       # déclarée sans attendre un état
    assert client.get("/api/saves/machines").json()["machines"][0]["manager_url"] == "https://203.0.113.7:8790"
    assert client.put(path, json={"url": "http://203.0.113.7:8790"}).status_code == 422
    assert client.put("/api/saves/machines/absent/manager_url", json={"url": ""}).status_code == 404
