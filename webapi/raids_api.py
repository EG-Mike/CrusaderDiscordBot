"""
Dashboard API for raid nights (raid_nights.py, cogs/raid_logs.py) and
attendance (raid_attendance.py, cogs/attendance.py).

  GET    /api/raids                          recent raid nights (?before=<id> for older ones)
  GET    /api/raids/{id}                     one night: its logs, players (with the member each is linked to),
                                             excusals
  POST   /api/raids/{id}/tag                 {"kind": "main"|"alt"|"other"}
  POST   /api/raids/{id}/reset               back to untagged (open nights)
  POST   /api/raids/{id}/name                {"name": text or null}: a name to tell the night apart
  POST   /api/raids/{id}/finish              read the players, update attendance, post the summary button
  POST   /api/raids/{id}/recount             read a finished night's players again
  POST   /api/raids/{id}/summary             post a finished night's raid summary (without loot)
  POST   /api/raids/reports                  {"link", "night_id"?}: add a WarcraftLogs report
  POST   /api/raids/reports/{code}/move      {"night_id": id or null (a night of its own), "from"?: night id}:
                                             moves the log's part on "from" (default: the log's own night)
  DELETE /api/raids/reports/{code}?night=id  take a log (its part on that night) off its night
  GET    /api/attendance                     the overview (no WarcraftLogs requests)
  POST   /api/attendance/excusals            {"night_id", "member_id", "reason"?}
  DELETE /api/attendance/excusals/{night_id}/{member_id}
  POST   /api/attendance/exclusions          {"member_id", "reason"?}: leave out for a while
  DELETE /api/attendance/exclusions/{member_id}   take back (missed main raids are excused)
  POST   /api/attendance/post                update the attendance messages in Discord now
  GET    /api/attendance/raids               every raid night (all tags) to pick for the statistics
  POST   /api/attendance/statistics          {"raids": "main"|"alt"|"both"|"picked", "night_ids"?, "last"?,
                                             "since"?, "until"?, "per_evening"?, "count_excused"?,
                                             "people": "tracked"|"everyone", "min_attended"?, "min_kills"?}:
                                             attendance over those raids (read-only)

Moderators only. Actions go through the raid-log cog's interaction-free
methods, so the night's Discord message follows; changes are audited and
broadcast as "raids.changed". Reasons are moderators' own notes and are not
put in the audit trail. Every change (here, from Discord's buttons or the
cutoff) reaches open pages through raid_nights.on_change. Discord IDs
travel as strings.
"""

import asyncio
import re
from typing import List, Optional

import config
import raid_attendance
import raid_nights
import raids
import roster
import wow_api
from raid_nights import RaidNightError
from webapi import auth
from webapi.common import BOT_KEY, HUB_KEY, BadRequest, actor_label, audit, error, forbidden_unless, \
    json_response, read_json

LEVEL = "moderator"
PAGE_SIZE = 30


def _raid_logs(request):
    denied = forbidden_unless(request, LEVEL, "raids")
    if denied:
        return denied, None
    cog = request.app[BOT_KEY].get_cog("RaidLogsCog")
    if cog is None:
        return error("Raid logs are switched off (Settings, Features).", 409), None
    return None, cog


def _attendance(request):
    denied = forbidden_unless(request, LEVEL, "attendance")
    if denied:
        return denied, None
    cog = request.app[BOT_KEY].get_cog("AttendanceCog")
    if cog is None:
        return error("Attendance is switched off (Settings, Features).", 409), None
    return None, cog


def _iso_ms(ms) -> Optional[str]:
    moment = raid_nights.from_ms(ms)
    return moment.isoformat() if moment else None


def _suggestion(night: dict) -> Optional[dict]:
    """The bot's guess of an open night's tag, while suggestions are on."""
    if night["status"] != "open" or raid_nights.auto_tag_mode() == "off":
        return None
    kind, reason = raid_nights.suggest(night)
    return {"kind": kind, "reason": reason}


def _night(bot, night: dict, players: Optional[dict] = None) -> dict:
    guild = auth.guild_for(bot)
    message_url = None
    if guild is not None and night.get("message_id") and night.get("channel_id"):
        message_url = f"https://discord.com/channels/{guild.id}/{night['channel_id']}/{night['message_id']}"
    return {
        "id": night["id"], "raid_date": night["raid_date"], "label": raid_nights.label(night),
        "name": night.get("name"),
        "kind": night["kind"], "status": night["status"], "zone_name": night["zone_name"],
        "tagged_by": night["tagged_by"], "tagged_at": night["tagged_at"],
        "processed_by": night["processed_by"], "processed_at": night["processed_at"], "auto": bool(night["auto"]),
        "players": len(players if players is not None else raid_nights.players(night["id"])),
        "players_at": night["players_at"], "players_error": night["players_error"],
        "primary_code": night["primary_code"],
        "cutoff_at": raid_nights.cutoff_for(night["raid_date"]).isoformat(),
        "tagged_by_bot": night["tagged_by"] == raid_nights.BOT_TAGGER,
        "suggestion": _suggestion(night),
        "last_activity": _iso_ms(raid_nights.last_activity_ms(night)),
        "ended_at": _iso_ms(night["ended_ms"]),
        "summary_url": night.get("summary_url"), "summary_at": night.get("summary_at"),
        "summary_error": night.get("summary_error"),
        "after": raid_nights.after_action(night["kind"]) if night["kind"] in ("main", "alt") else None,
        "message_url": message_url,
        "reports": [{"code": r["code"], "url": r["url"], "title": r["title"], "owner": r["owner"],
                     "zone_name": r["zone_name"], "start": _iso_ms(r["start_ms"]), "end": _iso_ms(r["end_ms"]),
                     "log_start": _iso_ms(r.get("log_start_ms")), "log_end": _iso_ms(r.get("log_end_ms")),
                     "fights": r.get("fights") or 0, "split": bool(r.get("split")),
                     "added_by": r["added_by"]} for r in night["reports"]],
    }


def _night_id(request) -> int:
    try:
        return int(request.match_info["id"])
    except ValueError:
        raise BadRequest("Unknown raid night.") from None


# --- raids --------------------------------------------------------------------------

async def list_raids(request):
    denied, cog = _raid_logs(request)
    if denied:
        return denied
    bot = request.app[BOT_KEY]
    try:
        before = int(request.query["before"]) if request.query.get("before") else None
    except ValueError:
        return error("Unknown raid night.", 400)
    nights = raid_nights.recent(PAGE_SIZE + 1, before_id=before)
    counts = raid_nights.players_for([n["id"] for n in nights])
    return json_response({
        "nights": [_night(bot, n, counts.get(n["id"])) for n in nights[:PAGE_SIZE]],
        "more": len(nights) > PAGE_SIZE,
        "site": raids.site(),
        "cutoff": raid_nights.cutoff_text(),
        "timezone": raid_nights.guild_timezone().key,
        "auto_tag": raid_nights.auto_tag_mode(),
        "main_days": raid_nights.main_days(),
        "idle_minutes": max(0, int(config.RAID_LOG_IDLE_MINUTES or 0)),
        "finish_when_over": bool(config.RAID_LOG_FINISH_WHEN_OVER),
        "wcl_ready": cog._wcl_ready(),
        "source_channel": bool(cog.source_channel_id),
        "repost_channel": bool(cog.repost_channel_id),
        "summaries": bot.get_cog("RaidSummaryCog") is not None,
    })


async def get_raid(request):
    denied, _ = _raid_logs(request)
    if denied:
        return denied
    bot = request.app[BOT_KEY]
    try:
        night = raid_nights.require(_night_id(request))
    except (BadRequest, RaidNightError) as exc:
        return error(str(exc), 404)
    players = raid_nights.players(night["id"])
    guild = auth.guild_for(bot)
    linked = {}
    for c in roster.characters():
        if c.get("discord_id"):
            linked[roster.display_name(c).lower()] = c
    members = {}

    def member(discord_id):
        if discord_id not in members:
            found = guild.get_member(discord_id) if guild is not None else None
            members[discord_id] = {"id": str(discord_id), "name": found.display_name if found else None}
        return members[discord_id]

    rows = []
    for name, kills in sorted(players.items(), key=lambda item: (-item[1], item[0].lower())):
        c = linked.get(name.lower())
        rows.append({"name": name, "kills": kills, "class_id": c["class_id"] if c else None,
                     "member": member(c["discord_id"]) if c else None})
    excused = raid_attendance.excusals([night["id"]])[night["id"]]
    try:
        classes = (await wow_api.reference(bot)).get("classes", [])
    except wow_api.WowApiError:
        classes = []
    return json_response({
        **_night(bot, night, players),
        "player_list": rows,
        "excused": [{"member": member(discord_id), "reason": e["reason"], "by": e["by_name"], "at": e["at"]}
                    for discord_id, e in excused.items()],
        "classes": classes,
    })


async def _night_action(request, action: str):
    denied, cog = _raid_logs(request)
    if denied:
        return denied
    by = actor_label(request)
    try:
        night_id = _night_id(request)
        before = raid_nights.require(night_id)
        if action == "tag":
            kind = (await read_json(request)).get("kind")
            night = await cog.tag(night_id, kind, by=by)
            summary = f"Tagged {raid_nights.label(night)} as {raid_nights.KIND_LABELS[kind].lower()}"
        elif action == "name":
            name = (await read_json(request)).get("name")
            if name is not None and not isinstance(name, str):
                raise BadRequest("The name must be text.")
            night = await cog.rename(night_id, name)
            summary = (f"Renamed raid night {night_id} to {night['name']}" if night.get("name")
                       else f"Gave raid night {night_id} its raid's name back")
        elif action == "reset":
            night = await cog.reset(night_id)
            summary = f"Reset the tag of {raid_nights.label(night)}"
        elif action == "finish":
            night = await cog.finish(night_id, by=by)
            summary = f"Finished {raid_nights.label(night)}"
        elif action == "summary":
            night = await cog.post_summary(night_id)
            summary = f"Posted the raid summary of {raid_nights.label(night)}"
        else:
            night = await cog.recount(night_id, by=by)
            summary = f"Read the logs of {raid_nights.label(night)} again"
    except (BadRequest, RaidNightError) as exc:
        return error(str(exc), 400)
    audit(request, "raids", f"raids.{action}", summary, target=str(night_id),
          details={"night_id": night_id, "kind": night["kind"], "status": night["status"],
                   "was": {"kind": before["kind"], "status": before["status"]}})
    return json_response(_night(request.app[BOT_KEY], night))


async def tag(request):
    return await _night_action(request, "tag")


async def rename(request):
    return await _night_action(request, "name")


async def reset(request):
    return await _night_action(request, "reset")


async def finish(request):
    return await _night_action(request, "finish")


async def recount(request):
    return await _night_action(request, "recount")


async def post_summary(request):
    return await _night_action(request, "summary")


async def add_report(request):
    denied, cog = _raid_logs(request)
    if denied:
        return denied
    try:
        body = await read_json(request)
        link = str(body.get("link") or "").strip()
        if not link:
            raise BadRequest("Paste a WarcraftLogs report link.")
        night_id = body.get("night_id")
        night = await cog.add_link(link, by=actor_label(request), night_id=int(night_id) if night_id else None)
    except (BadRequest, RaidNightError) as exc:
        return error(str(exc), 400)
    except ValueError:
        return error("Unknown raid night.", 400)
    audit(request, "raids", "raids.report_added", f"Added a log to {raid_nights.label(night)}",
          target=str(night["id"]), details={"night_id": night["id"]})
    return json_response(_night(request.app[BOT_KEY], night))


async def move_report(request):
    denied, cog = _raid_logs(request)
    if denied:
        return denied
    code = request.match_info["code"]
    try:
        body = await read_json(request)
        target, source = body.get("night_id"), body.get("from")
        moved = await cog.move_report(code, int(target) if target else None,
                                      from_night=int(source) if source else None)
    except (BadRequest, RaidNightError) as exc:
        return error(str(exc), 400)
    except ValueError:
        return error("Unknown raid night.", 400)
    night = moved["night"]
    audit(request, "raids", "raids.report_moved", f"Moved log {code} to {raid_nights.label(night)}",
          target=str(night["id"]), details={"code": code, "from": moved["from"], "to": night["id"]})
    return json_response({"night": _night(request.app[BOT_KEY], night),
                          "deleted": moved["deleted"]["id"] if moved["deleted"] else None})


async def remove_report(request):
    denied, cog = _raid_logs(request)
    if denied:
        return denied
    code = request.match_info["code"]
    try:
        source = request.query.get("night")
        removed = await cog.remove_report(code, from_night=int(source) if source else None)
    except RaidNightError as exc:
        return error(str(exc), 404)
    except ValueError:
        return error("Unknown raid night.", 400)
    audit(request, "raids", "raids.report_removed", f"Took log {code} off its raid night",
          target=str(removed["from"]), details={"code": code, "night_id": removed["from"],
                                                "night_deleted": bool(removed["deleted"])})
    return json_response({"from": removed["from"], "deleted": removed["deleted"]["id"] if removed["deleted"] else None})


# --- attendance ---------------------------------------------------------------------------

def _member_id(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise BadRequest("Pick a member.") from None


def _person(row: dict) -> dict:
    return {"id": str(row["id"]), "name": row["name"], "avatar_url": row.get("avatar_url"),
            "regular": row["regular"], "linked": row["linked"], "characters": row["characters"]}


async def get_attendance(request):
    denied, cog = _attendance(request)
    if denied:
        return denied
    bot = request.app[BOT_KEY]
    guild = auth.guild_for(bot)
    overview = await asyncio.to_thread(raid_attendance.overview, guild)
    return json_response({
        "nights": overview["nights"],
        "window": overview["window"],
        "min_attended": overview["min_attended"],
        "min_kills": overview["min_kills"],
        "members": [{**_person(r), "nights": r["nights"], "attended": r["attended"], "category": r["category"]}
                    for r in overview["members"]],
        "excluded": [{**_person(r), "reason": r.get("reason"), "since": r.get("since"), "by": r.get("by")}
                     for r in overview["excluded"]],
        "unmatched": overview["unmatched"],
        "channel": bool(cog._channel()),
        "roles_set": bool(config.REGULAR_ROLE_ID and config.FRESH_ROLE_ID),
    })


def _tracked(request, member_id: int) -> dict:
    guild = auth.guild_for(request.app[BOT_KEY])
    member = guild.get_member(member_id) if guild is not None else None
    found = raid_attendance.tracked_member(member) if member is not None else None
    if found is None:
        raise BadRequest("That member isn't tracked for attendance (Fresh or Regular, not a moderator).")
    return found


async def add_excusal(request):
    denied, _ = _attendance(request)
    if denied:
        return denied
    try:
        body = await read_json(request)
        member = _tracked(request, _member_id(body.get("member_id")))
        night_id = int(body.get("night_id") or 0)
        raid_attendance.excuse(night_id, member["id"], reason=str(body.get("reason") or ""),
                               by=actor_label(request))
        night = raid_nights.require(night_id)
    except (BadRequest, RaidNightError) as exc:
        return error(str(exc), 400)
    except ValueError:
        return error("Unknown raid night.", 400)
    audit(request, "attendance", "attendance.excused", f"Excused {member['name']} for {raid_nights.label(night)}",
          target=str(member["id"]), details={"member_id": str(member["id"]), "night_id": night_id})
    return json_response({"ok": True})


async def remove_excusal(request):
    denied, _ = _attendance(request)
    if denied:
        return denied
    try:
        night_id = int(request.match_info["night_id"])
        member_id = int(request.match_info["member_id"])
        raid_attendance.unexcuse(night_id, member_id)
    except ValueError:
        return error("Unknown raid night or member.", 400)
    except RaidNightError as exc:
        return error(str(exc), 404)
    audit(request, "attendance", "attendance.unexcused", "Took back an excusal", target=str(member_id),
          details={"member_id": str(member_id), "night_id": night_id})
    return json_response({"ok": True})


async def add_exclusion(request):
    denied, _ = _attendance(request)
    if denied:
        return denied
    try:
        body = await read_json(request)
        member = _tracked(request, _member_id(body.get("member_id")))
        raid_attendance.exclude(member["id"], reason=str(body.get("reason") or ""), by=actor_label(request))
    except (BadRequest, RaidNightError) as exc:
        return error(str(exc), 400)
    audit(request, "attendance", "attendance.left_out", f"Left {member['name']} out of attendance",
          target=str(member["id"]), details={"member_id": str(member["id"])})
    return json_response({"ok": True})


async def remove_exclusion(request):
    denied, _ = _attendance(request)
    if denied:
        return denied
    try:
        member_id = int(request.match_info["member_id"])
        excused = raid_attendance.include(member_id, by=actor_label(request))
    except ValueError:
        return error("Unknown member.", 400)
    except RaidNightError as exc:
        return error(str(exc), 404)
    audit(request, "attendance", "attendance.taken_back",
          f"Counted a member for attendance again ({excused} missed main raids excused)", target=str(member_id),
          details={"member_id": str(member_id), "excused": excused})
    return json_response({"ok": True, "excused": excused})


# --- attendance statistics ------------------------------------------------------------------

STATISTICS_NIGHTS = 500  # raids one request can pick
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


RAID_LIST_LIMIT = 500


def _raid_rows() -> List[dict]:
    """Every raid night (all tags and statuses), newest first, for the
    statistics page's table: no WarcraftLogs requests."""
    nights = raid_nights.recent(RAID_LIST_LIMIT)
    ids = [n["id"] for n in nights]
    players_by = raid_nights.counted_players(ids)
    pieces_by = raid_nights.pieces_for(ids)
    rows = []
    for n in nights:
        players = players_by.get(n["id"]) or {}
        in_kills = sum(1 for k in players.values() if k > 0)
        killed, total = raid_nights.boss_counts(n, pieces_by.get(n["id"]) or [])
        start = raid_nights.first_start(n)
        rows.append({
            "id": n["id"], "raid_date": n["raid_date"], "kind": n["kind"], "status": n["status"],
            "label": raid_nights.label(n), "name": n.get("name"), "zone_id": n.get("zone_id"),
            "zone_name": n.get("zone_name"),
            "start": start.isoformat() if start else None,
            "size": raids.size_for(n["zone_id"], in_kills or len(players)) if n.get("zone_id") else None,
            "players": len(players), "players_in_kills": in_kills,
            "bosses_killed": killed, "bosses_total": total,
            "logs": len(n["reports"]),
            "loggers": sorted({r["owner"] for r in n["reports"] if r.get("owner")}),
        })
    return rows


async def attendance_raids(request):
    """Every raid night to pick for the statistics, newest first, plus the
    attendance rules to start from."""
    denied, _ = _attendance(request)
    if denied:
        return denied
    return json_response({
        "raids": await asyncio.to_thread(_raid_rows),
        "window": int(config.ATTENDANCE_WINDOW or 0),
        "min_attended": int(config.ATTENDANCE_MIN_ATTENDED or 0),
        "min_kills": int(config.ATTENDANCE_MIN_KILLS_PER_LOG or 1)})


def _int(body: dict, key: str, low: int, high: int) -> Optional[int]:
    value = body.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise BadRequest(f"{key} must be a whole number.")
    try:
        number = int(value)
    except ValueError:
        raise BadRequest(f"{key} must be a whole number.") from None
    if not low <= number <= high:
        raise BadRequest(f"{key} must be between {low} and {high}.")
    return number


def _date(body: dict, key: str) -> Optional[str]:
    value = body.get(key)
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise BadRequest("Dates look like 2026-12-31.")
    return value


def _statistics_query(body: dict) -> dict:
    """The statistics' options from the page, checked."""
    raids = body.get("raids", "main")
    if raids not in ("main", "alt", "both", "picked"):
        raise BadRequest("Pick main raids, alt raids, both or picked raids.")
    night_ids: List[int] = []
    if raids == "picked":
        picked = body.get("night_ids")
        if not isinstance(picked, list) or not picked:
            raise BadRequest("Pick at least one raid.")
        if len(picked) > STATISTICS_NIGHTS:
            raise BadRequest(f"Pick at most {STATISTICS_NIGHTS} raids.")
        try:
            night_ids = [int(i) for i in picked]
        except (TypeError, ValueError):
            raise BadRequest("Unknown raid night.") from None
    people = body.get("people", "tracked")
    if people not in raid_attendance.PEOPLE:
        raise BadRequest("Pick Fresh and Regular members, or everyone with a character.")
    since, until = _date(body, "since"), _date(body, "until")
    if since and until and since > until:
        raise BadRequest("The first date is after the last one.")
    return {
        "kinds": {"main": ("main",), "alt": ("alt",), "both": raid_attendance.KINDS}.get(raids, ()),
        "night_ids": night_ids,
        "last": None if raids == "picked" else _int(body, "last", 1, raid_attendance.LAST_LIMIT),
        "since": since, "until": until,
        "per_evening": body.get("per_evening", True) is not False,
        "count_excused": body.get("count_excused", True) is not False,
        "people": people,
        "min_attended": _int(body, "min_attended", 0, raid_attendance.LAST_LIMIT),
        "min_kills": _int(body, "min_kills", 1, 50),
    }


async def attendance_statistics(request):
    """Attendance over the raids picked on the page (nothing is stored)."""
    denied, _ = _attendance(request)
    if denied:
        return denied
    try:
        query = _statistics_query(await read_json(request))
    except BadRequest as exc:
        return error(str(exc), 400)
    guild = auth.guild_for(request.app[BOT_KEY])
    result = await asyncio.to_thread(raid_attendance.statistics, guild, **query)
    keys = ("nights", "attended", "present", "excused", "percent", "streak", "last_attended", "meets", "category")
    return json_response({
        "nights": result["nights"],
        "summary": result["summary"],
        "min_attended": result["min_attended"],
        "min_kills": result["min_kills"],
        "members": [{**_person(r), "tracked": bool(r.get("tracked")), **{k: r[k] for k in keys}}
                    for r in result["members"]],
        "excluded": [_person(r) for r in result["excluded"]],
        "unmatched": result["unmatched"],
    })


async def post_attendance(request):
    denied, cog = _attendance(request)
    if denied:
        return denied
    if cog._channel() is None:
        return error("No attendance channel is set (Settings, Features, Attendance).", 409)
    await cog.refresh_overview(updated_by=actor_label(request))
    audit(request, "attendance", "attendance.posted", "Updated the attendance overview in Discord")
    return json_response({"ok": True})


def register(app):
    hub = app[HUB_KEY]

    def changed(night_id):
        # Discord buttons and the cutoff change raids too.
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(hub.broadcast({"type": "raids.changed", "id": night_id}, level=LEVEL))

    raid_nights.on_change("dashboard", changed)
    app.router.add_get("/api/raids", list_raids)
    app.router.add_post("/api/raids/reports", add_report)
    app.router.add_post("/api/raids/reports/{code}/move", move_report)
    app.router.add_delete("/api/raids/reports/{code}", remove_report)
    app.router.add_get("/api/raids/{id}", get_raid)
    app.router.add_post("/api/raids/{id}/tag", tag)
    app.router.add_post("/api/raids/{id}/reset", reset)
    app.router.add_post("/api/raids/{id}/name", rename)
    app.router.add_post("/api/raids/{id}/finish", finish)
    app.router.add_post("/api/raids/{id}/recount", recount)
    app.router.add_post("/api/raids/{id}/summary", post_summary)
    app.router.add_get("/api/attendance", get_attendance)
    app.router.add_post("/api/attendance/excusals", add_excusal)
    app.router.add_delete("/api/attendance/excusals/{night_id}/{member_id}", remove_excusal)
    app.router.add_post("/api/attendance/exclusions", add_exclusion)
    app.router.add_delete("/api/attendance/exclusions/{member_id}", remove_exclusion)
    app.router.add_post("/api/attendance/post", post_attendance)
    app.router.add_get("/api/attendance/raids", attendance_raids)
    app.router.add_post("/api/attendance/statistics", attendance_statistics)
