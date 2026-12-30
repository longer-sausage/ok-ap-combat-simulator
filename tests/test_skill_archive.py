"""Small, synthetic AzurConfig vectors. No downloads or existing exports are required."""

import struct
import unittest
from types import SimpleNamespace

from ok_ap_combat_simulator.combat_frames import extract_frames
from ok_ap_combat_simulator.skill_archive import Event, SkillArchive, Timeline


def sample_archive(*, fps=60, missing_track=False):
    strings = {
        1: "ConfigSkillControlConfig",
        2: "ConfigBehaviorlineTrackControlData",
        3: "ConfigEventBridgeBehaviorData",
        4: "Assets/ResourcesAssets/Config/Battle/SkillList/skill_control_12312.asset",
        5: "技能打断",
    }
    base = 96
    buf = bytearray(640)

    def words(offset, *values):
        struct.pack_into(f"<{len(values)}I", buf, offset, *values)

    words(0, 6)
    words(24, base + 40)
    # Dictionary of three object references and three typed addresses.
    words(40, 3, 1, 0, 3)
    words(56, 1, 0, 4, 2, 0, 0, 3, 0, 0)
    words(92, 3, base + 140, 1, base + 300, 2, base + 550, 3)
    words(148, base + 160)
    words(160, base + 180, 12312, fps)
    words(180, 1, base + 200)
    words(200, base + 220, 0, base + 250)
    words(220, 1, base + 230)
    words(230, 0, 90)
    words(250, 2, 0, 0, 0, 99 if missing_track else 2, 0, 0)
    words(312, base + 330)
    words(330, 1, base + 350)
    words(366, 5)
    words(382, base + 430)
    words(394, 34, 88)
    words(430, 1, 3, 0, 0)
    return SkillArchive(bytes(buf), len(buf) + base, strings.__getitem__)


class SkillArchiveTests(unittest.TestCase):
    def test_resolves_nonzero_file_origin_track_and_clip(self):
        archive = sample_archive()
        self.assertIsNone(archive.timeline(999))
        self.assertEqual(
            archive.timeline(12312),
            Timeline((90,), (Event("EventBridgeBehaviorData", "技能打断", 34, 88),)),
        )

    def test_rejects_bad_pointer_unknown_format_and_missing_reference(self):
        with self.assertRaisesRegex(ValueError, "越界"):
            SkillArchive(struct.pack("<I", 6), 4, str)
        with self.assertRaisesRegex(ValueError, "v6"):
            SkillArchive(b"\0" * 32, 32, str)
        with self.assertRaisesRegex(ValueError, "引用"):
            sample_archive(missing_track=True).timeline(12312)
        with self.assertRaisesRegex(ValueError, "帧率"):
            sample_archive(fps=30).timeline(12312)


class CombatFramesTests(unittest.TestCase):
    def setUp(self):
        self.roster = {
            "example": {
                k: {"id": 10101400 + i} for k, i in (("normal", 1), ("e", 12), ("r", 13), ("entry", 21), ("exit", 22))
            }
        }
        self.events = (
            Event("EventBridgeBehaviorData", "前摇打断", 0, 60),
            Event("EventBridgeBehaviorData", "技能打断", 39, 180),
            Event("InjectToTargetKeyFrameBehaviorData", "攻击框", 22, 24),
            Event("CreateBulletBehaviorData", "子弹", 22, 24),
            Event("CreateBulletBehaviorData", "子弹", 8, 9),
            Event("TimelineBehaviorV2Data", "镜头", 0, 26),
            Event("InjectToOwnElementBehaviorData", "加攻", 12, 13),
            Event("FxBehaviorData", "淡出", 39, 50),
        )
        self.tracks = {skill["id"]: Timeline((180,), self.events) for skill in self.roster["example"].values()}
        self.archive = SimpleNamespace(timeline=self.tracks.get)

    def test_dynamic_track_selection_per_version(self):
        attacks, switches = extract_frames(self.archive, self.roster, 40000000)
        self.assertEqual(attacks["example"]["normal"]["step_secs"], [0.65])
        self.assertEqual(attacks["example"]["e"]["hit_frames"], [8, 22])
        self.assertEqual(attacks["example"]["r"]["cutscene_f"], 26)
        self.assertEqual(switches["example"]["entry"]["early_interrupt_end_f"], 60)
        self.assertEqual(switches["example"]["exit"]["effect_at"], 0.2)
        self.assertEqual(switches["example"]["exit"]["fade_f"], [39, 50])
        old, _ = extract_frames(self.archive, self.roster, 36013498)
        self.assertEqual(old["example"]["e"]["hit_frames"], [28, 32])

    def test_missing_skill_stops_update(self):
        del self.tracks[10101413]
        with self.assertRaisesRegex(ValueError, "10101413"):
            extract_frames(self.archive, self.roster, 40000000)
