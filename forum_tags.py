"""
The raid-summary forum's tags: which forum tag stands for what.

Every summary gets up to three tags, one per kind of "slot":

  type   Main raid / Alt raid
  clear  Full clear / Progress
  raid   one per raid that counts (raids.all_tiers), keyed by its zone id

A slot's tag is, in this order: the tag picked for it on the dashboard
(Settings, Raid summaries; stored in `meta`), the tag ID of the older
settings (TIER_TAG_IDS by raid name, RAID_TYPE_TAG_IDS), or a tag named
like the slot (the raid's name, CLEAR_STATUS_TAG_NAMES, "Main raid" /
"Alt raid"). A tag that was deleted from the forum no longer matches.

With RAID_SUMMARY_CREATE_TAGS the bot creates the tags that are missing
(`create_missing`): before posting a summary, every hour for the raids
that count, and from the dashboard. Discord allows 20 tags per forum and
20 characters per tag name; a created tag is remembered by its ID, so
renaming it in Discord (or giving it an emoji) keeps it matched. The bot
never deletes or changes tags.
"""

import json
import logging
from typing import Dict, List, Optional

import discord

import config
import db
import raids

log = logging.getLogger("wow-apply-bot.forum_tags")

META_KEY = "raid_summary_forum_tags"
MAX_TAGS = 20       # Discord's limit per forum
MAX_NAME = 20       # Discord's limit per tag name
TYPE_NAMES = {"main": "Main raid", "alt": "Alt raid"}
CLEAR_LABELS = {"full_clear": "Full clear", "progress": "Progress"}


class ForumTagError(Exception):
    """Something a moderator can fix; the message says what."""


# --- the slots ------------------------------------------------------------------

def _clear_name(key: str) -> str:
    names = config.CLEAR_STATUS_TAG_NAMES or {}
    return str(names.get(key) or CLEAR_LABELS[key])


def type_slot(raid_type: str) -> dict:
    return {"id": raid_type, "group": "type", "label": TYPE_NAMES[raid_type], "name": TYPE_NAMES[raid_type]}


def clear_slot(clear_status: str) -> dict:
    return {"id": clear_status, "group": "clear", "label": CLEAR_LABELS[clear_status],
            "name": _clear_name(clear_status)}


def raid_slot(tier: dict) -> dict:
    return {"id": f"raid:{tier['zone_id']}", "group": "raid", "label": tier["name"], "name": tier["name"],
            "raid": tier["name"]}


def slots() -> List[dict]:
    """Every slot, in the order tags are created: the fixed ones, then the
    current raids, then the previous ones."""
    return ([type_slot(k) for k in TYPE_NAMES] + [clear_slot(k) for k in CLEAR_LABELS]
            + [raid_slot(t) for t in raids.all_tiers()])


def slots_for(tier: dict, clear_status: str, raid_type: str) -> List[dict]:
    """The slots of one summary."""
    found = [raid_slot(tier)]
    if clear_status in CLEAR_LABELS:
        found.append(clear_slot(clear_status))
    if raid_type in TYPE_NAMES:
        found.append(type_slot(raid_type))
    return found


def slot_ids() -> List[str]:
    return [s["id"] for s in slots()]


# --- picked tags ------------------------------------------------------------------

def picked() -> Dict[str, int]:
    try:
        value = json.loads(db.get_meta(META_KEY) or "{}")
    except ValueError:
        return {}
    return {str(k): int(v) for k, v in value.items() if str(v).isdigit()} if isinstance(value, dict) else {}


def pick(slot_id: str, tag_id: Optional[int]):
    """Remembers the tag for a slot; None goes back to matching by name."""
    if slot_id not in slot_ids():
        raise ForumTagError("Unknown tag.")
    value = picked()
    if tag_id:
        value[slot_id] = int(tag_id)
    else:
        value.pop(slot_id, None)
    db.set_meta(META_KEY, json.dumps(value))


def _legacy_id(slot: dict) -> Optional[int]:
    """The tag ID of the settings from before tags were picked here."""
    try:
        if slot["group"] == "raid":
            value = (config.TIER_TAG_IDS or {}).get(slot["raid"])
        elif slot["group"] == "type":
            value = (config.RAID_TYPE_TAG_IDS or {}).get(slot["id"])
        else:
            value = None
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def found(available: List[discord.ForumTag], slot: dict):
    """(tag or None, how it was found: "picked", "earlier" (an older
    setting's ID) or "name")."""
    by_id = {t.id: t for t in available}
    for tag_id, how in ((picked().get(slot["id"]), "picked"), (_legacy_id(slot), "earlier")):
        if tag_id and tag_id in by_id:
            return by_id[tag_id], how
    names = {slot["name"].lower(), slot["name"][:MAX_NAME].lower()}
    tag = next((t for t in available if t.name.lower() in names), None)
    return tag, "name" if tag else None


def resolve(available: List[discord.ForumTag], slot: dict) -> Optional[discord.ForumTag]:
    return found(available, slot)[0]


def applied(forum: discord.ForumChannel, wanted: List[dict]):
    """(tags to apply, slots without a tag in the forum)."""
    tags, missing = [], []
    for slot in wanted:
        tag = resolve(list(forum.available_tags), slot)
        if tag is None:
            missing.append(slot)
        elif tag not in tags:
            tags.append(tag)
    return tags, missing


# --- creating ---------------------------------------------------------------------

def can_create(forum: discord.ForumChannel) -> Optional[str]:
    """None when the bot may add tags to the forum, else why not."""
    me = forum.guild.me
    if me is None or not forum.permissions_for(me).manage_channels:
        return (f"The bot needs the Manage Channels permission on #{forum.name} to create forum tags. Give it "
                "that permission on the forum, or create the tags yourself.")
    return None


async def create_missing(forum: discord.ForumChannel, wanted: List[dict]) -> dict:
    """Creates the tags of `wanted` slots that have none in the forum, as
    many as fit, and remembers each by its ID. Returns {"created": [names],
    "skipped": [names that didn't fit], "forum": the forum as it is now}.
    Raises ForumTagError when the bot may not change the forum's tags."""
    _, missing = applied(forum, wanted)
    if not missing:
        return {"created": [], "skipped": [], "forum": forum}
    problem = can_create(forum)
    if problem:
        raise ForumTagError(problem)
    room = max(0, MAX_TAGS - len(forum.available_tags))
    make, skipped = missing[:room], missing[room:]
    if make:
        new = [discord.ForumTag(name=s["name"][:MAX_NAME]) for s in make]
        try:
            edited = await forum.edit(available_tags=list(forum.available_tags) + new,
                                      reason="Raid summary tags")
        except discord.HTTPException as exc:
            raise ForumTagError(f"Discord didn't accept the new forum tags: {exc}") from exc
        forum = edited if isinstance(edited, discord.ForumChannel) else forum
        for slot in make:
            tag = next((t for t in forum.available_tags if t.name == slot["name"][:MAX_NAME]), None)
            if tag is not None:
                pick(slot["id"], tag.id)
        log.info("Created forum tags in #%s: %s", forum.name, ", ".join(s["name"] for s in make))
    if skipped:
        log.warning("#%s has no room for more tags (Discord allows %s): no tag for %s. Remove an old raid's tag "
                    "in the forum's settings.", forum.name, MAX_TAGS, ", ".join(s["name"] for s in skipped))
    return {"created": [s["name"][:MAX_NAME] for s in make], "skipped": [s["name"] for s in skipped],
            "forum": forum}


# --- for the dashboard ---------------------------------------------------------------

def overview(forum: Optional[discord.ForumChannel]) -> dict:
    """The forum's tags and, per slot, the tag it gets."""
    if forum is None:
        return {"forum": None, "tags": [], "slots": [dict(s, tag=None, picked=None) for s in slots()],
                "problem": None, "room": 0}
    available = list(forum.available_tags)
    chosen = picked()
    rows = []
    for slot in slots():
        tag, how = found(available, slot)
        rows.append(dict(slot, tag={"id": str(tag.id), "name": tag.name, "how": how} if tag else None,
                         picked=str(chosen[slot["id"]]) if slot["id"] in chosen else None))
    return {
        "forum": {"id": str(forum.id), "name": forum.name},
        "tags": [{"id": str(t.id), "name": t.name, "emoji": str(t.emoji) if t.emoji else None} for t in available],
        "slots": rows,
        "problem": can_create(forum),
        "room": max(0, MAX_TAGS - len(available)),
    }
