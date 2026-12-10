"""card_layout.py, the card built from it (application_card.py) and its
dashboard API (webapi/card_layout_api.py)."""

import time
import unittest
from types import SimpleNamespace
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from tests.helpers import DatabaseTestCase
from tests.test_apply_card import summary, texts

import application_card
import audit
import card_layout
import config
from webapi import auth, server

H = {server.CSRF_HEADER: "1"}
PARSES = {"found": True, "name": "Eggmike Thewhite", "metric": "hps", "url": "https://forever.warcraftlogs.com/x",
          "hidden": False, "fetched_at": 1793870000, "zones": [
              {"zone_id": 3002, "name": "Hyjal Summit", "best_average": 81.3, "median_average": 64.0, "kills": 3,
               "full_clears": 0, "bosses": [{"id": 3337, "name": "Bandalar", "kills": 2, "best": 96.4, "median": 80},
                                            {"id": 3338, "name": "Old Gloomlurker", "kills": 1, "best": 42.0,
                                             "median": 42},
                                            {"id": 3339, "name": "Someone Else", "kills": 0, "best": None,
                                             "median": None}]},
              {"zone_id": 3001, "name": "Onyxia", "best_average": None, "median_average": None, "kills": 0,
               "full_clears": 0, "bosses": [{"id": 1, "name": "Onyxia", "kills": 0, "best": None}]}]}


def layout(**changes):
    """The default layout with {section_id: {field: value}} changes."""
    result = card_layout.default()
    for entry in result:
        for key, value in changes.get(entry["id"], {}).items():
            if key in ("show", "divider"):
                entry[key] = value
            else:
                entry["options"][key] = value
    return result


class LayoutTests(DatabaseTestCase):
    def test_normalise_keeps_order_and_fills_in(self):
        result = card_layout.normalise([{"id": "gear"}, {"id": "nope"}, {"id": "facts", "show": False},
                                        {"id": "gear", "show": False}, "junk",
                                        {"id": "parses", "options": {"median": "yes", "per_boss": False}}])
        ids = [e["id"] for e in result]
        self.assertEqual(ids[:3], ["gear", "facts", "parses"])
        self.assertEqual(sorted(ids), sorted(s.id for s in card_layout.SECTIONS))  # each once, the rest appended
        self.assertTrue(result[0]["show"])  # the duplicate is ignored
        self.assertFalse(result[1]["show"])
        self.assertEqual(result[2]["options"], {"per_boss": False, "median": True, "link": True})  # wrong type: default

    def test_validate_refuses(self):
        for bad in (None, [], [{"id": "nope"}], [{"id": "facts", "show": "yes"}],
                    [{"id": "parses", "options": {"median": 1}}], [{"id": "gear", "options": {"title": "x" * 101}}]):
            with self.assertRaises(ValueError):
                card_layout.validate(bad)

    def test_save_and_current(self):
        self.assertEqual(card_layout.current(), card_layout.default())
        saved = card_layout.save(layout(note={"show": False}))
        self.assertEqual(card_layout.current(), saved)
        self.assertFalse(next(e for e in card_layout.current() if e["id"] == "note")["show"])
        card_layout.save(None)
        self.assertEqual(card_layout.current(), card_layout.default())


class CardFromLayoutTests(unittest.TestCase):
    def record(self, **extra):
        return {"applicant_id": 1, "character_name": "Eggmike Thewhite", "status": "pending", "class_name": "Priest",
                "role": "Healer", "spec": "Holy", "other_specs": ["Discipline"], "gear": summary(),
                "note": "Hello", "parses": PARSES, **extra}

    def build(self, record, lay):
        return application_card.build(record, prior_denials=[], callbacks={k: None for k in
                                                                            ("approve", "deny", "reset", "refresh")},
                                      layout=lay)

    def test_parses_block(self):
        text = application_card.parses_block({"parses": PARSES})
        self.assertIn("### WarcraftLogs · Healing", text)
        self.assertIn("**Hyjal Summit** · best 🟣 81 · median 🔵 64 · 2/3 bosses", text)
        self.assertIn("-# Bandalar 🟠 96 · Old Gloomlurker 🟢 42", text)
        self.assertNotIn("Someone Else", text)
        self.assertIn("**Onyxia** · no kills logged", text)
        self.assertIn("[Profile on WarcraftLogs](https://forever.warcraftlogs.com/x)", text)
        short = application_card.parses_block({"parses": PARSES}, {"per_boss": False, "median": False, "link": False})
        self.assertNotIn("Bandalar", short)
        self.assertNotIn("median", short)
        self.assertNotIn("Profile on", short)

    def test_parses_states(self):
        self.assertIsNone(application_card.parses_block({}))  # WarcraftLogs was off
        self.assertIn("No logs", application_card.parses_block({"parses": {"found": False, "zones": []}}))
        self.assertIn("Couldn't read WarcraftLogs: down",
                      application_card.parses_block({"parses": {"error": "down", "fetched_at": time.time()}}))
        legacy = application_card.parses_block({"tier_block": "**Tier**", "wcl_url": "https://x"})
        self.assertIn("**Tier**", legacy)
        self.assertIn("[WarcraftLogs profile](https://x)", legacy)

    def test_order_and_hiding(self):
        text = texts(self.build(self.record(), layout()))
        self.assertLess(text.index("WarcraftLogs"), text.index("### Gear"))
        self.assertLess(text.index("### Gear"), text.index("### Note"))
        moved = [e for e in layout() if e["id"] == "note"] + [e for e in layout() if e["id"] != "note"]
        text = texts(self.build(self.record(), moved))
        self.assertLess(text.index("### Note"), text.index("**Main spec**"))
        text = texts(self.build(self.record(), layout(parses={"show": False}, facts={"offspec": False},
                                                      gear={"title": "Equipment", "details": False})))
        self.assertNotIn("WarcraftLogs", text)
        self.assertNotIn("**Offspec**", text)
        self.assertIn("### Equipment", text)
        self.assertNotIn("✨", text)

    def test_lookup_leaves_out_application_sections(self):
        view = application_card.lookup_view(summary(), parses=PARSES, role="Healer", layout=layout())
        text = texts(view)
        self.assertIn("WarcraftLogs · Healing", text)
        self.assertNotIn("### Note", text)
        self.assertNotIn("Decide with the buttons", text)


class CardLayoutApiTests(DatabaseTestCase, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.levels = {"moderator"}

        async def fake_levels(_bot, _user_id, fresh=False):
            return set(self.levels)

        record = {"applicant_id": 1, "character_name": "Eggmike Thewhite", "character_slug": "eggmike-thewhite",
                  "status": "pending", "class_name": "Priest", "role": "Healer", "spec": "Holy", "gear": summary(),
                  "note": "Hello", "parses": PARSES}
        self.records = {1300000000000000000: record}
        store = SimpleNamespace(items=lambda: list(self.records.items()), get=lambda k: self.records.get(int(k)))
        bot = SimpleNamespace(guilds=[], latency=0.05, is_ready=lambda: True, is_closed=lambda: False, user=None,
                              store=store, get_cog=lambda name: None)
        self._patches = [mock.patch.object(auth, "levels_for", fake_levels),
                         mock.patch.multiple(config, GAME_VERSION="forever")]
        for p in self._patches:
            p.start()
        self.client = TestClient(TestServer(server.create_app(bot)))
        await self.client.start_server()
        token = auth.create_session({"id": "111", "username": "mike_eg"})
        self.client.session.cookie_jar.update_cookies({auth.SESSION_COOKIE: token})

    async def asyncTearDown(self):
        await self.client.close()
        for p in self._patches:
            p.stop()

    async def test_get_save_preview(self):
        resp = await self.client.get("/api/applications/card-layout")
        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertEqual(body["layout"], card_layout.default())
        self.assertEqual(body["applications"], [{"id": "1300000000000000000", "character": "Eggmike Thewhite",
                                                 "status": "pending"}])
        changed = layout(parses={"show": False})
        resp = await self.client.post("/api/applications/card-layout/preview",
                                      json={"layout": changed, "application_id": "1300000000000000000"},
                                      headers=H)
        self.assertEqual(resp.status, 200)
        preview = await resp.json()
        self.assertIn("## Eggmike Thewhite", preview["header"])
        self.assertNotIn("parses", [b["id"] for b in preview["blocks"]])
        self.assertEqual(preview["buttons"], ["Approve", "Deny", "Refresh", "Open on dashboard"])
        self.assertEqual(card_layout.current(), card_layout.default())  # a preview saves nothing

        resp = await self.client.put("/api/applications/card-layout", json={"layout": changed}, headers=H)
        self.assertEqual(resp.status, 200)
        self.assertEqual(card_layout.current(), card_layout.normalise(changed))
        self.assertEqual([e["action"] for e in audit.search()[0]], ["applications.card_layout"])

        resp = await self.client.put("/api/applications/card-layout", json={"layout": [{"id": "nope"}]}, headers=H)
        self.assertEqual(resp.status, 400)
        resp = await self.client.put("/api/applications/card-layout", json={"reset": True}, headers=H)
        self.assertEqual(card_layout.current(), card_layout.default())

    async def test_reviewers_cannot(self):
        self.levels = {"reviewer"}
        resp = await self.client.get("/api/applications/card-layout")
        self.assertEqual(resp.status, 403)
        resp = await self.client.put("/api/applications/card-layout", json={"reset": True}, headers=H)
        self.assertEqual(resp.status, 403)


if __name__ == "__main__":
    unittest.main()
