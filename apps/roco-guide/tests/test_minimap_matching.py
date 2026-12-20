"""直接使用合成几何真值，覆盖块边界、旋转、歧义和跟踪状态切换。"""

import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import cv2
import numpy as np

from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox

from roco_guide.minimap.demo import REGION, SIDE, _atlas, _scene
from roco_guide.minimap.matching import EdgeMap, HybridOrbMap, Match, OrbMap
from roco_guide.minimap.tracking import Tracker


class MinimapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.atlas = _atlas(42)
        cls.reference = Frame.from_image(cls.atlas)

    def view(self, point=(210, 150), *, ms=0, scale=1, angle=0, kind="turn", image=None):
        pixels = _scene(self.atlas if image is None else image, point, angle, 45, kind,
                        np.random.default_rng(7), scale)
        at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(milliseconds=ms)
        return Frame.from_image(pixels, captured_at=at).crop(BoundingBox(*REGION))

    def test_rotation_and_calibrated_scale_project_into_whole_reference(self):
        point = (300, 280)
        for scale in (0.75, 1.0, 1.25):
            with self.subTest(scale=scale):
                view = self.view(point, scale=scale, angle=20)
                fix = OrbMap(self.reference, SIDE, scale).locate(view)
                self.assertIsNone(fix.reason)
                self.assertAlmostEqual(fix.rotation_deg, 20, delta=2)
                np.testing.assert_allclose(fix.point, point, atol=2)
                local = EdgeMap(self.reference, SIDE, scale).locate(view, (295, 270), fix.rotation_deg)
                np.testing.assert_allclose(local.point, point, atol=2)

    def test_overlapping_tiles_agree_but_distant_copies_are_not_unique(self):
        orb = OrbMap(self.reference, SIDE, 1)
        self.assertGreater(len(orb.tiles), 1)
        np.testing.assert_allclose(orb.locate(self.view()).point, (210, 150), atol=2)
        duplicate = orb.locate(self.view((150, 390)))
        self.assertEqual(duplicate.reason, "ambiguous_landmarks")
        self.assertIsNone(duplicate.point)

    def test_constant_and_repeating_edges_do_not_prove_a_unique_location(self):
        local = EdgeMap(self.reference, SIDE, 1)
        self.assertEqual(local.locate(self.view(kind="flat"), (210, 150)).reason, "weak_edges")
        empty = EdgeMap(Frame.from_image(np.zeros_like(self.atlas)), SIDE, 1)
        self.assertIsNone(empty.locate(self.view(), (210, 150)).point)
        pattern = np.random.default_rng(500).integers(40, 175, size=(36, 32, 3), dtype=np.uint8)
        repeated = np.tile(pattern, (15, 30, 1))
        view = self.view((300, 210), image=repeated)
        result = EdgeMap(Frame.from_image(repeated), SIDE, 1).locate(view, (300, 210))
        self.assertEqual(result.reason, "ambiguous_edges")
        self.assertIsNone(result.point)

    def test_seed_expires_while_initial_frames_are_covered(self):
        tracker = Tracker("edge", self.reference, SIDE, 1, (210, 150))
        for ms in range(0, 800, 100):
            self.assertIsNone(tracker.locate(self.view(ms=ms, kind="covered")).point)
        for ms in (800, 900):
            self.assertEqual(tracker.locate(self.view(ms=ms)).reason, "needs_seed")

    def test_edge_search_never_invents_an_initial_position(self):
        tracker = Tracker("edge", self.reference, SIDE, 1, None)
        self.assertEqual(tracker.locate(self.view()).reason, "needs_seed")
        tracker = Tracker("edge", self.reference, SIDE, 1, (210, 150))
        self.assertIsNotNone(tracker.locate(self.view()).point)
        self.assertEqual(tracker.locate(self.view(ms=601)).reason, "needs_seed")

    def test_sudden_jump_and_new_conflicting_candidate_do_not_change_search_center(self):
        tracker = Tracker("hybrid", self.reference, SIDE, 1, (210, 150))
        first = tracker.locate(self.view())
        self.assertEqual(first.method, "edge")
        with patch.object(tracker.edge, "locate", return_value=Match("edge", (253, 150))), \
                patch.object(tracker.orb, "locate", side_effect=[Match("orb", (630, 390)),
                                                                Match("orb", (640, 390))]):
            for ms in (100, 200):
                held = tracker.locate(self.view(ms=ms))
                self.assertEqual(held.reason, "confirming")
                self.assertIsNone(held.point)
                self.assertIs(tracker.anchor, first)
            self.assertEqual(tracker.locate(self.view(ms=300)).point, (640, 390))

    def test_dark_fallback_reuses_index_and_rejects_repeated_terrain(self):
        dark = self.atlas // 10
        atlas = HybridOrbMap(Frame.from_image(dark), SIDE, 1)
        view = self.view(image=dark)
        self.assertIsNone(OrbMap(Frame.from_image(dark), SIDE, 1).locate(view).point)
        np.testing.assert_allclose(atlas.locate(view).point, (210, 150), atol=2)
        enhanced = atlas.enhanced
        self.assertIsNotNone(enhanced)
        duplicate = atlas.locate(self.view((150, 390), image=dark))
        self.assertIsNone(duplicate.point)
        self.assertIs(atlas.enhanced, enhanced)

    def test_cropped_reference_uses_source_coordinates_for_both_detectors(self):
        for image, detector in [(self.atlas, EdgeMap), (self.atlas // 10, HybridOrbMap)]:
            padded = np.pad(image, ((43, 0), (80, 0), (0, 0)))
            atlas = Frame.from_image(padded).crop(BoundingBox(80, 43, 960, 540))
            matcher = detector(atlas, SIDE, 1)
            view = self.view(image=image)
            result = matcher.locate(view, (290, 193)) if detector is EdgeMap else matcher.locate(view)
            np.testing.assert_allclose(result.point, (290, 193), atol=2)

    def test_bright_road_does_not_hide_dark_terrain(self):
        atlas = HybridOrbMap(self.reference, SIDE, 1)
        pixels = np.full((SIDE, SIDE, 3), 185, np.uint8)
        self.assertFalse(atlas.dark_view(Frame.from_image(pixels)))
        pixels[:, :SIDE // 2] = 35
        self.assertTrue(atlas.dark_view(Frame.from_image(pixels)))

    def test_ambiguous_orb_cannot_be_overridden_by_enhancement(self):
        atlas = HybridOrbMap(self.reference, SIDE, 1)
        ambiguous = Match("orb", reason="ambiguous_landmarks")
        with patch.object(OrbMap, "locate", return_value=ambiguous):
            self.assertIs(atlas.locate(self.view(kind="covered")), ambiguous)
        self.assertIsNone(atlas.enhanced)

    def test_short_occlusion_needs_two_strong_consistent_observations(self):
        for ms, inliers, edge_score, offset, accepted in [
            (300, 40, 0.95, 1, True), (301, 40, 0.95, 1, False),
            (200, 12, 0.95, 1, False), (200, 40, 0.65, 1, False),
            (200, 40, 0.95, 5, False),
        ]:
            with self.subTest(ms=ms, inliers=inliers, score=edge_score, offset=offset):
                tracker = Tracker("hybrid", self.reference, SIDE, 1, (210, 150))
                anchor = tracker.locate(self.view())
                tracker.locate(self.view(ms=100, kind="covered"))
                orb = Match("orb", (215, 150), inliers=inliers)
                edge = Match("edge", (215 + offset, 150), edge_score=edge_score)
                with patch.object(tracker.orb, "locate", return_value=orb), patch.object(
                    tracker.edge, "locate", return_value=edge
                ) as local:
                    result = tracker.locate(self.view(ms=ms))
                if accepted:
                    self.assertEqual(result.point, orb.point)
                    local.assert_called_once()
                    self.assertEqual(local.call_args.args[1], anchor.point)
                else:
                    self.assertEqual(result.reason, "confirming")
                    self.assertIs(tracker.anchor, anchor)

    def test_gap_discards_a_pending_fix_and_needs_two_new_observations(self):
        tracker = Tracker("hybrid", self.reference, SIDE, 1, None)
        self.assertIsNotNone(tracker.locate(self.view()).point)
        self.assertEqual(tracker.locate(self.view(ms=100, kind="two_players")).reason, "ambiguous_player")
        self.assertEqual(tracker.locate(self.view(ms=200)).reason, "confirming")
        self.assertEqual(tracker.locate(self.view(ms=1000)).reason, "confirming")
        self.assertIsNotNone(tracker.locate(self.view(ms=1100)).point)
