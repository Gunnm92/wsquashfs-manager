"""Opérations de synchronisation et décision : pull, push, suppression, synchro automatique.

- Opérations : pull (client → manager), push (manager → clients), push_from
  (pull puis push des jeux récupérés), delete (clients et/ou manager ;
  archivée d'abord).
- Décision : `decide` (que faire d'un jeu selon l'état commun, celui du client
  et celui du manager) et `best` (le client « le plus avancé » : le plus récent
  parmi ceux de taille proche de la plus lourde, écart ≤ SIZE_TOLERANCE).
- Synchro automatique : `sync_auto` met à jour les clients en retard et garde
  les versions en conflit.

L'état exposé à l'interface est dans saves_status.py.
"""

from __future__ import annotations

import logging
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path

from ..config import Settings
from ..models import Task, TaskStatus
from . import archive_watch, saves_archive
from .agent import AgentHost, SavesBusy
from .clients import machine_label, machine_rows, open_machine
from .durable import append_line
from .errors import ManagerError
from .jobs import Job
from .saves import DIR_PREFIX, SWITCH_PREFIX, clean_dir, dedupe, tech_name, valid_game
from .saves_keys import (
    Resolver,
    agent_version,
    client_name,
    client_view,
    image_names,
    resolve_games,
)
from .saves_keys import label as key_label
from .saves_measure import Measure, measure_archive
from .saves_store import (
    CURRENT,
    STORE_LOCK,
    base_state,
    conflict_versions,
    current_fingerprint,
    current_measure,
    machine_state,
    record_state,
    remove_from_manager,
    reserve_dir,
    reserve_games,
    reserve_meta,
    store,
    store_conflict,
    store_history,
    stored_measure,
)

log = logging.getLogger("wsquashfs-manager")


def _progress(job: Job | None, phase: str, done: int, total: int) -> None:
    if job:
        job.progress(phase, done / total if total else 1.0)


def _shown(settings: Settings, game: str, entries: list[dict] | None = None) -> str:
    """Nom affiché d'une clé dans l'avancement d'une tâche (jamais la clé) ; dossier:/switch: tels quels."""
    if game.startswith((DIR_PREFIX, SWITCH_PREFIX)) or not valid_game(game):
        return game
    return key_label(settings, game, entries)


def _check(job: Job | None) -> None:
    if job:
        job.check()


def pull(settings: Settings, source_id: str, games: list[str] | None,
         job: Job | None = None) -> dict:
    """Sauvegardes du client source → manager. `games` None : tous ceux de la source.
    Par jeu : {game, ok, message, fingerprint, newest}. Accusé (saves_ack) après
    chaque réception réussie."""
    host = open_machine(settings, source_id)
    source = machine_label(settings, source_id)
    resolver = Resolver(settings)
    machine, listing = client_view(settings, host, resolver)
    wanted = sorted(n for n in listing if valid_game(n)) if games is None else dedupe(resolver.key_of(g, exact=True) for g in games)
    results = []
    for index, game in enumerate(wanted):
        _check(job)
        shown = _shown(settings, game, [listing[game]] if game in listing else None)
        _progress(job, f"récupération {index + 1}/{len(wanted)} : {shown}", index, len(wanted))
        results.append(pull_one(settings, host, source, game, listing.get(game),
                                client_name(settings, machine, game, listing)))
    _progress(job, "récupéré", len(wanted), len(wanted))
    return {"source": {"id": source_id, "name": source}, "results": results}


def present_listing(games: list) -> dict[str, dict]:
    """Jeux d'une réponse de saves_list qui ont une sauvegarde, par nom donné par le client : une
    entrée sans empreinte (jeu supprimé sur le client) compte comme absente. Regroupée par clé :
    saves_keys.client_view."""
    return {g["name"]: g for g in games
            if isinstance(g, dict) and isinstance(g.get("name"), str) and g.get("fingerprint")}


def _identity(settings: Settings, game: str, entry: dict) -> dict:
    """Identité d'un contexte reçue d'un client (meta.json, si elle n'y est pas encore) : nom de
    l'image, sinon nom d'affichage donné par le client ; son numéro Steam (agent 17)."""
    if game.startswith((DIR_PREFIX, SWITCH_PREFIX)):
        return {}
    name = image_names(settings).get(game) or str(entry.get("label") or "") or str(entry.get("client") or "")
    return {"name": name if name != game else "", "appid": str(entry.get("appid") or "")}


def pull_one(settings: Settings, host: AgentHost, source: str, game: str,
             entry: dict | None, name: str | None = None, got: Downloaded | None = None) -> dict:
    """Copie d'un client → manager, rangée sous la clé `game` ; `name` : nom à envoyer à ce client
    (saves_keys.client_name), la clé à défaut. `got` : copie déjà téléchargée (download), rangée telle
    quelle ; l'appelant supprime son fichier."""
    name = name or game
    result = {"game": game, "ok": False, "message": "", "fingerprint": "", "newest": 0}
    if not valid_game(game):
        result["message"] = "nom de jeu invalide"
        return result
    if entry is None:
        result["message"] = f"aucune sauvegarde sur {source}"
        return result
    part: Path | None = None
    try:
        if got is None:
            got = download(settings, host, game, name)
            part = got.part
        newest = int(entry.get("newest") or 0)
        identity = _identity(settings, game, entry)
        with STORE_LOCK:
            store(settings, game, got.part, fingerprint=got.fingerprint, newest=newest,
                  size=size_of(entry), profile=got.profile, source=source,
                  dir_path=str(entry.get("dir") or "") or None,
                  content=str(entry.get("content") or ""), identity=identity, measure=got.measure)
    except SavesBusy:
        result["message"] = f"jeu en cours sur {source} : non récupéré"
        return result
    except (ManagerError, OSError) as exc:
        result["message"] = str(exc)
        return result
    finally:
        if part is not None:
            part.unlink(missing_ok=True)
    fingerprint = got.fingerprint
    warning = ""
    try:
        host.saves_ack(name, fingerprint)
    except ManagerError as exc:
        warning = f" (état non enregistré sur {source} : {exc})"
    result.update(ok=True, fingerprint=fingerprint, newest=newest,
                  message=f"récupérée de {source}{warning}")
    return result


class Downloaded:
    """Copie d'un client téléchargée dans la réserve : fichier, empreinte, profil, mesure de la partie."""

    def __init__(self, part: Path, fingerprint: str, profile: str | None, measure: Measure | None):
        self.part, self.fingerprint, self.profile, self.measure = part, fingerprint, profile, measure


MEASURED: dict[tuple[str, str, str], Measure | None] = {}     # (client, jeu, empreinte) → mesure de sa copie
MEASURED_MAX = 5000


def download(settings: Settings, host: AgentHost, game: str, name: str, machine_id: str = "") -> Downloaded:
    """Télécharge la copie d'un client dans le dossier du jeu (un fichier par téléchargement : deux
    clients peuvent envoyer le même jeu en même temps) et la mesure ; mesure notée pour ce client
    (MEASURED) si `machine_id`. SavesBusy, ManagerError, OSError : le fichier est déjà supprimé."""
    d = reserve_dir(settings, game)
    d.mkdir(parents=True, exist_ok=True)
    fd, part_name = tempfile.mkstemp(dir=d, prefix="fetch-", suffix=".part")
    os.close(fd)
    part = Path(part_name)
    try:
        fingerprint, profile = host.saves_get(name, part)
        measure = measure_archive(part)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    if machine_id:
        if len(MEASURED) >= MEASURED_MAX:
            MEASURED.clear()
        MEASURED[(machine_id, game, fingerprint.lower())] = measure
    return Downloaded(part, fingerprint, profile, measure)


def push(settings: Settings, target_ids: list[str], games: list[str] | None,
         job: Job | None = None) -> dict:
    """Manager → machines cibles. `games` None : tous les jeux du manager.
    Par (jeu, machine) : {game, machine, machine_id, ok, message, archived}."""
    resolver = Resolver(settings)
    wanted = dedupe(resolver.key_of(g, exact=True) for g in games) if games is not None else reserve_games(settings)
    targets = _targets(settings, target_ids, resolver)
    total = len(wanted) * len(targets)
    results: list[dict] = []
    for game in wanted:
        shown = _shown(settings, game)
        for machine_id, label, host, error, machine, listing in targets:
            _check(job)
            _progress(job, f"envoi {len(results) + 1}/{total} : {shown} → {label}", len(results), total)
            results.append(_push_one(settings, game, machine_id, label, host, error,
                                     client_name(settings, machine, game, listing), listing.get(game)))
    _progress(job, "envoyé", total, total)
    return {"results": results}


def _targets(settings: Settings, machine_ids: list[str], resolver: Resolver) -> list[tuple]:
    """Clients visés : (identifiant, nom, hôte ou None, erreur, {version}, liste par clé). La liste
    donne à un ancien agent le nom de son propre dossier : illisible, le client est indisponible
    (rien ne lui est envoyé sous un autre nom)."""
    targets = []
    for machine_id in dedupe(machine_ids):
        host: AgentHost | None = None
        machine: dict = {}
        listing: dict = {}
        error = ""
        try:
            host = open_machine(settings, machine_id)
            machine, listing = client_view(settings, host, resolver)
        except ManagerError as exc:
            host, error = None, str(exc)
        targets.append((machine_id, machine_label(settings, machine_id), host, error, machine, listing))
    return targets


def _push_one(settings: Settings, game: str, machine_id: str, label: str,
              host: AgentHost | None, error: str, name: str | None = None, entry: dict | None = None) -> dict:
    """Manager → un client, pour la clé `game` ; `name` : nom à envoyer à ce client (la clé à défaut) ;
    `entry` : sa copie dans sa liste (None s'il n'a pas le jeu). Toute poussée, automatique ou non,
    garde d'abord dans l'historique du manager la copie qu'elle remplace (_keep_before_push)."""
    name = name or game
    result = {"game": game, "machine": label, "machine_id": machine_id, "ok": False,
              "message": "", "archived": None, "fingerprint": "", "busy": False}
    try:
        if host is None:
            raise ManagerError(error or "client indisponible")
        kept = _keep_before_push(settings, host, {"id": machine_id, "name": label}, game, entry, name)
        if kept is not None:
            result.update(message=kept["message"], busy=kept["busy"])
            return result
        meta = reserve_meta(settings, game)
        archive = reserve_dir(settings, game) / CURRENT
        if meta is None or not archive.is_file():
            raise ManagerError("absent du manager")
        reply = host.saves_put(name, archive, meta.get("profile"), clean_dir(meta.get("dir")))
        fingerprint = str(reply.get("fingerprint") or meta.get("fingerprint") or "")
        result["archived"] = bool(reply.get("archived"))
    except SavesBusy:
        result.update(message=f"jeu en cours sur {label} : non envoyée", busy=True)
        return result
    except ManagerError as exc:
        result["message"] = str(exc)
        return result
    except OSError as exc:
        result["message"] = f"manager illisible : {exc}"
        return result
    message = f"envoyée vers {label}"
    try:
        host.saves_ack(name, fingerprint)          # POST /v1/saves/state : le client garde l'empreinte commune
    except ManagerError as exc:
        message += f" (état non enregistré : {exc})"
    result.update(ok=True, message=message, fingerprint=fingerprint)
    return result


def push_from(settings: Settings, source_id: str, target_ids: list[str],
              games: list[str] | None, job: Job | None = None) -> dict:
    """Pull depuis la source, puis push vers les cibles des seuls jeux récupérés."""
    pulled = pull(settings, source_id, games, job)
    ok_games = [r["game"] for r in pulled["results"] if r["ok"]]
    pushed: dict = {"results": []}
    if ok_games:
        pushed = push(settings, target_ids, ok_games, job)
    return {"pull": pulled, "push": pushed}


def _delete_one(game: str, machine_id: str, label: str, host: AgentHost | None, error: str,
                name: str | None = None) -> dict:
    result = {"game": game, "machine": label, "machine_id": machine_id, "ok": False,
              "message": "", "archived": None}
    try:
        if host is None:
            raise ManagerError(error or "client indisponible")
        reply = host.saves_delete(name or game)
    except SavesBusy:
        result["message"] = f"jeu en cours sur {label} : non supprimée"
        return result
    except ManagerError as exc:
        result["message"] = str(exc)
        return result
    if not int(reply.get("removed") or 0):
        result.update(ok=True, message=f"rien à supprimer sur {label}")
        return result
    archived = bool(reply.get("archived"))
    result.update(ok=True, archived=archived,
                  message=f"supprimée sur {label}{' (archivée)' if archived else ''}")
    return result


def delete(settings: Settings, machine_ids: list[str], games: list[str], manager: bool,
           job: Job | None = None) -> dict:
    """Supprime les sauvegardes des jeux sur les clients cibles (archivées puis effacées
    par le client) et, si `manager`, sur le manager (version courante datée).
    Par (jeu, cible) : {game, machine, machine_id, ok, message, archived}. Pour chaque jeu,
    les clients puis le manager ; un client injoignable ou occupé échoue seul."""
    bad = [g for g in games if not valid_game(g)]
    if bad:
        raise ManagerError(f"nom de jeu invalide : {bad[0]!r}")
    resolver = Resolver(settings)
    wanted = dedupe(resolver.key_of(g, exact=True) for g in games)
    targets = _targets(settings, machine_ids, resolver)
    per_game = len(targets) + (1 if manager else 0)
    total = len(wanted) * per_game
    results: list[dict] = []
    for game in wanted:
        shown = _shown(settings, game)
        for machine_id, label, host, error, machine, listing in targets:
            _check(job)
            _progress(job, f"suppression {len(results) + 1}/{total} : {shown} → {label}", len(results), total)
            results.append(_delete_one(game, machine_id, label, host, error,
                                       client_name(settings, machine, game, listing)))
        if manager:
            _check(job)
            _progress(job, f"suppression {len(results) + 1}/{total} : {shown} → Manager", len(results), total)
            results.append(_delete_manager(settings, game))
    _progress(job, "supprimé", total, total)
    return {"results": results}


def _delete_manager(settings: Settings, game: str) -> dict:
    result = {"game": game, "machine": "Manager", "machine_id": "manager", "ok": False,
              "message": "", "archived": None}
    try:
        reply = remove_from_manager(settings, game)
    except (ManagerError, OSError) as exc:
        result["message"] = str(exc)
        return result
    result.update(ok=True, message=reply["message"], archived=reply["archived"] or None)
    return result


PRESENT_STATES = {"présente", "identique", "plus avancée", "en retard"}


def note(game: str, message: str) -> dict:
    """Résultat sans transfert, pour un jeu (pas de machine)."""
    return {"game": game, "machine": "", "machine_id": "", "ok": True, "message": message, "archived": None}


def size_of(entry: dict | None) -> int:
    """Taille (octets) d'une entrée de saves_list ; 0 si absente ou illisible."""
    try:
        return int((entry or {}).get("size") or 0)
    except (TypeError, ValueError):
        return 0


SIZE_TOLERANCE = 0.10    # tailles à moins de 10 % de la plus lourde : comptées comme égales
LIGHT_FLOOR = 0.50       # base connue : sous cette part du poids de l'autre, le seul côté changé ne gagne plus


def ahead(a_size: int, a_newest: int, b_size: int, b_newest: int) -> int:
    """Règle de la taille, commune à `best` et à `decide` (base inconnue seulement) : > 0 si la copie a est la
    plus avancée, < 0 si c'est b, 0 si on ne peut pas trancher. Une copie avec partie l'emporte sur une
    copie sans partie (taille 0) ; sinon la plus lourde, quand l'autre fait moins de 90 % de son poids ;
    à 10 % près, la plus récente ; même date : 0."""
    if (a_size > 0) != (b_size > 0):
        return 1 if a_size > 0 else -1
    floor = max(a_size, b_size) * (1 - SIZE_TOLERANCE)
    if min(a_size, b_size) < floor:
        return 1 if a_size > b_size else -1
    return (a_newest > b_newest) - (a_newest < b_newest)


def too_light(changed: int, other: int) -> bool:
    """Base connue : la partie du seul côté changé a perdu plus de la moitié du poids de l'autre (ou n'a
    plus de partie). Seuil plus bas que SIZE_TOLERANCE : un jeu qui fait tourner ses sauvegardes
    automatiques maigrit sans rien perdre (Age of Mythology, 25 Mo puis 20 Mo)."""
    return changed < other * LIGHT_FLOOR


def best(states: list[dict]) -> dict | None:
    """Machine suggérée parmi les états présents : la plus récente parmi celles dont la
    taille est proche de la plus lourde (écart ≤ SIZE_TOLERANCE), pour qu'une version plus
    ancienne mais plus lourde de quelques octets ne l'emporte pas ; une version nettement
    plus petite (partie recommencée) ne gagne pas (même règle que `ahead`). None si aucune ne l'a."""
    candidates = [s for s in states if s["state"] in PRESENT_STATES]
    if not candidates:
        return None
    # Poids de la partie (`weight`, sans journaux ni caches) quand tous le donnent ; sinon la taille
    weigh = "weight" if all("weight" in s for s in candidates) else "size"
    floor = max(s[weigh] for s in candidates) * (1 - SIZE_TOLERANCE)
    close = [s for s in candidates if s[weigh] >= floor]
    return max(close, key=lambda s: (s["newest"], s[weigh]))


BEHIND_LOCK = threading.Lock()      # un seul passage de sync_auto à la fois
HISTORY_FILE = "history.jsonl"      # même journal que la file de tâches (TaskQueue.history_file)


def decide(base: str, client: str, manager: str, *, client_newest: int, manager_newest: int,
           client_content: str = "", manager_content: str = "",
           client_size: int | None = None, manager_size: int | None = None) -> str:
    """Décision à trois points (modèle d'Unison) pour un client : `base` est l'empreinte au dernier
    échange du client avec le manager ("" si inconnue), `client` celle de sa copie ("" s'il n'a pas
    le jeu), `manager` celle du manager ("" s'il n'a pas de version). `*_size` : taille de la partie
    (saves_measure : sans journaux ni caches), None si inconnue ; `*_newest` et `*_content` sont alors
    ceux de la partie. `*_content` : "" si inconnu. Valeurs :
    - « rien » : ni le manager ni le client n'ont le jeu, ou le client n'a qu'une copie sans partie ;
    - « absente » : le client n'a pas le jeu ;
    - « à jour » : même empreinte, même contenu, ou aucune partie des deux côtés (l'appelant note la base) ;
    - « remonter » : le client est en avance (le manager archive sa version) ;
    - « descendre » : le client est en retard (le manager lui pousse sa version) ;
    - « conflit » : à départager, rien n'est remplacé.
    Base connue : un seul côté a changé depuis la base, il gagne, sauf si sa partie pèse moins de la
    moitié de l'autre (`too_light`) : conflit ; les deux ont changé : conflit. Base inconnue : règle de la taille
    (`ahead`) ; taille inconnue d'un côté : conflit, jamais la date seule. Mêmes cas que decideSync
    du lanceur (contract/cases/sync-decisions.yaml)."""
    if not client:
        return "absente" if manager else "rien"
    if not manager:
        return "rien" if client_size == 0 else "remonter"
    base, client, manager = base.lower(), client.lower(), manager.lower()
    if client == manager or (client_content and manager_content
                             and client_content.lower() == manager_content.lower()):
        return "à jour"
    if client_size == 0 and manager_size == 0:
        return "à jour"
    if base:
        if client != base and manager != base:
            return "conflit"
        client_changed = client != base
        if client_size is not None and manager_size is not None:
            changed, other = (client_size, manager_size) if client_changed else (manager_size, client_size)
            if too_light(changed, other):
                return "conflit"
        return "remonter" if client_changed else "descendre"
    if client_size is None or manager_size is None:
        return "conflit"
    order = ahead(client_size, client_newest, manager_size, manager_newest)
    if order == 0:
        return "conflit"
    return "remonter" if order > 0 else "descendre"


def sync_auto(settings: Settings, games: list[str] | None = None,
              exclude: set[str] | None = None, *, only: str = "") -> list[dict]:
    """Synchronisation automatique des clients qui ont la synchro auto activée (`auto` de
    /v1/info), par comparaison à trois points (decide). Par jeu et par client, d'abord toutes les
    remontées (client en avance → manager ; un jeu absent du manager mais présent chez un client
    aussi), puis les descentes (manager → clients en retard) : une remontée peut rendre les autres
    clients « en retard » dans le même passage. Un vrai conflit range la copie du client sur le
    manager (store_conflict) sans rien remplacer. `games` : None pour toute la réserve et les jeux des
    clients ; `exclude` : clients à ne pas viser (celui qui vient d'envoyer) ; `only` : ce client
    seulement. Un client sans auto ou injoignable n'est pas touché. Un seul passage à la fois : si un
    passage ou un archivage est en cours, celui-ci attend son tour. Résultats : {game, machine, machine_id, ok, message, archived, fingerprint,
    busy, action} avec action « remontée », « poussée », « conflit », « échec » ou « jeu en cours » ;
    tout sauf « jeu en cours » va au journal des tâches (un conflit déjà rangé, une seule fois)."""
    with BEHIND_LOCK:
        return _sync_auto(settings, games, set(exclude or ()), only)


def _result(game: str, row: dict, **kw) -> dict:
    return {"game": game, "machine": row["name"], "machine_id": row["id"], "ok": False, "message": "",
            "archived": None, "fingerprint": "", "busy": False, **kw}


def listed_measure(entry: dict | None) -> Measure | None:
    """Mesure de la partie donnée par la liste d'un agent (game_size, game_newest, game_content : agent
    21) ; None pour un agent plus ancien."""
    if not entry or entry.get("game_size") is None:
        return None
    try:
        return Measure(int(entry["game_size"]), int(entry.get("game_newest") or 0),
                       str(entry.get("game_content") or ""), -1)
    except (TypeError, ValueError):
        return None


def client_measure(machine_id: str, game: str, entry: dict | None) -> Measure | None:
    """Mesure connue de la copie d'un client : celle de sa liste (agent 21), sinon celle d'un
    téléchargement de la même empreinte (MEASURED) ; None si inconnue."""
    if not entry:
        return None
    listed = listed_measure(entry)
    if listed is not None:
        return listed
    return MEASURED.get((machine_id, game, str(entry.get("fingerprint") or "").lower()))


def decide_for(settings: Settings, game: str, machine_id: str, entry: dict | None, *,
               measure: Measure | None = None, compute: bool = True) -> str:
    """`decide` pour un (jeu, client) : base, version du manager et sa mesure (mesurée si elle manque
    et `compute` : prend STORE_LOCK), copie du client et sa mesure (`measure`, sinon client_measure).
    Avec les deux mesures, date et contenu sont ceux de la partie ; sinon ceux des listes."""
    current = current_fingerprint(settings, game)
    meta = (reserve_meta(settings, game) or {}) if current else {}
    if current:
        if compute:
            with STORE_LOCK:
                manager = current_measure(settings, game)
        else:
            manager = current_measure(settings, game, compute=False)
    else:
        manager = None
    client = measure if measure is not None else client_measure(machine_id, game, entry)
    both = client is not None and manager is not None
    return decide(base_state(settings, game, machine_id, entry)[0], str((entry or {}).get("fingerprint") or ""),
                  current,
                  client_newest=client.newest if both and client else int((entry or {}).get("newest") or 0),
                  manager_newest=manager.newest if both and manager else int(meta.get("newest") or 0),
                  client_content=client.content if both and client else str((entry or {}).get("content") or ""),
                  manager_content=manager.content if both and manager else str(meta.get("content") or ""),
                  client_size=client.size if client is not None else None,
                  manager_size=manager.size if manager is not None else None)


def _decision(settings: Settings, game: str, row: dict, entry: dict | None,
              measure: Measure | None = None) -> str:
    return decide_for(settings, game, row["id"], entry, measure=measure)


def _sync_auto(settings: Settings, games: list[str] | None, exclude: set[str], only: str) -> list[dict]:
    raw = []
    for row in machine_rows(settings):
        if row["id"] in exclude or (only and row["id"] != only):
            continue
        try:
            host = open_machine(settings, row["id"], timeout=15)
            info = host.info()
        except ManagerError:
            archive_watch.client_lost(row["id"])
            continue                # injoignable, ou sans certificat : ignorée sans bruit
        archive_watch.client_seen(settings, row["id"])     # retour d'un client : suppressions reportées
        if not isinstance(info, dict) or not info.get("auto"):
            continue                # synchro auto désactivée sur le client : jamais modifiée
        try:
            listing = present_listing(host.saves_list(timeout=15))
        except ManagerError:
            continue
        raw.append((row, host, {"version": str(info.get("version") or "")}, listing))
    results: list[dict] = []
    if not raw:
        return results
    resolver = Resolver(settings)
    resolver.learn([listing for _, _, _, listing in raw])
    clients = [(row, host, machine, resolver.group(listing)) for row, host, machine, listing in raw]
    resolver.remember()
    if games is not None:
        names = [resolver.key_of(g, exact=True) for g in dedupe(games) if valid_game(g)]
    else:
        names = sorted({*reserve_games(settings), *(n for _, _, _, listing in clients for n in listing if valid_game(n))})
    names = [g for g in names if not saves_archive.is_archived(settings, g)]     # jamais remonté
    for game in names:                                  # 1) remontées, états, conflits
        for row, host, machine, listing in clients:
            entry = listing.get(game)
            name = client_name(settings, machine, game, listing)
            action = _decision(settings, game, row, entry)
            got: Downloaded | None = None
            try:
                if entry and action in ("remonter", "conflit"):
                    if action == "conflit" and _known_conflict(settings, game, row, entry):
                        # déjà rangée : ni téléchargement ni nouvelle entrée au journal
                        results.append(_result(game, row, action="conflit", fingerprint=str(entry.get("fingerprint") or ""),
                                               message=CONFLICT_MESSAGE))
                        continue
                    # La copie du client est mesurée avant d'être retenue : sa taille de partie (sans
                    # journaux ni caches) départage, jamais la date seule
                    try:
                        got = download(settings, host, game, name, row["id"])
                    except SavesBusy:
                        results.append(_finish(settings, _result(
                            game, row, action="jeu en cours", busy=True,
                            message=f"jeu en cours sur {row['name']} : synchro retentée à la fin du jeu")))
                        continue
                    except (ManagerError, OSError) as exc:
                        results.append(_finish(settings, _result(
                            game, row, action="échec", message=f"synchro auto : copie de {row['name']} illisible : {exc}")))
                        continue
                    action = _decision(settings, game, row, entry, got.measure)
                if action == "à jour":
                    current = current_fingerprint(settings, game)
                    if machine_state(settings, game, row["id"]).lower() != current.lower():
                        with STORE_LOCK:
                            record_state(settings, game, row["id"], current)
                elif action == "remonter" and got is not None:
                    result = pull_one(settings, host, row["name"], game, entry, name, got)
                    out = _result(game, row, ok=result["ok"], fingerprint=result["fingerprint"])
                    if result["ok"]:
                        with STORE_LOCK:
                            record_state(settings, game, row["id"], result["fingerprint"])
                        out.update(action="remontée", message=f"synchro auto : {result['message']}")
                    else:
                        out.update(action="échec", message=f"synchro auto : {result['message']}")
                    results.append(_finish(settings, out))
                elif action == "conflit" and got is not None:
                    results.append(_keep_conflict(settings, row, game, entry, got))
            finally:
                if got is not None:
                    got.part.unlink(missing_ok=True)
    for game in names:                                  # 2) descentes
        for row, host, machine, listing in clients:
            entry = listing.get(game)
            if _decision(settings, game, row, entry) != "descendre":
                continue
            current = current_fingerprint(settings, game)
            result = _push_one(settings, game, row["id"], row["name"], host, "",
                               client_name(settings, machine, game, listing), entry)
            out = _result(game, row, ok=result["ok"], archived=result["archived"],
                          fingerprint=result["fingerprint"], busy=result["busy"])
            if result["ok"]:
                # Empreinte du manager, pas celle que renvoie le client : si elles différaient (fichier
                # hors du profil…), le client paraîtrait encore en retard et recevrait la même version
                # à chaque événement ; elle apparaît « à départager » à la place.
                with STORE_LOCK:
                    record_state(settings, game, row["id"], current)
                out.update(action="poussée", message=f"mise à jour auto : {result['message']}")
            elif result["busy"]:
                out.update(action="jeu en cours", message=f"jeu en cours sur {row['name']} : "
                                                          "mise à jour retentée à la fin du jeu")
            else:
                out.update(action="échec", message=f"mise à jour auto : {result['message']}")
            results.append(_finish(settings, out))
    return results


def _keep_before_push(settings: Settings, host: AgentHost, row: dict, game: str, entry: dict | None,
                      name: str) -> dict | None:
    """Avant de pousser la version du manager vers ce client : sa copie est téléchargée et gardée dans
    l'historique (store_history : rien d'écrit si le manager a déjà cette empreinte ou cette partie,
    ou si elle n'a pas de partie). None : la poussée peut avoir lieu ; sinon le résultat qui la
    reporte (jeu en cours, copie illisible : rien n'est remplacé sans copie gardée)."""
    if not entry:
        return None
    known = client_measure(row["id"], game, entry)
    if known is not None and known.size == 0:
        return None             # copie sans partie : rien à garder
    try:
        got = download(settings, host, game, name, row["id"])
    except SavesBusy:
        return _result(game, row, action="jeu en cours", busy=True,
                       message=f"jeu en cours sur {row['name']} : mise à jour retentée à la fin du jeu")
    except (ManagerError, OSError) as exc:
        return _result(game, row, action="échec",
                       message=f"mise à jour auto : copie de {row['name']} non gardée, rien remplacé : {exc}")
    try:
        with STORE_LOCK:
            store_history(settings, game, got.part, fingerprint=got.fingerprint,
                          newest=int(entry.get("newest") or 0), size=size_of(entry), source=row["name"],
                          profile=got.profile, content=str(entry.get("content") or ""),
                          dir_path=str(entry.get("dir") or "") or None, measure=got.measure)
    except (ManagerError, OSError) as exc:
        return _result(game, row, action="échec",
                       message=f"mise à jour auto : copie de {row['name']} non gardée, rien remplacé : {exc}")
    finally:
        got.part.unlink(missing_ok=True)
    return None


def _finish(settings: Settings, result: dict) -> dict:
    """Journalise le résultat (sauf « jeu en cours », retenté à la fin du jeu) et le rend."""
    if result["action"] != "jeu en cours":
        log.info("%s : %s", result["game"], result["message"])
        _journal_behind(settings, result)
    return result


CONFLICT_MESSAGE = "conflit : à départager (copie du client rangée sur le manager)"


def _known_conflict(settings: Settings, game: str, row: dict, entry: dict | None) -> bool:
    """Une version de conflit de ce client, de même empreinte, est déjà rangée."""
    fingerprint = str((entry or {}).get("fingerprint") or "").lower()
    with STORE_LOCK:
        return any(v["machine_id"] == row["id"] and v["fingerprint"].lower() == fingerprint
                   for v in conflict_versions(settings, game))


def _keep_conflict(settings: Settings, row: dict, game: str, entry: dict | None, got: Downloaded) -> dict:
    """Vrai conflit : la copie téléchargée du client est rangée sur le manager comme version de
    conflit (sans rien remplacer, nulle part). Déjà rangée (même client, même empreinte) : pas de
    doublon ni de nouvelle entrée au journal. L'appelant supprime le fichier de `got`."""
    out = _result(game, row, action="conflit", fingerprint=got.fingerprint, message=CONFLICT_MESSAGE)
    try:
        with STORE_LOCK:
            stored = store_conflict(settings, game, got.part, machine_id=row["id"], fingerprint=got.fingerprint,
                                    newest=int((entry or {}).get("newest") or 0), size=size_of(entry),
                                    source=row["name"], content=str((entry or {}).get("content") or ""),
                                    profile=got.profile, dir_path=str((entry or {}).get("dir") or "") or None,
                                    measure=got.measure)
        if not stored["created"]:
            return out
    except (ManagerError, OSError) as exc:
        out.update(action="échec", message=f"conflit : copie de {row['name']} non rangée : {exc}")
    return _finish(settings, out)


def _journal_behind(settings: Settings, result: dict) -> None:
    """Une entrée du journal des tâches pour une remontée, une poussée, un conflit ou un échec de la
    synchro auto."""
    now = time.time()
    ok = result["ok"]
    arrow = "←" if result["action"] in ("remontée", "conflit") else "→"
    task = Task(id=secrets.token_hex(6), kind="saves",
                title=f"sauvegardes : synchro auto ({result['action']}) {arrow} {result['machine']}",
                params={"op": "sync_auto", "action": result["action"], "game": result["game"],
                        "machine_id": result["machine_id"]},
                status=TaskStatus.DONE if ok else TaskStatus.FAILED, error=None if ok else result["message"],
                log=[result["message"]], progress=1.0 if ok else 0.0,
                created_at=now, started_at=now, finished_at=now)
    try:
        append_line(settings.state_dir / HISTORY_FILE, task.model_dump_json())
    except OSError as exc:
        log.warning("journal des tâches non écrit : %s", exc)


# ------------------------------------------------------------------ archives (jeu terminé)

def _installed_name(entry: str) -> str:
    """Nom de jeu d'une entrée installée sur un client : image ou dossier de jeu."""
    for ext in (".wsquashfs", ".squashfs", ".pc"):
        if entry.endswith(ext):
            return entry[: -len(ext)]
    return entry


NOT_SCANNED = "bibliothèque pas encore analysée"


def _installed(game: str, machine: dict) -> bool:
    """Le jeu est installé sur ce client (images, dossiers .pc, jeux des autres systèmes), comparé par
    clé : nom exact, ou même nom technique, avec ou sans le système du client (au moindre doute,
    installé : rien n'est archivé ni effacé)."""
    key = tech_name(game)
    systems = {"": [*machine.get("games", []), *machine.get("folders", [])]}
    for other in machine.get("others", []):
        systems.setdefault(str(other.get("system") or ""), []).append(str(other.get("name", "")))
    for system, entries in systems.items():
        system = system or str(machine.get("system") or "")
        for entry in entries:
            name = _installed_name(entry)
            if game == name or key in (tech_name(name), tech_name(name, system)):
                return True
    return False


def archive_refusal(settings: Settings, game: str, auto: bool) -> str:
    """"" si le jeu peut être archivé, sinon la raison affichée. `auto` (archivage automatique) : un
    client joignable dont la liste des sauvegardes ne répond pas retient l'archivage."""
    from . import install, saves_status, scan  # import ici : saves_status importe ce module

    # Dossier déclaré ou jeu Switch : pas d'image, mais ses sauvegardes vivent hors des jeux PC
    if game.startswith((DIR_PREFIX, SWITCH_PREFIX)):
        return "seuls les jeux PC s'archivent"
    if not archive_watch.roms_readable(settings):        # une image absente ne prouve rien
        return "bibliothèque illisible (partage démonté ?)"
    if not scan.library_scanned(settings):     # démarrage : une image rattachée par son numéro Steam n'est pas encore connue
        return NOT_SCANNED
    if saves_status.has_image(settings, game):
        return "image présente dans la bibliothèque"
    if not (reserve_dir(settings, game) / CURRENT).is_file():
        return "pas de copie sur le manager"
    if conflict_versions(settings, game):
        return "conflit à départager"
    for machine in install.status(settings)["machines"]:
        if _installed(game, machine):
            return f"installé sur {machine['name']}"
        # Client hors ligne (le Steam Deck, presque toujours) : on n'attend pas ; sa suppression est
        # reportée à son retour et revérifiée (catch_up_refusal : installé ou copie modifiée → gardée)
        if machine.get("ok"):
            ahead = _client_ahead(settings, game, machine, auto)
            if ahead:
                return ahead
    return ""


def _client_ahead(settings: Settings, game: str, machine: dict, auto: bool) -> str:
    """Raison de refus si la copie du client a changé depuis son dernier échange avec le manager
    (l'archive, qui garde la version du manager, la perdrait) ; "" sinon. Liste illisible : refus
    en automatique ; en manuel, le client est traité comme injoignable (suppression reportée,
    revérifiée au rattrapage)."""
    try:
        host = open_machine(settings, machine["id"], timeout=15)
        client, listing = client_view(settings, host, timeout=15)
    except ManagerError:
        return f"client injoignable : {machine['name']}" if auto else ""
    entry = listing.get(game)
    if not entry:
        return ""
    action = decide_for(settings, game, machine["id"], entry)
    if action not in ("à jour", "descendre", "rien") and client_measure(machine["id"], game, entry) is None:
        # Taille de la partie inconnue (agent ancien) : la copie est mesurée avant de conclure
        try:
            got = download(settings, host, game, client_name(settings, client, game, listing), machine["id"])
        except (SavesBusy, ManagerError, OSError):
            # Comme un client injoignable : refus en automatique ; en manuel, suppression reportée et
            # revérifiée au rattrapage (catch_up_refusal)
            return f"copie de {machine['name']} non vérifiée (jeu en cours ou illisible)" if auto else ""
        got.part.unlink(missing_ok=True)
        action = decide_for(settings, game, machine["id"], entry, measure=got.measure)
    if action not in ("à jour", "descendre", "rien"):
        return f"copie plus récente sur {machine['name']} : l'envoyer au manager d'abord"
    return ""


def catch_up_refusal(settings: Settings, game: str, machine_id: str) -> str:
    """Rattrapage d'une suppression reportée : "" si la copie du client peut être effacée (absente,
    ou inchangée depuis son dernier échange avec le manager, ou identique à l'archive) ; sinon la
    raison (jeu installé, copie modifiée, liste illisible)."""
    from . import install  # import ici : install importe ce module

    for machine in install.status(settings)["machines"]:
        if machine.get("id") != machine_id:
            continue
        if _installed(game, machine):
            return "jeu installé sur le client"
    try:
        host = open_machine(settings, machine_id, timeout=15)
        client, listing = client_view(settings, host, timeout=15)
    except ManagerError as exc:
        return str(exc)
    entry = listing.get(game)
    if not entry:
        return ""
    info = saves_archive.archive_info(settings, game) or {}
    raw = info.get("states")
    states: dict = raw if isinstance(raw, dict) else {}
    base = str(states.get(machine_id) or entry.get("state") or "")
    archived, _ = stored_measure(info, saves_archive.archive_path(settings, game))

    def verdict(measure: Measure | None) -> str:
        both = measure is not None and archived is not None
        return decide(base, str(entry.get("fingerprint") or ""), str(info.get("fingerprint") or ""),
                      client_newest=measure.newest if both and measure else int(entry.get("newest") or 0),
                      manager_newest=archived.newest if both and archived else int(info.get("newest") or 0),
                      client_content=measure.content if both and measure else str(entry.get("content") or ""),
                      manager_content=archived.content if both and archived else str(info.get("content") or ""),
                      client_size=measure.size if measure is not None else None,
                      manager_size=archived.size if archived is not None else None)

    measure = client_measure(machine_id, game, entry)
    action = verdict(measure)
    if action not in ("à jour", "descendre", "rien") and measure is None:
        try:          # taille de la partie inconnue (agent ancien) : la copie est mesurée avant de conclure
            got = download(settings, host, game, client_name(settings, client, game, listing), machine_id)
        except (SavesBusy, ManagerError, OSError) as exc:
            return f"copie non vérifiée : {exc}"
        got.part.unlink(missing_ok=True)
        action = verdict(got.measure)
    return "" if action in ("à jour", "descendre", "rien") else "copie modifiée depuis l'archivage"


def _archive_delete(settings: Settings, game: str, machine_id: str) -> dict:
    """Suppression d'un jeu archivé sur un client : définitive (agent ≥ DISCARD_VERSION), sinon
    normale. Client hors ligne ou jeu en cours : reportée (`ok` et `deferred` vrais, `pending` vrai),
    faite à son retour par archive_watch."""
    from .agent import DISCARD_VERSION

    label = machine_label(settings, machine_id)
    result = {"game": game, "machine": label, "machine_id": machine_id, "ok": False, "message": "",
              "archived": None, "pending": False, "deferred": False}
    try:
        host = open_machine(settings, machine_id, timeout=15)
        machine, listing = client_view(settings, host, timeout=15)     # un ancien agent : son propre nom
        discard = agent_version(machine) >= DISCARD_VERSION
        reply = host.saves_delete(client_name(settings, machine, game, listing), discard=discard)
    except SavesBusy:
        result.update(ok=True, deferred=True, message=f"jeu en cours sur {label} : suppression à la fin de la partie",
                      pending=True)
        return result
    except ManagerError:
        # Client hors ligne : le cas normal (le Steam Deck ne se connecte presque jamais), pas un échec
        result.update(ok=True, deferred=True, message=f"{label} hors ligne : suppression à son retour", pending=True,
                      offline=True)
        return result
    removed = int(reply.get("removed") or 0)
    result.update(ok=True, message=f"supprimée sur {label}" if removed else f"rien à supprimer sur {label}")
    return result


def archive(settings: Settings, games: list[str], origin: str, job: Job | None = None) -> dict:
    """Archive les jeux : copie unique sur le manager, puis suppression sur chaque client associé
    et du dossier du jeu dans la réserve. Un refus (archive_refusal) ou un échec de copie laisse
    tout en place. Par (jeu, cible) : {game, machine, machine_id, ok, message, archived}."""
    bad = [g for g in games if not valid_game(g)]
    if bad:
        raise ManagerError(f"nom de jeu invalide : {bad[0]!r}")
    wanted = resolve_games(settings, dedupe(games))
    results: list[dict] = []
    for i, game in enumerate(wanted):
        _check(job)
        _progress(job, f"archivage {i + 1}/{len(wanted)} : {_shown(settings, game)}", i, len(wanted))
        # Pas de passage de la synchro automatique pendant l'archivage d'un jeu : elle travaille sur
        # des listes lues avant, et pourrait remonter une copie dans la réserve après son effacement
        with BEHIND_LOCK:
            results.extend(_archive_one(settings, game, origin))
    _progress(job, "archivé", len(wanted), len(wanted))
    return {"results": results}


def _archive_one(settings: Settings, game: str, origin: str) -> list[dict]:
    """Un jeu : refus, ou copie unique puis suppression sur chaque client et dans la réserve."""
    reason = archive_refusal(settings, game, auto=origin == "auto")
    if reason:
        return [note(game, reason) | {"ok": False}]
    # Clients qui ont déjà eu une copie de ce jeu (synchronisés au moins une fois) : un client hors
    # ligne sans copie connue n'a rien à supprimer (le Deck n'a que quelques jeux)
    meta = reserve_meta(settings, game) or {}
    known = {*(meta.get("states") or {}), *(meta.get("synced") or {})}
    try:
        saves_archive.store_archive(settings, game, origin)
    except (ManagerError, OSError) as exc:
        return [note(game, f"archive impossible : {exc}") | {"ok": False}]
    results: list[dict] = []
    pending = []
    for row in machine_rows(settings):
        done = _archive_delete(settings, game, row["id"])
        if done.pop("offline", False) and row["id"] not in known:
            continue
        if done.pop("pending"):
            pending.append(row["id"])
        results.append(done)
    if pending:
        saves_archive.set_pending(settings, game, pending)
    saves_archive.drop_reserve(settings, game)
    results.append(note(game, "archivé sur le manager") | {"machine": "Manager", "machine_id": "manager"})
    return results
