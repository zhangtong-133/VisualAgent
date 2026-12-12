"""回放走真实图片解码及匹配，禁止进入屏幕、任务或运动接口。"""

import json
import unittest
from contextlib import redirect_stdout
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from visual_agent.application.cli import main

if not find_spec("cv2") or not find_spec("numpy"):
    raise unittest.SkipTest("需安装 vision 可选依赖才能运行离线画面回放")

import cv2
import numpy as np

from visual_agent.application.replay.demo import write_demo
from visual_agent.application.replay.manifest import load_recording
from visual_agent.application.replay.report import Hint
from visual_agent.application.replay.runner import replay, replay_frames
from visual_agent.capabilities.perception.sources import read_image


class ReplayTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "离线样本"
        root.mkdir()
        self.path = write_demo(root)
        self.data = json.loads(self.path.read_text(encoding="utf-8"))
        self.first = self.data["frames"][0]
        self.db = root / "不应创建.db"
        for name in (
            "visual_agent.application.cli.build_runtime", "visual_agent.adapters.grid.GridEnvironment.move",
            "visual_agent.capabilities.perception.sources._grab_screen",
        ):
            self.enterContext(patch(name, side_effect=AssertionError(name)))

    def query(self, *options):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--db", str(self.db), "plan", "replay", *options]), 0)
        self.assertFalse(self.db.exists())
        return json.loads(output.getvalue())

    def run_frames(self, frames, *options):
        self.data["frames"] = frames
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        return self.query("--manifest", str(self.path), *options)

    def test_demo_stops_on_insufficient_evidence_and_resumes_from_current_frame(self):
        result = self.query("--demo")
        first, occluded, duplicate, stale, switched, resumed, arrived = result["frames"]
        self.assertEqual(first["next_cell"], [1, 0])
        withheld = (occluded, duplicate, stale, switched)
        self.assertEqual([f["reason"] for f in withheld],
                         ["start_not_found", "ambiguous_markers", "stale_frame", "calibration_mismatch"])
        self.assertTrue(all(f["next_cell"] is None and not f["arrived"] for f in withheld))
        self.assertEqual(resumed["next_cell"], [1, 1])
        self.assertTrue(arrived["arrived"])
        self.assertIsNone(arrived["next_cell"])
        summary = result["summary"]
        self.assertEqual((summary["coverage"], summary["wrong_hint_rate"]), (1, 0))
        self.assertEqual(summary["latency_ms"]["hint"]["samples"], 3)
        self.assertEqual(summary["latency_ms"]["match"]["samples"], 5)

    def test_external_advisor_receives_only_checked_frames_without_labels(self):
        del self.data["start_template"], self.data["goal_template"]
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "缺少字段"):
            load_recording(self.path)
        recording = load_recording(self.path, templates=False)
        with self.assertRaisesRegex(ValueError, "模板"):
            replay(recording)
        seen = []

        def advise(frame, times):
            self.assertFalse(hasattr(frame, "expected"))
            self.assertFalse(frame.pixels.flags.writeable)
            self.assertEqual(set(times), {"read"})
            seen.append(frame.info.frame_id)
            return Hint(reason="no_decision")

        rows = replay_frames(recording, advise)["frames"]
        self.assertEqual(len(set(seen)), 5)
        self.assertEqual([row["reason"] for row in rows[3:5]], ["stale_frame", "calibration_mismatch"])
        self.assertEqual([rows[0]["verdict"], rows[1]["verdict"]], ["missed", "withheld"])

    def test_invalid_samples_clear_state_before_the_next_checked_frame(self):
        events = []

        def advise(frame, times):
            events.append("frame")
            return Hint(reason="no_decision")

        result = replay_frames(load_recording(self.path), advise, on_invalid=lambda: events.append("reset"))
        self.assertEqual(events, ["frame"] * 3 + ["reset"] * 2 + ["frame"] * 2)
        self.assertEqual(result["frames"][3]["reason"], "stale_frame")

    def test_age_boundary_repetition_and_out_of_order_samples(self):
        times = [(0, 200), (0, 201), (200, 199), (1, 201), (3, 200), (3, 204), (5, 205)]
        frames = [{**self.first, "captured_ms": a, "evaluated_ms": b} for a, b in times]
        rows = self.run_frames(frames)["frames"]
        self.assertEqual([r["reason"] for r in rows],
                         [None, "out_of_order", "future_frame", None, "out_of_order", "stale_frame", None])
        self.assertEqual([r["verdict"] for r in rows],
                         ["correct", "missed", "missed", "correct", "missed", "missed", "correct"])

    def test_labels_never_change_guidance_and_templates_are_loaded_once(self):
        frames = [{**self.first, "captured_ms": i} for i in range(4)]
        frames[1]["expected"] = None
        frames[2]["expected"] = {"start": [1, 0], "goal": [4, 0]}
        del frames[3]["expected"]
        with patch("visual_agent.application.replay.runner.read_image", wraps=read_image) as read:
            result = self.run_frames(frames)
        self.assertEqual(read.call_count, 6)
        self.assertEqual([f["verdict"] for f in result["frames"]], ["correct", "wrong", "wrong", None])
        self.assertTrue(all(f["next_cell"] == [1, 0] for f in result["frames"]))
        self.assertEqual(result["summary"]["wrong_hint_rate"], 2 / 3)
        self.assertEqual(result["summary"]["coverage"], 0.5)

    def test_rejected_samples_cannot_poison_the_recording_clock(self):
        frames = [
            self.first,
            {**self.first, "captured_ms": 1, "evaluated_ms": 999999},
            {**self.first, "captured_ms": 2},
            {**self.first, "captured_ms": 900000, "evaluated_ms": 900020, "calibration_id": "other"},
            {**self.first, "captured_ms": 3},
        ]
        rows = self.run_frames(frames)["frames"]
        self.assertEqual([r["reason"] for r in rows], [None, "stale_frame", None, "calibration_mismatch", None])

    def test_one_damaged_pixel_cannot_make_a_second_marker_safe_to_follow(self):
        path = self.path.parent / "duplicate.png"
        frame = read_image(path)
        frame[24, 24] = 240
        path.write_bytes(cv2.imencode(".png", frame)[1].tobytes())
        result = self.run_frames([{**self.first, "image": path.name, "expected": None}])
        row, = result["frames"]
        self.assertEqual((row["reason"], row["next_cell"], row["verdict"]), ("ambiguous_markers", None, "withheld"))

    def test_corrupt_missing_and_resized_images_are_local_failures(self):
        (self.path.parent / "损坏.png").write_bytes(b"invalid")
        files = ["first.png", "损坏.png", "missing.png", "start.png", "first.png"]
        frames = [{**self.first, "captured_ms": i, "image": name} for i, name in enumerate(files)]
        rows = self.run_frames(frames)["frames"]
        self.assertEqual([r["reason"] for r in rows],
                         [None, "image_unavailable", "image_unavailable", "view_mismatch", None])
        self.assertTrue(all(row["next_cell"] is None for row in rows[1:4]))

    def test_crop_is_applied_before_matching_both_templates(self):
        path = self.path.parent / "双图.png"
        frame = read_image(self.path.parent / "first.png")
        path.write_bytes(cv2.imencode(".png", np.hstack((frame, frame)))[1].tobytes())
        width, height = self.data["source_size"]
        self.data["source_size"] = [width * 2, height]
        frames = [{**self.first, "image": path.name}]
        self.assertEqual(self.run_frames(frames)["frames"][0]["reason"], "ambiguous_markers")
        self.data["region"] = [width, 0, width, height]
        cropped = self.run_frames(frames)
        self.assertEqual(cropped["frames"][0]["next_cell"], [1, 0])
        self.assertEqual(cropped["summary"]["latency_ms"]["crop"]["samples"], 1)

    def test_unreachable_map_and_no_features_never_issue_a_hint(self):
        (self.path.parent / "map.txt").write_text("..#..\n..#..\n..#..", encoding="utf-8")
        result = self.run_frames([self.first])
        self.assertEqual(result["frames"][0]["reason"], "unreachable")
        self.assertIsNone(result["summary"]["wrong_hint_rate"])
        self.assertIsNone(result["summary"]["coverage"])
        result = self.run_frames([self.first], "--method", "orb")
        self.assertEqual(result["frames"][0]["reason"], "start_not_found")
        self.assertIsNone(result["frames"][0]["next_cell"])
