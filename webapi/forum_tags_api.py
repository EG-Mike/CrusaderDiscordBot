"""
Dashboard API for the raid-summary forum's tags (forum_tags.py), shown at
the top of Settings, Raid summaries.

  GET  /api/raid-summary/forum-tags          the forum's tags and which tag each summary tag gets
  POST /api/raid-summary/forum-tags          {"slot", "tag_id" or null (match by name)}
  POST /api/raid-summary/forum-tags/create   create the tags the forum lacks

Admins (it sits with the settings). Tag IDs travel as strings.
"""

import discord

import config
import forum_tags
from webapi.common import BOT_KEY, HUB_KEY, BadRequest, audit, error, forbidden_unless, json_response, read_json

LEVEL = "admin"
WHAT = "the raid summary settings"


def _forum(request):
    channel = request.app[BOT_KEY].get_channel(int(config.RAID_SUMMARY_FORUM_CHANNEL_ID or 0))
    return channel if isinstance(channel, discord.ForumChannel) else None


def _overview(request) -> dict:
    data = forum_tags.overview(_forum(request))
    data["create"] = bool(config.RAID_SUMMARY_CREATE_TAGS)
    return data


async def get_tags(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    return json_response(_overview(request))


async def pick_tag(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    forum = _forum(request)
    if forum is None:
        return error("Set the summary forum first.", 409)
    try:
        body = await read_json(request)
        slot = str(body.get("slot") or "")
        raw = body.get("tag_id")
        tag_id = int(raw) if raw not in (None, "") else None
        if tag_id is not None and tag_id not in {t.id for t in forum.available_tags}:
            raise BadRequest("That tag isn't in the forum (any more).")
        forum_tags.pick(slot, tag_id)
    except (BadRequest, forum_tags.ForumTagError) as exc:
        return error(str(exc), 400)
    except (TypeError, ValueError):
        return error("Unknown tag.", 400)
    label = next((s["label"] for s in forum_tags.slots() if s["id"] == slot), slot)
    tag = next((t.name for t in forum.available_tags if t.id == tag_id), None)
    audit(request, "setting", "raid_summary.forum_tag",
          f"Set the {label} forum tag to {tag}" if tag else f"Set the {label} forum tag to match by name",
          target=slot, details={"slot": slot, "tag_id": str(tag_id) if tag_id else None})
    await request.app[HUB_KEY].broadcast({"type": "settings.changed", "key": "forum_tags"})
    return json_response(_overview(request))


async def create_tags(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    forum = _forum(request)
    if forum is None:
        return error("Set the summary forum first.", 409)
    try:
        made = await forum_tags.create_missing(forum, forum_tags.slots())
    except forum_tags.ForumTagError as exc:
        return error(str(exc), 400)
    if made["created"]:
        audit(request, "setting", "raid_summary.forum_tags_created",
              f"Created the forum tags {', '.join(made['created'])} in #{forum.name}",
              details={"created": made["created"], "skipped": made["skipped"]})
        await request.app[HUB_KEY].broadcast({"type": "settings.changed", "key": "forum_tags"})
    return json_response({"created": made["created"], "skipped": made["skipped"], **_overview(request)})


def register(app):
    app.router.add_get("/api/raid-summary/forum-tags", get_tags)
    app.router.add_post("/api/raid-summary/forum-tags", pick_tag)
    app.router.add_post("/api/raid-summary/forum-tags/create", create_tags)
