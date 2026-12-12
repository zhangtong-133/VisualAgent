"""用已知地标和独立模拟箭头验证位置、坐标与停止条件。"""

import unittest

import cv2
import numpy as np

from visual_agent.capabilities.localization import GridMap
from visual_agent.capabilities.localization.registration import MapReference
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox

from roco_guide.demo import BOUNDS, GOAL, ROWS, draw_marker, terrain
from roco_guide.guide import RouteAdvisor, locate
from roco_guide.marker import map_view, player_candidates


class MarkerTests(unittest.TestCase):
    def test_arrows_can_rotate_move_and_survive_jpeg_compression(self):
        original = terrain()
        for angle in range(0, 360, 30):
            pixels = original.copy()
            draw_marker(pixels, (391, 310), angle)
            compressed = cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, 80])[1]
            for image in (pixels, cv2.imdecode(compressed, cv2.IMREAD_COLOR)):
                with self.subTest(angle=angle):
                    view = Frame.from_image(image).crop(BoundingBox(200, 120, 400, 300))
                    point, = player_candidates(view)
                    np.testing.assert_allclose(point, (391, 310), atol=1.5)

    def test_ornaments_without_arrow_evidence_are_ignored(self):
        for seed in range(5):
            image = terrain(seed)
            cv2.circle(image, (360, 270), 10, (255, 255, 255), -1)
            cv2.circle(image, (360, 270), 7, (26, 142, 231), -1)
            draw_marker(image, (520, 280), 45)
            # 抹成单色，保留形状和白边。
            image[np.all(image == (48, 185, 254), axis=2)] = (26, 142, 231)
            self.assertFalse(player_candidates(map_view(Frame.from_image(image))))

    def test_hud_and_partial_arrows_are_ignored(self):
        image = terrain()
        draw_marker(image, (70, 25), 30)
        draw_marker(image, (114, 300), 0)
        self.assertFalse(player_candidates(map_view(Frame.from_image(image))))


class GuideTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = terrain()
        cls.atlas = MapReference(map_view(Frame.from_image(cls.base)))
        cls.grid = GridMap(ROWS)
        cls.advisor = RouteAdvisor(cls.atlas, cls.grid, BOUNDS, GOAL)

    def scene(self, point, angle=0):
        pixels = self.base.copy()
        draw_marker(pixels, point, angle)
        return Frame.from_image(pixels)

    def test_pan_rotation_and_zoom_project_the_hint_back_to_screen(self):
        matrix = cv2.getRotationMatrix2D((480, 270), 15, 1.15)
        matrix[:, 2] += (35, -45)
        image = cv2.warpAffine(self.base, matrix, (960, 540))
        arrow = matrix @ (420, 270, 1)
        draw_marker(image, tuple(np.rint(arrow).astype(int)), 135)
        hint = self.advisor(Frame.from_image(image), {})
        self.assertEqual((hint.start, hint.next_cell), ((2, 1), (2, 2)))
        np.testing.assert_allclose(hint.position.reference_pixel, (420, 270), atol=2)
        np.testing.assert_allclose(hint.next_screen, matrix @ (420, 330, 1), atol=2)

    def test_boundaries_obstacles_and_unsupported_positions_withhold_the_hint(self):
        for point, reason in (
            ((330, 270), "uncertain_cell"), ((330, 245), "uncertain_cell"),
            ((240, 270), "outside_map"), ((480, 270), "start_blocked"),
        ):
            with self.subTest(point=point):
                hint = self.advisor(self.scene(point), {})
                self.assertEqual(hint.reason, reason)
                self.assertFalse(hint.issued)
                self.assertIsNone(hint.next_screen)

    def test_unreachable_and_arrived_are_different(self):
        grid = GridMap(("...#...",) * 3)
        advisor = RouteAdvisor(self.atlas, grid, BOUNDS, GOAL)
        bad = advisor(self.scene((360, 270)), {})
        self.assertEqual(bad.reason, "unreachable")
        self.assertFalse(bad.issued)
        arrived = advisor(self.scene((600, 270)), {})
        self.assertTrue(arrived.arrived)
        self.assertIsNone(arrived.next_cell)
        self.assertIsNone(arrived.next_screen)

    def test_next_cell_must_be_on_the_current_map_view(self):
        # 角色位于第一格中心 (360,270)，右边格子中心 (660,270) 已被裁掉。
        advisor = RouteAdvisor(self.atlas, GridMap(("..",)), BoundingBox(210, 180, 600, 180), (1, 0))
        narrow = self.scene((360, 270)).crop(BoundingBox(150, 100, 380, 300))
        hint = advisor(narrow, {})
        self.assertEqual(hint.start, (0, 0))
        self.assertEqual(hint.reason, "next_not_visible")
        self.assertFalse(hint.issued)
        self.assertIsNone(hint.next_screen)

    def test_player_outside_the_landmark_hull_is_not_projected(self):
        image = self.base.copy()
        image[:, 510:] = 240
        reference = MapReference(map_view(Frame.from_image(image)))
        draw_marker(image, (620, 270), 0)
        position, alignment = locate(reference, Frame.from_image(image))
        self.assertIsNone(alignment.reason)
        self.assertIsNotNone(position.player_pixel)
        self.assertIsNone(position.reference_pixel)
        self.assertEqual(position.reason, "outside_landmarks")

    def test_map_switch_with_valid_arrow_does_not_reuse_a_previous_position(self):
        previous = self.advisor(self.scene((360, 270)), {})
        self.assertTrue(previous.issued)
        other = terrain(seed=123)
        draw_marker(other, (360, 270), 90)
        position, alignment = locate(self.atlas, Frame.from_image(other))
        self.assertIsNotNone(alignment.reason)
        self.assertIsNone(position.reference_pixel)
        self.assertFalse(self.advisor(Frame.from_image(other), {}).issued)

    def test_invalid_grid_calibration_and_goal_are_rejected(self):
        for grid, bounds, goal in (
            (self.grid, BoundingBox(0, 0, 990, 300), GOAL),
            (self.grid, BoundingBox(0, 0, 56, 300), GOAL),
            (self.grid, BOUNDS, (3, 0)), (self.grid, BOUNDS, (9, 0)),
            (GridMap(ROWS, "other"), BOUNDS, GOAL),
        ):
            with self.subTest(bounds=bounds, goal=goal), self.assertRaises(ValueError):
                RouteAdvisor(self.atlas, grid, bounds, goal)
