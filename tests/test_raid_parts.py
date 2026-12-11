"""One raid's part of a log (wcl_client.part_ref): the summary reads only its
fights; and the raid day running past midnight (a morning cutoff)."""

import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from tests.helpers import DatabaseTestCase
from tests.test_raid_nights import (ANETHERON, EVENING, HYJAL, MINUTE, ONYXIA_BOSS, TEAM_A, TEAM_B,
                                    WINTERCHILL, Scoped, evening_log, store_raids)

import config
import raid_nights
import wcl_client


class RefTests(unittest.TestCase):
    def test_part_refs(self):
        self.assertEqual(wcl_client.part_ref("AAAAaaaa1111", 1002), "AAAAaaaa1111:1002")
        self.assertEqual(wcl_client.part_ref("AAAAaaaa1111", None), "AAAAaaaa1111")
        self.assertEqual(wcl_client.split_ref("AAAAaaaa1111:1002"), ("AAAAaaaa1111", 1002))
        self.assertEqual(wcl_client.split_ref("AAAAaaaa1111"), ("AAAAaaaa1111", None))
        self.assertEqual(wcl_client.extract_report_code("AAAAaaaa1111:1002"), "AAAAaaaa1111:1002")
        self.assertEqual(wcl_client.extract_report_code("https://x.warcraftlogs.com/reports/AAAAaaaa1111#fight=2"),
                         "AAAAaaaa1111")
        with mock.patch.object(config, "WARCRAFTLOGS_SITE", "forever.warcraftlogs.com"):
            self.assertEqual(wcl_client.report_url("AAAAaaaa1111:1002", 7),
                             "https://forever.warcraftlogs.com/reports/AAAAaaaa1111#fight=7")


class SummaryRefTests(Scoped):
    def test_summary_ref_and_its_night(self):
        store_raids()
        raid_nights.add_report("AAAAaaaa1111", info=evening_log(TEAM_A, hyjal_until=80))
        raid_nights.add_report("BBBBbbbb2222", info=evening_log(TEAM_B, onyxia=False, hyjal_until=80))
        self.assertEqual(raid_nights.summary_ref("AAAAaaaa1111", HYJAL), "AAAAaaaa1111:1002")
        self.assertEqual(raid_nights.summary_ref("AAAAaaaa1111", None), "AAAAaaaa1111")
        self.assertEqual(raid_nights.summary_ref("BBBBbbbb2222", HYJAL), "BBBBbbbb2222")  # one raid: the whole log
        onyxia = raid_nights.night_of_ref("AAAAaaaa1111:1001")
        hyjal = raid_nights.night_of_ref("AAAAaaaa1111:1002")
        self.assertEqual(raid_nights.get(onyxia)["zone_name"], "Onyxia's Lair")
        self.assertEqual(raid_nights.get(hyjal)["zone_name"], "Hyjal Summit")
        self.assertEqual(raid_nights.night_of_ref("BBBBbbbb2222"), raid_nights.find_report("BBBBbbbb2222")["night_id"])


def raw_fight(fight_id, encounter, start_min, kill, map_id, players):
    return {"id": fight_id, "name": "x", "encounterID": encounter, "kill": kill, "difficulty": None,
            "startTime": (start_min + 20) * MINUTE, "endTime": (start_min + 25) * MINUTE, "bossPercentage": None,
            "fightPercentage": None, "friendlyPlayers": players, "gameZone": {"id": map_id}}


class PartSummaryTests(DatabaseTestCase, unittest.IsolatedAsyncioTestCase):
    async def test_a_part_reads_only_its_raids_fights(self):
        store_raids()
        report = {
            "title": "Evening", "startTime": EVENING, "endTime": EVENING + 120 * MINUTE,
            "zone": {"id": HYJAL, "name": "Hyjal Summit"},
            "fights": [raw_fight(1, 0, -10, None, 249, []), raw_fight(2, ONYXIA_BOSS, 0, True, 249, [1, 2]),
                       raw_fight(3, 0, 55, None, 2981, []), raw_fight(4, WINTERCHILL, 60, True, 2981, [1]),
                       raw_fight(5, ANETHERON, 90, False, 2981, [1])],
            "masterData": {"actors": [{"id": 1, "name": "Eggmike"}, {"id": 2, "name": "Jaina"}]},
            "rankings": None,
        }
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        client = wcl_client.WarcraftLogsClient("x", "y", report_cache_path=os.path.join(tmp.name, "cache.json"))
        asked = []

        async def fetch(_session, _headers, code, fight_ids, *rest):
            asked.append((code, sorted(fight_ids)))
            return {}

        async def healing(_session, _headers, code, fight_ids):
            return {}, {}, {}

        with mock.patch.object(client, "_get_token", mock.AsyncMock(return_value="t")), \
                mock.patch.object(client, "_post_graphql",
                                  mock.AsyncMock(return_value={"data": {"reportData": {"report": report}}})), \
                mock.patch.multiple(client, _fetch_deaths=fetch, _fetch_damage_done=fetch,
                                    _fetch_healing_done=healing, _fetch_casts_table=mock.AsyncMock(return_value=[]),
                                    _fetch_nested_count_table=fetch, _fetch_buff_usage_by_player=fetch), \
                mock.patch.object(config, "TRACKED_POTION_BUFF_SPELL_IDS", {}):
            part = await client.get_report_summary("AAAAaaaa1111:1002")
            self.assertEqual([f["id"] for f in part["fights"]], [3, 4, 5])  # Hyjal's trash and bosses
            self.assertEqual(part["kill_counts"], {"Eggmike": 1})
            self.assertEqual(asked[0], ("AAAAaaaa1111", [3, 4, 5]))  # tables asked for those fights, by code
            whole = await client.get_report_summary("AAAAaaaa1111")
            self.assertEqual(len(whole["fights"]), 5)
            self.assertEqual(whole["kill_counts"], {"Eggmike": 2, "Jaina": 1})
            # both cached under their own key; a plain code drops the parts too
            self.assertIsNotNone(client._report_cache.get("AAAAaaaa1111:1002"))
            self.assertTrue(client.summary_is_older_than("AAAAaaaa1111", EVENING + 200 * MINUTE))
            client.invalidate_report("AAAAaaaa1111")
            self.assertIsNone(client._report_cache.get("AAAAaaaa1111:1002"))
            self.assertIsNone(client._report_cache.get("AAAAaaaa1111"))


class MorningCutoffTests(Scoped):
    def test_a_raid_past_midnight_stays_on_its_evening(self):
        def at(hour, minute=0, day=10):  # Amsterdam time (UTC+1 in December)
            return datetime(2026, 12, day, hour, minute, tzinfo=raid_nights.guild_timezone()).astimezone(timezone.utc)

        with mock.patch.object(config, "RAID_LOG_AUTO_SUMMARIZE_TIME", "04:00"):
            self.assertEqual(raid_nights.local_date(at(23, 30)), "2026-12-10")
            self.assertEqual(raid_nights.local_date(at(0, 15, day=11)), "2026-12-10")  # 00:15 Amsterdam
            self.assertEqual(raid_nights.local_date(at(5, 0, day=11)), "2026-12-11")
            self.assertEqual(raid_nights.cutoff_for("2026-12-10"),
                             datetime(2026, 12, 11, 3, 0, tzinfo=timezone.utc))
            self.assertEqual(raid_nights.cutoff_text(), "04:00 (next morning)")
            # a log started after midnight by the second group joins the evening's night
            first, _ = raid_nights.add_report("AAAAaaaa1111", info={"title": "x", "start_ms": EVENING})
            late = int(at(0, 5, day=11).timestamp() * 1000)
            second, _ = raid_nights.add_report("BBBBbbbb2222", info={"title": "x", "start_ms": late})
            self.assertEqual(second["raid_date"], "2026-12-10")
            self.assertIn(first["id"], [n["id"] for n in raid_nights.watched(at(1, 0, day=11))])
            self.assertEqual(raid_nights.due_for_cutoff(at(3, 59, day=11)), [])
        with mock.patch.object(config, "RAID_LOG_AUTO_SUMMARIZE_TIME", "23:59"):
            self.assertEqual(raid_nights.local_date(at(0, 15, day=11)), "2026-12-11")
            self.assertEqual(raid_nights.cutoff_text(), "23:59")


if __name__ == "__main__":
    unittest.main()
