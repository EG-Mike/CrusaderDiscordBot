"""
The raid night message in the raid-log channel (cogs/raid_logs.py): one
message per raid night, built from the stored night by plain functions, in
a layout moderators pick on the dashboard (Raids, Message layout:
webapi/raid_layout_api.py), like the application card (card_layout.py).

The header (the night's name or raid, and the date and time it started) is
always first and the buttons always last; everything between is a section
of LAYOUT. Players and bosses come from the night's logs as they're read
(raid_nights.seen_players / bosses), so they show up once the first boss is
pulled: an empty live log has nobody in it yet.

Discord Components V2: one container whose accent colour shows the status,
text blocks with optional lines between them, and an action row.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional, Set, Tuple

import discord

import config
import raid_nights
from card_layout import Layout, Option, Section

LAYOUT_KEY = "raid_night_message_layout"
TEXT_LIMIT = 3800  # Discord allows 4000 characters of text per message; leave room for the header

KIND_SHOWN = {"untagged": "🟡 Untagged", "main": "🛡️ Main raid", "alt": "🎲 Alt raid", "other": "📦 Other"}
STATUS_COLOURS = {"open": 0xF1C40F, "processed": 0x2ECC71, "closed": 0x607D8B}

SECTIONS: List[Section] = [
    Section("status", "Tag and status", "The tag (main, alt, other) and what happens next: waiting for a tag, "
            "finishes on its own, finished by whom."),
    Section("suggestion", "Suggested tag", "The bot's guess while the raid isn't tagged yet (only when tag "
            "suggestions are on)."),
    Section("times", "Times", "The last fight and whether the raid looks over.", options=[
        Option("duration", "Duration", True, "How long the raid took, from the first to the last fight."),
    ]),
    Section("bosses", "Bosses", "The raid's bosses: killed, or how often they were pulled.", divider=True, options=[
        Option("pulls", "Pulls", True, "How many times each boss was pulled, when it took more than one."),
        Option("unkilled", "Bosses not killed", True, "Also list the bosses that weren't killed (yet)."),
    ]),
    Section("players", "Players", "Who is in the logs' boss fights. Appears with the first boss pull: an empty "
            "live log has nobody in it yet.", options=[
        Option("style", "Show", "names", choices=(("names", "Names"), ("count", "Only how many"))),
        Option("order", "Order", "name", choices=(("name", "By name"), ("kills", "Most boss kills first"))),
        Option("kills", "Boss kills per player", False),
        Option("class_icons", "Class icons", True, "For characters on the guild roster."),
        Option("unlinked", "Mark unlinked characters", False,
               "A small mark after characters nobody has linked (they don't count for attendance)."),
        Option("title", "Heading", "Players"),
    ]),
    Section("logs", "Logs", "The WarcraftLogs logs of this raid, linked.", divider=True, options=[
        Option("owner", "Who logs it", True),
        Option("start", "When it started", True),
    ]),
    Section("summary", "Raid summary", "A link to the raid summary once it's posted."),
]

LAYOUT = Layout(LAYOUT_KEY, SECTIONS, "raid night message")


@dataclass
class Context:
    """What the texts need besides the night: class icons by character
    name (lowercased), the linked characters' names (lowercased), and
    whether tag suggestions are shown."""
    class_icons: Dict[str, str] = field(default_factory=dict)
    linked: Set[str] = field(default_factory=set)
    suggestion: Optional[Tuple[Optional[str], str]] = None


def _local(value) -> Optional[datetime]:
    """A stored time (ms since 1970, or ISO text) in the guild's time zone."""
    if not value:
        return None
    moment = raid_nights.from_ms(value) if isinstance(value, int) else datetime.fromisoformat(value)
    return moment.astimezone(raid_nights.guild_timezone())


def _duration(ms: int) -> str:
    minutes = max(0, ms) // 60000
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def accent(night: dict) -> int:
    return STATUS_COLOURS.get(night["status"], 0x5865F2)


def header(night: dict) -> str:
    """The name (or raid) and when it started: the date of the raid (its
    evening, also past midnight) and the first log's start."""
    title = night.get("name") or night.get("zone_name") or "Raid night"
    lines = [f"### 🪵 {discord.utils.escape_markdown(title)}"]
    day = datetime.strptime(night["raid_date"], "%Y-%m-%d")
    when = day.strftime("%A %d %B %Y")
    start = raid_nights.first_start(night)
    if start is not None:
        when += f" · started {start.astimezone(raid_nights.guild_timezone()).strftime('%H:%M')}"
    if night.get("name") and night.get("zone_name"):
        when = f"{night['zone_name']} · {when}"
    lines.append(f"📅 {when}")
    return "\n".join(lines)


def status_block(night: dict) -> str:
    cutoff = raid_nights.cutoff_text()
    tag = KIND_SHOWN.get(night["kind"], night["kind"])
    if night["kind"] != "untagged" and night.get("tagged_by") == raid_nights.BOT_TAGGER:
        tag += " (by the bot)"
    if night["status"] == "processed":
        when = _local(night.get("processed_at"))
        state = f"✅ Finished by {night.get('processed_by') or 'the bot'}" + (
            f", {when.strftime('%d %b %H:%M')}" if when else "")
    elif night["status"] == "closed":
        state = f"🔒 Closed at the {cutoff} cutoff (not tagged for a raid)"
    elif night["kind"] == "untagged":
        state = "Waiting for a tag"
    elif night["kind"] == "other":
        state = f"Closes at {cutoff}"
    elif config.RAID_LOG_FINISH_WHEN_OVER and int(config.RAID_LOG_IDLE_MINUTES or 0) > 0:
        state = f"Finishes on its own when it's over, at {cutoff} at the latest"
    else:
        state = f"Finishes on its own at {cutoff}"
    return f"**{tag}** · {state}"


def suggestion_block(night: dict, ctx: Context) -> Optional[str]:
    if night["kind"] != "untagged" or night["status"] != "open" or not ctx.suggestion:
        return None
    kind, why = ctx.suggestion
    return f"💡 Suggested: **{KIND_SHOWN[kind]}**. {why}" if kind else f"💡 {why}"


def times_block(night: dict, options: dict) -> Optional[str]:
    last_ms = raid_nights.last_activity_ms(night)
    start = raid_nights.first_start(night)
    if not last_ms or not night.get("zone_id"):
        return None  # no fights yet
    parts = [f"Last fight {_local(last_ms).strftime('%H:%M')}"]
    if options.get("duration") and start is not None:
        parts.append(_duration(last_ms - int(start.timestamp() * 1000)))
    if night.get("ended_ms"):
        parts.append("raid looks over")
    return "⏱️ " + " · ".join(parts)


def bosses_block(night: dict, options: dict) -> Optional[str]:
    found = raid_nights.bosses(night)
    if not any(b["pulls"] for b in found):
        return None
    killed = sum(1 for b in found if b["kills"])
    lines = [f"**Bosses** {killed}/{len(found)}"]
    for boss in found:
        if boss["kills"]:
            extra = f" ({boss['pulls']} pulls)" if options.get("pulls") and boss["pulls"] > 1 else ""
            lines.append(f"✅ {boss['name']}{extra}")
        elif boss["pulls"]:
            lines.append(f"❌ {boss['name']}" + (f" ({boss['pulls']} pulls)" if options.get("pulls") else ""))
        elif options.get("unkilled"):
            lines.append(f"▫️ {boss['name']}")
    return "\n".join(lines)


def players_block(night: dict, options: dict, ctx: Context) -> Optional[str]:
    seen = raid_nights.seen_players(night)
    if not seen:
        return None
    title = (options.get("title") or "").strip()
    heading = f"👥 **{discord.utils.escape_markdown(title)}** ({len(seen)})" if title else f"👥 {len(seen)} players"
    if options.get("style") == "count":
        return heading
    if options.get("order") == "kills":
        names = sorted(seen, key=lambda n: (-seen[n], n.lower()))
    else:
        names = sorted(seen, key=str.lower)
    shown = []
    for name in names:
        text = discord.utils.escape_markdown(name)
        icon = ctx.class_icons.get(name.lower()) if options.get("class_icons") else ""
        if icon:
            text = f"{icon} {text}"
        if options.get("kills"):
            text += f" ({seen[name]})"
        if options.get("unlinked") and name.lower() not in ctx.linked:
            text += " ⚠️"
        shown.append(text)
    return f"{heading}\n" + " · ".join(shown)


def logs_block(night: dict, options: dict) -> Optional[str]:
    lines = []
    for report in night["reports"]:
        title = report.get("title") or report["code"]
        parts = [f"[{discord.utils.escape_markdown(title)}]({report['url']})"]
        if options.get("owner") and report.get("owner"):
            parts.append(f"logged by {discord.utils.escape_markdown(report['owner'])}")
        started = _local(report.get("log_start_ms") or report.get("start_ms"))
        if options.get("start") and started:
            parts.append(f"started {started.strftime('%H:%M')}")
        if report.get("split"):
            parts.append(f"{report.get('zone_name') or 'this raid'} part only")
        lines.append("• " + " · ".join(parts))
    return "\n".join(lines) if lines else None


def summary_block(night: dict) -> Optional[str]:
    return f"📝 [Raid summary]({night['summary_url']})" if night.get("summary_url") else None


def section_texts(night: dict, layout: List[dict], ctx: Optional[Context] = None) -> List[Tuple[dict, str]]:
    """[(layout entry, text)] of the sections shown that have something to
    say, in the layout's order; cut to what fits a message."""
    ctx = ctx or Context()
    renderers: Dict[str, Callable[[dict], Optional[str]]] = {
        "status": lambda o: status_block(night),
        "suggestion": lambda o: suggestion_block(night, ctx),
        "times": lambda o: times_block(night, o),
        "bosses": lambda o: bosses_block(night, o),
        "players": lambda o: players_block(night, o, ctx),
        "logs": lambda o: logs_block(night, o),
        "summary": lambda o: summary_block(night),
    }
    result, used = [], len(header(night))
    for entry in layout:
        if not entry["show"] or entry["id"] not in renderers:
            continue
        text = renderers[entry["id"]](entry["options"])
        if not text:
            continue
        room = TEXT_LIMIT - used
        if room <= 40:
            break
        if len(text) > room:
            text = text[:room - 2].rsplit(" ", 1)[0] + " …"
        used += len(text)
        result.append((entry, text))
    return result


def build(night: dict, buttons: List[discord.ui.Item], *, ctx: Optional[Context] = None,
          layout: Optional[List[dict]] = None) -> discord.ui.LayoutView:
    """The message as a LayoutView: the container laid out by `layout`
    (default: the saved one), then `buttons` in one row."""
    container = discord.ui.Container(accent_color=discord.Color(accent(night)))
    container.add_item(discord.ui.TextDisplay(header(night)))
    for entry, text in section_texts(night, layout or LAYOUT.current(), ctx):
        if entry["divider"]:
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
        container.add_item(discord.ui.TextDisplay(text))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    if buttons:
        view.add_item(discord.ui.ActionRow(*buttons))
    return view
