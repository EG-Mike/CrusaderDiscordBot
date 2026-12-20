"""
Raid nights: one raid with its WarcraftLogs reports.

Several people often start a live log for the same raid, so reports are
grouped into a night: a new report joins an open night of the same local
date (GUILD_TIMEZONE) when it is for the same raid (or the raid isn't known
yet) and started within RAID_LOG_DUPLICATE_WINDOW_MINUTES of one of the
night's reports.

A live log often runs all evening and covers several raids: everyone in
Onyxia, then two Hyjal groups at the same time. So once its fights are
read (`update_report` with wcl's get_report_fights()), a log is cut into
one piece per raid (`cut`, table raid_night_pieces) and each piece is
placed once: on the night of the same raid and date whose players it
shares at least RAID_LOG_SAME_RAID_OVERLAP percent of, else on the log's
own night while that has no pieces yet, else on a new night. A night holds
one raid; a log then shows on every night it has a piece on. A night that
was grouped wrongly is fixed by moving a log's piece on the dashboard's
Raids page; placed pieces are never moved by the bot.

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

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple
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
MORNING = (12, 0)  # a cutoff before this time is the morning after the raid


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
    """The raid date a moment belongs to: its local date (GUILD_TIMEZONE),
    or the day before when it's after midnight but before a morning cutoff
    (RAID_LOG_AUTO_SUMMARIZE_TIME before noon): a raid that runs past
    midnight stays on its evening."""
    local = moment.astimezone(guild_timezone())
    hour, minute = cutoff_time()
    if (hour, minute) < MORNING and (local.hour, local.minute) < (hour, minute):
        local -= timedelta(days=1)
    return local.strftime("%Y-%m-%d")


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
    """RAID_LOG_AUTO_SUMMARIZE_TIME as (hour, minute); 23:59 when unreadable.
    Before noon it's the next morning (see local_date)."""
    return clock(config.RAID_LOG_AUTO_SUMMARIZE_TIME, (23, 59))


def cutoff_text() -> str:
    """"23:59", or "04:00 (next morning)" for a morning cutoff."""
    hour, minute = cutoff_time()
    return f"{hour:02d}:{minute:02d}" + (" (next morning)" if (hour, minute) < MORNING else "")


def cutoff_for(raid_date: str) -> datetime:
    """When a night of `raid_date` is finished (or closed) on its own: the
    cutoff time on that date, or the next morning for a morning cutoff."""
    hour, minute = cutoff_time()
    day = datetime.strptime(raid_date, "%Y-%m-%d")
    if (hour, minute) < MORNING:
        day += timedelta(days=1)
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
    """The night's logs: each log with a piece on it (start, end and raid
    are the piece's; "split" when the log has pieces on other nights too),
    plus logs added to it that have no pieces yet (no boss fights)."""
    site_ = _site()
    rows = [dict(r, piece=True) for r in db.query(
        "SELECT r.code, r.title, r.owner, r.source_message_id, r.added_by, r.added_at, p.night_id, p.zone_id, "
        "p.zone_name, p.start_ms, p.end_ms, p.fights, r.start_ms AS log_start_ms, r.end_ms AS log_end_ms, "
        "(SELECT COUNT(*) FROM raid_night_pieces q WHERE q.site = p.site AND q.code = p.code "
        " AND q.night_id IS NOT NULL AND q.night_id != p.night_id) AS elsewhere "
        "FROM raid_night_pieces p JOIN raid_night_reports r ON r.site = p.site AND r.code = p.code "
        "WHERE p.site = ? AND p.night_id = ?", (site_, int(night_id)))]
    rows += [dict(r, piece=False, fights=0, log_start_ms=r["start_ms"], log_end_ms=r["end_ms"], elsewhere=0)
             for r in db.query("SELECT * FROM raid_night_reports r WHERE r.site = ? AND r.night_id = ? AND NOT EXISTS "
                               "(SELECT 1 FROM raid_night_pieces p WHERE p.site = r.site AND p.code = r.code)",
                               (site_, int(night_id)))]
    for row in rows:
        row["split"] = bool(row.pop("elsewhere"))
    rows.sort(key=lambda r: (r["start_ms"] is None, r["start_ms"] or 0, r["added_at"]))
    return [_report_row(r) for r in rows]


def pieces(code: str) -> List[dict]:
    """A log's pieces, first raid first, with players and kills decoded."""
    rows = db.query("SELECT * FROM raid_night_pieces WHERE site = ? AND code = ? ORDER BY start_ms, zone_id",
                    (_site(), code))
    return [_piece_row(r) for r in rows]


def night_pieces(night_id: int) -> List[dict]:
    rows = db.query("SELECT * FROM raid_night_pieces WHERE site = ? AND night_id = ? ORDER BY start_ms",
                    (_site(), int(night_id)))
    return [_piece_row(r) for r in rows]


def pieces_for(night_ids: Iterable[int]) -> Dict[int, List[dict]]:
    """{night id: its pieces} for many nights in one query."""
    found: Dict[int, List[dict]] = {int(i): [] for i in night_ids}
    if not found:
        return found
    marks = ",".join("?" * len(found))
    for r in db.query(f"SELECT * FROM raid_night_pieces WHERE site = ? AND night_id IN ({marks}) ORDER BY start_ms",
                      [_site(), *found]):
        found[r["night_id"]].append(_piece_row(r))
    return found


def _piece_row(row) -> dict:
    piece = dict(row)
    piece["players"] = json.loads(piece["players"] or "[]")
    piece["kills"] = json.loads(piece["kills"] or "{}")
    piece["bosses"] = json.loads(piece.get("bosses") or "{}")
    return piece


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
    """The `size` most recent evenings with a processed main night, oldest
    first: the raids attendance is counted over. Main raids of the same
    evening (Onyxia with everyone, then two Hyjal groups) count as one: an
    evening is night-like ({"id": its first night's id, "raid_date",
    "zone_name": the raids joined, "reports", "primary_code", ...}) plus
    "night_ids" and "nights"."""
    rows = db.query("SELECT DISTINCT raid_date FROM raid_nights WHERE site = ? AND kind = 'main' "
                    "AND status = 'processed' ORDER BY raid_date DESC LIMIT ?", (_site(), max(0, int(size))))
    dates = [r["raid_date"] for r in rows]
    if not dates:
        return []
    marks = ",".join("?" * len(dates))
    nights = [_with_reports(r) for r in db.query(
        f"SELECT * FROM raid_nights WHERE site = ? AND kind = 'main' AND status = 'processed' "
        f"AND raid_date IN ({marks}) ORDER BY raid_date, id", [_site()] + dates)]
    evenings: Dict[str, List[dict]] = {}
    for night in nights:
        evenings.setdefault(night["raid_date"], []).append(night)
    return [evening(group) for _, group in sorted(evenings.items())]


FINISHED_LIMIT = 500  # finished nights read at most for statistics


def finished(*, kinds: Iterable[str] = (), ids: Iterable[int] = (), since: Optional[str] = None,
             until: Optional[str] = None, any_status: bool = False) -> List[dict]:
    """Finished (processed) nights, oldest first: of these kinds, or these
    ids, between these raid dates (YYYY-MM-DD, both included). With
    `any_status`, open and closed nights too (their players come from
    their logs: counted_players)."""
    sql = "SELECT * FROM raid_nights WHERE site = ?" + ("" if any_status else " AND status = 'processed'")
    params: list = [_site()]
    kinds, ids = list(kinds), [int(i) for i in ids]
    if kinds:
        sql += f" AND kind IN ({','.join('?' * len(kinds))})"
        params += kinds
    if ids:
        sql += f" AND id IN ({','.join('?' * len(ids))})"
        params += ids
    if since:
        sql += " AND raid_date >= ?"
        params.append(since)
    if until:
        sql += " AND raid_date <= ?"
        params.append(until)
    sql += " ORDER BY raid_date DESC, id DESC LIMIT ?"
    params.append(FINISHED_LIMIT)
    return [_with_reports(r) for r in reversed(db.query(sql, params))]


def main_nights_on(raid_date: str) -> List[int]:
    """Ids of the main nights of one date."""
    return [r["id"] for r in db.query("SELECT id FROM raid_nights WHERE site = ? AND kind = 'main' AND raid_date = ? "
                                      "ORDER BY id", (_site(), raid_date))]


def evening(nights: List[dict]) -> dict:
    """Main nights of one date as one raid for attendance (see main_window)."""
    first = nights[0]
    names = list(dict.fromkeys(n.get("zone_name") or "Unknown raid" for n in nights))
    reports_, seen = [], set()
    for night in nights:
        for report in night["reports"]:
            if report["code"] not in seen:
                seen.add(report["code"])
                reports_.append(report)
    return {**first, "zone_name": " + ".join(names), "reports": reports_, "night_ids": [n["id"] for n in nights],
            "nights": nights}


def evening_players(evenings: List[dict]) -> Dict[int, Dict[str, int]]:
    """{evening id: {name: kills}}: per name the most kills in any of its
    nights, so being in one of the evening's main raids counts."""
    ids = [i for e in evenings for i in e.get("night_ids") or [e["id"]]]
    by_night = players_for(ids)
    return {e["id"]: merge_kill_counts([by_night.get(i) or {} for i in e.get("night_ids") or [e["id"]]])
            for e in evenings}


def counted_players(night_ids: Iterable[int]) -> Dict[int, Dict[str, int]]:
    """{night id: {name: boss kills}} for any night: the players stored
    when it was finished, else (open, closed, other nights) everyone in
    its parts of logs with their kills. No WarcraftLogs requests."""
    ids = [int(i) for i in night_ids]
    stored = players_for(ids)
    missing = [i for i in ids if not stored.get(i)]
    for night_id, pieces in pieces_for(missing).items():
        found: Dict[str, int] = {}
        for piece in pieces:
            for name in piece["players"]:
                found[name] = max(found.get(name, 0), int(piece["kills"].get(name, 0)))
        stored[night_id] = found
    return stored


def boss_counts(night: dict, pieces: List[dict]) -> Tuple[int, int]:
    """(bosses killed, bosses in the raid) of a night from its pieces."""
    killed = set()
    for piece in pieces:
        killed |= {int(e) for e, counts in piece["bosses"].items() if int(counts.get("kills") or 0)}
    zone = raids.zone(night.get("zone_id")) if night.get("zone_id") else None
    listed = {e["id"] for e in (zone or {}).get("encounters") or []}
    return len(killed), len(listed | killed)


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


NAME_LIMIT = 60


def label(night: dict) -> str:
    """"Karazhan, Wed 10 Dec" style (the night's own name instead of the
    raid when a moderator gave it one), for messages and pickers."""
    day = datetime.strptime(night["raid_date"], "%Y-%m-%d")
    return f"{night.get('name') or night.get('zone_name') or 'Unknown raid'}, {day.strftime('%a %d %b')}"


def seen_players(night: dict) -> Dict[str, int]:
    """{name: boss kills} of everyone in the night's boss pulls so far
    (wipes only: 0), from its pieces of logs; for a night without pieces
    (logs read before they were cut per raid) its stored players."""
    found: Dict[str, int] = {}
    for piece in night_pieces(night["id"]):
        for name in piece["players"]:
            found[name] = max(found.get(name, 0), int(piece["kills"].get(name, 0)))
    return found or players(night["id"])


def bosses(night: dict) -> List[dict]:
    """The night's raid's bosses in order: [{"id", "name", "kills",
    "pulls"}], the most of any of its logs (they log the same fights); a
    boss that isn't in the raid's list (yet) comes after."""
    found: Dict[int, dict] = {}
    for piece in night_pieces(night["id"]):
        for encounter, counts in piece["bosses"].items():
            entry = found.setdefault(int(encounter), {"kills": 0, "pulls": 0})
            entry["kills"] = max(entry["kills"], int(counts.get("kills") or 0))
            entry["pulls"] = max(entry["pulls"], int(counts.get("pulls") or 0))
    zone = raids.zone(night.get("zone_id")) if night.get("zone_id") else None
    listed = [(e["id"], e.get("name")) for e in (zone or {}).get("encounters") or []]
    result = [{"id": i, "name": name or f"Boss {i}", **found.get(i, {"kills": 0, "pulls": 0})} for i, name in listed]
    known = {i for i, _ in listed}
    result += [{"id": i, "name": f"Boss {i}", **counts} for i, counts in found.items() if i not in known]
    return result


def set_name(night_id: int, name: Optional[str]) -> dict:
    """A moderator's name for the night (e.g. "Hyjal, group 2"); empty
    goes back to the raid's name."""
    night = require(night_id)
    value = " ".join(str(name or "").split())[:NAME_LIMIT] or None
    db.execute("UPDATE raid_nights SET name = ?, updated_at = ? WHERE id = ?", (value, now_iso(), night["id"]))
    changed(night["id"])
    return require(night["id"])


# --- what the logs say: the raid's start, its last fight, a tag guess ----------

def _timed_reports(night: dict) -> List[dict]:
    """The night's pieces of logs when it has any (a log running on into
    another raid doesn't keep this one going), else its logs."""
    found = [r for r in night["reports"] if r.get("piece")]
    return found or night["reports"]


def first_start(night: dict) -> Optional[datetime]:
    starts = [r["start_ms"] for r in _timed_reports(night) if r["start_ms"]]
    return from_ms(min(starts)) if starts else None


def last_activity_ms(night: dict) -> Optional[int]:
    """The last fight of this raid in any of the night's logs, or, before
    the logs are cut per raid, the last event in them (WarcraftLogs'
    report end, which moves on while a log is live)."""
    ends = [r["end_ms"] for r in _timed_reports(night) if r["end_ms"]]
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
    if dungeon_only(night):
        return None, "Dungeon content, not a raid."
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
    """The night's raid is its pieces' raid, else its reports' most common one."""
    counts: Dict[int, list] = {}
    found = night_pieces(night_id)
    if found:
        for piece in found:
            entry = counts.setdefault(piece["zone_id"], [0, piece["zone_name"]])
            entry[0] += piece["fights"] or 1
        zone_id, (_, zone_name) = max(counts.items(), key=lambda item: item[1][0])
        db.execute("UPDATE raid_nights SET zone_id = ?, zone_name = ? WHERE id = ?",
                   (zone_id, zone_name, int(night_id)))
        return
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


# --- cutting logs per raid -------------------------------------------------------

def cut(info: dict) -> List[dict]:
    """A log's fights (wcl get_report_fights()) as one piece per raid,
    first raid first: [{"zone_id", "zone_name", "start_ms", "end_ms",
    "fights" (boss pulls), "players" (sorted names in any boss pull),
    "kills" ({name: boss kills}), "bosses" ({encounter id: {"kills",
    "pulls"}})}]. Which raid a fight is in comes from
    raids.fight_zones (bosses by raid, trash by in-game map), so a piece's
    end is its raid's last fight. Logs without boss fights have no pieces,
    and dungeon fights none either (raids.is_dungeon)."""
    fights = sorted(info.get("fights") or [], key=lambda f: f.get("start_ms") or 0)
    zones = {fight_id: zone_id for fight_id, zone_id in raids.fight_zones(fights, info.get("zone_id")).items()
             if not raids.is_dungeon(zone_id)}
    names = {z["id"]: z["name"] for z in raids.encounter_zones().values()}
    if info.get("zone_id"):
        names.setdefault(info["zone_id"], info.get("zone_name"))
    found: Dict[int, dict] = {}
    players: Dict[int, Set[str]] = {}
    for fight in fights:
        zone_id = zones.get(fight["id"])
        if zone_id is None:
            continue
        piece = found.setdefault(zone_id, {"zone_id": zone_id, "zone_name": names.get(zone_id),
                                           "start_ms": fight["start_ms"], "end_ms": fight["end_ms"],
                                           "fights": 0, "kills": {}})
        piece["start_ms"] = min(piece["start_ms"], fight["start_ms"])
        piece["end_ms"] = max(piece["end_ms"], fight["end_ms"])
        if not fight.get("encounter_id"):
            continue
        piece["fights"] += 1
        boss = piece.setdefault("bosses", {}).setdefault(str(fight["encounter_id"]), {"kills": 0, "pulls": 0})
        boss["pulls"] += 1
        boss["kills"] += 1 if fight.get("kill") else 0
        players.setdefault(zone_id, set()).update(fight.get("players") or [])
        if fight.get("kill"):
            for name in fight.get("players") or []:
                piece["kills"][name] = piece["kills"].get(name, 0) + 1
    for zone_id, piece in found.items():
        piece["players"] = sorted(players.get(zone_id) or [])
        piece.setdefault("bosses", {})
    return sorted(found.values(), key=lambda p: p["start_ms"])


def _has_dungeon_fights(info: dict) -> bool:
    """Whether a log has fights of dungeon content (left out of its pieces)."""
    fights = info.get("fights") or []
    return any(raids.is_dungeon(z) for z in set(raids.fight_zones(fights, info.get("zone_id")).values()))


def overlap(a: Iterable[str], b: Iterable[str]) -> float:
    """The share of the smaller group that is in the other (0 to 1), names
    compared case-insensitively."""
    first, second = {n.lower() for n in a}, {n.lower() for n in b}
    if not first or not second:
        return 0.0
    return len(first & second) / min(len(first), len(second))


def same_raid_overlap() -> float:
    try:
        value = int(config.RAID_LOG_SAME_RAID_OVERLAP)
    except (TypeError, ValueError, AttributeError):
        value = 50
    return min(100, max(10, value)) / 100


def _night_players(night_id: int, *, besides: str) -> Set[str]:
    names: Set[str] = set()
    for piece in night_pieces(night_id):
        if piece["code"] != besides:
            names.update(piece["players"])
    return names


def _night_for_piece(code: str, piece: dict, home_id: Optional[int]) -> int:
    """Where a new piece goes: the night of the same raid and date it shares
    the most players with (at least RAID_LOG_SAME_RAID_OVERLAP), else the
    log's own night while that has no pieces, else a new night."""
    raid_date = local_date(from_ms(piece["start_ms"]))
    needed = same_raid_overlap()
    best: Optional[Tuple[float, int]] = None
    rows = db.query("SELECT DISTINCT n.id FROM raid_nights n JOIN raid_night_pieces p ON p.night_id = n.id "
                    "WHERE n.site = ? AND n.raid_date = ? AND p.site = ? AND p.zone_id = ?",
                    (_site(), raid_date, _site(), piece["zone_id"]))
    for row in rows:
        share = overlap(piece["players"], _night_players(row["id"], besides=code))
        if share >= needed and (best is None or share > best[0]):
            best = (share, row["id"])
    if best:
        return best[1]
    if home_id is not None and not night_pieces(home_id) and get(home_id) is not None:
        return home_id
    return _new_night(raid_date)


def _place(code: str, info: dict) -> dict:
    """Cuts a log into pieces and stores them: known pieces are updated
    where they are, new ones placed (`_night_for_piece`). The log's own
    night becomes the night of its first piece. Returns {"nights": ids of
    nights that changed, "deleted": nights left empty and deleted}."""
    report = find_report(code)
    if report is None:
        return {"nights": [], "deleted": []}
    home_id = report["night_id"]
    known = {p["zone_id"]: p for p in pieces(code)}
    touched: Set[int] = set()
    now = now_iso()
    deleted = []
    for zone_id, old in known.items():  # dungeon parts cut before they were left out
        if raids.is_dungeon(zone_id):
            db.execute("DELETE FROM raid_night_pieces WHERE site = ? AND code = ? AND zone_id = ?",
                       (_site(), code, zone_id))
            if old["night_id"] is not None and old["night_id"] != home_id:
                gone = _after_report_left(old["night_id"])
                if gone is not None:
                    deleted.append(gone)
                else:
                    touched.add(old["night_id"])
    if "fights" in info:
        db.execute("UPDATE raid_night_reports SET other_content = ? WHERE site = ? AND code = ?",
                   (1 if _has_dungeon_fights(info) else 0, _site(), code))
    for piece in cut(info):
        values = (piece["zone_name"], piece["start_ms"], piece["end_ms"], piece["fights"],
                  json.dumps(piece["players"]), json.dumps(piece["kills"], sort_keys=True),
                  json.dumps(piece["bosses"], sort_keys=True), now)
        if piece["zone_id"] in known:
            db.execute("UPDATE raid_night_pieces SET zone_name = ?, start_ms = ?, end_ms = ?, fights = ?, "
                       "players = ?, kills = ?, bosses = ?, updated_at = ? WHERE site = ? AND code = ? AND zone_id = ?",
                       values + (_site(), code, piece["zone_id"]))
            if known[piece["zone_id"]]["night_id"] is not None:
                touched.add(known[piece["zone_id"]]["night_id"])
            continue
        night_id = _night_for_piece(code, piece, home_id)
        db.execute("INSERT INTO raid_night_pieces (site, code, zone_id, night_id, zone_name, start_ms, end_ms, "
                   "fights, players, kills, bosses, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (_site(), code, piece["zone_id"], night_id) + values)
        touched.add(night_id)
        log.info("Raid log %s: %s placed on raid night %s", code, piece["zone_name"], night_id)
    new_home = _rehome(code)
    if new_home is not None and new_home != home_id:
        touched.add(new_home)
        gone = _after_report_left(home_id)
        if gone is not None:
            deleted.append(gone)
            touched.discard(home_id)
        else:
            touched.add(home_id)
    for night_id in touched:
        _refresh_zone(night_id)
        _touch(night_id)
    return {"nights": sorted(touched), "deleted": deleted}


def _rehome(code: str) -> Optional[int]:
    """Puts a log on the night of its first placed piece; returns that night."""
    placed = [p for p in pieces(code) if p["night_id"] is not None]
    if not placed:
        return None
    db.execute("UPDATE raid_night_reports SET night_id = ? WHERE site = ? AND code = ?",
               (placed[0]["night_id"], _site(), code))
    return placed[0]["night_id"]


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
    placed = _place(code, info) if info.get("fights") else {"nights": [], "deleted": []}
    home = find_report(code)["night_id"]
    for night_id in set(placed["nights"]) | {home}:
        changed(night_id)
    return require(home), True


def update_report(code: str, info: dict) -> dict:
    """Stores what WarcraftLogs says about a report now (its raid and end
    are only known once fights are logged) and, when `info` has its fights,
    cuts it into pieces (`_place`). Returns {"nights": ids of the nights
    that changed, "deleted": nights left empty and deleted}."""
    report = find_report(code)
    if report is None or not info:
        return {"nights": [], "deleted": []}
    db.execute("UPDATE raid_night_reports SET title = COALESCE(?, title), owner = COALESCE(?, owner), "
               "zone_id = COALESCE(?, zone_id), zone_name = COALESCE(?, zone_name), "
               "start_ms = COALESCE(?, start_ms), end_ms = COALESCE(?, end_ms) WHERE site = ? AND code = ?",
               (info.get("title"), info.get("owner"), info.get("zone_id"), info.get("zone_name"),
                info.get("start_ms"), info.get("end_ms"), _site(), code))
    _refresh_zone(report["night_id"])
    _touch(report["night_id"])
    placed = _place(code, info) if "fights" in info else {"nights": [], "deleted": []}
    nights = sorted(set(placed["nights"]) | {find_report(code)["night_id"]})
    for night_id in nights:
        changed(night_id)
    return {"nights": nights, "deleted": placed["deleted"]}


def summary_ref(code: str, zone_id: Optional[int]) -> str:
    """What a raid summary of `zone_id` reads from log `code`: the log's
    part of that raid (wcl_client.part_ref) when the log covers several
    raids or dungeon content too (left out of its pieces), else the whole
    log."""
    zones = {p["zone_id"] for p in pieces(code)}
    report = find_report(code)
    other = bool(report and report.get("other_content"))
    if zone_id and (len(zones) > 1 or other) and int(zone_id) in zones:
        return wcl_client.part_ref(code, zone_id)
    return code


def dungeon_only(night: dict) -> bool:
    """A night holding nothing but dungeon content (raids.is_dungeon): no
    raid part of any log, and its logs' zone a dungeon. It isn't posted in
    the raid-log channel, tagged or finished as a raid."""
    if any(r.get("piece") for r in night.get("reports") or []):
        return False
    zone_id = night.get("zone_id")
    return bool(zone_id) and raids.is_dungeon(zone_id)


def night_of_ref(ref: str) -> Optional[int]:
    """The night a summary's report (a code or part_ref) belongs to."""
    code, zone_id = wcl_client.split_ref(ref)
    if zone_id is not None:
        piece = next((p for p in pieces(code) if p["zone_id"] == zone_id), None)
        if piece is not None:
            return piece["night_id"]
    report = find_report(code)
    return report["night_id"] if report else None


def nights_of(code: str) -> List[int]:
    """Every night a log shows on."""
    ids = [p["night_id"] for p in pieces(code) if p["night_id"] is not None]
    if not ids:
        report = find_report(code)
        ids = [report["night_id"]] if report else []
    return list(dict.fromkeys(ids))


def _delete_night(night_id: int):
    with db.transaction() as conn:
        for table in ("raid_night_players", "attendance_excusals", "raid_night_pieces"):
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


def _piece_on(code: str, night_id: int) -> Optional[dict]:
    return next((p for p in pieces(code) if p["night_id"] == int(night_id)), None)


def move_report(code: str, night_id: Optional[int], *, from_night: Optional[int] = None) -> dict:
    """Moves a log's piece on `from_night` (the log's own night when not
    given) to another night, or to a night of its own (None). A log with
    no pieces moves as a whole. Returns {"night": the night it's on now,
    "from": the night it left, "deleted": that night when it was left empty
    and deleted, else None}."""
    report = find_report(code)
    if report is None:
        raise RaidNightError("That report isn't on any raid night.")
    old_id = int(from_night) if from_night is not None else report["night_id"]
    piece = _piece_on(code, old_id)
    if piece is None and (report["night_id"] != old_id or pieces(code)):
        raise RaidNightError("That log isn't on that raid night.")
    if night_id is None:
        start = from_ms(piece["start_ms"] if piece else report["start_ms"]) or datetime.fromisoformat(report["added_at"])
        target = _new_night(local_date(start))
    else:
        night = require(night_id)
        target = night["id"]
        if target == old_id:
            raise RaidNightError("The log is already on that raid night.")
        if piece is not None:
            if _piece_on(code, target) is not None:
                raise RaidNightError("That log already has a part on that raid night.")
            if night.get("zone_id") and night["zone_id"] != piece["zone_id"]:
                raise RaidNightError(f"That raid night is {night.get('zone_name') or 'another raid'}; this part of "
                                     f"the log is {piece['zone_name'] or 'another raid'}.")
    if piece is None:
        db.execute("UPDATE raid_night_reports SET night_id = ? WHERE site = ? AND code = ?", (target, _site(), code))
    else:
        db.execute("UPDATE raid_night_pieces SET night_id = ? WHERE site = ? AND code = ? AND zone_id = ?",
                   (target, _site(), code, piece["zone_id"]))
        _rehome(code)
    _refresh_zone(target)
    _touch(target)
    deleted = _after_report_left(old_id)
    changed(target)
    changed(old_id)
    return {"night": require(target), "from": old_id, "deleted": deleted}


def remove_report(code: str, *, from_night: Optional[int] = None) -> dict:
    """Removes a log from a night (its own night when not given): only its
    piece there when it has pieces on other nights too (the piece isn't
    placed again), else the whole log. Returns {"from": that night's id,
    "deleted": that night when it was left empty and deleted, else None}."""
    report = find_report(code)
    if report is None:
        raise RaidNightError("That report isn't on any raid night.")
    old_id = int(from_night) if from_night is not None else report["night_id"]
    piece = _piece_on(code, old_id)
    others = [p for p in pieces(code) if p["night_id"] is not None and p["night_id"] != old_id]
    if piece is None and (report["night_id"] != old_id or others):
        raise RaidNightError("That log isn't on that raid night.")
    if piece is not None and others:
        db.execute("UPDATE raid_night_pieces SET night_id = NULL WHERE site = ? AND code = ? AND zone_id = ?",
                   (_site(), code, piece["zone_id"]))
        _rehome(code)
    else:
        with db.transaction() as conn:
            conn.execute("DELETE FROM raid_night_pieces WHERE site = ? AND code = ?", (_site(), code))
            conn.execute("DELETE FROM raid_night_reports WHERE site = ? AND code = ?", (_site(), code))
    deleted = _after_report_left(old_id)
    changed(old_id)
    return {"from": old_id, "deleted": deleted}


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


def piece_kills(night_id: int) -> Dict[str, Dict[str, int]]:
    """{log code: {name: boss kills}} of the night's pieces."""
    return {p["code"]: p["kills"] for p in night_pieces(night_id)}


def merge_kill_counts(per_report: List[Dict[str, int]]) -> Dict[str, int]:
    """Several logs of one raid: a player's kills are the most in any of
    them, not the sum."""
    merged: Dict[str, int] = {}
    for counts in per_report:
        for name, kills in (counts or {}).items():
            merged[name] = max(merged.get(name, 0), int(kills or 0))
    return merged
