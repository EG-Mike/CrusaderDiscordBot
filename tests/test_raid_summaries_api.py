"""The Raid summaries page (webapi/raid_summaries_api.py) and the summary
cog's interaction-free changes behind it (cogs/raid_summary.py)."""

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.test_raid_nights import ApiCase

from cogs.raid_summary import RaidSummaryCog
from storage import ApplicationStore

EXPORT = "dateTime,character,itemID,offspec,id\n2026-12-13 21:00,Eggmike,278508,0,a1\n2026-12-13 21:05,Moff,278513,1,a2\n"


def record(code="AAAAaaaa1111", loot_rows=None):
    return {"thread_id": 555, "report_code": code, "page_message_ids": [900], "pre_loot_blocks": [],
            "loot_blocks": [], "note": None, "media_link": None, "banner_url": None,
            "loot_rows": loot_rows or [],
            "header_ctx": {"tier_name": "Hyjal", "report_date": "2026-12-13", "clear_label": "Full Clear!",
                           "killed_count": 5, "attempted_count": 5, "total_pulls": 7, "loot_count": 0,
                           "loot_pending": not loot_rows, "duration_line": "", "clear_time_lines": []}}


def summary_cog(store_path):
    bot = SimpleNamespace(get_channel=lambda cid: None, guilds=[SimpleNamespace(id=1)],
                          wcl=SimpleNamespace(get_report_role_composition=mock.AsyncMock(return_value={"classes": {}})),
                          blizzard=None,
                          wowhead=SimpleNamespace(get_item=mock.AsyncMock(
                              side_effect=lambda i: {"id": i, "name": f"Thing {i}", "icon_slug": "x",
                                                     "icon_url": "https://z/x.jpg", "quality": 4})))
    with mock.patch("cogs.raid_summary.ApplicationStore", lambda path: ApplicationStore(path=store_path)):
        cog = RaidSummaryCog(bot)
    cog._reconcile_pages = mock.AsyncMock(return_value=None)
    cog._build_loot_lines = mock.AsyncMock(side_effect=lambda loot, guild, classes: [r["item"]["name"] for r in loot])
    return cog


class CogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cog = summary_cog(os.path.join(self.dir.name, "store.json"))
        self.cog.store.set(900, **record())
        self.cog.store.set(800, **record())          # an older post of the same log
        self.cog.store.set("records", data={})        # not a summary

    def tearDown(self):
        self.dir.cleanup()

    def test_posted_summaries_keep_the_newest_post_per_log(self):
        self.assertEqual([mid for mid, _ in self.cog.posted_summaries()], [900])
        self.assertIsNone(self.cog.summary_record(1))

    async def test_set_loot_and_note(self):
        rows = [{"item_id": 278508, "character": "Eggmike", "offspec": False, "date": "x", "gargul_id": "a"}]
        result = await self.cog.set_loot(900, rows)
        self.assertEqual((result["ok"], result["count"]), (True, 1))
        stored = self.cog.store.get(900)
        self.assertEqual(stored["loot_rows"], rows)
        self.assertFalse(stored["header_ctx"]["loot_pending"])
        self.cog._reconcile_pages.assert_awaited()

        result = await self.cog.set_note(900, "  First kill!  ", "")
        self.assertTrue(result["ok"])
        self.assertEqual((self.cog.store.get(900)["note"], self.cog.store.get(900)["media_link"]), ("First kill!", None))

    async def test_unknown_summary_and_discord_failure(self):
        self.assertFalse((await self.cog.set_note(1, "x", None))["ok"])
        self.cog._reconcile_pages = mock.AsyncMock(return_value="The thread is gone.")
        self.assertEqual(await self.cog.set_note(900, "x", None), {"ok": False, "error": "The thread is gone."})


def night_record(code, date, killed, attempted, loot=None, thread=555, **extra):
    rec = record(code, loot_rows=loot)
    rec["thread_id"] = thread
    rec["pre_loot_blocks"] = [{"content": f"**Boss-by-boss** {code}", "chars": 20, "units": 2}]
    rec["header_ctx"].update(report_date=date, killed_count=len(killed), attempted_count=len(attempted),
                             total_pulls=len(attempted) + 2, clear_label="Progress Raid",
                             killed_ids=killed, attempted_ids=attempted, duration_line=f"⏱️ {date}")
    rec.update(extra)
    return rec


class CombineTests(unittest.IsolatedAsyncioTestCase):
    """A raid cleared over several nights, combined into one summary."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cog = summary_cog(os.path.join(self.dir.name, "store.json"))
        self.cog._reconcile_pages = mock.AsyncMock(side_effect=lambda mid, rec, pages: self.cog.store.set(mid, **rec))
        self.threads = {}

        async def fetch_channel(thread_id):
            thread = self.threads.setdefault(thread_id, SimpleNamespace(
                name=f"thread {thread_id}", parent=None, edit=mock.AsyncMock(), delete=mock.AsyncMock()))
            return thread
        self.cog.bot.fetch_channel = fetch_channel
        tier = {"name": "Hyjal", "bosses": {"A": 1, "B": 2, "C": 3}}
        self.cog._resolve_tier = lambda name: tier
        loot = [{"item_id": 278508, "character": "Eggmike", "offspec": False, "date": "x", "gargul_id": "a"}]
        self.cog.store.set(900, **night_record("NIGHTTWO", "2026-12-13", [2, 3], [2, 3], loot=loot, thread=556))
        self.cog.store.set(800, **night_record("NIGHTONE", "2026-12-06", [1, 2], [1, 2, 3], note="Night one",
                                               thread=555))

    def tearDown(self):
        self.dir.cleanup()

    async def test_combines_into_the_earliest_and_counts_each_boss_once(self):
        with mock.patch("raid_nights.night_of_ref", return_value=None):
            result = await self.cog.combine_summaries([900, 800])
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["message_id"], result["nights"], result["deleted"]), (800, 2, ["thread 556"]))
        self.assertIsNone(self.cog.summary_record(900))          # the later thread is gone
        self.threads[556].delete.assert_awaited()
        combined = self.cog.summary_record(800)
        ctx = combined["header_ctx"]
        self.assertEqual((ctx["killed_count"], ctx["attempted_count"], ctx["clear_label"]), (3, 3, "Full Clear!"))
        self.assertEqual(ctx["report_date"], "2026-12-06 & 2026-12-13")
        self.assertEqual(combined["merged_report_codes"], ["NIGHTONE", "NIGHTTWO"])
        texts = [b["content"] for b in combined["pre_loot_blocks"]]
        self.assertTrue(texts[0].startswith("### 🌙 Night 1 — 2026-12-06"))
        self.assertIn("**Boss-by-boss** NIGHTTWO", texts)
        self.assertEqual(len(combined["loot_rows"]), 1)             # the loot is kept
        self.assertEqual(combined["note"], "Night one")
        self.threads[555].edit.assert_awaited()                   # renamed

    async def test_a_combined_summary_takes_a_later_night_without_nesting(self):
        with mock.patch("raid_nights.night_of_ref", return_value=None):
            await self.cog.combine_summaries([900, 800])
            self.cog.store.set(700, **night_record("NIGHTTHREE", "2026-12-20", [], [1], thread=557))
            result = await self.cog.combine_summaries([800, 700])
        self.assertTrue(result["ok"], result)
        combined = self.cog.summary_record(800)
        headings = [b["content"].split("\n")[0] for b in combined["pre_loot_blocks"] if b["content"].startswith("###")]
        self.assertEqual(headings, ["### 🌙 Night 1 — 2026-12-06", "### 🌙 Night 2 — 2026-12-13",
                                    "### 🌙 Night 3 — 2026-12-20"])
        self.assertEqual(combined["header_ctx"]["killed_count"], 3)

    async def test_refuses_other_raids_and_single_summaries(self):
        other = night_record("KARA", "2026-12-07", [1], [1], thread=558)
        other["header_ctx"]["tier_name"] = "Karazhan"
        self.cog.store.set(600, **other)
        self.assertFalse((await self.cog.combine_summaries([800, 600]))["ok"])
        self.assertFalse((await self.cog.combine_summaries([800]))["ok"])
        self.assertFalse((await self.cog.combine_summaries([800, 1]))["ok"])
        self.assertIsNotNone(self.cog.summary_record(600))

    async def test_older_posts_take_the_bosses_from_their_raid_nights(self):
        old = night_record("OLDNIGHT", "2026-12-01", [], [])
        del old["header_ctx"]["killed_ids"], old["header_ctx"]["attempted_ids"]
        bosses = [{"id": 1, "kills": 1, "pulls": 2}, {"id": 3, "kills": 0, "pulls": 4}, {"id": 99, "kills": 1, "pulls": 1}]
        with mock.patch("raid_nights.night_of_ref", return_value=None):
            parts = self.cog._night_parts(old, self.cog._resolve_tier("Hyjal"))
        self.assertIsNone(parts[0]["killed_ids"])
        with mock.patch("raid_nights.night_of_ref", return_value=4), \
                mock.patch("raid_nights.get", return_value={"id": 4}), \
                mock.patch("raid_nights.bosses", return_value=bosses):
            parts = self.cog._night_parts(old, self.cog._resolve_tier("Hyjal"))
        self.assertEqual((parts[0]["killed_ids"], parts[0]["attempted_ids"]), ([1], [1, 3]))


class ApiTests(ApiCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.dir = tempfile.TemporaryDirectory()
        self.summaries = summary_cog(os.path.join(self.dir.name, "store.json"))
        self.summaries.store.set(900, **record())
        self.cogs["RaidSummaryCog"] = self.summaries

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.dir.cleanup()

    async def test_list_detail_and_changes(self):
        body = await (await self.client.get("/api/raid-summaries")).json()
        self.assertTrue(body["enabled"])
        self.assertEqual([(s["id"], s["raid"], s["loot_pending"]) for s in body["summaries"]], [("900", "Hyjal", True)])
        self.assertEqual(body["summaries"][0]["thread_url"], "https://discord.com/channels/1/555")

        resp = await self.client.post("/api/raid-summaries/900/loot", json={"text": EXPORT}, headers=self.headers)
        self.assertEqual(resp.status, 200)
        detail = await resp.json()
        self.assertEqual([(l["name"], l["character"], l["offspec"]) for l in detail["loot"]],
                         [("Thing 278508", "Eggmike", False), ("Thing 278513", "Moff", True)])
        self.assertTrue(detail["loot"][0]["url"])
        self.assertFalse(detail["discord_outdated"])

        # A post drawn while the items were still unknown is flagged as outdated.
        stale = dict(self.summaries.summary_record(900))
        stale["loot_blocks"] = [{"content": "**Loot**\nItem #278508\nItem #278513", "chars": 1, "units": 2}]
        self.summaries.store.set(900, **stale)
        self.assertTrue((await (await self.client.get("/api/raid-summaries/900")).json())["discord_outdated"])

        resp = await self.client.post("/api/raid-summaries/900/loot", json={"refresh": True}, headers=self.headers)
        self.assertEqual(resp.status, 200)
        self.assertFalse((await resp.json())["discord_outdated"])

        resp = await self.client.put("/api/raid-summaries/900/note",
                                     json={"note": "GG", "media_link": "https://youtu.be/x"}, headers=self.headers)
        self.assertEqual((await resp.json())["note"], "GG")
        self.assertEqual((await (await self.client.get("/api/raid-summaries/900")).json())["media_link"],
                         "https://youtu.be/x")

    async def test_bad_input(self):
        for path, body in (("/api/raid-summaries/900/loot", {"text": "not,a,gargul\n1,2,3"}),
                           ("/api/raid-summaries/900/loot", {"text": ""}),
                           ("/api/raid-summaries/900/loot", {"text": "x" * 600_000}),
                           ("/api/raid-summaries/900/loot", {"refresh": True}),   # no loot yet
                           ):
            resp = await self.client.post(path, json=body, headers=self.headers)
            self.assertEqual(resp.status, 400, body if len(str(body)) < 100 else path)
        for body in ({"note": "x" * 301}, {"media_link": "javascript:alert(1)"}, {"note": 5}):
            resp = await self.client.put("/api/raid-summaries/900/note", json=body, headers=self.headers)
            self.assertEqual(resp.status, 400, body)
        self.assertEqual((await self.client.get("/api/raid-summaries/1")).status, 404)
        self.assertEqual((await self.client.get("/api/raid-summaries/abc")).status, 404)
        for body in ({"ids": ["900"]}, {"ids": "900"}, {"ids": ["900", "x"]}, {"ids": [str(i) for i in range(11)]}):
            resp = await self.client.post("/api/raid-summaries/combine", json=body, headers=self.headers)
            self.assertEqual(resp.status, 400, body)
        resp = await self.client.post("/api/raid-summaries/combine", json={"ids": ["900", "1"]}, headers=self.headers)
        self.assertEqual(resp.status, 404)

    async def test_combine(self):
        other = record("BBBBbbbb2222")
        other["thread_id"] = 556
        other["header_ctx"]["report_date"] = "2026-12-20"
        self.summaries.store.set(950, **other)
        self.summaries.combine_summaries = mock.AsyncMock(return_value={
            "ok": True, "error": None, "message_id": 900, "thread_url": None, "deleted": [], "nights": 2})
        resp = await self.client.post("/api/raid-summaries/combine", json={"ids": ["900", "950"]}, headers=self.headers)
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["id"], "900")
        self.summaries.combine_summaries.assert_awaited_with([900, 950])

    async def test_switched_off(self):
        del self.cogs["RaidSummaryCog"]
        self.assertFalse((await (await self.client.get("/api/raid-summaries")).json())["enabled"])
        self.assertEqual((await self.client.get("/api/raid-summaries/900")).status, 409)

    async def test_reviewers_are_refused(self):
        self.levels = {"reviewer"}
        for method, path in (("get", "/api/raid-summaries"), ("get", "/api/raid-summaries/900"),
                             ("post", "/api/raid-summaries/900/loot"), ("put", "/api/raid-summaries/900/note"),
                             ("post", "/api/raid-summaries/combine")):
            resp = await getattr(self.client, method)(path, json={}, headers=self.headers)
            self.assertEqual(resp.status, 403, path)


if __name__ == "__main__":
    unittest.main()
