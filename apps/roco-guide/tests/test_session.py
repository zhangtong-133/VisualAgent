import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np

from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox, FrameInfo
from roco_guide.follow import RouteFollower
from roco_guide.minimap.global_search import GlobalFix
from roco_guide.routes import load_route
from roco_guide.session import NavigationSession
from roco_guide.tiles import TileRegion


class SessionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "progress.db"
        route = root / "route.json"
        route.write_text(json.dumps(dict(name="route", nodes=[dict(x=50, y=50, layer="G")])))
        self.route = load_route(route)
        region = TileRegion("G", 8, 0, 0, 1, 1)
        self.index = Mock(side=100, scale=1, calibration_id="test", maps={region: Mock()})
        self.index.search_validated.return_value = GlobalFix(
            region=region, world=(50, 50), pixel=(100, 100), rotation_deg=0)
        self.enterContext(patch("roco_guide.minimap.tracker.marker_error", return_value=None))
        self.enterContext(patch("roco_guide.minimap.tracker.EdgeMap")).return_value.locate.return_value.point = None
        self.time = datetime(2026, 1, 1, tzinfo=UTC)

    def view(self, ms, x=0, calibration="test"):
        source = Frame.from_image(np.zeros((100, 120, 3), np.uint8), calibration_id=calibration,
                                  captured_at=self.time + timedelta(milliseconds=ms))
        return source.crop(BoundingBox(x, 0, 100, 100))

    def feed(self, session, ms, **kwargs):
        frame = self.view(ms, **kwargs)
        return session.update(frame, evaluated_at=frame.info.captured_at)

    def test_pause_requires_new_fixes_and_preserves_time_watermark(self):
        session = NavigationSession(self.index, follower=RouteFollower(self.route))
        with self.assertRaises(RuntimeError):
            session.pause()
        with session:
            self.assertEqual(self.feed(session, 0).reason, "confirming")
            self.assertEqual(self.feed(session, 50).progress.status, "confirming")
            self.assertEqual(session.pause("no_image").progress.status, "paused")
            self.assertEqual(self.feed(session, 50).reason, "out_of_order")
            self.assertIsNone(self.feed(session, 100).fix)
            self.assertEqual(self.feed(session, 150).progress.visited, 0)
            self.assertEqual(self.feed(session, 200).progress.status, "complete")
        with self.assertRaises(RuntimeError):
            self.feed(session, 250)
        with self.assertRaises(RuntimeError), session:
            self.fail()

    def test_rejected_frames_do_not_poison_time_or_change_view(self):
        with NavigationSession(self.index) as session:
            self.assertEqual(session.update(self.view(1), evaluated_at=self.time).reason, "future_frame")
            self.assertEqual(session.update(self.view(-201), evaluated_at=self.time).reason, "stale_frame")
            self.index.search_validated.assert_not_called()
            self.assertEqual(session.update(self.view(-200), evaluated_at=self.time).reason, "confirming")
            self.assertEqual(self.feed(session, 900, x=1).reason, "view_mismatch")
            self.assertEqual(self.feed(session, 900, calibration="other").reason, "calibration_mismatch")
            self.assertEqual(self.feed(session, 0).reason, "confirming")
            update = self.feed(session, 50)
            self.assertIsNotNone(update.fix)
            self.assertIsNone(update.progress)

    def test_match_exception_cancels_arrival_candidate(self):
        with NavigationSession(self.index, follower=RouteFollower(self.route)) as session:
            self.feed(session, 0)
            self.assertEqual(self.feed(session, 50).progress.status, "confirming")
            with patch.object(self.index, "search_validated", side_effect=RuntimeError("定位失败")):
                with self.assertRaisesRegex(RuntimeError, "定位失败"):
                    self.feed(session, 100)
            self.assertEqual(self.feed(session, 150).reason, "confirming")
            self.assertEqual(self.feed(session, 200).progress.visited, 0)

    def test_evaluation_time_cannot_regress_or_be_advanced_by_rejected_frame(self):
        with NavigationSession(self.index) as session:
            session.update(self.view(0), evaluated_at=self.time + timedelta(milliseconds=100))
            self.assertEqual(self.feed(session, 50).reason, "out_of_order")
            rejected = session.update(self.view(0), evaluated_at=self.time + timedelta(milliseconds=200))
            self.assertEqual(rejected.reason, "out_of_order")
            self.assertEqual(self.feed(session, 100).reason, "confirming")

    def test_expired_during_match_never_advances(self):
        with NavigationSession(self.index, follower=RouteFollower(self.route)) as session:
            self.feed(session, 0)
            self.feed(session, 50)
            with patch("roco_guide.session.datetime") as clock, patch.object(
                    FrameInfo, "is_fresh", side_effect=[True, False]):
                clock.now.return_value = self.time + timedelta(milliseconds=100)
                update = session.update(self.view(100))
            self.assertEqual(update.reason, "stale_frame")
            self.assertIsNone(update.fix)
            self.assertEqual(update.progress.visited, 0)
            self.assertEqual(self.feed(session, 150).reason, "confirming")

    def test_interrupted_save_closes_session(self):
        follower = RouteFollower(self.route)
        with NavigationSession(self.index, follower=follower, progress_path=self.path) as session:
            self.feed(session, 0)
            self.feed(session, 50)
            with patch.object(session, "_save", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.feed(session, 100)
            self.assertEqual(follower.visited, 0)
            with self.assertRaises(RuntimeError):
                session.pause()

    def test_conflicting_session_is_closed_without_uncommitted_visit(self):
        def create(follower):
            return NavigationSession(self.index, follower=follower, progress_path=self.path)

        stale = RouteFollower(self.route)
        with create(RouteFollower(self.route)) as first, create(stale) as second:
            for ms in (0, 50, 100):
                self.feed(first, ms)
            with self.assertRaisesRegex(ValueError, "其他回放"):
                for ms in (0, 50, 100):
                    self.feed(second, ms)
            self.assertEqual(stale.visited, 0)
            with self.assertRaises(RuntimeError):
                second.pause()
        with create(stale) as resumed:
            self.assertEqual(resumed.pause().progress.status, "complete")
