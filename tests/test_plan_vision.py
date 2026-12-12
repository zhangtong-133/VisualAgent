"""在合成画面中走通识别、定位与规划，屏幕输入使用替身。"""

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from visual_agent.application.cli import main

if not find_spec("cv2") or not find_spec("numpy"):
    raise unittest.SkipTest("需安装 vision 可选依赖才能运行视觉规划测试")

import cv2
import numpy as np

from visual_agent.capabilities.perception.demo import navigation_images


class VisualPlanningTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.db = root / "unused.db"
        grid = root / "地图.txt"
        rows = ("..#..", "..#..", ".....")
        grid.write_text("\n".join(rows), encoding="utf-8")
        self.frame, start, goal = navigation_images(rows)
        self.goal = root / "终点.png"
        self.goal.write_bytes(cv2.imencode(".png", goal)[1].tobytes())
        marker = root / "起点.png"
        marker.write_bytes(cv2.imencode(".png", start)[1].tobytes())
        self.args = ["vision", "--map", str(grid), "--start-template", str(marker),
                     "--goal-template", str(self.goal)]
        self.capture = self.enterContext(patch("visual_agent.capabilities.perception.sources.capture_screen"))
        self.capture.return_value = self.frame

    def query(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--db", str(self.db), "plan", *args]), 0)
        self.assertFalse(self.db.exists())
        return json.loads(output.getvalue())

    def test_image_region_excludes_duplicate_markers_and_preserves_coordinates(self):
        image = self.db.with_suffix(".png")
        # 左侧的相同标记会干扰全图搜索。只在右侧地图区域内识别，两端坐标应与演示一致。
        frame = np.hstack((self.frame, self.frame))
        image.write_bytes(cv2.imencode(".png", frame)[1].tobytes())
        result = self.query(*self.args, "--image", str(image), "--region", "200", "0", "200", "120")
        self.assertEqual(result, self.query("demo"))
        self.assertEqual((result["start"], result["goal"], result["cost"]), ([0, 0], [4, 0], 8))
        self.capture.assert_not_called()

    def test_screen_is_sampled_only_once_for_both_positions(self):
        result = self.query(*self.args, "--screen")
        self.assertEqual(result["cost"], 8)
        self.capture.assert_called_once_with()

    def test_missing_goal_does_not_produce_a_route(self):
        self.frame[:40, -40:] = 240
        result = self.query(*self.args, "--screen")
        self.assertEqual(result["reason"], "goal_not_found")
        self.assertEqual((result["goal"], result["cost"], result["path"]), (None, None, []))

    def test_invalid_region_or_goal_is_rejected_before_capture(self):
        args = ["plan", *self.args, "--screen"]
        with redirect_stderr(StringIO()):
            self.assertEqual(main([*args, "--region", "-1", "0", "200", "120"]), 2)
            self.goal.write_bytes(b"bad image")
            self.assertEqual(main(args), 2)
        self.capture.assert_not_called()

    def test_out_of_bounds_region_is_not_silently_clipped(self):
        with redirect_stderr(StringIO()):
            self.assertEqual(main(["plan", *self.args, "--screen", "--region", "1", "0", "200", "120"]), 2)
