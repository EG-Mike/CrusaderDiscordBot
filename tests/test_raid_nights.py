"""Raid nights (raid_nights.py), attendance (raid_attendance.py), the raid-log
cog's actions and the Raids/Attendance dashboard API."""

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from tests.helpers import DatabaseTestCase
from tests.test_roster import char

import config
import db
import raid_attendance
import raid_nights
import raids
import roster
import wow_api
from cogs.attendance import AttendanceCog
from cogs.raid_logs import RaidLogsCog
from raid_nights import RaidNightError
from webapi import auth, server

FRESH, REGULAR, MOD = 501, 502, 503
# 20:00 in Amsterdam on Thursday 10 December 2026, in ms
EVENING = int(datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc).timestamp() * 1000)
MINUTE = 60_000


def info(start_ms, zone_id=1007, owner="Eggmike", end_ms=None):
    return {"title": "Karazhan", "owner": owner, "zone_id": zone_id, "zone_name": "Karazhan" if zone_id else None,
            "start_ms": start_ms, "end_ms": end_ms}


class Scoped(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self._config = mock.patch.multiple(
            config, GAME_VERSION="forever", SERVER_REGION="eu", WARCRAFTLOGS_SITE="forever.warcraftlogs.com",
            GUILD_TIMEZONE="Europe/Amsterdam", RAID_LOG_AUTO_SUMMARIZE_TIME="23:59",
            RAID_LOG_DUPLICATE_WINDOW_MINUTES=20, ATTENDANCE_WINDOW=3, ATTENDANCE_MIN_ATTENDED=2,
            ATTENDANCE_MIN_KILLS_PER_LOG=1, FRESH_ROLE_ID=FRESH, REGULAR_ROLE_ID=REGULAR, MOD_ROLE_ID=MOD,
            RAID_LOGS_CHANNEL_ID=0, RAID_LOGS_REPOST_CHANNEL_ID=0, ATTENDANCE_CHANNEL_ID=0, MODERATOR_CHANNEL_ID=0,
            FEATURE_WEB_DASHBOARD_ENABLED=False)
        self._config.start()

    def tearDown(self):
        self._config.stop()
        super().tearDown()

    def main_night(self, day_offset, players, code=None):
        """A finished main raid `day_offset` weeks before EVENING."""
        start = EVENING - day_offset * 7 * 86_400_000
        night, _ = raid_nights.add_report(code or f"Report{day_offset + 10:04d}x", info=info(start))
        raid_nights.tag(night["id"], "main", by="Mike")
        raid_nights.store_players(night["id"], players, primary_code=night["reports"][0]["code"])
        return raid_nights.mark_processed(night["id"], by="Mike", auto=False)


class GroupingTests(Scoped):
    def test_logs_of_one_raid_share_a_night(self):
        first, added = raid_nights.add_report("AAAAaaaa1111", info=info(EVENING))
        self.assertTrue(added)
        self.assertEqual(first["raid_date"], "2026-12-10")
        self.assertEqual(first["zone_name"], "Karazhan")
        second, _ = raid_nights.add_report("BBBBbbbb2222", info=info(EVENING + 5 * MINUTE, owner="Jaina"))
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(len(second["reports"]), 2)
        # a log that hasn't seen a fight yet has no raid: still the same night
        third, _ = raid_nights.add_report("CCCCcccc3333", info=info(EVENING + 10 * MINUTE, zone_id=None))
        self.assertEqual(third["id"], first["id"])
        # the same report again isn't added twice
        again, added = raid_nights.add_report("AAAAaaaa1111", info=info(EVENING))
        self.assertFalse(added)
        self.assertEqual(len(again["reports"]), 3)

    def test_other_raid_later_or_finished_night_starts_a_new_one(self):
        first, _ = raid_nights.add_report("AAAAaaaa1111", info=info(EVENING))
        other_zone, _ = raid_nights.add_report("BBBBbbbb2222", info=info(EVENING + MINUTE, zone_id=1008))
        later, _ = raid_nights.add_report("CCCCcccc3333", info=info(EVENING + 3 * 60 * MINUTE))
        self.assertEqual(len({first["id"], other_zone["id"], later["id"]}), 3)
        raid_nights.tag(first["id"], "main", by="Mike")
        raid_nights.mark_processed(first["id"], by="Mike", auto=False)
        after, _ = raid_nights.add_report("DDDDdddd4444", info=info(EVENING + 2 * MINUTE))
        self.assertNotEqual(after["id"], first["id"])

    def test_unreadable_report_uses_the_time_it_was_seen(self):
        seen = datetime(2026, 12, 10, 23, 30, tzinfo=timezone.utc)  # 00:30 in Amsterdam
        night, _ = raid_nights.add_report("AAAAaaaa1111", info=None, seen_at=seen)
        self.assertEqual(night["raid_date"], "2026-12-11")
        with self.assertRaises(RaidNightError):
            raid_nights.add_report("not a code!", info=None)

    def test_move_and_remove(self):
        night, _ = raid_nights.add_report("AAAAaaaa1111", info=info(EVENING))
        raid_nights.add_report("BBBBbbbb2222", info=info(EVENING + MINUTE))
        moved = raid_nights.move_report("BBBBbbbb2222", None)
        self.assertNotEqual(moved["night"]["id"], night["id"])
        self.assertIsNone(moved["deleted"])
        back = raid_nights.move_report("BBBBbbbb2222", night["id"])  # its own night is left empty and goes
        self.assertEqual(back["deleted"]["id"], moved["night"]["id"])
        self.assertIsNone(raid_nights.get(moved["night"]["id"]))
        raid_nights.remove_report("BBBBbbbb2222")
        removed = raid_nights.remove_report("AAAAaaaa1111")
        self.assertEqual(removed["deleted"]["id"], night["id"])
        with self.assertRaises(RaidNightError):
            raid_nights.remove_report("AAAAaaaa1111")


class StateTests(Scoped):
    def test_tag_reset_finish_and_close(self):
        night, _ = raid_nights.add_report("AAAAaaaa1111", info=info(EVENING))
        with self.assertRaises(RaidNightError):
            raid_nights.mark_processed(night["id"], by="Mike", auto=False)  # untagged
        with self.assertRaises(RaidNightError):
            raid_nights.tag(night["id"], "raid", by="Mike")
        self.assertEqual(raid_nights.tag(night["id"], "alt", by="Mike")["kind"], "alt")
        self.assertEqual(raid_nights.reset(night["id"])["kind"], "untagged")
        closed = raid_nights.close(night["id"])
        self.assertEqual(closed["status"], "closed")
        with self.assertRaises(RaidNightError):
            raid_nights.reset(night["id"])
        reopened = raid_nights.tag(night["id"], "main", by="Mike")  # tagging a closed night opens it
        self.assertEqual((reopened["kind"], reopened["status"]), ("main", "open"))
        done = raid_nights.mark_processed(night["id"], by=None, auto=True)
        self.assertEqual((done["status"], done["auto"]), ("processed", 1))

    def test_due_for_cutoff(self):
        night, _ = raid_nights.add_report("AAAAaaaa1111", info=info(EVENING))
        before = datetime(2026, 12, 10, 22, 0, tzinfo=timezone.utc)  # 23:00 local
        after = datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc)  # 00:00 local, the next day
        self.assertEqual(raid_nights.due_for_cutoff(before), [])
        self.assertEqual([n["id"] for n in raid_nights.due_for_cutoff(after)], [night["id"]])

    def test_players_merge_and_errors(self):
        self.assertEqual(raid_nights.merge_kill_counts([{"A": 3, "B": 1}, {"A": 2, "C": 4}]), {"A": 3, "B": 1, "C": 4})
        night, _ = raid_nights.add_report("AAAAaaaa1111", info=info(EVENING))
        raid_nights.store_players(night["id"], {"A": 3}, primary_code="AAAAaaaa1111")
        raid_nights.store_players(night["id"], {}, primary_code=None, error="WarcraftLogs is down")
        self.assertEqual(raid_nights.players(night["id"]), {"A": 3})  # kept
        self.assertEqual(raid_nights.get(night["id"])["players_error"], "WarcraftLogs is down")

    def test_main_window_is_oldest_first(self):
        old = self.main_night(3, {})
        newer = self.main_night(1, {})
        newest = self.main_night(0, {})
        self.main_night(2, {})
        config.ATTENDANCE_WINDOW = 3
        self.assertEqual([n["id"] for n in raid_nights.main_window(3)][-1], newest["id"])
        self.assertNotIn(old["id"], [n["id"] for n in raid_nights.main_window(3)])
        self.assertIn(newer["id"], [n["id"] for n in raid_nights.main_window(3)])


class SuggestionTests(Scoped):
    def setUp(self):
        super().setUp()
        self._schedule = mock.patch.multiple(
            config, RAID_ZONE_IDS=[1007], RAID_PREVIOUS_ZONE_IDS=[1008], RAID_MAIN_DAYS=["thu"],
            RAID_MAIN_START_EARLIEST="19:00", RAID_MAIN_START_LATEST="21:30")
        self._schedule.start()

    def tearDown(self):
        self._schedule.stop()
        super().tearDown()

    def night(self, code, start_ms, zone_id=1007):
        return raid_nights.add_report(code, info=info(start_ms, zone_id=zone_id))[0]

    def test_suggestions(self):
        self.assertEqual(raid_nights.suggest(self.night("AAAAaaaa1111", EVENING))[0], "main")
        self.assertEqual(raid_nights.suggest(self.night("BBBBbbbb2222", EVENING + 150 * MINUTE))[0], "alt")  # 22:30
        self.assertEqual(raid_nights.suggest(self.night("CCCCcccc3333", EVENING - 86_400_000))[0], "alt")  # Wed
        self.assertEqual(raid_nights.suggest(self.night("DDDDdddd4444", EVENING, zone_id=1008))[0], "alt")
        self.assertEqual(raid_nights.suggest(self.night("EEEEeeee5555", EVENING, zone_id=1009))[0], "other")
        self.assertIsNone(raid_nights.suggest(self.night("FFFFffff6666", EVENING - 120 * MINUTE, zone_id=None))[0])
        with mock.patch.object(config, "RAID_MAIN_DAYS", []):
            kind, why = raid_nights.suggest(raid_nights.get(1))
            self.assertIsNone(kind)
            self.assertIn("main raid days", why)

    def test_auto_tag_once_and_is_over(self):
        night = self.night("AAAAaaaa1111", EVENING)
        self.assertTrue(raid_nights.auto_tag(night["id"], "main"))
        self.assertEqual(raid_nights.get(night["id"])["tagged_by"], raid_nights.BOT_TAGGER)
        raid_nights.reset(night["id"])
        self.assertFalse(raid_nights.auto_tag(night["id"], "main"))  # a reset sticks
        self.assertEqual(raid_nights.get(night["id"])["kind"], "untagged")

        raid_nights.update_report("AAAAaaaa1111", {"end_ms": EVENING + 60 * MINUTE})
        night = raid_nights.get(night["id"])
        at = raid_nights.from_ms(EVENING + 60 * MINUTE)
        self.assertFalse(raid_nights.is_over(night, at + timedelta(minutes=39), 40))
        self.assertTrue(raid_nights.is_over(night, at + timedelta(minutes=40), 40))
        self.assertFalse(raid_nights.is_over(night, at + timedelta(minutes=400), 0))  # off
        unknown = self.night("BBBBbbbb2222", EVENING + 300 * MINUTE, zone_id=None)
        self.assertFalse(raid_nights.is_over(unknown, at + timedelta(hours=5), 40))  # no fights yet


def tracked(mid, name, regular=False):
    return {"id": mid, "name": name, "regular": regular, "avatar_url": None}


class AttendanceTests(Scoped):
    def setUp(self):
        super().setUp()
        roster.store_roster([char(1, 30), char(2, 25, name="Alt", surname="Ofmike"),
                             char(3, 30, name="Jaina", surname="Proud")], "encore")
        roster.link("eggmike-thewhite", 11, by="Mike", as_moderator=True)
        roster.link("alt-ofmike", 11, by="Mike", as_moderator=True)
        roster.set_alt("alt-ofmike", discord_id=11, as_moderator=True)
        roster.link("jaina-proud", 12, by="Mike", as_moderator=True)

    def compute(self, members, nights):
        ids = [n["id"] for n in nights]
        return raid_attendance.compute(members, roster.characters(), nights, raid_nights.players_for(ids),
                                       raid_attendance.excusals(ids), raid_attendance.exclusions(),
                                       min_attended=2, min_kills=1)

    def test_alts_nicknames_and_categories(self):
        nights = [self.main_night(2, {"Eggmike Thewhite": 4, "Jaina Proud": 4}),
                  self.main_night(1, {"Alt Ofmike": 2, "Thrall": 4}),
                  self.main_night(0, {"Jaina Proud": 0, "Thrall": 3})]
        members = [tracked(11, "<R> Mike", regular=True), tracked(12, "Jaina"), tracked(13, "<R> Thrall", regular=True),
                   tracked(14, "Nobody")]
        result = self.compute(members, nights)
        rows = {r["id"]: r for r in result["members"]}
        self.assertEqual(rows[11]["nights"], ["present", "present", "absent"])  # the alt counts
        self.assertEqual(rows[11]["category"], "watch_demote")
        self.assertEqual(rows[12]["nights"], ["present", "absent", "absent"])  # 0 kills isn't present
        self.assertEqual(rows[12]["category"], "fresh")  # 1 of 3, and 0 of the last 2
        self.assertFalse(rows[13]["linked"])  # matched by nickname, without the tag
        self.assertEqual((rows[13]["attended"], rows[13]["category"]), (2, "regular"))
        self.assertEqual(rows[14]["category"], "fresh")
        self.assertEqual(result["unmatched"], [])

    def test_excusals_and_leaving_out(self):
        nights = [self.main_night(1, {}), self.main_night(0, {"Jaina Proud": 1})]
        raid_attendance.excuse(nights[0]["id"], 12, reason="asked", by="Mike")
        result = self.compute([tracked(12, "Jaina")], nights)
        self.assertEqual(result["members"][0]["nights"], ["excused", "present"])
        self.assertEqual(result["members"][0]["category"], "promote")
        raid_attendance.unexcuse(nights[0]["id"], 12)
        with self.assertRaises(RaidNightError):
            raid_attendance.unexcuse(nights[0]["id"], 12)

        db.execute("UPDATE raid_nights SET processed_at = '2026-01-01T00:00:00+00:00'")  # finished earlier
        raid_attendance.exclude(11, reason="holiday", by="Mike")
        with self.assertRaises(RaidNightError):
            raid_attendance.exclude(11, reason="", by="Mike")
        result = self.compute([tracked(11, "Mike", regular=True)], nights)
        self.assertEqual(result["members"], [])
        self.assertEqual(result["excluded"][0]["reason"], "holiday")
        db.execute("UPDATE attendance_exclusions SET since = '2026-06-01T00:00:00+00:00'")
        missed = self.main_night(-1, {"Thrall": 2})  # a raid finished while left out
        excused = raid_attendance.include(11, by="Mike")
        self.assertEqual(excused, 1)  # not the raids finished before
        self.assertIn(11, raid_attendance.excusals([missed["id"]])[missed["id"]])
        self.assertEqual(raid_attendance.exclusions(), {})

    def test_excuse_only_main_raids_and_alt_links(self):
        night, _ = raid_nights.add_report("AAAAaaaa1111", info=info(EVENING))
        raid_nights.tag(night["id"], "alt", by="Mike")
        with self.assertRaises(RaidNightError):
            raid_attendance.excuse(night["id"], 12, reason="", by="Mike")
        self.assertEqual(raid_attendance.alt_links()["alt ofmike"], "Eggmike Thewhite")

    def test_tracked_member(self):
        role = lambda i: SimpleNamespace(id=i)  # noqa: E731
        member = lambda *roles, bot=False: SimpleNamespace(  # noqa: E731
            id=1, display_name="X", bot=bot, roles=[role(r) for r in roles], display_avatar=None)
        self.assertIsNone(raid_attendance.tracked_member(member()))
        self.assertIsNone(raid_attendance.tracked_member(member(FRESH, MOD)))
        self.assertIsNone(raid_attendance.tracked_member(member(FRESH, bot=True)))
        self.assertTrue(raid_attendance.tracked_member(member(REGULAR))["regular"])


def kill_fights(kills, *, start_ms=EVENING, end_ms=None, encounter=1, map_id=None):
    """Boss kills where each name is in that many of them; the last ends at
    `end_ms` when given."""
    count = max(kills.values(), default=0)
    fights = []
    for i in range(count):
        end = (end_ms - (count - 1 - i) * 10 * MINUTE) if end_ms else start_ms + i * 10 * MINUTE + 5 * MINUTE
        fights.append({"id": i + 1, "encounter_id": encounter, "kill": True, "start_ms": end - 5 * MINUTE,
                       "end_ms": end, "map_id": map_id,
                       "players": sorted(name for name, n in kills.items() if n > i)})
    return fights


ONYXIA, HYJAL = 1001, 1002
ONYXIA_BOSS, WINTERCHILL, ANETHERON = 1084, 618, 619
EVERYONE = [f"P{i:02d}" for i in range(40)]
TEAM_A, TEAM_B = EVERYONE[:20], EVERYONE[20:]


def fight(encounter, start_min, players, *, kill=True, map_id=None, minutes=5):
    return {"id": start_min, "encounter_id": encounter, "kill": kill, "start_ms": EVENING + start_min * MINUTE,
            "end_ms": EVENING + (start_min + minutes) * MINUTE, "map_id": map_id, "players": list(players)}


def evening_log(team, *, onyxia=True, hyjal_until=None, owner="Eggmike"):
    """A log of the whole evening: Onyxia with everyone (19:00), then
    Hyjal with `team` from 20:00 (trash, then bosses)."""
    fights = []
    if onyxia:
        fights += [fight(0, -10, [], kill=None, map_id=249), fight(ONYXIA_BOSS, 0, EVERYONE[:-1] if owner == "x" else
                                                                     EVERYONE, map_id=249)]
    if hyjal_until is not None:
        fights.append(fight(0, 55, [], kill=None, map_id=2981))
        fights.append(fight(WINTERCHILL, 60, team, kill=False, map_id=2981))
        fights.append(fight(WINTERCHILL, 70, team, map_id=2981))
        if hyjal_until >= 100:
            fights.append(fight(0, 80, [], kill=None, map_id=2981, minutes=15))
            fights.append(fight(ANETHERON, 95, team, map_id=2981))
    end = max(f["end_ms"] for f in fights) if fights else None
    return {"title": "Evening", "owner": owner, "zone_id": HYJAL if hyjal_until else ONYXIA,
            "zone_name": "Hyjal Summit" if hyjal_until else "Onyxia's Lair", "start_ms": EVENING - 15 * MINUTE,
            "end_ms": end, "fights": fights}


DUNGEONS, DUNGEON_BOSS = 3000, 3100


def store_raids():
    db.connection()  # the zones go in the database, not the in-memory fallback
    raids.store_zones([
            {"id": DUNGEONS, "name": "Dungeons", "encounters": [{"id": DUNGEON_BOSS, "name": "Dungeon boss"}],
             "difficulties": [{"id": 10, "name": "Dungeon", "sizes": [5]}]},
            {"id": ONYXIA, "name": "Onyxia's Lair", "encounters": [{"id": ONYXIA_BOSS, "name": "Onyxia"}]},
            {"id": HYJAL, "name": "Hyjal Summit", "encounters": [{"id": WINTERCHILL, "name": "Rage Winterchill"},
                                                                 {"id": ANETHERON, "name": "Anetheron"}]}])


class PieceTests(Scoped):
    def setUp(self):
        super().setUp()
        store_raids()

    def nights(self):
        return {n["zone_name"] + (" A" if n["zone_name"] == "Hyjal Summit" and set(
            raid_nights.night_pieces(n["id"])[0]["players"]) == set(TEAM_A) else "") + (
            " B" if n["zone_name"] == "Hyjal Summit" and set(
                raid_nights.night_pieces(n["id"])[0]["players"]) == set(TEAM_B) else ""): n
            for n in raid_nights.recent()}

    def test_cut_per_raid_with_trash_on_the_same_map(self):
        found = raid_nights.cut(evening_log(TEAM_A, hyjal_until=100))
        self.assertEqual([p["zone_name"] for p in found], ["Onyxia's Lair", "Hyjal Summit"])
        onyxia, hyjal = found
        self.assertEqual(onyxia["start_ms"], EVENING - 10 * MINUTE)  # the trash before her
        self.assertEqual(onyxia["end_ms"], EVENING + 5 * MINUTE)
        self.assertEqual(len(onyxia["players"]), 40)
        self.assertEqual((hyjal["start_ms"], hyjal["end_ms"], hyjal["fights"]),
                         (EVENING + 55 * MINUTE, EVENING + 100 * MINUTE, 3))
        self.assertEqual(hyjal["kills"]["P00"], 2)  # the wipe isn't a kill
        self.assertNotIn("P20", hyjal["kills"])
        self.assertEqual(raid_nights.cut({"fights": [fight(0, 0, [], kill=None, map_id=1)]}), [])
        # a boss of a raid the bot doesn't know goes to the log's own raid
        unknown = raid_nights.cut({"zone_id": 77, "zone_name": "New raid", "fights": [fight(9999, 0, ["A"])]})
        self.assertEqual(unknown[0]["zone_id"], 77)

    def test_overlap(self):
        self.assertEqual(raid_nights.overlap(TEAM_A, EVERYONE), 1.0)
        self.assertEqual(raid_nights.overlap(TEAM_A, TEAM_B), 0.0)
        self.assertEqual(raid_nights.overlap(["a", "B"], ["b", "c", "d"]), 0.5)
        self.assertEqual(raid_nights.overlap([], ["a"]), 0.0)

    def test_two_groups_after_one_raid(self):
        # Team A's logger and team B's logger both log Onyxia, then their own Hyjal group
        first, _ = raid_nights.add_report("AAAAaaaa1111", info=evening_log(TEAM_A, hyjal_until=None))
        second, _ = raid_nights.add_report("BBBBbbbb2222", info=evening_log(TEAM_B, hyjal_until=None, owner="Jaina"))
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["zone_name"], "Onyxia's Lair")
        onyxia = first["id"]
        # they go on into Hyjal: each log's Hyjal part goes on a night of its own group
        raid_nights.update_report("AAAAaaaa1111", evening_log(TEAM_A, hyjal_until=80))
        result = raid_nights.update_report("BBBBbbbb2222", evening_log(TEAM_B, hyjal_until=80, owner="Jaina"))
        self.assertEqual(result["deleted"], [])
        # a second logger of team A who only logs Hyjal joins team A's night
        third, _ = raid_nights.add_report("CCCCcccc3333", info={**evening_log(TEAM_A, onyxia=False, hyjal_until=100),
                                                                "owner": "Thrall"})
        nights = self.nights()
        self.assertEqual(sorted(nights), ["Hyjal Summit A", "Hyjal Summit B", "Onyxia's Lair"])
        self.assertEqual(nights["Onyxia's Lair"]["id"], onyxia)
        self.assertEqual(sorted(r["code"] for r in nights["Onyxia's Lair"]["reports"]),
                         ["AAAAaaaa1111", "BBBBbbbb2222"])
        self.assertTrue(all(r["split"] for r in nights["Onyxia's Lair"]["reports"]))
        self.assertEqual(sorted(r["code"] for r in nights["Hyjal Summit A"]["reports"]),
                         ["AAAAaaaa1111", "CCCCcccc3333"])
        self.assertEqual([r["code"] for r in nights["Hyjal Summit B"]["reports"]], ["BBBBbbbb2222"])
        self.assertEqual(third["id"], nights["Hyjal Summit A"]["id"])
        # Onyxia is over when her part is: the logs going on in Hyjal don't keep it running
        self.assertEqual(raid_nights.last_activity_ms(nights["Onyxia's Lair"]), EVENING + 5 * MINUTE)
        self.assertEqual(raid_nights.first_start(nights["Hyjal Summit A"]), raid_nights.from_ms(EVENING + 55 * MINUTE))
        self.assertEqual(raid_nights.nights_of("AAAAaaaa1111"),
                         [onyxia, nights["Hyjal Summit A"]["id"]])
        # the logs' kills per raid
        self.assertEqual(raid_nights.piece_kills(nights["Hyjal Summit A"]["id"])["CCCCcccc3333"]["P00"], 2)
        self.assertEqual(raid_nights.piece_kills(onyxia)["BBBBbbbb2222"]["P00"], 1)

    def test_a_log_starting_in_the_second_raid_leaves_its_first_night(self):
        # a team B logger started late and was grouped with the Onyxia night by time; their first
        # boss is in Hyjal, so the log moves to its own night and the Onyxia night keeps the rest
        raid_nights.add_report("AAAAaaaa1111", info=evening_log(TEAM_A, hyjal_until=80))
        late, _ = raid_nights.add_report("BBBBbbbb2222", info={"title": "x", "start_ms": EVENING - 10 * MINUTE})
        onyxia = late["id"]
        self.assertEqual(raid_nights.get(onyxia)["zone_name"], "Onyxia's Lair")
        raid_nights.update_report("BBBBbbbb2222", evening_log(TEAM_B, onyxia=False, hyjal_until=80))
        self.assertEqual([r["code"] for r in raid_nights.get(onyxia)["reports"]], ["AAAAaaaa1111"])
        self.assertEqual(len(raid_nights.recent()), 3)
        # a log on a night of its own that turns out to be team B's Hyjal: it joins them, and the
        # night it leaves empty is deleted
        alone, _ = raid_nights.add_report("CCCCcccc3333", info={"title": "x", "start_ms": EVENING + 600 * MINUTE})
        result = raid_nights.update_report("CCCCcccc3333", evening_log(TEAM_B, onyxia=False, hyjal_until=100))
        self.assertEqual([n["id"] for n in result["deleted"]], [alone["id"]])
        self.assertEqual(raid_nights.find_report("CCCCcccc3333")["night_id"],
                         next(n["id"] for n in raid_nights.recent() if n["zone_name"] == "Hyjal Summit"
                              and "BBBBbbbb2222" in [r["code"] for r in n["reports"]]))
        self.assertIsNone(raid_nights.get(alone["id"]))

    def test_moving_and_removing_a_part(self):
        raid_nights.add_report("AAAAaaaa1111", info=evening_log(TEAM_A, hyjal_until=80))
        raid_nights.add_report("BBBBbbbb2222", info=evening_log(TEAM_B, hyjal_until=80, owner="Jaina"))
        nights = self.nights()
        onyxia, team_a, team_b = (nights[k]["id"] for k in ("Onyxia's Lair", "Hyjal Summit A", "Hyjal Summit B"))
        with self.assertRaises(RaidNightError):  # Onyxia's part can't go on a Hyjal night
            raid_nights.move_report("AAAAaaaa1111", team_b, from_night=onyxia)
        with self.assertRaises(RaidNightError):
            raid_nights.move_report("CCCCcccc3333", team_b)
        moved = raid_nights.move_report("BBBBbbbb2222", team_a, from_night=team_b)
        self.assertEqual(moved["deleted"]["id"], team_b)
        self.assertEqual(sorted(r["code"] for r in raid_nights.get(team_a)["reports"]),
                         ["AAAAaaaa1111", "BBBBbbbb2222"])
        # taking one part off keeps the log on its other night, and the part isn't placed again
        removed = raid_nights.remove_report("BBBBbbbb2222", from_night=team_a)
        self.assertIsNone(removed["deleted"])
        self.assertEqual([r["code"] for r in raid_nights.get(team_a)["reports"]], ["AAAAaaaa1111"])
        raid_nights.update_report("BBBBbbbb2222", evening_log(TEAM_B, hyjal_until=100, owner="Jaina"))
        self.assertEqual(len(raid_nights.recent()), 2)
        self.assertEqual(raid_nights.nights_of("BBBBbbbb2222"), [onyxia])
        # its last part: the whole log goes
        raid_nights.remove_report("BBBBbbbb2222", from_night=onyxia)
        self.assertIsNone(raid_nights.find_report("BBBBbbbb2222"))
        self.assertEqual(raid_nights.pieces("BBBBbbbb2222"), [])

    def test_attendance_counts_an_evening_once(self):
        raid_nights.add_report("AAAAaaaa1111", info=evening_log(TEAM_A, hyjal_until=100))
        raid_nights.add_report("BBBBbbbb2222", info=evening_log(TEAM_B, hyjal_until=100, owner="Jaina"))
        for night in raid_nights.recent():
            raid_nights.tag(night["id"], "main", by="Mike")
            kills = raid_nights.merge_kill_counts(list(raid_nights.piece_kills(night["id"]).values()))
            raid_nights.store_players(night["id"], kills, primary_code=None)
            raid_nights.mark_processed(night["id"], by="Mike", auto=False)
        older = self.main_night(1, {"P30": 2})
        evenings = raid_nights.main_window(3)
        self.assertEqual(len(evenings), 2)
        self.assertEqual(evenings[0]["id"], older["id"])
        tonight = evenings[1]
        self.assertEqual(len(tonight["night_ids"]), 3)
        self.assertEqual(tonight["zone_name"], "Onyxia's Lair + Hyjal Summit")
        players = raid_nights.evening_players(evenings)
        # the most kills in one of the evening's raids (two Hyjal bosses), not the sum with Onyxia
        self.assertEqual(players[tonight["id"]]["P30"], 2)
        self.assertEqual(players[tonight["id"]]["P39"], 2)

        hyjal_b = next(i for i in tonight["night_ids"] if i != tonight["id"]
                       and "BBBBbbbb2222" in [r["code"] for r in raid_nights.get(i)["reports"]]
                       and raid_nights.get(i)["zone_name"] == "Hyjal Summit")
        raid_attendance.excuse(hyjal_b, 12, reason="", by="Mike")
        self.assertIn(12, raid_attendance.evening_excusals(evenings)[tonight["id"]])
        raid_attendance.unexcuse(tonight["id"], 12)  # from the evening: its other raids too
        self.assertEqual(raid_attendance.evening_excusals(evenings)[tonight["id"]], {})


def dungeon_fights(start_min, team=("P00", "P01", "P02", "P03", "P04")):
    """A dungeon run after the raid: trash and a boss on the dungeon's map."""
    return [fight(0, start_min, [], kill=None, map_id=36), fight(DUNGEON_BOSS, start_min + 10, team, map_id=36)]


class DungeonTests(Scoped):
    """A logger left running after the raid (an autolog) logs a dungeon too."""

    def setUp(self):
        super().setUp()
        store_raids()

    def test_is_dungeon(self):
        self.assertTrue(raids.is_dungeon(DUNGEONS))
        self.assertFalse(raids.is_dungeon(HYJAL))
        self.assertFalse(raids.is_dungeon(None))
        self.assertFalse(raids.is_dungeon(4242))  # unknown zone
        with mock.patch.object(config, "RAID_ZONE_IDS", [DUNGEONS]):
            self.assertFalse(raids.is_dungeon(DUNGEONS))  # a counted raid never is
        with mock.patch.object(config, "RAID_LOG_SKIP_DUNGEONS", False):
            self.assertFalse(raids.is_dungeon(DUNGEONS))

    def test_a_raid_log_going_on_into_a_dungeon(self):
        log = evening_log(TEAM_A, onyxia=False, hyjal_until=100)
        log["fights"] += dungeon_fights(130)
        log["end_ms"] = EVENING + 145 * MINUTE
        self.assertEqual([p["zone_name"] for p in raid_nights.cut(log)], ["Hyjal Summit"])
        night, _ = raid_nights.add_report("AAAAaaaa1111", info=log)
        self.assertEqual(len(raid_nights.recent()), 1)  # no night for the dungeon
        self.assertEqual(raid_nights.last_activity_ms(night), EVENING + 100 * MINUTE)  # the raid's end
        self.assertEqual(raid_nights.summary_ref("AAAAaaaa1111", HYJAL), "AAAAaaaa1111:1002")  # raid fights only

    def test_a_dungeon_part_cut_before_is_removed(self):
        log = evening_log(TEAM_A, onyxia=False, hyjal_until=100)
        log["fights"] += dungeon_fights(130)
        with mock.patch.object(config, "RAID_LOG_SKIP_DUNGEONS", False):
            raid_nights.add_report("AAAAaaaa1111", info=log)
        self.assertEqual(len(raid_nights.recent()), 2)
        dungeon = next(n for n in raid_nights.recent() if n["zone_id"] == DUNGEONS)
        result = raid_nights.update_report("AAAAaaaa1111", log)
        self.assertEqual([n["id"] for n in result["deleted"]], [dungeon["id"]])
        self.assertEqual([n["zone_id"] for n in raid_nights.recent()], [HYJAL])

    def test_a_dungeon_only_log(self):
        log = {"title": "Dungeons", "owner": "Eggmike", "zone_id": DUNGEONS, "zone_name": "Dungeons",
               "start_ms": EVENING, "end_ms": EVENING + 20 * MINUTE, "fights": dungeon_fights(0)}
        night, _ = raid_nights.add_report("DDDDdddd4444", info=log)
        self.assertTrue(raid_nights.dungeon_only(night))
        self.assertEqual(raid_nights.suggest(night)[0], None)
        # it turns into a raid later: a raid night after all
        log["fights"] += [fight(WINTERCHILL, 60, TEAM_A, map_id=2981)]
        raid_nights.update_report("DDDDdddd4444", log)
        night = raid_nights.require(night["id"])
        self.assertFalse(raid_nights.dungeon_only(night))
        self.assertEqual(night["zone_id"], HYJAL)


class FakeWcl:
    client_id = client_secret = "x"

    def __init__(self):
        self.kills = {}
        self.fail = set()
        self.infos = {}
        self.logs = {}  # code: a whole get_report_fights() answer
        self.info_calls = 0

    async def get_report_fights(self, code):
        self.info_calls += 1
        if code in self.fail:
            raise RuntimeError("down")
        if code in self.logs:
            return dict(self.logs[code])
        found = dict(self.infos.get(code) or info(EVENING, end_ms=EVENING + 60 * MINUTE))
        found["fights"] = kill_fights(self.kills.get(code) or {}, start_ms=found["start_ms"],
                                      end_ms=found.get("end_ms"))
        return found

    def summary_is_older_than(self, code, end_ms):
        return False

    def invalidate_report(self, code):
        pass


class CogTests(Scoped, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.wcl = FakeWcl()
        self.bot = SimpleNamespace(wcl=self.wcl, guilds=[], get_channel=lambda i: None, get_cog=lambda name: None,
                                   store=SimpleNamespace(set=mock.Mock()))
        self.cog = RaidLogsCog(self.bot)

    async def test_finish_reads_every_log_and_cutoff(self):
        await self.cog.ingest(["AAAAaaaa1111", "BBBBbbbb2222"], seen_at=datetime.now(timezone.utc))
        night = raid_nights.find_report("AAAAaaaa1111")["night_id"]
        self.assertEqual(raid_nights.find_report("BBBBbbbb2222")["night_id"], night)
        self.wcl.kills = {"AAAAaaaa1111": {"A": 3, "B": 3}, "BBBBbbbb2222": {"A": 3, "C": 1}}
        with self.assertRaises(RaidNightError):
            await self.cog.finish(night, by="Mike")  # untagged
        await self.cog.tag(night, "main", by="Mike")
        done = await self.cog.finish(night, by="Mike")
        self.assertEqual(done["status"], "processed")
        self.assertEqual(raid_nights.players(night), {"A": 3, "B": 3, "C": 1})
        self.assertEqual(done["primary_code"], "AAAAaaaa1111")

        # at the cutoff an untagged night is closed; a main one whose logs can't be read stays open
        other, _ = raid_nights.add_report("CCCCcccc3333", info=info(EVENING + 5 * 60 * MINUTE, zone_id=1008))
        broken, _ = raid_nights.add_report("DDDDdddd4444", info=info(EVENING + 5 * 60 * MINUTE, zone_id=1009))
        raid_nights.tag(broken["id"], "main", by="Mike")
        self.wcl.fail = {"DDDDdddd4444"}
        await self.cog.run_cutoff(datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(raid_nights.get(other["id"])["status"], "closed")
        self.assertEqual(raid_nights.get(broken["id"])["status"], "open")
        self.assertTrue(raid_nights.get(broken["id"])["players_error"])

    async def test_watch_tags_ends_finishes_and_reads_again(self):
        code = "AAAAaaaa1111"
        at = lambda minutes: raid_nights.from_ms(EVENING + minutes * MINUTE)  # noqa: E731
        with mock.patch.multiple(config, RAID_ZONE_IDS=[1007], RAID_PREVIOUS_ZONE_IDS=[], RAID_MAIN_DAYS=["thu"],
                                 RAID_LOG_AUTO_TAG="tag", RAID_LOG_IDLE_MINUTES=40, RAID_LOG_FINISH_WHEN_OVER=True):
            self.wcl.infos[code] = info(EVENING, end_ms=EVENING + 60 * MINUTE)
            await self.cog.ingest([code], seen_at=at(0))
            night = raid_nights.find_report(code)["night_id"]
            await self.cog.watch(at(70))  # tagged by the bot, still running
            found = raid_nights.get(night)
            self.assertEqual((found["kind"], found["status"], found["ended_ms"]), ("main", "open", None))

            self.wcl.kills = {code: {"A": 2}}
            await self.cog.watch(at(110))  # 50 minutes without events: over, finished
            found = raid_nights.get(night)
            self.assertEqual((found["status"], found["auto"]), ("processed", 1))
            self.assertEqual(found["ended_ms"], EVENING + 60 * MINUTE)

            self.wcl.infos[code] = info(EVENING, end_ms=EVENING + 150 * MINUTE)  # they went on
            await self.cog.watch(at(160))
            self.assertIsNone(raid_nights.get(night)["ended_ms"])
            self.wcl.kills = {code: {"A": 4, "B": 1}}
            await self.cog.watch(at(200))  # over again: read again
            self.assertEqual(raid_nights.players(night), {"A": 4, "B": 1})

            # a reset after the bot's tag sticks
            other = "BBBBbbbb2222"
            self.wcl.infos[other] = info(EVENING + 30 * 60 * MINUTE, end_ms=None)  # Friday
            await self.cog.ingest([other], seen_at=at(1800))
            second = raid_nights.find_report(other)["night_id"]
            await self.cog.watch(at(1801))
            self.assertEqual(raid_nights.get(second)["kind"], "alt")
            raid_nights.reset(second)
            await self.cog.watch(at(1802))
            self.assertEqual(raid_nights.get(second)["kind"], "untagged")

        with mock.patch.multiple(config, RAID_LOG_AUTO_TAG="off", RAID_LOG_IDLE_MINUTES=0):
            calls = self.wcl.info_calls
            await self.cog.watch(at(1803))
            self.assertEqual(self.wcl.info_calls, calls)  # nothing to do: WarcraftLogs isn't asked

    async def test_watch_splits_an_evening_and_finishes_each_raid(self):
        store_raids()
        at = lambda minutes: raid_nights.from_ms(EVENING + minutes * MINUTE)  # noqa: E731
        shown = []
        self.cog.show = mock.AsyncMock(side_effect=lambda night_id: shown.append(night_id))
        with mock.patch.multiple(config, RAID_ZONE_IDS=[HYJAL, ONYXIA], RAID_PREVIOUS_ZONE_IDS=[],
                                 RAID_MAIN_DAYS=["thu"], RAID_LOG_AUTO_TAG="tag", RAID_LOG_IDLE_MINUTES=40,
                                 RAID_LOG_FINISH_WHEN_OVER=True, RAID_AFTER_MAIN="nothing"):
            self.wcl.logs = {"AAAAaaaa1111": evening_log(TEAM_A), "BBBBbbbb2222": evening_log(TEAM_B, owner="Jaina")}
            await self.cog.ingest(["AAAAaaaa1111", "BBBBbbbb2222"], seen_at=at(-15))
            onyxia = raid_nights.find_report("AAAAaaaa1111")["night_id"]
            self.wcl.logs = {"AAAAaaaa1111": evening_log(TEAM_A, hyjal_until=80),
                             "BBBBbbbb2222": evening_log(TEAM_B, hyjal_until=80, owner="Jaina")}
            calls = self.wcl.info_calls
            shown.clear()
            await self.cog.watch(at(85))
            self.assertEqual(self.wcl.info_calls - calls, 2)  # each log once
            nights = raid_nights.recent()
            self.assertEqual(len(nights), 3)
            self.assertTrue({n["id"] for n in nights} <= set(shown))  # new nights get their message
            # Onyxia ended at 19:05: over and finished with everyone; the Hyjal groups still run
            found = raid_nights.get(onyxia)
            self.assertEqual((found["kind"], found["status"]), ("main", "processed"))
            self.assertEqual(len(raid_nights.players(onyxia)), 40)
            hyjal = [n for n in nights if n["id"] != onyxia]
            self.assertTrue(all(n["status"] == "open" and n["kind"] == "main" for n in hyjal))
            await self.cog.watch(at(130))
            for night in hyjal:
                self.assertEqual(raid_nights.get(night["id"])["status"], "processed")
                self.assertEqual(len(raid_nights.players(night["id"])), 20)

    async def test_dungeon_only_nights_are_not_posted(self):
        store_raids()
        sent, deleted = [], []

        async def send(content=None, **kwargs):
            sent.append(content)
            return SimpleNamespace(id=len(sent))

        channel = SimpleNamespace(id=77, send=send, get_partial_message=lambda i: SimpleNamespace(
            edit=mock.AsyncMock(), delete=mock.AsyncMock(side_effect=lambda: deleted.append(i))))
        self.bot.get_channel = lambda i: channel if i == 77 else None
        self.cog.repost_channel_id = 77
        self.wcl.logs["DDDDdddd4444"] = {"title": "Dungeons", "owner": "Eggmike", "zone_id": DUNGEONS,
                                         "zone_name": "Dungeons", "start_ms": EVENING, "end_ms": EVENING + 20 * MINUTE,
                                         "fights": dungeon_fights(0)}
        await self.cog.ingest(["DDDDdddd4444"], seen_at=datetime.now(timezone.utc))
        self.assertEqual(sent, [])
        # a night posted before it turned out to be a dungeon loses its message
        night = raid_nights.find_report("DDDDdddd4444")["night_id"]
        raid_nights.set_message(night, 77, 5)
        await self.cog.show(night)
        self.assertEqual(deleted, [5])
        self.assertIsNone(raid_nights.get(night)["message_id"])

    async def test_after_the_raid(self):
        sent = []

        async def send(content=None, **kwargs):
            sent.append(content)
            return SimpleNamespace(id=len(sent))

        channel = SimpleNamespace(id=77, send=send, get_partial_message=lambda i: SimpleNamespace(edit=mock.AsyncMock()))
        summaries = SimpleNamespace(post_automatically=mock.AsyncMock(
            return_value={"ok": True, "thread": SimpleNamespace(jump_url="https://discord.com/channels/1/2")}))
        self.bot.get_channel = lambda i: channel if i == 77 else None
        self.bot.get_cog = lambda name: summaries if name == "RaidSummaryCog" else None
        self.cog.repost_channel_id = 77
        self.wcl.kills = {"AAAAaaaa1111": {"A": 2}, "BBBBbbbb2222": {"B": 2}}

        main, _ = raid_nights.add_report("AAAAaaaa1111", info=info(EVENING))
        raid_nights.tag(main["id"], "main", by="Mike")
        with mock.patch.multiple(config, RAID_AFTER_MAIN="post", RAID_AFTER_ALT="prompt"):
            done = await self.cog.finish(main["id"], by="Mike")
            self.assertEqual(done["summary_url"], "https://discord.com/channels/1/2")
            summaries.post_automatically.assert_awaited_once_with("AAAAaaaa1111", 1007, "main")
            self.assertTrue(any(t and "is posted" in t for t in sent))
            with self.assertRaises(RaidNightError):
                await self.cog.post_summary(main["id"])  # already posted

            alt, _ = raid_nights.add_report("BBBBbbbb2222", info=info(EVENING + 300 * MINUTE))
            raid_nights.tag(alt["id"], "alt", by="Mike")
            await self.cog.finish(alt["id"], by="Mike")
            self.assertEqual(summaries.post_automatically.await_count, 1)  # alt: only the button
            self.assertTrue(any(t and "Post its raid summary" in t for t in sent))
            self.bot.store.set.assert_called()

            # the bot can't post it: the reason is kept and moderators get the button instead
            summaries.post_automatically.return_value = {"ok": False, "error": "No raid-summary forum is set."}
            with mock.patch.object(config, "RAID_AFTER_ALT", "post"):
                third, _ = raid_nights.add_report("CCCCcccc3333", info=info(EVENING + 600 * MINUTE))
                raid_nights.tag(third["id"], "alt", by="Mike")
                self.wcl.kills["CCCCcccc3333"] = {"C": 1}
                before = len(sent)
                done = await self.cog.finish(third["id"], by="Mike")
                self.assertEqual(done["summary_error"], "No raid-summary forum is set.")
                self.assertTrue(any(t and "Post its raid summary" in t for t in sent[before:]))

    async def test_picker_entries(self):
        await self.cog.ingest(["AAAAaaaa1111"], seen_at=datetime.now(timezone.utc))
        entries = self.cog.get_recent_entries_for_picker()
        self.assertEqual(entries[0]["report_code"], "AAAAaaaa1111")
        self.assertEqual(entries[0]["date_guess"], "2026-12-10")


class ApiCase(Scoped, unittest.IsolatedAsyncioTestCase):
    """A dashboard with the raid-log and attendance cogs, as a moderator."""

    async def asyncSetUp(self):
        self.levels = {"moderator"}

        async def fake_levels(_bot, _user_id, fresh=False):
            return set(self.levels)

        fresh_role = SimpleNamespace(id=FRESH, name="Fresh")
        jaina = SimpleNamespace(id=12, display_name="Jaina", bot=False, roles=[fresh_role],
                                display_avatar=SimpleNamespace(url="https://a/1.png"))
        guild = SimpleNamespace(id=1, name="Test", icon=None, member_count=1, members=[jaina], roles=[fresh_role],
                                get_member=lambda i: jaina if i == 12 else None, get_role=lambda i: None)
        self.wcl = FakeWcl()
        cogs = {}
        bot = SimpleNamespace(guilds=[guild], latency=0.05, is_ready=lambda: True, is_closed=lambda: False, user=None,
                              store=SimpleNamespace(items=lambda: [], set=mock.Mock()), get_channel=lambda cid: None,
                              blizzard=object(), wcl=self.wcl, get_cog=lambda name: cogs.get(name))
        self.cogs = cogs
        cogs["RaidLogsCog"] = RaidLogsCog(bot)
        cogs["AttendanceCog"] = AttendanceCog(bot)
        roster.store_roster([char(3, 30, name="Jaina", surname="Proud")], "encore")
        roster.link("jaina-proud", 12, by="Mike", as_moderator=True)
        self._patches = [mock.patch.object(auth, "levels_for", fake_levels),
                         mock.patch.object(wow_api, "reference", mock.AsyncMock(return_value={"classes": []}))]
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



class ApiTests(ApiCase):
    async def test_raid_flow(self):
        resp = await self.client.post("/api/raids/reports", json={"link": "https://forever.warcraftlogs.com/reports/"
                                                                          "AAAAaaaa1111#fight=3"}, headers=self.headers)
        self.assertEqual(resp.status, 200)
        night = (await resp.json())["id"]
        resp = await self.client.post("/api/raids/reports", json={"link": "AAAAaaaa1111"}, headers=self.headers)
        self.assertEqual(resp.status, 400)  # already there
        resp = await self.client.post(f"/api/raids/{night}/tag", json={"kind": "main"}, headers=self.headers)
        self.assertEqual((await resp.json())["kind"], "main")
        self.wcl.kills = {"AAAAaaaa1111": {"Jaina Proud": 2, "Thrall": 1}}
        resp = await self.client.post(f"/api/raids/{night}/finish", headers=self.headers)
        self.assertEqual((await resp.json())["players"], 2)

        detail = await (await self.client.get(f"/api/raids/{night}")).json()
        jaina = next(p for p in detail["player_list"] if p["name"] == "Jaina Proud")
        self.assertEqual(jaina["member"], {"id": "12", "name": "Jaina"})
        listing = await (await self.client.get("/api/raids")).json()
        self.assertEqual(listing["nights"][0]["reports"][0]["url"],
                         "https://forever.warcraftlogs.com/reports/AAAAaaaa1111")

        overview = await (await self.client.get("/api/attendance")).json()
        self.assertEqual(overview["members"][0]["id"], "12")
        self.assertEqual(overview["members"][0]["nights"], ["present"])
        self.assertEqual(overview["unmatched"], [{"name": "Thrall", "raids": 1}])

        resp = await self.client.post("/api/attendance/exclusions", json={"member_id": "99"}, headers=self.headers)
        self.assertEqual(resp.status, 400)  # not tracked
        db.execute("UPDATE raid_nights SET processed_at = '2026-01-01T00:00:00+00:00'")  # before leaving out
        resp = await self.client.post("/api/attendance/exclusions", json={"member_id": "12", "reason": "holiday"},
                                      headers=self.headers)
        self.assertEqual(resp.status, 200)
        resp = await self.client.delete("/api/attendance/exclusions/12", headers=self.headers)
        self.assertEqual((await resp.json())["excused"], 0)

        resp = await self.client.post(f"/api/raids/{night}/summary", headers=self.headers)
        self.assertEqual(resp.status, 400)  # raid summaries are off here

        resp = await self.client.delete("/api/raids/reports/AAAAaaaa1111?night=x", headers=self.headers)
        self.assertEqual(resp.status, 400)
        resp = await self.client.delete(f"/api/raids/reports/AAAAaaaa1111?night={night}", headers=self.headers)
        self.assertEqual((await resp.json())["deleted"], night)

    async def test_moving_a_part(self):
        store_raids()
        self.wcl.logs = {"AAAAaaaa1111": evening_log(TEAM_A, hyjal_until=80),
                         "BBBBbbbb2222": evening_log(TEAM_B, hyjal_until=80, owner="Jaina")}
        for code in self.wcl.logs:
            resp = await self.client.post("/api/raids/reports", json={"link": code}, headers=self.headers)
            self.assertEqual(resp.status, 200)
        listing = await (await self.client.get("/api/raids")).json()
        self.assertEqual(len(listing["nights"]), 3)
        onyxia = next(n for n in listing["nights"] if n["zone_name"] == "Onyxia's Lair")
        self.assertTrue(all(r["split"] and r["fights"] >= 1 for r in onyxia["reports"]))
        team_b = next(n for n in listing["nights"] if n["zone_name"] == "Hyjal Summit"
                      and n["reports"][0]["code"] == "BBBBbbbb2222")
        team_a = next(n for n in listing["nights"] if n["zone_name"] == "Hyjal Summit" and n["id"] != team_b["id"])
        resp = await self.client.post("/api/raids/reports/BBBBbbbb2222/move",
                                      json={"night_id": team_b["id"], "from": onyxia["id"]}, headers=self.headers)
        self.assertEqual(resp.status, 400)  # Onyxia's part can't go on a Hyjal night
        resp = await self.client.post("/api/raids/reports/BBBBbbbb2222/move",
                                      json={"night_id": team_a["id"], "from": team_b["id"]}, headers=self.headers)
        body = await resp.json()
        self.assertEqual((body["deleted"], len(body["night"]["reports"])), (team_b["id"], 2))

    async def test_reviewers_are_refused(self):
        self.levels = {"reviewer"}
        for method, path in (("get", "/api/raids"), ("get", "/api/attendance"), ("post", "/api/raids/1/finish")):
            resp = await getattr(self.client, method)(path, headers=self.headers)
            self.assertEqual(resp.status, 403, path)


if __name__ == "__main__":
    unittest.main()
