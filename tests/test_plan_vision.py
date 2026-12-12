"""在合成画面中走通识别、定位与规划，屏幕输入使用替身。"""

import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from visual_agent.application.cli import main

if not find_spec("cv2") or not find_spec("numpy"):
    raise unittest.SkipTest("需安装 vision 可选依赖才能运行视觉规划测试")

import cv2
import numpy as np

from visual_agent.capabilities.localization import GridMap, WorldModel, localize
from visual_agent.capabilities.perception.demo import demo_images, navigation_images
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.matching import observe
from visual_agent.capabilities.perception.models import BoundingBox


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
        driver = MagicMock()
        self.enterContext(patch.dict(sys.modules, {"dxcam": driver}))
        self.capture = driver.create.return_value.__enter__.return_value.grab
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
        self.capture.assert_called_once_with(new_frame_only=False)

    def test_snapshot_survives_source_reuse_and_crop_shares_read_only_pixels(self):
        original = Frame.from_image(self.frame)
        first = original.crop(BoundingBox(10, 5, 160, 100))
        second = first.crop(BoundingBox(6, 3, 80, 40))
        expected = self.frame[8:48, 16:96].copy()
        self.frame.fill(0)
        np.testing.assert_array_equal(second.pixels, expected)
        self.assertTrue(np.shares_memory(original.pixels, second.pixels))
        self.assertEqual(second.info.region, BoundingBox(16, 8, 80, 40))
        with self.assertRaises(ValueError):
            second.pixels.setflags(write=True)

    def test_independent_captures_cannot_form_a_route_even_for_identical_pixels(self):
        first, second = Frame.from_image(self.frame), Frame.from_image(self.frame)
        marker = self.frame[8:32, 8:32]
        target = self.frame[8:32, -32:-8]
        start = observe(first, marker)
        grid = GridMap((".....",) * 3)
        self.assertEqual(localize(grid, start, observe(first, target)).goal, (4, 0))
        with self.assertRaisesRegex(ValueError, "同一帧"):
            localize(grid, start, observe(second, target))
        with self.assertRaisesRegex(ValueError, "同一帧"):
            localize(grid, observe(self.frame, marker), observe(self.frame, target))

    def test_frame_identity_cannot_be_transplanted_to_other_pixels(self):
        first = Frame.from_image(self.frame)
        second = Frame.from_image(np.zeros_like(self.frame))
        with self.assertRaises((TypeError, ValueError)):
            replace(second, info=first.info)
        with self.assertRaises((TypeError, ValueError)):
            replace(first, _data=second.pixels.tobytes())

    def test_world_snapshot_rejects_raw_pixels(self):
        with self.assertRaises(ValueError):
            WorldModel(GridMap(("..",)), (0, 0), (1, 0), frame=Frame.from_image(self.frame))

    def test_max_age_rejects_expired_frame_without_returning_a_path(self):
        old = Frame.from_image(self.frame, captured_at=datetime(2000, 1, 1, tzinfo=UTC))
        args = ["plan", *self.args, "--screen", "--max-frame-age-ms"]
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            for value in ("-1", str(10**30)):
                self.assertEqual(main([*args, value]), 2)
            self.capture.assert_not_called()
            with patch("visual_agent.capabilities.perception.sources.read_frame", return_value=old):
                self.assertEqual(main([*args, "500"]), 1)
        self.assertIn("过期", stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")

    def test_missing_goal_does_not_produce_a_route(self):
        self.frame[:40, -40:] = 240
        result = self.query(*self.args, "--screen")
        self.assertEqual(result["reason"], "goal_not_found")
        self.assertEqual((result["goal"], result["cost"], result["path"]), (None, None, []))

    def test_two_templates_matching_one_marker_do_not_mean_arrival(self):
        # 终点模板与起点图案只有轻微色差或裁剪差异，画面中只有起点。
        similar = self.frame[8:32, 8:32].copy()
        similar[12, 12] += 1
        self.frame[:40, -40:] = 240
        for template in (similar, similar[1:-1, 1:-1]):
            with self.subTest(shape=template.shape):
                self.goal.write_bytes(cv2.imencode(".png", template)[1].tobytes())
                result = self.query(*self.args, "--screen")
                self.assertEqual(result["reason"], "ambiguous_markers")
                self.assertEqual((result["found"], result["cost"], result["path"]), (False, None, []))

    def test_duplicate_markers_in_map_do_not_select_an_arbitrary_start(self):
        self.frame[:40, 120:160] = self.frame[:40, :40]
        result = self.query(*self.args, "--screen")
        self.assertEqual(result["reason"], "ambiguous_markers")
        self.assertIsNone(result["start"])
        self.assertEqual(result["goal"], [4, 0])
        self.assertFalse(result["found"])

    def test_partial_orb_marker_uses_original_center_or_reports_missing(self):
        grid = GridMap(("." * 10,) * 6)
        _, target = demo_images()
        # 每列 40 像素。模板中心原本在 x=80，左侧截去 60 像素后中心在第 0 列。
        for clipped, expected in ((60, (0, 2)), (90, None)):
            frame = np.full((240, 400, 3), 230, np.uint8)
            frame[40:160, :160 - clipped] = target[:, clipped:]
            view = Frame.from_image(frame)
            start = observe(view, target, method="orb")
            self.assertTrue(start.found)
            goal = observe(view, self.frame[8:32, -32:-8])
            self.assertEqual(localize(grid, start, goal).start, expected)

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
