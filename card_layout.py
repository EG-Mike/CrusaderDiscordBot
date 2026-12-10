"""
The application card's layout: which sections the review card (and /lookup)
shows, in which order, with which options. Moderators edit it on the
dashboard (Applications, Card layout: webapi/card_layout_api.py);
application_card.py builds the card from it.

The header (portrait, name, status) is always first and the buttons always
last; everything between is a section here. Each section in a layout is
{"id", "show", "divider", "options"}: "divider" draws a line above it.
Stored as one JSON value in the database (meta key LAYOUT_KEY) and
normalised on every read, so a section added in a later version appears with
its defaults and an unknown or malformed entry is dropped instead of
breaking the card.
"""

import json
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import db

log = logging.getLogger("wow-apply-bot.card_layout")

LAYOUT_KEY = "application_card_layout"
TEXT_LIMIT = 100


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    default: object  # bool or str; a saved value must have the same type
    help: str = ""


@dataclass(frozen=True)
class Section:
    id: str
    label: str
    help: str
    show: bool = True
    divider: bool = False
    lookup: bool = True  # also on /lookup (which has no applicant, note or decision)
    options: List[Option] = field(default_factory=list)


SECTIONS: List[Section] = [
    Section("facts", "Facts", "Applicant, main spec and role, offspec, item level and talents.", options=[
        Option("offspec", "Offspec", True),
        Option("talents", "Talent points", True),
        Option("bag_item_level", "Item level with bags", True, "Shown next to the equipped item level when it differs."),
    ]),
    Section("attention", "Worth a look",
            "Earlier denials, the guild's minimums, empty slots, missing enchants, empty sockets, another ruleset."),
    Section("stats", "Role statistics", "The character statistics that matter for the role (e.g. hit, crit, "
            "spell power).", divider=True),
    Section("professions", "Professions", "Primary professions with their skill."),
    Section("kills", "Boss kills (Blizzard)", "The achievement statistics picked on the Card statistics page, e.g. "
            "raid boss kills, one line per raid."),
    Section("parses", "WarcraftLogs parses",
            "Parses in the raids that count: healing for healers, damage for everyone else.", options=[
                Option("per_boss", "Each boss", True, "A line with the best parse per boss under each raid."),
                Option("median", "Median parse", True),
                Option("link", "Link to the WarcraftLogs profile", True),
            ]),
    Section("gear", "Gear", "Every equipped item with its item level, linked to its tooltip page. Gets the "
            "room the rest of the card leaves.", options=[
                Option("details", "Enchants, gems and sets", True, "A small line under each item."),
                Option("title", "Heading", "Gear"),
            ]),
    Section("note", "Note", "The applicant's note, as a quote.", divider=True, lookup=False),
    Section("screenshots", "Screenshots", "The applicant's screenshots as a gallery.", lookup=False),
    Section("decision", "Decision", "Who decided what and what the bot did, or how to decide.", divider=True,
            lookup=False),
]
BY_ID: Dict[str, Section] = {s.id: s for s in SECTIONS}


def default() -> List[dict]:
    return [{"id": s.id, "show": s.show, "divider": s.divider, "options": {o.key: o.default for o in s.options}}
            for s in SECTIONS]


def normalise(raw) -> List[dict]:
    """A valid layout from anything: known sections once each, in the given
    order, options of the right type; sections missing from `raw` are added
    after the others with their defaults."""
    result, seen = [], set()
    for entry in raw if isinstance(raw, list) else []:
        section = BY_ID.get(entry.get("id")) if isinstance(entry, dict) else None
        if section is None or section.id in seen:
            continue
        seen.add(section.id)
        given = entry.get("options") if isinstance(entry.get("options"), dict) else {}
        options = {}
        for option in section.options:
            value = given.get(option.key, option.default)
            if type(value) is not type(option.default):
                value = option.default
            options[option.key] = value.strip()[:TEXT_LIMIT] if isinstance(value, str) else value
        result.append({"id": section.id,
                       "show": entry.get("show") if isinstance(entry.get("show"), bool) else section.show,
                       "divider": entry.get("divider") if isinstance(entry.get("divider"), bool) else section.divider,
                       "options": options})
    result.extend(e for e in default() if e["id"] not in seen)
    return result


def validate(raw) -> List[dict]:
    """A layout sent by the dashboard: like normalise, but refuses what isn't one."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("The layout must be a list of sections.")
    for entry in raw:
        if not isinstance(entry, dict) or entry.get("id") not in BY_ID:
            raise ValueError("The layout has a section the bot doesn't know. Reload the page.")
        for key in ("show", "divider"):
            if key in entry and not isinstance(entry[key], bool):
                raise ValueError(f"'{key}' must be true or false.")
        for key, value in (entry.get("options") or {}).items():
            option = next((o for o in BY_ID[entry["id"]].options if o.key == key), None)
            if option is None or type(value) is not type(option.default):
                raise ValueError(f"{BY_ID[entry['id']].label}: '{key}' isn't a valid option.")
            if isinstance(value, str) and len(value) > TEXT_LIMIT:
                raise ValueError(f"{BY_ID[entry['id']].label}: {option.label} is longer than {TEXT_LIMIT} characters.")
    return normalise(raw)


def current() -> List[dict]:
    """The saved layout, or the default (also when the database can't be read)."""
    if not db.exists():
        return default()  # nothing saved, and don't create a database just to find that out
    try:
        raw = db.get_meta(LAYOUT_KEY)
    except Exception:
        log.exception("Couldn't read the application card layout; using the default")
        return default()
    if not raw:
        return default()
    try:
        return normalise(json.loads(raw))
    except ValueError:
        log.warning("The saved application card layout isn't valid JSON; using the default")
        return default()


def save(layout: Optional[List[dict]]) -> List[dict]:
    """Stores a layout (None: back to the default) and returns what's stored."""
    value = default() if layout is None else validate(layout)
    db.set_meta(LAYOUT_KEY, json.dumps(value))
    return value


def describe() -> List[dict]:
    """The sections and their options for the dashboard's editor."""
    return [{"id": s.id, "label": s.label, "help": s.help, "lookup": s.lookup,
             "options": [{"key": o.key, "label": o.label, "help": o.help, "default": o.default,
                          "kind": "bool" if isinstance(o.default, bool) else "text"} for o in s.options]}
            for s in SECTIONS]
