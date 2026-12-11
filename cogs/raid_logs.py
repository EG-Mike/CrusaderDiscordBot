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
    every log of it. A log that covers several raids (everyone in Onyxia,
    then two Hyjal groups) is cut per raid once its fights are read, and
    each part joins the night of the players it shares (raid_nights.cut).
  - Organizers tag the night Main raid, Alt raid or Other, helped by the
    bot's guess (raid_nights.suggest: the raid and its start time against
    the main raid days), which it can also set itself (RAID_LOG_AUTO_TAG).
  - Every RAID_LOG_CHECK_MINUTES the logs of running nights are read (about
    three points each, every log once): their fights, cut per raid. A night with no new events for
    RAID_LOG_IDLE_MINUTES is over and, when tagged main or alt, finished
    (RAID_LOG_FINISH_WHEN_OVER); if it gets new fights before the cutoff,
    it's read again once it's over again.
  - Moderators can click Finish raid any time, and it finishes on its own
    at the daily cutoff (RAID_LOG_AUTO_SUMMARIZE_TIME in GUILD_TIMEZONE),
    the fallback for a log left running. Finishing reads who
    was in the boss kills from every log of the night (stored on the
    night, so attendance never asks WarcraftLogs again), updates the
    attendance overview for a main raid, and posts the "Post raid
    summary" button for a moderator, or posts the summary itself
    (RAID_AFTER_MAIN / RAID_AFTER_ALT; the loot is added afterwards with the
    summary's own button).
    Nights still untagged or "Other" at the cutoff are closed; tagging
    one later (dashboard) opens it again.
  - Everything the buttons do is an interaction-free method here
    (add_link, tag, reset, finish, recount, post_summary, move_report,
    remove_report),
    which the dashboard's Raids page calls too.

Messages posted before raid nights existed (the TBC logs) answer that
they can't be changed any more.
"""

import functools
import logging
from datetime import datetime, timezone
from typing import Collection, List, Optional

import discord
from discord.ext import commands, tasks

import bot_messages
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
CHECK_MINUTES_RANGE = (5, 60)
FINISH_ATTEMPTS = 6  # tries (one per check) to finish a night whose logs can't be read, then leave it to a moderator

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
        self._finish_failures = {}  # night id -> failed tries to finish it on its own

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
        self._check_loop.change_interval(minutes=self._check_minutes())
        if not self._check_loop.is_running():
            self._check_loop.start()

    def cog_unload(self):
        self._check_loop.cancel()

    # --- WarcraftLogs ------------------------------------------------------------

    def _wcl_ready(self) -> bool:
        client = getattr(self.bot, "wcl", None)
        return bool(client and client.client_id and client.client_secret)

    async def _report_info(self, code: str):
        """(info with fights, or None; read): read is False when WarcraftLogs
        couldn't be asked (no key, an error), so a missing report isn't
        assumed. About three points."""
        if not self._wcl_ready():
            return None, False
        try:
            return await self.bot.wcl.get_report_fights(code), True
        except Exception:
            log.warning("Couldn't read WarcraftLogs report %s", code, exc_info=True)
            return None, False

    async def read_players(self, night: dict, *, read: Collection[str] = ()) -> dict:
        """Reads the fights of every log of the night again (cut per raid,
        so only this raid's part counts) and stores who was in its boss
        kills: per name the most kills in any log. Returns the merged
        {name: kills}; raises RaidNightError when no log could be read and
        none was read before. About three points per log; logs in `read`
        were just read (this round of the watch) and aren't asked again."""
        if not night["reports"]:
            raise RaidNightError("This raid night has no logs.")
        if not self._wcl_ready():
            raise RaidNightError("WarcraftLogs isn't set up (Settings, Integrations).")
        failures = 0
        for report in night["reports"]:
            code = report["code"]
            if code in read:
                continue
            try:
                info = await self.bot.wcl.get_report_fights(code)
            except Exception:
                log.warning("Couldn't read the fights of WarcraftLogs report %s", code, exc_info=True)
                failures += 1
                continue
            if info:
                await self.apply_report(code, info, skip=night["id"])
                if self.bot.wcl.summary_is_older_than(code, info.get("end_ms")):
                    self.bot.wcl.invalidate_report(code)
        per_log = raid_nights.piece_kills(night["id"])
        if failures == len(night["reports"]) and not per_log:
            message = "Couldn't read the logs from WarcraftLogs; try again in a few minutes."
            raid_nights.store_players(night["id"], {}, primary_code=None, error=message)
            raise RaidNightError(message)
        merged = raid_nights.merge_kill_counts(list(per_log.values()))
        totals = {code: sum(kills.values()) for code, kills in per_log.items()}
        primary = max(totals, key=totals.get) if totals else None
        warning = None
        if failures:
            warning = (f"{failures} of the {len(night['reports'])} logs couldn't be read now; the players are "
                       "from the rest and what was read before.")
            log.warning("Raid night %s: %s", night["id"], warning)
        raid_nights.store_players(night["id"], merged, primary_code=primary, warning=warning)
        return merged

    async def apply_report(self, code: str, info: dict, *, skip: Optional[int] = None) -> dict:
        """Stores a log's fights (raid_nights.update_report: cut per raid)
        and updates the messages of the nights that changed, deleting those
        of nights left empty. `skip`: a night whose message the caller
        updates itself."""
        result = raid_nights.update_report(code, info)
        for night in result["deleted"]:
            await self._delete_message(night)
        for night_id in result["nights"]:
            if night_id != skip:
                await self.show(night_id)
        return result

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
                for night_id in raid_nights.nights_of(code):
                    await self.show(night_id)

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
        for shown in raid_nights.nights_of(code):
            await self.show(shown)
        return night

    async def tag(self, night_id: int, kind: str, *, by: str) -> dict:
        night = raid_nights.tag(night_id, kind, by=by)
        await self.show(night_id)
        return night

    async def reset(self, night_id: int) -> dict:
        night = raid_nights.reset(night_id)
        await self.show(night_id)
        return night

    async def finish(self, night_id: int, *, by: Optional[str], auto: bool = False,
                     reason: Optional[str] = None, read: Collection[str] = ()) -> dict:
        """Reads the players, marks the night finished, updates attendance
        (main raids) and posts the raid-summary button. `reason` says what
        finished it when no person did (the cutoff by default)."""
        night = raid_nights.require(night_id)
        if night["status"] == "processed":
            raise RaidNightError("This raid night is already finished; read its logs again instead.")
        if night["kind"] not in ("main", "alt"):
            raise RaidNightError("Tag the raid night Main raid or Alt raid first.")
        await self.read_players(night, read=read)
        night = raid_nights.mark_processed(night_id, by=by, auto=auto)
        await self.show(night_id)
        who = by or reason or f"the {_cutoff_text()} cutoff"
        if night["kind"] == "main":
            await self._refresh_attendance(who)
        await self._after_finish(night, who=who)
        return raid_nights.require(night_id)

    async def _after_finish(self, night: dict, *, who: str):
        """RAID_AFTER_MAIN / RAID_AFTER_ALT: nothing, the summary button for
        moderators, or the summary itself (the button when that fails)."""
        action = raid_nights.after_action(night["kind"])
        if action == "nothing" or self.bot.get_cog("RaidSummaryCog") is None:
            return
        if action == "post" and self._covers_other_raids(night):
            log.info("Raid night %s: its log covers other raids too, so a moderator posts the summary", night["id"])
            action = "prompt"
        if action == "post":
            try:
                await self.post_summary(night["id"])
                return
            except RaidNightError as exc:
                log.warning("Raid night %s: the raid summary couldn't be posted by itself: %s", night["id"], exc)
        await self._post_summary_prompt(night, who=who)

    @staticmethod
    def _covers_other_raids(night: dict) -> bool:
        """The night's main log also has other raids in it: a summary of the
        whole log would mix them, so it isn't posted without a moderator."""
        code = night.get("primary_code")
        return any(r["code"] == code and r.get("split") for r in night["reports"])

    async def post_summary(self, night_id: int) -> dict:
        """Posts a finished night's raid summary without loot (added
        afterwards with its button) and tells moderators. Raises
        RaidNightError, after storing why, when it can't."""
        night = raid_nights.require(night_id)
        if night["status"] != "processed" or night["kind"] not in ("main", "alt"):
            raise RaidNightError("Finish the raid night as a main or alt raid first.")
        if night.get("summary_url"):
            raise RaidNightError("This raid night's summary is already posted.")
        summaries = self.bot.get_cog("RaidSummaryCog")
        if summaries is None:
            raise RaidNightError("Raid summaries are switched off (Settings, Features).")
        code = night.get("primary_code") or (night["reports"][0]["code"] if night["reports"] else None)
        if not code:
            raise RaidNightError("This raid night has no logs.")
        result = await summaries.post_automatically(code, night.get("zone_id"), night["kind"])
        if not result["ok"]:
            raid_nights.set_summary(night_id, error=result["error"])
            raise RaidNightError(result["error"])
        url = result["thread"].jump_url
        missing = result.get("missing_tags") or []
        raid_nights.set_summary(night_id, url=url,
                                warning="Posted without the forum tags " + ", ".join(missing) + "." if missing else None)
        await self._tell_moderators(bot_messages.text("raid_summary_posted", link=url, **self._raid_values(night)))
        await self.show(night_id)
        return raid_nights.require(night_id)

    @staticmethod
    def _raid_values(night: dict) -> dict:
        return {"raid": raid_nights.label(night), "kind": raid_nights.KIND_LABELS.get(night["kind"], night["kind"]),
                "players": str(len(raid_nights.players(night["id"])))}

    async def _tell_moderators(self, text: str, view: Optional[discord.ui.View] = None):
        channel = self._prompt_channel()
        if channel is None:
            return None
        try:
            return await channel.send(text, view=view) if view else await channel.send(text)
        except discord.HTTPException:
            log.exception("Couldn't post in the moderator channel")
            return None

    async def recount(self, night_id: int, *, by: Optional[str], read: Collection[str] = ()) -> dict:
        """Reads a finished night's logs again (e.g. one uploaded late)."""
        night = raid_nights.require(night_id)
        if night["status"] != "processed":
            raise RaidNightError("Finish the raid night first.")
        await self.read_players(night, read=read)
        await self.show(night_id)
        if night["kind"] == "main":
            await self._refresh_attendance(by)
        return raid_nights.require(night_id)

    async def move_report(self, code: str, night_id: Optional[int], *, from_night: Optional[int] = None) -> dict:
        moved = raid_nights.move_report(code, night_id, from_night=from_night)
        await self.show(moved["night"]["id"])
        if moved["deleted"]:
            await self._delete_message(moved["deleted"])
        else:
            await self.show(moved["from"])
        return moved

    async def remove_report(self, code: str, *, from_night: Optional[int] = None) -> dict:
        removed = raid_nights.remove_report(code, from_night=from_night)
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
            if report.get("split"):
                parts.append(f"{report['zone_name'] or 'this raid'} part only")
            lines.append("• " + " · ".join(parts))
        embed = discord.Embed(title=f"🪵 {raid_nights.label(night)}", description="\n".join(lines)[:4000] or "—",
                              color=STATUS_COLOURS.get(night["status"], discord.Color.blurple()))
        tag = KIND_SHOWN.get(night["kind"], night["kind"])
        if night["kind"] != "untagged" and night["tagged_by"] == raid_nights.BOT_TAGGER:
            tag += " (by the bot)"
        embed.add_field(name="Tag", value=tag, inline=True)
        embed.add_field(name="Status", value=self._status_text(night), inline=True)
        suggestion = self._suggestion(night)
        if suggestion and night["kind"] == "untagged":
            kind, why = suggestion
            embed.add_field(name="Suggested", value=f"{KIND_SHOWN[kind]}: {why}" if kind else why, inline=False)
        embed.set_footer(text=RAID_LOG_MARKER)
        return embed

    @staticmethod
    def _suggestion(night: dict):
        """(kind or None, why) while suggestions are on and the night is
        open, else None."""
        if night["status"] != "open" or raid_nights.auto_tag_mode() == "off":
            return None
        return raid_nights.suggest(night)

    def _status_text(self, night: dict) -> str:
        over = ""
        if night.get("ended_ms"):
            last = _local(night["ended_ms"])
            over = f"\nRaid looks over (nothing new since {last.strftime('%H:%M')})" if last else ""
        if night["status"] == "processed":
            when = _local(night["processed_at"])
            by = night["processed_by"] or "the bot"
            count = len(raid_nights.players(night["id"]))
            text = f"✅ Finished by {by}" + (f", {when.strftime('%d %b %H:%M')}" if when else "")
            text += f"\n{count} players in boss kills"
            if night.get("summary_url"):
                text += f"\n[Raid summary]({night['summary_url']})"
            return text
        if night["status"] == "closed":
            return f"🔒 Closed at the {_cutoff_text()} cutoff (not tagged for a raid)"
        if night["kind"] == "untagged":
            return "Waiting for a tag" + over
        if night["kind"] == "other":
            return f"Tagged by {night['tagged_by'] or '?'}; closes at {_cutoff_text()}" + over
        when = f"finishes on its own at {_cutoff_text()}"
        if config.RAID_LOG_FINISH_WHEN_OVER and int(config.RAID_LOG_IDLE_MINUTES or 0) > 0:
            when = f"finishes on its own when it's over, at {_cutoff_text()} at the latest"
        return f"Tagged by {night['tagged_by'] or '?'}; {when}" + over

    def _tag_button(self, kind: str, suggested: Optional[str] = None) -> discord.ui.Button:
        label, style = TAG_BUTTONS[kind]
        if suggested:  # the bot's guess stands out, the others step back
            style = discord.ButtonStyle.success if kind == suggested else discord.ButtonStyle.secondary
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
                suggested = (self._suggestion(night) or (None, ""))[0]
                for kind in TAG_CUSTOM_IDS:
                    view.add_item(self._tag_button(kind, suggested))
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

    async def _post_summary_prompt(self, night: dict, *, who: str):
        code = night.get("primary_code") or (night["reports"][0]["code"] if night["reports"] else None)
        if not code:
            return
        tier = raids.for_zone(night.get("zone_id"))
        view = discord.ui.View(timeout=None)
        view.add_item(self._postsummary_button())
        message = await self._tell_moderators(
            bot_messages.text("raid_summary_prompt", who=who, **self._raid_values(night)), view)
        if message is None:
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

    # --- watching running raids and the daily cutoff ---------------------------------

    @staticmethod
    def _check_minutes() -> int:
        low, high = CHECK_MINUTES_RANGE
        try:
            return min(high, max(low, int(config.RAID_LOG_CHECK_MINUTES)))
        except (TypeError, ValueError):
            return 10

    @tasks.loop(minutes=10)
    async def _check_loop(self):
        try:
            await self.run_cutoff()
        except Exception:
            log.exception("The raid-log cutoff check failed")
        try:
            await self.watch()
        except Exception:
            log.exception("Checking the running raids' logs failed")
        minutes = self._check_minutes()
        if self._check_loop.minutes != minutes:  # a live setting
            self._check_loop.change_interval(minutes=minutes)

    async def run_cutoff(self, now: Optional[datetime] = None):
        """Finishes tagged main and alt nights past their cutoff and closes
        the rest. A night whose logs can't be read stays open and is tried
        again on the next rounds, FINISH_ATTEMPTS times; then it's left for a
        moderator to finish (Raids page)."""
        for night in raid_nights.due_for_cutoff(now or datetime.now(timezone.utc)):
            if night["kind"] in ("main", "alt"):
                await self._finish_on_its_own(night, reason=f"the {_cutoff_text()} cutoff")
            else:
                raid_nights.close(night["id"])
                await self.show(night["id"])

    async def _finish_on_its_own(self, night: dict, *, reason: str, read: Collection[str] = ()):
        tries = self._finish_failures.get(night["id"], 0)
        if tries >= FINISH_ATTEMPTS:
            return
        try:
            await self.finish(night["id"], by=None, auto=True, reason=reason, read=read)
            log.info("Raid night %s finished by %s", night["id"], reason)
        except RaidNightError as exc:
            self._finish_failures[night["id"]] = tries + 1
            if tries + 1 >= FINISH_ATTEMPTS:
                log.error("Raid night %s (%s) couldn't be finished on its own: %s Finish it on the "
                          "dashboard's Raids page.", night["id"], raid_nights.label(night), exc)

    async def watch(self, now: Optional[datetime] = None):
        """Reads the logs of running nights, every log once (about three
        points each): they're cut per raid, so a log that went on into
        another raid puts that part on its own night. A guessed tag is set
        when the bot tags nights itself, a night with no new fights of its
        raid for RAID_LOG_IDLE_MINUTES is over (and finished, for main and
        alt nights, with RAID_LOG_FINISH_WHEN_OVER), and a night finished
        that way that got new fights is read again once it's over again.
        Nothing is asked when suggestions and the end check are both off."""
        idle = max(0, int(config.RAID_LOG_IDLE_MINUTES or 0))
        mode = raid_nights.auto_tag_mode()
        if (not idle and mode == "off") or not self._wcl_ready():
            return
        now = now or datetime.now(timezone.utc)

        def followed(night):  # finished nights are only watched to read them again when they go on
            return night["status"] != "processed" or (idle and config.RAID_LOG_FINISH_WHEN_OVER)

        nights = [n for n in raid_nights.watched(now) if followed(n)]
        before = {n["id"]: self._shown_state(n) for n in nights}
        codes = list(dict.fromkeys(r["code"] for n in nights for r in n["reports"]))
        read = set()
        for code in codes:
            info, _ = await self._report_info(code)
            if info:
                read.add(code)
                if self.bot.wcl.summary_is_older_than(code, info.get("end_ms")):
                    self.bot.wcl.invalidate_report(code)  # a summary read mid-raid
                result = raid_nights.update_report(code, info)
                for gone in result["deleted"]:
                    before.pop(gone["id"], None)
                    await self._delete_message(gone)
        for night in raid_nights.watched(now):
            if not followed(night):
                continue
            if mode == "tag" and night["status"] == "open" and night["kind"] == "untagged" \
                    and not night["auto_tagged"]:
                kind, _ = raid_nights.suggest(night)
                if kind and raid_nights.auto_tag(night["id"], kind):
                    log.info("Raid night %s tagged %s by the bot", night["id"], kind)
                    night = raid_nights.require(night["id"])
            last = raid_nights.last_activity_ms(night)
            if night["ended_ms"] and last and last > night["ended_ms"]:
                night = raid_nights.clear_ended(night["id"])
            just_ended = False
            if not night["ended_ms"] and raid_nights.is_over(night, now, idle):
                night = raid_nights.mark_ended(night["id"], last)
                just_ended = True
            if night["ended_ms"] and config.RAID_LOG_FINISH_WHEN_OVER:
                if night["status"] == "open" and night["kind"] in ("main", "alt"):
                    await self._finish_on_its_own(night, reason="the end of the raid", read=read)
                    continue
                if night["status"] == "processed" and just_ended:
                    try:
                        await self.recount(night["id"], by=None, read=read)
                        log.info("Raid night %s read again: it went on after being finished", night["id"])
                        if night.get("summary_url"):
                            await self._tell_moderators(bot_messages.text(
                                "raid_summary_outdated", link=night["summary_url"], **self._raid_values(night)))
                    except RaidNightError as exc:
                        log.warning("Raid night %s couldn't be read again: %s", night["id"], exc)
                    continue
            if self._shown_state(raid_nights.require(night["id"])) != before.get(night["id"]):
                await self.show(night["id"])

    def _shown_state(self, night: dict) -> tuple:
        """What the night's message depends on, to edit it only on change."""
        return (night["kind"], night["status"], night["ended_ms"], night["zone_id"], self._suggestion(night),
                tuple((r["code"], r.get("split")) for r in night["reports"]))

    @_check_loop.before_loop
    async def _before_check_loop(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(RaidLogsCog(bot))
