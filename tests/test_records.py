"""Raid records: the overview per raid (raid_records.py), removing a record
(RaidSummaryCog.remove_record), stat records keeping who set them, and the
Records page API (webapi/records_api.py)."""

import os
import tempfile
from types import SimpleNamespace
from unittest import mock

from tests.test_raid_nights import ANETHERON, HYJAL, WINTERCHILL, ApiCase, Scoped, store_raids
from tests.test_roster import char

import config
import raid_records
import roster
from cogs.raid_summary import RaidSummaryCog
from storage import ApplicationStore

OLD_BOSS = 601  # a TBC encounter WarcraftLogs' Forever site doesn't list


def summary_cog(store_path):
    bot = SimpleNamespace(get_channel=lambda cid: None, guilds=[])
    with mock.patch("cogs.raid_summary.ApplicationStore", lambda path=None: ApplicationStore(path=store_path)):
        return RaidSummaryCog(bot)


def fill(cog):
    cog.store.set("raid_summary_records", encounters={
        str(WINTERCHILL): {"first_seen_report": "AAAA", "first_seen_date": "2026-12-03",
                           "fastest_ms": 95_000, "fastest_report": "BBBB:1007", "fastest_date": "2026-12-10"},
        str(OLD_BOSS): {"first_seen_report": "OLD1", "first_seen_date": "2025-05-01"},
    }, clears={"Hyjal Summit": {"fastest_ms": 5_400_000, "fastest_report": "BBBB", "fastest_date": "2026-12-10"}},
        parses={str(WINTERCHILL): {"Jaina Proud": {"best_percent": 97.5, "report_code": "BBBB", "date": "2026-12-10"},
                                   "Thrall": {"best_percent": 99.1, "report_code": "AAAA", "date": "2026-12-03"}}},
        buffs={"Hyjal Summit": {"Sunder Armor": {"best_uptime_pct": 88.2, "report_code": "BBBB", "date": "2026-12-10"}}},
        tier_stats={"Hyjal Summit": {"damage_done": {"value": 1_200_000, "name": "Thrall", "report_code": "BBBB",
                                                     "date": "2026-12-10"},
                                     "interrupts": {"value": 12, "report_code": "AAAA", "date": "2026-12-03"}},
                    "SSC/TK": {"dispels": {"value": 40, "report_code": "OLD1", "date": "2025-05-01"}}})


class RecordTests(Scoped):
    def setUp(self):
        super().setUp()
        store_raids()
        self._raids = mock.patch.multiple(config, RAID_ZONE_IDS=[HYJAL], RAID_PREVIOUS_ZONE_IDS=[])
        self._raids.start()
        self.dir = tempfile.TemporaryDirectory()
        self.cog = summary_cog(os.path.join(self.dir.name, "store.json"))
        fill(self.cog)

    def tearDown(self):
        self.dir.cleanup()
        self._raids.stop()
        super().tearDown()

    def test_overview_per_raid(self):
        roster.store_roster([char(3, 30, name="Thrall")], "encore")
        data = raid_records.overview(self.cog.records())
        names = [r["name"] for r in data["raids"]]
        self.assertEqual(names[0], "Hyjal Summit")
        self.assertIn("SSC/TK", names)          # an older raid's stats
        self.assertIn("Other bosses", names)    # an encounter WarcraftLogs doesn't know any more
        hyjal = data["raids"][0]
        self.assertTrue(hyjal["counted"])
        self.assertEqual(hyjal["clear"]["fastest_ms"], 5_400_000)
        boss = next(b for b in hyjal["bosses"] if b["encounter_id"] == WINTERCHILL)
        self.assertEqual((boss["fastest_ms"], boss["first_kill_date"]), (95_000, "2026-12-03"))
        self.assertTrue(boss["fastest_url"].endswith("/reports/BBBB"))  # a part ref links to its whole log
        self.assertEqual([b["fastest_ms"] for b in hyjal["bosses"] if b["encounter_id"] == ANETHERON], [None])
        self.assertEqual([r["name"] for r in hyjal["parses"][0]["rows"]], ["Thrall", "Jaina Proud"])
        self.assertEqual([s["key"] for s in hyjal["stats"]], ["damage_done", "interrupts"])
        self.assertEqual(hyjal["stats"][0]["name"], "Thrall")
        self.assertIsNone(hyjal["stats"][1]["name"])
        self.assertEqual(hyjal["uptimes"][0]["ability"], "Sunder Armor")
        self.assertIn("Thrall", data["classes"])

    def test_remove_records(self):
        cog = self.cog
        self.assertTrue(cog.remove_record("kill", str(WINTERCHILL)))
        entry = cog.records()["encounters"][str(WINTERCHILL)]
        self.assertNotIn("fastest_ms", entry)
        self.assertEqual(entry["first_seen_date"], "2026-12-03")     # the first kill stays
        self.assertFalse(cog.remove_record("kill", str(WINTERCHILL)))
        self.assertTrue(cog.remove_record("clear", "Hyjal Summit"))
        self.assertTrue(cog.remove_record("parse", str(WINTERCHILL), "Thrall"))
        self.assertTrue(cog.remove_record("stat", "SSC/TK", "dispels"))
        self.assertNotIn("SSC/TK", cog.records()["tier_stats"])        # an empty group goes too
        self.assertTrue(cog.remove_record("uptime", "Hyjal Summit", "Sunder Armor"))
        self.assertFalse(cog.remove_record("parse", str(WINTERCHILL), "Nobody"))
        self.assertFalse(cog.remove_record("nonsense", "x"))

    def test_stat_records_keep_who_set_them(self):
        records = self.cog.records()
        _, update = self.cog._check_stat_record(records, "Hyjal Summit", "damage_done", "high", 2_000_000,
                                                str, holder="Jaina Proud")
        self.assertEqual(update, {"value": 2_000_000, "name": "Jaina Proud"})
        _, update = self.cog._check_stat_record(records, "Hyjal Summit", "potions_used", "high", 3, str, holder="Thrall")
        self.assertEqual(update, {"value": 3, "name": "Thrall"})

    def test_commit_reads_records_again(self):
        stale = self.cog.records()
        self.cog.remove_record("clear", "Hyjal Summit")
        updates = {"newly_killed_ids": [], "new_fastest_kills": {}, "clear_time_updates": {}, "parse_updates": {},
                   "uptime_updates": {}, "tier_stat_updates": {"dispels": {"value": 5, "name": "Thrall"}}}
        self.cog._commit_record_updates(stale, updates, "CCCC", "2026-12-17", "Hyjal Summit")
        self.assertNotIn("Hyjal Summit", self.cog.records()["clears"])   # the removal wasn't undone
        self.assertEqual(self.cog.records()["tier_stats"]["Hyjal Summit"]["dispels"]["name"], "Thrall")


class RecordsApiTests(ApiCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        store_raids()
        self._raids = mock.patch.multiple(config, RAID_ZONE_IDS=[HYJAL], RAID_PREVIOUS_ZONE_IDS=[])
        self._raids.start()
        self.dir = tempfile.TemporaryDirectory()
        self.cogs["RaidSummaryCog"] = self.summaries = summary_cog(os.path.join(self.dir.name, "store.json"))
        fill(self.summaries)

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self._raids.stop()
        self.dir.cleanup()

    async def test_list_and_remove(self):
        body = await (await self.client.get("/api/records")).json()
        self.assertTrue(body["enabled"])
        self.assertEqual(body["raids"][0]["name"], "Hyjal Summit")
        resp = await self.client.post("/api/records/remove", json={"kind": "parse", "key": str(WINTERCHILL),
                                                                    "sub": "Thrall"}, headers=self.headers)
        self.assertEqual(resp.status, 200)
        self.assertNotIn("Thrall", self.summaries.records()["parses"][str(WINTERCHILL)])
        resp = await self.client.post("/api/records/remove", json={"kind": "parse", "key": str(WINTERCHILL),
                                                                    "sub": "Thrall"}, headers=self.headers)
        self.assertEqual(resp.status, 404)

    async def test_bad_input(self):
        for body in ({"kind": "everything", "key": "x"}, {"kind": "kill", "key": "Hyjal"}, {"kind": "stat", "key": "Hyjal Summit"},
                     {"kind": "clear", "key": ""}, {"kind": "clear", "key": "x" * 101}, {"kind": "clear", "key": True}):
            resp = await self.client.post("/api/records/remove", json=body, headers=self.headers)
            self.assertEqual(resp.status, 400, body)

    async def test_switched_off_and_refused(self):
        del self.cogs["RaidSummaryCog"]
        self.assertFalse((await (await self.client.get("/api/records")).json())["enabled"])
        self.levels = {"reviewer"}
        self.assertEqual((await self.client.get("/api/records")).status, 403)
        resp = await self.client.post("/api/records/remove", json={"kind": "clear", "key": "x"}, headers=self.headers)
        self.assertEqual(resp.status, 403)
