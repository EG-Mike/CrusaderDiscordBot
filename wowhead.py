"""
Wowhead's tooltip service, as a fallback for item and spell names and
icons that Blizzard's API doesn't have.

Blizzard comes first everywhere (blizzard_client.py, emoji_library.py), but
its game data lags behind the game: new raid loot on WoW Forever answers
404 under `item/{id}` while `media/item/{id}` already has the icon. Raid
summaries then still need a name, and Wowhead has it.

  - Tooltip JSON: https://nether.wowhead.com/tooltip/{kind}/{id}?dataEnv=N
    answers {"name", "quality", "icon", ...}, or 404 with {"error": ...}.
  - `dataEnv` picks Wowhead's game version (setting WOWHEAD_DATA_ENV:
    16 = WoW Forever, 5 = TBC Classic, 4 = Classic Era, 1 = the modern
    game). Item and spell IDs differ per game version, so results are
    cached per version.
  - Icons: https://wow.zamimg.com/images/wow/icons/large/{icon}.jpg

Successful lookups are cached permanently (wowhead_item_cache.json, an
item's name never changes); failures are not, so they're retried. Nothing
in WowheadClient raises: a failed item lookup gives "Item #<id>" with no
icon, a failed spell lookup no icon. Links shown to people come from the
ITEM_LINK_URL / SPELL_LINK_URL settings (gear.item_url), not from here.
"""

import time
import asyncio
import logging
from typing import Optional

import aiohttp

import config
from storage import ApplicationStore

log = logging.getLogger("wow-apply-bot.wowhead")

TOOLTIP_URL = "https://nether.wowhead.com/tooltip/{kind}/{id}"
ICON_URL = "https://wow.zamimg.com/images/wow/icons/large/{icon}.jpg"
# Wowhead answers some clients without a browser User-Agent with a challenge page.
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0.0.0 Safari/537.36",
}
# Least time between two requests of one client: a raid summary can ask for
# a few dozen items in a row.
PACE_SECONDS = 0.3
TIMEOUT = aiohttp.ClientTimeout(total=10)


def data_env() -> Optional[int]:
    """Wowhead's game version to ask (WOWHEAD_DATA_ENV), or None for its default."""
    value = getattr(config, "WOWHEAD_DATA_ENV", None)
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def icon_url(icon: str) -> str:
    return ICON_URL.format(icon=icon)


async def tooltip(kind: str, game_id: int, session: Optional[aiohttp.ClientSession] = None) -> Optional[dict]:
    """{"name", "icon" (lowercase icon name), "quality" (int or None)} for
    an item or spell, or None when Wowhead doesn't know it in the configured
    game version. Network errors and unexpected answers raise
    (aiohttp.ClientError, asyncio.TimeoutError, ValueError)."""
    params = {}
    env = data_env()
    if env:
        params["dataEnv"] = str(env)
    own = session is None
    http = aiohttp.ClientSession(trust_env=True, timeout=TIMEOUT) if own else session
    try:
        async with http.get(TOOLTIP_URL.format(kind=kind, id=int(game_id)), params=params,
                            headers=BROWSER_HEADERS) as resp:
            if resp.status == 404:
                return None
            resp.raise_for_status()
            data = await resp.json(content_type=None)
    finally:
        if own:
            await http.close()
    if not isinstance(data, dict):
        raise ValueError(f"Unexpected Wowhead answer for {kind} {game_id}")
    name = data.get("name")
    if not name:
        return None
    quality = data.get("quality")
    return {"name": str(name), "icon": (data.get("icon") or "").lower() or None,
            "quality": quality if isinstance(quality, int) and 0 <= quality <= 7 else None}


class WowheadClient:
    """Cached, paced item and spell lookups (see the module docstring)."""

    def __init__(self, cache_path: str = "wowhead_item_cache.json"):
        self._cache = ApplicationStore(path=cache_path)
        self._pace_lock = asyncio.Lock()
        self._last_request_at = 0.0

    async def _pace(self):
        async with self._pace_lock:
            wait = self._last_request_at + PACE_SECONDS - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request_at = time.monotonic()

    @staticmethod
    def _key(kind: str, game_id: int) -> str:
        return f"{data_env() or 'default'}:{kind}:{int(game_id)}"

    async def _lookup(self, kind: str, game_id: int) -> Optional[dict]:
        key = self._key(kind, game_id)
        cached = self._cache.get(key)
        if cached is not None and cached.get("name"):
            return cached
        await self._pace()
        try:
            found = await tooltip(kind, game_id)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            log.warning("Wowhead lookup failed for %s %s", kind, game_id, exc_info=True)
            return None
        if found is None:
            log.info("Wowhead doesn't know %s %s (game version %s)", kind, game_id, data_env())
            return None
        self._cache.set(key, **found)
        return found

    async def get_item(self, item_id: int) -> dict:
        """{"id", "name", "icon_slug", "icon_url", "quality"}; "Item #<id>"
        with no icon when Wowhead doesn't know it."""
        found = await self._lookup("item", item_id)
        if not found:
            return {"id": item_id, "name": f"Item #{item_id}", "icon_slug": None, "icon_url": None, "quality": None}
        icon = found.get("icon")
        return {"id": item_id, "name": found["name"], "icon_slug": icon,
                "icon_url": icon_url(icon) if icon else None, "quality": found.get("quality")}

    async def get_spell(self, spell_id: int) -> dict:
        """{"id", "name", "icon_slug", "icon_url"}; no icon when Wowhead doesn't know it."""
        found = await self._lookup("spell", spell_id)
        if not found:
            return {"id": spell_id, "name": f"Spell #{spell_id}", "icon_slug": None, "icon_url": None}
        icon = found.get("icon")
        return {"id": spell_id, "name": found["name"], "icon_slug": icon,
                "icon_url": icon_url(icon) if icon else None}
