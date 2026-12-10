"""raids.py (raids as WarcraftLogs zones, character parses with their cache)
and the parsing in wcl_client.py."""

import time
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.helpers import DatabaseTestCase

import config
import db
import raids
import wcl_client
from webapi import settings

ZONES = [
    {"id": 3002, "name": "Hyjal Summit", "encounters": [{"id": 3337, "name": "Bandalar"},
                                                         {"id": 3338, "name": "Old Gloomlurker"}],
     "difficulties": [{"id": 3, "sizes": [20]}]},
    {"id": 3001, "name": "Onyxia", "encounters": [{"id": 1084, "name": "Onyxia"}],
     "difficulties": [{"id": 3, "sizes": [40]}]},
    {"id": 3003, "name": "Barrow Deeps", "encounters": [{"id": 3483, "name": "A"}, {"id": 3484, "name": "B"},
                                                         {"id": 3485, "name": "C"}],
     "difficulties": [{"id": 3, "sizes": [10]}]},
]

RANKINGS = {"metric": "hps", "size": 20, "bestPerformanceAverage": 70.5, "medianPerformanceAverage": 60.0,
            "rankings": [{"encounter": {"id": 3337, "name": "Bandalar"}, "totalKills": 3, "rankPercent": 90.1,
                          "medianPercent": 80.0, "spec": "Holy", "fastestKill": 250000},
                         {"encounter": {"id": 3338, "name": "Old Gloomlurker"}, "totalKills": 2, "rankPercent": 50.9,
                          "medianPercent": 40.0, "spec": "Holy", "fastestKill": 0}]}


class WclParsingTests(unittest.TestCase):
    def test_parse_zone_rankings(self):
        z = wcl_client.parse_zone_rankings(3002, RANKINGS)
        self.assertEqual((z["best_average"], z["median_average"], z["kills"], z["full_clears"], z["spec"]),
                         (70.5, 60.0, 5, 2, "Holy"))
        self.assertEqual(z["bosses"][0], {"id": 3337, "name": "Bandalar", "kills": 3, "best": 90.1, "median": 80.0,
                                          "spec": "Holy", "fastest_ms": 250000})
        self.assertIsNone(z["bosses"][1]["fastest_ms"])
        self.assertEqual(wcl_client.parse_zone_rankings(1, None)["bosses"], [])

    def test_site_and_urls(self):
        with mock.patch.object(config, "WARCRAFTLOGS_SITE", " https://Forever.WarcraftLogs.com/ "):
            self.assertEqual(wcl_client.site(), "forever.warcraftlogs.com")
            self.assertEqual(wcl_client.api_url(), "https://forever.warcraftlogs.com/api/v2/client")
            self.assertEqual(wcl_client.report_url("abc", 3), "https://forever.warcraftlogs.com/reports/abc#fight=3")
            self.assertEqual(wcl_client.guild_url(838084), "https://forever.warcraftlogs.com/guild/id/838084")
        for good in ("forever.warcraftlogs.com", "www.warcraftlogs.com", "warcraftlogs.com"):
            self.assertTrue(wcl_client.is_valid_site(good), good)
        self.assertTrue(wcl_client.is_valid_site("https://forever.warcraftlogs.com/guild/id/1"))  # a pasted link
        for bad in ("evil.com", "warcraftlogs.com.evil.com", "evilwarcraftlogs.com", "a.b.warcraftlogs.com", ""):
            self.assertFalse(wcl_client.is_valid_site(bad), bad)

    def test_site_setting_is_validated(self):
        with self.assertRaises(settings.SettingError):
            settings.validate("WARCRAFTLOGS_SITE", "evil.example.com")
        self.assertEqual(settings.validate("WARCRAFTLOGS_SITE", "forever.warcraftlogs.com"),
                         "forever.warcraftlogs.com")


class FakeWcl:
    client_id = client_secret = "x"

    def __init__(self, left=900):
        self.calls = 0
        self.left = left

    def points_left(self):
        return self.left

    async def get_character_parses(self, name, slug, region, zone_ids, metric):
        self.calls += 1
        if name == "Nobody Here":
            return None
        return {"id": 1, "name": name, "hidden": False, "url": "https://forever.warcraftlogs.com/character/id/1",
                "metric": metric, "zones": [wcl_client.parse_zone_rankings(zid, RANKINGS if zid == 3002 else {})
                                            for zid in zone_ids]}


class RaidsTests(DatabaseTestCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        db.connection()  # create the database, so raids.py stores in it
        raids.store_zones(ZONES)
        self._config = mock.patch.multiple(config, RAID_ZONE_IDS=[3002, 3001], RAID_PREVIOUS_ZONE_IDS=[3002, 9999],
                                           WARCRAFTLOGS_SITE="forever.warcraftlogs.com", WARCRAFTLOGS_GUILD_ID=0,
                                           SERVER_SLUG="pvp", SERVER_REGION="EU", GUILD_NAME="Encore",
                                           WARCRAFTLOGS_CACHE_HOURS=6, WARCRAFTLOGS_RESERVE_POINTS=150)
        self._config.start()

    def tearDown(self):
        self._config.stop()
        super().tearDown()

    def test_tiers(self):
        self.assertEqual([t["name"] for t in raids.current()], ["Hyjal Summit", "Onyxia"])
        self.assertEqual([t["zone_id"] for t in raids.previous()], [9999])  # minus the current ones
        hyjal = raids.find("hyjal summit")
        self.assertEqual(hyjal["bosses"], {"Bandalar": 3337, "Old Gloomlurker": 3338})
        self.assertEqual(hyjal["size"], 20)
        self.assertEqual(raids.find(3001)["name"], "Onyxia")
        self.assertIsNone(raids.find("Karazhan"))

    def test_zone_choices(self):
        choices = raids.zone_choices()
        self.assertEqual([c[0] for c in choices], [3003, 3002, 3001, 9999])  # several bosses first, newest first
        self.assertEqual(choices[1][1], "Hyjal Summit (2 bosses, 20 players; zone 3002)")
        self.assertIn("not read from WarcraftLogs yet", choices[-1][1])

    def test_server_and_metric(self):
        self.assertEqual(raids.server()["slug"], "pvp")
        self.assertEqual(raids.server()["region"], "eu")
        self.assertEqual(raids.server_slug_for("Roleplay PvP"), "roleplay-pvp")
        self.assertEqual(raids.server_slug_for(None), "pvp")
        self.assertEqual(raids.metric_for("Healer"), "hps")
        self.assertEqual(raids.metric_for("DPS"), "dps")

    async def test_character_parses_cached(self):
        wcl = FakeWcl()
        bot = SimpleNamespace(wcl=wcl)
        first = await raids.character_parses(bot, "Murmels Andro", role="Healer")
        self.assertTrue(first["found"])
        self.assertEqual(first["metric"], "hps")
        self.assertEqual([z["name"] for z in first["zones"]], ["Hyjal Summit", "Onyxia"])
        again = await raids.character_parses(bot, "Murmels Andro", role="Healer")
        self.assertEqual(wcl.calls, 1)  # from the cache
        self.assertEqual(again["zones"], first["zones"])
        await raids.character_parses(bot, "Murmels Andro", role="Healer", force=True)
        self.assertEqual(wcl.calls, 1)  # Refresh doesn't ask again within minutes
        await raids.character_parses(bot, "Murmels Andro", role="DPS")
        self.assertEqual(wcl.calls, 2)  # another metric is another question
        missing = await raids.character_parses(bot, "Nobody Here")
        self.assertFalse(missing["found"])

    async def test_low_points(self):
        bot = SimpleNamespace(wcl=FakeWcl(left=100))
        with self.assertRaises(raids.WarcraftLogsUnavailable):
            await raids.character_parses(bot, "Murmels Andro")
        bot.wcl.left = 900
        await raids.character_parses(bot, "Murmels Andro")
        with mock.patch.object(time, "time", return_value=time.time() + 7 * 3600):
            bot.wcl.left = 100
            stale = await raids.character_parses(bot, "Murmels Andro")  # old, but better than nothing
        self.assertTrue(stale["found"])
        self.assertEqual(bot.wcl.calls, 1)

    async def test_no_keys(self):
        with self.assertRaises(raids.WarcraftLogsUnavailable):
            await raids.character_parses(SimpleNamespace(wcl=None), "Murmels Andro")


if __name__ == "__main__":
    unittest.main()
