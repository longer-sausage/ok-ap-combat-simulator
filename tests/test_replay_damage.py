"""Independent numerical checks for the offline single-target model."""

import unittest
from collections import Counter
from dataclasses import replace

from ok_ap_combat_simulator import ScenarioSpec, SimWorld, build_scenarios
from ok_ap_combat_simulator.damage import Panel, Target
from ok_ap_combat_simulator.game_data import KINDS, skills
from ok_ap_combat_simulator.resources import Resources


def resource(*team, **kwargs):
    spec = ScenarioSpec("test", "", team, duration=40, **kwargs)
    return Resources(spec, Counter(spec.initial_marks))


class DamageTest(unittest.TestCase):
    def test_local_tables(self):
        for n in KINDS:
            r = resource(n)
            self.assertTrue(r.ready(n, "e"))
            self.assertEqual(r.charges(n), 2 if n in ("Morwyn", "Luruka") else 1)
            self.assertEqual(skills(n)["r"]["cost"], 100)
            for skill in skills(n).values():
                self.assertEqual(set(skill["levels"]), set(map(str, range(1, 13))))
        self.assertEqual(skills("Shalle")["r"]["levels"]["10"][0], 2926)
        self.assertEqual(skills("Shalle")["e"]["cd"], 16)

    def test_refresh_expiry(self):
        r = resource("Shalle")
        d = r.damage
        d.buff("test", "bonus", 0.25, 5)
        r.advance(3)
        d.buff("test", "bonus", 0.25, 5)
        d.hit("Shalle", "r", "光", 100)
        r.advance(8)
        d.hit("Shalle", "r", "光", 100)
        self.assertEqual([h["amount"] for h in d.hits], [125, 100])
        self.assertEqual(d.report()["coverage"]["test"]["seconds"], 8)

    def test_break_only_and_overload(self):
        r = resource("Abby", target={"overload_pct": 100}, initial_marks={"water": 2})
        d = r.damage
        r.cast("Abby", "r")
        self.assertEqual(len(d.reactions), 1)
        self.assertEqual(d.reactions[0]["marks"], 2)
        self.assertNotIn("阿比·易伤", d.hits[0]["buffs"])
        r.advance(1)
        d.boss(True)
        d.hit("Abby", "r", "水", 100)
        self.assertAlmostEqual(d.hits[-1]["amount"], 149)
        d.hit("Abby", "r", "水", 100, kind="overload")
        self.assertAlmostEqual(d.hits[-1]["amount"], 129)
        r.advance(5)
        d.boss(False)
        d.boss(True)
        self.assertFalse(d.active("趁胜追击"))
        self.assertEqual(d.report()["coverage"]["趁胜追击"]["seconds"], 4)

    def test_break_trigger(self):
        for delay, active in [(11.99, True), (12, False)]:
            r = resource("Cathbelle")
            r.cast("Cathbelle", "r")
            r.advance(delay)
            r.damage.boss(True)
            self.assertEqual(r.damage.active("姬瑟贝露·破防攻击"), active)

    def test_stats_and_filters(self):
        r = resource(
            "Abby", "Shalle", panels={"Abby": {"atk": 200, "crit": 0.9}}, target={"defense_ratio": 1, "resistance": 0.2}
        )
        d = r.damage
        d.buff("crit", "crit", 0.5, 20)
        d.buff("光", "bonus", 0.5, 20, elements="光")
        d.buff("本人", "atk", 1, 20, "Shalle")
        d.hit("Abby", "r", "水", 100)
        self.assertAlmostEqual(d.hits[-1]["amount"], 120)
        self.assertEqual(d.hits[-1]["buffs"], {"crit": 1})

    def test_switch_cd_and_spam(self):
        r = resource("Abby", "Ruby", initial_marks={"lightning": 3})
        for t in [0, 1, 16]:
            r.advance(t)
            r.switch("Abby", "Ruby")
            r.normal("Ruby")
            r.normal("Ruby")
            r.switch("Ruby", "Abby")
        self.assertEqual(r.marks["lightning"], 1)
        self.assertEqual(r.damage.dropped["Ruby"], 3)
        self.assertEqual(sum(h["action"] == "entry" and h["char"] == "Ruby" for h in r.damage.hits), 2)

    def test_spear_consumption(self):
        r = resource("Shalle", initial_marks={"water": 2})
        r.cast("Shalle", "e")
        r.advance(1)
        r.hold("Shalle", 0.85)
        self.assertAlmostEqual(r.damage.hits[-1]["amount"], 665 * 6.7 * 1.2)
        self.assertEqual(r.damage.report()["coverage"]["勇毅"]["seconds"], 1)
        r.hold("Shalle", 0.85)
        self.assertNotEqual(r.damage.hits[-1]["action"], "投枪")

    def test_summon_off_field_and_end(self):
        r = resource("Maple", "Abby")
        r.advance(36)
        r.cast("Maple", "r")
        r.switch("Maple", "Abby")
        r.advance(45)
        self.assertEqual([h["t"] for h in r.damage.hits if h["action"] == "法阵"], [37, 38, 39])

    def test_unknown_q(self):
        r = resource("Shalle")
        r.cast("Shalle", "q")
        self.assertEqual(r.damage.hits, [])
        self.assertEqual(r.damage.missing["Shalle.q"], 1)
        r = resource("Shalle", panels={"Shalle": {"q_pct": 125}})
        r.cast("Shalle", "q")
        self.assertEqual(r.damage.hits[0]["amount"], 125)

    def test_failure_and_totals(self):
        spec = build_scenarios()[-1]
        result = SimWorld(spec).run()
        d = result["damage"]
        self.assertTrue(any(e["kind"] == "skill_fail" for e in result["trace"]))
        self.assertAlmostEqual(sum(d["by_char"].values()), d["total"])
        self.assertTrue(all(0 <= h["t"] < spec.duration for h in d["hits"]))
        self.assertEqual(d, SimWorld(spec).run()["damage"])

    def test_every_team_at_low_level(self):
        for spec in build_scenarios():
            profiles = {n: {"level": 1} for n in spec.team}
            d = SimWorld(replace(spec, panels=profiles)).run()["damage"]
            self.assertGreater(d["total"], 0)
            for row in d["coverage"].values():
                self.assertTrue(0 <= row["seconds"] <= spec.duration)

    def test_third_stage_does_not_duplicate_normal_multiplier(self):
        r = resource("MinamotoChiyo")
        r.fire = 6
        for i in range(8):
            r.advance(i * 0.22)
            r.normal("MinamotoChiyo")
        self.assertEqual(r.stats["ghost"], 6)
        self.assertEqual(r.fire, 0)
        self.assertAlmostEqual(r.damage.report()["by_action"]["普攻"], 1123)

    def test_cathbelle_heavy_follows_cast(self):
        for key, cost in (("e", 1), ("r", 2)):
            r = resource("Cathbelle", initial_marks={"dark": 4})
            r.cast("Cathbelle", key)
            r.advance(1)
            r.hold("Cathbelle", 0.85)
            self.assertEqual(r.spent["dark"], cost)

    def test_invalid_profile(self):
        with self.assertRaises(ValueError):
            Panel(level=15)
        with self.assertRaises(ValueError):
            Target(resistance=99)
