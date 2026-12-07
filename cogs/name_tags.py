"""
Regular name tag, Discord side (name_tags.py): when a member gets the
Regular role the bot puts the tag in front of their server nickname
("<R> Moffel"), and when they lose it the tag comes off again. Each
direction can be switched off (NAME_TAG_AUTO_ADD / NAME_TAG_AUTO_REMOVE);
the dashboard's Name tags page fixes everyone else in one go.

Renames are recorded in the audit trail as the bot's own actions.
"""

import logging

import discord
from discord.ext import commands

import audit
import config
import name_tags

log = logging.getLogger("wow-apply-bot.name_tags")


class NameTagsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _audit(self, member: discord.Member, action: str, summary: str, before: str, after: str):
        me = self.bot.user
        audit.record(source="discord", kind="name_tag", action=action, summary=summary,
                     actor_id=getattr(me, "id", None), actor_name=getattr(me, "name", None) or "bot",
                     target=member.id, details={"member_id": str(member.id), "before": before, "after": after})

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if not name_tags.active():
            return
        had, has = name_tags.has_role(before), name_tags.has_role(after)
        if had == has:
            return
        add = has
        if (add and not config.NAME_TAG_AUTO_ADD) or (not add and not config.NAME_TAG_AUTO_REMOVE):
            return
        if not name_tags.needs(after, add):
            return
        old_name = after.display_name
        new_name = name_tags.target_nick(after, add) or after.global_name or after.name
        reason = "Got the Regular role" if add else "Lost the Regular role"
        problem = await name_tags.rename(after, add, reason)
        if problem:
            log.warning("Name tag: couldn't %s the tag %s %s: %s", "add" if add else "remove",
                        "to" if add else "from", old_name, problem)
            return
        what = "Added the name tag" if add else "Removed the name tag"
        self._audit(after, "name_tags.auto_add" if add else "name_tags.auto_remove",
                    f"{what}: {old_name} → {new_name} ({reason.lower()})", old_name, new_name)


async def setup(bot: commands.Bot):
    await bot.add_cog(NameTagsCog(bot))
