"""
Dashboard API for the guild's raid records (raid_records.py): fastest
kills and clears, best parses per boss, buff uptimes and raid statistics,
as kept by raid summaries (cogs/raid_summary.py).

  GET    /api/records          every record, per raid (counted raids first)
  POST   /api/records/remove   {"kind", "key", "sub"?} removes one record, e.g. one set
                               from a broken log; the next summary starts it again

Moderators only (access.ROUTES). Removals are audited.
"""

import asyncio
import re

import raid_records
import wow_api
from webapi import access
from webapi.common import BOT_KEY, HUB_KEY, BadRequest, audit, error, forbidden_unless, json_response, read_json

LEVEL = access.MODERATOR
WHAT = "raid records"
KINDS = {"kill": "fastest kill", "clear": "fastest clear", "parse": "best parse", "stat": "raid record",
         "uptime": "uptime record"}
NEEDS_SUB = {"parse", "stat", "uptime"}
_TEXT_RE = re.compile(r"^[^\x00-\x1f]{1,100}$")


def _cog(request):
    return request.app[BOT_KEY].get_cog("RaidSummaryCog")


async def get_records(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    cog = _cog(request)
    if cog is None:
        return json_response({"enabled": False, "raids": [], "classes": {}, "class_list": []})
    data = await asyncio.to_thread(raid_records.overview, cog.records())
    try:
        class_list = (await wow_api.reference(request.app[BOT_KEY])).get("classes", [])
    except wow_api.WowApiError:  # only for name colours
        class_list = []
    return json_response({"enabled": True, **data, "class_list": class_list})


def _text(value, what: str) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not _TEXT_RE.match(value):
        raise BadRequest(f"Unknown {what}.")
    return value


async def remove_record(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    cog = _cog(request)
    if cog is None:
        return error("Raid summaries are switched off (Settings, Features).", 409)
    try:
        body = await read_json(request)
        kind = body.get("kind")
        if kind not in KINDS:
            raise BadRequest("Unknown kind of record.")
        key = _text(body.get("key"), "raid or boss")
        if kind in ("kill", "parse") and not key.isdigit():
            raise BadRequest("Unknown boss.")
        sub = _text(body.get("sub"), "record") if kind in NEEDS_SUB else None
    except BadRequest as exc:
        return error(str(exc), 400)
    if not cog.remove_record(kind, key, sub):
        return error("That record isn't there (any more).", 404)
    what = f"{KINDS[kind]} {key}" + (f" / {sub}" if sub else "")
    audit(request, "raids", "records.removed", f"Removed the {what}", target=key,
          details={"kind": kind, "key": key, "sub": sub})
    await request.app[HUB_KEY].broadcast({"type": "records.changed"}, level=LEVEL)
    return json_response({"ok": True})


def register(app):
    app.router.add_get("/api/records", get_records)
    app.router.add_post("/api/records/remove", remove_record)
