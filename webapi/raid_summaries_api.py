"""
Dashboard API for raid summaries (cogs/raid_summary.py): the summaries
posted in the raid-summary forum, their loot, note and media link, and the
finished raid nights still waiting for one.

  GET  /api/raid-summaries                 posted summaries (newest raid first) and the
                                           finished main/alt nights without a summary
  GET  /api/raid-summaries/{id}            one summary with its loot (item names, icons, links)
  POST /api/raid-summaries/{id}/loot       {"text": Gargul export} replaces the loot;
                                           {"refresh": true} looks the item names up again
  PUT  /api/raid-summaries/{id}/note       {"note", "media_link"}
  POST /api/raid-summaries/combine         {"ids": [...]} combines summaries of one raid
                                           cleared over several nights into the earliest

{id} is the ID of the summary's message with the buttons, as a string.
Every change edits the summary in Discord through the cog's own
interaction-free methods (the summary's buttons call the same ones).
Posting a waiting night's summary is POST /api/raids/{id}/summary
(raids_api.py). Moderators only (access.ROUTES). The audit trail records
who changed what, never the note's text.
"""

import asyncio
import re
from typing import Optional

import gargul_loot
import raid_nights
import raids
from webapi import access
from webapi.common import BOT_KEY, HUB_KEY, BadRequest, audit, error, forbidden_unless, json_response, read_json

LEVEL = access.MODERATOR
WHAT = "raid summaries"
COG = "RaidSummaryCog"
WAITING_NIGHTS = 60          # recent nights looked at for "waiting for a summary"
MAX_EXPORT_CHARS = 500_000   # a Gargul export of a long night is a few KB
MAX_NOTE_CHARS = 300         # as the summary's Edit form in Discord
MAX_LINK_CHARS = 300
_ID_RE = re.compile(r"^\d{1,20}$")


def _cog(request):
    return request.app[BOT_KEY].get_cog(COG)


def _switched_off():
    return error("Raid summaries are switched off (Settings, Features).", 409)


def _message_id(request) -> int:
    value = request.match_info["id"]
    if not _ID_RE.match(value):
        raise BadRequest("Unknown raid summary.")
    return int(value)


def _night_for(report_code: str) -> Optional[dict]:
    night_id = raid_nights.night_of_ref(report_code)
    if night_id is None:
        return None
    night = raid_nights.get(night_id)
    if night is None:
        return None
    return {"id": str(night["id"]), "label": raid_nights.label(night), "kind": night["kind"],
            "status": night["status"]}


def _summary_row(cog, message_id: int, record: dict) -> dict:
    ctx = record.get("header_ctx") or {}
    code = record["report_code"]
    dates = [d.strip() for d in (ctx.get("report_date") or "").split("&") if d.strip()]
    return {
        "id": str(message_id),
        "report_code": code,
        "merged_report_codes": record.get("merged_report_codes") or [],
        "raid": ctx.get("tier_name"),
        "date": dates[0] if dates else None,
        "last_date": dates[-1] if dates else None,
        "nights": [{"report_code": p.get("code"), "date": p.get("date") or None}
                   for p in record.get("nights") or []],
        "clear": ctx.get("clear_label"),
        "killed": ctx.get("killed_count"),
        "attempted": ctx.get("attempted_count"),
        "pulls": ctx.get("total_pulls"),
        "duration": ctx.get("duration_line") or None,
        "loot_count": len(record.get("loot_rows") or []),
        "loot_pending": bool(ctx.get("loot_pending")),
        "has_note": bool(record.get("note")),
        "media_link": record.get("media_link"),
        "thread_name": cog.thread_name(record["thread_id"]),
        "thread_url": cog.thread_url(record["thread_id"]),
        "night": _night_for(code),
    }


def _waiting() -> list:
    """Finished main/alt nights with no summary yet (or whose posting failed)."""
    rows = []
    for night in raid_nights.recent(WAITING_NIGHTS, status="processed"):
        if night["kind"] not in ("main", "alt") or night.get("summary_url"):
            continue
        rows.append({
            "id": str(night["id"]), "label": raid_nights.label(night), "kind": night["kind"],
            "date": night["raid_date"], "zone_name": (raids.zone(night.get("zone_id")) or {}).get("name"),
            "error": night.get("summary_error"),
        })
    return rows


async def list_summaries(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    cog = _cog(request)
    summaries = []
    if cog is not None:
        summaries = [_summary_row(cog, mid, rec) for mid, rec in cog.posted_summaries()]
    return json_response({"enabled": cog is not None, "summaries": summaries,
                          "waiting": await asyncio.to_thread(_waiting)})


async def _detail(cog, message_id: int) -> Optional[dict]:
    record = cog.summary_record(message_id)
    if record is None:
        return None
    row = _summary_row(cog, message_id, record)
    loot = []
    for entry in await cog.resolve_loot(record.get("loot_rows") or []):
        item = entry["item"]
        loot.append({
            "item_id": entry["item_id"], "name": item.get("name"), "icon_url": item.get("icon_url"),
            "quality": item.get("quality"), "url": item.get("wowhead_url"),
            "character": entry["character"], "offspec": bool(entry.get("offspec")), "date": entry.get("date"),
        })
    row.update(note=record.get("note"), loot=loot, discord_outdated=_discord_outdated(record, loot))
    return row


def _discord_outdated(record: dict, loot: list) -> bool:
    """True when the loot drawn in Discord misses item names the lookup
    knows now (e.g. a post made while new items were still "Item #id"):
    the moderator can then update the post."""
    drawn = "\n".join(str(block.get("content") or "") for block in record.get("loot_blocks") or []
                      if isinstance(block, dict))
    if not loot:
        return False
    if not drawn:
        return True
    return any(entry["name"] and not entry["name"].startswith("Item #") and entry["name"] not in drawn
               for entry in loot)


async def get_summary(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    cog = _cog(request)
    if cog is None:
        return _switched_off()
    try:
        message_id = _message_id(request)
    except BadRequest as exc:
        return error(str(exc), 404)
    detail = await _detail(cog, message_id)
    if detail is None:
        return error("Unknown raid summary.", 404)
    return json_response(detail)


async def set_loot(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    cog = _cog(request)
    if cog is None:
        return _switched_off()
    try:
        message_id = _message_id(request)
        body = await read_json(request)
        record = cog.summary_record(message_id)
        if record is None:
            return error("Unknown raid summary.", 404)
        refresh = body.get("refresh") is True
        if refresh:
            rows = record.get("loot_rows") or []
            if not rows:
                raise BadRequest("This summary has no loot yet.")
        else:
            text = body.get("text")
            if not isinstance(text, str) or not text.strip():
                raise BadRequest("Paste or upload the Gargul loot export.")
            if len(text) > MAX_EXPORT_CHARS:
                raise BadRequest("That loot export is too long.")
            rows = gargul_loot.parse_gargul_export(text)
    except gargul_loot.GargulParseError as exc:
        return error(f"Couldn't read that loot export: {exc}", 400)
    except BadRequest as exc:
        return error(str(exc), 400)
    result = await cog.set_loot(message_id, rows)
    if not result["ok"]:
        return error(result["error"] or "Couldn't update the summary.", 502)
    code = record["report_code"]
    audit(request, "raids", "raid_summary.loot_refreshed" if refresh else "raid_summary.loot",
          (f"Looked up the loot names of the raid summary of {code} again" if refresh
           else f"Replaced the loot of the raid summary of {code} ({result['count']} items)"),
          target=code)
    await _changed(request, message_id)
    return json_response(await _detail(cog, message_id) or {})


def _media_link(value) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or len(value) > MAX_LINK_CHARS or not re.match(r"^https?://\S+$", value.strip()):
        raise BadRequest("The media link must be a web address (https://...).")
    return value.strip()


async def set_note(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    cog = _cog(request)
    if cog is None:
        return _switched_off()
    try:
        message_id = _message_id(request)
        body = await read_json(request)
        note = body.get("note")
        if note is not None and not isinstance(note, str):
            raise BadRequest("The note must be text.")
        if note and len(note) > MAX_NOTE_CHARS:
            raise BadRequest(f"Keep the note under {MAX_NOTE_CHARS} characters.")
        media_link = _media_link(body.get("media_link"))
        record = cog.summary_record(message_id)
        if record is None:
            return error("Unknown raid summary.", 404)
    except BadRequest as exc:
        return error(str(exc), 400)
    result = await cog.set_note(message_id, note, media_link)
    if not result["ok"]:
        return error(result["error"] or "Couldn't update the summary.", 502)
    code = record["report_code"]
    audit(request, "raids", "raid_summary.note", f"Edited the note and media link of the raid summary of {code}",
          target=code)
    await _changed(request, message_id)
    return json_response(await _detail(cog, message_id) or {})


MAX_COMBINE = 10  # nights in one combined summary


async def combine(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    cog = _cog(request)
    if cog is None:
        return _switched_off()
    try:
        body = await read_json(request)
        ids = body.get("ids")
        if (not isinstance(ids, list) or not all(isinstance(i, str) and _ID_RE.match(i) for i in ids)):
            raise BadRequest("Pick the summaries to combine.")
        ids = list(dict.fromkeys(ids))
        if len(ids) < 2:
            raise BadRequest("Pick at least two summaries to combine.")
        if len(ids) > MAX_COMBINE:
            raise BadRequest(f"Combine at most {MAX_COMBINE} summaries at once.")
        records = [cog.summary_record(int(i)) for i in ids]
        if any(r is None for r in records):
            return error("Unknown raid summary.", 404)
        if len({(r.get("header_ctx") or {}).get("tier_name") for r in records}) != 1:
            raise BadRequest("Only summaries of the same raid can be combined.")
    except BadRequest as exc:
        return error(str(exc), 400)
    result = await cog.combine_summaries([int(i) for i in ids])
    if not result["ok"]:
        return error(result["error"] or "Couldn't combine the summaries.", 502)
    codes = ", ".join(r["report_code"] for r in records)
    raid = (records[0].get("header_ctx") or {}).get("tier_name") or "a raid"
    audit(request, "raids", "raid_summary.combined",
          f"Combined {len(ids)} raid summaries of {raid} into one ({codes})", target=records[0]["report_code"])
    for i in ids:
        await _changed(request, int(i))
    return json_response(await _detail(cog, result["message_id"]) or {})


async def _changed(request, message_id: int):
    await request.app[HUB_KEY].broadcast({"type": "raid_summaries.changed", "id": str(message_id)}, level=LEVEL)


def register(app):
    app.router.add_get("/api/raid-summaries", list_summaries)
    app.router.add_post("/api/raid-summaries/combine", combine)
    app.router.add_get("/api/raid-summaries/{id}", get_summary)
    app.router.add_post("/api/raid-summaries/{id}/loot", set_loot)
    app.router.add_put("/api/raid-summaries/{id}/note", set_note)
