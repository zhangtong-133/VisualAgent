"""验证压力测试比较规则，不依赖网络和真实地图资源。"""

import json
import runpy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

BENCHMARKS = Path(__file__).resolve().parents[1] / "benchmarks"
REGIONS = runpy.run_path(str(BENCHMARKS / "regions.py"))


class RegionBaselineTests(unittest.TestCase):
    def test_fixed_inputs_and_expected_scores(self):
        data = json.loads((BENCHMARKS / "baseline-v051.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data), 27)
        self.assertEqual(len({case["sha256"] for case in data.values()}), 27)
        for case in data.values():
            self.assertEqual(len(case["scores"]), 5)
            for sequence in case["scores"].values():
                self.assertEqual(len(sequence), 47)
                self.assertEqual(sequence.count("."), 6)
        self.assertEqual(sum(c["scores"]["known/hybrid"].count("+") for c in data.values()), 951)

    def test_improvements_cannot_hide_regressions(self):
        def check(*verdicts):
            frames = [{"position_verdict": value} for value in verdicts]
            trial = dict(start="known", method="hybrid", status="ok", frames=frames)
            return REGIONS["regressions"]({"runs": [trial]}, {"known/hybrid": "+-."})

        self.assertFalse(check("correct", "correct", "withheld"))
        self.assertTrue(check("missed", "correct", "withheld"))
        self.assertTrue(check("correct", "wrong", "withheld"))
        self.assertTrue(check("correct", "correct", "false_positive"))
        with self.assertRaises(ValueError):
            check("correct")

    def test_duplicate_trial_cannot_hide_failure(self):
        trial = dict(start="known", method="orb", status="ok", frames=[])
        with self.assertRaisesRegex(ValueError, "重复"):
            REGIONS["regressions"]({"runs": [trial, trial]}, {"known/orb": ""})

    def test_input_change_invalidates_fingerprint(self):
        with TemporaryDirectory() as name:
            directory = Path(name)
            path = directory / "minimap.json"
            path.write_bytes(b"old")
            previous = REGIONS["fingerprint"](directory)
            path.write_bytes(b"new")
            self.assertNotEqual(previous, REGIONS["fingerprint"](directory))
