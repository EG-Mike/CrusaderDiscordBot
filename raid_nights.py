"""
Raid nights: one raid with its WarcraftLogs reports.

Several people often start a live log for the same raid, so reports are
grouped into a night: a report joins an open night of the same local date
(GUILD_TIMEZONE) when it is for the same raid (or the raid isn't known yet)
and started within RAID_LOG_DUPLICATE_WINDOW_MINUTES of one of the night's
reports. A night that was grouped wrongly is fixed by moving a report on
the dashboard's Raids page.

A night has a kind (untagged, main, alt, other) and a status:

  open       just seen; it can be tagged, reset and finished
  processed  finished: who was in its boss kills is stored (main and alt)
  closed     the daily cutoff passed while it was untagged or "other"

Tagging a closed night opens it again, so a forgotten tag can still be set
afterwards. Only processed main nights count for attendance
(raid_attendance.py).

The bot guesses a night's tag from its raid and start time (`suggest`,
RAID_MAIN_DAYS and the main raid window) and shows it or, with
RAID_LOG_AUTO_TAG "tag", sets it once (`auto_tag`). A night whose logs had
fights and got nothing new for RAID_LOG_IDLE_MINUTES is over (`is_over`,
`mark_ended`); new fights afterwards make it run again (`clear_ended`).

Plain data and rules, no Discord: cogs/raid_logs.py (the night's message
and buttons) and webapi/raids_api.py (the Raids page) both use it. Nights
are kept per WarcraftLogs site, so a game version's reports never mix with
another's.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import config
import db
import guild_time
import raids
import wcl_client

log = logging.getLogger("wow-apply-bot.raid_nights")

KINDS = ("untagged", "main", "alt", "other")
TAGS = ("main", "alt", "other")
STATUSES = ("open", "processed", "closed")
KIND_LABELS = {"untagged": "Untagged", "main": "Main raid", "alt": "Alt raid", "other": "Other"}
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
AUTO_TAG_MODES = ("off", "suggest", "tag")
AFTER_ACTIONS = ("nothing", "prompt", "post")
BOT_TAGGER = "the bot"


class RaidNightError(ValueError):
    """A request that can't be done; the message says why, for moderators."""


# --- time -----------------------------------------------------------------

def guild_timezone() -> ZoneInfo:
    return guild_time.zone()


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def from_ms(ms: Optional[int]) -> Optional[datetime]:
    return datetime.fromtimestamp(ms / 1000, timezone.utc) if ms else None


def local_date(moment: datetime) -> str:
    return moment.astimezone(guild_timezone()).strftime("%Y-%m-%d")


def clock(value, default: Tuple[int, int]) -> Tuple[int, int]:
    """An "HH:MM" setting as (hour, minute); `default` when unreadable."""
    try:
        hour, minute = (int(p) for p in str(value).split(":"))
        if 0 <= hour < 24 and 0 <= minute < 60:
            return hour, minute
    except (TypeError, ValueError):
        pass
    return default


def cutoff_time() -> Tuple[int, int]:
    """RAID_LOG_AUTO_SUMMARIZE_TIME as (hour, minute); 23:59 when unreadable."""
    return clock(config.RAID_LOG_AUTO_SUMMARIZE_TIME, (23, 59))


def cutoff_for(raid_date: str) -> datetime:
    """When a night of `raid_date` is finished (or closed) on its own."""
    hour, minute = cutoff_time()
    day = datetime.strptime(raid_date, "%Y-%m-%d")
    return day.replace(hour=hour, minute=minute, tzinfo=guild_timezone())


# --- change notifications --------------------------------------------------

_listeners: Dict[str, Callable[[Optional[int]], None]] = {}


def on_change(name: str, callback: Callable[[Optional[int]], None]):
    """Calls callback(night id) after any change. One callback per name."""
    _listeners[name] = callback


def changed(night_id: Optional[int] = None):
    for name, callback in list(_listeners.items()):
        try:
            callback(night_id)
        except Exception:
            log.exception("Raid night change listener %s failed", name)


# --- reading ---------------------------------------------------------------

def _site() -> str:
    return wcl_client.site()


def _report_row(row) -> dict:
    found = dict(row)
    found["url"] = wcl_client.report_url(found["code"])
    return found


def reports(night_id: int) -> List[dict]:
    rows = db.query("SELECT * FROM raid_night_reports WHERE site = ? AND night_id = ? "
                    "ORDER BY start_ms IS NULL, start_ms, added_at", (_site(), int(night_id)))
    return [_report_row(r) for r in rows]


def _with_reports(row) -> Optional[dict]:
    if row is None:
        return None
    night = dict(row)
    night["reports"] = reports(night["id"])
    return night


def get(night_id: int) -> Optional[dict]:
    rows = db.query("SELECT * FROM raid_nights WHERE id = ? AND site = ?", (int(night_id), _site()))
    return _with_reports(rows[0] if rows else None)


def require(night_id: int) -> dict:
    night = get(night_id)
    if night is None:
        raise RaidNightError("That raid night doesn't exist (any more).")
    return night


def find_by_message(message_id: int) -> Optional[dict]:
    rows = db.query("SELECT * FROM raid_nights WHERE message_id = ?", (int(message_id),))
    return _with_reports(rows[0] if rows else None)


def find_report(code: str) -> Optional[dict]:
    rows = db.query("SELECT * FROM raid_night_reports WHERE site = ? AND code = ?", (_site(), code))
    return _report_row(rows[0]) if rows else None


def recent(limit: int = 50, *, kind: Optional[str] = None, status: Optional[str] = None,
           before_id: Optional[int] = None) -> List[dict]:
    """Newest first, with their reports."""
    sql = "SELECT * FROM raid_nights WHERE site = ?"
    params: list = [_site()]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if status:
        sql += " AND status = ?"
        params.append(status)
    if before_id:
        sql += " AND id < ?"
        params.append(int(before_id))
    sql += " ORDER BY raid_date DESC, id DESC LIMIT ?"
    params.append(int(limit))
    return [_with_reports(r) for r in db.query(sql, params)]


def open_nights() -> List[dict]:
    rows = db.query("SELECT * FROM raid_nights WHERE site = ? AND status = 'open' ORDER BY raid_date, id",
                    (_site(),))
    return [_with_reports(r) for r in rows]


def main_window(size: int) -> List[dict]:
    """The `size` most recent processed main nights, oldest first: the
    nights attendance is counted over."""
    rows = db.query("SELECT * FROM raid_nights WHERE site = ? AND kind = 'main' AND status = 'processed' "
                    "ORDER BY raid_date DESC, id DESC LIMIT ?", (_site(), max(0, int(size))))
    return [_with_reports(r) for r in reversed(rows)]


def players(night_id: int) -> Dict[str, int]:
    """{character name: boss kills} of a processed night."""
    return {r["name"]: r["kills"] for r in
            db.query("SELECT name, kills FROM raid_night_players WHERE night_id = ?", (int(night_id),))}


def players_for(night_ids: List[int]) -> Dict[int, Dict[str, int]]:
    found: Dict[int, Dict[str, int]] = {int(i): {} for i in night_ids}
    if not found:
        return found
    marks = ",".join("?" * len(found))
    for r in db.query(f"SELECT night_id, name, kills FROM raid_night_players WHERE night_id IN ({marks})",
                      list(found)):
        found[r["night_id"]][r["name"]] = r["kills"]
    return found


def due_for_cutoff(now: Optional[datetime] = None) -> List[dict]:
    """Open nights whose cutoff time (RAID_LOG_AUTO_SUMMARIZE_TIME on the
    raid's date) has passed."""
    now = now or datetime.now(timezone.utc)
    return [n for n in open_nights() if now >= cutoff_for(n["raid_date"])]


def watched(now: Optional[datetime] = None) -> List[dict]:
    """Nights whose logs are worth checking for new fights: open ones and
    ones finished automatically, until their cutoff."""
    now = now or datetime.now(timezone.utc)
    rows = db.query("SELECT * FROM raid_nights WHERE site = ? AND (status = 'open' OR (status = 'processed' "
                    "AND auto = 1)) ORDER BY raid_date, id", (_site(),))
    nights = [_with_reports(r) for r in rows]
    return [n for n in nights if n["reports"] and now < cutoff_for(n["raid_date"])]


def label(night: dict) -> str:
    """"Karazhan, Wed 10 Dec" style, for messages and pickers."""
    day = datetime.strptime(night["raid_date"], "%Y-%m-%d")
    return f"{night.get('zone_name') or 'Unknown raid'}, {day.strftime('%a %d %b')}"


# --- what the logs say: the raid's start, its last fight, a tag guess ----------

def first_start(night: dict) -> Optional[datetime]:
    starts = [r["start_ms"] for r in night["reports"] if r["start_ms"]]
    return from_ms(min(starts)) if starts else None


def last_activity_ms(night: dict) -> Optional[int]:
    """The last event in any of the night's logs (WarcraftLogs' report
    end, which moves on while a log is live)."""
    ends = [r["end_ms"] for r in night["reports"] if r["end_ms"]]
    return max(ends) if ends else None


def is_over(night: dict, now: datetime, idle_minutes: int) -> bool:
    """The night's logs had fights (WarcraftLogs knows the raid) and nothing
    new happened for `idle_minutes`. A logger left running keeps the end
    moving, so this can stay False until the cutoff."""
    last = last_activity_ms(night)
    if idle_minutes <= 0 or not night.get("zone_id") or not last:
        return False
    return now - from_ms(last) >= timedelta(minutes=idle_minutes)


def after_action(kind: str) -> str:
    """What happens once a night of `kind` is finished (RAID_AFTER_MAIN /
    RAID_AFTER_ALT): "nothing", "prompt" (a moderator posts the summary) or
    "post" (the bot does)."""
    value = {"main": config.RAID_AFTER_MAIN, "alt": config.RAID_AFTER_ALT}.get(kind, "nothing")
    return value if value in AFTER_ACTIONS else "prompt"


def auto_tag_mode() -> str:
    mode = str(config.RAID_LOG_AUTO_TAG or "off")
    return mode if mode in AUTO_TAG_MODES else "off"


def main_days() -> List[str]:
    return [d for d in (str(v).lower() for v in config.RAID_MAIN_DAYS or []) if d in WEEKDAYS]


def main_window_times() -> Tuple[Tuple[int, int], Tuple[int, int]]:
    return clock(config.RAID_MAIN_START_EARLIEST, (19, 0)), clock(config.RAID_MAIN_START_LATEST, (21, 30))


def suggest(night: dict) -> Tuple[Optional[str], str]:
    """(kind or None, why) from the raid and when it started:

      a previous raid (RAID_PREVIOUS_ZONE_IDS)          alt
      a raid that doesn't count                         other
      a current raid (RAID_ZONE_IDS) on a main raid
      day, its first log started in the main window     main
      a current raid at another time                    alt

    No guess until WarcraftLogs knows the raid (the first boss fight), and
    none between main and alt while no main raid days are set."""
    zone_id = night.get("zone_id")
    if not zone_id:
        return None, "Waiting for the first boss fight to know the raid."
    name = night.get("zone_name") or "This raid"
    if zone_id in {t["zone_id"] for t in raids.previous()}:
        return "alt", f"{name} is a previous raid."
    if zone_id not in {t["zone_id"] for t in raids.current()}:
        return "other", f"{name} isn't one of the raids that count."
    days = main_days()
    if not days:
        return None, "Set the main raid days (Settings, Features, Raid logs) to get a suggestion."
    start = first_start(night)
    if start is None:
        return None, "The start of the raid isn't known yet."
    local = start.astimezone(guild_timezone())
    earliest, latest = main_window_times()
    when = local.strftime("%a %H:%M")
    if WEEKDAYS[local.weekday()] in days and earliest <= (local.hour, local.minute) <= latest:
        return "main", f"Started {when}, a main raid time."
    return "alt", f"Started {when}, outside the main raid times."


# --- grouping reports into nights -------------------------------------------

def _report_start(info: dict, seen_at: datetime) -> datetime:
    return from_ms(info.get("start_ms")) or seen_at


def _compatible_zone(night: dict, zone_id: Optional[int]) -> bool:
    if not zone_id:
        return True
    zones = {r["zone_id"] for r in night["reports"] if r["zone_id"]}
    return not zones or int(zone_id) in zones


def _matching_night(start: datetime, zone_id: Optional[int]) -> Optional[dict]:
    window = timedelta(minutes=max(0, int(config.RAID_LOG_DUPLICATE_WINDOW_MINUTES or 0)))
    raid_date = local_date(start)
    for night in reversed(open_nights()):
        if night["raid_date"] != raid_date or not _compatible_zone(night, zone_id):
            continue
        for report in night["reports"]:
            other = from_ms(report["start_ms"]) or datetime.fromisoformat(report["added_at"])
            if abs(start - other) <= window:
                return night
    return None


def _new_night(raid_date: str) -> int:
    now = now_iso()
    cursor = db.execute("INSERT INTO raid_nights (site, raid_date, created_at, updated_at) VALUES (?, ?, ?, ?)",
                        (_site(), raid_date, now, now))
    return cursor.lastrowid


def _touch(night_id: int):
    db.execute("UPDATE raid_nights SET updated_at = ? WHERE id = ?", (now_iso(), int(night_id)))


def _refresh_zone(night_id: int):
    """The night's raid is its reports' most common one."""
    counts: Dict[int, list] = {}
    for report in reports(night_id):
        if report["zone_id"]:
            entry = counts.setdefault(report["zone_id"], [0, report["zone_name"]])
            entry[0] += 1
    if counts:
        zone_id, (_, zone_name) = max(counts.items(), key=lambda item: item[1][0])
        db.execute("UPDATE raid_nights SET zone_id = ?, zone_name = ? WHERE id = ?",
                   (zone_id, zone_name, int(night_id)))
    else:
        db.execute("UPDATE raid_nights SET zone_id = NULL, zone_name = NULL WHERE id = ?", (int(night_id),))


def add_report(code: str, *, info: Optional[dict] = None, seen_at: Optional[datetime] = None,
               by: Optional[str] = None, source_message_id: Optional[int] = None,
               night_id: Optional[int] = None) -> Tuple[dict, bool]:
    """Adds a WarcraftLogs report to a night: `night_id`'s, else an open
    night it belongs with, else a new one. `info` is wcl's
    get_report_info() (any part may be missing when WarcraftLogs couldn't
    be read; the time the link was seen stands in for its start).

    Returns (night, added); a report that's already known isn't added
    again and returns its own night."""
    code = (code or "").strip()
    if not wcl_client.REPORT_CODE_RE.fullmatch(code):
        raise RaidNightError("That isn't a WarcraftLogs report link or code.")
    existing = find_report(code)
    if existing is not None:
        return require(existing["night_id"]), False
    info = info or {}
    seen_at = seen_at or datetime.now(timezone.utc)
    start = _report_start(info, seen_at)
    if night_id is not None:
        target = require(night_id)["id"]
    else:
        match = _matching_night(start, info.get("zone_id"))
        target = match["id"] if match else _new_night(local_date(start))
    db.execute(
        "INSERT INTO raid_night_reports (site, code, night_id, title, owner, zone_id, zone_name, start_ms, end_ms, "
        "source_message_id, added_by, added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (_site(), code, target, info.get("title"), info.get("owner"), info.get("zone_id"), info.get("zone_name"),
         info.get("start_ms") or int(start.timestamp() * 1000), info.get("end_ms"), source_message_id, by,
         now_iso()))
    _refresh_zone(target)
    _touch(target)
    changed(target)
    return require(target), True


def update_report(code: str, info: dict):
    """Stores what WarcraftLogs says about a report now (its raid and end
    are only known once fights are logged)."""
    report = find_report(code)
    if report is None or not info:
        return
    db.execute("UPDATE raid_night_reports SET title = COALESCE(?, title), owner = COALESCE(?, owner), "
               "zone_id = COALESCE(?, zone_id), zone_name = COALESCE(?, zone_name), "
               "start_ms = COALESCE(?, start_ms), end_ms = COALESCE(?, end_ms) WHERE site = ? AND code = ?",
               (info.get("title"), info.get("owner"), info.get("zone_id"), info.get("zone_name"),
                info.get("start_ms"), info.get("end_ms"), _site(), code))
    _refresh_zone(report["night_id"])
    _touch(report["night_id"])


def _delete_night(night_id: int):
    with db.transaction() as conn:
        for table in ("raid_night_players", "attendance_excusals"):
            conn.execute(f"DELETE FROM {table} WHERE night_id = ?", (int(night_id),))
        conn.execute("DELETE FROM raid_night_reports WHERE night_id = ?", (int(night_id),))
        conn.execute("DELETE FROM raid_nights WHERE id = ?", (int(night_id),))


def _after_report_left(night_id: int) -> Optional[dict]:
    """A night left without reports is deleted; returns it (with its
    message ids, so the message can go too), else None."""
    night = get(night_id)
    if night is not None and not night["reports"]:
        _delete_night(night_id)
        return night
    _refresh_zone(night_id)
    _touch(night_id)
    return None


def move_report(code: str, night_id: Optional[int]) -> dict:
    """Moves a report to another night, or to a night of its own (None).
    Returns {"night": the report's night now, "from": the night it left,
    "deleted": that night when it was left empty and deleted, else None}."""
    report = find_report(code)
    if report is None:
        raise RaidNightError("That report isn't on any raid night.")
    old_id = report["night_id"]
    if night_id is None:
        start = from_ms(report["start_ms"]) or datetime.fromisoformat(report["added_at"])
        target = _new_night(local_date(start))
    else:
        target = require(night_id)["id"]
        if target == old_id:
            raise RaidNightError("The report is already on that raid night.")
    db.execute("UPDATE raid_night_reports SET night_id = ? WHERE site = ? AND code = ?", (target, _site(), code))
    _refresh_zone(target)
    _touch(target)
    deleted = _after_report_left(old_id)
    changed(target)
    changed(old_id)
    return {"night": require(target), "from": old_id, "deleted": deleted}


def remove_report(code: str) -> dict:
    """Removes a report. Returns {"from": its night id, "deleted": that night
    when it was left empty and deleted, else None}."""
    report = find_report(code)
    if report is None:
        raise RaidNightError("That report isn't on any raid night.")
    db.execute("DELETE FROM raid_night_reports WHERE site = ? AND code = ?", (_site(), code))
    deleted = _after_report_left(report["night_id"])
    changed(report["night_id"])
    return {"from": report["night_id"], "deleted": deleted}


# --- state ----------------------------------------------------------------------

def set_message(night_id: int, channel_id: Optional[int], message_id: Optional[int]):
    db.execute("UPDATE raid_nights SET channel_id = ?, message_id = ? WHERE id = ?",
               (channel_id, message_id, int(night_id)))


def tag(night_id: int, kind: str, *, by: str) -> dict:
    """Sets the night's kind. A closed night opens again; a processed one
    stays processed (its players are kept), so retagging a finished main
    raid as "other" takes it out of attendance."""
    if kind not in TAGS:
        raise RaidNightError("Pick Main raid, Alt raid or Other.")
    night = require(night_id)
    status = "open" if night["status"] == "closed" else night["status"]
    db.execute("UPDATE raid_nights SET kind = ?, status = ?, tagged_by = ?, tagged_at = ?, updated_at = ? "
               "WHERE id = ?", (kind, status, by, now_iso(), now_iso(), night["id"]))
    changed(night["id"])
    return require(night["id"])


def reset(night_id: int) -> dict:
    night = require(night_id)
    if night["status"] != "open":
        raise RaidNightError("This raid night is already finished; tag it again instead.")
    db.execute("UPDATE raid_nights SET kind = 'untagged', tagged_by = NULL, tagged_at = NULL, updated_at = ? "
               "WHERE id = ?", (now_iso(), night["id"]))
    changed(night["id"])
    return require(night["id"])


def auto_tag(night_id: int, kind: str) -> bool:
    """Tags an untagged open night with the bot's guess, once ever: after a
    reset or a moderator's tag the bot leaves it alone. True when tagged."""
    if kind not in TAGS:
        return False
    cursor = db.execute("UPDATE raid_nights SET kind = ?, tagged_by = ?, tagged_at = ?, auto_tagged = 1, "
                        "updated_at = ? WHERE id = ? AND kind = 'untagged' AND status = 'open' AND auto_tagged = 0",
                        (kind, BOT_TAGGER, now_iso(), now_iso(), int(night_id)))
    if cursor.rowcount:
        changed(night_id)
    return bool(cursor.rowcount)


def mark_ended(night_id: int, last_ms: int) -> dict:
    """The night looks over: its logs' last event was `last_ms`."""
    db.execute("UPDATE raid_nights SET ended_ms = ?, ended_at = ?, updated_at = ? WHERE id = ?",
               (int(last_ms), now_iso(), now_iso(), int(night_id)))
    changed(night_id)
    return require(night_id)


def clear_ended(night_id: int) -> dict:
    """New fights after the night looked over: it's running again."""
    db.execute("UPDATE raid_nights SET ended_ms = NULL, ended_at = NULL, updated_at = ? WHERE id = ?",
               (now_iso(), int(night_id)))
    changed(night_id)
    return require(night_id)


def set_summary(night_id: int, *, url: Optional[str] = None, error: Optional[str] = None,
                warning: Optional[str] = None):
    """The night's raid summary was posted (`url`, with a `warning` such as
    missing forum tags) or couldn't be (`error`)."""
    if url:
        db.execute("UPDATE raid_nights SET summary_url = ?, summary_at = ?, summary_error = ? WHERE id = ?",
                   (url, now_iso(), warning[:300] if warning else None, int(night_id)))
    else:
        db.execute("UPDATE raid_nights SET summary_error = ? WHERE id = ?", ((error or "")[:300], int(night_id)))
    changed(night_id)


def store_players(night_id: int, kill_counts: Dict[str, int], *, primary_code: Optional[str],
                  error: Optional[str] = None, warning: Optional[str] = None):
    """Who was in the night's boss kills: per name the most kills in any of
    its reports (they log the same fights). An `error` keeps the players
    read before and records why they couldn't be read now; a `warning` is
    stored with new players (e.g. one of the logs couldn't be read)."""
    with db.transaction() as conn:
        if error is None:
            conn.execute("DELETE FROM raid_night_players WHERE night_id = ?", (int(night_id),))
            conn.executemany("INSERT INTO raid_night_players (night_id, name, kills) VALUES (?, ?, ?)",
                             [(int(night_id), name, int(kills)) for name, kills in kill_counts.items()])
            conn.execute("UPDATE raid_nights SET players_at = ?, players_error = ?, "
                         "primary_code = COALESCE(?, primary_code) WHERE id = ?",
                         (now_iso(), warning[:300] if warning else None, primary_code, int(night_id)))
        else:
            conn.execute("UPDATE raid_nights SET players_error = ? WHERE id = ?", (error[:300], int(night_id)))
    changed(night_id)


def mark_processed(night_id: int, *, by: Optional[str], auto: bool) -> dict:
    night = require(night_id)
    if night["kind"] not in ("main", "alt"):
        raise RaidNightError("Tag the raid night Main raid or Alt raid first.")
    db.execute("UPDATE raid_nights SET status = 'processed', processed_by = ?, processed_at = ?, auto = ?, "
               "updated_at = ? WHERE id = ?", (by, now_iso(), 1 if auto else 0, now_iso(), night["id"]))
    changed(night["id"])
    return require(night["id"])


def close(night_id: int) -> dict:
    night = require(night_id)
    if night["status"] != "open":
        return night
    db.execute("UPDATE raid_nights SET status = 'closed', updated_at = ? WHERE id = ?", (now_iso(), night["id"]))
    changed(night["id"])
    return require(night["id"])


def merge_kill_counts(per_report: List[Dict[str, int]]) -> Dict[str, int]:
    """Several logs of one raid: a player's kills are the most in any of
    them, not the sum."""
    merged: Dict[str, int] = {}
    for counts in per_report:
        for name, kills in (counts or {}).items():
            merged[name] = max(merged.get(name, 0), int(kills or 0))
    return merged
