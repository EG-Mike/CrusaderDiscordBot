"""
The application's review card in Discord: a stored application record
(applications.py) as a Components V2 layout. Plain functions, so the card
can be built (and tested) without the cog; cogs/apply.py wires the buttons.
/lookup shows a character with the same parts (lookup_view), minus what
belongs to an application.

The layout (card_layout.py, the dashboard's Card layout page) decides which
sections are shown, in which order and with which options; the header is
always first and the buttons last. The sections:
  header      the character's portrait (Blizzard, or the applicant's Discord
              avatar), name, class/level/guild and a status line
  facts       applicant, main spec and role, offspec, item level, talents
  attention   everything worth a reviewer's look in one list: earlier
              denials, the guild's minimums, empty slots, missing enchants,
              empty sockets, another ruleset
  stats       the statistics that matter for the role
  professions primary professions
  kills       the achievement statistics moderators chose (card_stats.py),
              e.g. raid boss kills, one line per instance
  gear        item level first, linked names, enchants and gems below
  parses      WarcraftLogs parses per raid (raids.character_parses)
  note        the applicant's note as a quote
  screenshots the applicant's screenshots as a gallery
  decision    who decided what and what the bot did, or how to decide
  buttons     only what fits the status, plus "Open on dashboard"

The accent colour shows the status: the class colour while pending, green
when approved, red when denied. Applications from before Blizzard's data
(no "gear") or before the WarcraftLogs rework (no "parses") show their
stored text blocks instead.

Discord allows 4000 characters of text per message; the gear list gets
what the rest of the card leaves (gear_lines with a limit).
"""

import time
from typing import Callable, Dict, List, Optional, Tuple

import discord

import applications
import card_layout
import card_stats
import config
import gear
import icons

CARD_TEXT_LIMIT = 3900   # Discord's 4000, with a little room to spare
MIN_GEAR_TEXT = 600      # the gear list always gets at least this much
NOTE_LIMIT = 1024
APPROVED_COLOR = 0x3BA55D
DENIED_COLOR = 0xED4245
NEUTRAL_COLOR = 0x2B2D31
STATUS_LINES = {"pending": "🟡 **Waiting for review**", "approved": "✅ **Approved**", "denied": "❌ **Denied**"}


def icon_key(kind: str, game_id) -> str:
    """Key of an emoji in a record's "icons" ({"item:123": "<:name:id>", ...})."""
    return f"{kind}:{game_id}"


def _clip(text: str, limit: int, more: str) -> str:
    """Cuts at a line break so a line isn't split."""
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, max(0, limit - len(more) - 2))
    return text[:cut if cut > 0 else max(0, limit - len(more) - 2)] + "\n" + more


def accent(application: dict) -> int:
    status = application.get("status", "pending")
    if status == "approved":
        return APPROVED_COLOR
    if status == "denied":
        return DENIED_COLOR
    return application.get("class_color") or NEUTRAL_COLOR


# --- the parts ------------------------------------------------------------------------------------

def header(application: dict, guild=None, *, status: bool = True) -> str:
    summary = application.get("gear") or {}
    name = application.get("character_name") or "?"
    url = application.get("profile_url")
    lines = [f"## [{name}]({url})" if url else f"## {name}"]
    class_name = application.get("class_name") or summary.get("class_name") or ""
    class_icon = icons.resolve_class_icon(guild, class_name) if class_name else ""
    who = " ".join(filter(None, [f"Level {summary['level']}" if summary.get("level") else None, summary.get("race"),
                                 class_name]))
    details = " · ".join(filter(None, [who, f"‹{summary['guild']}›" if summary.get("guild") else None,
                                       summary.get("ruleset")]))
    if details:
        lines.append(f"{class_icon} {details}".strip())
    if not status:
        return "\n".join(lines)
    status = application.get("status", "pending")
    decision = application.get("decision") or {}
    line = STATUS_LINES.get(status, status)
    if status != "pending" and decision.get("by_name"):
        line += f" by {decision['by_name']}" + (f" · <t:{decision['at']}:R>" if decision.get("at") else "")
    elif application.get("submitted_at"):
        line += f" · applied <t:{application['submitted_at']}:R>"
    lines.append(line)
    return "\n".join(lines)


def facts(application: dict, guild=None, options: Optional[dict] = None) -> str:
    """Applicant, specs and role, item level and talents. Older records
    without Blizzard data show their stored class block."""
    options = options or {}
    summary = application.get("gear")
    lines = [f"**Applicant** <@{application['applicant_id']}>"] if application.get("applicant_id") else []
    lines.extend(application.get("extra_facts") or [])
    if not summary and application.get("class_block"):
        return "\n".join(lines + [application["class_block"]])
    class_name = application.get("class_name") or ""
    spec, role = application.get("spec"), application.get("role")
    if spec or role:
        spec_part = f"{icons.resolve_spec_icon(class_name, spec)} {spec}".strip() if spec else "?"
        role_part = f" · {icons.resolve_role_icon(guild, role)} {role}".replace("  ", " ") if role else ""
        lines.append(f"**Main spec** {spec_part}{role_part}")
    others = application.get("other_specs") or []
    if others and options.get("offspec", True):
        lines.append("**Offspec** " + ", ".join(f"{icons.resolve_spec_icon(class_name, s)} {s}".strip()
                                                for s in others))
    if summary:
        talents = " / ".join(f"{t['spec']} {t['points']}" for t in summary.get("talents") or []
                             if t["points"]) if options.get("talents", True) else ""
        equipped, average = summary.get("equipped_item_level"), summary.get("average_item_level")
        bags = (f" ({average} with bags)" if average and equipped and average != equipped
                and options.get("bag_item_level", True) else "")
        lines.append(f"**Item level** `{equipped or '?'}`{bags}" + (f" · **Talents** {talents}" if talents else ""))
    return "\n".join(lines)


def attention(application: dict, prior_denials: List[Tuple[int, dict]]) -> Optional[str]:
    """Everything worth a reviewer's look, in one list (None when nothing)."""
    found = []
    if len(prior_denials) >= 2:
        last_id, last = prior_denials[-1]
        when = time.strftime("%d %b %Y", time.gmtime(applications.submitted_at(last_id, last)))
        found.append(f"Denied {len(prior_denials)}× before (latest: {last.get('character_name', '?')}, {when})")
    summary = application.get("gear")
    if summary:
        problems = gear.requirement_problems(summary)
        if problems:
            found.append("Below the guild's minimum: " + ", ".join(problems))
        found.extend(applications.gear_flags(summary))
    if not found:
        return None
    return "### ⚠️ Worth a look\n" + "\n".join(f"- {f}" for f in found)


def stats_block(application: dict) -> Optional[str]:
    summary = application.get("gear") or {}
    highlights = gear.stat_highlights(summary.get("stats") or {}, application.get("role"))
    if not highlights:
        return None
    return "### Stats\n" + " · ".join(f"`{h['text']}` {h['label']}" for h in highlights)


def professions_block(application: dict) -> Optional[str]:
    summary = application.get("gear") or {}
    icon_map = application.get("icons") or {}
    trades = [p for p in summary.get("professions") or [] if p.get("primary")]
    if not trades:
        return None
    return "**Professions** " + " · ".join(
        f"{icon_map.get(icon_key('profession', p.get('id'))) or ''} {p['name']} {p['skill']}/{p['max']}".strip()
        for p in trades)


def statistics_block(application: dict) -> Optional[str]:
    """The chosen achievement statistics (card_stats.py), when the record
    has Blizzard data."""
    summary = application.get("gear")
    if not summary:
        return None
    return card_stats.card_text(summary.get("achievement_stats"))


def gear_lines(application: dict, limit: int,
               more: str = "-# … the rest is on the dashboard's Applications page",
               options: Optional[dict] = None) -> Optional[str]:
    """The gear list within `limit` characters, or None without Blizzard data."""
    summary = application.get("gear")
    if not summary:
        return application.get("armory_block")  # applications from before Blizzard's WoW Forever data
    options = options or {}
    icon_map = application.get("icons") or {}
    checked = application.get("gear_checked_at")
    title = options.get("title", "Gear")
    head = (f"### {title}\n" if title else "") + "-# From Blizzard, as of the character's last logout" + (
        f" · checked <t:{checked}:R>" if checked else "")
    rows = []
    for item in summary.get("items") or []:
        if item["slot"] in gear.COSMETIC_SLOTS:
            continue
        mark = icon_map.get(icon_key("item", item.get("item_id"))) or gear.QUALITY_MARKS.get(item.get("quality") or "",
                                                                                              "▫️")
        url = gear.item_url(item.get("item_id"))
        name = f"[{item['name']}]({url})" if url else item["name"]
        row = f"`{item.get('item_level') or '?':>3}` {mark} **{name}** · {item['slot_name']}"
        extras = ([f"✨ {e.replace('Enchanted: ', '')}" for e in item.get("enchants") or []]
                  + [f"💎 {s['gem']}" if s.get("gem") else f"◻️ empty {s.get('type') or 'socket'}"
                     for s in item.get("sockets") or []])
        if item.get("set"):
            extras.insert(0, f"🔗 {item['set']}")
        if extras and options.get("details", True):
            row += "\n-# " + " · ".join(extras)
        rows.append(row)
    body = "\n".join(rows) or "-# No gear equipped."
    return _clip(f"{head}\n{body}", limit, more)


def note_block(application: dict) -> str:
    note = (application.get("note") or "").strip()
    if not note:
        return "### Note\n-# No note."
    note = note[:NOTE_LIMIT] + ("…" if len(note) > NOTE_LIMIT else "")
    return "### Note\n" + "\n".join(f"> {line}" if line else ">" for line in note.splitlines())


def decision_block(application: dict) -> str:
    """What was decided and what the bot did; older records show their footer."""
    status = application.get("status", "pending")
    decision = application.get("decision") or {}
    if status == "pending":
        reset = application.get("decision_footer") if application.get("last_decision") else None
        hint = "-# Decide with the buttons below, or on the dashboard's Applications page."
        return f"-# {reset}\n{hint}" if reset else hint
    if not decision:
        return application.get("decision_footer") or STATUS_LINES.get(status, status)
    label = decision.get("by_name", "?") + (" on the dashboard" if decision.get("via") == "dashboard" else "")
    lines = [f"{STATUS_LINES.get(status, status)} by **{label}**"
             + (f" · <t:{decision['at']}:f>" if decision.get("at") else "")]
    details = []
    if status == "approved":
        details.append("Roles given: " + (", ".join(decision.get("roles_assigned") or []) or "none"))
        if decision.get("roles_kept"):
            details.append("already had: " + ", ".join(decision["roles_kept"]))
        details.extend(filter(None, [decision.get("nickname"), decision.get("roster")]))
    elif decision.get("reason"):
        details.append(f"Reason (reviewers only): {decision['reason']}")
    lines.extend(f"-# {d}" for d in details)
    return "\n".join(lines)


def portrait(application: dict, guild=None) -> Optional[str]:
    """The character's Blizzard portrait, else the applicant's Discord avatar."""
    url = (application.get("gear") or {}).get("avatar_url")
    if url:
        return url
    member = guild.get_member(int(application["applicant_id"])) if guild is not None else None
    return member.display_avatar.url if member is not None else None


PARSE_MARKS = ((95, "🟠"), (75, "🟣"), (50, "🔵"), (25, "🟢"), (0, "⚪"))  # WarcraftLogs' colours, roughly


def parse_mark(value) -> str:
    """A parse as "🟣 81": WarcraftLogs' colour for the range, then the number."""
    if value is None:
        return "–"
    mark = next(m for floor, m in PARSE_MARKS if value >= floor)
    return f"{mark} {value:.0f}"


def parses_block(application: dict, options: Optional[dict] = None) -> Optional[str]:
    """The WarcraftLogs parses (raids.character_parses, stored as "parses").
    Older records show their stored WarcraftLogs text; None when
    WarcraftLogs was off for this application."""
    options = options or {}
    parses = application.get("parses")
    if parses is None:
        legacy = "\n\n".join(filter(None, (application.get(k) for k in ("tier_block", "boss_block", "hidden_block"))))
        if application.get("wcl_url") and options.get("link", True):
            legacy += f"\n-# [WarcraftLogs profile]({application['wcl_url']})"
        return legacy.strip() or None
    if parses.get("error"):
        return f"### WarcraftLogs\n-# Couldn't read WarcraftLogs: {parses['error']}"
    head = "### WarcraftLogs · " + ("Healing" if parses.get("metric") == "hps" else "Damage")
    lines = [head]
    if not parses.get("found"):
        lines.append("-# No logs of this character on WarcraftLogs yet.")
    elif parses.get("hidden"):
        lines.append("-# This character's logs are hidden on WarcraftLogs.")
    for zone in parses.get("zones") or []:
        bosses = zone.get("bosses") or []
        killed = [b for b in bosses if b.get("kills")]
        if not killed:
            lines.append(f"**{zone.get('name')}** · no kills logged")
            continue
        facts = [f"best {parse_mark(zone.get('best_average'))}"]
        if options.get("median", True) and zone.get("median_average") is not None:
            facts.append(f"median {parse_mark(zone['median_average'])}")
        clears = zone.get("full_clears") or 0
        facts.append(f"{clears} full clear{'s' if clears != 1 else ''}" if clears
                     else f"{len(killed)}/{len(bosses)} bosses")
        lines.append(f"**{zone.get('name')}** · " + " · ".join(facts))
        if options.get("per_boss", True):
            lines.append("-# " + " · ".join(f"{b['name']} {parse_mark(b.get('best'))}" for b in killed))
    footer = []
    if options.get("link", True) and parses.get("url") and parses.get("found"):
        footer.append(f"[Profile on WarcraftLogs]({parses['url']})")
    if parses.get("fetched_at"):
        footer.append(f"read <t:{int(parses['fetched_at'])}:R>")
    if footer:
        lines.append("-# " + " · ".join(footer))
    return "\n".join(lines)


# --- the whole card -------------------------------------------------------------------------------

Callbacks = Dict[str, Callable]  # "approve" | "deny" | "reset" | "refresh" -> button callback


def screenshots(application: dict) -> List[str]:
    # Screenshots are files on the card itself ("attachment://screenshot-1.png"); older applications
    # only have links.
    return ([f"attachment://{name}" for name in application.get("screenshot_files") or []]
            or application.get("screenshot_urls") or [])[: config.MAX_SCREENSHOTS]


def section_texts(record: dict, layout: List[dict], *, guild=None, prior_denials=(), lookup: bool = False,
                  more: str = "-# … the rest is on the dashboard's Applications page") -> List[Tuple[dict, object]]:
    """The shown sections in order as (layout entry, content): text, a list
    of screenshot URLs, or None when the section has nothing to show. The
    gear list gets the room the other texts leave."""
    renderers = {
        "facts": lambda o: facts(record, guild, o),
        "attention": lambda o: attention(record, list(prior_denials)),
        "stats": lambda o: stats_block(record),
        "professions": lambda o: professions_block(record),
        "kills": lambda o: statistics_block(record),
        "parses": lambda o: parses_block(record, o),
        "note": lambda o: note_block(record),
        "screenshots": lambda o: screenshots(record) or None,
        "decision": lambda o: decision_block(record),
    }
    shown = [e for e in layout if e["show"] and not (lookup and not card_layout.BY_ID[e["id"]].lookup)]
    content = {e["id"]: renderers[e["id"]](e["options"]) for e in shown if e["id"] in renderers}
    used = len(header(record, guild)) + sum(len(c) for c in content.values() if isinstance(c, str))
    for entry in shown:
        if entry["id"] == "gear":
            content["gear"] = gear_lines(record, max(MIN_GEAR_TEXT, CARD_TEXT_LIMIT - used), more, entry["options"])
    return [(e, content.get(e["id"])) for e in shown]


def _container(record: dict, picture: Optional[str], head: str, sections) -> discord.ui.Container:
    container = discord.ui.Container(accent_color=discord.Color(accent(record)))
    if picture:
        container.add_item(discord.ui.Section(discord.ui.TextDisplay(head), accessory=discord.ui.Thumbnail(picture)))
    else:
        container.add_item(discord.ui.TextDisplay(head))
    for entry, content in sections:
        if not content:
            continue
        if entry["divider"]:
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
        if isinstance(content, list):
            container.add_item(discord.ui.MediaGallery(*[discord.MediaGalleryItem(u) for u in content]))
        else:
            container.add_item(discord.ui.TextDisplay(content))
    return container


def build(application: dict, *, prior_denials: List[Tuple[int, dict]], callbacks: Callbacks, guild=None,
          dashboard_url: Optional[str] = None, all_buttons: bool = False,
          layout: Optional[List[dict]] = None) -> discord.ui.LayoutView:
    """The card as a LayoutView, laid out by `layout` (default: the saved
    one). `all_buttons` adds every action button (for registering the
    persistent view, so each one is answered after a restart); otherwise
    only those that fit the status."""
    status = application.get("status", "pending")
    sections = section_texts(application, layout or card_layout.current(), guild=guild, prior_denials=prior_denials)
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(_container(application, portrait(application, guild), header(application, guild), sections))
    row = discord.ui.ActionRow()
    pending = status == "pending"
    # The custom IDs are unchanged from the first version, so every card ever posted keeps working.
    for key, label, emoji, style, custom_id, show in (
        ("approve", "Approve", "✅", discord.ButtonStyle.success, "wow_apply_approve", pending),
        ("deny", "Deny", "✖️", discord.ButtonStyle.danger, "wow_apply_deny", pending),
        ("reset", "Reset decision", "↩️", discord.ButtonStyle.secondary, "wow_apply_reset", not pending),
        ("refresh", "Refresh", "🔃", discord.ButtonStyle.secondary, "wow_apply_refresh_gear",
         bool(application.get("character_slug"))),
    ):
        if show or all_buttons:
            button = discord.ui.Button(label=label, emoji=emoji, style=style, custom_id=custom_id)
            button.callback = callbacks[key]
            row.add_item(button)
    if dashboard_url and not all_buttons:
        row.add_item(discord.ui.Button(label="Open on dashboard", style=discord.ButtonStyle.link, url=dashboard_url))
    view.add_item(row)
    return view


def lookup_record(summary: dict, *, icons_by_key: Optional[Dict[str, str]] = None, profile_url: Optional[str] = None,
                  extra_facts: Optional[List[str]] = None, parses: Optional[dict] = None,
                  role: Optional[str] = None) -> dict:
    """A character (gear.fetch) as a record the card's parts can draw."""
    return {"character_name": summary.get("character"), "class_name": summary.get("class_name"),
            "class_color": config.CLASS_COLORS.get(summary.get("class_name") or "", NEUTRAL_COLOR),
            "gear": summary, "icons": icons_by_key or {}, "profile_url": profile_url, "role": role,
            "gear_checked_at": int(time.time()), "extra_facts": extra_facts or [], "parses": parses}


def lookup_view(summary: dict, *, icons_by_key: Optional[Dict[str, str]] = None, profile_url: Optional[str] = None,
                guild=None, dashboard_url: Optional[str] = None, extra_facts: Optional[List[str]] = None,
                parses: Optional[dict] = None, role: Optional[str] = None,
                layout: Optional[List[dict]] = None) -> discord.ui.LayoutView:
    """/lookup: a character (gear.fetch) drawn like an application card, in
    the same layout, without the applicant, note, screenshots, decision and
    buttons. `extra_facts`: lines under the header (e.g. where it stands on
    the guild roster); `parses`: raids.character_parses."""
    record = lookup_record(summary, icons_by_key=icons_by_key, profile_url=profile_url, extra_facts=extra_facts,
                           parses=parses, role=role)
    sections = section_texts(record, layout or card_layout.current(), guild=guild, lookup=True,
                             more="-# … the rest is on the dashboard's Character lookup")
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(_container(record, summary.get("avatar_url"), header(record, guild, status=False), sections))
    if dashboard_url:
        view.add_item(discord.ui.ActionRow(discord.ui.Button(label="Open in Character lookup",
                                                             style=discord.ButtonStyle.link, url=dashboard_url)))
    return view
