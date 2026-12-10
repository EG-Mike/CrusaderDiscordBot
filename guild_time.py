"""
The guild's time zone (GUILD_TIMEZONE): raid dates, the daily raid-log
cutoff and the times the bot writes in Discord messages are in it.
"""

import logging
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import config

log = logging.getLogger("wow-apply-bot.guild_time")

DEFAULT_TIMEZONE = "Europe/Amsterdam"


def is_valid(name: str) -> bool:
    try:
        ZoneInfo((name or "").strip())
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def zone() -> ZoneInfo:
    """GUILD_TIMEZONE, or Europe/Amsterdam when it isn't a known zone (the
    settings page refuses unknown names; this covers a hand-edited value)."""
    name = (getattr(config, "GUILD_TIMEZONE", "") or DEFAULT_TIMEZONE).strip()
    if is_valid(name):
        return ZoneInfo(name)
    log.warning("Unknown time zone %r in the settings; using %s", name, DEFAULT_TIMEZONE)
    return ZoneInfo(DEFAULT_TIMEZONE)


def local(moment: Optional[datetime] = None) -> datetime:
    """`moment` (now when None) in the guild's time zone."""
    return (moment or datetime.now(timezone.utc)).astimezone(zone())
