"""实时会话的线程测试，不依赖 Tk 显示设备或桌面权限。"""

import json
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock, patch

import cv2
import numpy as np

from visual_agent.application.replay.manifest import parse_recording
from visual_agent.capabilities.perception.models import BoundingBox
from roco_guide.capture import Capture
from roco_guide.follow import RouteFollower
from roco_guide.live import LiveRun, Screen, Snapshot
from roco_guide.progress import open_progress
from roco_guide.routes import load_route


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        path = self.root / "route.json"
        path.write_text(json.dumps(dict(name="loop", nodes=[dict(x=1, y=2, layer="G")])))
        self.follower = RouteFollower(load_route(path))
        (self.root / "grid").write_text(".")
        image = cv2.imencode(".png", np.zeros((100, 100, 3), np.uint8))[1]
        (self.root / "dark.png").write_bytes(image.tobytes())
        data = dict(map="grid", calibration_id="a", source_size=[100, 100], region=[0, 0, 100, 100],
                    max_frame_age_ms=500, frames=[
                        dict(image="dark.png", captured_ms=t, evaluated_ms=t, calibration_id="a")
                        for t in (0, 60000)])
        self.source = parse_recording(data, self.root, templates=False)
        self.screen = Screen(BoundingBox(0, 0, 100, 100), (100, 100), "a")
        self.path = self.root / "run.db"

    def start(self, source):
        worker = LiveRun(Mock(side=100, calibration_id="a"), source, self.follower, self.path)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(worker.request, "stopped")
        return worker

    def wait_for(self, worker, predicate):
        end = monotonic() + 2
        while not predicate(worker.latest) and monotonic() < end:
            sleep(0.005)
        self.assertTrue(predicate(worker.latest), worker.latest)

    def test_pause_stop_and_release_during_long_delay(self):
        with patch("roco_guide.live.screen_frames", side_effect=AssertionError):
            worker = self.start(self.source)
            self.wait_for(worker, lambda s: s.frame == 1)
            worker.request("paused")
            self.wait_for(worker, lambda s: s.state == "paused")
            worker.request("running")
            self.wait_for(worker, lambda s: s.state == "running")
            worker.request("paused")
            self.wait_for(worker, lambda s: s.state == "paused")
            worker.request("stopped")
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(worker.latest.state, "stopped")
            self.assertEqual(worker.latest.frame, 1)
            self.path.unlink()

    def test_completed_progress_does_not_open_camera_or_recount(self):
        with open_progress(self.path, self.follower) as save:
            self.follower.restore(1, True)
            save()
        with patch("roco_guide.live.screen_frames") as device:
            worker = self.start(self.screen)
            worker.join(2)
            device.assert_not_called()
        self.assertEqual(worker.latest.state, "finished")
        self.assertEqual(worker.latest.update.progress.status, "complete")
        self.assertIsNone(worker.latest.update.progress.reached_order)

    def test_stop_during_grab_discards_frame_and_releases_camera(self):
        grabbing, release, closed = Event(), Event(), Event()

        def items():
            grabbing.set()
            release.wait(2)
            yield Capture(reason="no_new_frame")

        @contextmanager
        def camera(*args):
            try:
                yield items()
            finally:
                closed.set()

        with patch("roco_guide.live.screen_frames", camera):
            worker = self.start(self.screen)
            self.assertTrue(grabbing.wait(2))
            worker.request("stopped")
            release.set()
            worker.join(2)
        self.assertTrue(closed.is_set())
        self.assertEqual((worker.latest.state, worker.latest.frame), ("stopped", 0))

    def test_stop_during_update_never_requests_another_screen_frame(self):
        entered, release = Event(), Event()
        calls = []

        def submit(session):
            entered.set()
            release.wait(2)
            return session.pause()

        def items():
            for i in range(2):
                calls.append(i)
                yield Mock(submit=submit)

        @contextmanager
        def camera(*args):
            yield items()

        with patch("roco_guide.live.screen_frames", camera):
            worker = self.start(self.screen)
            self.assertTrue(entered.wait(2))
            worker.request("stopped")
            release.set()
            worker.join(2)
        self.assertEqual(calls, [0])
        self.assertEqual(worker.latest.state, "stopped")

    def test_late_pause_cannot_restart_and_expired_snapshot_is_hidden_immediately(self):
        try:
            from roco_guide.window import NavigationWindow
        except ModuleNotFoundError as exc:
            if exc.name in {"tkinter", "_tkinter"}:
                self.skipTest("当前 Python 未安装 Tk")
            raise
        window = Mock(closing=False, stopping=False, pending=None, expired=False)
        window.last = Snapshot("running", 2)
        window.worker.is_alive.return_value = False
        window.worker.latest = Snapshot("finished", 3)
        NavigationWindow.toggle(window)
        window.worker.request.assert_called_once_with("paused")
        NavigationWindow.poll(window)
        self.assertIsNone(window.pending)
        window.worker.latest = Snapshot("running", 4, published=monotonic() - 1)
        NavigationWindow.poll(window)
        self.assertTrue(window.expired)

    def test_camera_failure_is_reported_and_can_restart(self):
        with patch("roco_guide.live.screen_frames", side_effect=RuntimeError("设备不可用")):
            worker = self.start(self.screen)
            worker.join(2)
            self.assertEqual((worker.latest.state, worker.latest.error), ("error", "设备不可用"))
        fresh = self.start(self.source)
        self.wait_for(fresh, lambda s: s.frame == 1)
        self.assertEqual(fresh.latest.update.reason, "player_not_found")
