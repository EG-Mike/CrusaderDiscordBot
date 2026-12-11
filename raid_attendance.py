"""
Attendance for the Regular role, from raid nights (raid_nights.py).

Counted over the ATTENDANCE_WINDOW most recent evenings with a finished
main raid; several main raids of one evening (Onyxia with everyone, then
two Hyjal groups) count as one (raid_nights.main_window). A member
attended an evening when one of their characters was in at least
ATTENDANCE_MIN_KILLS_PER_LOG of the boss kills of one of its main raids,
or when a moderator excused them for one of them. Who is who comes from the guild roster's links (roster.py:
`/character` in Discord, the Roster page): every character a member has
linked counts, so raiding on an alt counts too. A member without linked
characters is matched by their server nickname instead, and flagged, since
that guess is easy to get wrong.

Tracked: members with the Fresh or Regular role, except moderators (the
moderator role). Members left out for a while (holiday, a break) are
listed apart; when they're taken back in, every main raid they missed in
the meantime is excused, so nobody drops a category for a break that was
agreed. This replaces the old fixed "assumed attended" number.

Plain data and rules: cogs/attendance.py (the overview in Discord) and
webapi/raids_api.py (the Attendance page) use the same `overview()`.
Counting costs no WarcraftLogs requests: players are stored on the night
when it's finished.
"""

import re
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Set

import config
import db
import raid_nights
import roster

CATEGORIES = ("promote", "demote", "watch_promote", "watch_demote", "regular", "fresh")
_NAME_TAG_RE = re.compile(r"^<[^>]+>\s*")


def strip_name_tag(name: str) -> str:
    """"<R> Moffel" -> "Moffel" (see name_tags.py)."""
    return _NAME_TAG_RE.sub("", name or "").strip()


# --- excusals and exclusions ------------------------------------------------------

def excusals(night_ids: Iterable[int]) -> Dict[int, Dict[int, dict]]:
    """{night id: {discord id: {reason, by_name, at}}}"""
    ids = [int(i) for i in night_ids]
    found: Dict[int, Dict[int, dict]] = {i: {} for i in ids}
    if not ids:
        return found
    marks = ",".join("?" * len(ids))
    for r in db.query(f"SELECT * FROM attendance_excusals WHERE night_id IN ({marks})", ids):
        found[r["night_id"]][r["discord_id"]] = dict(r)
    return found


def evening_excusals(evenings: List[dict]) -> Dict[int, Dict[int, dict]]:
    """{evening id: {discord id: excusal}}: an excusal for any main raid of
    the evening counts for the evening."""
    by_night = excusals(i for e in evenings for i in e.get("night_ids") or [e["id"]])
    found: Dict[int, Dict[int, dict]] = {}
    for e in evenings:
        merged: Dict[int, dict] = {}
        for night_id in e.get("night_ids") or [e["id"]]:
            for discord_id, excusal in (by_night.get(night_id) or {}).items():
                merged.setdefault(discord_id, excusal)
        found[e["id"]] = merged
    return found


def excuse(night_id: int, discord_id: int, *, reason: str, by: str):
    night = raid_nights.require(night_id)
    if night["kind"] != "main":
        raise raid_nights.RaidNightError("Only main raids count for attendance.")
    db.execute("INSERT OR REPLACE INTO attendance_excusals (night_id, discord_id, reason, by_name, at) "
               "VALUES (?, ?, ?, ?, ?)", (night["id"], int(discord_id), (reason or "").strip()[:200] or None, by,
                                          raid_nights.now_iso()))
    raid_nights.changed(night["id"])


def unexcuse(night_id: int, discord_id: int):
    """Takes back an excusal for a main raid, and for the other main raids
    of the same evening (they count as one)."""
    night = raid_nights.get(night_id)
    ids = [int(night_id)]
    if night is not None:
        ids += [i for i in raid_nights.main_nights_on(night["raid_date"]) if i != night["id"]]
    marks = ",".join("?" * len(ids))
    cursor = db.execute(f"DELETE FROM attendance_excusals WHERE discord_id = ? AND night_id IN ({marks})",
                        [int(discord_id)] + ids)
    if not cursor.rowcount:
        raise raid_nights.RaidNightError("That member wasn't excused for that raid.")
    raid_nights.changed(int(night_id))


def exclusions() -> Dict[int, dict]:
    """{discord id: {reason, by_name, since}}"""
    return {r["discord_id"]: dict(r) for r in db.query("SELECT * FROM attendance_exclusions")}


def exclude(discord_id: int, *, reason: str, by: str):
    if int(discord_id) in exclusions():
        raise raid_nights.RaidNightError("That member is already left out of attendance.")
    db.execute("INSERT INTO attendance_exclusions (discord_id, reason, by_name, since) VALUES (?, ?, ?, ?)",
               (int(discord_id), (reason or "").strip()[:200] or None, by, raid_nights.now_iso()))
    raid_nights.changed(None)


def include(discord_id: int, *, by: str) -> int:
    """Takes a member back into attendance and excuses them for every main
    raid finished while they were left out. Returns how many."""
    found = exclusions().get(int(discord_id))
    if found is None:
        raise raid_nights.RaidNightError("That member isn't left out of attendance.")
    since = datetime.fromisoformat(found["since"])
    reason = "Left out of attendance" + (f": {found['reason']}" if found.get("reason") else "")
    nights = [n for n in raid_nights.recent(500, kind="main", status="processed")
              if n["processed_at"] and datetime.fromisoformat(n["processed_at"]) > since]
    now = raid_nights.now_iso()
    with db.transaction() as conn:
        conn.executemany("INSERT OR IGNORE INTO attendance_excusals (night_id, discord_id, reason, by_name, at) "
                         "VALUES (?, ?, ?, ?, ?)", [(n["id"], int(discord_id), reason[:200], by, now) for n in nights])
        conn.execute("DELETE FROM attendance_exclusions WHERE discord_id = ?", (int(discord_id),))
    raid_nights.changed(None)
    return len(nights)


# --- who is who -------------------------------------------------------------------

def tracked_member(member) -> Optional[dict]:
    """A Discord member as attendance sees them, or None when they aren't
    tracked (a bot, a moderator, or neither Fresh nor Regular)."""
    if getattr(member, "bot", False):
        return None
    role_ids = {r.id for r in getattr(member, "roles", [])}
    if config.MOD_ROLE_ID and config.MOD_ROLE_ID in role_ids:
        return None
    is_regular = bool(config.REGULAR_ROLE_ID) and config.REGULAR_ROLE_ID in role_ids
    is_fresh = bool(config.FRESH_ROLE_ID) and config.FRESH_ROLE_ID in role_ids
    if not (is_regular or is_fresh):
        return None
    avatar = getattr(member, "display_avatar", None)
    return {"id": member.id, "name": member.display_name, "regular": is_regular,
            "avatar_url": str(avatar.url) if avatar is not None else None}


def tracked_members(guild) -> List[dict]:
    return [m for m in (tracked_member(member) for member in getattr(guild, "members", [])) if m]


def _character_names(characters: Iterable[dict]) -> Dict[int, List[dict]]:
    """{discord id: [{"name": shown name, "lower", "is_main"}]}, mains first."""
    found: Dict[int, List[dict]] = {}
    for c in characters:
        if not c.get("discord_id"):
            continue
        name = roster.display_name(c)
        found.setdefault(c["discord_id"], []).append({"name": name, "lower": name.lower(),
                                                       "is_main": bool(c.get("is_main"))})
    for names in found.values():
        names.sort(key=lambda n: (not n["is_main"], n["lower"]))
    return found


def alt_links() -> Dict[str, str]:
    """{character name lowercased: the member's main's name} for every
    linked character, so a raid on an alt counts as its main's."""
    links: Dict[str, str] = {}
    for names in _character_names(roster.characters()).values():
        main = names[0]["name"]
        for n in names:
            links[n["lower"]] = main
    return links


# --- the overview -------------------------------------------------------------------

def compute(members: List[dict], characters: Iterable[dict], nights: List[dict],
            players_by_night: Dict[int, Dict[str, int]], excused: Dict[int, Dict[int, dict]],
            excluded: Dict[int, dict], *, min_attended: int, min_kills: int) -> dict:
    """The attendance of `members` (tracked_member dicts) over `nights`
    (oldest first). Each member gets per night "present", "excused" or
    "absent", their count, and a category:

      promote        Fresh, enough raids for Regular
      watch_promote  Fresh, would have enough with the next raid
      fresh          Fresh, not close yet
      demote         Regular, too few raids
      watch_demote   Regular, would drop below with the next raid missed
      regular        Regular, fine
    """
    names_by_member = _character_names(characters)
    present_by_night = {
        night["id"]: {name.lower() for name, kills in (players_by_night.get(night["id"]) or {}).items()
                      if kills >= max(1, min_kills)}
        for night in nights}
    claimed: Set[str] = set()
    rows, left_out = [], []
    for member in members:
        names = names_by_member.get(member["id"])
        linked = bool(names)
        if not linked:
            nickname = strip_name_tag(member["name"])
            names = [{"name": nickname, "lower": nickname.lower(), "is_main": True}] if nickname else []
        lowered = {n["lower"] for n in names}
        claimed |= lowered
        if member["id"] in excluded:
            left_out.append({**member, "characters": [n["name"] for n in names], "linked": linked,
                             "reason": excluded[member["id"]].get("reason"),
                             "since": excluded[member["id"]].get("since"),
                             "by": excluded[member["id"]].get("by_name")})
            continue
        states = []
        for night in nights:
            if lowered & present_by_night[night["id"]]:
                states.append("present")
            elif member["id"] in (excused.get(night["id"]) or {}):
                states.append("excused")
            else:
                states.append("absent")
        attended = sum(1 for s in states if s != "absent")
        without_oldest = sum(1 for s in states[1:] if s != "absent")
        meets = attended >= min_attended
        if member["regular"]:
            category = "demote" if not meets else ("watch_demote" if without_oldest < min_attended else "regular")
        else:
            category = "promote" if meets else (
                "watch_promote" if without_oldest + 1 >= min_attended else "fresh")
        rows.append({**member, "characters": [n["name"] for n in names], "linked": linked, "nights": states,
                     "attended": attended, "category": category})
    rows.sort(key=lambda r: (CATEGORIES.index(r["category"]), -r["attended"], r["name"].lower()))
    unmatched: Dict[str, int] = {}
    shown: Dict[str, str] = {}
    for night in nights:
        for name, kills in (players_by_night.get(night["id"]) or {}).items():
            if kills >= max(1, min_kills) and name.lower() not in claimed:
                unmatched[name.lower()] = unmatched.get(name.lower(), 0) + 1
                shown[name.lower()] = name
    return {
        "members": rows,
        "excluded": sorted(left_out, key=lambda r: r["name"].lower()),
        "unmatched": sorted(({"name": shown[k], "raids": v} for k, v in unmatched.items()),
                            key=lambda r: (-r["raids"], r["name"].lower())),
    }


def overview(guild) -> dict:
    """Everything the overview shows, from the database and the server's
    members (no WarcraftLogs requests)."""
    window = int(config.ATTENDANCE_WINDOW or 0)
    nights = raid_nights.main_window(window)
    players_by_night = raid_nights.evening_players(nights)
    result = compute(tracked_members(guild), roster.characters(), nights, players_by_night,
                     evening_excusals(nights), exclusions(), min_attended=int(config.ATTENDANCE_MIN_ATTENDED or 0),
                     min_kills=int(config.ATTENDANCE_MIN_KILLS_PER_LOG or 1))
    result["nights"] = [{"id": n["id"], "night_ids": n["night_ids"], "raid_date": n["raid_date"],
                         "zone_name": n["zone_name"], "label": raid_nights.label(n),
                         "players": len(players_by_night.get(n["id"]) or {})}
                        for n in nights]
    result["window"] = window
    result["min_attended"] = int(config.ATTENDANCE_MIN_ATTENDED or 0)
    result["min_kills"] = int(config.ATTENDANCE_MIN_KILLS_PER_LOG or 1)
    return result
