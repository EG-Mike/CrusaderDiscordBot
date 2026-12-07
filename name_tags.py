"""
Regular name tag: members with the Regular role (REGULAR_ROLE_ID) carry a
tag in front of their server nickname, e.g. "<R> Moffel" (NAME_TAG_PREFIX).

  - Whenever the bot renames someone (approving an application), the tag
    is included if they have the role (`nickname_for`).
  - cogs/name_tags.py adds the tag when someone gets the role and removes
    it when they lose it (NAME_TAG_AUTO_ADD / NAME_TAG_AUTO_REMOVE).
  - The dashboard's Name tags page (webapi/name_tags_api.py) lists the
    members whose name doesn't match their role (`scan`) and renames the
    ones a moderator picks (`rename`): for everyone who had the role
    before the bot kept tags up to date, and for tags added by hand.

A name "has the tag" when it starts with it, ignoring case and spacing
("<R> Moffel", "<r>Moffel"). The tagged name is the tag, a space and the
name, cut to Discord's 32 characters by shortening the name.
"""

import logging
from typing import List, Optional

import discord

import config

log = logging.getLogger("wow-apply-bot.name_tags")

MAX_NICK = 32  # Discord's limit for a server nickname


def tag() -> str:
    return (config.NAME_TAG_PREFIX or "").strip()[:MAX_NICK - 2]


def role_id() -> int:
    try:
        return int(config.REGULAR_ROLE_ID or 0)
    except (TypeError, ValueError):
        return 0


def problem() -> Optional[str]:
    """Why tags aren't kept up to date right now, for the dashboard; None when they are."""
    if not config.FEATURE_NAME_TAGS_ENABLED:
        return "Name tags are switched off (Settings, Features)."
    if not tag():
        return "No tag is set (Settings, Name tags)."
    if not role_id():
        return "No Regular role is set (Settings, Attendance)."
    return None


def active() -> bool:
    return problem() is None


# --- names --------------------------------------------------------------------------

def has_tag(name: Optional[str], prefix: str) -> bool:
    return bool(prefix) and (name or "").strip().lower().startswith(prefix.lower())


def strip_tag(name: Optional[str], prefix: str) -> str:
    name = (name or "").strip()
    return name[len(prefix):].strip() if has_tag(name, prefix) else name


def add_tag(name: Optional[str], prefix: str) -> str:
    """'Moffel' -> '<R> Moffel', shortening the name to fit 32 characters."""
    base = strip_tag(name, prefix)
    if not base:
        return prefix[:MAX_NICK]
    return f"{prefix} {base[:MAX_NICK - len(prefix) - 1].rstrip()}"


# --- members ------------------------------------------------------------------------

def has_role(member) -> bool:
    rid = role_id()
    return bool(rid) and any(role.id == rid for role in getattr(member, "roles", []))


def nickname_for(member, name: str) -> str:
    """The nickname the bot gives `member` when it renames them to `name`:
    tagged if they have the Regular role (and tags are on)."""
    if member is not None and active() and has_role(member):
        return add_tag(name, tag())
    return (name or "")[:MAX_NICK]


def target_nick(member, add: bool) -> Optional[str]:
    """The member's nickname with the tag added or removed. None means no
    nickname, so Discord shows their own name again."""
    prefix = tag()
    if add:
        return add_tag(member.display_name, prefix)
    rest = strip_tag(member.display_name, prefix)
    if not rest or rest == (getattr(member, "global_name", None) or member.name):
        return None
    return rest


def rename_problem(member) -> Optional[str]:
    """Why the bot can't change this member's nickname, in words for a moderator; None if it can."""
    guild = member.guild
    me = guild.me
    if member.id == guild.owner_id:
        return "Discord doesn't let bots rename the server owner: change it yourself."
    if not me.guild_permissions.manage_nicknames:
        return "The bot needs the Manage Nicknames permission."
    if member.top_role >= me.top_role:
        return (f"Their highest role (@{member.top_role.name}) is above the bot's: move the bot's role higher "
                "in Server Settings, Roles.")
    return None


def _entry(member, add: bool) -> dict:
    new_nick = target_nick(member, add)
    shown = new_nick if new_nick is not None else (getattr(member, "global_name", None) or member.name)
    return {
        "id": str(member.id),
        "name": member.display_name,
        "username": member.name,
        "avatar_url": member.display_avatar.url,
        "new_name": shown,
        "shortened": add and len(strip_tag(member.display_name, tag())) > MAX_NICK - len(tag()) - 1,
        "problem": rename_problem(member),
    }


def scan(guild) -> dict:
    """Members whose name doesn't match their role:
      missing  have the Regular role but not the tag
      stale    have the tag but not the role
    and how many Regulars already have it."""
    prefix, missing, stale, tagged = tag(), [], [], 0
    for member in getattr(guild, "members", []) if guild is not None else []:
        if member.bot:
            continue
        regular, tagged_now = has_role(member), has_tag(member.display_name, prefix)
        if regular and not tagged_now:
            missing.append(_entry(member, add=True))
        elif tagged_now and not regular:
            stale.append(_entry(member, add=False))
        elif regular:
            tagged += 1
    by_name = lambda e: e["name"].lower()  # noqa: E731
    return {"missing": sorted(missing, key=by_name), "stale": sorted(stale, key=by_name), "tagged": tagged}


def needs(member, add: bool) -> bool:
    """Whether adding (or removing) the tag still applies to this member."""
    tagged = has_tag(member.display_name, tag())
    return (not tagged and has_role(member)) if add else (tagged and not has_role(member))


async def rename(member, add: bool, reason: str) -> Optional[str]:
    """Adds or removes the member's tag. Returns why it failed, or None."""
    why = rename_problem(member)
    if why:
        return why
    new_nick = target_nick(member, add)
    if new_nick == member.nick:
        return None
    try:
        await member.edit(nick=new_nick, reason=reason)
    except discord.Forbidden:
        return "Discord refused: the bot isn't allowed to rename this member."
    except discord.HTTPException as exc:
        log.warning("Couldn't change the nickname of %s: %s", member, exc)
        return f"Discord refused: {exc.text or exc.status}"
    return None


async def rename_many(guild, ids: List[int], add: bool, reason: str) -> dict:
    """Renames the given members (skipping those it no longer applies to).
    Returns {"renamed": [names], "skipped": [names], "failed": [{"id", "name", "problem"}]}."""
    renamed, skipped, failed = [], [], []
    for member_id in ids:
        member = guild.get_member(member_id)
        if member is None:
            failed.append({"id": str(member_id), "name": None, "problem": "Not in the server any more."})
            continue
        if not needs(member, add):
            skipped.append(member.display_name)
            continue
        before = member.display_name
        why = await rename(member, add, reason)
        if why:
            failed.append({"id": str(member.id), "name": before, "problem": why})
        else:
            renamed.append(before)
    return {"renamed": renamed, "skipped": skipped, "failed": failed}
