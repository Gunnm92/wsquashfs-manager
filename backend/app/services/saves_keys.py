"""Sauvegardes par clé (spec règle de nommage §4 et §7) : à quel contexte du manager se rattache le
nom qu'un client donne, et quel nom renvoyer à ce client.

- `Resolver` : rattachement d'un nom (d'un client, de l'interface, d'un envoi) à la clé de son
  contexte : numéro Steam porté par un seul contexte, puis nom technique (saves_store.context_key).
  Le nom d'un agent d'avant la version 17 n'a pas de système : son nom technique se rattache aussi à
  la seule clé préfixée d'un système qui le porte (jamais de choix entre deux).
- `group` : liste d'un client (nom → entrée) regroupée par clé ; l'entrée garde le nom donné par le
  client (`client`).
- `client_name` : nom à envoyer à un client pour une clé ; `label` : nom affiché d'une clé.

Les noms `dossier:` et `switch:` ne changent jamais.
"""

from __future__ import annotations

from ..config import Settings
from . import switch_games
from .agent import AgentHost
from .errors import ManagerError
from .saves import DIR_PREFIX, SWITCH_PREFIX, tech_name, valid_game
from .saves_store import add_aliases, context_identities, context_key, context_names, reserve_meta

KEY_VERSION = 17                    # premier agent qui liste ses jeux par clé (name, label, appid)


def agent_version(machine: dict | None) -> int:
    """Version d'agent d'un client (`version` de /v1/info, ou `agent` d'une ligne de status) ; 0
    si inconnue (le client est alors traité comme un ancien agent : c'est sans risque, voir
    client_name)."""
    value = str((machine or {}).get("version") or (machine or {}).get("agent") or "")
    return int(value) if value.isdigit() else 0


def steam_id(value: object) -> str:
    """Numéro Steam d'une liste de client : numérique et pas le bouche-trou 480 ; "" sinon."""
    text = str(value or "")
    return text if text.isdigit() and text != "480" else ""


def _plain(name: str) -> bool:
    """Nom d'un jeu (pas un dossier déclaré ni un jeu Switch)."""
    return not name.startswith((DIR_PREFIX, SWITCH_PREFIX))


def image_names(settings: Settings) -> dict[str, str]:
    """Clé → nom de jeu exact de son image : dernier scan de la bibliothèque (clé rattachée par son
    numéro Steam), complété par le relevé des dossiers roms (avant le premier scan)."""
    from . import (  # import ici : saves_status importe saves_sync, qui importe ce module
        saves_status,
        scan,
    )

    names, _ = saves_status.pc_names(settings)
    return {**names, **scan.library_names(settings)}


class Resolver:
    """Rattachement des noms aux clés, pour un passage (une lecture de la réserve et de la
    bibliothèque). `identities` : contexte → numéro Steam ("" inconnu)."""

    def __init__(self, settings: Settings):
        from . import saves_status, scan  # import ici : voir image_names

        self.settings = settings
        self.identities = context_identities(settings)
        self.contexts = set(self.identities)
        for key, appid in _library_appids(settings).items():
            if appid and not self.identities.get(key):
                self.identities[key] = appid
        _, self.by_bare = saves_status.pc_names(settings)
        self.by_exact = saves_status.exact_keys(settings)
        # Contextes sans image (archivés, ou image retirée) : leur nom d'affichage rattache aussi le nom
        # d'un ancien agent (« Blade Strangers » → segaallsbladestrangers)
        self.aliases: dict[str, str] = {}
        doubtful: set[str] = set()
        for key, (shown, aliases) in context_names(settings).items():
            for alias in aliases:
                if self.aliases.get(alias, key) != key:
                    doubtful.add(alias)
                self.aliases[alias] = key
            bare = tech_name(shown) if shown else key       # les alias valent par leur nom exact seul
            if bare != key:
                self.by_bare.setdefault(bare, set()).add(key)
        for alias in doubtful:                 # deux contextes : aucun n'est pris
            del self.aliases[alias]
        self.aliased: dict[str, set[str]] = {}
        self.known = self.contexts | scan.library_keys(settings) | {k for ks in self.by_bare.values() for k in ks}

    def learn(self, listings: list[dict[str, dict] | None]) -> None:
        """Numéros Steam des listes des clients que ne porte encore aucun contexte : la plus petite
        des clés qui le donnent le porte désormais (deux noms au même numéro, sur deux clients, se
        regroupent quel que soit l'ordre des clients)."""
        carried = {appid for appid in self.identities.values() if appid}
        found: dict[str, set[str]] = {}
        for listing in listings:
            for name, entry in (listing or {}).items():
                appid = steam_id((entry or {}).get("appid"))
                if appid and appid not in carried and _plain(name) and valid_game(name):
                    found.setdefault(appid, set()).add(self._name_key(name))
        for appid, keys in found.items():
            key = min(keys)
            if not self.identities.get(key):
                self.identities[key] = appid

    def _name_key(self, name: str) -> str:
        """Clé d'un nom donné : une clé connue reste elle-même ; le nom exact d'une seule image (clé de
        son système : « Blade Strangers (APM3) » sous roms/segaalls → segaallsbladestrangers, jamais
        la clé de la version PC) ; sinon son nom technique, rattaché à la seule clé préfixée qui porte
        ce nom technique sans son système si la clé nue n'est pas connue."""
        key = tech_name(name)
        if key == name and key in self.known:
            return key
        exact = self.by_exact.get(name, set())
        if len(exact) == 1:
            return next(iter(exact))
        if key in self.known:
            return key
        others = [k for k in self.by_bare.get(key, ()) if k != key]
        return others[0] if len(others) == 1 else key

    def key_of(self, name: str, appid: str | None = None, exact: bool = False) -> str:
        """Clé du contexte d'un nom donné : numéro Steam, puis nom technique (§4). `exact` (noms
        venus de l'interface) : un contexte existant à ce nom exact reste le sien (ancien nom laissé
        en place à côté de sa clé, et signalé : l'interface peut encore le désigner). Le nom d'un
        client va toujours à sa clé, jamais à un ancien dossier laissé en place."""
        if not _plain(name) or not valid_game(name):
            return name
        if exact and not appid and name in self.contexts:
            return name
        alias = self._alias(name, steam_id(appid))
        if alias:                              # nom déjà rattaché par son numéro Steam
            return alias
        return context_key(self._name_key(name), steam_id(appid) or None, self.identities)

    def _alias(self, name: str, appid: str) -> str:
        """Contexte dont `name` est un alias, s'il vaut encore : pas si un numéro donné contredit celui
        du contexte, ni si le nom technique de `name` est (devenu) une clé connue."""
        key = self.aliases.get(name, "")
        if not key:
            return ""
        if appid and self.identities.get(key) and self.identities[key] != appid:
            return ""
        bare = tech_name(name)
        if bare != key and (bare in self.known or name in self.known):
            return ""
        return key

    def _by_appid(self, appid: str) -> str:
        """Le seul contexte qui porte ce numéro (règle 1 du rattachement), "" sinon."""
        match = [k for k, a in self.identities.items() if a == appid] if appid else []
        return match[0] if len(match) == 1 else ""

    def group(self, listing: dict[str, dict]) -> dict[str, dict]:
        """Liste d'un client regroupée par clé ; chaque entrée garde `client`, le nom donné par le
        client. Deux noms d'un même client à la même clé (deux anciens dossiers) : le plus récent."""
        out: dict[str, dict] = {}
        for name, entry in listing.items():
            appid = steam_id(entry.get("appid"))
            key = self.key_of(name, appid or None)
            item = {**entry, "client": name}
            # Alias retenu seulement pour un rattachement par la règle 1 (seul contexte au numéro), jamais
            # pour `<clé><numéro>` (deux jeux différents) ni pour un nom qui est, ou dont le nom technique
            # est, une clé connue
            if (_plain(name) and appid and key == self._by_appid(appid) and name != key
                    and tech_name(name) != key and name not in self.known and tech_name(name) not in self.known
                    and self.aliases.get(name) != key):
                self.aliased.setdefault(key, set()).add(name)
            if key not in out or int(item.get("newest") or 0) > int(out[key].get("newest") or 0):
                out[key] = item
        return out


    def remember(self) -> None:
        """Retient dans l'identité de chaque contexte (meta.json) les noms de clients rattachés autrement
        que par leur nom technique : l'envoi d'un lanceur, sans numéro Steam, les retrouve."""
        for key, names in self.aliased.items():
            add_aliases(self.settings, key, names)
            self.aliases.update(dict.fromkeys(names, key))
        self.aliased = {}


def _library_appids(settings: Settings) -> dict[str, str]:
    from . import scan  # import ici : voir image_names

    return scan.library_appids(settings)


def resolve_game(settings: Settings, game: str, exact: bool = True) -> str:
    """Clé d'un jeu désigné par l'interface (`exact`, voir Resolver.key_of) ou par un client : une
    clé reste elle-même, un nom d'affichage (page restée ouverte, ancien lanceur) est rattaché à sa
    clé."""
    if not _plain(game) or not valid_game(game):
        return game
    return Resolver(settings).key_of(game, exact=exact)


def resolve_games(settings: Settings, games: list[str]) -> list[str]:
    """Clés de jeux désignés par l'interface (resolve_game), sans doublon."""
    resolver = Resolver(settings)
    return list(dict.fromkeys(resolver.key_of(g, exact=True) for g in games))


def client_view(settings: Settings, host: AgentHost, resolver: Resolver | None = None,
                timeout: float = 30) -> tuple[dict, dict[str, dict]]:
    """({version}, liste regroupée par clé) d'un client : saves_list (ManagerError s'il ne répond
    pas), puis info pour sa version (illisible : 0, ancien agent)."""
    from .saves_sync import present_listing  # import ici : saves_sync importe ce module

    listing = present_listing(host.saves_list(timeout=timeout))
    try:
        info = host.info()
    except ManagerError:
        info = {}
    machine = {"version": str((info if isinstance(info, dict) else {}).get("version") or "")}
    resolver = resolver or Resolver(settings)
    resolver.learn([listing])
    grouped = resolver.group(listing)
    resolver.remember()
    return machine, grouped


def client_name(settings: Settings, machine: dict | None, key: str, listing: dict[str, dict] | None) -> str:
    """Nom à envoyer à un client pour la clé `key` : celui qu'il a lui-même listé pour cette clé
    (le nom de son dossier, aussi pour un agent 17 regroupé par numéro Steam) ; sinon la clé pour un
    agent 17 ou plus (il résout la clé lui-même) ; sinon, pour un agent plus ancien, le nom exact de
    l'image, à défaut le nom d'affichage enregistré (meta.json), à défaut la clé."""
    entry = (listing or {}).get(key) or {}
    if entry.get("client"):
        return str(entry["client"])
    if not _plain(key) or agent_version(machine) >= KEY_VERSION:
        return key
    from .saves_archive import archive_info  # import ici : saves_archive importe saves_store

    name = (image_names(settings).get(key) or str((reserve_meta(settings, key) or {}).get("name") or "")
            or str((archive_info(settings, key) or {}).get("name") or ""))
    return name if valid_game(name) else key


def label(settings: Settings, key: str, entries: list[dict] | None = None,
          names: dict[str, str] | None = None) -> str:
    """Nom affiché d'une clé : celui de son image, sinon le nom d'affichage enregistré (réserve,
    puis archive), sinon celui que donne un client (`label`, puis son nom), sinon la clé. Un jeu
    Switch : son nom dans la ludothèque ; un dossier déclaré : tel quel."""
    if key.startswith((DIR_PREFIX, SWITCH_PREFIX)):
        return switch_games.name_of(settings, key) or key
    from .saves_archive import archive_info  # import ici : saves_archive importe saves_store

    found = (names if names is not None else image_names(settings)).get(key)
    if found:
        return found
    for meta in (reserve_meta(settings, key), archive_info(settings, key)):
        if (meta or {}).get("name"):
            return str((meta or {})["name"])[:160]
    for entry in entries or []:
        text = str(entry.get("label") or "").strip()
        if text:
            return text[:160]
    for entry in entries or []:
        if entry.get("client"):
            return str(entry["client"])[:160]
    return key
