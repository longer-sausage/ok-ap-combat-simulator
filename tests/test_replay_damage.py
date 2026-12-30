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

    def test_target_element_multipliers_follow_hit_not_character(self):
        d = resource("Morwyn", target={"element_multipliers": {"风": 1.2, "雷": 0.5, "光": 0}}).damage
        for element in ("风", "雷", "水", "光"):
            d.hit("Morwyn", "normal", element, 100)
        d.hit("Morwyn", "normal", "风", 100, kind="true")
        d.hit("Morwyn", "normal", "雷", 100, kind="overload")
        self.assertEqual([h["amount"] for h in d.hits], [120, 50, 100, 0, 100, 60])
        self.assertNotIn("element", d.hits[2]["factors"])
        self.assertNotIn("element", d.hits[4]["factors"])
        self.assertEqual(d.hits[1]["factors"]["element"], 0.5)
        self.assertEqual(resource("Morwyn").damage.target.element_multipliers, {})

    def test_invalid_element_multipliers(self):
        for value in (None, [], {"未知": 1}, {"冰": -1}, {"火": float("nan")}, {"光": True}, {"暗": "1.15"}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Target(element_multipliers=value)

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

    def test_frame_limited_normals_do_not_advance_combo_on_dropped_inputs(self):
        from ok_ap_combat_simulator.game_data import skill_frame

        name = "Abby"
        first, second, *_ = skill_frame(name, "normal")["step_secs"]
        r = resource(name, "Starborn", panels={name: {"interval": 0.05, "frame_limited_normals": True}})
        r.normal(name)
        r.advance(first - 0.01)
        r.normal(name)
        self.assertEqual((r.combo, len(r.damage.hits), r.damage.dropped[name]), (1, 1, 1))
        r.advance(first)
        r.normal(name)
        self.assertEqual(r.combo, 2)
        self.assertAlmostEqual(r.next_normal, first + second)
        r.switch(name, "Starborn")
        r.normal("Starborn")
        self.assertEqual(r.combo, 1)
        self.assertAlmostEqual(r.next_normal, r.now + 0.2)

    def test_frame_limit_keeps_slower_panel_and_requires_boolean(self):
        r = resource("Abby", panels={"Abby": {"interval": 2, "frame_limited_normals": True}})
        r.normal("Abby")
        self.assertEqual(r.next_normal, 2)
        with self.assertRaises(ValueError):
            Panel(frame_limited_normals="yes")

    def test_stagger_multiplier_follows_owner_and_only_counts_accepted_attacks(self):
        r = resource("Abby", "Starborn", dynamic_boss_break=True, panels={"Abby": {"stagger_multiplier": 1.5}})
        r.normal("Abby")
        r.normal("Abby")
        r.hold("Abby", 1.4)
        for key in "qer":
            r.cast("Abby", key)
        self.assertEqual(r.stagger, (2.5 + 8 + 8 + 14 + 22) * 1.5)
        before = r.stagger
        r.normal("Starborn")  # 同一时刻仍处于普攻间隔中。
        self.assertEqual(r.stagger, before)
        r.cast("Starborn", "e")
        self.assertEqual(r.stagger, before + 14)
        self.assertEqual(r.damage.report()["panels"]["Abby"]["stagger_multiplier"], 1.5)
        self.assertNotIn("stagger_multiplier", r.damage.report()["panels"]["Starborn"])

    def test_dynamic_stagger_switch_uses_both_skill_owners(self):
        r = resource(
            "Starborn",
            "Abby",
            dynamic_boss_break=True,
            panels={"Starborn": {"stagger_multiplier": 0}, "Abby": {"stagger_multiplier": 2}},
        )
        self.assertEqual(r.switch("Starborn", "Abby"), {"exit": True, "entry": True})
        self.assertEqual(r.stagger, 20)
        r.switch("Abby", "Starborn")
        self.assertEqual(r.stagger, 20)

    def test_stagger_multiplier_respects_break_and_validation(self):
        for bad in (True, -1, float("inf"), float("nan"), "1.2", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Panel(stagger_multiplier=bad)
        for options in ({}, {"dynamic_boss_break": True, "initial_boss_broken": True}):
            r = resource("Abby", panels={"Abby": {"stagger_multiplier": 2}}, **options)
            r.normal("Abby")
            self.assertEqual(r.stagger, 0)

    def test_optional_inputs_only_appear_in_reports_when_enabled(self):
        report = resource(
            "Abby",
            "Starborn",
            panels={"Abby": {"frame_limited_normals": True}},
            target={"element_multipliers": {"冰": 0.8}},
        ).damage.report()
        self.assertTrue(report["panels"]["Abby"]["frame_limited_normals"])
        self.assertNotIn("frame_limited_normals", report["panels"]["Starborn"])
        self.assertEqual(report["target"]["element_multipliers"], {"冰": 0.8})
        self.assertNotIn("element_multipliers", resource("Starborn").damage.report()["target"])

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
