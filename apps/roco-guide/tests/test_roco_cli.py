"""验证命令行入口、样本导出、标注隔离与失败时的输出。"""

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roco_guide.cli import main


class CliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "离线 地图"
        for name in ("sqlite3.connect", "visual_agent.capabilities.perception.sources._grab_screen",
                     "visual_agent.adapters.grid.GridEnvironment.move"):
            self.enterContext(patch(name, side_effect=AssertionError(name)))

    def run_command(self, *args, code=0):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(main(list(map(str, args))), code, errors.getvalue())
        if code:
            self.assertEqual(output.getvalue(), "")
            self.assertTrue(errors.getvalue())
            return errors.getvalue()
        return json.loads(output.getvalue())

    def replay(self, *, code=0):
        return self.run_command(
            "replay", "--manifest", self.root / "replay.json", "--reference", self.root / "reference.png",
            "--goal", 5, 1, "--bounds", 270, 180, 420, 180, code=code,
        )

    def test_exported_demo_can_be_replayed_and_located_without_modifying_files(self):
        demo = self.run_command("demo", "--export", self.root)
        original = {p.name: p.read_bytes() for p in self.root.iterdir()}
        replay = self.replay()
        self.assertEqual([row["verdict"] for row in replay["frames"]],
                         ["correct", "correct", "withheld", "withheld", "withheld", "correct", "correct"])
        self.assertEqual(replay["frames"], demo["frames"])
        self.assertTrue(replay["frames"][-1]["arrived"])
        self.assertEqual(replay["frames"][3]["reason"], "ambiguous_player")
        self.assertEqual(replay["summary"]["wrong_hint_rate"], 0)
        self.assertEqual(replay["summary"]["latency_ms"]["hint"]["samples"], 4)
        location = self.run_command("locate", "--reference", self.root / "reference.png",
                                    "--image", self.root / "1.png")
        self.assertEqual(location, replay["frames"][1]["position"])
        self.run_command("demo", "--export", self.root, code=1)
        self.assertEqual(original, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_rejected_frame_cannot_reuse_coordinates_or_leak_a_label(self):
        self.run_command("demo", "--export", self.root)
        path = self.root / "replay.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        first, second = data["frames"][:2]
        data["frames"] = [
            {**first, "expected": {"start": [0, 0], "goal": [2, 0]}},
            {**second, "evaluated_ms": 500},
            {**second, "calibration_id": "unknown"},
            {**second, "image": "missing.png"},
            second,
        ]
        path.write_text(json.dumps(data), encoding="utf-8")
        first, stale, switched, missing, resumed = self.replay()["frames"]
        self.assertEqual((first["start"], first["goal"], first["verdict"]), ([1, 1], [5, 1], "wrong"))
        for frame, reason in ((stale, "stale_frame"), (switched, "calibration_mismatch"),
                              (missing, "image_unavailable")):
            self.assertEqual(frame["reason"], reason)
            self.assertIsNone(frame["position"])
            self.assertIsNone(frame["next_screen"])
            self.assertIsNone(frame["next_cell"])
        self.assertEqual(resumed["next_cell"], [2, 2])

    def test_malformed_manifest_and_reference_are_reported(self):
        self.run_command("demo", "--export", self.root)
        path = self.root / "replay.json"
        path.write_text("{}", encoding="utf-8")
        self.assertIn("缺少字段", self.replay(code=2))
        self.run_command("locate", "--reference", path, "--image", self.root / "1.png", code=2)
