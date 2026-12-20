"""
Raids, the guild and characters on WarcraftLogs, as data rather than code.

WarcraftLogs has a site per game version (WARCRAFTLOGS_SITE, e.g.
forever.warcraftlogs.com) with its own zone, boss and character IDs. So:

  - Raids are WarcraftLogs zones, read from the site's own zone list
    (wcl_client.get_zones, one request) and kept in the database (table
    wcl_zones, refreshed daily). Which raids count is a setting:
    RAID_ZONE_IDS (current raids, newest first) and RAID_PREVIOUS_ZONE_IDS.
    A new raid or game version is a settings change, not a code change.
    A raid is shaped as the old tier definitions were: {"name", "zone_id",
    "bosses": {boss name: encounter id}, "size"}, so the raid summary and
    attendance code read it unchanged.
  - The guild is WARCRAFTLOGS_GUILD_ID (the number in
    https://forever.warcraftlogs.com/guild/id/838084); its name, server and
    region come from WarcraftLogs (cached for a week). WoW Forever has no
    realms: the "server" is the ruleset (slug "pvp" for PvP). Without a
    guild id, the older SERVER_SLUG / GUILD_NAME settings are used.
  - A character's rankings in every counted raid come in ONE request
    (wcl_client.get_character_parses), measured by healing for healers and
    damage for everyone else, and are cached per character
    (WARCRAFTLOGS_CACHE_HOURS, table wcl_characters). When the hour's
    WarcraftLogs points run low (WARCRAFTLOGS_RESERVE_POINTS left), lookups
    answer from the cache, however old, so raid summaries keep their budget.

WarcraftLogs' Forever site was checked live on 2026-12-10: Western raids are
Onyxia 3001, Hyjal Summit 3002 (13 bosses, 20 players) and Barrow Deeps 3003
(8 bosses); 3005 and 3006 are the same raids for Chinese logs (different
boss IDs, anonymised names).
"""

import json
import logging
import time
from typing import Dict, List, Optional

import config
import db
import wcl_client

log = logging.getLogger("wow-apply-bot.raids")

ZONE_REFRESH_SECONDS = 24 * 3600
GUILD_REFRESH_SECONDS = 7 * 24 * 3600
MIN_FORCED_REFRESH_SECONDS = 10 * 60  # "Refresh" never re-asks WarcraftLogs more often than this per character
HEALER_ROLES = {"healer", "heal", "healing"}

_memory: Dict[str, dict] = {}  # stand-in for the database when there is none (JSON storage)


class WarcraftLogsUnavailable(Exception):
    """WarcraftLogs can't be asked right now; the message says why, for moderators."""


def site() -> str:
    return wcl_client.site()


def _client(bot):
    client = getattr(bot, "wcl", None)
    if client is None or not (client.client_id and client.client_secret):
        raise WarcraftLogsUnavailable("WarcraftLogs isn't connected: add its API keys in Settings, Integrations.")
    return client


# --- raids (zones) -----------------------------------------------------------------------------------

def zones() -> List[dict]:
    """Every zone of the site that the bot has read: [{id, name, expansion, frozen, encounters,
    difficulties}], by id, newest first."""
    if not db.exists():
        return list((_memory.get("zones") or {}).values())
    rows = db.query("SELECT data FROM wcl_zones WHERE site = ? ORDER BY zone_id DESC", (site(),))
    return [json.loads(r["data"]) for r in rows]


def zone(zone_id) -> Optional[dict]:
    try:
        zone_id = int(zone_id)
    except (TypeError, ValueError):
        return None
    return next((z for z in zones() if z["id"] == zone_id), None)


def zones_age() -> Optional[float]:
    """Seconds since the zone list was read, or None if never."""
    if not db.exists():
        at = _memory.get("zones_at")
        return time.time() - at if at else None
    rows = db.query("SELECT MIN(updated_at) AS at FROM wcl_zones WHERE site = ?", (site(),))
    at = rows[0]["at"] if rows else None
    return time.time() - float(at) if at else None


def store_zones(found: List[dict]):
    now = time.time()
    if not db.exists():
        _memory["zones"] = {z["id"]: z for z in found}
        _memory["zones_at"] = now
        return
    with db.transaction() as conn:
        conn.execute("DELETE FROM wcl_zones WHERE site = ?", (site(),))
        conn.executemany("INSERT INTO wcl_zones (site, zone_id, name, data, updated_at) VALUES (?, ?, ?, ?, ?)",
                         [(site(), z["id"], z["name"], json.dumps(z), str(now)) for z in found])


async def refresh_zones(bot, *, force: bool = False) -> List[dict]:
    """Reads the site's zones from WarcraftLogs when the stored list is older
    than a day (or `force`). Never raises: an outdated list is still usable."""
    age = zones_age()
    if not force and age is not None and age < ZONE_REFRESH_SECONDS:
        return zones()
    try:
        found = await _client(bot).get_zones()
    except WarcraftLogsUnavailable:
        return zones()
    except Exception:
        log.warning("Couldn't read WarcraftLogs' raid list; using the stored one", exc_info=True)
        return zones()
    if found:
        store_zones(found)
    return zones()


def zone_size(z: dict) -> Optional[int]:
    sizes = [s for d in z.get("difficulties") or [] for s in d.get("sizes") or []]
    return max(sizes) if sizes else None


def zone_sizes(z: Optional[dict]) -> List[int]:
    """The group sizes WarcraftLogs lists for a raid, smallest first."""
    return sorted({s for d in (z or {}).get("difficulties") or [] for s in d.get("sizes") or [] if isinstance(s, int)})


def size_for(zone_id, players: int) -> Optional[int]:
    """The raid size a group of `players` played: the smallest size the
    raid comes in that fits them (Karazhan 10, a 10/25 raid with 14 people
    25), or None when the raid's sizes aren't known."""
    sizes = zone_sizes(zone(zone_id))
    if not sizes:
        return None
    return next((s for s in sizes if s >= players), sizes[-1])


def as_tier(zone_id) -> dict:
    """A raid as the raid features use it: {"name", "zone_id", "bosses": {name: id}, "size"}.
    A zone the bot hasn't read yet has no bosses until it has."""
    z = zone(zone_id)
    if z is None:
        return {"name": f"Raid {zone_id}", "zone_id": int(zone_id), "bosses": {}, "size": None}
    return {"name": z["name"], "zone_id": z["id"],
            "bosses": {e["name"]: e["id"] for e in z.get("encounters") or []}, "size": zone_size(z)}


def _ids(value) -> List[int]:
    out = []
    for v in value or []:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return list(dict.fromkeys(out))


def current() -> List[dict]:
    """The raids that count now (RAID_ZONE_IDS), in the configured order."""
    return [as_tier(z) for z in _ids(config.RAID_ZONE_IDS)]


def previous() -> List[dict]:
    """Earlier raids still worth showing (RAID_PREVIOUS_ZONE_IDS)."""
    return [as_tier(z) for z in _ids(config.RAID_PREVIOUS_ZONE_IDS) if z not in _ids(config.RAID_ZONE_IDS)]


def all_tiers() -> List[dict]:
    return current() + previous()


def find(name_or_id) -> Optional[dict]:
    """A counted raid by its name or zone id (as slash commands and stored
    posts refer to it), else None."""
    text = str(name_or_id or "").strip()
    for tier in all_tiers():
        if text.lower() == tier["name"].lower() or text == str(tier["zone_id"]):
            return tier
    return None


def for_zone(zone_id) -> Optional[dict]:
    """The counted raid a report's zone belongs to, else None."""
    return next((t for t in all_tiers() if t["zone_id"] == zone_id), None)


DUNGEON_DIFFICULTIES = ("dungeon", "mythic+", "keystone")


def is_dungeon(zone_id) -> bool:
    """Whether a zone is dungeon content the raid logs leave out
    (RAID_LOG_SKIP_DUNGEONS): a zone WarcraftLogs lists only for groups of
    5, or whose every difficulty is a dungeon one (Forever's "Dungeons").
    A raid that counts (RAID_ZONE_IDS / RAID_PREVIOUS_ZONE_IDS) never is."""
    if not getattr(config, "RAID_LOG_SKIP_DUNGEONS", True):
        return False
    try:
        zone_id = int(zone_id)
    except (TypeError, ValueError):
        return False
    if zone_id in _ids(config.RAID_ZONE_IDS) + _ids(config.RAID_PREVIOUS_ZONE_IDS):
        return False
    z = zone(zone_id)
    if z is None:
        return False
    names = [str(d.get("name") or "").lower() for d in z.get("difficulties") or []]
    if names and all(any(word in name for word in DUNGEON_DIFFICULTIES) for name in names):
        return True
    sizes = zone_sizes(z)
    return bool(sizes) and sizes[-1] <= 5


def encounter_zones() -> Dict[int, dict]:
    """{boss encounter id: {"id", "name"} of its raid}, so the fights of one
    log can be split per raid. A boss listed in several zones goes to a
    counted raid first, then the newest zone."""
    counted = _ids(config.RAID_ZONE_IDS) + _ids(config.RAID_PREVIOUS_ZONE_IDS)
    ordered = sorted(zones(), key=lambda z: (z["id"] not in counted,
                                             counted.index(z["id"]) if z["id"] in counted else 0, -z["id"]))
    found: Dict[int, dict] = {}
    for z in ordered:
        for e in z.get("encounters") or []:
            found.setdefault(int(e["id"]), {"id": z["id"], "name": z["name"]})
    return found


def fight_zones(fights: List[dict], fallback_zone_id: Optional[int] = None) -> Dict[int, int]:
    """{fight id: raid zone id} for one log's fights ({"id", "encounter_id"
    (0 or None for trash), "map_id"}): a boss fight belongs to its
    WarcraftLogs raid (`encounter_zones`; an unknown boss to
    `fallback_zone_id`, the log's own raid), trash to the raid whose bosses
    were fought on the same in-game map. Fights of no raid are left out.
    raid_nights.cut and the raid summary of one raid in a log use this."""
    by_encounter = encounter_zones()
    found: Dict[int, int] = {}
    maps: Dict[int, int] = {}
    for fight in fights:
        if not fight.get("encounter_id"):
            continue
        zone = by_encounter.get(int(fight["encounter_id"]))
        zone_id = zone["id"] if zone else fallback_zone_id
        if zone_id is None:
            continue
        found[fight["id"]] = zone_id
        if fight.get("map_id"):
            maps.setdefault(int(fight["map_id"]), zone_id)
    for fight in fights:
        if not fight.get("encounter_id") and fight.get("map_id") and int(fight["map_id"]) in maps:
            found[fight["id"]] = maps[int(fight["map_id"])]
    return found


def zone_choices() -> List[tuple]:
    """(zone id, label) for the dashboard's raid pickers: zones with several
    bosses first (newest first), then the rest (single-boss raids, speed-run
    zones, dungeons); a zone already chosen but not (yet) read is kept so it
    can be removed."""
    found = zones()
    choices = []
    for z in sorted(found, key=lambda z: (len(z.get("encounters") or []) <= 1, -z["id"])):
        bosses = len(z.get("encounters") or [])
        size = zone_size(z)
        detail = ", ".join(filter(None, [f"{bosses} boss" + ("es" if bosses != 1 else "") if bosses else None,
                                         f"{size} players" if size else None]))
        choices.append((z["id"], f"{z['name']} ({detail}; zone {z['id']})" if detail else f"{z['name']} (zone {z['id']})"))
    known = {z["id"] for z in found}
    for zid in _ids(config.RAID_ZONE_IDS) + _ids(config.RAID_PREVIOUS_ZONE_IDS):
        if zid not in known:
            choices.append((zid, f"Zone {zid} (not read from WarcraftLogs yet)"))
    return choices


# --- the guild ---------------------------------------------------------------------------------------

def _meta_key() -> str:
    return f"wcl_guild:{site()}:{int(config.WARCRAFTLOGS_GUILD_ID or 0)}"


def cached_guild() -> Optional[dict]:
    """The guild as last read from WarcraftLogs, or None."""
    if not config.WARCRAFTLOGS_GUILD_ID:
        return None
    raw = _memory.get(_meta_key()) if not db.exists() else db.get_meta(_meta_key())
    if not raw:
        return None
    return raw if isinstance(raw, dict) else json.loads(raw)


async def guild(bot) -> Optional[dict]:
    """{"id", "name", "faction", "server_slug", "server_name", "region", "url"} of
    WARCRAFTLOGS_GUILD_ID, read from WarcraftLogs at most weekly; None without
    a guild id or when WarcraftLogs doesn't know it."""
    if not config.WARCRAFTLOGS_GUILD_ID:
        return None
    cached = cached_guild()
    if cached and time.time() - cached.get("fetched_at", 0) < GUILD_REFRESH_SECONDS:
        return cached
    try:
        found = await _client(bot).get_guild(int(config.WARCRAFTLOGS_GUILD_ID))
    except Exception:
        log.warning("Couldn't read the guild from WarcraftLogs", exc_info=True)
        return cached
    if not found:
        log.warning("WarcraftLogs has no guild with id %s (Settings, Integrations, WarcraftLogs)",
                    config.WARCRAFTLOGS_GUILD_ID)
        return cached
    found["url"] = wcl_client.guild_url(found["id"])
    found["fetched_at"] = time.time()
    if db.exists():
        db.set_meta(_meta_key(), json.dumps(found))
    else:
        _memory[_meta_key()] = found
    return found


def server() -> dict:
    """{"slug", "name", "region", "guild_name", "guild_id"} the guild's characters are looked up
    with: WarcraftLogs' own answer for the guild when known, else the older settings."""
    known = cached_guild() or {}
    return {
        "slug": known.get("server_slug") or (config.SERVER_SLUG or "").strip().lower(),
        "name": known.get("server_name"),
        "region": (known.get("region") or config.SERVER_REGION or "").lower(),
        "guild_name": known.get("name") or config.GUILD_NAME or None,
        "guild_id": known.get("id") or (int(config.WARCRAFTLOGS_GUILD_ID) if config.WARCRAFTLOGS_GUILD_ID else None),
    }


def server_slug_for(ruleset: Optional[str]) -> str:
    """WarcraftLogs server slug for a character on this Blizzard ruleset (WoW
    Forever's "servers" are rulesets: "PvP" -> "pvp"); the guild's server
    when the ruleset is unknown or the guild's own."""
    guild_server = server()
    if not ruleset or (guild_server["name"] or "").lower() == ruleset.lower():
        return guild_server["slug"]
    return "-".join(ruleset.lower().split())


# --- characters ----------------------------------------------------------------------------------------

def metric_for(role: Optional[str]) -> str:
    """Healers are ranked by healing, everyone else by damage (WarcraftLogs'
    default is damage, which ranks a healer's few hits)."""
    return "hps" if (role or "").strip().lower() in HEALER_ROLES else "dps"


def _cache_key(name, slug, region, metric, zone_ids) -> str:
    return "|".join([name.lower(), slug, region, metric, ",".join(map(str, zone_ids))])


def _cached(key: str) -> Optional[dict]:
    if not db.exists():
        return _memory.get("char:" + key)
    rows = db.query("SELECT data, fetched_at FROM wcl_characters WHERE site = ? AND lookup = ?", (site(), key))
    if not rows:
        return None
    data = json.loads(rows[0]["data"])
    data["fetched_at"] = rows[0]["fetched_at"]
    return data


def _store(key: str, data: dict):
    if not db.exists():
        _memory["char:" + key] = data
        return
    db.execute("INSERT INTO wcl_characters (site, lookup, data, fetched_at) VALUES (?, ?, ?, ?) "
               "ON CONFLICT(site, lookup) DO UPDATE SET data = excluded.data, fetched_at = excluded.fetched_at",
               (site(), key, json.dumps(data), data["fetched_at"]))


def prune_cache(max_age_days: int = 30) -> int:
    """Drops cached characters not read for a while; returns how many."""
    if not db.exists():
        return 0
    cutoff = time.time() - max_age_days * 86400
    before = db.query("SELECT COUNT(*) AS n FROM wcl_characters WHERE fetched_at < ?", (cutoff,))[0]["n"]
    db.execute("DELETE FROM wcl_characters WHERE fetched_at < ?", (cutoff,))
    return before


async def character_parses(bot, name: str, *, role: Optional[str] = None, ruleset: Optional[str] = None,
                           force: bool = False) -> dict:
    """A character's WarcraftLogs rankings in every counted raid:
    {"found", "name", "url", "hidden", "metric", "fetched_at", "zones": [{zone_id, name,
    bosses: [...], ...}]} ("found" False: WarcraftLogs has no logs of them).

    From the cache when it's younger than WARCRAFTLOGS_CACHE_HOURS, or when
    the hour's points are running low; `force` (Refresh) asks again unless
    the cached answer is only minutes old. Raises WarcraftLogsUnavailable
    when WarcraftLogs can't be asked and nothing is cached."""
    tiers = [t for t in all_tiers() if t["bosses"]]  # a zone not read yet may not exist on this site
    if not tiers:
        raise WarcraftLogsUnavailable("No raids are chosen yet (Settings, Raid tiers).")
    if not server()["slug"]:
        await guild(bot)
    where = server()
    slug, region = server_slug_for(ruleset), where["region"]
    if not slug or not region:
        raise WarcraftLogsUnavailable("Set your guild's WarcraftLogs id (Settings, Integrations, WarcraftLogs).")
    metric = metric_for(role)
    zone_ids = [t["zone_id"] for t in tiers]
    key = _cache_key(name, slug, region, metric, zone_ids)
    cached = _cached(key)
    age = time.time() - cached["fetched_at"] if cached else None
    fresh_for = max(0.0, float(config.WARCRAFTLOGS_CACHE_HOURS or 0)) * 3600
    if cached and age < (MIN_FORCED_REFRESH_SECONDS if force else fresh_for):
        return cached

    client = _client(bot)
    left = client.points_left()
    if left is not None and left < (config.WARCRAFTLOGS_RESERVE_POINTS or 0):
        if cached:
            log.info("WarcraftLogs points low (%.0f left): %s's parses from the cache", left, name)
            return cached
        raise WarcraftLogsUnavailable(
            f"WarcraftLogs' hourly limit is nearly used up ({left:.0f} points left); parses can be added with "
            "Refresh later.")
    try:
        found = await client.get_character_parses(name, slug, region, zone_ids, metric)
    except Exception as exc:
        if cached:
            log.warning("WarcraftLogs lookup failed for %s; using the cached parses", name, exc_info=True)
            return cached
        log.warning("WarcraftLogs lookup failed for %s", name, exc_info=True)
        raise WarcraftLogsUnavailable("WarcraftLogs didn't answer; try Refresh in a few minutes.") from exc

    names = {t["zone_id"]: t["name"] for t in tiers}
    data = {"found": bool(found), "name": name, "metric": metric, "server": slug, "region": region,
            "url": (found or {}).get("url") or wcl_client.character_url(region, slug, name),
            "hidden": bool((found or {}).get("hidden")), "fetched_at": time.time(),
            "zones": [dict(z, name=names.get(z["zone_id"], f"Raid {z['zone_id']}"))
                      for z in (found or {}).get("zones") or []]}
    _store(key, data)
    return data


def summary_line(z: dict) -> Optional[str]:
    """"Best 72.4 · median 68.0 · 2 full clears" for one raid's rankings, or None without kills."""
    if not z.get("kills"):
        return None
    parts = []
    if z.get("best_average") is not None:
        parts.append(f"best {z['best_average']:.1f}")
    if z.get("median_average") is not None:
        parts.append(f"median {z['median_average']:.1f}")
    bosses = z.get("bosses") or []
    killed = sum(1 for b in bosses if b.get("kills"))
    parts.append(f"{z['full_clears']} full clear" + ("s" if z["full_clears"] != 1 else "")
                 if z.get("full_clears") else f"{killed}/{len(bosses)} bosses killed")
    return " · ".join(parts)
