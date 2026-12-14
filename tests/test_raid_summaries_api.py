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

    async def test_switched_off(self):
        del self.cogs["RaidSummaryCog"]
        self.assertFalse((await (await self.client.get("/api/raid-summaries")).json())["enabled"])
        self.assertEqual((await self.client.get("/api/raid-summaries/900")).status, 409)

    async def test_reviewers_are_refused(self):
        self.levels = {"reviewer"}
        for method, path in (("get", "/api/raid-summaries"), ("get", "/api/raid-summaries/900"),
                             ("post", "/api/raid-summaries/900/loot"), ("put", "/api/raid-summaries/900/note")):
            resp = await getattr(self.client, method)(path, json={}, headers=self.headers)
            self.assertEqual(resp.status, 403, path)


if __name__ == "__main__":
    unittest.main()
