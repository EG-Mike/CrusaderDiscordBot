"""The raid-summary forum's tags (forum_tags.py) and their dashboard API."""

import unittest
from types import SimpleNamespace
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from tests.helpers import DatabaseTestCase

import config
import forum_tags
from webapi import auth, forum_tags_api, server


def tag(tag_id, name):
    return SimpleNamespace(id=tag_id, name=name, emoji=None)


class FakeForum:
    def __init__(self, tags, may_edit=True):
        self.id, self.name = 5, "raid-summaries"
        self.available_tags = list(tags)
        self.guild = SimpleNamespace(me=object())
        self.may_edit = may_edit
        self.edits = 0

    def permissions_for(self, _member):
        return SimpleNamespace(manage_channels=self.may_edit)

    async def edit(self, *, available_tags, reason=None):
        self.edits += 1
        next_id = 1000 + len(self.available_tags)
        self.available_tags = [t if getattr(t, "id", 0) else tag(next_id + i, t.name)
                               for i, t in enumerate(available_tags)]
        return self


class Scoped(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self._config = mock.patch.multiple(
            config, RAID_ZONE_IDS=[1007], RAID_PREVIOUS_ZONE_IDS=[], TIER_TAG_IDS={},
            RAID_TYPE_TAG_IDS={"main": 11}, CLEAR_STATUS_TAG_NAMES={"full_clear": "Full Clear", "progress": "Progress"},
            RAID_SUMMARY_CREATE_TAGS=True)
        self._config.start()

    def tearDown(self):
        self._config.stop()
        super().tearDown()


class ResolveTests(Scoped):
    def test_picked_then_old_setting_then_name(self):
        forum = FakeForum([tag(11, "Mains"), tag(12, "Alts"), tag(13, "full clear"), tag(14, "Raid 1007")])
        tier = {"name": "Raid 1007", "zone_id": 1007}
        tags, missing = forum_tags.applied(forum, forum_tags.slots_for(tier, "full_clear", "main"))
        self.assertEqual([t.id for t in tags], [14, 13, 11])  # by name, by name (any case), old setting ID
        self.assertEqual(missing, [])
        forum_tags.pick("main", 12)
        tags, _ = forum_tags.applied(forum, forum_tags.slots_for(tier, "progress", "main"))
        self.assertEqual([t.id for t in tags], [14, 12])
        _, missing = forum_tags.applied(forum, forum_tags.slots_for(tier, "progress", "alt"))
        self.assertEqual([s["name"] for s in missing], ["Progress", "Alt raid"])
        with self.assertRaises(forum_tags.ForumTagError):
            forum_tags.pick("nonsense", 1)

    def test_deleted_tag_no_longer_matches(self):
        forum_tags.pick("alt", 99)
        forum = FakeForum([tag(12, "Alts")])
        self.assertIsNone(forum_tags.resolve(forum.available_tags, forum_tags.type_slot("alt")))


class CreateTests(Scoped, unittest.IsolatedAsyncioTestCase):
    async def test_creates_missing_and_remembers_them(self):
        forum = FakeForum([tag(11, "Main raid")])
        made = await forum_tags.create_missing(forum, forum_tags.slots())
        self.assertEqual(made["created"], ["Alt raid", "Full Clear", "Progress", "Raid 1007"])
        self.assertEqual(forum.edits, 1)
        # remembered by ID: renaming one in Discord keeps it matched
        forum.available_tags[-1].name = "🔥 Hyjal"
        _, missing = forum_tags.applied(forum, forum_tags.slots())
        self.assertEqual(missing, [])
        again = await forum_tags.create_missing(forum, forum_tags.slots())
        self.assertEqual(again["created"], [])
        self.assertEqual(forum.edits, 1)

    async def test_twenty_tags_and_permission(self):
        full = FakeForum([tag(100 + i, f"Old raid {i}") for i in range(1, 19)])
        made = await forum_tags.create_missing(full, forum_tags.slots())
        self.assertEqual(made["created"], ["Main raid", "Alt raid"])
        self.assertEqual(made["skipped"], ["Full Clear", "Progress", "Raid 1007"])
        with self.assertRaises(forum_tags.ForumTagError):
            await forum_tags.create_missing(FakeForum([], may_edit=False), forum_tags.slots())


class ApiTests(Scoped, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.levels = {"admin", "moderator"}

        async def fake_levels(_bot, _user_id, fresh=False):
            return set(self.levels)

        self.forum = FakeForum([tag(11, "Main raid")])
        guild = SimpleNamespace(id=1, name="Test", icon=None, member_count=1, members=[], roles=[],
                                get_member=lambda i: None, get_role=lambda i: None)
        bot = SimpleNamespace(guilds=[guild], latency=0.05, is_ready=lambda: True, is_closed=lambda: False, user=None,
                              store=SimpleNamespace(items=lambda: []), get_channel=lambda cid: None,
                              get_cog=lambda name: None)
        self._patches = [mock.patch.object(auth, "levels_for", fake_levels),
                         mock.patch.object(forum_tags_api, "_forum", lambda request: self.forum)]
        for p in self._patches:
            p.start()
        self.client = TestClient(TestServer(server.create_app(bot)))
        await self.client.start_server()
        self.client.session.cookie_jar.update_cookies(
            {auth.SESSION_COOKIE: auth.create_session({"id": "111", "username": "mike_eg"})})
        self.headers = {server.CSRF_HEADER: "1"}

    async def asyncTearDown(self):
        await self.client.close()
        for p in self._patches:
            p.stop()

    async def test_pick_and_create(self):
        data = await (await self.client.get("/api/raid-summary/forum-tags")).json()
        self.assertEqual(data["forum"]["name"], "raid-summaries")
        self.assertEqual(data["slots"][0]["tag"], {"id": "11", "name": "Main raid", "how": "earlier"})
        resp = await self.client.post("/api/raid-summary/forum-tags", json={"slot": "alt", "tag_id": "11"},
                                      headers=self.headers)
        self.assertEqual((await resp.json())["slots"][1]["picked"], "11")
        resp = await self.client.post("/api/raid-summary/forum-tags", json={"slot": "alt", "tag_id": "999"},
                                      headers=self.headers)
        self.assertEqual(resp.status, 400)  # not in the forum
        resp = await self.client.post("/api/raid-summary/forum-tags/create", headers=self.headers)
        self.assertEqual((await resp.json())["created"], ["Full Clear", "Progress", "Raid 1007"])

    async def test_moderators_are_refused(self):
        self.levels = {"moderator"}
        resp = await self.client.get("/api/raid-summary/forum-tags")
        self.assertEqual(resp.status, 403)


if __name__ == "__main__":
    unittest.main()
