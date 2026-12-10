"""
Raid logs: WarcraftLogs reports become raid nights (raid_nights.py), each
shown as one message with buttons in the raid-log channel.

  - A third-party webhook posts "X started a new report" in
    RAID_LOGS_CHANNEL_ID (hidden from members). The bot can't put buttons
    on someone else's message, so it only takes the report link from it
    and reads the rest from WarcraftLogs itself (title, who logs it, the
    raid, when it started: one cheap request), instead of parsing the
    webhook's text.
  - Reports of the same raid (several people logging) go on one night, so
    there's one message per raid in RAID_LOGS_REPOST_CHANNEL_ID, listing
    every log of it.
  - Organizers tag the night Main raid, Alt raid or Other; moderators
    click Finish raid, or it finishes on its own at the daily cutoff
    (RAID_LOG_AUTO_SUMMARIZE_TIME in GUILD_TIMEZONE). Finishing reads who
    was in the boss kills from every log of the night (stored on the
    night, so attendance never asks WarcraftLogs again), updates the
    attendance overview for a main raid, and posts the "Post raid
    summary" button for a moderator (the loot paste needs a person).
    Nights still untagged or "Other" at the cutoff are closed; tagging
    one later (dashboard) opens it again.
  - Everything the buttons do is an interaction-free method here
    (add_link, tag, reset, finish, recount, move_report, remove_report),
    which the dashboard's Raids page calls too.

Messages posted before raid nights existed (the TBC logs) answer that
they can't be changed any more.
"""

import functools
import logging
from datetime import datetime, timezone
from typing import List, Optional

import discord
from discord.ext import commands, tasks

import config
import raid_nights
import raids
import web_links
from cogs.raid_summary import RaidSummaryOptionsView
from permissions import is_moderator, member_is_moderator
from raid_nights import RaidNightError
from wcl_client import extract_report_code, report_codes_in

log = logging.getLogger("wow-apply-bot.raidlogs")

RAID_LOG_MARKER = "raid-log"
CUTOFF_CHECK_MINUTES = 10
CUTOFF_ATTEMPTS = 6  # tries (one per check) to finish a night whose logs can't be read, then leave it to a moderator

TAG_MAIN_CUSTOM_ID = "raidlog_tag_main_btn"
TAG_ALT_CUSTOM_ID = "raidlog_tag_alt_btn"
TAG_OTHER_CUSTOM_ID = "raidlog_tag_other_btn"
RESET_CUSTOM_ID = "raidlog_reset_btn"
FINISH_CUSTOM_ID = "raidlog_summarize_btn"  # the id of the old "Summarize Raid" button, kept for old messages
POSTSUMMARY_CUSTOM_ID = "raidlog_postsummary_btn"

TAG_CUSTOM_IDS = {"main": TAG_MAIN_CUSTOM_ID, "alt": TAG_ALT_CUSTOM_ID, "other": TAG_OTHER_CUSTOM_ID}
TAG_BUTTONS = {"main": ("Main raid", discord.ButtonStyle.success), "alt": ("Alt raid", discord.ButtonStyle.primary),
               "other": ("Other", discord.ButtonStyle.secondary)}
KIND_SHOWN = {"untagged": "🟡 Untagged", "main": "🛡️ Main raid", "alt": "🎲 Alt raid", "other": "📦 Other"}
STATUS_COLOURS = {"open": discord.Color.gold(), "processed": discord.Color.green(),
                  "closed": discord.Color.dark_grey()}
OLD_LOG_TEXT = ("This log was posted before raid nights existed and can't be changed any more. "
                "Raids are managed on the dashboard's Raids page.")


def _local(value) -> Optional[datetime]:
    """A stored time (ms since 1970, or ISO text) in the guild's time zone."""
    if not value:
        return None
    moment = raid_nights.from_ms(value) if isinstance(value, int) else datetime.fromisoformat(value)
    return moment.astimezone(raid_nights.guild_timezone())


def _cutoff_text() -> str:
    hour, minute = raid_nights.cutoff_time()
    return f"{hour:02d}:{minute:02d}"


class RaidLogsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.source_channel_id = int(config.RAID_LOGS_CHANNEL_ID or 0) or None
        self.repost_channel_id = int(config.RAID_LOGS_REPOST_CHANNEL_ID or 0) or None
        self._cutoff_failures = {}  # night id -> failed tries to finish it at the cutoff

    async def cog_load(self):
        # Registers every custom_id this cog sends, so buttons keep working
        # after a restart; real messages get a view built per night.
        dummy = discord.ui.View(timeout=None)
        for kind in TAG_CUSTOM_IDS:
            dummy.add_item(self._tag_button(kind))
        for button in (self._reset_button(), self._finish_button(), self._postsummary_button()):
            dummy.add_item(button)
        self.bot.add_view(dummy)
        if not self.repost_channel_id:
            log.info("Raid logs: no raid-log channel set (Settings, Features, Raid logs), so raid nights get no Discord "
                     "message; they're still collected and shown on the dashboard's Raids page.")
        if not self.source_channel_id:
            log.info("Raid logs: no channel to read WarcraftLogs links from is set; add reports on the "
                     "dashboard's Raids page instead.")
        if not self._cutoff_loop.is_running():
            self._cutoff_loop.start()

    def cog_unload(self):
        self._cutoff_loop.cancel()

    # --- WarcraftLogs ------------------------------------------------------------

    def _wcl_ready(self) -> bool:
        client = getattr(self.bot, "wcl", None)
        return bool(client and client.client_id and client.client_secret)

    async def _report_info(self, code: str):
        """(info or None, read): read is False when WarcraftLogs couldn't be
        asked (no key, an error), so a missing report isn't assumed."""
        if not self._wcl_ready():
            return None, False
        try:
            return await self.bot.wcl.get_report_info(code), True
        except Exception:
            log.warning("Couldn't read WarcraftLogs report %s", code, exc_info=True)
            return None, False

    async def read_players(self, night: dict) -> dict:
        """Reads who was in the boss kills of every log of the night and
        stores it (per name the most kills in any log). Returns the merged
        {name: kills}; raises RaidNightError when no log could be read.

        Costs per log one small request plus the report's summary, which
        the raid summary reuses from the cache afterwards."""
        if not night["reports"]:
            raise RaidNightError("This raid night has no logs.")
        if not self._wcl_ready():
            raise RaidNightError("WarcraftLogs isn't set up (Settings, Integrations).")
        per_report, totals, failures = [], {}, 0
        for report in night["reports"]:
            code = report["code"]
            try:
                info = await self.bot.wcl.get_report_info(code)
                if info:
                    raid_nights.update_report(code, info)
                    if self.bot.wcl.summary_is_older_than(code, info.get("end_ms")):
                        self.bot.wcl.invalidate_report(code)
                counts = await self.bot.wcl.get_report_kill_counts(code)
            except Exception:
                log.warning("Couldn't read the players of WarcraftLogs report %s", code, exc_info=True)
                failures += 1
                continue
            per_report.append(counts)
            totals[code] = sum(counts.values())
        if not per_report:
            message = "Couldn't read the logs from WarcraftLogs; try again in a few minutes."
            raid_nights.store_players(night["id"], {}, primary_code=None, error=message)
            raise RaidNightError(message)
        merged = raid_nights.merge_kill_counts(per_report)
        primary = max(totals, key=totals.get) if totals else None
        warning = None
        if failures:
            warning = f"{failures} of the {len(night['reports'])} logs couldn't be read; the players are from the rest."
            log.warning("Raid night %s: %s", night["id"], warning)
        raid_nights.store_players(night["id"], merged, primary_code=primary, warning=warning)
        return merged

    # --- actions (buttons, dashboard, cutoff) --------------------------------------

    async def ingest(self, codes: List[str], *, seen_at: datetime, source_message_id: Optional[int] = None):
        """New report links seen in the WarcraftLogs channel."""
        for code in codes:
            if raid_nights.find_report(code) is not None:
                continue
            info, _ = await self._report_info(code)
            try:
                night, added = raid_nights.add_report(code, info=info, seen_at=seen_at, by=None,
                                                      source_message_id=source_message_id)
            except RaidNightError:
                continue
            if added:
                log.info("Raid log %s added to raid night %s", code, night["id"])
                await self.show(night["id"])

    async def add_link(self, link: str, *, by: str, night_id: Optional[int] = None) -> dict:
        """A log added by hand (dashboard, attendance's Add log)."""
        code = extract_report_code(link or "")
        if raid_nights.find_report(code) is None:
            info, read = await self._report_info(code)
            if read and info is None:
                raise RaidNightError(f"WarcraftLogs has no report with that link. Check that it's on {raids.site()}.")
        else:
            info = None
        night, added = raid_nights.add_report(code, info=info, by=by, night_id=night_id)
        if not added:
            raise RaidNightError(f"That log is already on the raid night of {raid_nights.label(night)}.")
        await self.show(night["id"])
        return night

    async def tag(self, night_id: int, kind: str, *, by: str) -> dict:
        night = raid_nights.tag(night_id, kind, by=by)
        await self.show(night_id)
        return night

    async def reset(self, night_id: int) -> dict:
        night = raid_nights.reset(night_id)
        await self.show(night_id)
        return night

    async def finish(self, night_id: int, *, by: Optional[str], auto: bool = False) -> dict:
        """Reads the players, marks the night finished, updates attendance
        (main raids) and posts the raid-summary button."""
        night = raid_nights.require(night_id)
        if night["status"] == "processed":
            raise RaidNightError("This raid night is already finished; read its logs again instead.")
        if night["kind"] not in ("main", "alt"):
            raise RaidNightError("Tag the raid night Main raid or Alt raid first.")
        await self.read_players(night)
        night = raid_nights.mark_processed(night_id, by=by, auto=auto)
        await self.show(night_id)
        who = by or f"the {_cutoff_text()} cutoff"
        if night["kind"] == "main":
            await self._refresh_attendance(who)
        await self._post_summary_prompt(night, who=who, auto=auto)
        return night

    async def recount(self, night_id: int, *, by: str) -> dict:
        """Reads a finished night's logs again (e.g. one uploaded late)."""
        night = raid_nights.require(night_id)
        if night["status"] != "processed":
            raise RaidNightError("Finish the raid night first.")
        await self.read_players(night)
        await self.show(night_id)
        if night["kind"] == "main":
            await self._refresh_attendance(by)
        return raid_nights.require(night_id)

    async def move_report(self, code: str, night_id: Optional[int]) -> dict:
        moved = raid_nights.move_report(code, night_id)
        await self.show(moved["night"]["id"])
        if moved["deleted"]:
            await self._delete_message(moved["deleted"])
        else:
            await self.show(moved["from"])
        return moved

    async def remove_report(self, code: str) -> dict:
        removed = raid_nights.remove_report(code)
        if removed["deleted"]:
            await self._delete_message(removed["deleted"])
        else:
            await self.show(removed["from"])
        return removed

    async def _refresh_attendance(self, who: Optional[str]):
        attendance = self.bot.get_cog("AttendanceCog")
        if attendance is None:
            return
        try:
            await attendance.refresh_overview(updated_by=who)
        except Exception:
            log.exception("Couldn't update the attendance overview")

    # --- the night's message -----------------------------------------------------------

    def _channel(self):
        return self.bot.get_channel(self.repost_channel_id) if self.repost_channel_id else None

    def render(self, night: dict) -> discord.Embed:
        lines = []
        for report in night["reports"]:
            started = _local(report["start_ms"])
            title = report["title"] or report["code"]
            parts = [f"[{discord.utils.escape_markdown(title)}]({report['url']})"]
            if report["owner"]:
                parts.append(f"logged by {discord.utils.escape_markdown(report['owner'])}")
            if started:
                parts.append(f"started {started.strftime('%H:%M')}")
            lines.append("• " + " · ".join(parts))
        embed = discord.Embed(title=f"🪵 {raid_nights.label(night)}", description="\n".join(lines)[:4000] or "—",
                              color=STATUS_COLOURS.get(night["status"], discord.Color.blurple()))
        embed.add_field(name="Tag", value=KIND_SHOWN.get(night["kind"], night["kind"]), inline=True)
        embed.add_field(name="Status", value=self._status_text(night), inline=True)
        embed.set_footer(text=RAID_LOG_MARKER)
        return embed

    def _status_text(self, night: dict) -> str:
        if night["status"] == "processed":
            when = _local(night["processed_at"])
            by = night["processed_by"] or "the cutoff"
            count = len(raid_nights.players(night["id"]))
            text = f"✅ Finished by {by}" + (f", {when.strftime('%d %b %H:%M')}" if when else "")
            return f"{text}\n{count} players in boss kills"
        if night["status"] == "closed":
            return f"🔒 Closed at the {_cutoff_text()} cutoff (not tagged for a raid)"
        if night["kind"] == "untagged":
            return "Waiting for a tag"
        if night["kind"] == "other":
            return f"Tagged by {night['tagged_by'] or '?'}; closes at {_cutoff_text()}"
        return f"Tagged by {night['tagged_by'] or '?'}; finishes on its own at {_cutoff_text()}"

    def _tag_button(self, kind: str) -> discord.ui.Button:
        label, style = TAG_BUTTONS[kind]
        button = discord.ui.Button(label=label, style=style, custom_id=TAG_CUSTOM_IDS[kind])
        button.callback = functools.partial(self._on_tag_click, kind=kind)
        return button

    def _reset_button(self) -> discord.ui.Button:
        button = discord.ui.Button(label="Reset", style=discord.ButtonStyle.danger, custom_id=RESET_CUSTOM_ID)
        button.callback = self._on_reset
        return button

    def _finish_button(self) -> discord.ui.Button:
        button = discord.ui.Button(label="Finish raid", style=discord.ButtonStyle.success, custom_id=FINISH_CUSTOM_ID)
        button.callback = self._on_finish
        return button

    def _postsummary_button(self) -> discord.ui.Button:
        button = discord.ui.Button(label="📝 Post raid summary", style=discord.ButtonStyle.success,
                                   custom_id=POSTSUMMARY_CUSTOM_ID)
        button.callback = self._on_postsummary_click
        return button

    def build_view(self, night: dict) -> discord.ui.View:
        view = discord.ui.View(timeout=None)
        if night["status"] == "open":
            if night["kind"] == "untagged":
                for kind in TAG_CUSTOM_IDS:
                    view.add_item(self._tag_button(kind))
            else:
                view.add_item(self._reset_button())
                if night["kind"] in ("main", "alt"):
                    view.add_item(self._finish_button())
        link = web_links.dashboard_link(f"/raids/{night['id']}")
        if link:
            view.add_item(discord.ui.Button(label="Open on dashboard", style=discord.ButtonStyle.link, url=link))
        return view

    async def show(self, night_id: int):
        """Posts or updates the night's message (when the channel is set)."""
        night = raid_nights.get(night_id)
        channel = self._channel()
        if night is None or channel is None:
            return
        embed, view = self.render(night), self.build_view(night)
        if night["message_id"] and night["channel_id"] == channel.id:
            try:
                await channel.get_partial_message(night["message_id"]).edit(embed=embed, view=view)
                return
            except discord.NotFound:
                pass  # deleted by someone: post it again
            except discord.HTTPException:
                log.warning("Couldn't update the message of raid night %s", night_id, exc_info=True)
                return
        try:
            message = await channel.send(embed=embed, view=view)
        except discord.HTTPException:
            log.exception("Couldn't post raid night %s in the raid-log channel", night_id)
            return
        raid_nights.set_message(night_id, channel.id, message.id)

    async def _delete_message(self, night: dict):
        channel = self.bot.get_channel(night.get("channel_id") or 0)
        if channel is None or not night.get("message_id"):
            return
        try:
            await channel.get_partial_message(night["message_id"]).delete()
        except discord.HTTPException:
            pass

    # --- WarcraftLogs channel ---------------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not self.source_channel_id or message.guild is None or message.channel.id != self.source_channel_id:
            return
        texts = [message.content or ""]
        for embed in message.embeds:
            texts += [embed.url or "", embed.title or "", embed.description or ""]
            texts += [f"{field.name} {field.value}" for field in embed.fields]
        codes = report_codes_in("\n".join(texts))
        if codes:
            await self.ingest(codes, seen_at=message.created_at, source_message_id=message.id)

    # --- buttons ------------------------------------------------------------------------

    async def _night_for(self, interaction: discord.Interaction) -> Optional[dict]:
        night = raid_nights.find_by_message(interaction.message.id)
        if night is None:
            await interaction.response.send_message(OLD_LOG_TEXT, ephemeral=True)
            try:
                await interaction.message.edit(view=None)
            except discord.HTTPException:
                pass
        return night

    def _is_organizer(self, member) -> bool:
        if is_moderator(member):
            return True
        role_id = config.ORGANIZER_ROLE_ID
        return bool(role_id) and any(r.id == role_id for r in getattr(member, "roles", []))

    async def _on_tag_click(self, interaction: discord.Interaction, kind: str):
        night = await self._night_for(interaction)
        if night is None:
            return
        if not self._is_organizer(interaction.user):
            await interaction.response.send_message("Only raid organizers can tag raids.", ephemeral=True)
            return
        if night["status"] != "open":
            await interaction.response.send_message(
                "This raid night is already done; change it on the dashboard's Raids page.", ephemeral=True)
            return
        night = raid_nights.tag(night["id"], kind, by=interaction.user.display_name)
        await interaction.response.edit_message(embed=self.render(night), view=self.build_view(night))

    async def _on_reset(self, interaction: discord.Interaction):
        night = await self._night_for(interaction)
        if night is None:
            return
        if not self._is_organizer(interaction.user):
            await interaction.response.send_message("Only raid organizers can reset a tag.", ephemeral=True)
            return
        try:
            night = raid_nights.reset(night["id"])
        except RaidNightError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.edit_message(embed=self.render(night), view=self.build_view(night))

    async def _on_finish(self, interaction: discord.Interaction):
        night = await self._night_for(interaction)
        if night is None:
            return
        if not is_moderator(interaction.user):
            await interaction.response.send_message("Only moderators can finish a raid.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            night = await self.finish(night["id"], by=interaction.user.display_name)
        except RaidNightError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        count = len(raid_nights.players(night["id"]))
        extra = " Attendance is updated." if night["kind"] == "main" else ""
        await interaction.followup.send(f"Finished: {count} players were in the boss kills.{extra}", ephemeral=True)

    # --- raid summary prompt ------------------------------------------------------------

    def _prompt_channel(self):
        """The moderator channel when it's set (moderators watch it), else
        the raid-log channel."""
        for channel_id in (config.MODERATOR_CHANNEL_ID, self.repost_channel_id):
            channel = self.bot.get_channel(int(channel_id or 0))
            if channel is not None:
                return channel
        return None

    async def _post_summary_prompt(self, night: dict, *, who: str, auto: bool):
        if self.bot.get_cog("RaidSummaryCog") is None:
            return
        channel = self._prompt_channel()
        code = night.get("primary_code") or (night["reports"][0]["code"] if night["reports"] else None)
        if channel is None or not code:
            return
        tier = raids.for_zone(night.get("zone_id"))
        count = len(raid_nights.players(night["id"]))
        what = "Attendance updated" if night["kind"] == "main" else "Alt raid finished"
        text = f"🔔 **{what}**: {raid_nights.label(night)} finished by {who}, {count} players in boss kills."
        if auto:
            text += " The raid summary still needs a moderator for the loot."
        view = discord.ui.View(timeout=None)
        view.add_item(self._postsummary_button())
        try:
            message = await channel.send(text, view=view)
        except discord.HTTPException:
            log.exception("Couldn't post the raid-summary button")
            return
        self.bot.store.set(message.id, kind="raidlog_summary_prompt", report_code=code,
                           description=night.get("zone_name"), raid_type=night["kind"],
                           tier_guess=tier["name"] if tier else None)

    async def _on_postsummary_click(self, interaction: discord.Interaction):
        record = self.bot.store.get(interaction.message.id)
        if not record or record.get("kind") != "raidlog_summary_prompt":
            await interaction.response.send_message("Couldn't find this button's raid.", ephemeral=True)
            return
        if not await member_is_moderator(interaction.guild, interaction.user.id):
            await interaction.response.send_message("Only moderators can post raid summaries.", ephemeral=True)
            return
        raid_summary_cog = self.bot.get_cog("RaidSummaryCog")
        if raid_summary_cog is None:
            await interaction.response.send_message("Raid summaries are switched off.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Pick the raid and whether it was cleared, then **Continue** for the loot, a note and pictures.",
            view=RaidSummaryOptionsView(raid_summary_cog, [], preset_report_code=record["report_code"],
                                        preset_raid_type=record["raid_type"], default_tier=record.get("tier_guess")),
            ephemeral=True,
        )
        # One click starts the summary; the button goes so it isn't started twice.
        try:
            await interaction.message.edit(
                content=f"{interaction.message.content}\n✅ Started by {interaction.user.display_name}.", view=None)
        except discord.HTTPException:
            pass

    # --- for raid_summary.py's report picker ----------------------------------------------

    def get_recent_entries_for_picker(self, limit: int = 25) -> list:
        """Recent logs, newest night first (its main log first)."""
        entries = []
        for night in raid_nights.recent(limit):
            ordered = sorted(night["reports"], key=lambda r: r["code"] != night.get("primary_code"))
            for report in ordered:
                started = raid_nights.from_ms(report["start_ms"]) or datetime.fromisoformat(report["added_at"])
                label = f"{night.get('zone_name') or report['title'] or 'Report'} — {report['owner'] or 'unknown'}"
                label += f" ({started.astimezone(raid_nights.guild_timezone()).strftime('%b %d')})"
                entries.append({"label": label[:100], "report_code": report["code"],
                                "description": night.get("zone_name"), "date_guess": night["raid_date"],
                                "created_at": started})
                if len(entries) >= limit:
                    return entries
        return entries

    # --- the daily cutoff ------------------------------------------------------------------

    @tasks.loop(minutes=CUTOFF_CHECK_MINUTES)
    async def _cutoff_loop(self):
        try:
            await self.run_cutoff()
        except Exception:
            log.exception("The raid-log cutoff check failed")

    async def run_cutoff(self, now: Optional[datetime] = None):
        """Finishes tagged main and alt nights past their cutoff and closes
        the rest. A night whose logs can't be read stays open and is tried
        again on the next rounds, CUTOFF_ATTEMPTS times; then it's left for a
        moderator to finish (Raids page)."""
        for night in raid_nights.due_for_cutoff(now or datetime.now(timezone.utc)):
            if night["kind"] in ("main", "alt"):
                tries = self._cutoff_failures.get(night["id"], 0)
                if tries >= CUTOFF_ATTEMPTS:
                    continue
                try:
                    await self.finish(night["id"], by=None, auto=True)
                    log.info("Raid night %s finished at the cutoff", night["id"])
                except RaidNightError as exc:
                    self._cutoff_failures[night["id"]] = tries + 1
                    if tries + 1 >= CUTOFF_ATTEMPTS:
                        log.error("Raid night %s (%s) couldn't be finished at the cutoff: %s Finish it on the "
                                  "dashboard's Raids page.", night["id"], raid_nights.label(night), exc)
            else:
                raid_nights.close(night["id"])
                await self.show(night["id"])

    @_cutoff_loop.before_loop
    async def _before_cutoff_loop(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(RaidLogsCog(bot))
