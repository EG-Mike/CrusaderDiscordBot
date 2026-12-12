"""Attendance statistics (raid_attendance.statistics) and its dashboard API:
attendance worked out again over main raids, alt raids, both or picked
raids, without changing anything."""

from types import SimpleNamespace

from tests.test_raid_nights import (ANETHERON, HYJAL, TEAM_A, WINTERCHILL, ApiCase, FRESH, MOD, REGULAR, Scoped,
                                    evening_log, info, store_raids)
from tests.test_roster import char

import raid_attendance
import raid_nights
import raids
import roster

WEEK = 7 * 86_400_000


def member(mid, name, *roles):
    return SimpleNamespace(id=mid, display_name=name, bot=False, roles=[SimpleNamespace(id=r) for r in roles],
                           display_avatar=None)


class StatisticsTests(Scoped):
    def setUp(self):
        super().setUp()
        roster.store_roster([char(1, 30), char(3, 30, name="Jaina", surname="Proud"),
                             char(4, 30, name="Thrall", surname="Doomhammer")], "encore")
        roster.link("eggmike-thewhite", 11, by="Mike", as_moderator=True)
        roster.link("jaina-proud", 12, by="Mike", as_moderator=True)
        roster.link("thrall-doomhammer", 13, by="Mike", as_moderator=True)
        self.guild = SimpleNamespace(members=[member(11, "<R> Mike", REGULAR), member(12, "Jaina", FRESH),
                                              member(13, "Thrall", MOD)])
        self.codes = 0

    def night(self, weeks_ago, kind, players, *, minutes=0):
        from tests.test_raid_nights import EVENING, MINUTE
        self.codes += 1
        night, _ = raid_nights.add_report(f"Code{self.codes:04d}xyzw",
                                          info=info(EVENING - weeks_ago * WEEK + minutes * MINUTE, owner=kind))
        raid_nights.tag(night["id"], kind, by="Mike")
        raid_nights.store_players(night["id"], players, primary_code=night["reports"][0]["code"])
        return raid_nights.mark_processed(night["id"], by="Mike", auto=False)

    def rows(self, result):
        return {r["id"]: r for r in result["members"]}

    def test_main_alt_both_and_last(self):
        self.night(3, "main", {"Eggmike Thewhite": 3})
        self.night(2, "main", {"Eggmike Thewhite": 3, "Jaina Proud": 2})
        self.night(1, "main", {"Jaina Proud": 1})
        self.night(1, "alt", {"Eggmike Thewhite": 2, "Thrall Doomhammer": 2}, minutes=300)  # later, another raid kind
        main = raid_attendance.statistics(self.guild, kinds=("main",), min_attended=2)
        self.assertEqual(main["summary"]["raids"], 3)
        rows = self.rows(main)
        self.assertEqual(set(rows), {11, 12})  # the moderator isn't tracked
        self.assertEqual((rows[11]["attended"], rows[11]["percent"], rows[11]["streak"]), (2, 67, 0))
        self.assertEqual((rows[12]["attended"], rows[12]["streak"], rows[12]["category"]), (2, 2, "promote"))
        self.assertEqual(rows[11]["last_attended"], main["nights"][1]["raid_date"])
        self.assertEqual([n["present"] for n in main["nights"]], [1, 2, 1])

        last2 = raid_attendance.statistics(self.guild, kinds=("main",), last=2, min_attended=2)
        self.assertEqual(self.rows(last2)[11]["attended"], 1)

        alt = raid_attendance.statistics(self.guild, kinds=("alt",), people="everyone", min_attended=1)
        rows = self.rows(alt)
        self.assertEqual(alt["summary"]["raids"], 1)
        self.assertTrue(rows[13]["meets"])  # everyone: the moderator counts too, without a Regular category
        self.assertIsNone(rows[13]["category"])
        self.assertEqual(rows[11]["category"], "watch_demote")  # one raid: the next miss decides

        both = raid_attendance.statistics(self.guild, kinds=raid_attendance.KINDS)
        self.assertEqual(both["summary"]["raids"], 4)  # main and alt on one date stay two raids

    def test_picked_raids_evenings_kills_and_excusals(self):
        a = self.night(1, "main", {"Eggmike Thewhite": 1})
        b = self.night(1, "main", {"Jaina Proud": 1}, minutes=60)  # same evening, another group
        c = self.night(0, "main", {"Jaina Proud": 1})
        raid_attendance.excuse(c["id"], 11, reason="asked", by="Mike")
        picked = raid_attendance.statistics(self.guild, night_ids=[a["id"], b["id"], c["id"]], min_attended=2)
        self.assertEqual(picked["summary"]["raids"], 2)  # one evening counts once
        self.assertEqual(self.rows(picked)[11]["nights"], ["present", "excused"])
        apart = raid_attendance.statistics(self.guild, night_ids=[a["id"], b["id"]], per_evening=False)
        self.assertEqual(apart["summary"]["raids"], 2)
        strict = raid_attendance.statistics(self.guild, night_ids=[a["id"], b["id"], c["id"]], count_excused=False,
                                            min_kills=2)
        self.assertEqual(self.rows(strict)[11]["nights"], ["absent", "absent"])
        none = raid_attendance.statistics(self.guild, kinds=("main",), since="2030-01-01")
        self.assertEqual((none["summary"]["raids"], none["summary"]["average_percent"]), (0, 0))


class AnyRaidTests(Scoped):
    def setUp(self):
        super().setUp()
        store_raids()

    def test_other_raids_count_from_their_logs(self):
        # an Other raid is closed at the cutoff, never finished: its players come from its log
        night, _ = raid_nights.add_report("OtherLog0001", info=evening_log(TEAM_A, onyxia=False, hyjal_until=100))
        night = raid_nights.tag(night["id"], "other", by="Mike")
        raid_nights.close(night["id"])
        players = raid_nights.counted_players([night["id"]])[night["id"]]
        self.assertEqual(players[TEAM_A[0]], 2)
        self.assertEqual(raid_nights.boss_counts(night, raid_nights.pieces_for([night["id"]])[night["id"]]), (2, 2))
        guild = SimpleNamespace(members=[])
        result = raid_attendance.statistics(guild, night_ids=[night["id"]], people="everyone")
        self.assertEqual(result["nights"][0]["players"], len(TEAM_A))
        # by kind only finished raids count, so it isn't in "other raids" there
        self.assertEqual(raid_attendance.statistics(guild, kinds=("other",))["summary"]["raids"], 0)

    def test_raid_size_from_the_raids_sizes(self):
        raids.store_zones([{"id": HYJAL, "name": "Hyjal Summit", "encounters": [{"id": WINTERCHILL, "name": "W"},
                                                                                {"id": ANETHERON, "name": "A"}],
                            "difficulties": [{"id": 3, "name": "Normal", "sizes": [25, 10]}]}])
        self.assertEqual(raids.size_for(HYJAL, 9), 10)
        self.assertEqual(raids.size_for(HYJAL, 14), 25)
        self.assertEqual(raids.size_for(HYJAL, 30), 25)  # more than the biggest: the biggest
        self.assertIsNone(raids.size_for(999, 10))  # sizes unknown


class StatisticsApiTests(ApiCase):
    async def test_statistics(self):
        resp = await self.client.post("/api/raids/reports", json={"link": "AAAAaaaa1111"}, headers=self.headers)
        night = (await resp.json())["id"]
        await self.client.post(f"/api/raids/{night}/tag", json={"kind": "main"}, headers=self.headers)
        self.wcl.kills = {"AAAAaaaa1111": {"Jaina Proud": 2}}
        await self.client.post(f"/api/raids/{night}/finish", headers=self.headers)

        listing = await (await self.client.get("/api/attendance/raids")).json()
        self.assertEqual([r["id"] for r in listing["raids"]], [night])
        row = listing["raids"][0]
        self.assertEqual((row["kind"], row["status"], row["players_in_kills"], row["logs"]), ("main", "processed", 1, 1))
        self.assertEqual(listing["min_attended"], 2)

        resp = await self.client.post("/api/attendance/statistics", json={"raids": "main"}, headers=self.headers)
        body = await resp.json()
        self.assertEqual(body["summary"]["raids"], 1)
        self.assertEqual(body["members"][0]["id"], "12")
        resp = await self.client.post("/api/attendance/statistics", json={"raids": "picked", "night_ids": [night]},
                                      headers=self.headers)
        self.assertEqual((await resp.json())["nights"][0]["id"], night)

        for bad in ({"raids": "all"}, {"raids": "picked"}, {"raids": "picked", "night_ids": ["x"]},
                    {"raids": "main", "last": 0}, {"raids": "main", "since": "yesterday"},
                    {"raids": "main", "since": "2026-12-10", "until": "2026-01-01"}, {"people": "mods"},
                    {"raids": "main", "min_attended": True}):
            resp = await self.client.post("/api/attendance/statistics", json=bad, headers=self.headers)
            self.assertEqual(resp.status, 400, bad)

    async def test_reviewers_are_refused(self):
        self.levels = {"reviewer"}
        for method, path in (("get", "/api/attendance/raids"), ("post", "/api/attendance/statistics")):
            resp = await getattr(self.client, method)(path, headers=self.headers)
            self.assertEqual(resp.status, 403, path)
