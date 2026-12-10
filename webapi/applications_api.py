"""
Dashboard API for applications (cogs/apply.py, applications.py).

  GET  /api/applications                      every application (list rows), counts, what the user may do
  GET  /api/applications/{id}                 one application: gear, statistics, note, screenshots, decision
  POST /api/applications/{id}/approve         approve (moderators and approvers)
  POST /api/applications/{id}/deny            {"reason": optional, reviewers only} (moderators and approvers)
  POST /api/applications/{id}/reset           back to pending (moderators and approvers)
  POST /api/applications/{id}/refresh-gear    read the character from Blizzard again (moderators)
  POST /api/applications/archive              move decided cards to the archive channel (moderators)
  GET  /api/applications/statistics           the card's statistics: chosen ones and every one seen (moderators)
  PUT  /api/applications/statistics           {"stat_ids": [...]}: the statistics on the card, in order
  POST /api/applications/statistics/scan      read the guild's characters to find more statistics

Moderators see applications (as they can in the review channel); only
moderators and approvers decide, the same rule as the card's buttons (a
level that may only read, e.g. a future viewer level, can't). Decisions run the
cog's own methods, so roles, nickname, DMs, the roster link and the card in
Discord all follow. The audit trail records who decided what, never the
applicant's note or the reviewer's reason.
"""

import asyncio

import applications
import card_stats
import config
import gear
import roster
from applications import ApplicationError, Reviewer
from webapi import access, auth, card_layout_api
from webapi.common import BOT_KEY, HUB_KEY, BadRequest, audit, error, forbidden_unless, json_response, read_json

LEVEL = access.REVIEWER  # the page; archiving and card statistics need moderator (access.ROUTES)
DECIDE = "decide"  # see DECIDE_LEVELS
MAX_CARD_STATISTICS = 60  # far more than fit nicely; the card gives the gear what's left
DECIDE_LEVELS = {access.REVIEWER}  # moderators are reviewers too (access.implied)
WHAT = "applications"


def _can_decide(request) -> bool:
    return any(access.allows(request["levels"], level) for level in DECIDE_LEVELS)


def _cog(request):
    return request.app[BOT_KEY].get_cog("ApplyCog")


def _guard(request, level: str = LEVEL):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied is None and level == DECIDE and not _can_decide(request):
        denied = error("Only moderators and reviewers can approve, deny or reset applications.", 403)
    if denied:
        return denied, None
    cog = _cog(request)
    if cog is None:
        return error("Applications aren't running right now. Check the System log.", 409), None
    return None, cog


def _reviewer(request) -> Reviewer:
    user = request["user"]
    return Reviewer(id=int(user["user_id"]), name=user["username"], via="dashboard")


def _row(request, message_id, record):
    bot = request.app[BOT_KEY]
    return applications.public_row(bot.store, auth.guild_for(bot), message_id, record)


async def _detail(request, cog, message_id: int, record: dict) -> dict:
    bot = request.app[BOT_KEY]
    icons = {}
    if record.get("gear") and getattr(bot, "blizzard", None) is not None:
        icons = await gear.item_icon_urls(bot, record["gear"])
    screenshots = await cog.screenshot_urls(record)
    return applications.public_detail(bot.store, auth.guild_for(bot), message_id, record, icon_urls=icons,
                                      screenshot_urls=screenshots)


async def list_applications(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    bot = request.app[BOT_KEY]
    cog = _cog(request)
    rows = [_row(request, mid, rec) for mid, rec in applications.records(bot.store)]
    counts = {status: sum(1 for r in rows if r["status"] == status) for status in applications.STATUSES}
    return json_response({
        "applications": rows,
        "counts": counts,
        "running": cog is not None,
        "can_decide": _can_decide(request),
        "can_manage": access.allows(request["levels"], access.MODERATOR),  # archive, card statistics
        "archive_problem": cog.archive_problem() if cog else None,
    })


async def get_application(request):
    denied, cog = _guard(request)
    if denied:
        return denied
    try:
        message_id, record = applications.find(request.app[BOT_KEY].store, request.match_info["id"])
    except ApplicationError as exc:
        return error(str(exc), 404)
    return json_response(await _detail(request, cog, message_id, record))


ACTIONS = {
    # name: (level, audit word)
    "approve": (DECIDE, "Approved"),
    "deny": (DECIDE, "Denied"),
    "reset": (DECIDE, "Reset"),
    "refresh-gear": (LEVEL, "Refreshed the gear of"),
}


async def application_action(request):
    action = request.match_info["action"]
    if action not in ACTIONS:
        return error("Unknown action.", 404)
    level, word = ACTIONS[action]
    denied, cog = _guard(request, level)
    if denied:
        return denied
    store = request.app[BOT_KEY].store
    try:
        message_id, _record = applications.find(store, request.match_info["id"])
    except ApplicationError as exc:
        return error(str(exc), 404)
    try:
        body = await read_json(request) if request.can_read_body else {}
        if action == "approve":
            record = await cog.approve(message_id, _reviewer(request))
        elif action == "deny":
            reason = body.get("reason")
            if reason is not None and not isinstance(reason, str):
                raise BadRequest("The reason must be text.")
            record = await cog.deny(message_id, _reviewer(request), reason)
        elif action == "reset":
            record = await cog.reset(message_id, _reviewer(request))
        else:
            record = await cog.refresh_gear(message_id)
    except (ApplicationError, BadRequest) as exc:
        return error(str(exc), 400)
    audit(request, "application", f"applications.{action.replace('-', '_')}",
          f"{word} {record['character_name']}'s application", target=str(message_id),
          details={"application_id": str(message_id), "character": record["character_name"],
                   "applicant_id": str(record["applicant_id"])})
    return json_response(await _detail(request, cog, message_id, record))


async def archive(request):
    denied, cog = _guard(request)
    if denied:
        return denied
    user = request["user"]
    try:
        moved, failed = await cog.archive_decided(f"{user['username']} (dashboard)")
    except ApplicationError as exc:
        return error(str(exc), 400)
    audit(request, "application", "applications.archive", f"Archived {moved} decided application(s)",
          details={"moved": moved, "failed": failed})
    return json_response({"moved": moved, "failed": failed})


async def get_statistics(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    chosen, catalog = await asyncio.to_thread(card_stats.chosen), await asyncio.to_thread(card_stats.catalog)
    return json_response({"title": config.APPLICATION_STATISTICS_TITLE or None, "chosen": chosen, "catalog": catalog,
                          "can_scan": getattr(request.app[BOT_KEY], "blizzard", None) is not None
                          and request.app[BOT_KEY].get_cog("RosterCog") is not None})


async def put_statistics(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    try:
        body = await read_json(request)
        stat_ids = body.get("stat_ids")
        if not isinstance(stat_ids, list) or not all(isinstance(i, int) for i in stat_ids):
            raise BadRequest("stat_ids must be a list of statistics.")
        if len(stat_ids) > MAX_CARD_STATISTICS:
            raise BadRequest(f"At most {MAX_CARD_STATISTICS} statistics fit on the card.")
        await asyncio.to_thread(card_stats.set_chosen, stat_ids)
    except (BadRequest, ValueError) as exc:
        return error(str(exc), 400)
    audit(request, "application", "applications.statistics", f"Chose {len(stat_ids)} statistic(s) for the "
          "application card", details={"stat_ids": stat_ids})
    return json_response({"chosen": await asyncio.to_thread(card_stats.chosen)})


async def scan_statistics(request):
    denied = forbidden_unless(request, LEVEL, WHAT)
    if denied:
        return denied
    bot = request.app[BOT_KEY]
    if getattr(bot, "blizzard", None) is None or bot.get_cog("RosterCog") is None:
        return error("Scanning needs the Blizzard API keys and the guild roster (Settings).", 409)
    characters = [c for c in await asyncio.to_thread(roster.characters)
                  if c["guild_slug"] and (c["level"] or 0) >= roster.PROFILE_MIN_LEVEL]
    result = await card_stats.scan(bot, characters)
    audit(request, "application", "applications.statistics_scan",
          f"Scanned {result['read']} characters for statistics")
    return json_response(result)


def register(app):
    hub = app[HUB_KEY]

    def changed(application_id: str):
        # Called from the bot's own code (Discord buttons, the apply flow) and from these handlers.
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(hub.broadcast({"type": "applications.changed", "id": application_id}, level=LEVEL))

    applications.on_change("dashboard", changed)
    app.router.add_get("/api/applications", list_applications)
    app.router.add_post("/api/applications/archive", archive)
    app.router.add_get("/api/applications/statistics", get_statistics)
    app.router.add_put("/api/applications/statistics", put_statistics)
    app.router.add_post("/api/applications/statistics/scan", scan_statistics)
    card_layout_api.register(app)  # before the {id} routes below
    app.router.add_get("/api/applications/{id}", get_application)
    app.router.add_post("/api/applications/{id}/{action}", application_action)
