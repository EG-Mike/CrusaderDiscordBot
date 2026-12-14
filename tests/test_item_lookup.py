"""Item names and icons for raid summary loot: Blizzard first, Wowhead's
tooltip service for what Blizzard lacks (new Forever items have an icon on
Blizzard but no item record yet)."""

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import config
import wowhead
from cogs.raid_summary import RaidSummaryCog


class FakeResponse:
    def __init__(self, status, data):
        self.status, self._data = status, data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise wowhead.aiohttp.ClientResponseError(None, (), status=self.status)

    async def json(self, content_type=None):
        return self._data


class FakeSession:
    def __init__(self, status, data):
        self.status, self.data, self.calls = status, data, []

    def get(self, url, params=None, headers=None):
        self.calls.append((url, params))
        return FakeResponse(self.status, self.data)


class TooltipTests(unittest.IsolatedAsyncioTestCase):
    async def test_asks_the_configured_game_version(self):
        session = FakeSession(200, {"name": "Last Seer's Handwraps", "quality": 4, "icon": "INV_Gauntlets_23"})
        with mock.patch.object(config, "WOWHEAD_DATA_ENV", 16, create=True):
            found = await wowhead.tooltip("item", 278508, session=session)
        self.assertEqual(found, {"name": "Last Seer's Handwraps", "icon": "inv_gauntlets_23", "quality": 4})
        self.assertEqual(session.calls, [("https://nether.wowhead.com/tooltip/item/278508", {"dataEnv": "16"})])

    async def test_unknown_is_none(self):
        self.assertIsNone(await wowhead.tooltip("item", 1, session=FakeSession(404, {"error": "Entity not found"})))


class ClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.client = wowhead.WowheadClient(cache_path=os.path.join(self.dir.name, "cache.json"))
        wowhead.PACE_SECONDS, self._pace = 0, wowhead.PACE_SECONDS

    def tearDown(self):
        wowhead.PACE_SECONDS = self._pace
        self.dir.cleanup()

    async def test_found_items_are_cached_per_game_version(self):
        lookup = mock.AsyncMock(return_value={"name": "Belt of Fallen Kingdoms", "icon": "inv_belt_33", "quality": 4})
        with mock.patch.object(wowhead, "tooltip", lookup), mock.patch.object(config, "WOWHEAD_DATA_ENV", 16, create=True):
            item = await self.client.get_item(278513)
            await self.client.get_item(278513)
        self.assertEqual(item["name"], "Belt of Fallen Kingdoms")
        self.assertEqual(item["icon_url"], "https://wow.zamimg.com/images/wow/icons/large/inv_belt_33.jpg")
        self.assertEqual(lookup.await_count, 1)
        with mock.patch.object(wowhead, "tooltip", lookup), mock.patch.object(config, "WOWHEAD_DATA_ENV", 5, create=True):
            await self.client.get_item(278513)
        self.assertEqual(lookup.await_count, 2)  # another game version: asked again

    async def test_failures_are_placeholders_and_not_cached(self):
        lookup = mock.AsyncMock(side_effect=[wowhead.aiohttp.ClientError(), None])
        with mock.patch.object(wowhead, "tooltip", lookup):
            first = await self.client.get_item(5)
            second = await self.client.get_item(5)
        self.assertEqual((first["name"], first["icon_url"]), ("Item #5", None))
        self.assertEqual(second["name"], "Item #5")
        self.assertEqual(lookup.await_count, 2)


class LootItemTests(unittest.IsolatedAsyncioTestCase):
    def cog(self, blizzard_result, wowhead_result):
        blizzard = None
        if blizzard_result is not None:
            blizzard = SimpleNamespace(get_item=mock.AsyncMock(return_value=blizzard_result))
        bot = SimpleNamespace(blizzard=blizzard, wowhead=SimpleNamespace(get_item=mock.AsyncMock(return_value=wowhead_result)))
        return SimpleNamespace(bot=bot)

    async def get(self, cog, item_id=278508):
        with mock.patch.object(config, "ITEM_LINK_URL", "https://example.test/item={id}", create=True):
            return await RaidSummaryCog._get_item_data(cog, item_id)

    async def test_blizzard_icon_with_wowhead_name(self):
        cog = self.cog({"id": 278508, "name": "Item #278508", "icon_slug": "132957",
                        "icon_url": "https://render.example/132957.jpg", "quality": None},
                       {"id": 278508, "name": "Last Seer's Handwraps", "icon_slug": "inv_gauntlets_23",
                        "icon_url": "https://wow.zamimg.com/x.jpg", "quality": 4})
        item = await self.get(cog)
        self.assertEqual((item["name"], item["quality"], item["icon_url"]),
                         ("Last Seer's Handwraps", 4, "https://render.example/132957.jpg"))
        self.assertTrue(item["wowhead_url"])

    async def test_blizzard_complete_skips_wowhead(self):
        cog = self.cog({"id": 1, "name": "Sword", "icon_slug": "a", "icon_url": "https://render.example/a.jpg",
                        "quality": 3}, None)
        item = await self.get(cog, 1)
        self.assertEqual(item["name"], "Sword")
        cog.bot.wowhead.get_item.assert_not_awaited()

    async def test_without_blizzard_keys(self):
        cog = self.cog(None, {"id": 2, "name": "Ring", "icon_slug": "r", "icon_url": "https://z/r.jpg", "quality": 4})
        self.assertEqual((await self.get(cog, 2))["name"], "Ring")

    async def test_nobody_knows_it(self):
        cog = self.cog({"id": 3, "name": "Item #3", "icon_slug": None, "icon_url": None, "quality": None},
                       {"id": 3, "name": "Item #3", "icon_slug": None, "icon_url": None, "quality": None})
        item = await self.get(cog, 3)
        self.assertEqual((item["name"], item["icon_url"]), ("Item #3", None))


if __name__ == "__main__":
    unittest.main()
