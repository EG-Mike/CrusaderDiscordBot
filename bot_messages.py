"""
The bot's standard messages - the pinned explainers, the DMs it sends and
the texts shown while applying - as editable texts.

Each message is a Definition below: where it appears, its built-in default
text, and the {placeholders} it can use. Moderators edit them on the
dashboard's Bot messages page; saved versions live in the database (table
`bot_messages`, with every saved version in `bot_message_history`), and a
message without a saved version uses its default.

Cogs never hardcode these texts: they call `embed(key, ...)` or
`text(key, ...)`, passing values for placeholders that depend on the
moment (e.g. the applicant's {character}); placeholders that come from
settings are filled in here.

Pinned explainers are kept in sync with their text: the cog that owns one
registers an updater (`register_updater`) that edits the pinned message, or
posts it if it's missing. It runs at startup and when a moderator clicks
"Update in Discord".

Placeholders are replaced by plain text substitution of known names only
(never str.format), so text typed in the dashboard can't reach anything
else in the bot.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

import discord

import config
import db

DEFAULT_COLOR = "#5865F2"  # Discord blurple
MAX_EMBED_TITLE = 256
MAX_EMBED_TEXT = 4096
MAX_MESSAGE_TEXT = 2000

_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


class BotMessageError(Exception):
    """Something the person can fix; the message says what."""


@dataclass(frozen=True)
class Variable:
    name: str
    description: str
    sample: str = ""
    # Filled in from settings when set; otherwise the caller passes it.
    source: Optional[Callable[[], object]] = None


@dataclass(frozen=True)
class Definition:
    key: str
    label: str
    group: str
    description: str
    kind: str                       # "embed" (pinned explainer) | "text" (plain message, e.g. a DM)
    where: str
    default_body: str
    default_title: Optional[str] = None
    default_color: Optional[str] = None
    variables: List[Variable] = field(default_factory=list)
    marker: Optional[str] = None    # embed footer that identifies the pinned message
    old_markers: Tuple[str, ...] = ()  # earlier markers: a message pinned with one is updated, not posted again
    feature: Optional[str] = None   # FEATURE_* flag the message depends on


# --- built-in default texts ----------------------------------------------------------

_APPLY_EXPLAINER = (
    "Click the blue button below this message to apply.\n"
    "\n"
    ":one:. Type your character's name and surname (e.g. Eggmike Thewhite). Log out once in your raid gear "
    "first: the bot reads your character from Blizzard as of your last logout.\n"
    ":two:. The bot looks up your gear, enchants, talents and stats and shows you, right here (only you can "
    "see it): your main spec is picked from your talents (you can change it), and you can add an offspec.\n"
    ":three:. Optionally, add a note and/or screenshots, then press **Submit application**.\n"
    ":four:. You can change your note or screenshots at any time with `/update-application`.\n"
    ":five:. Our recruitment team reviews your application and you'll get a DM with the outcome.\n"
    "\n"
    "When approved, you will be granted the correct roles and further instructions on how to sign up "
    "for the raid(s)"
)

_REVIEW_EXPLAINER = (
    "Here's the full flow, walked through with an example applicant, **Skullcrusher**:\n"
    "\n"
    "**1. Before a card ever shows up here**\n"
    "Skullcrusher clicks the button in the apply channel, gives their character's name and surname, and "
    "the bot reads their character from Blizzard: level, guild, talents, stats, and every equipped item "
    "with its item level, enchants and gems. Empty slots, missing enchants and empty sockets are flagged, "
    "and so is anything below the guild's minimum level or item level. In a message only they can see, they "
    "confirm their main spec and role (suggested from their talents), can pick an offspec, and can add an "
    "optional note or screenshot(s). When they press Submit, a card posts right here - and on the "
    "dashboard's Applications page. That's the point where it becomes your job.\n"
    "Blizzard updates characters when a player logs out: 🔃 **Refresh** reads it again, e.g. "
    "after they levelled up or changed gear.\n"
    "\n"
    "**2. Clicking {approve_emoji} Approve** (here or on the dashboard)\n"
    "- They're assigned the Fresh role - unless they already hold Fresh, Regular, or Organizer, in "
    "which case that's skipped and the card says so instead of pretending something changed.\n"
    "- They're also auto-tagged with their class (e.g. Mage) and role (Tank/Healer/DPS) roles.\n"
    "- Their character is linked to them on the guild roster, with their main spec and offspec "
    "(unless someone else already linked it). Below level 10 Blizzard doesn't show the character yet: "
    "the link is then made as soon as it shows up, e.g. when it joins the guild.\n"
    "- Their server nickname is changed to their character name - again skipped for "
    "already-established members.\n"
    "- The card's footer shows exactly what was newly assigned vs. what they already had, plus the "
    "nickname change (or why it didn't happen).\n"
    "- Skullcrusher gets a DM confirming they're in.\n"
    "\n"
    "**3. Clicking {deny_emoji} Deny**\n"
    "- You're asked for an optional reason. It's saved for other reviewers to see - it's "
    "**never** shown to the applicant.\n"
    "- Skullcrusher gets a DM letting them know it didn't work out **only on a first-time denial**. "
    "If you're instead correcting an earlier approval into a denial, no DM is sent - their Fresh "
    "role is just quietly removed.\n"
    "\n"
    "**4. ↩️ Reset decision**\n"
    "Made the wrong call? Reset puts the card back to pending - Approve/Deny become clickable again. "
    "Re-deciding still follows the rules above: approving after a wrong denial sends the acceptance "
    "DM as normal; denying after a wrong approval doesn't send a denial DM, since they were never "
    "told they were out.\n"
    "\n"
    "**5. `/applications archive`** (or Archive on the dashboard)\n"
    "Moves every decided card (approved or denied) out of this channel into the archive channel, "
    "keeping this one focused on what's still pending. A single confirmation message here tracks who "
    "last ran it and when - it gets updated in place, not reposted, each time.\n"
    "\n"
    "**6. `/lookup`**\n"
    "Look anyone up without an application: the same character summary, shown only to you unless you "
    "choose to post it. The dashboard's Character lookup does the same."
)

_ATTENDANCE_EXPLAINER = (
    "**How attendance works**\n"
    "To be Regular-eligible, someone needs to be in at least `{min_kills}` boss kill(s) in `{min_attended}` "
    "of the last `{window}` main raids. Main raids of the same evening count as one (for example Onyxia, "
    "then either Hyjal group).\n"
    "\n"
    "**📋 Main raids**: the raids that count. When a log is started on WarcraftLogs it shows up in the "
    "raid-log channel; tag it **Main raid** and it's counted once it's finished (by a moderator, or on its "
    "own at the end of the day). **Add log** is for a main raid that never showed up there; **Remove log** "
    "stops one counting.\n"
    "\n"
    "**Who is who**: every character someone has linked with `/character` counts, alts included. Someone "
    "without a linked character is matched by their nickname and marked ⚠️ in the overview.\n"
    "\n"
    "**📊 Overview**: who can become Regular and who should be looked at. It updates by itself. "
    "**Leave out** pauses someone's attendance (a holiday, a break); **Take back** counts them again and "
    "excuses the main raids they missed meanwhile. A single raid can be excused with "
    "`/checkattendance excuse`, or on the dashboard's Attendance page.\n"
    "\n"
    "Role changes are always done by hand: the overview is a discussion aid."
)

_APPLY_DIALOG = (
    "Confirm or change your **main spec** and **role**, pick an **offspec** if you play one, and add a "
    "**note and screenshots** if you like (optional). Then press **Submit application**."
)

_APPLICATION_SUBMITTED = (
    "✅ Your application for **{character}** has been posted for review. You'll get a DM once a reviewer "
    "makes a decision.\n"
    "-# Want to add or change your note or screenshots? Use `/update-application`."
)

_APPROVAL_DM = (
    "🎉 Your character **{character}** has been approved! Welcome to Crusader's PUG.\n"
    "\n"
    "You have been granted access to the raid-signup channel(s).\n"
    "Make sure to sign-up and confirm your spot when you are placed on the roster!\n"
    "\n"
    "One more step: When you sign up for a raid, you will need to register your character for raid "
    "sign-ups - this is a one time process!Please note: your (server-specific) Discord nickname has "
    "been changed to your characters name."
)

_DENIAL_DM = (
    "Thanks for applying, **{character}**. Unfortunately we won't be moving forward with your "
    "application at this time. Feel free to reach out to an officer if you have questions or come "
    "back later."
)


_CHARACTER = Variable("character", "The applicant's character name", "Skullcrusher")

DEFINITIONS: List[Definition] = [
    Definition(
        key="gear_check_explainer",  # key kept from the gear-check days, so saved texts stay
        label="Application explainer",
        group="Applications",
        description="Explains how to apply. Carries the button that starts an application.",
        kind="embed",
        where="Pinned in the apply channel",
        default_title="How to apply and get the permissions to sign up for raids",
        default_body=_APPLY_EXPLAINER,
        marker="application-explainer",
        old_markers=("gear-check-explainer",),
    ),
    Definition(
        key="review_explainer",
        label="Review channel explainer",
        group="Applications",
        description="Explains the review process to whoever approves or denies applications.",
        kind="embed",
        where="Pinned in the application review channel",
        default_title="How the application review process works",
        default_body=_REVIEW_EXPLAINER,
        variables=[
            Variable("approve_emoji", "The Approve button's emoji", "✅", lambda: "✅"),
            Variable("deny_emoji", "The Deny button's emoji", "✖️", lambda: "✖️"),
        ],
        marker="review-channel-explainer",
    ),
    Definition(
        key="apply_dialog",
        label="Applying: what to do",
        group="Applications",
        description="Shown while applying, under \"Found <character>!\", above the spec and role pickers.",
        kind="text",
        where="In the apply channel, only the applicant sees it",
        default_body=_APPLY_DIALOG,
    ),
    Definition(
        key="application_submitted",
        label="Application submitted",
        group="Applications",
        description="Shown when the applicant presses Submit and the application is posted for review.",
        kind="text",
        where="In the apply channel, only the applicant sees it",
        default_body=_APPLICATION_SUBMITTED,
        variables=[_CHARACTER],
    ),
    Definition(
        key="approval_dm",
        label="Application approved",
        group="Applications",
        description="Sent when an application is approved (not when re-approving after a reset).",
        kind="text",
        where="DM to the applicant",
        default_body=_APPROVAL_DM,
        variables=[_CHARACTER],
    ),
    Definition(
        key="denial_dm",
        label="Application denied",
        group="Applications",
        description="Sent on a first denial only. The reviewer's reason is never included.",
        kind="text",
        where="DM to the applicant",
        default_body=_DENIAL_DM,
        variables=[_CHARACTER],
    ),
    Definition(
        key="attendance_explainer",
        label="Attendance explainer",
        group="Attendance",
        description="Explains the attendance messages and commands.",
        kind="embed",
        where="Pinned in the attendance channel",
        default_title="How attendance tracking works",
        default_body=_ATTENDANCE_EXPLAINER,
        variables=[
            Variable("min_kills", "Boss kills needed for a raid to count as attended",
                     source=lambda: config.ATTENDANCE_MIN_KILLS_PER_LOG),
            Variable("min_attended", "Raids someone must attend to be Regular-eligible",
                     source=lambda: config.ATTENDANCE_MIN_ATTENDED),
            Variable("window", "How many recent main raids are counted", source=lambda: config.ATTENDANCE_WINDOW),
        ],
        marker="attendance-explainer",
        feature="FEATURE_ATTENDANCE_ENABLED",
    ),
]
DEFINITIONS.append(Definition(
    key="guild_roster_header",
    label="Guild roster header",
    group="Guild roster",
    description="The heading of the guild roster the bot keeps posted (Settings, Guild roster: Roster channel).",
    kind="text",
    where="At the top of the posted guild roster",
    default_body="## {guild}\n-# {count} characters · levels update when a player logs out · updated {updated}",
    variables=[
        Variable("guild", "The guild's name in the game", "Encore"),
        Variable("count", "How many characters are listed", "34"),
        Variable("updated", "When the roster last changed (shown as e.g. \"5 minutes ago\")", "5 minutes ago"),
    ],
    feature="FEATURE_ROSTER_ENABLED",
))
DEFINITIONS.append(Definition(
    key="crafting_header",
    label="Crafting header",
    group="Crafting",
    description="The heading of the crafting channel (Settings, Crafting: Crafting channel).",
    kind="text",
    where="At the top of the crafting channel",
    default_body="## {guild} crafting\nWho in the guild can make what. Need something? Send the materials to one "
                 "of the crafters and ask them.\n-# Professions and recipes update when a player logs out · "
                 "updated {updated}",
    variables=[
        Variable("guild", "The guild's name in the game", "Encore"),
        Variable("updated", "When the channel last changed (shown as e.g. \"5 minutes ago\")", "5 minutes ago"),
    ],
    feature="FEATURE_CRAFTING_ENABLED",
))
DEFINITIONS.append(Definition(
    key="rank_sync_header",
    label="Rank sync header",
    group="Rank sync",
    description="The heading of the members to promote, posted in the rank sync channel (Settings, Rank sync).",
    kind="text",
    where="At the top of the rank sync channel",
    default_body="## Promotions in {guild}\nThese members have a Discord role that comes with a higher rank in the "
                 "guild. Promote them in the game; they drop off the list after the next roster update.\n"
                 "-# updated {updated}",
    variables=[
        Variable("guild", "The guild's name in the game", "Encore"),
        Variable("updated", "When the list last changed (shown as e.g. \"5 minutes ago\")", "5 minutes ago"),
    ],
    feature="FEATURE_RANK_SYNC_ENABLED",
))
DEFINITIONS.append(Definition(
    key="auction_price",
    label="Price answer",
    group="Auction prices",
    description="The answer to \"price [Item]\" in the guild chat channel (Settings, Auction prices). One line "
                "per item asked about.",
    kind="text",
    where="By DM to the player who asked, or in the guild chat channel (Settings, Auction prices)",
    default_body="The auction house price for [{item}] is {price} ({age})",
    variables=[
        Variable("item", "The item's name", "Linen Cloth"),
        Variable("price", "The cheapest price for one, e.g. 4g33s22c", "4g33s22c"),
        Variable("median", "The middle price of all for sale, for one", "4g50s"),
        Variable("quantity", "How many are for sale", "1250"),
        Variable("age", "How old the auction house data is, e.g. 3hrs ago", "3hrs ago"),
    ],
    feature="FEATURE_AUCTION_PRICES_ENABLED",
))
DEFINITIONS.append(Definition(
    key="auction_price_not_listed",
    label="Price answer: none for sale",
    group="Auction prices",
    description="The answer when nobody is selling the item.",
    kind="text",
    where="By DM to the player who asked, or in the guild chat channel (Settings, Auction prices)",
    default_body="Nobody is selling [{item}] on the auction house ({age})",
    variables=[
        Variable("item", "The item's name", "Black Lotus"),
        Variable("age", "How old the auction house data is, e.g. 3hrs ago", "3hrs ago"),
    ],
    feature="FEATURE_AUCTION_PRICES_ENABLED",
))
DEFINITIONS.append(Definition(
    key="auction_price_unknown_item",
    label="Price answer: unknown item",
    group="Auction prices",
    description="The answer when no item has that name.",
    kind="text",
    where="By DM to the player who asked, or in the guild chat channel (Settings, Auction prices)",
    default_body="I don't know an item called [{item}]",
    variables=[Variable("item", "The name as written", "Linen Clth")],
    feature="FEATURE_AUCTION_PRICES_ENABLED",
))
DEFINITIONS.append(Definition(
    key="level_milestone",
    label="Level milestone",
    group="Leveling",
    description="Posted when a character reaches one of the level milestones (Settings, Leveling).",
    kind="text",
    where="Posted in the leveling channel",
    default_body="🎉 Congratulations {member}! **{character}** just reached level **{level}**!",
    variables=[
        Variable("member", "The member (a mention), or the character's first name when nobody has linked it yet",
                 "@Eggmike"),
        Variable("character", "The character's name and surname", "Eggmike Thewhite"),
        Variable("level", "The character's new level", "20"),
        Variable("class", "The character's class", "Priest"),
        Variable("milestone", "The milestone reached (the same as the level, unless several were passed at once)",
                 "20"),
    ],
    feature="FEATURE_LEVELING_ENABLED",
))
_RAID_VARIABLES = [
    Variable("raid", "The raid and its date", "Hyjal Summit, Thu 10 Dec"),
    Variable("kind", "Main raid or Alt raid", "Main raid"),
    Variable("players", "How many characters were in its boss kills", "25"),
]
DEFINITIONS.append(Definition(
    key="raid_summary_prompt",
    label="Raid finished: post the summary",
    group="Raid logs",
    description="Posted for moderators when a raid is finished and its summary is left to them (Settings, Raid "
                "logs, After a main raid / After an alt raid). The \"Post raid summary\" button comes with it.",
    kind="text",
    where="The moderator channel, else the raid-log channel",
    default_body="🔔 **{raid}** ({kind}) was finished by {who}: {players} players in the boss kills. "
                 "Post its raid summary with the loot below.",
    variables=_RAID_VARIABLES + [Variable("who", "Who or what finished it", "Eggmike")],
    feature="FEATURE_RAID_LOGS_ENABLED",
))
DEFINITIONS.append(Definition(
    key="raid_summary_posted",
    label="Raid summary posted",
    group="Raid logs",
    description="Posted for moderators when the bot posted a raid's summary by itself.",
    kind="text",
    where="The moderator channel, else the raid-log channel",
    default_body="📝 The raid summary of **{raid}** ({kind}, {players} players) is posted: {link}\n"
                 "Add the loot with the 🎁 button on it.",
    variables=_RAID_VARIABLES + [Variable("link", "The summary's post", "https://discord.com/channels/...")],
    feature="FEATURE_RAID_LOGS_ENABLED",
))
DEFINITIONS.append(Definition(
    key="raid_summary_outdated",
    label="Raid went on after its summary",
    group="Raid logs",
    description="Posted for moderators when a raid carried on after the bot finished it and posted its summary.",
    kind="text",
    where="The moderator channel, else the raid-log channel",
    default_body="⚠️ **{raid}** went on after its raid summary was posted ({link}). Its players were read again; "
                 "use 🔄 Regenerate on the summary to update it.",
    variables=_RAID_VARIABLES + [Variable("link", "The summary's post", "https://discord.com/channels/...")],
    feature="FEATURE_RAID_LOGS_ENABLED",
))
BY_KEY: Dict[str, Definition] = {d.key: d for d in DEFINITIONS}


def definition(key: str) -> Definition:
    if key not in BY_KEY:
        raise BotMessageError("Unknown message.")
    return BY_KEY[key]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- reading -------------------------------------------------------------------------------

def _saved(key: str) -> Optional[dict]:
    rows = db.query("SELECT title, body, color, updated_at, updated_by FROM bot_messages WHERE key = ?", (key,))
    return dict(rows[0]) if rows else None


def current(key: str) -> dict:
    """The text in use: the saved version, or the default."""
    d = definition(key)
    saved = _saved(key)
    if saved:
        return {**saved, "customized": True}
    return {"title": d.default_title, "body": d.default_body, "color": d.default_color,
            "updated_at": None, "updated_by": None, "customized": False}


def history(key: str, limit: int = 30) -> List[dict]:
    definition(key)
    rows = db.query("SELECT id, title, body, color, saved_at, saved_by FROM bot_message_history "
                    "WHERE key = ? ORDER BY id DESC LIMIT ?", (key, limit))
    return [dict(r) for r in rows]


def variable_values(key: str) -> Dict[str, str]:
    """Values for placeholders that come from settings."""
    values = {}
    for variable in definition(key).variables:
        if variable.source is not None:
            try:
                values[variable.name] = str(variable.source())
            except Exception:
                values[variable.name] = variable.sample
    return values


def sample_values(key: str) -> Dict[str, str]:
    """Values for a preview: settings where available, samples otherwise."""
    return {**{v.name: v.sample for v in definition(key).variables}, **variable_values(key)}


def fill(text: Optional[str], values: Dict[str, object]) -> Optional[str]:
    """Replaces {name} for known names; anything else is left as typed."""
    if not text:
        return text
    return _PLACEHOLDER_RE.sub(lambda m: str(values[m[1]]) if m[1] in values else m[0], text)


def unknown_placeholders(key: str, *texts: Optional[str]) -> List[str]:
    known = {v.name for v in definition(key).variables}
    found = []
    for text in texts:
        for name in _PLACEHOLDER_RE.findall(text or ""):
            if name not in known and name not in found:
                found.append(name)
    return found


def render(key: str, **values) -> dict:
    """{title, body, color} with placeholders filled in."""
    msg = current(key)
    all_values = {**variable_values(key), **values}
    return {"title": fill(msg["title"], all_values), "body": fill(msg["body"], all_values),
            "color": msg["color"] or DEFAULT_COLOR}


def embed(key: str, **values) -> discord.Embed:
    msg = render(key, **values)
    result = discord.Embed(title=msg["title"] or None, description=msg["body"],
                           color=discord.Color(int(msg["color"][1:], 16)))
    marker = definition(key).marker
    if marker:
        result.set_footer(text=marker)
    return result


def text(key: str, **values) -> str:
    return render(key, **values)["body"]


def embed_matches(existing: discord.Embed, wanted: discord.Embed) -> bool:
    return (existing.title == wanted.title and existing.description == wanted.description
            and (existing.color.value if existing.color else None) == (wanted.color.value if wanted.color else None)
            and existing.footer.text == wanted.footer.text)


def _button_labels(components) -> List[str]:
    """The labels of a message's (or a view's) buttons, in order."""
    labels = []
    for item in components or []:
        children = getattr(item, "children", None)
        if children is not None:
            labels.extend(_button_labels(children))
        elif getattr(item, "label", None) is not None:
            labels.append(item.label)
    return labels


# --- writing ----------------------------------------------------------------------------------

def validate(key: str, title: Optional[str], body: str, color: Optional[str]) -> dict:
    d = definition(key)
    body = (body or "").replace("\r\n", "\n").strip("\n")
    if not body.strip():
        raise BotMessageError("The message can't be empty. Use Reset to go back to the default text.")
    title = (title or "").strip() or None if d.kind == "embed" else None
    color = (color or "").strip().upper() or None if d.kind == "embed" else None
    if color and not _COLOR_RE.match(color):
        raise BotMessageError("The colour must look like #5865F2.")
    sample = sample_values(key)
    if title and len(fill(title, sample)) > MAX_EMBED_TITLE:
        raise BotMessageError(f"The title can be at most {MAX_EMBED_TITLE} characters.")
    limit = MAX_EMBED_TEXT if d.kind == "embed" else MAX_MESSAGE_TEXT
    length = len(fill(body, sample))
    if length > limit - 50:  # room for longer real values than the samples
        raise BotMessageError(f"The text is {length} characters; Discord allows {limit} here (keep it under {limit - 50}).")
    return {"title": title, "body": body, "color": color}


def save(key: str, title: Optional[str], body: str, color: Optional[str], by: str) -> dict:
    clean = validate(key, title, body, color)
    d = definition(key)
    if (clean["title"], clean["body"], clean["color"]) == (d.default_title, d.default_body, d.default_color):
        return reset(key, by)
    stamp = _now()
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO bot_messages (key, title, body, color, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET title = excluded.title, body = excluded.body, color = excluded.color, "
            "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
            (key, clean["title"], clean["body"], clean["color"], stamp, by),
        )
        conn.execute("INSERT INTO bot_message_history (key, title, body, color, saved_at, saved_by) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (key, clean["title"], clean["body"], clean["color"], stamp, by))
    return current(key)


def reset(key: str, by: str) -> dict:
    d = definition(key)
    if _saved(key) is not None:
        with db.transaction() as conn:
            conn.execute("DELETE FROM bot_messages WHERE key = ?", (key,))
            conn.execute("INSERT INTO bot_message_history (key, title, body, color, saved_at, saved_by) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (key, d.default_title, d.default_body, d.default_color,
                                                       _now(), f"{by} (reset to default)"))
    return current(key)


# --- keeping pinned messages in sync ------------------------------------------------------------

Updater = Callable[[], Awaitable[str]]
_UPDATERS: Dict[str, Updater] = {}


def register_updater(key: str, updater: Updater):
    """Called by the cog that owns a pinned message: `updater()` edits it to
    the current text (or posts it) and returns what it did, in words."""
    definition(key)
    _UPDATERS[key] = updater


def can_update(key: str) -> bool:
    return key in _UPDATERS


async def update_in_discord(key: str) -> str:
    d = definition(key)
    if d.kind != "embed":
        raise BotMessageError("This message is sent when needed, so there's nothing to update. "
                              "The new text is used from the next time it's sent.")
    if key not in _UPDATERS:
        if d.feature and not getattr(config, d.feature, True):
            raise BotMessageError("Its feature is switched off, so the bot isn't managing this message right now.")
        raise BotMessageError("The bot isn't managing this message right now (is it starting up?). "
                              "It will be updated at the next start.")
    return await _UPDATERS[key]()


async def _pinned_messages(channel) -> list:
    """Newer discord.py pages through pins with `async for`; older versions
    return a list when awaited (now deprecated)."""
    pins = channel.pins()
    if hasattr(pins, "__aiter__"):
        return [message async for message in pins]
    return await pins


async def sync_pinned(channel, key: str, *, view=None, on_posted=None) -> str:
    """Shared updater logic: finds the pinned message by its footer marker
    and edits it if its text changed, or posts and pins it if it's missing.
    Raises BotMessageError with a reason when the channel is unusable."""
    wanted = embed(key)
    marker = definition(key).marker
    if channel is None:
        raise BotMessageError("Its channel isn't set, or the bot can't see it. Check Settings.")
    try:
        pins = await _pinned_messages(channel)
    except discord.Forbidden:
        raise BotMessageError(f"The bot can't read the pinned messages in #{channel.name}.") from None
    markers = {marker, *definition(key).old_markers}
    existing = next((m for m in pins if m.embeds and m.embeds[0].footer.text in markers), None)
    if existing is not None:
        same_buttons = view is None or _button_labels(existing.components) == _button_labels(view.children)
        if embed_matches(existing.embeds[0], wanted) and same_buttons:
            return f"Already up to date in #{channel.name}."
        try:
            await (existing.edit(embed=wanted, view=view) if view is not None else existing.edit(embed=wanted))
        except discord.HTTPException as exc:
            raise BotMessageError(f"Discord refused the edit: {exc.text or exc.status}") from None
        return f"Updated the pinned message in #{channel.name}."
    try:
        message = await channel.send(embed=wanted, view=view) if view is not None else await channel.send(embed=wanted)
    except discord.HTTPException as exc:
        raise BotMessageError(f"Couldn't post in #{channel.name}: {exc.text or exc.status}") from None
    if on_posted is not None:
        on_posted(message)
    try:
        await message.pin()
    except discord.HTTPException:
        return f"Posted in #{channel.name}, but couldn't pin it (the bot needs Manage Messages)."
    return f"Posted and pinned in #{channel.name}."
