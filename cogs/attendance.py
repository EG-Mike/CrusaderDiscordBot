"""
Attendance for the Regular role, in the attendance channel.

The rules are in raid_attendance.py and the raids in raid_nights.py; this
cog keeps three messages posted in ATTENDANCE_CHANNEL_ID:

  - the explainer (the "attendance_explainer" bot message, pinned);
  - the main raids that count (pinned), with Add log / Remove log;
  - the overview: who can be promoted, who should be looked at, who is
    left out, and who raided without a linked character, with Refresh,
    Leave out and Take back.

Main raids come from the raid-log channel (cogs/raid_logs.py: tag a night
Main raid and finish it); Add log is for a raid that was never posted
there. Which characters are whose comes from the guild roster's links
(`/character`), so there are no attendance-only alt links any more.

The overview is computed from the database (no WarcraftLogs requests), so
it's refreshed whenever raids, excusals or exclusions change, from Discord
or the dashboard's Attendance page.

The old TBC log list, alt links and excused names (JSON store keys) are
left in the store untouched but no longer used: those reports are on
another WarcraftLogs site, and the names were guesses.
"""

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

import bot_messages
import config
import raid_attendance
import raid_nights
from permissions import is_moderator
from raid_nights import RaidNightError

log = logging.getLogger("wow-apply-bot.attendance")

LOG_LIST_KEY = "attendance_log_list"            # {"pinned_message_id"}; "entries" are the old TBC logs
OVERVIEW_MESSAGE_KEY = "attendance_overview_message"
ROSTER_MESSAGE_KEY = "attendance_roster_message"  # the old roster message, deleted on start
EXPLAINER_MESSAGE_KEY = "attendance_explainer_message"

RAIDS_MARKER = "attendance-raids"
OVERVIEW_MARKER = "attendance-overview"
OLDER_RAIDS_SHOWN = 5
REFRESH_DELAY_SECONDS = 3  # changes made together update the overview once

CATEGORY_FIELDS = (
    ("promote", "✅ Can become Regular"),
    ("demote", "⚠️ Below the Regular threshold"),
    ("watch_promote", "⬆️ Regular after one more raid"),
    ("watch_demote", "⬇️ Below the threshold after one more missed raid"),
)


def _fit(lines: list, limit: int = 1024) -> str:
    """Lines joined into one embed field, cut with "… +N more" when too long."""
    if not lines:
        return "Nobody"
    kept, total = [], 0
    for line in lines:
        if total + len(line) + 1 > limit - 20:
            return "\n".join(kept) + f"\n… +{len(lines) - len(kept)} more"
        kept.append(line)
        total += len(line) + 1
    return "\n".join(kept)


def _stamp(updated_by: Optional[str]) -> str:
    when = datetime.now(timezone.utc).astimezone(raid_nights.guild_timezone()).strftime("%Y-%m-%d %H:%M")
    return f"Updated {when}" + (f" by {updated_by}" if updated_by else "")


def _guild(bot):
    guild_id = os.environ.get("DISCORD_GUILD_ID")
    if guild_id:
        return bot.get_guild(int(guild_id))
    return bot.guilds[0] if bot.guilds else None


async def _deny_unless_moderator(interaction: discord.Interaction) -> bool:
    if is_moderator(interaction.user):
        return False
    await interaction.response.send_message("Only moderators can do that.", ephemeral=True)
    return True


# --- modals and short-lived pickers -----------------------------------------------

class AddLogModal(discord.ui.Modal, title="Add a main raid"):
    link = discord.ui.TextInput(label="WarcraftLogs link", placeholder="https://.../reports/...", max_length=200)

    def __init__(self, cog: "AttendanceCog"):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(await self.cog.add_main_raid(str(self.link), by=interaction.user.display_name),
                                        ephemeral=True)


class RemoveLogModal(discord.ui.Modal, title="Stop counting a main raid"):
    raid = discord.ui.TextInput(label="Raid number (#)", placeholder="The # in the list", max_length=10)

    def __init__(self, cog: "AttendanceCog"):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        try:
            night_id = int(str(self.raid).strip().lstrip("#"))
        except ValueError:
            await interaction.response.send_message("That isn't a raid number.", ephemeral=True)
            return
        await interaction.response.send_message(
            await self.cog.remove_main_raid(night_id, by=interaction.user.display_name), ephemeral=True)


class ReasonModal(discord.ui.Modal, title="Leave out of attendance"):
    reason = discord.ui.TextInput(label="Reason (only moderators see it)", placeholder="Holiday until 5 Jan",
                                  required=False, max_length=200)

    def __init__(self, cog: "AttendanceCog", member: discord.Member):
        super().__init__()
        self.cog = cog
        self.member = member

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            self.cog.leave_out(self.member, str(self.reason), by=interaction.user.display_name), ephemeral=True)


class LeaveOutPicker(discord.ui.View):
    def __init__(self, cog: "AttendanceCog"):
        super().__init__(timeout=180)
        self.cog = cog
        select = discord.ui.UserSelect(placeholder="Pick the member to leave out")
        select.callback = self._picked
        self.select = select
        self.add_item(select)

    async def _picked(self, interaction: discord.Interaction):
        member = self.select.values[0]
        if not isinstance(member, discord.Member):
            await interaction.response.send_message("That member isn't in the server.", ephemeral=True)
            return
        await interaction.response.send_modal(ReasonModal(self.cog, member))


class TakeBackPicker(discord.ui.View):
    def __init__(self, cog: "AttendanceCog", guild: discord.Guild, excluded: dict):
        super().__init__(timeout=180)
        self.cog = cog
        options = []
        for discord_id, row in list(excluded.items())[:25]:
            member = guild.get_member(discord_id)
            name = member.display_name if member else f"Member {discord_id}"
            options.append(discord.SelectOption(label=name[:100], value=str(discord_id),
                                                description=(row.get("reason") or "")[:100] or None))
        select = discord.ui.Select(placeholder="Pick the member to take back", options=options)
        select.callback = self._picked
        self.select = select
        self.add_item(select)

    async def _picked(self, interaction: discord.Interaction):
        await interaction.response.edit_message(
            content=self.cog.take_back(int(self.select.values[0]), by=interaction.user.display_name), view=None)


# --- persistent views ----------------------------------------------------------------

class RaidsView(discord.ui.View):
    def __init__(self, cog: "AttendanceCog"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Add log", emoji="➕", style=discord.ButtonStyle.success, custom_id="attendance_addlog_btn")
    async def add_log(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _deny_unless_moderator(interaction):
            await interaction.response.send_modal(AddLogModal(self.cog))

    @discord.ui.button(label="Remove log", emoji="➖", style=discord.ButtonStyle.danger,
                       custom_id="attendance_removelog_btn")
    async def remove_log(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await _deny_unless_moderator(interaction):
            await interaction.response.send_modal(RemoveLogModal(self.cog))


class OverviewView(discord.ui.View):
    def __init__(self, cog: "AttendanceCog"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary,
                       custom_id="attendance_refresh_overview_btn")
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await _deny_unless_moderator(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog.refresh_overview(updated_by=interaction.user.display_name)
        await interaction.followup.send("Overview updated.", ephemeral=True)

    @discord.ui.button(label="Leave out", emoji="⏸️", style=discord.ButtonStyle.secondary,
                       custom_id="attendance_exclude_btn")
    async def leave_out(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await _deny_unless_moderator(interaction):
            return
        await interaction.response.send_message(
            "Who should be left out of attendance for a while (a holiday, a break)? When you take them back, "
            "the main raids they missed meanwhile are excused.", view=LeaveOutPicker(self.cog), ephemeral=True)

    @discord.ui.button(label="Take back", emoji="▶️", style=discord.ButtonStyle.secondary,
                       custom_id="attendance_include_btn")
    async def take_back(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await _deny_unless_moderator(interaction):
            return
        excluded = raid_attendance.exclusions()
        if not excluded:
            await interaction.response.send_message("Nobody is left out of attendance.", ephemeral=True)
            return
        await interaction.response.send_message("Who should count for attendance again?",
                                                view=TakeBackPicker(self.cog, interaction.guild, excluded),
                                                ephemeral=True)


# --- the cog ---------------------------------------------------------------------------

class AttendanceCog(commands.Cog):
    checkattendance_group = app_commands.Group(name="checkattendance",
                                               description="Raid attendance (moderators)")

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.attendance_channel_id = int(config.ATTENDANCE_CHANNEL_ID or 0) or None
        self.moderator_channel_id = int(config.MODERATOR_CHANNEL_ID or 0) or None
        self.raids_view = RaidsView(self)
        self.overview_view = OverviewView(self)
        self._refresh_task: Optional[asyncio.Task] = None

    async def cog_load(self):
        self.bot.add_view(self.raids_view)
        self.bot.add_view(self.overview_view)
        bot_messages.register_updater("attendance_explainer", self._sync_explainer_message)
        raid_nights.on_change("attendance", self._data_changed)

    def cog_unload(self):
        raid_nights.on_change("attendance", lambda night_id: None)

    def _channel(self):
        return self.bot.get_channel(self.attendance_channel_id) if self.attendance_channel_id else None

    # --- actions (buttons, commands) ---------------------------------------------------

    async def add_main_raid(self, link: str, *, by: str) -> str:
        """A main raid that wasn't posted in the raid-log channel: added as
        a night of its own (or the night it belongs with), tagged Main raid
        and finished."""
        raid_logs = self.bot.get_cog("RaidLogsCog")
        if raid_logs is None:
            return "Raid logs are switched off (dashboard, Settings, Features)."
        try:
            night = await raid_logs.add_link(link, by=by)
            night = await raid_logs.tag(night["id"], "main", by=by)
            if night["status"] != "processed":
                night = await raid_logs.finish(night["id"], by=by)
        except RaidNightError as exc:
            return str(exc)
        count = len(raid_nights.players(night["id"]))
        return f"Added {raid_nights.label(night)} (#{night['id']}) as a main raid: {count} players in boss kills."

    async def remove_main_raid(self, night_id: int, *, by: str) -> str:
        try:
            night = raid_nights.require(night_id)
            if night["kind"] != "main":
                return f"#{night_id} isn't a main raid."
            raid_logs = self.bot.get_cog("RaidLogsCog")
            if raid_logs is not None:
                await raid_logs.tag(night_id, "other", by=by)
            else:
                raid_nights.tag(night_id, "other", by=by)
        except RaidNightError as exc:
            return str(exc)
        return f"{raid_nights.label(night)} (#{night_id}) no longer counts for attendance (tagged Other)."

    def leave_out(self, member: discord.Member, reason: str, *, by: str) -> str:
        try:
            raid_attendance.exclude(member.id, reason=reason, by=by)
        except RaidNightError as exc:
            return str(exc)
        return f"{member.display_name} is left out of attendance until you take them back."

    def take_back(self, discord_id: int, *, by: str) -> str:
        try:
            excused = raid_attendance.include(discord_id, by=by)
        except RaidNightError as exc:
            return str(exc)
        guild = _guild(self.bot)
        member = guild.get_member(discord_id) if guild else None
        name = member.display_name if member else "They"
        missed = f", excused for the {excused} main raids meanwhile" if excused else ""
        return f"{name} counts for attendance again{missed}."

    # --- live updates ----------------------------------------------------------------------

    def _data_changed(self, night_id):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return  # changed outside the bot's event loop (tests, tools)
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_task = asyncio.ensure_future(self._refresh_later())

    async def _refresh_later(self):
        await asyncio.sleep(REFRESH_DELAY_SECONDS)
        try:
            await self.refresh_overview(updated_by=None)
        except Exception:
            log.exception("Updating the attendance messages failed")

    # --- messages ------------------------------------------------------------------------------

    async def _sync_explainer_message(self) -> str:
        return await bot_messages.sync_pinned(
            self._channel(), "attendance_explainer",
            on_posted=lambda message: self.bot.store.set(EXPLAINER_MESSAGE_KEY, message_id=message.id))

    def render_raids(self) -> discord.Embed:
        window = int(config.ATTENDANCE_WINDOW or 0)
        counted = raid_nights.main_window(window)
        counted_ids = {i for n in counted for i in n["night_ids"]}
        older = [n for n in raid_nights.recent(window * 3 + OLDER_RAIDS_SHOWN, kind="main", status="processed")
                 if n["id"] not in counted_ids][:OLDER_RAIDS_SHOWN]
        players = {**raid_nights.players_for([n["id"] for n in older]), **raid_nights.evening_players(counted)}
        embed = discord.Embed(
            title="📋 Main raids",
            description=(f"The last **{window}** evenings with a finished main raid count (🔸); main raids of the "
                         "same evening count as one. Tag a raid **Main raid** in the "
                         "raid-log channel and it's added when it's finished. **Add log** is for a raid that "
                         "wasn't posted there; **Remove log** stops one counting."),
            color=discord.Color.blurple())

        def line(night, mark):
            link = f" · [log]({_url(night)})" if night["reports"] else ""
            ids = " ".join(f"#{i}" for i in night.get("night_ids") or [night["id"]])
            return f"{mark} **{ids}** {raid_nights.label(night)} · {len(players.get(night['id']) or {})} players{link}"

        embed.add_field(name="Counted", value=_fit([line(n, "🔸") for n in reversed(counted)]) if counted
                        else "No finished main raids yet.", inline=False)
        if older:
            embed.add_field(name="Older", value=_fit([line(n, "▫️") for n in older]), inline=False)
        embed.set_footer(text=RAIDS_MARKER)
        return embed

    def render_overview(self, overview: dict, updated_by: Optional[str]) -> discord.Embed:
        nights = overview["nights"]
        embed = discord.Embed(
            title="📊 Attendance overview",
            description=(f"Over the last **{len(nights)}** main raid evenings; **{overview['min_attended']}** of "
                         f"{overview['window']} are needed for Regular. Role changes are up to you: this is a "
                         "discussion aid.\n⚠️ = no character linked, matched by nickname (`/character`)."),
            color=discord.Color.blurple())
        by_category = {}
        for row in overview["members"]:
            by_category.setdefault(row["category"], []).append(row)
        for category, title in CATEGORY_FIELDS:
            lines = [f"**{discord.utils.escape_markdown(r['name'])}** {r['attended']}/{len(nights)}"
                     + ("" if r["linked"] else " ⚠️") for r in by_category.get(category, [])]
            embed.add_field(name=title, value=_fit(lines), inline=False)
        if overview["excluded"]:
            lines = [f"**{discord.utils.escape_markdown(r['name'])}**" + (f": {r['reason']}" if r.get("reason") else "")
                     for r in overview["excluded"]]
            embed.add_field(name="⏸️ Left out", value=_fit(lines), inline=False)
        if overview["unmatched"]:
            lines = [f"{discord.utils.escape_markdown(r['name'])} ({r['raids']})" for r in overview["unmatched"][:15]]
            more = len(overview["unmatched"]) - 15
            embed.add_field(name="❔ In raids, not linked to a member",
                            value=_fit([", ".join(lines) + (f" … +{more} more" if more > 0 else "")]), inline=False)
        embed.set_footer(text=f"{OVERVIEW_MARKER} · {_stamp(updated_by)}")
        return embed

    async def _keep_posted(self, key: str, embed: discord.Embed, view: discord.ui.View, *, field: str,
                           pin: bool) -> Optional[discord.Message]:
        """Edits the message stored under `key` (its id in `field`), or posts
        (and pins) a new one."""
        channel = self._channel()
        if channel is None:
            return None
        record = self.bot.store.get(key) or {}
        if record.get(field):
            try:
                return await channel.get_partial_message(record[field]).edit(embed=embed, view=view)
            except discord.NotFound:
                pass
            except discord.HTTPException:
                log.warning("Couldn't update an attendance message", exc_info=True)
                return None
        try:
            message = await channel.send(embed=embed, view=view)
            if pin:
                await message.pin()
        except discord.HTTPException:
            log.exception("Couldn't post an attendance message")
            return None
        self.bot.store.set(key, **{**record, field: message.id})
        return message

    async def refresh_overview(self, *, updated_by: Optional[str] = None) -> Optional[discord.Embed]:
        """Updates the main raids and overview messages. With `updated_by` (a
        person, or the cutoff) the overview is also posted in the moderator
        channel."""
        guild = _guild(self.bot)
        if guild is None or self._channel() is None:
            return None
        overview = raid_attendance.overview(guild)
        embed = self.render_overview(overview, updated_by)
        await self._keep_posted(LOG_LIST_KEY, self.render_raids(), self.raids_view, field="pinned_message_id", pin=True)
        await self._keep_posted(OVERVIEW_MESSAGE_KEY, embed, self.overview_view, field="message_id", pin=False)
        if updated_by and self.moderator_channel_id:
            channel = self.bot.get_channel(self.moderator_channel_id)
            if channel is not None:
                try:
                    await channel.send(f"📊 **Attendance overview updated** by {updated_by}.", embed=embed)
                except discord.HTTPException:
                    log.warning("Couldn't post the attendance overview in the moderator channel", exc_info=True)
        return embed

    async def _delete_old_roster_message(self):
        record = self.bot.store.get(ROSTER_MESSAGE_KEY)
        channel = self._channel()
        if not record or channel is None:
            return
        if record.get("message_id"):
            try:
                await channel.get_partial_message(record["message_id"]).delete()
            except discord.HTTPException:
                pass
        self.bot.store.delete(ROSTER_MESSAGE_KEY)
        log.info("Attendance: removed the old raider roster message (the guild roster replaces it)")

    @commands.Cog.listener()
    async def on_ready(self):
        if self._channel() is None:
            log.info("Attendance: no attendance channel set (Settings, Features, Attendance); the overview is on the "
                     "dashboard's Attendance page only.")
            return
        try:
            log.info("Attendance: explainer - %s", await self._sync_explainer_message())
        except bot_messages.BotMessageError as exc:
            log.warning("Attendance: explainer not posted: %s", exc)
        await self._delete_old_roster_message()
        await self.refresh_overview(updated_by=None)

    # --- slash commands ------------------------------------------------------------------------

    @checkattendance_group.command(name="addlog", description="Add a main raid by its WarcraftLogs link")
    @app_commands.describe(link="The WarcraftLogs report link")
    async def addlog(self, interaction: discord.Interaction, link: str):
        if await _deny_unless_moderator(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(await self.add_main_raid(link, by=interaction.user.display_name),
                                        ephemeral=True)

    @checkattendance_group.command(name="removelog", description="Stop counting a main raid")
    @app_commands.describe(raid="The raid's # in the main raids list")
    async def removelog(self, interaction: discord.Interaction, raid: int):
        if await _deny_unless_moderator(interaction):
            return
        await interaction.response.send_message(
            await self.remove_main_raid(raid, by=interaction.user.display_name), ephemeral=True)

    @checkattendance_group.command(name="excuse", description="Excuse a member for one main raid")
    @app_commands.describe(member="The member", raid="The raid's # in the main raids list",
                           reason="Why (only moderators see it)")
    async def excuse(self, interaction: discord.Interaction, member: discord.Member, raid: int,
                     reason: Optional[str] = None):
        if await _deny_unless_moderator(interaction):
            return
        try:
            raid_attendance.excuse(raid, member.id, reason=reason or "", by=interaction.user.display_name)
        except RaidNightError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(f"{member.display_name} is excused for raid #{raid}.",
                                                ephemeral=True)

    @checkattendance_group.command(name="exclude", description="Leave a member out of attendance for a while")
    @app_commands.describe(member="The member", reason="Why, e.g. holiday (only moderators see it)")
    async def exclude(self, interaction: discord.Interaction, member: discord.Member, reason: Optional[str] = None):
        if await _deny_unless_moderator(interaction):
            return
        await interaction.response.send_message(self.leave_out(member, reason or "", by=interaction.user.display_name),
                                                ephemeral=True)

    @checkattendance_group.command(name="include", description="Count a left-out member for attendance again")
    @app_commands.describe(member="The member")
    async def include(self, interaction: discord.Interaction, member: discord.Member):
        if await _deny_unless_moderator(interaction):
            return
        await interaction.response.send_message(self.take_back(member.id, by=interaction.user.display_name),
                                                ephemeral=True)

    @checkattendance_group.command(name="run", description="Update the attendance overview now")
    async def run(self, interaction: discord.Interaction):
        if await _deny_unless_moderator(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        embed = await self.refresh_overview(updated_by=interaction.user.display_name)
        await interaction.followup.send("Overview updated." if embed else
                                        "No attendance channel is set (dashboard, Settings, Features, Attendance).", ephemeral=True)

    # --- for other features ------------------------------------------------------------------

    def get_alt_links(self) -> dict:
        """{character name lowercased: main's name} from the guild roster
        (cogs/tier_retrospective.py counts a raid on an alt as the main's)."""
        return raid_attendance.alt_links()


def _url(night: dict) -> str:
    """The night's main log (most boss kills), else its first."""
    for report in night["reports"]:
        if report["code"] == night.get("primary_code"):
            return report["url"]
    return night["reports"][0]["url"]


async def setup(bot: commands.Bot):
    await bot.add_cog(AttendanceCog(bot))
