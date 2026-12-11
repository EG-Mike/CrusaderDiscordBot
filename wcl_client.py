"""
Minimal WarcraftLogs (v2 GraphQL) client using the OAuth client-credentials flow.

Docs: https://www.warcraftlogs.com/api/docs
- Token URL: https://www.warcraftlogs.com/oauth/token (shared across all game versions)
- API URL:   https://{site}/api/v2/client, where the site is the
             WARCRAFTLOGS_SITE setting (forever.warcraftlogs.com for WoW
             Forever). Every game version has its own site with its own
             database and IDs; the main www.warcraftlogs.com host doesn't
             know Classic or Forever characters. Links to reports and
             characters use the same site (site_url and friends).
- WoW Forever: the API key must be opted in to WarcraftLogs' newer rate
  limits (on the Forever site's profile page), else every request is a 401.
  The budget is points per hour (1000 at the time of writing), shared by
  every bot using the same key, so lookups ask for everything they need in
  one request and their results are cached (raids.py).
"""

import re
import time
import asyncio
import logging
from collections import Counter
from typing import Optional, Tuple
import aiohttp

import config
from http_utils import basic_auth_header
from storage import ApplicationStore

log = logging.getLogger("wow-apply-bot.wcl")

TOKEN_URL = "https://www.warcraftlogs.com/oauth/token"
DEFAULT_SITE = "forever.warcraftlogs.com"
METRICS = ("dps", "hps")  # what a character's rankings are measured by: damage, or healing for healers


def site() -> str:
    """The WarcraftLogs site of the game version the guild plays (WARCRAFTLOGS_SITE),
    as a bare host. Settings validation keeps it a warcraftlogs.com host, since the
    API token is sent there."""
    value = (getattr(config, "WARCRAFTLOGS_SITE", "") or DEFAULT_SITE).strip().lower()
    value = re.sub(r"^https?://", "", value)
    return value.split("/", 1)[0] or DEFAULT_SITE


def is_valid_site(host: str) -> bool:
    host = re.sub(r"^https?://", "", (host or "").strip().lower()).split("/", 1)[0]
    return bool(re.fullmatch(r"([a-z0-9-]+\.)?warcraftlogs\.com", host))


def api_url() -> str:
    return f"https://{site()}/api/v2/client"


def site_url(path: str = "") -> str:
    return f"https://{site()}/{path.lstrip('/')}"


def part_ref(report_code: str, zone_id: Optional[int]) -> str:
    """How the raid summary names one raid's part of a log that covers
    several (raid_nights.py): "CODE:ZONE". A plain code is the whole log."""
    return f"{report_code}:{int(zone_id)}" if zone_id else report_code


def split_ref(ref: str) -> Tuple[str, Optional[int]]:
    """(report code, raid zone id or None) of a report code or part_ref."""
    code, _, zone = (ref or "").partition(":")
    return code, (int(zone) if zone.isdigit() else None)


def report_url(report_code: str, fight_id=None) -> str:
    """The report on WarcraftLogs (a part_ref links to its whole log)."""
    code, _ = split_ref(report_code)
    return site_url(f"reports/{code}" + (f"#fight={fight_id}" if fight_id else ""))


def character_url(region: str, server_slug: str, name: str) -> str:
    from urllib.parse import quote
    return site_url(f"character/{(region or '').lower()}/{server_slug}/{quote(name)}")


def guild_url(guild_id) -> str:
    return site_url(f"guild/id/{guild_id}")

# Matches a bare WCL report code or a full report URL/link - the one place
# this parsing lives (cogs/raid_summary.py and cogs/attendance.py both used
# to keep their own identical copy of this regex/function; kept here since
# it's WCL-specific, not generic Discord-bot logic).
REPORT_LINK_RE = re.compile(r"(?:reports/|^)([A-Za-z0-9]{8,20})(?:[/#].*)?$")
REPORT_CODE_RE = re.compile(r"[A-Za-z0-9]{8,20}")
PART_REF_RE = re.compile(r"[A-Za-z0-9]{8,20}:\d{1,9}")
# A report link anywhere in a message (any WarcraftLogs site).
REPORT_URL_IN_TEXT_RE = re.compile(r"warcraftlogs\.com/reports/([A-Za-z0-9]{8,20})")


def report_codes_in(text: str) -> list:
    """Every WarcraftLogs report code linked in `text`, first seen first."""
    found = []
    for code in REPORT_URL_IN_TEXT_RE.findall(text or ""):
        if code not in found:
            found.append(code)
    return found


def extract_report_code(link: str) -> str:
    """Accepts a bare report code, a part_ref or a full WCL report URL."""
    link = link.strip().rstrip("/")
    if PART_REF_RE.fullmatch(link):
        return link
    match = REPORT_LINK_RE.search(link)
    return match.group(1) if match else link


# Backoff schedule for a 429 Too Many Requests from the API (WCL's hourly
# points budget, not a dead endpoint) - see _post_graphql. Sums to 220s;
# get_report_summary() alone can make 20-30+ of these calls for one report
# (one per kill fight, plus deaths/damage/healing/casts/potions/interrupts/
# dispels), all from within a single deferred slash-command interaction, so
# this stays well short of Discord's ~15-minute interaction-followup
# window even if the limit is hit more than once during one fetch.
RATE_LIMIT_RETRY_BACKOFFS_SECONDS = [10, 30, 60, 120]

_ROLE_KEY_MAP = {
    "tanks": "tank", "tank": "tank",
    "healers": "healer", "healer": "healer",
    "dps": "dps",
}


def _normalize_role(role_key: str) -> str:
    return _ROLE_KEY_MAP.get((role_key or "").lower(), "dps")

# Every key get_report_summary()'s cached entry must have. Checked on every
# cache read (see get_report_summary) rather than just checking for
# "fights" - a per-report cache is persisted to disk (wcl_report_cache.json)
# and outlives the process, so an entry cached by an older version of this
# method (before some field existed) would otherwise be returned as-is,
# missing that field, and crash whatever downstream code expects it (this
# happened for real: "healing_done" was added after some reports were
# already cached). An incomplete entry just gets transparently re-fetched
# once instead.
_SUMMARY_KEYS = {
    "zone", "start_time", "end_time", "fights", "kill_counts", "parses", "deaths", "damage_done", "healing_done",
    "overheal_pct", "overheal_raw", "activity", "potion_casts", "interrupts", "dispels",
}

CHARACTER_QUERY = """
query CharacterLookup($name: String!, $serverSlug: String!, $serverRegion: String!) {
  characterData {
    character(name: $name, serverSlug: $serverSlug, serverRegion: $serverRegion) {
      id
      name
      classID
      level
      hidden
      guilds {
        name
      }
      server {
        name
        region { name }
      }
      zoneRankings
    }
  }
}
"""

# Ground-truth class id -> name map, fetched from WCL itself rather than
# hardcoded - retail/classic class IDs don't necessarily match, so we ask the
# API directly instead of guessing.
CLASS_MAP_QUERY = """
query ClassMap {
  gameData {
    classes {
      id
      name
    }
  }
}
"""

# --- attendance tracking (report-level, not character-level) ---

REPORT_PLAYER_DETAILS_QUERY = """
query ReportPlayers($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      playerDetails(fightIDs: $fightIDs)
    }
  }
}
"""

# --- raid summary (report-level, reuses the same cached fetch as attendance) ---
#
# One request gets every fight (including wipes - kill: false - and trash,
# kill: null, which attendance ignores but pull-count/first-kill-badge
# reporting needs) plus the whole report's parse rankings in a single shot,
# rather than the fight-by-fight playerDetails loop that's needed for
# attendance's roster/kill-count data. get_report_summary() below fetches
# this ONCE per report and merges it with the existing kill_counts fetch
# into one cache entry - see its docstring.
REPORT_FIGHTS_AND_RANKINGS_QUERY = """
query ReportFightsAndRankings($code: String!) {
  reportData {
    report(code: $code) {
      title
      startTime
      endTime
      zone { id name }
      fights {
        id
        name
        encounterID
        kill
        difficulty
        startTime
        endTime
        bossPercentage
        fightPercentage
        friendlyPlayers
        gameZone { id }
      }
      masterData { actors(type: "Player") { id name subType } }
      rankings
    }
  }
}
"""

# dataType: Deaths, across every fight at once (a single table query, not
# one per fight) - who died and how many times, for the "fun stats" section.
REPORT_DEATHS_QUERY = """
query ReportDeaths($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      table(fightIDs: $fightIDs, dataType: Deaths)
    }
  }
}
"""

# dataType: DamageDone, across every fight at once (bosses AND trash, same
# as WCL's own "Overall" damage-done ranking view) - the "top damage"
# section.
REPORT_DAMAGE_DONE_QUERY = """
query ReportDamageDone($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      table(fightIDs: $fightIDs, dataType: DamageDone)
    }
  }
}
"""

# dataType: Healing, across every fight at once - the "highest healing done"
# raid MVP line.
REPORT_HEALING_QUERY = """
query ReportHealing($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      table(fightIDs: $fightIDs, dataType: Healing)
    }
  }
}
"""

# dataType: Casts, across every fight at once - per-player cast counts
# broken down by ability (same nested-breakdown shape DamageDone/Healing
# entries use for their own per-ability totals). Source of the "Top
# Activity %" leaderboard - confirmed live that each entry here
# also carries its own activeTime, and that dataType: Summary (originally
# used for Activity %) returns a completely different report-wide shape
# with no per-player rows at all - see _fetch_casts_table. NOT used for
# potions - also confirmed live that a potion's own use-cast never appears
# here by name at all (checked a real 38-entry Casts table, zero hits for
# either tracked potion) - see _fetch_buff_usage_by_player instead, which
# tracks the temporary buff a potion grants.
REPORT_CASTS_QUERY = """
query ReportCasts($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      table(fightIDs: $fightIDs, dataType: Casts)
    }
  }
}
"""

# dataType: Interrupts / Dispels, across every fight at once - flat per-
# player totals, same shape as Deaths/DamageDone - the "Top Interrupters"/
# "Top Dispellers" fun-stat leaderboards.
REPORT_INTERRUPTS_QUERY = """
query ReportInterrupts($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      table(fightIDs: $fightIDs, dataType: Interrupts)
    }
  }
}
"""

REPORT_DISPELS_QUERY = """
query ReportDispels($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      table(fightIDs: $fightIDs, dataType: Dispels)
    }
  }
}
"""

# --- buff/debuff uptime tracking (cogs/raid_summary.py's "Buff/Debuff
# Uptime" section) ---
#
# dataType: Debuffs/Buffs, unfiltered by abilityID - returns every aura's
# own totalUptime (ms) within the given fights, one entry per distinct
# ability. config.TRACKED_DEBUFFS/TRACKED_BUFFS match against these entries'
# NAME client-side (see that file's comment on why: matching by exact spell
# ID would miss whichever rank a given raid actually used). hostilityType
# picks which side's auras this reads: Enemies for a debuff living on the
# boss, Friendlies for a buff living on a raid member.
REPORT_DEBUFFS_QUERY = """
query ReportDebuffs($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      table(fightIDs: $fightIDs, dataType: Debuffs, hostilityType: Enemies)
    }
  }
}
"""

REPORT_BUFFS_QUERY = """
query ReportBuffs($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      table(fightIDs: $fightIDs, dataType: Buffs, hostilityType: Friendlies)
    }
  }
}
"""

# Same two tables, viewed "by source"/"by target" instead of the default
# per-ability view - regroups entries by PLAYER instead, each carrying a
# nested per-ability uptime breakdown, so the raid summary can call out
# whichever raider contributed the most of a tracked debuff/buff's uptime
# (the applying warrior/warlock for a debuff kept on the boss; the paladin's
# target - usually the tank - actually wearing a buff). The `viewBy`
# argument and this per-player nested shape mirror how WCL's own UI lets you
# flip a Buffs/Debuffs tab between "by ability" and "by source"/"by target",
# but - like GUILD_ZONE_RANKINGS_QUERY above - this could not be verified
# against a live report from this sandbox; see get_report_aura_uptime's
# docstring for how a shape surprise here degrades gracefully.
REPORT_DEBUFFS_BY_SOURCE_QUERY = """
query ReportDebuffsBySource($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      table(fightIDs: $fightIDs, dataType: Debuffs, hostilityType: Enemies, viewBy: Source)
    }
  }
}
"""

REPORT_BUFFS_BY_TARGET_QUERY = """
query ReportBuffsByTarget($code: String!, $fightIDs: [Int]!) {
  reportData {
    report(code: $code) {
      table(fightIDs: $fightIDs, dataType: Buffs, hostilityType: Friendlies, viewBy: Target)
    }
  }
}
"""

# A guild's ranks for one raid (zone): progress (how far into the raid,
# then how fast it got there), speed (fastest clear) and complete-raid speed,
# each as world/region/server rank. Checked live on the Forever site
# (2026-12-10): every part is null until the guild has a ranked kill.
GUILD_ZONE_RANKINGS_QUERY = """
query GuildZoneRankings($id: Int!, $zoneId: Int!, $size: Int) {
  guildData {
    guild(id: $id) {
      id
      name
      zoneRanking(zoneId: $zoneId) {
        progress(size: $size) { worldRank { number } regionRank { number } serverRank { number } }
        speed(size: $size) { worldRank { number } regionRank { number } serverRank { number } }
      }
    }
  }
}
"""

# A guild by its WarcraftLogs id (the number in /guild/id/<id>): its name and
# server. WoW Forever has no realms: the "server" is the ruleset (slug
# "pvp", name "PvP"), and character names are "First Surname".
GUILD_QUERY = """
query Guild($id: Int!) {
  guildData { guild(id: $id) { id name faction { name } server { slug name region { slug } } } }
}
"""

# The site's raids and dungeons, with their bosses. One request, refreshed
# rarely (raids.py keeps it in the database).
ZONES_QUERY = """
query Zones {
  worldData {
    expansions {
      id
      name
      zones { id name frozen encounters { id name } difficulties { id name sizes } }
    }
  }
}
"""

# A report's raid and times only (about one point): enough to know which
# raid a log is for without reading its fights and tables.
REPORT_ZONE_QUERY = """
query ReportZone($code: String!) {
  reportData { report(code: $code) { title startTime endTime zone { id name } } }
}
"""

REPORT_INFO_QUERY = """
query ReportInfo($code: String!) {
  reportData { report(code: $code) { title startTime endTime zone { id name } owner { name } } }
}
"""

# A report's info plus its fights with who was in them and where they
# happened (about three points): enough to split a log that covers several
# raids into one piece per raid (raid_nights.py). gameZone is the in-game
# map, not the WarcraftLogs zone; the boss fights' encounter ids say which
# raid a map belongs to.
REPORT_FIGHTS_QUERY = """
query ReportFights($code: String!) {
  reportData {
    report(code: $code) {
      title startTime endTime zone { id name } owner { name }
      fights { id encounterID kill startTime endTime gameZone { id } friendlyPlayers }
      masterData { actors(type: "Player") { id name } }
    }
  }
}
"""

RATE_LIMIT_FIELDS = "rateLimitData { limitPerHour pointsSpentThisHour pointsResetIn }"


def character_parses_query(zone_ids: list, metric: str) -> str:
    """One request for a character and its rankings in every given raid,
    measured by `metric` (dps or hps), plus the rate-limit counter (free).
    Zone ids and the metric go into the query text (aliases and an enum
    can't be variables), so both are checked here."""
    if metric not in METRICS:
        raise ValueError(f"Unknown metric {metric!r}")
    zones = "\n".join(f"      z{int(z)}: zoneRankings(zoneID: {int(z)}, metric: {metric})" for z in zone_ids)
    return f"""
query CharacterParses($name: String!, $serverSlug: String!, $serverRegion: String!) {{
  characterData {{
    character(name: $name, serverSlug: $serverSlug, serverRegion: $serverRegion) {{
      id
      name
      classID
      hidden
      guilds {{ id name }}
{zones}
    }}
  }}
  {RATE_LIMIT_FIELDS}
}}
"""


def parse_zone_rankings(zone_id: int, raw) -> dict:
    """One raid's rankings (Character.zoneRankings) as plain data:
    {zone_id, metric, size, best_average, median_average, kills, full_clears,
    spec, bosses: [{id, name, kills, best, median, spec, fastest_ms}]}.
    A boss without a kill has kills 0 and no percentages. full_clears is the
    fewest kills of any boss (killing one boss often doesn't make a clear)."""
    raw = raw if isinstance(raw, dict) else {}
    bosses, specs = [], Counter()
    for r in raw.get("rankings") or []:
        encounter = r.get("encounter") or {}
        kills = r.get("totalKills") or 0
        bosses.append({
            "id": encounter.get("id"), "name": encounter.get("name") or "?", "kills": kills,
            "best": r.get("rankPercent"), "median": r.get("medianPercent"), "spec": r.get("spec"),
            "fastest_ms": r.get("fastestKill") or None,
        })
        if r.get("spec"):
            specs[r["spec"]] += kills or 1
    return {
        "zone_id": zone_id,
        "metric": raw.get("metric"),
        "size": raw.get("size"),
        "best_average": raw.get("bestPerformanceAverage"),
        "median_average": raw.get("medianPerformanceAverage"),
        "kills": sum(b["kills"] for b in bosses),
        "full_clears": min((b["kills"] for b in bosses), default=0),
        "spec": specs.most_common(1)[0][0] if specs else None,
        "bosses": bosses,
    }


# Root-level (not scoped to any report/character/guild) - WCL's own live
# rate-limit counter for the current hourly window. Used by cogs/raid_summary.py's
# one-time bulk-import command to pace itself against the account's actual
# remaining budget - see get_rate_limit_status.
RATE_LIMIT_QUERY = """
query RateLimit {
  rateLimitData {
    limitPerHour
    pointsSpentThisHour
    pointsResetIn
  }
}
"""


class WarcraftLogsClient:
    def __init__(self, client_id: str, client_secret: str, report_cache_path: str = "wcl_report_cache.json"):
        self.client_id = client_id
        self.client_secret = client_secret
        self._token = None
        self._token_expires_at = 0
        self._class_map = None  # cached id -> name, fetched once from the API

        # Caches each report's raw per-player kill-fight tally, keyed by
        # report code - a WCL report's fight/kill data doesn't change once
        # uploaded, so once we've paid the cost of walking every kill fight
        # for a report, we never need to do it again. Deliberately caches
        # the raw counts (not a pre-filtered attendance set), so changing
        # ATTENDANCE_MIN_KILLS_PER_LOG later still works correctly against
        # already-cached data - see get_report_attendance() below. To force
        # a re-fetch for a specific report (e.g. if you suspect it was
        # re-uploaded/edited), delete that file or its entry manually.
        self._report_cache = ApplicationStore(path=report_cache_path)

        # Set by _post_graphql the moment ANY request hits a 429, so a
        # request made moments later (e.g. the next kill fight in
        # the next request in a loop) waits out the same known cooldown up
        # front instead of hammering WCL again just to get refused a second
        # time - see _post_graphql's docstring.
        self._rate_limited_until = 0.0
        # The latest rateLimitData any answer included (see _note_rate_limit).
        self.rate_limit = None

    def invalidate_report(self, report_code: str):
        """Drops a report's ENTIRE cached entry (summary + any lazily-cached
        aura_uptime/boss_only_totals/role_composition sub-keys living
        alongside it), forcing every one of those to be re-fetched from WCL
        next time they're needed. Used when a fight-inclusion/exclusion rule
        changes (e.g. config.EXCLUDED_ENCOUNTER_IDS) so already-imported
        reports pick up the correction without a full re-import - see
        cogs/tier_retrospective.py's cache-refresh command. A plain code
        also drops the cached parts of that log (part_ref)."""
        self._report_cache.delete(report_code)
        if ":" not in report_code:
            for key, _ in list(self._report_cache.items()):
                if str(key).startswith(report_code + ":"):
                    self._report_cache.delete(key)

    async def _get_token(self) -> str:
        if self._token and time.time() < self._token_expires_at - 30:
            log.debug("Reusing cached WCL API token (expires in %.0fs)", self._token_expires_at - time.time())
            return self._token

        if not (self.client_id and self.client_secret):
            raise RuntimeError(
                "WarcraftLogs isn't connected yet: add the WarcraftLogs API keys in the web dashboard "
                "(Settings -> Integrations)."
            )

        auth_header = basic_auth_header(self.client_id, self.client_secret)
        async with aiohttp.ClientSession(trust_env=True) as session:
            async with session.post(
                TOKEN_URL,
                data={"grant_type": "client_credentials"},
                headers={"Authorization": auth_header},
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()

        self._token = data["access_token"]
        self._token_expires_at = time.time() + data.get("expires_in", 3600)
        log.debug("Fetched a new WCL API token (expires in %ss)", data.get("expires_in", 3600))
        return self._token

    async def _post_graphql(self, session: aiohttp.ClientSession, headers: dict, query: str,
                             variables: Optional[dict] = None) -> dict:
        """
        THE single low-level POST point for every GraphQL request this
        client makes against the API - every call site used to do its own
        bare session.post()/raise_for_status(), none of which handled WCL's
        429 Too Many Requests specially, so hitting it anywhere (this
        client can make 20-30+ requests fetching one report) surfaced as a
        hard failure straight to whatever Discord command was running (e.g.
        /raidsummary's "Couldn't fetch WCL report ...: 429, message='Too
        Many Requests'"). A 429 here is WCL's own hourly points budget
        running dry, not the API being down, so this retries with
        increasing backoff (RATE_LIMIT_RETRY_BACKOFFS_SECONDS) instead of
        raising on the first hit - from the caller's side (a /raidsummary
        interaction, always deferred before this runs) that just looks like
        the command taking longer than usual, not failing. self.
        _rate_limited_until is shared across every call this client makes
        (not just retries of THIS request), so a 429 hit by one request
        makes every other request made in the meantime wait out the same
        cooldown up front rather than each independently hammering WCL and
        getting refused again.

        Still raises aiohttp.ClientResponseError (429) if the backoff
        schedule runs out while still rate-limited, or immediately for any
        other HTTP error status - same failure contract every caller here
        already handled before this existed.
        """
        now = time.monotonic()
        if self._rate_limited_until > now:
            wait = self._rate_limited_until - now
            log.info("WCL still rate-limited from an earlier request - waiting %.0fs before this one", wait)
            await asyncio.sleep(wait)

        backoffs = [*RATE_LIMIT_RETRY_BACKOFFS_SECONDS, None]  # None = final attempt, no more retries after
        for backoff in backoffs:
            async with session.post(
                api_url(), json={"query": query, "variables": variables or {}}, headers=headers,
            ) as resp:
                if resp.status != 429:
                    resp.raise_for_status()
                    payload = await resp.json()
                    self._note_rate_limit(payload)
                    return payload
                if backoff is None:
                    resp.raise_for_status()  # out of retries - raise the 429 for the caller to handle

                retry_after = resp.headers.get("Retry-After")
                wait_seconds = float(retry_after) if retry_after else backoff

            self._rate_limited_until = time.monotonic() + wait_seconds
            log.warning("WCL rate-limited (429 Too Many Requests) - retrying in %.0fs", wait_seconds)
            await asyncio.sleep(wait_seconds)

    async def _get_class_map(self) -> dict:
        """Fetches and caches the real classID -> name map from WCL itself."""
        if self._class_map is not None:
            return self._class_map

        token = await self._get_token()
        headers = {"Authorization": f"Bearer {token}"}

        async with aiohttp.ClientSession(trust_env=True) as session:
            payload = await self._post_graphql(session, headers, CLASS_MAP_QUERY)

        if "errors" in payload:
            raise RuntimeError(f"WarcraftLogs API error: {payload['errors']}")

        classes = payload.get("data", {}).get("gameData", {}).get("classes") or []
        self._class_map = {c["id"]: c["name"] for c in classes}
        return self._class_map

    async def get_character(self, name: str, server_slug: str, server_region: str):
        """
        Returns a dict with parsed character info, or None if the character
        wasn't found on WarcraftLogs (which can also just mean they have no
        logs uploaded yet).
        """
        token = await self._get_token()
        headers = {"Authorization": f"Bearer {token}"}

        async with aiohttp.ClientSession(trust_env=True) as session:
            payload = await self._post_graphql(
                session, headers, CHARACTER_QUERY,
                {"name": name, "serverSlug": server_slug, "serverRegion": server_region},
            )

        if "errors" in payload:
            raise RuntimeError(f"WarcraftLogs API error: {payload['errors']}")

        char = payload.get("data", {}).get("characterData", {}).get("character")
        if not char:
            return None

        class_map = await self._get_class_map()
        return self._parse_character(char, server_region, server_slug, class_map)

    def _parse_character(self, char: dict, server_region: str, server_slug: str, class_map: dict) -> dict:
        class_name = class_map.get(char.get("classID"), "Unknown class")

        guilds = char.get("guilds") or []
        guild_name = guilds[0]["name"] if guilds else "None"

        zr = char.get("zoneRankings") or {}
        best_perf = zr.get("bestPerformanceAverage")
        median_perf = zr.get("medianPerformanceAverage")

        profile_url = character_url(server_region, server_slug, char["name"])

        return {
            "id": char["id"],
            "name": char["name"],
            "class_name": class_name,
            "level": char.get("level"),
            "hidden": char.get("hidden", False),
            "guild_name": guild_name,
            "best_performance_average": best_perf,
            "median_performance_average": median_perf,
            "profile_url": profile_url,
        }

    def _note_rate_limit(self, payload: dict):
        """Keeps the latest rate-limit counter from any answer that includes it."""
        data = ((payload or {}).get("data") or {}).get("rateLimitData")
        if isinstance(data, dict) and data.get("limitPerHour"):
            self.rate_limit = {"limit_per_hour": data["limitPerHour"],
                               "points_spent": data.get("pointsSpentThisHour") or 0,
                               "points_reset_in": data.get("pointsResetIn"), "at": time.time()}

    def points_left(self):
        """Points left this hour as of the last answer that said so, or None
        when unknown (or the hour it was about has passed)."""
        rl = self.rate_limit
        if not rl or time.time() - rl["at"] > (rl.get("points_reset_in") or 0):
            return None
        return max(0.0, rl["limit_per_hour"] - rl["points_spent"])

    async def _query(self, query: str, variables: Optional[dict] = None) -> dict:
        """One request; WarcraftLogs' errors become RuntimeError."""
        token = await self._get_token()
        async with aiohttp.ClientSession(trust_env=True) as session:
            payload = await self._post_graphql(session, {"Authorization": f"Bearer {token}"}, query, variables)
        if payload.get("errors") and not payload.get("data"):
            raise RuntimeError(f"WarcraftLogs API error: {payload['errors']}")
        return payload.get("data") or {}

    async def get_guild(self, guild_id: int):
        """{"id", "name", "faction", "server_slug", "server_name", "region"} or None."""
        guild = ((await self._query(GUILD_QUERY, {"id": int(guild_id)})).get("guildData") or {}).get("guild")
        if not guild:
            return None
        server = guild.get("server") or {}
        return {"id": guild["id"], "name": guild.get("name"), "faction": (guild.get("faction") or {}).get("name"),
                "server_slug": server.get("slug"), "server_name": server.get("name"),
                "region": ((server.get("region") or {}).get("slug") or "").lower()}

    async def get_zones(self) -> list:
        """Every zone on the site: [{id, name, expansion, frozen, encounters: [{id, name}],
        difficulties: [{id, name, sizes}]}]."""
        data = await self._query(ZONES_QUERY)
        zones = []
        for expansion in (data.get("worldData") or {}).get("expansions") or []:
            for zone in expansion.get("zones") or []:
                zones.append({"id": zone["id"], "name": zone.get("name") or f"Zone {zone['id']}",
                              "expansion": expansion.get("name"), "frozen": bool(zone.get("frozen")),
                              "encounters": [{"id": e["id"], "name": e.get("name")}
                                             for e in zone.get("encounters") or []],
                              "difficulties": zone.get("difficulties") or []})
        return zones

    async def get_character_parses(self, name: str, server_slug: str, server_region: str, zone_ids: list,
                                   metric: str = "dps"):
        """A character and its rankings in every given raid, in ONE request:
        {"id", "name", "class_id", "hidden", "guilds", "url", "metric",
        "zones": [parse_zone_rankings(...)]}, or None when WarcraftLogs doesn't
        know the character (no logs yet). Raises on API errors."""
        data = await self._query(character_parses_query(zone_ids, metric),
                                 {"name": name, "serverSlug": server_slug, "serverRegion": server_region})
        char = (data.get("characterData") or {}).get("character")
        if not char:
            return None
        return {
            "id": char.get("id"), "name": char.get("name") or name, "class_id": char.get("classID"),
            "hidden": bool(char.get("hidden")), "guilds": [g.get("name") for g in char.get("guilds") or []],
            "url": character_url(server_region, server_slug, char.get("name") or name), "metric": metric,
            "zones": [parse_zone_rankings(int(z), char.get(f"z{int(z)}")) for z in zone_ids],
        }

    def _parse_rankings(self, raw) -> list:
        """
        Best-effort parse of Report.rankings' JSON blob into a flat list of
        {name, class, spec, rank_percent, fight_id, boss_name, role}. This
        JSON shape could not be verified against a live report from this
        sandbox (see the module docstring) - on any structural surprise this
        logs a warning and returns [] rather than raising, so an unexpected
        WCL response degrades the summary's parse-highlight section to "no
        data" instead of breaking the whole report fetch.

        Two independent sources for which boss an entry belongs to, since
        the original guess (entry["fight"] joined against fights[].id) was
        confirmed wrong in practice (every entry came back "Unknown boss"):
        entry["encounter"]["name"] if the entry carries it directly (which
        WCL's own Rankings tab groups by, so it's the more likely field to
        actually be there), AND a fight-id join as a fallback, now trying
        both a "fightID" and "fight" key rather than assuming one. Callers
        should prefer boss_name and only fall back to joining fight_id
        against their own fights list if boss_name is empty.
        """
        if not isinstance(raw, dict):
            return []
        parses = []
        try:
            for entry in raw.get("data") or []:
                fight_id = entry.get("fightID", entry.get("fight"))
                encounter = entry.get("encounter") or {}
                boss_name = encounter.get("name")
                roles = entry.get("roles") or {}
                for role_name, role_data in roles.items():
                    if not isinstance(role_data, dict):
                        continue
                    for char in role_data.get("characters") or []:
                        parses.append({
                            "name": char.get("name"),
                            "class": char.get("class"),
                            "spec": char.get("spec"),
                            "rank_percent": char.get("rankPercent"),
                            "fight_id": fight_id,
                            "boss_name": boss_name,
                            "role": role_name,
                        })
        except Exception:
            log.warning("Unexpected shape for report rankings - skipping parse highlights", exc_info=True)
            return []
        return parses

    async def _fetch_table_entries(self, session, headers, report_code: str, fight_ids: list, query: str,
                                    key: str = "entries") -> list:
        """
        Shared HTTP + unwrap for report table() queries (Deaths,
        DamageDone, ...) - one request across the given fight IDs, not one
        per fight. Returns the raw list under `key`, or [] on any failure/
        unexpected shape - see _parse_rankings' docstring, same best-effort
        reasoning applies to table() shapes too.

        `key` defaults to "entries" (every plain per-player table uses
        that), but a Buffs/Debuffs table's per-ability list sits under
        "auras" instead - confirmed live, see
        REPORT_DEBUFFS_QUERY/REPORT_BUFFS_QUERY's docstring - so callers
        for those pass key="auras".
        """
        if not fight_ids:
            return []
        try:
            payload = await self._post_graphql(session, headers, query, {"code": report_code, "fightIDs": fight_ids})
        except Exception:
            log.warning("Failed to fetch report table for %s", report_code, exc_info=True)
            return []

        if "errors" in payload:
            log.warning("WCL error fetching report table for %s: %s", report_code, payload["errors"])
            return []

        report_data = payload.get("data", {}).get("reportData", {}).get("report") or {}
        table = report_data.get("table") or {}
        inner = table.get("data") if isinstance(table.get("data"), dict) else table
        return (inner or {}).get(key) or []

    async def _fetch_deaths(self, session, headers, report_code: str, fight_ids: list) -> dict:
        """Best-effort {character_name: death_count} across the whole report."""
        entries = await self._fetch_table_entries(session, headers, report_code, fight_ids, REPORT_DEATHS_QUERY)
        counts = Counter()
        try:
            for entry in entries:
                name = entry.get("name")
                if name:
                    counts[name] += entry.get("total") or entry.get("count") or 1
        except Exception:
            log.warning("Unexpected shape for deaths table - skipping", exc_info=True)
            return {}
        return dict(counts)

    async def _fetch_damage_done(self, session, headers, report_code: str, fight_ids: list) -> dict:
        """Best-effort {character_name: total_damage} across the whole
        report (bosses AND trash - same fight_ids as everything else here,
        matching WCL's own "Overall" damage-done ranking view)."""
        entries = await self._fetch_table_entries(session, headers, report_code, fight_ids, REPORT_DAMAGE_DONE_QUERY)
        totals = Counter()
        try:
            for entry in entries:
                name = entry.get("name")
                if name:
                    totals[name] += entry.get("total") or 0
        except Exception:
            log.warning("Unexpected shape for damage-done table - skipping", exc_info=True)
            return {}
        return dict(totals)

    async def _fetch_healing_done(self, session, headers, report_code: str, fight_ids: list) -> tuple:
        """Returns (healing_done, overheal_pct, overheal_raw) from ONE
        Healing-table fetch - healing_done is {character_name:
        total_effective_healing} (the "highest healing done" raid MVP line
        and Top Healing leaderboard), overheal_pct is {character_name:
        overheal_percent} for the Least Overhealed leaderboard.
        overheal_raw is {character_name: overheal_amount} - the RAW
        pre-percentage number, kept alongside overheal_pct specifically so
        a caller aggregating overheal across MANY reports (e.g. a planned
        end-of-tier retrospective) can sum raw overheal and raw effective
        healing separately and divide once at the end - summing or
        averaging per-report PERCENTAGES across raids of different lengths
        would be mathematically wrong. overheal_pct/overheal_raw are both
        best-effort on top of the already-confirmed healing_done: they
        ASSUME each entry also carries a direct "overheal" field alongside
        "total" (effective healing) - NOT independently verified against a
        live report (see this file's other best-effort caveats) - a wrong
        field name just means both come back {} (those leaderboards omit
        themselves), it can't affect the confirmed-working healing_done
        totals."""
        entries = await self._fetch_table_entries(session, headers, report_code, fight_ids, REPORT_HEALING_QUERY)
        totals = Counter()
        overheal_pct = {}
        overheal_raw = {}
        try:
            for entry in entries:
                name = entry.get("name")
                if not name:
                    continue
                effective = entry.get("total") or 0
                totals[name] += effective
                overheal = entry.get("overheal")
                if overheal is not None:
                    overheal_raw[name] = overheal_raw.get(name, 0) + overheal
                    raw_total = effective + overheal
                    if raw_total:
                        overheal_pct[name] = overheal / raw_total * 100
        except Exception:
            log.warning("Unexpected shape for healing table - skipping", exc_info=True)
            return {}, {}, {}
        return dict(totals), overheal_pct, overheal_raw

    async def _fetch_casts_table(self, session, headers, report_code: str, fight_ids: list) -> list:
        """Raw per-player Casts-table entries, used for Activity % (see
        _extract_activity) - confirmed live that dataType:
        Summary does NOT return per-player rows at all (its "data" is a
        report-wide {totalTime, composition, damageDone, healingDone,
        damageTaken} shape with nothing resembling per-player activeTime),
        while the Casts table's own per-player entries carry activeTime
        directly. NOT used for potions (see _fetch_buff_usage_by_player) -
        also confirmed live that a potion's own use-cast never appears here
        by name at all, only the temporary buff it grants does."""
        return await self._fetch_table_entries(session, headers, report_code, fight_ids, REPORT_CASTS_QUERY)

    def _extract_activity(self, casts_entries: list, total_duration_ms: int) -> dict:
        """Best-effort {character_name: activity_pct} - each player's
        activeTime (confirmed live to sit directly on their Casts-table
        entry, see _fetch_casts_table) as a % of the raid's total selected-
        fight duration, matching WCL's own "Active %" column."""
        result = {}
        try:
            for entry in casts_entries:
                name = entry.get("name")
                active_ms = entry.get("activeTime")
                if name and active_ms is not None and total_duration_ms:
                    result[name] = min(100.0, active_ms / total_duration_ms * 100)
        except Exception:
            log.warning("Unexpected shape for casts table (activity) - skipping", exc_info=True)
            return {}
        return result

    async def _fetch_nested_count_table(self, session, headers, report_code: str, fight_ids: list, query: str) -> dict:
        """Best-effort {character_name: total} for Interrupts/Dispels -
        confirmed live that these do NOT come back as a flat
        per-player list like Deaths/DamageDone: the top-level "entries" is
        a single wrapper object whose OWN "entries" list is one row per
        interrupted/dispelled ability (e.g. a boss's "Fireball" cast, or a
        dispelled "Poison Shield" buff), and each of THOSE carries a
        "details" list of the players who did it, with their own per-
        ability "total" - two levels deeper than assumed originally."""
        wrapper_entries = await self._fetch_table_entries(session, headers, report_code, fight_ids, query)
        result = {}
        try:
            for wrapper in wrapper_entries:
                for ability_row in wrapper.get("entries") or []:
                    for detail in ability_row.get("details") or []:
                        name = detail.get("name")
                        if name:
                            result[name] = result.get(name, 0) + (detail.get("total") or 0)
        except Exception:
            log.warning("Unexpected shape for nested count table - skipping", exc_info=True)
            return {}
        return result

    async def _fetch_aura_uptime(self, session, headers, report_code: str, fight_ids: list, query: str) -> dict:
        """Best-effort {ability_name: total_uptime_ms} from an unfiltered
        Buffs/Debuffs table (see REPORT_DEBUFFS_QUERY/REPORT_BUFFS_QUERY) -
        every aura on that side (enemy/friendly), not just the tracked ones;
        matching against config.TRACKED_DEBUFFS/TRACKED_BUFFS happens in the
        caller (get_report_aura_uptime). Confirmed live: each
        aura's totalUptime here is already aggregated across every
        caster/target for that ability within the given fights - exactly
        the raid-wide number needed, no abilityID filter required for this
        part (only the per-player breakdown below still needs one)."""
        auras = await self._fetch_table_entries(session, headers, report_code, fight_ids, query, key="auras")
        result = {}
        try:
            for aura in auras:
                name = aura.get("name")
                uptime_ms = aura.get("totalUptime")
                if name and uptime_ms is not None:
                    result[name] = result.get(name, 0) + uptime_ms
        except Exception:
            log.warning("Unexpected shape for aura uptime table - skipping", exc_info=True)
            return {}
        return result

    async def _fetch_aura_uptime_by_player(self, session, headers, report_code: str, fight_ids: list, query: str) -> dict:
        """Best-effort {ability_name: {character_name: uptime_ms}} from a
        Buffs/Debuffs table queried "by source"/"by target" (see
        REPORT_DEBUFFS_BY_SOURCE_QUERY/REPORT_BUFFS_BY_TARGET_QUERY).
        UNVERIFIED, unlike the unfiltered fetch above: confirmed live that
        an unfiltered aura table's list sits under "auras" (not "entries"),
        with each row keyed by ability name - once a viewBy is added, this
        assumes the list regroups to one row per PLAYER instead, each
        carrying a nested per-ability breakdown (mirroring the "abilities"
        breakdown Casts entries confirmed use - see REPORT_CASTS_QUERY), but
        that specific combination was not independently confirmed against a
        live report. Returns {} on any unexpected shape rather than
        raising, same as every other best-effort parse here - a wrong guess
        here just means the "top player" callout stays empty, it can't
        affect the (confirmed-correct) uptime percentages above."""
        auras = await self._fetch_table_entries(session, headers, report_code, fight_ids, query, key="auras")
        result = {}
        try:
            for entry in auras:
                player_name = entry.get("name")
                if not player_name:
                    continue
                for ability in entry.get("abilities") or []:
                    ability_name = ability.get("name")
                    uptime_ms = ability.get("totalUptime")
                    if ability_name and uptime_ms is not None:
                        bucket = result.setdefault(ability_name, {})
                        bucket[player_name] = bucket.get(player_name, 0) + uptime_ms
        except Exception:
            log.warning("Unexpected shape for per-player aura uptime table - skipping", exc_info=True)
            return {}
        return result

    async def _fetch_buff_usage_by_player(self, session, headers, report_code: str, fight_ids: list, ability_id: int) -> dict:
        """Best-effort {character_name: use_count} for ONE specific buff,
        filtered by its exact spell ID - the "Top Potion Users" leaderboard's
        data source (config.TRACKED_POTION_BUFF_SPELL_IDS), since a potion's
        own use-cast never appears in the Casts table by name (confirmed
        live against a real 38-entry Casts table - see _fetch_casts_table),
        only the temporary buff it grants does.

        Confirmed live that filtering a Buffs/Debuffs table by
        abilityID regroups its "auras" list from "one row per ability" to
        "one row per unit the aura appeared on" - verified for
        Debuffs+Enemies+abilityID (Sunder Armor), where that unit was each
        boss/NPC it landed on. For Buffs+Friendlies+abilityID, that unit is
        the player wearing the buff instead, so each row's totalUses is
        exactly "how many times this player had this buff" - one per potion
        drunk, since the buff doesn't stack (a re-drink just refreshes it).
        """
        query = f"""
        query ReportBuffUsersForAbility($code: String!, $fightIDs: [Int]!) {{
          reportData {{
            report(code: $code) {{
              table(fightIDs: $fightIDs, dataType: Buffs, hostilityType: Friendlies, abilityID: {ability_id})
            }}
          }}
        }}
        """
        auras = await self._fetch_table_entries(session, headers, report_code, fight_ids, query, key="auras")
        result = {}
        try:
            for aura in auras:
                name = aura.get("name")
                uses = aura.get("totalUses")
                if name and uses is not None:
                    result[name] = result.get(name, 0) + uses
        except Exception:
            log.warning("Unexpected shape for buff-usage-by-player table - skipping", exc_info=True)
            return {}
        return result

    async def get_report_summary(self, report_code: str) -> dict:
        """
        THE single per-report fetch point. `report_code` may be a part_ref
        ("CODE:ZONE"): then only that raid's fights of the log count (every
        table, the kills and the parses), cached under the part_ref. Everything any feature needs from
        a WCL report - fight list (incl. wipes/trash, not just kills),
        parse rankings, deaths, damage done, the attendance kill-count
        tally - is fetched here ONCE per
        report code and cached together, so e.g. /checkattendance and a raid
        summary generated from the same log never pay for the same WCL
        requests twice. Cached in the same self._report_cache as before (see
        __init__'s note on it) - an incomplete/outdated cache entry (missing
        any key in _SUMMARY_KEYS, e.g. from before this method existed, or
        from before a field was added to it) is treated as a cache miss and
        transparently re-fetched.

        Who was in each kill comes from the fights' own player lists, so
        the cost doesn't grow with the number of pulls. The raid's roles are
        a separate, lazily-fetched request (get_report_role_composition).

        Returns:
          {
            "zone": {"id", "name"} or None,
            "start_time": ms epoch or None, "end_time": ms epoch or None,
            "fights": [{"id","name","encounter_id","kill","difficulty",
                        "start_time","end_time","boss_percentage","fight_percentage"}, ...],
            "kill_counts": {name: kill_fight_count},        # attendance - verified shape
            "parses": [{"name","class","spec","rank_percent","fight_id","boss_name","role"}, ...],  # best-effort
            "deaths": {name: death_count},                   # best-effort
            "damage_done": {name: total_damage},              # best-effort
            "healing_done": {name: total_healing},            # best-effort
            "overheal_pct": {name: overheal_percent},         # best-effort, unverified field name
            "overheal_raw": {name: overheal_amount},          # best-effort - same source as overheal_pct
            "activity": {name: activity_pct},                 # best-effort
            "potion_casts": {name: use_count},                # best-effort - config.TRACKED_POTION_BUFF_SPELL_IDS combined
            "interrupts": {name: interrupt_count},            # best-effort
            "dispels": {name: dispel_count},                  # best-effort
          }
        """
        ref = report_code
        report_code, zone_id = split_ref(ref)
        cached = self._report_cache.get(ref)
        if cached is not None and _SUMMARY_KEYS.issubset(cached.keys()):
            log.debug("Report %s: cache hit, skipping WCL fetch", report_code)
            return cached
        log.debug("Report %s: cache miss (or stale entry) - fetching from WCL", report_code)

        token = await self._get_token()
        headers = {"Authorization": f"Bearer {token}"}

        async with aiohttp.ClientSession(trust_env=True) as session:
            payload = await self._post_graphql(
                session, headers, REPORT_FIGHTS_AND_RANKINGS_QUERY, {"code": report_code}
            )

            if "errors" in payload:
                raise RuntimeError(f"WarcraftLogs API error: {payload['errors']}")

            report = payload.get("data", {}).get("reportData", {}).get("report")
            if not report:
                empty = {
                    "zone": None, "start_time": None, "end_time": None, "fights": [],
                    "kill_counts": {}, "parses": [], "deaths": {},
                    "damage_done": {}, "healing_done": {}, "overheal_pct": {}, "overheal_raw": {}, "activity": {},
                    "potion_casts": {}, "interrupts": {}, "dispels": {},
                }
                self._report_cache.set(ref, **empty)
                return empty

            # Off-tier content (old raids farmed in the same log - see
            # config.EXCLUDED_ENCOUNTER_IDS's docstring) is dropped here,
            # at the very first point the raw WCL fight list is touched -
            # every fight-derived thing downstream (timing spans, kill
            # counts, damage/healing/deaths, role composition) is built
            # from this filtered list, so nothing needs its own separate
            # exclusion logic.
            fights = [
                {
                    "id": f["id"],
                    "name": f.get("name"),
                    "encounter_id": f.get("encounterID"),
                    "kill": f.get("kill"),
                    "difficulty": f.get("difficulty"),
                    "start_time": f.get("startTime"),
                    "end_time": f.get("endTime"),
                    "boss_percentage": f.get("bossPercentage"),
                    "fight_percentage": f.get("fightPercentage"),
                }
                for f in (report.get("fights") or [])
                if f.get("encounterID") not in config.EXCLUDED_ENCOUNTER_IDS
                and not (f.get("encounterID") is None and (f.get("name") or "") in config.EXCLUDED_TRASH_FIGHT_NAMES)
            ]
            if zone_id is not None:
                # One raid of a log that covers several (part_ref): only its
                # fights, so every table below is about that raid alone.
                import raids  # here: raids imports this module
                zone_of = raids.fight_zones(
                    [{"id": f.get("id"), "encounter_id": f.get("encounterID"),
                      "map_id": (f.get("gameZone") or {}).get("id")} for f in report.get("fights") or []],
                    (report.get("zone") or {}).get("id"))
                fights = [f for f in fights if zone_of.get(f["id"]) == zone_id]
            all_fight_ids = [f["id"] for f in fights]
            kill_fight_ids = {f["id"] for f in fights if f["kill"]}

            # Who was in each kill: the fights' own player lists (no extra
            # requests; this used to be one playerDetails request per kill).
            names_by_actor = {a["id"]: a["name"] for a in
                              ((report.get("masterData") or {}).get("actors") or []) if a.get("name")}
            kill_counts = {}
            for f in report.get("fights") or []:
                if f.get("id") in kill_fight_ids:
                    for actor_id in set(f.get("friendlyPlayers") or []):
                        name = names_by_actor.get(actor_id)
                        if name:
                            kill_counts[name] = kill_counts.get(name, 0) + 1
            parses = [p for p in self._parse_rankings(report.get("rankings"))
                      if zone_id is None or p.get("fight_id") in set(all_fight_ids)]
            deaths = await self._fetch_deaths(session, headers, report_code, all_fight_ids)
            damage_done = await self._fetch_damage_done(session, headers, report_code, all_fight_ids)
            healing_done, overheal_pct, overheal_raw = await self._fetch_healing_done(
                session, headers, report_code, all_fight_ids
            )

            # activeTime is a % of the raid's total selected-fight duration
            # (bosses + trash, same fight set as damage/healing/deaths above).
            all_duration_ms = sum(
                (f["end_time"] or 0) - (f["start_time"] or 0) for f in fights
                if f["start_time"] is not None and f["end_time"] is not None
            )
            casts_entries = await self._fetch_casts_table(session, headers, report_code, all_fight_ids)
            activity = self._extract_activity(casts_entries, all_duration_ms)

            potion_casts = {}
            for ability_id in config.TRACKED_POTION_BUFF_SPELL_IDS.values():
                per_ability = await self._fetch_buff_usage_by_player(session, headers, report_code, all_fight_ids, ability_id)
                for name, count in per_ability.items():
                    potion_casts[name] = potion_casts.get(name, 0) + count

            interrupts = await self._fetch_nested_count_table(session, headers, report_code, all_fight_ids, REPORT_INTERRUPTS_QUERY)
            dispels = await self._fetch_nested_count_table(session, headers, report_code, all_fight_ids, REPORT_DISPELS_QUERY)

            zone = report.get("zone")
            summary = {
                "zone": {"id": zone.get("id"), "name": zone.get("name")} if zone else None,
                "start_time": report.get("startTime"),
                "end_time": report.get("endTime"),
                "fights": fights,
                "kill_counts": kill_counts,
                "parses": parses,
                "deaths": deaths,
                "damage_done": damage_done,
                "healing_done": healing_done,
                "overheal_pct": overheal_pct,
                "overheal_raw": overheal_raw,
                "activity": activity,
                "potion_casts": potion_casts,
                "interrupts": interrupts,
                "dispels": dispels,
            }

        # A report whose own endTime is still 0 is a LIVE log - the raid
        # hasn't been stopped on WarcraftLogs yet, so boss kills/loot from
        # the tail end of the night (or the whole night, if fetched right as
        # logging started) are simply not in the data yet. Deliberately NOT
        # cached in that case (unlike every other outcome here) - caching it
        # would permanently freeze this incomplete snapshot, since
        # get_report_summary() always serves from cache first with no TTL;
        # every future call (including a retry made after the raid actually
        # ended) would keep returning the same stale "no bosses killed"
        # picture forever, with no built-in way to notice or recover short
        # of a moderator manually deleting the cache file. See
        # cogs/raid_logs.py's module docstring for the same report.endTime
        # == 0 "still live" signal, already relied on there.
        if not summary["end_time"]:
            log.warning(
                "Report %s still live (endTime=0) - returning this snapshot without caching it", report_code
            )
            return summary

        self._report_cache.set(ref, **summary)
        return summary

    async def get_report_zone(self, report_code: str):
        """{"id", "name"} of the report's raid, or None. From the summary cache
        when the report was read before; otherwise one cheap request."""
        cached = self._report_cache.get(report_code)
        if cached is not None and "zone" in cached:
            return cached["zone"]
        data = await self._query(REPORT_ZONE_QUERY, {"code": report_code})
        zone = (((data.get("reportData") or {}).get("report")) or {}).get("zone")
        return {"id": zone.get("id"), "name": zone.get("name")} if zone else None

    async def get_report_info(self, report_code: str) -> Optional[dict]:
        """A report's {"title", "owner", "zone_id", "zone_name", "start_ms",
        "end_ms"} (any can be None; end_ms is 0 or None while it's live),
        or None when WarcraftLogs has no such report. One cheap request,
        never cached: it's read to see how far a live report has got."""
        data = await self._query(REPORT_INFO_QUERY, {"code": report_code})
        report = (data.get("reportData") or {}).get("report")
        if not report:
            return None
        zone = report.get("zone") or {}
        return {"title": report.get("title"), "owner": (report.get("owner") or {}).get("name"),
                "zone_id": zone.get("id"), "zone_name": zone.get("name"),
                "start_ms": report.get("startTime"), "end_ms": report.get("endTime")}

    async def get_report_fights(self, report_code: str) -> Optional[dict]:
        """get_report_info() plus "fights": [{"id", "encounter_id" (0 for
        trash), "kill", "start_ms", "end_ms" (epoch ms), "map_id" (in-game
        map, or None), "players": [names]}], excluded encounters and trash
        (EXCLUDED_ENCOUNTER_IDS) left out. None when WarcraftLogs has no
        such report. Never cached: it's read to follow a live log."""
        data = await self._query(REPORT_FIGHTS_QUERY, {"code": report_code})
        report = (data.get("reportData") or {}).get("report")
        if not report:
            return None
        zone = report.get("zone") or {}
        start = report.get("startTime") or 0
        names = {a["id"]: a["name"] for a in ((report.get("masterData") or {}).get("actors") or [])
                 if a.get("name")}
        excluded = set(config.EXCLUDED_ENCOUNTER_IDS or [])
        fights = []
        for f in report.get("fights") or []:
            encounter = f.get("encounterID") or 0
            if encounter and encounter in excluded:
                continue
            fights.append({
                "id": f.get("id"), "encounter_id": encounter, "kill": bool(f.get("kill")),
                "start_ms": start + (f.get("startTime") or 0), "end_ms": start + (f.get("endTime") or 0),
                "map_id": (f.get("gameZone") or {}).get("id"),
                "players": sorted({names[i] for i in f.get("friendlyPlayers") or [] if i in names}),
            })
        return {"title": report.get("title"), "owner": (report.get("owner") or {}).get("name"),
                "zone_id": zone.get("id"), "zone_name": zone.get("name"),
                "start_ms": report.get("startTime"), "end_ms": report.get("endTime"), "fights": fights}

    def summary_is_older_than(self, report_code: str, end_ms: Optional[int]) -> bool:
        """True when the cached summary of a report was read before the
        report reached `end_ms` (a live log read mid-raid), so it should be
        read again."""
        keys = [report_code] + [k for k, _ in self._report_cache.items() if str(k).startswith(report_code + ":")]
        for key in keys:
            cached = self._report_cache.get(key)
            if cached and end_ms and (cached.get("end_time") or 0) < end_ms:
                return True
        return False

    async def get_report_role_composition(self, report_code: str) -> dict:
        """
        The raid's composition across the report's fights (trash and wipes
        included; excluded encounters left out), from ONE playerDetails
        request: WarcraftLogs puts each character in one role bucket for the
        whole selection, from the specs they played (it also lists the
        specs with a count per fight). This used to be one request per wipe
        fight (a point each, 20-80 a night); WarcraftLogs' per-report role
        is close enough for a roster line and class icons. Cached onto the
        report's cache entry.

        Returns {"tanks": [name,...], "healers": [...], "dps": [...],
        "classes": {name: class_name}}, or None if the report has no
        fights. "classes" covers every character in the report - used
        elsewhere in a raid summary to prefix names with a class icon.
        """
        ref = report_code
        report_code, _ = split_ref(ref)
        summary = await self.get_report_summary(ref)
        if not summary.get("fights"):
            return None

        cached_entry = self._report_cache.get(ref) or {}
        cached_composition = cached_entry.get("role_composition")
        if cached_composition is not None and "classes" in cached_composition:
            return cached_composition

        token = await self._get_token()
        headers = {"Authorization": f"Bearer {token}"}
        async with aiohttp.ClientSession(trust_env=True) as session:
            payload = await self._post_graphql(
                session, headers, REPORT_PLAYER_DETAILS_QUERY,
                {"code": report_code, "fightIDs": [f["id"] for f in summary["fights"]]})
        if "errors" in payload:
            raise RuntimeError(f"WarcraftLogs API error: {payload['errors']}")
        details = ((((payload.get("data") or {}).get("reportData") or {}).get("report") or {})
                   .get("playerDetails") or {})
        inner = details.get("data") if isinstance(details.get("data"), dict) else {}
        buckets = inner.get("playerDetails") if isinstance(inner.get("playerDetails"), dict) else {}

        roles = {"tank": [], "healer": [], "dps": []}
        classes = {}
        for role_key, players in buckets.items():
            for player in players if isinstance(players, list) else []:
                name = player.get("name")
                # Pets and summons have no real class (config.CLASS_EMOJI_NAMES lists the real ones).
                if not name or player.get("type") not in config.CLASS_EMOJI_NAMES or name in classes:
                    continue
                classes[name] = player["type"]
                roles[_normalize_role(role_key)].append(name)

        composition = {"tanks": roles["tank"], "healers": roles["healer"], "dps": roles["dps"], "classes": classes}
        if summary.get("end_time"):  # a live report changes; see get_report_summary
            cached_entry["role_composition"] = composition
            self._report_cache.set(ref, **cached_entry)
        return composition

    async def get_report_aura_uptime(self, report_code: str, boss_fight_ids: list) -> dict:
        """
        Best-effort raid-wide uptime for config.TRACKED_DEBUFFS (kept on the
        boss) and config.TRACKED_BUFFS (kept on a player), matched by
        ability NAME - see that config comment for why name, not spell ID.
        For each tracked ability, returns BOTH an "all fights" uptime %
        (bosses + trash, the report's whole fight list) and a "boss fights
        only" uptime % (just boss_fight_ids, supplied by the caller since
        only it knows which tier/bosses are in play for this report), plus
        whichever raider contributed the most of the BOSS-FIGHT uptime (the
        applying player for a debuff on the boss, the wearer for a buff on
        a player) - trash uptime is too inconsistent raid-to-raid to be a
        meaningful "who kept this up" callout.

        Like get_report_role_composition, this needs caller-supplied context
        (boss_fight_ids) get_report_summary() doesn't have, so it's its own
        lazily-cached call rather than folded into that always-cheap fetch -
        cached on the same per-report entry, invalidated if a later call
        passes a different boss_fight_ids (e.g. a report re-summarized under
        a different tier pick).

        This whole feature's WCL table shape - especially the "by source"/
        "by target" per-player breakdown - could not be verified against a
        live report from this sandbox (see REPORT_DEBUFFS_BY_SOURCE_QUERY's
        docstring). A shape surprise just means that ability's percentages
        and/or top-player come back None, never a crash - if numbers look
        wrong/empty once tested against a real report, this is the first
        place to check.

        Returns {ability_name: {"all_pct": float|None, "boss_pct": float|None,
                                  "top_player": str|None, "top_player_pct": float|None}}
        """
        ref = report_code
        report_code, _ = split_ref(ref)
        summary = await self.get_report_summary(ref)
        if not summary.get("fights"):
            return {}

        cache_key_ids = sorted(boss_fight_ids)
        cached_entry = self._report_cache.get(ref) or {}
        cached = cached_entry.get("aura_uptime")
        if cached is not None and cached.get("boss_fight_ids") == cache_key_ids:
            return cached["data"]

        fights = summary["fights"]
        all_fight_ids = [f["id"] for f in fights]

        def _duration_ms(ids: set) -> int:
            return sum(
                (f["end_time"] or 0) - (f["start_time"] or 0) for f in fights
                if f["id"] in ids and f["start_time"] is not None and f["end_time"] is not None
            )

        all_duration_ms = _duration_ms(set(all_fight_ids))
        boss_duration_ms = _duration_ms(set(boss_fight_ids))

        def _pct(uptime_ms, duration_ms):
            if not duration_ms:
                return None
            return min(100.0, uptime_ms / duration_ms * 100)

        token = await self._get_token()
        headers = {"Authorization": f"Bearer {token}"}
        async with aiohttp.ClientSession(trust_env=True) as session:
            debuffs_all = await self._fetch_aura_uptime(session, headers, report_code, all_fight_ids, REPORT_DEBUFFS_QUERY)
            debuffs_boss = await self._fetch_aura_uptime(session, headers, report_code, boss_fight_ids, REPORT_DEBUFFS_QUERY)
            debuffs_by_source = await self._fetch_aura_uptime_by_player(
                session, headers, report_code, boss_fight_ids, REPORT_DEBUFFS_BY_SOURCE_QUERY
            )
            buffs_all = await self._fetch_aura_uptime(session, headers, report_code, all_fight_ids, REPORT_BUFFS_QUERY)
            buffs_boss = await self._fetch_aura_uptime(session, headers, report_code, boss_fight_ids, REPORT_BUFFS_QUERY)
            buffs_by_target = await self._fetch_aura_uptime_by_player(
                session, headers, report_code, boss_fight_ids, REPORT_BUFFS_BY_TARGET_QUERY
            )

        result = {}
        for name, all_uptime, boss_uptime, by_player in (
            *((name, debuffs_all, debuffs_boss, debuffs_by_source) for name in config.TRACKED_DEBUFFS),
            *((name, buffs_all, buffs_boss, buffs_by_target) for name in config.TRACKED_BUFFS),
        ):
            entry = {
                "all_pct": _pct(all_uptime[name], all_duration_ms) if name in all_uptime else None,
                "boss_pct": _pct(boss_uptime[name], boss_duration_ms) if name in boss_uptime else None,
                "top_player": None, "top_player_pct": None,
            }
            per_player = by_player.get(name)
            if per_player:
                top_name, top_uptime_ms = max(per_player.items(), key=lambda kv: kv[1])
                entry["top_player"] = top_name
                entry["top_player_pct"] = _pct(top_uptime_ms, boss_duration_ms)
            result[name] = entry

        cached_entry["aura_uptime"] = {"boss_fight_ids": cache_key_ids, "data": result}
        self._report_cache.set(ref, **cached_entry)
        return result

    async def get_report_boss_only_totals(self, report_code: str, boss_fight_ids: list) -> dict:
        """
        Best-effort {"damage_done": {name: total}, "healing_done": {name:
        total}, "overheal_raw": {name: overheal_amount}} scoped to ONLY
        this tier's boss fights (not trash) - a bosses-only counterpart to
        get_report_summary()'s always-all-fights damage_done/healing_done,
        added ahead of a planned end-of-tier retrospective post that wants
        both a bosses+trash AND a bosses-only damage/healing leaderboard
        summed across a whole tier's raids. overheal_raw (not a %) is kept
        specifically so a caller aggregating across MANY reports can sum
        raw overheal and raw effective healing separately and divide once
        at the end - see _fetch_healing_done's docstring for why summing
        per-report percentages would be wrong.

        Needs caller-supplied boss_fight_ids (like get_report_aura_uptime),
        so it's its own lazily-cached call rather than folded into the
        always-cheap get_report_summary fetch - cached on the same per-
        report entry, invalidated if a later call passes a different
        boss_fight_ids (e.g. a report re-summarized under a different tier
        pick).
        """
        ref = report_code
        report_code, _ = split_ref(ref)
        summary = await self.get_report_summary(ref)
        if not summary.get("fights"):
            return {}

        cache_key_ids = sorted(boss_fight_ids)
        cached_entry = self._report_cache.get(ref) or {}
        cached = cached_entry.get("boss_only_totals")
        if cached is not None and cached.get("boss_fight_ids") == cache_key_ids:
            return cached["data"]

        token = await self._get_token()
        headers = {"Authorization": f"Bearer {token}"}
        async with aiohttp.ClientSession(trust_env=True) as session:
            damage_done = await self._fetch_damage_done(session, headers, report_code, boss_fight_ids)
            healing_done, _overheal_pct, overheal_raw = await self._fetch_healing_done(
                session, headers, report_code, boss_fight_ids
            )

        data = {"damage_done": damage_done, "healing_done": healing_done, "overheal_raw": overheal_raw}
        cached_entry["boss_only_totals"] = {"boss_fight_ids": cache_key_ids, "data": data}
        self._report_cache.set(ref, **cached_entry)
        return data

    async def get_report_kill_counts(self, report_code: str) -> dict:
        """
        Returns {character_name: kill_count} - how many distinct boss-kill
        fights each character appeared in, for this report. Thin wrapper
        around get_report_summary() (kept as its own method since
        attendance.py already calls this name directly) - see that method
        for the actual (cached) fetching.
        """
        summary = await self.get_report_summary(report_code)
        return summary.get("kill_counts", {})

    async def get_guild_zone_rankings(self, guild_id: int, zone_id: int, size=None):
        """A guild's ranks in one raid: {"progress": {world, region, server},
        "speed": {...}} (a part is None until WarcraftLogs ranks the guild),
        or None when the guild isn't found. Never raises: the raid summary
        shows it only when it's there."""
        try:
            data = await self._query(GUILD_ZONE_RANKINGS_QUERY,
                                     {"id": int(guild_id), "zoneId": int(zone_id), "size": size})
        except Exception:
            log.warning("Couldn't read the guild's WarcraftLogs ranks for zone %s", zone_id, exc_info=True)
            return None
        guild = (data.get("guildData") or {}).get("guild")
        if not guild:
            return None
        ranking = guild.get("zoneRanking") or {}

        def ranks(part):
            if not isinstance(part, dict):
                return None
            found = {key: ((part.get(f"{key}Rank") or {}).get("number")) for key in ("world", "region", "server")}
            return found if any(found.values()) else None

        return {"guild_name": guild.get("name"), "progress": ranks(ranking.get("progress")),
                "speed": ranks(ranking.get("speed"))}

    async def get_report_attendance(self, report_code: str, min_kills: int = 1) -> set:
        """
        Returns the set of character names present in at least `min_kills`
        distinct boss-kill fights in this report - used for attendance
        tracking. Thin wrapper around get_report_kill_counts(), which does
        the actual (and cached) WCL fetching.
        """
        kill_counts = await self.get_report_kill_counts(report_code)
        return {name for name, count in kill_counts.items() if count >= min_kills}

    async def get_rate_limit_status(self):
        """
        Best-effort {"limit_per_hour", "points_spent", "points_reset_in"}
        (the last in seconds) from WCL's own live rate-limit counter - used
        by cogs/raid_summary.py's one-time bulk-import command to pace
        itself against the ACTUAL remaining budget instead of a guessed
        fixed delay, since WCL's v2 API is points-based (cost varies by
        query complexity, not a flat per-request count) - a fixed delay
        would either be overly conservative on a generous plan or still
        run out on a smaller one. Returns None on any failure - the caller
        treats that as "couldn't check, proceed cautiously" rather than
        blocking entirely on a lookup failure.
        """
        try:
            token = await self._get_token()
            headers = {"Authorization": f"Bearer {token}"}
            async with aiohttp.ClientSession(trust_env=True) as session:
                payload = await self._post_graphql(session, headers, RATE_LIMIT_QUERY)
        except Exception:
            log.warning("Failed to fetch WCL rate limit status", exc_info=True)
            return None

        if "errors" in payload:
            log.warning("WCL error fetching rate limit status: %s", payload["errors"])
            return None

        data = payload.get("data", {}).get("rateLimitData") or {}
        if "limitPerHour" not in data:
            return None
        return {
            "limit_per_hour": data.get("limitPerHour"),
            "points_spent": data.get("pointsSpentThisHour"),
            "points_reset_in": data.get("pointsResetIn"),
        }