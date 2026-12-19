"""Installation de jeux sur les machines (services/install.py, routes /api/install, /api/uninstall).

De faux agents v6 tournent dans des threads, en HTTPS (certificat auto-signé par machine,
test ignoré sans openssl). Ils gardent les jeux et les envois partiels en mémoire, et
journalisent chaque PUT (décalage, longueur). Blocs et pauses sont réduits pour les tests.
"""

from __future__ import annotations

import hashlib
import json
import random
import shutil
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_saves import (
    SECRET,
    TOKEN,
    associate,
    auth_ok,
    machine_ids,
    make_cert,
    make_settings,
    pair_reply,
)

from app import deps, library_index, main
from app.config import save_saves_machines, saves_machines
from app.models import Task
from app.services import install
from app.services.agent import AgentRejected, AgentUnreachable, fingerprint_pem
from app.services.errors import ManagerError
from app.services.jobs import Job, JobCancelled
from app.services.tasks import TaskQueue
from tests import contract_check as cc

BLOCK = 1 << 20
GIB = 1 << 30
NAME = "Jeu.wsquashfs"
OLD_MESSAGE = "agent trop ancien : wsquashfs-launcher --update sur ce client, puis relancer son agent"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    """Blocs de 1 Mio et pauses nulles : les reprises et envois multiples restent courts."""
    monkeypatch.setattr(install, "BLOCK_SIZE", BLOCK)
    monkeypatch.setattr(install, "RETRY_PAUSES", (0, 0, 0, 0, 0))
    monkeypatch.setattr(install, "MAX_OUTAGE", 0.3)      # une coupure qui dure : abandon après 0,3 s


class GamesAgent(BaseHTTPRequestHandler):
    """Faux agent v6 : `st` (propre à chaque serveur) porte les jeux, les envois partiels et le journal."""

    protocol_version = "HTTP/1.0"
    st: ClassVar[dict] = {}

    def log_message(self, *a):
        pass

    def _send(self, code, payload=None, text=None):
        if text is not None:
            body, ctype = text.encode(), "text/plain; charset=utf-8"
        else:
            body, ctype = json.dumps(payload).encode(), "application/json"
        # Le faux agent ne doit pas pouvoir diverger du vrai : chaque réponse est contrôlée (contrat)
        cc.record(cc.check_response(self.command, self.path, code, {"content-type": ctype}, body))
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self) -> bool:
        if not auth_ok(self.st, self.headers):
            self._send(401, {"detail": "jeton refuse"})
            return False
        return True

    def _old(self, path: str) -> bool:
        """Agent d'avant la v6 : routes /v1/games/* inconnues (réponse texte, sans « detail »)."""
        if self.st["old"] and path.startswith("/v1/games"):
            self._send(404, text="404 page not found\n")
            return True
        return False

    def _stored(self) -> int:
        st = self.st
        return sum(map(len, st["games"].values())) + sum(map(len, st["parts"].values()))

    def _listing(self) -> dict:
        st = self.st
        return {"dir": st["dir"], "set": st["dir_set"], "free": st["capacity"] - self._stored(),
                "games": [{"name": n, "size": len(d), "mtime": 1700000000}
                          for n, d in sorted(st["games"].items())],
                "parts": [{"name": n, "size": len(d)} for n, d in sorted(st["parts"].items())],
                **({"folders": [{"name": n, "mtime": 1700000000} for n in st["folders"]]} if st["folders"] else {}),
                **({"system": st["system"], "others": st["others"]} if st["others"] else {})}

    def _with_versions(self, listing: dict) -> dict:
        """Agent 19 : `versions: true`, et `version` sur chaque jeu déjà lu."""
        if self.st["versions"] is None:
            return listing
        for entry in [*listing["games"], *listing.get("folders", [])]:
            if entry["name"] in self.st["versions"]:
                entry["version"] = self.st["versions"][entry["name"]]
        return {**listing, "versions": True}

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        cc.record(cc.check_request("GET", self.path, self.headers))
        if not self._auth():
            return
        if url.path == "/v1/info":
            return self._send(200, cc.sample_info(host=self.st["host"]))
        if self._old(url.path):
            return
        name = query.get("name", [""])[0]
        if url.path == "/v1/steam":
            return self._send(200, self._steam_state()) if self.st["steam"] else self._send(404, text="404 page not found\n")
        if url.path == "/v1/games/list":
            st = self.st
            st["refresh"].append(query.get("refresh", [""])[0])
            return self._send(200, self._with_versions(self._listing()))
        if url.path == "/v1/games/part":
            part = self.st["parts"].get(name, b"")
            installed = self.st["games"].get(name)
            return self._send(200, {"part_size": len(part), "installed": installed is not None,
                                    "size": len(installed) if installed is not None else 0})
        self._send(404, {"detail": "route inconnue"})

    # --- Steam (agent 20) : st["steam"] = {shortcuts: {nom: {title, pending, art}}, running, present…} ou None

    def _steam_state(self) -> dict:
        steam = self.st["steam"]
        rows = [{"name": n, "title": s["title"], "appid": 2147483649, "pending": s["pending"], "art": sorted(s["art"])}
                for n, s in sorted(steam["shortcuts"].items()) if n in self.st["games"]]
        return {"present": steam["present"], "running": steam["running"], "playing": False, "restarting": False,
                "relaunch": True, "managed_by": "", "error": "" if steam["present"] else "Steam absent de cette machine",
                "shortcuts": rows}

    def _steam_route(self, method: str, url, body: bytes) -> bool:
        """Écritures /v1/steam/* ; faux : ce n'est pas une route Steam."""
        if not url.path.startswith("/v1/steam"):
            return False
        steam, name = self.st["steam"], parse_qs(url.query).get("name", [""])[0]
        if not steam:
            self._send(404, text="404 page not found\n")
            return True
        state = "pending" if steam["running"] else "done"
        shortcuts = steam["shortcuts"]
        steam["log"].append((method, url.path, name))
        if url.path == "/v1/steam/restart":
            steam["running"] = False
            self._send(200, {"closed": True, "relaunch": True, "managed_by": ""})
        elif method == "POST":
            data = json.loads(body)
            if data["name"] not in self.st["games"]:
                self._send(404, {"detail": "jeu non installé : " + data["name"]})
                return True
            old = shortcuts.get(data["name"], {"art": {}})
            shortcuts[data["name"]] = {"title": data["title"], "pending": "add" if steam["running"] else "", "art": old["art"]}
            self._send(200, {"appid": 2147483649, "state": state})
        elif method == "PUT":
            if name not in shortcuts:
                self._send(404, {"detail": "jeu absent de Steam"})
                return True
            shortcuts[name]["art"][parse_qs(url.query)["kind"][0]] = body
            self._send(200, {"state": state})
        else:
            self._send(200, {"removed": shortcuts.pop(name, None) is not None, "state": state})
        return True

    def do_PUT(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)                  # toujours lu : la connexion reste propre
        cc.record(cc.check_request("PUT", self.path, self.headers))     # le corps (octets) n'est pas du JSON
        if not self._auth() or self._old(url.path):
            return
        if self._steam_route("PUT", url, body):
            return
        st = self.st
        if url.path != "/v1/games/file":
            return self._send(404, {"detail": "route inconnue"})
        name, offset = query.get("name", [""])[0], int(query.get("offset", ["0"])[0])
        if name in st["games"]:
            return self._send(409, {"detail": "déjà installé"})
        current = st["parts"].get(name, b"")
        if offset != len(current):
            return self._send(409, {"detail": "décalage", "part_size": len(current)})
        if length > st["capacity"] - self._stored():
            return self._send(507, {"detail": "espace insuffisant sur la machine"})
        st["puts"] += 1
        st["log"].append({"offset": offset, "length": length})
        if st.get("slow"):
            time.sleep(st["slow"])               # machine lente à recevoir (écriture disque du client)
        if st.get("cut_400_at_put") == st["puts"]:
            # Lecture du bloc coupée côté client : l'agent garde la moitié reçue et répond 400 « envoi interrompu »
            st["cut_400_at_put"] = None
            st["parts"][name] = current + body[: length // 2]
            return self._send(400, {"detail": "envoi interrompu", "part_size": len(st["parts"][name])})
        if st["cut_at_put"] == st["puts"]:
            # Coupure au milieu de l'envoi : la moitié du bloc est gardée, pas de réponse
            st["cut_at_put"] = None
            st["parts"][name] = current + body[: length // 2]
            self.close_connection = True
            return
        st["parts"][name] = current + body
        self._send(200, {"part_size": len(st["parts"][name])})

    def do_POST(self):
        url = urlsplit(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        body = json.loads(raw or b"{}")
        cc.record(cc.check_request("POST", self.path, self.headers, raw))
        if url.path == "/v1/pair":
            code, payload = pair_reply(self.st, self.headers)
            return self._send(code, payload, text="404 page not found\n" if payload is None else None)
        if not self._auth() or self._old(url.path):
            return
        if self._steam_route("POST", url, raw):
            return
        st = self.st
        if url.path == "/v1/games/dir":
            wanted = body.get("dir", "")
            if wanted == "":
                st["dir"], st["dir_set"] = st["home"] + "/jeux", False
            elif wanted == st["home"] or wanted.startswith(st["home"] + "/"):
                st["dir"], st["dir_set"] = wanted, True
            else:
                return self._send(400, {"detail": "hors du HOME de la machine"})
            return self._send(200, {"dir": st["dir"], "set": st["dir_set"]})
        if url.path == "/v1/games/commit":
            name, size, sha = body.get("name", ""), int(body.get("size", -1)), body.get("sha256", "")
            if name not in st["parts"]:
                return self._send(404, {"detail": "pas d'envoi en cours"})
            part = st["parts"][name]
            if len(part) != size:
                return self._send(409, {"detail": "taille"})
            if st["bad_commits"] > 0 or hashlib.sha256(part).hexdigest() != sha:
                st["bad_commits"] = max(0, st["bad_commits"] - 1)
                st["rejected"] += 1
                del st["parts"][name]                   # la machine efface son envoi partiel
                return self._send(422, {"detail": "empreinte incorrecte"})
            st["games"][name] = st["parts"].pop(name)
            st["committed"].append(name)
            return self._send(200, {"name": name, "size": size})
        self._send(404, {"detail": "route inconnue"})

    def do_DELETE(self):
        url = urlsplit(self.path)
        name = parse_qs(url.query).get("name", [""])[0]
        cc.record(cc.check_request("DELETE", self.path, self.headers))
        if not self._auth() or self._old(url.path):
            return
        if self._steam_route("DELETE", url, b""):
            return
        st = self.st
        if url.path != "/v1/games/file":
            return self._send(404, {"detail": "route inconnue"})
        if name in st["mounted"]:
            return self._send(409, {"detail": "jeu monté"})
        removed = name in st["games"] or name in st["parts"]
        st["games"].pop(name, None)
        st["parts"].pop(name, None)
        self._send(200, {"removed": removed})


@pytest.fixture
def games_agents(tmp_path):
    """Fabrique de faux agents v6 (un par machine), arrêtés à la fin du test."""
    if not shutil.which("openssl"):
        pytest.skip("openssl absent")
    servers = []

    def make(host: str, *, games=None, parts=None, capacity=4 * GIB, home="/home/arcade",
             cut_at_put=None, bad_commits=0, old=False, mounted=(), slow=0, folders=(), others=(), versions=None, steam=None):
        cert, key = make_cert(tmp_path / host)
        st = {"host": host, "token": TOKEN, "home": home, "dir": home + "/jeux", "dir_set": False,
              "capacity": capacity, "games": dict(games or {}), "parts": dict(parts or {}), "folders": list(folders),
              "system": "win", "others": list(others), "refresh": [], "versions": versions,
              "mounted": set(mounted), "old": old, "puts": 0, "log": [], "cut_at_put": cut_at_put,
              "bad_commits": bad_commits, "rejected": 0, "committed": [], "slow": slow,
              "steam": None if steam is None else {"present": True, "running": False, "shortcuts": {}, "log": [], **steam},
              "secret": SECRET, "pair_open": True, "old_pair": False, "pairs": [], "bound": None}
        handler = type("H", (GamesAgent,), {"st": st})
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
    assert not (found := cc.take_violations()), found      # le faux agent a divergé du contrat


def make_image(tmp: Path, size: int, name: str = NAME, seed: int = 1) -> Path:
    folder = tmp / "roms" / "arcade"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(random.Random(seed).randbytes(size))
    return path


def puts(agent: dict) -> list[int]:
    return [entry["offset"] for entry in agent["st"]["log"]]


def one_machine(tmp_path, agent: dict):
    settings = make_settings(tmp_path)
    associate(settings, agent)
    return settings, machine_ids(settings)[agent["host"]]


# ------------------------------------------------------------------ envoi

def test_install_sends_the_whole_image_and_the_machine_checks_it(games_agents, tmp_path):
    size = 3 * BLOCK + 1000
    steambox = games_agents("steambox")
    settings, mid = one_machine(tmp_path, steambox)
    image = make_image(tmp_path, size)
    result = install.install(settings, image, [mid])
    item = result["results"][0]
    assert item == {"machine": "steambox", "machine_id": mid, "ok": True,
                    "message": "installé sur steambox", "sent": size, "seconds": item["seconds"]}
    assert result["name"] == NAME and result["size"] == size
    assert steambox["st"]["games"][NAME] == image.read_bytes()
    assert steambox["st"]["rejected"] == 0 and steambox["st"]["committed"] == [NAME]
    assert puts(steambox) == [0, BLOCK, 2 * BLOCK, 3 * BLOCK]


def test_interrupted_upload_resumes_where_the_machine_stopped(games_agents, tmp_path):
    size = 3 * BLOCK + 1000
    steambox = games_agents("steambox", cut_at_put=2)      # coupure au 2e bloc, moitié gardée
    settings, mid = one_machine(tmp_path, steambox)
    image = make_image(tmp_path, size)
    item = install.install(settings, image, [mid])["results"][0]
    assert item["ok"] is True, item["message"]
    offsets = puts(steambox)
    assert offsets[:2] == [0, BLOCK]
    assert offsets[2] == BLOCK + BLOCK // 2                # reprise là où la machine en était
    assert steambox["st"]["games"][NAME] == image.read_bytes()
    assert steambox["st"]["rejected"] == 0                 # empreinte du préfixe recalculée juste
    assert item["sent"] == size - BLOCK // 2               # la moitié coupée n'est pas comptée


def test_resume_gives_up_after_five_retries(games_agents, tmp_path, monkeypatch):
    steambox = games_agents("steambox")
    settings, mid = one_machine(tmp_path, steambox)
    image = make_image(tmp_path, 2 * BLOCK)

    def always_unreachable(self, *args, **kwargs):
        raise AgentUnreachable("agent injoignable (simulé)")

    monkeypatch.setattr(install.AgentHost, "games_put", always_unreachable)
    item = install.install(settings, image, [mid])["results"][0]
    assert item["ok"] is False and "reprises épuisées" in item["message"]
    assert NAME not in steambox["st"]["games"]


def test_part_longer_than_the_image_is_discarded(games_agents, tmp_path):
    size = 2 * BLOCK
    data = random.Random(1).randbytes(size)
    steambox = games_agents("steambox", parts={NAME: data + b"trop long"})
    settings, mid = one_machine(tmp_path, steambox)
    image = make_image(tmp_path, size)
    item = install.install(settings, image, [mid])["results"][0]
    assert item["ok"] is True, item["message"]
    assert puts(steambox)[0] == 0
    assert steambox["st"]["games"][NAME] == image.read_bytes()


def test_already_installed_with_the_same_size_sends_nothing(games_agents, tmp_path):
    size = BLOCK
    steambox = games_agents("steambox", games={NAME: random.Random(1).randbytes(size)})
    settings, mid = one_machine(tmp_path, steambox)
    image = make_image(tmp_path, size)
    item = install.install(settings, image, [mid])["results"][0]
    assert item["ok"] is True and item["message"] == "déjà installé sur steambox" and item["sent"] == 0
    assert puts(steambox) == []


def test_other_version_installed_is_a_failure(games_agents, tmp_path):
    steambox = games_agents("steambox", games={NAME: b"autre"})
    settings, mid = one_machine(tmp_path, steambox)
    item = install.install(settings, make_image(tmp_path, BLOCK), [mid])["results"][0]
    assert item["ok"] is False and "autre version" in item["message"]
    assert puts(steambox) == []


def test_insufficient_space_sends_nothing(games_agents, tmp_path):
    # Libre : 1 Gio + 1 Mio ; il faut le reste de l'image plus 1 Gio
    steambox = games_agents("steambox", capacity=GIB + BLOCK)
    settings, mid = one_machine(tmp_path, steambox)
    item = install.install(settings, make_image(tmp_path, 3 * BLOCK), [mid])["results"][0]
    assert item["ok"] is False
    assert item["message"].startswith("espace insuffisant sur steambox (libre : ")
    assert puts(steambox) == [] and steambox["st"]["parts"] == {}


def test_commit_refused_once_restarts_the_whole_upload(games_agents, tmp_path):
    size = 2 * BLOCK + 5
    steambox = games_agents("steambox", bad_commits=1)
    settings, mid = one_machine(tmp_path, steambox)
    image = make_image(tmp_path, size)
    item = install.install(settings, image, [mid])["results"][0]
    assert item["ok"] is True, item["message"]
    assert puts(steambox) == [0, BLOCK, 2 * BLOCK] * 2          # 2e envoi depuis 0
    assert steambox["st"]["rejected"] == 1
    assert steambox["st"]["games"][NAME] == image.read_bytes()


def test_commit_refused_twice_fails(games_agents, tmp_path):
    steambox = games_agents("steambox", bad_commits=2)
    settings, mid = one_machine(tmp_path, steambox)
    item = install.install(settings, make_image(tmp_path, BLOCK), [mid])["results"][0]
    assert item["ok"] is False and "empreinte refusée deux fois" in item["message"]
    assert NAME not in steambox["st"]["games"]


def test_old_agent_gets_a_clear_message(games_agents, tmp_path):
    old = games_agents("vieux", old=True)
    settings, mid = one_machine(tmp_path, old)
    item = install.install(settings, make_image(tmp_path, BLOCK), [mid])["results"][0]
    assert item["ok"] is False and item["message"] == OLD_MESSAGE


def test_one_failing_machine_does_not_stop_the_others(games_agents, tmp_path):
    old = games_agents("vieux", old=True)
    good = games_agents("steambox")
    settings = make_settings(tmp_path)
    associate(settings, old)
    associate(settings, good)
    ids = machine_ids(settings)
    result = install.install(settings, make_image(tmp_path, BLOCK), [ids["vieux"], ids["steambox"]])
    assert [r["ok"] for r in result["results"]] == [False, True]
    assert good["st"]["games"][NAME]


def test_only_wsquashfs_images_install(tmp_path):
    with pytest.raises(ManagerError, match="seules les images .wsquashfs"):
        install.install(make_settings(tmp_path), make_image(tmp_path, BLOCK, name="Jeu.pc"), [])


def test_cancel_stops_between_blocks(games_agents, tmp_path):
    steambox = games_agents("steambox")
    settings, mid = one_machine(tmp_path, steambox)
    image = make_image(tmp_path, 3 * BLOCK)
    holder = {}

    def cancel_after_first_block(phase, fraction):
        holder["job"].cancel()

    holder["job"] = Job(on_progress=cancel_after_first_block)
    with pytest.raises(JobCancelled):
        install.install(settings, image, [mid], holder["job"])
    assert puts(steambox) == [0]                             # un seul bloc envoyé, rien validé
    assert len(steambox["st"]["parts"][NAME]) == BLOCK and steambox["st"]["games"] == {}


# ------------------------------------------------------------------ désinstallation

def test_uninstall_removes_then_reports_not_installed(games_agents, tmp_path):
    steambox = games_agents("steambox", games={NAME: b"jeu"})
    settings, mid = one_machine(tmp_path, steambox)
    first = install.uninstall(settings, NAME, [mid])
    assert first["results"] == [{"machine": "steambox", "machine_id": mid, "ok": True,
                                 "message": "désinstallé de steambox"}]
    assert steambox["st"]["games"] == {}
    second = install.uninstall(settings, NAME, [mid])["results"][0]
    assert second["ok"] is True and second["message"] == "pas installé sur steambox"


def test_mounted_game_fails_on_that_machine_only(games_agents, tmp_path):
    busy = games_agents("busy", games={NAME: b"jeu"}, mounted={NAME})
    free = games_agents("libre", games={NAME: b"jeu"})
    settings = make_settings(tmp_path)
    associate(settings, busy)
    associate(settings, free)
    ids = machine_ids(settings)
    results = install.uninstall(settings, NAME, [ids["busy"], ids["libre"]])["results"]
    assert [r["ok"] for r in results] == [False, True]
    assert results[0]["message"] == "jeu monté ou en cours : suppression refusée"
    assert NAME in busy["st"]["games"] and free["st"]["games"] == {}


def test_uninstall_refuses_a_bad_name(tmp_path):
    with pytest.raises(ManagerError, match="nom d'image invalide"):
        install.uninstall(make_settings(tmp_path), "../Jeu.wsquashfs", [])


# ------------------------------------------------------------------ dossier, états, tâche

def test_set_dir_relays_the_agent_refusal(games_agents, tmp_path):
    steambox = games_agents("steambox")
    settings, mid = one_machine(tmp_path, steambox)
    with pytest.raises(AgentRejected, match="hors du HOME"):
        install.set_dir(settings, mid, "/etc")
    assert install.set_dir(settings, mid, "/home/arcade/roms") == {"dir": "/home/arcade/roms", "set": True}
    assert install.set_dir(settings, mid, "") == {"dir": "/home/arcade/jeux", "set": False}


def test_status_lists_games_parts_and_unreachable_machines(games_agents, tmp_path):
    steambox = games_agents("steambox", games={NAME: b"jeu"}, parts={"Autre.wsquashfs": b"abc"}, folders=["Jeu.pc"],
                            others=[{"system": "segaalls", "name": "Kasiori.wsquashfs"}])
    down = games_agents("eteinte")
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    associate(settings, down)
    machines = saves_machines(settings)
    for machine in machines:
        if machine["name"] == "eteinte":
            machine["url"] = "https://127.0.0.1:1"
    save_saves_machines(settings, machines)
    data = install.status(settings, refresh=True)
    install.status(settings)                            # relecture périodique : sans refresh
    assert steambox["st"]["refresh"] == ["1", ""]
    by_name = {m["name"]: m for m in data["machines"]}
    up = by_name["steambox"]
    assert set(up) == {"id", "name", "ok", "message", "dir", "set", "free", "games", "parts", "folders", "system", "others", "sizes", "hidden", "rate",
                       "versions", "reads_versions", "known", "steam", "steam_waiting"}
    assert up["folders"] == ["Jeu.pc"]                  # dossiers de jeu (agent 14) ; absent avant : []
    assert up["system"] == "win" and up["others"] == [{"system": "segaalls", "name": "Kasiori.wsquashfs"}]
    assert up["sizes"] == {NAME: 3} and up["hidden"] == []
    assert up["ok"] is True and up["message"] == "" and up["set"] is False
    assert up["dir"] == "/home/arcade/jeux" and up["games"] == [NAME]
    assert up["parts"] == [{"name": "Autre.wsquashfs", "size": 3}]
    assert up["free"] == 4 * GIB - 3 - 3
    assert by_name["eteinte"]["ok"] is False and "injoignable" in by_name["eteinte"]["message"]
    assert by_name["eteinte"]["games"] == [] and by_name["eteinte"]["parts"] == [] and by_name["eteinte"]["folders"] == []


def _url(settings, host: str, url: str) -> None:
    machines = saves_machines(settings)
    for machine in machines:
        if machine["name"] == host:
            machine["url"] = url
    save_saves_machines(settings, machines)


def test_status_gives_the_version_of_each_game(games_agents, tmp_path):
    """Agent 19 : version lue, « » non renseignée, absente tant qu'elle n'est pas lue ; agent 18 : rien."""
    new = games_agents("neuf", games={NAME: b"jeu", "Sans.wsquashfs": b"x", "Attente.wsquashfs": b"y"},
                       folders=["Dossier.pc"], versions={NAME: "1.4.0", "Sans.wsquashfs": "", "Dossier.pc": "2"})
    old = games_agents("ancien", games={NAME: b"jeu"})
    settings = make_settings(tmp_path)
    associate(settings, new)
    associate(settings, old)
    by_name = {m["name"]: m for m in install.status(settings)["machines"]}
    assert by_name["neuf"]["reads_versions"] is True
    assert by_name["neuf"]["versions"] == {NAME: "1.4.0", "Sans.wsquashfs": "", "Dossier.pc": "2"}
    assert by_name["ancien"]["reads_versions"] is False and by_name["ancien"]["versions"] == {}


def test_offline_machine_keeps_its_last_known_games(games_agents, tmp_path, monkeypatch):
    deck = games_agents("deck", games={NAME: b"jeu"}, folders=["Dossier.pc"], versions={NAME: "1.3"})
    settings = make_settings(tmp_path)
    associate(settings, deck)
    monkeypatch.setattr(install.time, "time", lambda: 1_700_000_000.0)
    assert install.status(settings)["machines"][0]["known"] is None         # joignable : l'état est celui lu
    # L'agent redémarre : version pas encore relue, taille inchangée → la version connue reste
    deck["st"]["versions"] = {}
    install.status(settings)
    _url(settings, "deck", "https://127.0.0.1:1")
    monkeypatch.setattr(install.time, "time", lambda: 1_700_090_000.0)
    machine = install.status(settings)["machines"][0]
    assert machine["ok"] is False and machine["games"] == []
    assert machine["known"] == {"at": 1_700_000_000, "system": None, "reads_versions": True,
                                "games": {NAME: {"size": 3, "version": "1.3"}, "Dossier.pc": {"size": None}}, "steam": []}
    # Image remplacée sur le client, pas encore relue : l'ancienne version n'est plus affirmée
    _url(settings, "deck", deck["url"])
    deck["st"]["games"][NAME] = b"autre jeu"
    install.status(settings)
    _url(settings, "deck", "https://127.0.0.1:1")
    assert install.status(settings)["machines"][0]["known"]["games"][NAME] == {"size": 9}


def test_last_known_games_survive_a_damaged_file_and_forget_removed_machines(games_agents, tmp_path):
    deck = games_agents("deck", games={NAME: b"jeu"})
    settings = make_settings(tmp_path)
    associate(settings, deck)
    path = settings.state_dir / install.SEEN_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{abîmé")
    assert install.status(settings)["machines"][0]["ok"] is True
    assert len(json.loads(path.read_text())) == 1
    save_saves_machines(settings, [])
    install.status(settings)
    assert json.loads(path.read_text()) == {}


def test_hidden_systems_are_the_ones_switched_off(tmp_path):
    """Un jeu d'un système coupé dans les réglages n'est pas « absent du manager »."""
    roms = tmp_path / "roms"
    for system in ("win", "segaalls"):
        (roms / system).mkdir(parents=True)
    settings = make_settings(tmp_path)
    settings.roms_roots = [str(roms)]
    names = {"win", "segaalls", "non-steam", "", None}
    settings.roms_dirs = [str(roms / "win")]
    assert install._hidden_systems(settings, names) == ["segaalls"]       # non-steam : inconnu ici
    settings.roms_dirs = [str(roms)]
    assert install._hidden_systems(settings, names) == []


def test_run_install_keeps_the_result_and_fails_partially(games_agents, tmp_path):
    steambox = games_agents("steambox")
    busy = games_agents("busy", games={NAME: b"autre version"}, mounted={NAME})
    settings = make_settings(tmp_path)
    associate(settings, steambox)
    associate(settings, busy)
    ids = machine_ids(settings)
    image = make_image(tmp_path, BLOCK)
    task = Task(id="t1", kind="install", image="arcade/Jeu", image_path=str(image),
                params={"op": "install", "machines": [ids["steambox"], ids["busy"]]})
    with pytest.raises(ManagerError, match="1 échec"):
        install.run_install(settings, task, Job())
    results = task.params["result"]["results"]
    assert [r["ok"] for r in results] == [True, False]         # busy : autre version déjà installée
    assert results[1]["message"].startswith("une autre version")
    task = Task(id="t2", kind="install", params={"op": "uninstall", "name": NAME,
                                                 "machines": [ids["busy"]]})
    with pytest.raises(ManagerError, match="1 échec"):
        install.run_install(settings, task, Job())
    assert task.params["result"]["results"][0]["ok"] is False
    assert install.run_install(settings, Task(id="t3", kind="install", params={
        "op": "uninstall", "name": NAME, "machines": [ids["steambox"]]}), Job()) == "1 opération(s) réussie(s) de 1 client(s)"


# ------------------------------------------------------------------ API

@pytest.fixture
def api(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    settings.mode = "connecte"                  # API des machines : hors mode autonome
    queue = TaskQueue(tmp_path / "state" / "tasks.json", deps.queue.handlers)
    monkeypatch.setattr(deps, "settings", settings)
    monkeypatch.setattr(deps, "queue", queue)
    images = {"arcade/Jeu": SimpleNamespace(id="arcade/Jeu", path=Path("/roms/arcade/Jeu.wsquashfs")),
              "arcade/Autre": SimpleNamespace(id="arcade/Autre", path=Path("/roms/arcade/Autre.wsquashfs")),
              "arcade/Pc": SimpleNamespace(id="arcade/Pc", path=Path("/roms/arcade/Pc.pc"))}

    def find_image(settings, image_id):
        if image_id in images:
            return images[image_id]
        raise HTTPException(status_code=404, detail=f"image inconnue : {image_id}")

    monkeypatch.setattr(library_index, "find_image", find_image)
    return TestClient(main.app, headers={"x-wsfs-token": ""}), settings, queue


def test_api_install_queues_one_task_per_image(games_agents, api):
    client, settings, _ = api
    steambox = games_agents("steambox")
    associate(settings, steambox)
    mid = machine_ids(settings)["steambox"]
    response = client.post("/api/install", json={"ids": ["arcade/Jeu"], "machines": [mid]})
    assert response.status_code == 200
    task = client.get(f"/api/tasks/{response.json()['tasks'][0]}").json()
    assert task["kind"] == "install" and task["image"] == "arcade/Jeu"
    assert task["image_path"] == "/roms/arcade/Jeu.wsquashfs"
    assert task["params"] == {"op": "install", "machines": [mid]}


def test_api_install_validation(games_agents, api):
    client, settings, _ = api
    steambox = games_agents("steambox")
    associate(settings, steambox)
    mid = machine_ids(settings)["steambox"]
    post = lambda body: client.post("/api/install", json=body).status_code
    assert post({"ids": [], "machines": [mid]}) == 422
    assert post({"ids": ["arcade/Jeu"], "machines": []}) == 422
    assert post({"ids": ["arcade/Jeu", "arcade/Jeu"], "machines": [mid]}) == 422
    assert post({"ids": ["arcade/Jeu"], "machines": [mid, mid]}) == 422
    assert post({"ids": ["arcade/Pc"], "machines": [mid]}) == 422         # pas un .wsquashfs
    assert post({"ids": ["arcade/Absent"], "machines": [mid]}) == 404
    assert post({"ids": ["arcade/Jeu"], "machines": ["inconnue"]}) == 404


def test_api_install_conflicts_with_an_active_task_on_the_image(games_agents, api):
    client, settings, queue = api
    steambox = games_agents("steambox")
    associate(settings, steambox)
    mid = machine_ids(settings)["steambox"]
    queue.submit("autorun", "arcade/Jeu", Path("/roms/arcade/Jeu.wsquashfs"), {}, "autorun")
    response = client.post("/api/install", json={"ids": ["arcade/Jeu"], "machines": [mid]})
    assert response.status_code == 409
    assert [t.kind for t in queue.list()] == ["autorun"]              # rien soumis


def test_api_install_is_all_or_nothing_across_images(games_agents, api):
    client, settings, queue = api
    steambox = games_agents("steambox")
    associate(settings, steambox)
    mid = machine_ids(settings)["steambox"]
    queue.submit("autorun", "arcade/Autre", Path("/roms/arcade/Autre.wsquashfs"), {}, "autorun")
    response = client.post("/api/install", json={"ids": ["arcade/Jeu", "arcade/Autre"], "machines": [mid]})
    assert response.status_code == 409                                # Autre est occupée
    assert [t.kind for t in queue.list()] == ["autorun"]              # Jeu n'a pas été soumise
    response = client.post("/api/install", json={"ids": ["arcade/Pc", "arcade/Jeu"], "machines": [mid]})
    assert response.status_code == 422                                # .pc refusé avant tout
    assert [t.kind for t in queue.list()] == ["autorun"]


def test_api_uninstall_queues_tasks_and_validates_names(games_agents, api):
    client, settings, _queue = api
    steambox = games_agents("steambox")
    associate(settings, steambox)
    mid = machine_ids(settings)["steambox"]
    response = client.post("/api/uninstall", json={"names": [NAME], "machines": [mid]})
    assert response.status_code == 200 and len(response.json()["tasks"]) == 1
    task = client.get(f"/api/tasks/{response.json()['tasks'][0]}").json()
    assert task["kind"] == "install" and task["image"] is None
    assert task["params"] == {"op": "uninstall", "name": NAME, "machines": [mid]}
    assert client.post("/api/uninstall", json={"names": ["../x.wsquashfs"], "machines": [mid]}).status_code == 422
    assert client.post("/api/uninstall", json={"names": ["Jeu.pc"], "machines": [mid]}).status_code == 422
    assert client.post("/api/uninstall", json={"names": [NAME, NAME], "machines": [mid]}).status_code == 422
    assert client.post("/api/uninstall", json={"names": [NAME], "machines": ["inconnue"]}).status_code == 404


def test_api_set_dir_relays_400_and_404(games_agents, api):
    client, settings, _ = api
    steambox = games_agents("steambox")
    associate(settings, steambox)
    mid = machine_ids(settings)["steambox"]
    refused = client.post(f"/api/install/machines/{mid}/dir", json={"dir": "/etc"})
    assert refused.status_code == 400 and "hors du HOME" in refused.json()["detail"]
    accepted = client.post(f"/api/install/machines/{mid}/dir", json={"dir": "/home/arcade/roms"})
    assert accepted.status_code == 200 and accepted.json() == {"dir": "/home/arcade/roms", "set": True}
    assert client.post("/api/install/machines/inconnue/dir", json={"dir": ""}).status_code == 404


def test_api_status_shape(games_agents, api):
    client, settings, _ = api
    steambox = games_agents("steambox", games={NAME: b"jeu"})
    associate(settings, steambox)
    data = client.get("/api/install/status").json()
    assert set(data) == {"machines"}
    machine = data["machines"][0]
    assert set(machine) == {"id", "name", "ok", "message", "dir", "set", "free", "games", "parts", "folders", "system", "others", "sizes", "hidden", "rate",
                       "versions", "reads_versions", "known", "steam", "steam_waiting"}
    assert machine["games"] == [NAME] and machine["ok"] is True
    assert machine["system"] is None and machine["others"] == []      # agent d'avant la 15



def test_duration_text_rounds_for_humans():
    assert install._duration_text(20) == "moins d'1 min"
    assert install._duration_text(11 * 60 + 10) == "~11 min"
    assert install._duration_text(80 * 60) == "~1 h 20"


def test_progress_shows_remaining_time_and_rate_is_remembered(games_agents, tmp_path, monkeypatch):
    monkeypatch.setattr(install, "MIN_MEASURED", 1)
    size = 3 * BLOCK + 1000
    deck = games_agents("steamdeck")
    settings, mid = one_machine(tmp_path, deck)
    phases = []
    job = Job(on_progress=lambda phase, value: phases.append(phase))
    install.install(settings, make_image(tmp_path, size), [mid], job)
    assert phases and all(" · reste " in p and "Mio/s" in p for p in phases)
    assert phases[-1].endswith("reste validation")
    # Débit retenu pour cette machine, renvoyé par le statut (estimation du dialogue)
    rate = install.measured_rates(settings)[mid]
    assert rate > 0
    assert install.status(settings)["machines"][0]["rate"] == rate


def test_short_or_failed_transfer_does_not_change_the_rate(games_agents, tmp_path):
    deck = games_agents("steamdeck")
    settings, mid = one_machine(tmp_path, deck)
    install.install(settings, make_image(tmp_path, 1000), [mid])      # sous MIN_MEASURED
    assert install.measured_rates(settings) == {}
    assert install.status(settings)["machines"][0]["rate"] == 0


def test_resumed_upload_says_so_in_the_journal(games_agents, tmp_path):
    """Un envoi qui reprend après une coupure l'indique dans le journal de la tâche."""
    steambox = games_agents("steambox")
    settings, mid = one_machine(tmp_path, steambox)
    image = make_image(tmp_path, 3 * BLOCK)
    steambox["st"]["parts"][NAME] = image.read_bytes()[:BLOCK]      # déjà reçu : 1 Mio
    logs = []
    job = Job(on_log=logs.append)
    item = install.install(settings, image, [mid], job=job)["results"][0]
    assert item["ok"] is True, item["message"]
    assert any(line.startswith("reprise de l'envoi sur steambox") and "déjà reçus" in line for line in logs), logs


def test_long_outage_with_progress_keeps_the_window_open(games_agents, tmp_path, monkeypatch):
    """Une coupure suivie de progrès ouvre une nouvelle fenêtre : pas d'abandon en plein envoi."""
    steambox = games_agents("steambox")
    settings, mid = one_machine(tmp_path, steambox)
    image = make_image(tmp_path, 3 * BLOCK)
    monkeypatch.setattr(install, "MAX_OUTAGE", 0.2)
    real_put = install.AgentHost.games_put
    calls = {"n": 0}

    def flaky(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] % 2 == 1:                     # une coupure avant chaque bloc, puis progrès
            raise AgentUnreachable("coupure (simulée)")
        time.sleep(0.15)                            # chaque bloc prend un peu de temps
        return real_put(self, *args, **kwargs)

    monkeypatch.setattr(install.AgentHost, "games_put", flaky)
    item = install.install(settings, image, [mid])["results"][0]
    assert item["ok"] is True, item["message"]


def test_resume_shows_the_verification_of_the_prefix(games_agents, tmp_path):
    """Pendant la relecture de ce qui est déjà chez le client, la progression l'affiche (pas de 0 % muet)."""
    steambox = games_agents("steambox")
    settings, mid = one_machine(tmp_path, steambox)
    image = make_image(tmp_path, 3 * BLOCK)
    steambox["st"]["parts"][NAME] = image.read_bytes()[:2 * BLOCK]
    phases = []
    job = Job(on_progress=lambda phase, fraction: phases.append(phase))
    item = install.install(settings, image, [mid], job=job)["results"][0]
    assert item["ok"] is True, item["message"]
    assert any(p.startswith("vérification de ce qui est déjà reçu") for p in phases), phases[:3]


def test_block_read_cut_on_the_client_resumes(games_agents, tmp_path):
    """400 « envoi interrompu » de l'agent (lecture du bloc coupée) : reprise là où il en est, pas d'échec."""
    steambox = games_agents("steambox")
    settings, mid = one_machine(tmp_path, steambox)
    size = 3 * BLOCK
    image = make_image(tmp_path, size)
    steambox["st"]["cut_400_at_put"] = 2
    item = install.install(settings, image, [mid])["results"][0]
    assert item["ok"] is True, item["message"]
    assert puts(steambox)[:3] == [0, BLOCK, BLOCK + BLOCK // 2]          # reprise au milieu du bloc coupé
    assert steambox["st"]["games"][NAME] == image.read_bytes()


def test_resume_does_not_rehash_what_was_already_hashed(games_agents, tmp_path, monkeypatch):
    """Une reprise ne relit pas le préfixe : le travail de hachage vaut l'image, plus au plus le bloc coupé."""
    steambox = games_agents("steambox")
    settings, mid = one_machine(tmp_path, steambox)
    size = 3 * BLOCK
    image = make_image(tmp_path, size)
    steambox["st"]["cut_400_at_put"] = 2                       # coupure au milieu du 2e bloc
    work = []
    real_hash_to, real_blocks = install._hash_to, install._blocks

    def spy_hash_to(stats, image_path, target, job, label):
        before = stats["hashed"]
        real_hash_to(stats, image_path, target, job, label)
        work.append(target - before)

    def spy_blocks(f, length, digest):
        for chunk in real_blocks(f, length, digest):
            work.append(len(chunk))
            yield chunk

    monkeypatch.setattr(install, "_hash_to", spy_hash_to)
    monkeypatch.setattr(install, "_blocks", spy_blocks)
    item = install.install(settings, image, [mid])["results"][0]
    assert item["ok"] is True, item["message"]
    assert size <= sum(work) <= size + BLOCK, (sum(work), size)   # pas de relecture du préfixe déjà haché
    assert steambox["st"]["games"][NAME] == image.read_bytes()
