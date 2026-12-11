"""The raid night message (raid_night_card.py): its sections and layout, the
night's name, and the Raid message layout dashboard API."""

import asyncio
import unittest
from unittest import mock

import discord

from tests.test_raid_nights import (ANETHERON, ApiCase, Scoped, TEAM_A, WINTERCHILL, evening_log,
                                    store_raids)

import card_layout
import raid_night_card
import raid_nights


def texts(night, layout=None, ctx=None):
    return {entry["id"]: text for entry, text in
            raid_night_card.section_texts(night, layout or raid_night_card.LAYOUT.default(), ctx)}


class CardTests(Scoped):
    def setUp(self):
        super().setUp()
        store_raids()

    def hyjal(self):
        raid_nights.add_report("AAAAaaaa1111", info=evening_log(TEAM_A, onyxia=False, hyjal_until=100))
        return next(n for n in raid_nights.recent() if n["zone_name"] == "Hyjal Summit")

    def test_header_has_the_date_and_start(self):
        night = self.hyjal()
        header = raid_night_card.header(night)
        self.assertIn("Hyjal Summit", header)
        self.assertIn("Thursday 10 December 2026", header)
        self.assertIn("started 20:55", header)
        renamed = raid_nights.set_name(night["id"], "  Hyjal   group 2 ")
        self.assertEqual(renamed["name"], "Hyjal group 2")
        self.assertEqual(raid_nights.label(renamed), "Hyjal group 2, Thu 10 Dec")
        self.assertIn("Hyjal group 2", raid_night_card.header(renamed))
        self.assertIsNone(raid_nights.set_name(night["id"], "")["name"])
        self.assertEqual(len(raid_nights.set_name(night["id"], "x" * 100)["name"]), raid_nights.NAME_LIMIT)

    def test_players_and_bosses(self):
        night = self.hyjal()
        shown = texts(night)
        self.assertIn(f"👥 **Players** ({len(TEAM_A)})", shown["players"])
        self.assertIn("✅ Rage Winterchill", shown["bosses"])
        self.assertIn("✅ Anetheron", shown["bosses"])
        self.assertIn("2/2", shown["bosses"])
        bosses = {b["id"]: b for b in raid_nights.bosses(night)}
        self.assertEqual((bosses[WINTERCHILL]["kills"], bosses[WINTERCHILL]["pulls"]), (1, 2))
        self.assertEqual(bosses[ANETHERON]["kills"], 1)

        layout = raid_night_card.LAYOUT.default()
        players = next(e for e in layout if e["id"] == "players")
        players["options"].update(style="count", title="")
        self.assertEqual(texts(night, layout)["players"], f"👥 {len(TEAM_A)} players")
        players["options"].update(style="names", kills=True, class_icons=True, unlinked=True)
        ctx = raid_night_card.Context(class_icons={TEAM_A[0].lower(): "<:mage:1>"}, linked={TEAM_A[1].lower()})
        text = texts(night, layout, ctx)["players"]
        self.assertIn(f"<:mage:1> {TEAM_A[0]}", text)
        self.assertIn(f"{TEAM_A[1]} (", text)
        self.assertNotIn(f"{TEAM_A[1]} (2) ⚠️", text)
        self.assertIn("⚠️", text)

        hidden = [dict(e, show=e["id"] != "players") for e in raid_night_card.LAYOUT.default()]
        self.assertNotIn("players", texts(night, hidden))

    def test_an_empty_live_log_shows_no_players_yet(self):
        night, _ = raid_nights.add_report("BBBBbbbb2222", info={**evening_log(TEAM_A, onyxia=False, hyjal_until=None),
                                                                "fights": [], "zone_id": None})
        shown = texts(night)
        self.assertNotIn("players", shown)
        self.assertNotIn("bosses", shown)
        self.assertIn("logs", shown)

    def test_build_is_a_components_message(self):
        night = self.hyjal()
        button = discord.ui.Button(label="Main raid", custom_id="raidlog_tag_main_btn")
        view = raid_night_card.build(night, [button], layout=raid_night_card.LAYOUT.default())
        self.assertIsInstance(view, discord.ui.LayoutView)
        container, row = view.children
        self.assertIsInstance(container, discord.ui.Container)
        self.assertIsInstance(row, discord.ui.ActionRow)

    def test_layout_choices_are_checked(self):
        layout = raid_night_card.LAYOUT.default()
        next(e for e in layout if e["id"] == "players")["options"]["style"] = "everything"
        with self.assertRaises(ValueError):
            raid_night_card.LAYOUT.validate(layout)
        saved = raid_night_card.LAYOUT.save(raid_night_card.LAYOUT.default())
        self.assertEqual(saved, raid_night_card.LAYOUT.current())
        # the two layouts are stored apart
        self.assertNotEqual(raid_night_card.LAYOUT.key, card_layout.APPLICATION.key)


class LayoutApiTests(ApiCase):
    async def test_layout_preview_save_and_name(self):
        store_raids()
        self.wcl.logs = {"AAAAaaaa1111": evening_log(TEAM_A, onyxia=False, hyjal_until=100)}
        resp = await self.client.post("/api/raids/reports", json={"link": "AAAAaaaa1111"}, headers=self.headers)
        night = (await resp.json())["id"]

        config = await (await self.client.get("/api/raids/message-layout")).json()
        self.assertEqual(config["choices"][0]["id"], str(night))
        self.assertIn("players", [s["id"] for s in config["sections"]])
        style = next(o for s in config["sections"] if s["id"] == "players" for o in s["options"] if o["key"] == "style")
        self.assertEqual(style["kind"], "choice")

        resp = await self.client.post("/api/raids/message-layout/preview",
                                      json={"layout": config["layout"], "item_id": str(night)}, headers=self.headers)
        preview = await resp.json()
        self.assertIn("Hyjal Summit", preview["header"])
        self.assertIn("players", [b["id"] for b in preview["blocks"]])
        self.assertEqual([b["label"] for b in preview["buttons"]], ["Main raid", "Alt raid", "Other"])

        layout = [dict(e, show=e["id"] != "players") for e in config["layout"]]
        with mock.patch.object(self.cogs["RaidLogsCog"], "refresh_messages", mock.AsyncMock()) as redraw:
            resp = await self.client.put("/api/raids/message-layout", json={"layout": layout}, headers=self.headers)
            self.assertEqual(resp.status, 200)
            await self._settle()
            redraw.assert_awaited()
        self.assertFalse(next(e for e in raid_night_card.LAYOUT.current() if e["id"] == "players")["show"])
        resp = await self.client.put("/api/raids/message-layout", json={"layout": "x"}, headers=self.headers)
        self.assertEqual(resp.status, 400)

        resp = await self.client.post(f"/api/raids/{night}/name", json={"name": "Hyjal, group 2"}, headers=self.headers)
        body = await resp.json()
        self.assertEqual((body["name"], body["label"]), ("Hyjal, group 2", "Hyjal, group 2, Thu 10 Dec"))
        resp = await self.client.post(f"/api/raids/{night}/name", json={"name": 5}, headers=self.headers)
        self.assertEqual(resp.status, 400)

    async def test_reviewers_are_refused(self):
        self.levels = {"reviewer"}
        for method, path in (("get", "/api/raids/message-layout"), ("put", "/api/raids/message-layout"),
                             ("post", "/api/raids/message-layout/preview"), ("post", "/api/raids/1/name")):
            resp = await getattr(self.client, method)(path, headers=self.headers)
            self.assertEqual(resp.status, 403, path)

    @staticmethod
    async def _settle():
        for _ in range(3):
            await asyncio.sleep(0)


if __name__ == "__main__":
    unittest.main()
