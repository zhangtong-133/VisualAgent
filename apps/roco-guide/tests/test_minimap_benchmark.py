"""用清单复测三种算法。像素真值、栅格标注和场景名称必须与决策隔离。"""

import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roco_guide.cli import main
from roco_guide.minimap.benchmark import compare
from roco_guide.minimap.dataset import load_dataset
from roco_guide.minimap.demo import write_demo
from roco_guide.minimap.scoring import score_positions


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        for name in ("sqlite3.connect", "visual_agent.capabilities.perception.sources._grab_screen",
                     "visual_agent.adapters.grid.GridEnvironment.move"):
            self.enterContext(patch(name, side_effect=AssertionError(name)))

    def test_end_to_end_comparison_includes_reasons_recovery_and_real_guidance(self):
        output = StringIO()
        with redirect_stdout(output):
            status = main(["compare", "--demo", "--details", "--export", str(self.root / "对照")])
        self.assertEqual(status, 0)
        self.assertTrue((self.root / "对照" / "minimap.json").is_file())
        data = json.loads(output.getvalue())
        trials = {(t["start"], t["method"]): t for t in data["runs"]}
        self.assertEqual(len(trials), 6)
        unsupported = trials["unknown", "edge"]
        self.assertEqual(unsupported["status"], "needs_seed")
        self.assertNotIn("summary", unsupported)

        for trial in trials.values():
            if trial["status"] != "ok":
                continue
            rows = trial["frames"]
            totals = trial["summary"]
            loc = totals["localization"]
            self.assertEqual(len(rows), data["frame_count"])
            self.assertEqual(totals["latency_ms"]["total"]["samples"], len(rows))
            self.assertEqual(totals["wrong"], 0)
            self.assertEqual(loc["false_positives"], 0)
            self.assertEqual(loc["wrong"], 0)
            self.assertGreater(loc["correct"], 0)
            self.assertEqual(loc["eligible"], totals["eligible"])
            self.assertEqual(loc["negative"], 6)
            for row in rows:
                if row["scene"] in ("flat", "covered", "layer", "stale", "two_players", "duplicate"):
                    self.assertEqual(row["position_verdict"], "withheld")
                    self.assertIsNone(row["position"])
                    self.assertIsNone(row["next_cell"])
        hybrid = trials["unknown", "hybrid"]
        self.assertEqual(set(hybrid["summary"]["fixes_by_detector"]), {"orb", "edge"})
        self.assertGreater(hybrid["summary"]["localization"]["recovery_ms"]["samples"], 0)
        jump = [f for f in hybrid["frames"] if f["scene"] == "teleport"]
        self.assertEqual(jump[0]["reason"], "confirming")
        self.assertEqual(jump[1]["position_verdict"], "correct")
        self.assertTrue(hybrid["frames"][-1]["arrived"])
        local = trials["known", "edge"]["summary"]["localization"]
        self.assertGreater(local["recovery_ms"]["unrecovered"], 0)

    def test_labels_never_change_position_or_start_a_local_search(self):
        path = write_demo(self.root)
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["minimap"]["seed"]
        data["frames"] = data["frames"][:3]
        path.write_text(json.dumps(data), encoding="utf-8")
        before = compare(path, details=True)
        for frame in data["frames"]:
            frame.update(position=None, expected=None, scene="other")
        path.write_text(json.dumps(data), encoding="utf-8")
        after = compare(path, details=True)
        self.assertEqual(len(before["runs"]), 3)
        for a, b in zip(before["runs"], after["runs"], strict=True):
            if a["status"] == "needs_seed":
                self.assertEqual(a, b)
                continue
            self.assertEqual(b["summary"]["localization"]["false_positives"], 3)
            self.assertEqual(b["summary"]["wrong_hint_rate"], 1)
            for left, right in zip(a["frames"], b["frames"], strict=True):
                for field in ("position", "next_cell", "reason", "detector", "rotation_deg"):
                    self.assertEqual(left[field], right[field])

    def test_unlabelled_frames_do_not_count_as_correct_and_errors_use_the_right_denominator(self):
        path = write_demo(self.root)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["frames"] = data["frames"][:8]
        for frame in data["frames"]:
            frame["position"] = [100, 100]
        data["frames"][1]["position"] = None
        del data["frames"][-1]["position"]
        path.write_text(json.dumps(data), encoding="utf-8")
        dataset = load_dataset(path)
        points = [(103, 104), (5, 5), None, (112, 100), (100, 100), None, None, (0, 0)]
        report = {"frames": [{"position": p} for p in points], "summary": {}}
        score_positions(report, dataset)
        loc = report["summary"]["localization"]
        self.assertEqual((loc["correct"], loc["eligible"], loc["false_positives"]), (2, 6, 1))
        self.assertEqual(loc["coverage"], 2 / 6)
        self.assertEqual(loc["wrong_rate"], 2 / 4)
        self.assertEqual(loc["error_px"]["samples"], 3)
        self.assertEqual(loc["error_px"]["p95"], 12)
        self.assertEqual(loc["recovery_ms"]["p50"], 200)
        self.assertEqual(loc["recovery_ms"]["unrecovered"], 1)
        self.assertIsNone(report["frames"][-1]["position_verdict"])

    def test_bad_calibration_and_labels_fail_before_matching(self):
        path = write_demo(self.root)
        raw = path.read_text(encoding="utf-8")
        for section, key, value in (
            ("minimap", "scale", 0), ("minimap", "scale", float("nan")),
            ("minimap", "tolerance_px", True), ("minimap", "seed", [960, 540]),
            ("minimap", "goal", [8, 0]), ("minimap", "region", []),
            ("frame", "position", [-1, 20]), ("frame", "position", [True, 5]),
            ("frame", "scene", 1), ("root", "region", [0, 0, 200, 160]),
        ):
            with self.subTest(section=section, key=key, value=value):
                data = json.loads(raw)
                target = {"minimap": data["minimap"], "frame": data["frames"][0], "root": data}
                target[section][key] = value
                path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_dataset(path)
