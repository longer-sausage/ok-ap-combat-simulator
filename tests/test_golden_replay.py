"""黄金行为回归测试（Golden Behavior Trace Regression）。

将 gcsim 风格的确定性动作轨迹基线接入 unittest / pytest：
1. 校验 10 个覆盖全六队+通用兜底+抢占/冷却场景的动作轨迹与黄金基线逐拍 100% 一致；
2. 校验确定性（同一场景连续运行两次，轨迹和 SHA-256 摘要必须逐字节一致）；
3. 自检灵敏度（人为改动一条行为参数时，比对器必须能准确捕获行为偏移）。
"""

from __future__ import annotations

import os
import unittest
from dataclasses import replace
from unittest.mock import patch

import ok_ap_combat_simulator as sim
from ok_ap_combat_simulator import golden


class TestGoldenBehaviorReplay(unittest.TestCase):
    def test_golden_traces_match_exactly(self) -> None:
        with patch.dict(os.environ, {"AP_SCHEDULER": "unavailable.local_scheduler"}):
            mismatches = golden.verify_golden()
        self.assertEqual(mismatches, [], "\n\n".join(mismatches))

    def test_simulation_is_strictly_deterministic(self) -> None:
        spec = sim.build_scenarios()[0]
        run1 = sim.SimWorld(spec).run()
        run2 = sim.SimWorld(spec).run()
        self.assertEqual(run1["summary"]["digest"], run2["summary"]["digest"])
        self.assertEqual(run1["trace"], run2["trace"])

    def test_verifier_detects_behavior_drift(self) -> None:
        """自检灵敏度：若任意一个动作改变，verify_golden 必须立即报警并输出 diff。"""
        original = sim.build_scenarios()
        # 人为关闭第一个场景中 MinamotoChiyo 的 R，模拟一次意外的行为退化
        mutated_first = replace(original[0], r_disabled_chars=("MinamotoChiyo",))
        mutated = (mutated_first, *original[1:])
        with patch.object(golden, "build_scenarios", return_value=mutated):
            mismatches = golden.verify_golden()
        self.assertEqual(len(mismatches), 1)
        self.assertIn(original[0].name, mismatches[0])
        self.assertIn("[行为偏移]", mismatches[0])
