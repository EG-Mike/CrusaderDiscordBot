"""
Dashboard API for the raid night message's layout (raid_night_card.py):
which sections the message in the raid-log channel shows, in which order,
with which options, and a preview of a real raid night in that layout.

  GET  /api/raids/message-layout           the saved layout, the sections, nights to preview
  PUT  /api/raids/message-layout           {"layout": [...]} saves it, {"reset": true} goes back to the default
  POST /api/raids/message-layout/preview   {"layout": [...], "item_id": optional night id}: the message as
                                           Discord text blocks, laid out as given (nothing is saved)

Moderators only (access.ROUTES). After a save the messages of the recent
nights are redrawn in the new layout.
"""

import asyncio
from typing import List, Optional

import discord

import raid_night_card
import raid_nights
from webapi import access
from webapi.common import BOT_KEY, BadRequest, audit, error, forbidden_unless, json_response, read_json

LEVEL = access.MODERATOR
WHAT = "the raid night message layout"
PREVIEW_CHOICES = 25
REDRAW_NIGHTS = 30

# Discord's button colours, for the preview.
BUTTON_COLOURS = {discord.ButtonStyle.success: "success", discord.ButtonStyle.danger: "danger",
                  discord.ButtonStyle.primary: "primary"}


def _previewable() -> List[dict]:
    """The newest nights, to pick one to preview."""
    return [{"id": str(n["id"]), "label": f"{raid_nights.label(n)} · {raid_nights.KIND_LABELS.get(n['kind'], n['kind'])}"}
            for n in raid_nights.recent(PREVIEW_CHOICES)]


async def get_layout(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    return json_response({
        "layout": await asyncio.to_thread(raid_night_card.LAYOUT.current),
        "default": raid_night_card.LAYOUT.default(),
        "sections": raid_night_card.LAYOUT.describe(),
        "choices": await asyncio.to_thread(_previewable),
    })


async def put_layout(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    try:
        body = await read_json(request)
        layout = None if body.get("reset") is True else body.get("layout")
        if layout is None and body.get("reset") is not True:
            raise BadRequest("Send the layout, or reset.")
        saved = await asyncio.to_thread(raid_night_card.LAYOUT.save, layout)
    except (BadRequest, ValueError) as exc:
        return error(str(exc), 400)
    audit(request, "raids", "raids.message_layout",
          "Reset the raid night message layout" if layout is None else "Changed the raid night message layout",
          details={"layout": saved})
    cog = request.app[BOT_KEY].get_cog("RaidLogsCog")
    if cog is not None:
        # Redraw the posted messages in the background: one edit per night.
        asyncio.get_running_loop().create_task(cog.refresh_messages(REDRAW_NIGHTS))
    return json_response({"layout": saved})


def _night(item_id: Optional[str]) -> dict:
    if item_id:
        try:
            return raid_nights.require(int(item_id))
        except ValueError:
            raise BadRequest("Unknown raid night.") from None
    nights = raid_nights.recent(1)
    if not nights:
        raise raid_nights.RaidNightError("There's no raid night to preview yet.")
    return nights[0]


async def preview(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    cog = request.app[BOT_KEY].get_cog("RaidLogsCog")
    try:
        body = await read_json(request)
        layout = raid_night_card.LAYOUT.validate(body.get("layout"))
        item_id = body.get("item_id")
        if item_id is not None and not isinstance(item_id, str):
            raise BadRequest("item_id must be text.")
        night = await asyncio.to_thread(_night, item_id)
    except (BadRequest, ValueError) as exc:
        return error(str(exc), 400)
    except raid_nights.RaidNightError as exc:
        return error(str(exc), 404)
    ctx = await cog._card_context(night) if cog is not None else raid_night_card.Context()
    sections = await asyncio.to_thread(raid_night_card.section_texts, night, layout, ctx)
    blocks = [{"id": entry["id"], "divider": entry["divider"], "text": text} for entry, text in sections]
    buttons = [{"label": b.label, "style": BUTTON_COLOURS.get(b.style, "secondary")}
               for b in (cog._buttons(night) if cog is not None else []) if isinstance(b, discord.ui.Button)]
    header = raid_night_card.header(night)
    return json_response({
        "accent": f"#{raid_night_card.accent(night):06x}",
        "portrait": None,
        "header": header,
        "blocks": blocks,
        "buttons": buttons,
        "length": len(header) + sum(len(b["text"]) for b in blocks),
        "limit": 4000,
    })


def register(app):
    # Registered before /api/raids/{id}, which would otherwise match "message-layout".
    app.router.add_get("/api/raids/message-layout", get_layout)
    app.router.add_put("/api/raids/message-layout", put_layout)
    app.router.add_post("/api/raids/message-layout/preview", preview)
