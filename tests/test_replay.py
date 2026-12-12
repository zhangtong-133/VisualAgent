"""清单和评分仅依赖标准库，基础安装也能验证样本与统计口径。"""

import json
import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from visual_agent.application.replay.manifest import load_recording
from visual_agent.application.replay.report import Hint, Report
from visual_agent.capabilities.localization import GridMap, WorldModel


class ManifestTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "回放.json"
        (root / "地图.txt").write_text("..#\n...", encoding="utf-8-sig")
        self.frame = {
            "image": "画面.png", "calibration_id": "A", "captured_ms": 15, "evaluated_ms": 66,
            "expected": {"start": [0, 0], "goal": [1, 1]},
        }
        self.data = {
            "map": "地图.txt", "start_template": "self.png", "goal_template": "goal.png",
            "calibration_id": "A", "source_size": [100, 80], "region": [20, 0, 80, 80],
            "max_frame_age_ms": 50, "frames": [self.frame],
        }

    def load(self, **changes):
        self.path.write_text(json.dumps({**self.data, **changes}, ensure_ascii=False), encoding="utf-8-sig")
        return load_recording(self.path)

    def test_relative_paths_clock_and_three_kinds_of_labels(self):
        unlabelled = self.frame.copy()
        del unlabelled["expected"]
        recording = self.load(frames=[self.frame, {**self.frame, "expected": None}, unlabelled])
        (sample, positive), (_, negative), (_, unknown) = recording.frames
        self.assertEqual(sample.image, self.path.parent / "画面.png")
        self.assertEqual(recording.start_template, self.path.parent / "self.png")
        self.assertEqual(sample.evaluated_at - sample.captured_at, timedelta(milliseconds=51))
        self.assertEqual((positive.start, positive.goal), ((0, 0), (1, 1)))
        self.assertIsNone(negative.start)
        self.assertIsNone(unknown)
        self.assertFalse(hasattr(sample, "expected"))

    def test_invalid_settings_are_rejected_before_decoding(self):
        for changes in (
            {"region": [20, 0, 81, 80]}, {"region": [0, 0, 2, 2]}, {"source_size": [True, 80]},
            {"max_frame_age_ms": -1}, {"max_frame_age_ms": 10**24}, {"calibration_id": " "},
            {"frames": []}, {"frames": "image.png"}, {"screen": True}, {"start_template": None},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.load(**changes)

    def test_bad_sample_is_identified_by_index(self):
        for changes in (
            {"captured_ms": True}, {"captured_ms": -1}, {"evaluated_ms": 10**16},
            {"expected": {"start": [0, 0], "goal": [2, 0]}}, {"expected": {"start": [0, 0]}},
            {"expected": {"start": [0, 0], "goal": [True, 1]}}, {"image": ""}, {"expectd": None},
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, r"frames\[1\]"):
                self.load(frames=[self.frame, {**self.frame, **changes}])

    def test_invalid_and_duplicate_json_keys_are_not_silently_accepted(self):
        valid = json.dumps(self.data)
        for raw in ("{", "null", valid.replace('"image":', '"image":"other.png","image":')):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.path.write_text(raw, encoding="utf-8")
                load_recording(self.path)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.grid = GridMap(("..", ".."))
        self.expected = WorldModel(self.grid, (0, 0), (1, 1))
        self.hint = Hint((0, 0), (1, 1), (1, 0))
        self.report = Report()

    def test_accuracy_uses_separate_denominators_and_accepts_either_shortest_step(self):
        hold = Hint(reason="ambiguous_markers")
        negative = WorldModel(self.grid, None, None)
        for hint, label in (
            (self.hint, self.expected), (Hint((0, 0), (1, 1), (0, 1)), self.expected),
            (hold, self.expected), (hold, negative), (self.hint, negative), (self.hint, None),
            (Hint((1, 0), (1, 1), (1, 1)), self.expected),
        ):
            self.report.record(hint, label, {"total": 100})
        result = self.report.result()
        self.assertEqual([f["verdict"] for f in result["frames"]],
                         ["correct", "correct", "missed", "withheld", "wrong", None, "wrong"])
        summary = result["summary"]
        self.assertEqual((summary["labelled"], summary["eligible"], summary["labelled_hints"]), (6, 4, 4))
        self.assertEqual((summary["coverage"], summary["wrong_hint_rate"]), (0.5, 0.5))
        self.assertEqual(summary["position_error_cells"]["start"], {"samples": 3, "mean": 1 / 3})
        self.assertEqual(summary["position_error_cells"]["goal"], {"samples": 3, "mean": 0})

    def test_arrival_is_a_hint_and_unreachable_pairs_should_be_withheld(self):
        at_goal = WorldModel(self.grid, (0, 0), (0, 0))
        unreachable = WorldModel(GridMap((".#", "#.")), (0, 0), (1, 1))
        self.report.record(Hint((0, 0), (0, 0), arrived=True), at_goal, {"total": 1})
        self.report.record(Hint((0, 0), (0, 0), arrived=True), self.expected, {"total": 1})
        self.report.record(Hint(reason="unreachable"), unreachable, {"total": 1})
        self.report.record(Hint((0, 0), (1, 1), (1, 1)), self.expected, {"total": 1})
        self.assertEqual([row["verdict"] for row in self.report.frames],
                         ["correct", "wrong", "withheld", "wrong"])

    def test_empty_denominators_are_null(self):
        self.report.record(Hint(reason="stale_frame"), None, {"total": 1})
        result = self.report.result()["summary"]
        self.assertIsNone(result["coverage"])
        self.assertIsNone(result["wrong_hint_rate"])
        self.assertIsNone(result["position_error_cells"]["start"]["mean"])
        self.assertEqual(result["latency_ms"]["hint"], {"samples": 0, "p50": None, "p95": None})

    def test_nearest_rank_by_stage_does_not_count_skipped_work_as_zero(self):
        self.report.record(Hint(reason="future_frame"), None, {"total": 1})
        for n in range(20, 0, -1):
            self.report.record(self.hint, None, {"total": n * 1_000_000, "match": n * 100_000})
        times = self.report.result()["summary"]["latency_ms"]
        self.assertEqual(times["hint"], {"samples": 20, "p50": 10, "p95": 19})
        self.assertEqual(times["match"], {"samples": 20, "p50": 1, "p95": 1.9})
        self.assertEqual(times["total"]["samples"], 21)
