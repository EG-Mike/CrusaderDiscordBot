"""
The guild's raid records for the dashboard's Records page: what raid
summaries (cogs/raid_summary.py) keep across raids, laid out per raid.

Records are stored by the summary cog (RaidSummaryCog.records()):
  encounters  {encounter id: {first_seen_report/date, fastest_ms/report/date}}
  clears      {raid name: {fastest_ms, fastest_report, fastest_date}}
  parses      {encounter id: {character: {best_percent, report_code, date}}}
  buffs       {raid name: {ability: {best_uptime_pct, report_code, date}}}
  tier_stats  {raid name: {stat key: {value, name (since this page), report_code, date}}}

`overview` joins them with the raids (raids.all_tiers(): bosses and
names come from WarcraftLogs), newest-counted raid first. Records of
raids that no longer count (e.g. TBC's, kept from before WoW Forever)
are grouped as older raids, with their bosses named when WarcraftLogs
still knows them.
"""

from typing import Dict, List, Optional

import raids
import roster
import wcl_client

# Raid statistics a summary keeps a record of: key -> (label, unit, best is "high"/"low").
STATS = {
    "damage_done": ("Damage done", "damage", "high"),
    "healing_done": ("Healing done", "healing", "high"),
    "activity_pct": ("Activity", "percent", "high"),
    "potions_used": ("Potions used", "count", "high"),
    "interrupts": ("Interrupts", "count", "high"),
    "dispels": ("Dispels", "count", "high"),
    "overheal_pct_lowest": ("Least overhealing", "percent", "low"),
    "most_deaths": ("Most deaths", "count", "high"),
}


def _link(report: Optional[str]) -> Optional[str]:
    return wcl_client.report_url(report) if report else None


def _kill(encounter_id: int, name: str, entry: dict) -> dict:
    return {
        "encounter_id": encounter_id, "name": name,
        "first_kill_date": entry.get("first_seen_date"), "first_kill_url": _link(entry.get("first_seen_report")),
        "fastest_ms": entry.get("fastest_ms"), "fastest_date": entry.get("fastest_date"),
        "fastest_url": _link(entry.get("fastest_report")),
    }


def _parses(entries: dict) -> List[dict]:
    rows = [{"name": name, "percent": e.get("best_percent"), "date": e.get("date"), "url": _link(e.get("report_code"))}
            for name, e in (entries or {}).items() if isinstance(e, dict) and e.get("best_percent") is not None]
    rows.sort(key=lambda r: (-r["percent"], r["name"]))
    return rows


def _stats(entries: dict) -> List[dict]:
    rows = []
    for key, entry in (entries or {}).items():
        if not isinstance(entry, dict) or entry.get("value") is None:
            continue
        label, unit, best = STATS.get(key, (key.replace("_", " ").capitalize(), "count", "high"))
        rows.append({"key": key, "label": label, "unit": unit, "best": best, "value": entry["value"],
                     "name": entry.get("name"), "date": entry.get("date"), "url": _link(entry.get("report_code"))})
    order = list(STATS)
    rows.sort(key=lambda r: order.index(r["key"]) if r["key"] in order else len(order))
    return rows


def _uptimes(entries: dict) -> List[dict]:
    rows = [{"ability": ability, "percent": e.get("best_uptime_pct"), "date": e.get("date"),
             "url": _link(e.get("report_code"))}
            for ability, e in (entries or {}).items() if isinstance(e, dict) and e.get("best_uptime_pct") is not None]
    rows.sort(key=lambda r: r["ability"])
    return rows


def _raid(name: str, zone_id: Optional[int], bosses: Dict[str, int], records: dict, counted: bool) -> dict:
    kills, parses = [], []
    for boss, encounter_id in bosses.items():
        entry = records["encounters"].get(str(encounter_id)) or {}
        kills.append(_kill(encounter_id, boss, entry))
        rows = _parses(records["parses"].get(str(encounter_id)))
        if rows:
            parses.append({"encounter_id": encounter_id, "name": boss, "rows": rows})
    clear = records["clears"].get(name) or {}
    return {
        "name": name, "zone_id": zone_id, "counted": counted,
        "clear": ({"fastest_ms": clear.get("fastest_ms"), "date": clear.get("fastest_date"),
                   "url": _link(clear.get("fastest_report"))} if clear.get("fastest_ms") is not None else None),
        "bosses": kills, "parses": parses,
        "stats": _stats(records["tier_stats"].get(name)),
        "uptimes": _uptimes(records["buffs"].get(name)),
    }


def _has_any(raid: dict) -> bool:
    return bool(raid["clear"] or raid["parses"] or raid["stats"] or raid["uptimes"]
                or any(b["first_kill_date"] or b["fastest_ms"] is not None for b in raid["bosses"]))


def overview(records: dict) -> dict:
    """{"raids": [...counted raids, then older raids with records]}."""
    tiers = raids.all_tiers()
    out = [_raid(t["name"], t["zone_id"], t["bosses"], records, True) for t in tiers]
    known_names = {t["name"] for t in tiers}
    known_encounters = {str(e) for t in tiers for e in t["bosses"].values()}

    # Older raids: by name from the per-raid records, bosses from the
    # encounter records nobody above claimed, grouped by their WarcraftLogs zone.
    zones_of = raids.encounter_zones()
    names_of = {int(e["id"]): e["name"] for z in raids.zones() for e in z.get("encounters") or []}
    older: Dict[str, dict] = {}
    leftover = (set(records["encounters"]) | set(records["parses"])) - known_encounters
    for encounter in sorted(leftover, key=lambda e: int(e) if e.isdigit() else 0):
        eid = int(encounter) if encounter.isdigit() else 0
        zone = zones_of.get(eid)
        raid_name = zone["name"] if zone else "Other bosses"
        older.setdefault(raid_name, {"zone_id": zone["id"] if zone else None, "bosses": {}})
        older[raid_name]["bosses"][names_of.get(eid, f"Boss {eid}")] = eid
    for name in set(records["clears"]) | set(records["tier_stats"]) | set(records["buffs"]):
        if name not in known_names:
            older.setdefault(name, {"zone_id": None, "bosses": {}})
    for name in sorted(older):
        raid = _raid(name, older[name]["zone_id"], older[name]["bosses"], records, False)
        if _has_any(raid):
            out.append(raid)
    return {"raids": out, "classes": _classes(out)}


def _classes(out: List[dict]) -> Dict[str, int]:
    """{character name: class id} for the names on the page that the roster knows."""
    names = {r["name"] for raid in out for p in raid["parses"] for r in p["rows"]}
    names |= {s["name"] for raid in out for s in raid["stats"] if s.get("name")}
    known = {}
    for c in roster.characters():
        if c.get("class_id"):
            for label in (roster.display_name(c), c.get("name")):
                if label:
                    known.setdefault(label.lower(), c["class_id"])
    return {n: known[n.lower()] for n in names if n and n.lower() in known}
