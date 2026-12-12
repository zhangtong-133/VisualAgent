"""用已知位置的合成画面检验识别，测试进程不接触真实桌面。"""

import argparse
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from visual_agent.application.cli import main
from visual_agent.application.vision import observe_files

if not find_spec("cv2") or not find_spec("numpy"):
    raise unittest.SkipTest("需安装 vision 可选依赖才能运行视觉测试")

import cv2
import numpy as np

from visual_agent.capabilities.perception.demo import demo_images
from visual_agent.capabilities.perception.matching import _fit_box, observe
from visual_agent.capabilities.perception.models import BoundingBox
from visual_agent.capabilities.perception.sources import capture_screen, read_frame, read_image


class MatchingTests(unittest.TestCase):
    def setUp(self):
        self.frame, self.target = demo_images()

    def test_partly_covered_target_and_threshold_boundary(self):
        result = observe(self.frame, self.target)
        self.assertEqual(result.frame_size, (640, 360))
        self.assertEqual(result.box, BoundingBox(320, 120, 160, 120))
        self.assertTrue(0.9 < result.score < 1)
        self.assertTrue(observe(self.frame, self.target, threshold=result.score).found)
        miss = observe(self.frame, self.target, threshold=1)
        self.assertEqual((miss.found, miss.box, miss.reason), (False, None, "below_threshold"))

    def test_no_match_or_target_larger_than_scene(self):
        blank = np.zeros_like(self.frame)
        self.assertFalse(observe(blank, self.target).found)
        self.assertEqual(observe(self.target, self.frame).reason, "template_too_large")

    def test_flat_window_has_no_correlation_even_at_zero_threshold(self):
        result = observe(np.zeros_like(self.frame), self.target, threshold=0)
        self.assertFalse(result.found)
        self.assertIsNone(result.score)
        self.assertEqual(result.reason, "insufficient_contrast")

    def test_template_ties_are_rejected_only_when_requested(self):
        pair = np.hstack((self.target, self.target))
        self.assertTrue(observe(pair, self.target).found)
        tied = observe(pair, self.target, reject_template_ties=True)
        self.assertEqual((tied.reason, tied.box), ("ambiguous_match", None))
        single = observe(self.target, self.target, reject_template_ties=True)
        self.assertTrue(single.found)

    def test_unique_match_rejects_an_independent_candidate_above_threshold(self):
        partial = self.frame[120:240, 320:480]
        pair = np.hstack((partial, self.target))
        self.assertTrue(observe(pair, self.target, reject_template_ties=True).found)
        result = observe(pair, self.target, require_unique_template=True)
        self.assertEqual((result.reason, result.box), ("ambiguous_match", None))
        strict = observe(pair, self.target, require_unique_template=True, threshold=1)
        self.assertEqual(strict.box, BoundingBox(160, 0, 160, 120))
        self.assertTrue(observe(self.frame, self.target, require_unique_template=True).found)

    def test_faint_mark_is_located_on_a_bright_background(self):
        # 亮底上只有 4×4 的区域相差两个灰度级，直接计算相关系数可能丢失差值。
        target = np.full((128, 128, 3), 245, np.uint8)
        target[62:66, 62:66] = 243
        frame = np.full((256, 256, 3), 245, np.uint8)
        frame[128:, 128:] = target
        result = observe(frame, target)
        self.assertEqual(result.box, BoundingBox(128, 128, 128, 128))
        self.assertEqual(result.score, 1.0)

    def test_exact_copy_passes_maximum_threshold_and_serializes(self):
        target = np.random.default_rng(23).integers(0, 256, (64, 64, 3), dtype=np.uint8)
        result = observe(target.copy(), target, threshold=np.float32(1))
        self.assertTrue(result.found)
        self.assertEqual(json.loads(json.dumps(result.to_dict()))["threshold"], 1.0)

    def test_invalid_pixels_and_options_are_rejected(self):
        for target in (self.target[:, :, 0], self.target[:0], self.target.astype(float),
                       np.full_like(self.target, (45, 100, 200))):
            with self.assertRaises(ValueError):
                observe(self.frame, target)
        for value in (-0.1, 1.1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                observe(self.frame, self.target, threshold=value)
        with self.assertRaises(ValueError):
            observe(self.frame, self.target, method="unknown")

    def test_orb_locates_rotated_scaled_target(self):
        frame, target = demo_images(rotated=True)
        self.assertFalse(observe(frame, target).found)
        result = observe(frame, target, method="orb")
        self.assertTrue(result.found, result)
        self.assertGreaterEqual(result.inliers, 8)
        self.assertEqual(result.score, result.inliers / result.matches)
        # 特征定位允许几像素误差，不绑定某一版 OpenCV 的具体角点数量。
        box = result.box
        self.assertAlmostEqual(box.x + box.width / 2, 400, delta=4)
        self.assertAlmostEqual(box.y + box.height / 2, 180, delta=4)
        self.assertAlmostEqual(box.width, 220, delta=8)
        self.assertAlmostEqual(box.height, 193, delta=8)

    def test_low_threshold_cannot_replace_feature_evidence(self):
        for frame in (np.zeros_like(self.frame), self.frame[:1, :1]):
            result = observe(frame, self.target, method="orb", threshold=0)
            self.assertFalse(result.found)
            self.assertEqual(result.reason, "insufficient_features")
        noise = np.random.default_rng(4).integers(0, 256, self.frame.shape, dtype=np.uint8)
        self.assertFalse(observe(noise, self.target, method="orb", threshold=0).found)

    def test_orb_rejects_scene_points_within_a_single_error_radius(self):
        source = np.float32([
            (20, 20), (80, 20), (140, 20), (140, 60),
            (140, 100), (80, 100), (20, 100), (20, 60),
        ])
        # 即使全部点对支持同一个变换，也不能把几乎重合的画面点当成可靠证据。
        collapsed = _fit_box(source, source * 0.02 + 40, (120, 160), (360, 640))
        self.assertIsNone(collapsed.box)
        self.assertEqual(collapsed.reason, "insufficient_coverage")
        scaled = _fit_box(source, source * 0.5 + 40, (120, 160), (360, 640))
        self.assertEqual(scaled.box, BoundingBox(40, 40, 80, 60))


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.driver = MagicMock()
        self.enterContext(patch.dict(sys.modules, {"dxcam": self.driver}))
        self.enterContext(patch("visual_agent.capabilities.perception.sources.sleep"))
        self.camera = self.driver.create.return_value
        self.grab = self.camera.__enter__.return_value.grab

    def test_retries_empty_frame_then_releases_camera(self):
        frame, _ = demo_images()
        self.grab.side_effect = [None, frame]
        result = capture_screen()
        np.testing.assert_array_equal(result, frame)
        self.assertFalse(np.shares_memory(result, frame))
        self.driver.create.assert_called_once_with(output_color="BGR")
        self.assertEqual(self.grab.call_count, 2)
        self.camera.__exit__.assert_called_once()

    def test_screen_snapshot_is_fixed_before_capture_buffer_is_released(self):
        frame, _ = demo_images()
        expected = frame.copy()
        self.grab.return_value = frame
        self.camera.__exit__.side_effect = lambda *_: frame.fill(0)
        snapshot = read_frame(screen=True)
        np.testing.assert_array_equal(snapshot.pixels, expected)
        self.assertFalse(frame.any())

    def test_no_frame_and_driver_errors_are_not_misses(self):
        self.grab.return_value = None
        with self.assertRaisesRegex(RuntimeError, "未返回画面"):
            capture_screen()
        self.grab.side_effect = OSError("拒绝访问")
        with self.assertRaisesRegex(RuntimeError, "拒绝访问"):
            capture_screen()
        self.assertEqual(self.camera.__exit__.call_count, 2)


class VisionCommandTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.db = directory / "unused.db"
        self.image = directory / "测试 画面.png"
        self.template = directory / "识别卡.png"
        self.frame, target = demo_images()
        self.image.write_bytes(cv2.imencode(".png", self.frame)[1].tobytes())
        self.template.write_bytes(cv2.imencode(".png", target)[1].tobytes())
        driver = MagicMock()
        self.enterContext(patch.dict(sys.modules, {"dxcam": driver}))
        self.capture = driver.create.return_value.__enter__.return_value.grab
        self.capture.return_value = self.frame

    def query(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--db", str(self.db), "vision", *args]), 0)
        self.assertFalse(self.db.exists())
        return json.loads(output.getvalue())

    def test_demo_and_file_input_do_not_capture_screen(self):
        demo = self.query("demo", "--rotated", "--method", "orb")
        self.assertTrue(demo["found"])
        result = self.query("match", "--template", str(self.template), "--image", str(self.image))
        self.assertEqual(result["target"], self.template.name)
        self.assertEqual(result["box"], {"x": 320, "y": 120, "width": 160, "height": 120})
        self.assertEqual(result["frame_size"], [640, 360])
        self.assertEqual(result["frame"]["source"], "file")
        self.assertEqual(demo["frame"]["source"], "synthetic")
        self.capture.assert_not_called()

    def test_screen_crop_reports_local_and_original_pixel_coordinates(self):
        result = self.query(
            "match", "--template", str(self.template), "--screen", "--region", "300", "100", "200", "180",
        )
        self.assertEqual(result["frame"]["source"], "screen")
        self.assertEqual(result["frame"]["source_size"], [640, 360])
        self.assertEqual(result["frame_size"], [200, 180])
        self.assertEqual(result["box"], {"x": 20, "y": 20, "width": 160, "height": 120})
        self.assertEqual(result["source_box"], {"x": 320, "y": 120, "width": 160, "height": 120})
        self.assertNotIn("pixels", result["frame"])
        self.assertNotIn("_data", result["frame"])
        self.capture.assert_called_once_with(new_frame_only=False)

    def test_python_caller_can_still_supply_region_separately(self):
        args = argparse.Namespace(screen=True, method="template", threshold=None)
        result, = observe_files(args, self.template, region=(300, 100, 200, 180))
        self.assertEqual(result.box, BoundingBox(20, 20, 160, 120))
        self.assertEqual(result.frame.region, BoundingBox(300, 100, 200, 180))
        self.capture.assert_called_once_with(new_frame_only=False)

    def test_screen_miss_is_a_successful_observation(self):
        result = self.query("match", "--template", str(self.template), "--screen", "--threshold", "1")
        self.assertFalse(result["found"])
        self.assertIsNone(result["box"])
        self.assertIsNone(result["source_box"])
        self.assertTrue(result["frame"]["frame_id"])
        self.capture.assert_called_once_with(new_frame_only=False)

    def test_validate_arguments_and_template_before_capture(self):
        args = ["vision", "match", "--template", str(self.template)]
        for extra in ([], ["--screen", "--image", str(self.image)], ["--screen", "--threshold", "nan"]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                main([*args, *extra])
            self.assertEqual(error.exception.code, 2)
        self.template.write_bytes(b"invalid")
        with redirect_stderr(StringIO()):
            self.assertEqual(main([*args, "--screen"]), 2)
        self.capture.assert_not_called()
        self.image.write_bytes(b"")
        with self.assertRaises(ValueError):
            read_image(self.image)

    def test_flat_template_rejected_before_screen_capture(self):
        self.template.write_bytes(cv2.imencode(".png", np.zeros_like(self.frame))[1].tobytes())
        with redirect_stderr(StringIO()):
            self.assertEqual(main(["vision", "match", "--template", str(self.template), "--screen"]), 2)
        self.capture.assert_not_called()
        with self.assertRaises(ValueError):
            observe(self.frame[:1, :1], np.zeros_like(self.frame))
