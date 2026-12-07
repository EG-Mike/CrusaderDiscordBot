"""The Regular name tag: name_tags.py, cogs/name_tags.py and the dashboard API."""

import unittest
from types import SimpleNamespace
from unittest import mock

import discord
from aiohttp.test_utils import TestClient, TestServer

from tests.helpers import DatabaseTestCase

import config
import name_tags
from cogs import name_tags as name_tags_cog
from webapi import auth, server

REGULAR = 42
OTHER = 7


class FakeRole:
    def __init__(self, role_id, position, name="Role"):
        self.id, self.position, self.name = role_id, position, name

    def __ge__(self, other):
        return self.position >= other.position


class FakeGuild:
    def __init__(self, *, manage_nicknames=True):
        self.owner_id = 1
        self.me = SimpleNamespace(guild_permissions=SimpleNamespace(manage_nicknames=manage_nicknames),
                                  top_role=FakeRole(999, 50, "Bot"))
        self.members = []
        self.roles = {REGULAR: FakeRole(REGULAR, 5, "Regular")}

    def get_member(self, member_id):
        return next((m for m in self.members if m.id == member_id), None)

    def get_role(self, role_id):
        return self.roles.get(role_id)


def member(guild, member_id, name, *, nick=None, roles=(), top=1, bot=False):
    m = SimpleNamespace(
        id=member_id, name=name, global_name=None, nick=nick, bot=bot, guild=guild,
        roles=[FakeRole(r, 5) for r in roles], top_role=FakeRole(0, top, "Top"),
        display_avatar=SimpleNamespace(url="https://cdn/avatar.png"),
    )
    m.display_name = nick or name

    async def edit(nick=None, reason=None):
        m.nick = nick
        m.display_name = nick or m.name

    m.edit = mock.AsyncMock(side_effect=edit)
    guild.members.append(m)
    return m


class Settings(unittest.TestCase):
    def setUp(self):
        self._patches = [mock.patch.object(config, "FEATURE_NAME_TAGS_ENABLED", True),
                         mock.patch.object(config, "NAME_TAG_PREFIX", "<R>"),
                         mock.patch.object(config, "REGULAR_ROLE_ID", REGULAR),
                         mock.patch.object(config, "NAME_TAG_AUTO_ADD", True),
                         mock.patch.object(config, "NAME_TAG_AUTO_REMOVE", True)]
        for p in self._patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self._patches])


class NameTests(Settings):
    def test_add_and_strip(self):
        self.assertEqual(name_tags.add_tag("Moffel", "<R>"), "<R> Moffel")
        self.assertEqual(name_tags.add_tag("<r>Moffel", "<R>"), "<R> Moffel")  # already tagged: normalised
        self.assertEqual(name_tags.strip_tag("<R>  Moffel", "<R>"), "Moffel")
        self.assertEqual(name_tags.strip_tag("Moffel <R>", "<R>"), "Moffel <R>")
        long = name_tags.add_tag("x" * 40, "<R>")
        self.assertEqual(len(long), 32)
        self.assertTrue(long.startswith("<R> x"))

    def test_nickname_for_approval(self):
        guild = FakeGuild()
        regular = member(guild, 10, "a", roles=[REGULAR])
        fresh = member(guild, 11, "b", roles=[OTHER])
        self.assertEqual(name_tags.nickname_for(regular, "Moffel"), "<R> Moffel")
        self.assertEqual(name_tags.nickname_for(fresh, "Moffel"), "Moffel")
        with mock.patch.object(config, "FEATURE_NAME_TAGS_ENABLED", False):
            self.assertEqual(name_tags.nickname_for(regular, "Moffel"), "Moffel")

    def test_removing_restores_own_name(self):
        guild = FakeGuild()
        self.assertIsNone(name_tags.target_nick(member(guild, 10, "moffel", nick="<R> moffel"), add=False))
        self.assertEqual(name_tags.target_nick(member(guild, 11, "moffel", nick="<R> Moffel"), add=False), "Moffel")

    def test_scan_and_rename_problems(self):
        guild = FakeGuild()
        member(guild, 1, "owner", roles=[REGULAR])                    # owner: can't be renamed
        member(guild, 10, "Arthas", roles=[REGULAR])                  # missing
        member(guild, 11, "Jaina", nick="<R> Jaina", roles=[REGULAR])  # fine
        member(guild, 12, "Thrall", nick="<R> Thrall")                # stale
        member(guild, 13, "Sylvanas", roles=[REGULAR], top=80)        # above the bot
        member(guild, 14, "Bot", roles=[REGULAR], bot=True)           # bots are left alone
        result = name_tags.scan(guild)
        self.assertEqual([e["name"] for e in result["missing"]], ["Arthas", "owner", "Sylvanas"])
        self.assertEqual([e["new_name"] for e in result["stale"]], ["Thrall"])
        self.assertEqual(result["tagged"], 1)
        problems = {e["name"]: e["problem"] for e in result["missing"]}
        self.assertIsNone(problems["Arthas"])
        self.assertIn("owner", problems["owner"])
        self.assertIn("above the bot", problems["Sylvanas"])


class ListenerTests(Settings, unittest.IsolatedAsyncioTestCase):
    async def test_role_changes(self):
        guild = FakeGuild()
        cog = name_tags_cog.NameTagsCog(SimpleNamespace(user=SimpleNamespace(id=5, name="Crusader")))
        before = member(guild, 10, "Moffel")
        after = member(guild, 10, "Moffel", roles=[REGULAR])
        with mock.patch.object(name_tags_cog.audit, "record") as record:
            await cog.on_member_update(before, after)
            after.edit.assert_awaited_once()
            self.assertEqual(after.nick, "<R> Moffel")
            self.assertEqual(record.call_args.kwargs["action"], "name_tags.auto_add")

            demoted = member(guild, 10, "Moffel", nick="<R> Moffel")
            await cog.on_member_update(after, demoted)
            self.assertIsNone(demoted.nick)

            with mock.patch.object(config, "NAME_TAG_AUTO_REMOVE", False):
                kept = member(guild, 10, "Moffel", nick="<R> Moffel")
                await cog.on_member_update(after, kept)
                kept.edit.assert_not_awaited()

            unchanged = member(guild, 10, "Moffel", roles=[REGULAR, OTHER])
            await cog.on_member_update(after, unchanged)
            unchanged.edit.assert_not_awaited()


class ApiTests(Settings, DatabaseTestCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        Settings.setUp(self)
        DatabaseTestCase.setUp(self)

    def tearDown(self):
        DatabaseTestCase.tearDown(self)

    async def asyncSetUp(self):
        async def fake_levels(_bot, _user_id, fresh=False):
            return {"moderator"}

        self.guild = FakeGuild()
        self.arthas = member(self.guild, 10, "Arthas", roles=[REGULAR])
        self.thrall = member(self.guild, 12, "Thrall", nick="<R> Thrall")
        self.jaina = member(self.guild, 13, "Jaina")
        bot = SimpleNamespace(get_channel=lambda _cid: None, guilds=[self.guild], latency=0.05, is_ready=lambda: True,
                              is_closed=lambda: False, user=None, store=SimpleNamespace(items=lambda: []),
                              get_cog=lambda _name: None)
        self._api_patches = [mock.patch.object(auth, "levels_for", fake_levels),
                             mock.patch.object(auth, "guild_for", lambda _bot: self.guild)]
        for p in self._api_patches:
            p.start()
        self.client = TestClient(TestServer(server.create_app(bot)))
        await self.client.start_server()
        token = auth.create_session({"id": "111", "username": "mike_eg"})
        self.client.session.cookie_jar.update_cookies({auth.SESSION_COOKIE: token})
        self.headers = {server.CSRF_HEADER: "1"}

    async def asyncTearDown(self):
        await self.client.close()
        for p in self._api_patches:
            p.stop()

    async def call(self, method, path, body=None):
        resp = await self.client.request(method, path, json=body, headers=self.headers)
        return resp.status, await resp.json()

    async def test_scan_and_apply(self):
        status, body = await self.call("GET", "/api/name-tags")
        self.assertEqual(status, 200)
        self.assertEqual((body["tag"], body["role"]["name"]), ("<R>", "Regular"))
        self.assertEqual([e["id"] for e in body["missing"]], ["10"])
        self.assertEqual([e["id"] for e in body["stale"]], ["12"])

        # Jaina isn't Regular: the server refuses to tag her, whatever the browser sends.
        status, result = await self.call("POST", "/api/name-tags/apply", {"add": ["10", "13"], "remove": ["12"]})
        self.assertEqual(status, 200)
        self.assertEqual(result["added"]["renamed"], ["Arthas"])
        self.assertEqual(result["added"]["skipped"], ["Jaina"])
        self.assertEqual(result["removed"]["renamed"], ["<R> Thrall"])
        self.assertEqual((self.arthas.nick, self.thrall.nick, self.jaina.nick), ("<R> Arthas", None, None))

        import audit
        events = audit.search()[0]
        self.assertEqual(events[0]["action"], "name_tags.apply")
        self.assertIn("added the tag to 1", events[0]["summary"])

    async def test_validation_and_switched_off(self):
        status, _ = await self.call("POST", "/api/name-tags/apply", {"add": []})
        self.assertEqual(status, 400)
        status, _ = await self.call("POST", "/api/name-tags/apply", {"add": ["abc"]})
        self.assertEqual(status, 400)
        with mock.patch.object(config, "FEATURE_NAME_TAGS_ENABLED", False):
            status, body = await self.call("GET", "/api/name-tags")
            self.assertIn("switched off", body["problem"])
            self.assertNotIn("missing", body)
            status, _ = await self.call("POST", "/api/name-tags/apply", {"add": ["10"]})
            self.assertEqual(status, 409)


if __name__ == "__main__":
    unittest.main()
