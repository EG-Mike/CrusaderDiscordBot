"""
Dashboard API for the application card's layout (card_layout.py): which
sections the review card and /lookup show, in which order, with which
options, and a preview of a real application in that layout.

  GET  /api/applications/card-layout           the saved layout, the sections, applications to preview
  PUT  /api/applications/card-layout           {"layout": [...]} saves it, {"reset": true} goes back to the default
  POST /api/applications/card-layout/preview   {"layout": [...], "item_id" (or "application_id"): optional}: the card as
                                               Discord text blocks, laid out as given (nothing is saved)

Moderators only (access.ROUTES). New cards use the layout at once; posted
cards change when they're next edited (a decision or Refresh).
"""

import asyncio
from typing import List, Optional

import application_card
import applications
import card_layout
from applications import ApplicationError
from webapi import access, auth
from webapi.common import BOT_KEY, BadRequest, audit, error, forbidden_unless, json_response, read_json

LEVEL = access.MODERATOR
WHAT = "the application card layout"
PREVIEW_CHOICES = 25


def _previewable(store) -> List[dict]:
    """The newest applications with Blizzard data, to pick one to preview."""
    rows = [(mid, rec) for mid, rec in applications.records(store) if rec.get("gear")]
    rows.sort(key=lambda r: applications.submitted_at(*r), reverse=True)
    return [{"id": str(mid), "character": rec.get("character_name") or "?", "status": rec.get("status", "pending")}
            for mid, rec in rows[:PREVIEW_CHOICES]]


async def get_layout(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    store = request.app[BOT_KEY].store
    applications_list = await asyncio.to_thread(_previewable, store)
    return json_response({
        "layout": await asyncio.to_thread(card_layout.current),
        "default": card_layout.default(),
        "sections": card_layout.describe(),
        "applications": applications_list,
        "choices": [{"id": a["id"], "label": f"{a['character']} ({a['status']})"} for a in applications_list],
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
        saved = await asyncio.to_thread(card_layout.save, layout)
    except (BadRequest, ValueError) as exc:
        return error(str(exc), 400)
    audit(request, "application", "applications.card_layout",
          "Reset the application card layout" if layout is None else "Changed the application card layout",
          details={"layout": saved})
    return json_response({"layout": saved})


def _record(store, application_id: Optional[str]):
    if application_id:
        return applications.find(store, application_id)
    choices = _previewable(store)
    if not choices:
        raise ApplicationError("There's no application to preview yet.")
    return applications.find(store, choices[0]["id"])


async def preview(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    bot = request.app[BOT_KEY]
    try:
        body = await read_json(request)
        layout = card_layout.validate(body.get("layout"))
        application_id = body.get("application_id", body.get("item_id"))
        if application_id is not None and not isinstance(application_id, str):
            raise BadRequest("application_id must be text.")
        message_id, record = _record(bot.store, application_id)
    except (BadRequest, ValueError) as exc:
        return error(str(exc), 400)
    except ApplicationError as exc:
        return error(str(exc), 404)
    guild = auth.guild_for(bot)
    sections = application_card.section_texts(
        record, layout, guild=guild, prior_denials=applications.prior_denials(
            bot.store, record["applicant_id"], exclude=message_id))
    cog = bot.get_cog("ApplyCog")
    # The card's screenshots are files on its message; the browser needs their links.
    screenshots = (await cog.screenshot_urls(record) if cog else list(record.get("screenshot_urls") or []))
    blocks = []
    for entry, content in sections:
        if not content:
            continue
        if isinstance(content, list):
            blocks.append({"id": entry["id"], "divider": entry["divider"], "images": screenshots[:len(content)]})
        else:
            blocks.append({"id": entry["id"], "divider": entry["divider"], "text": content})
    pending = record.get("status", "pending") == "pending"
    buttons = (["Approve", "Deny"] if pending else ["Reset decision"]) + (
        ["Refresh"] if record.get("character_slug") else []) + ["Open on dashboard"]
    return json_response({
        "accent": f"#{application_card.accent(record):06x}",
        "portrait": application_card.portrait(record, guild),
        "header": application_card.header(record, guild),
        "blocks": blocks,
        "buttons": buttons,
        "length": len(application_card.header(record, guild)) + sum(len(b.get("text") or "") for b in blocks),
        "limit": 4000,
    })


def register(app):
    # Registered before /api/applications/{id}, which would otherwise match "card-layout".
    app.router.add_get("/api/applications/card-layout", get_layout)
    app.router.add_put("/api/applications/card-layout", put_layout)
    app.router.add_post("/api/applications/card-layout/preview", preview)
