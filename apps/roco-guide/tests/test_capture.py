"""使用虚拟时钟和假相机验证输入流，不访问桌面。"""

import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, patch

import cv2
import numpy as np

from visual_agent.application.replay.manifest import parse_recording
from visual_agent.capabilities.perception.models import BoundingBox
from roco_guide.capture import Capture, screen_frames, simulated_frames


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "grid").write_text(".")
        image = np.zeros((10, 20, 3), np.uint8)
        image[2:6, 3:7] = 200
        (self.root / "frame.png").write_bytes(cv2.imencode(".png", image)[1].tobytes())
        self.now = 0.0
        self.enterContext(patch("roco_guide.capture.monotonic", side_effect=lambda: self.now))
        self.enterContext(patch("roco_guide.capture.sleep", side_effect=self.advance))
        self.clock = self.enterContext(patch("roco_guide.capture.datetime"))
        self.clock.now.side_effect = lambda zone: datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=self.now)

    def advance(self, seconds):
        self.now += seconds

    def recording(self, *times):
        frames = [dict(image="frame.png", calibration_id="a", captured_ms=t, evaluated_ms=t+1)
                  for t in times]
        return dict(map="grid", calibration_id="a", source_size=[20, 10], region=[3, 2, 4, 4],
                    frames=frames, max_frame_age_ms=50)

    def test_schedule_uses_absolute_deadlines_and_discards_backlog(self):
        data = self.recording(500, 600, 700, 800, 900)
        stream = simulated_frames(parse_recording(data, self.root, templates=False))
        first = next(stream).view
        self.assertTrue(np.all(first.pixels == 200))
        self.assertEqual(first.info.region, BoundingBox(3, 2, 4, 4))
        self.advance(0.04)
        second = next(stream).view
        self.assertAlmostEqual(self.now, 0.1)
        self.assertEqual(second.info.captured_at - first.info.captured_at, timedelta(milliseconds=100))
        self.advance(0.27)
        self.assertEqual(next(stream).reason, "stale_frame")
        self.assertEqual(next(stream).reason, "stale_frame")
        self.assertIsNotNone(next(stream).view)
        self.assertAlmostEqual(self.now, 0.4)

    def test_interactive_pause_shifts_all_remaining_deadlines(self):
        def wait_until(deadline):
            self.advance(deadline - self.now)
            if self.now == 0.1:
                self.advance(5)
                return 5
            return 0

        recording = parse_recording(self.recording(0, 100, 200), self.root, templates=False)
        stream = simulated_frames(recording, wait_until=wait_until)
        self.assertEqual([item.reason for item in stream], [None, None, None])
        self.assertAlmostEqual(self.now, 5.2)

    def test_clock_drift_does_not_generate_future_frames_or_hide_delay(self):
        data = self.recording(0, 100, 200)
        stream = simulated_frames(parse_recording(data, self.root, templates=False))
        start = next(stream).view.info.captured_at
        self.clock.now.side_effect = lambda zone: start + timedelta(seconds=self.now * 0.99)
        self.assertEqual(next(stream).view.info.captured_at, self.clock.now(UTC))
        self.advance(0.12)
        self.assertEqual(next(stream).view.info.captured_at, self.clock.now(UTC) - timedelta(milliseconds=20))

    def test_invalid_samples_do_not_reset_timeline_or_reuse_pixels(self):
        data = self.recording(900, 0, 100, 150, 200, 210, 250, 250)
        frames = data["frames"]
        frames[0]["evaluated_ms"] = 1
        frames[2]["image"] = "missing.png"
        frames[3]["calibration_id"] = "other"
        frames[4]["evaluated_ms"] = 300
        frames[5]["image"] = "grid"
        stream = simulated_frames(parse_recording(data, self.root, templates=False))
        self.assertEqual([item.reason for item in stream],
                         ["future_frame", None, "image_unavailable", "calibration_mismatch",
                          "stale_frame", "image_unavailable", None, "out_of_order"])

    def test_unreadable_first_image_cannot_shift_schedule(self):
        data = self.recording(900, 0, 100)
        data["frames"][0]["image"] = "missing.png"
        items = list(simulated_frames(parse_recording(data, self.root, templates=False)))
        self.assertEqual([item.reason for item in items], ["image_unavailable", None, None])
        self.assertAlmostEqual(self.now, 0.1)

    def test_shared_camera_and_resize_cleanup(self):
        device = MagicMock()
        camera = device.__enter__.return_value
        camera.width, camera.height = 20, 10
        args = BoundingBox(3, 2, 4, 4), (20, 10), "a"

        def resize(**kwargs):
            camera.width = 30
            return np.zeros((4, 4, 3), np.uint8)

        with patch.dict("sys.modules", dxcam=Mock(create=Mock(return_value=device))):
            device.is_capturing = True
            with self.assertRaisesRegex(RuntimeError, "后台采集"), screen_frames(*args):
                self.fail()
            device.__exit__.assert_not_called()
            device.is_capturing = False
            camera.grab.side_effect = resize
            with self.assertRaisesRegex(ValueError, "尺寸改变"), screen_frames(*args) as stream:
                with self.assertRaisesRegex(RuntimeError, "已打开"), screen_frames(*args):
                    self.fail()
                next(stream)
            device.__exit__.assert_called_once()
            with screen_frames(*args):
                pass

    def test_screen_uses_roi_only_and_closes_on_early_exit(self):
        module = MagicMock()
        module.create.return_value.is_capturing = False
        camera = module.create.return_value.__enter__.return_value
        camera.width, camera.height = 20, 10
        pixels = np.zeros((4, 4, 3), np.uint8)
        camera.grab.side_effect = [pixels, None, pixels[:2]]
        with patch.dict("sys.modules", dxcam=module):
            with screen_frames(BoundingBox(3, 2, 4, 4), (20, 10), "a") as stream:
                first = next(stream)
                camera.grab.assert_called_once_with(region=(3, 2, 7, 6), new_frame_only=True)
                pixels[:] = 1
                self.assertFalse(first.view.pixels.any())
                self.assertEqual(first.view.info.calibration_id, "a")
                session = Mock()
                first.submit(session)
                session.update.assert_called_once_with(first.view)
                next(stream).submit(session)
                session.pause.assert_called_once_with("no_new_frame")
                self.assertEqual(next(stream).reason, "view_mismatch")
                self.assertAlmostEqual(self.now, 0.2)
            module.create.return_value.__exit__.assert_called_once()
            with self.assertRaises(StopIteration):
                next(stream)

    def test_invalid_inputs_do_not_open_device(self):
        with self.assertRaises(ValueError):
            Capture()
        with patch.dict("sys.modules", dxcam=MagicMock()) as modules:
            with self.assertRaises(ValueError), screen_frames(BoundingBox(0, 0, 4, 4), (2, 2), "a"):
                self.fail()
            modules["dxcam"].create.assert_not_called()
