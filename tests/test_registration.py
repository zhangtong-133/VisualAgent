"""以已知变换检验地标配准，所有像素在测试内生成。"""

import unittest
from importlib.util import find_spec
from unittest.mock import patch

if not find_spec("cv2") or not find_spec("numpy"):
    raise unittest.SkipTest("地标配准需要视觉依赖")

import cv2
import numpy as np

from visual_agent.capabilities.localization import registration
from visual_agent.capabilities.localization.registration import MapReference, align_references
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox


def landmarks(width, height, seed=42):
    rng = np.random.default_rng(seed)
    image = np.full((height, width, 3), 232, dtype=np.uint8)
    for x, y, radius in rng.integers((0, 0, 3), (width, height, 20), size=(450, 3)):
        color = tuple(int(v) for v in rng.integers(0, 220, size=3))
        cv2.circle(image, (int(x), int(y)), int(radius), color, -1)
    return image


class RegistrationTests(unittest.TestCase):
    def test_batch_extracts_once_and_preserves_original_coordinates_and_calibration(self):
        image = landmarks(640, 360)
        frame = Frame.from_image(image, calibration_id="A")
        view = frame.crop(BoundingBox(130, 60, 280, 240))
        tiles = [
            MapReference(frame.crop(BoundingBox(80, 0, 400, 360))),
            MapReference(Frame.from_image(image, calibration_id="B")),
            MapReference(frame.crop(BoundingBox(110, 0, 440, 360))),
        ]
        mask = np.full((240, 280), 255, np.uint8)
        with patch.object(registration, "_features", wraps=registration._features) as extract:
            first, other, last = align_references(view, tiles, mask=mask)
        extract.assert_called_once()
        self.assertEqual(other.reason, "calibration_mismatch")
        with patch.object(registration, "_features") as extract:
            self.assertEqual(tiles[1].align(view).reason, "calibration_mismatch")
            self.assertEqual(align_references(view, []), [])
        extract.assert_not_called()
        for result in (first, last):
            self.assertEqual(result.current, view.info)
            np.testing.assert_allclose(result.project((270, 180)), (270, 180), atol=1)

    def test_feature_mask_is_local_and_survives_resizing(self):
        frame = Frame.from_image(landmarks(1400, 800))
        ref = MapReference(frame)
        for invalid in (np.zeros((800, 1400)), np.zeros((1400, 800), np.uint8)):
            with self.assertRaises(ValueError):
                align_references(frame, [ref], mask=invalid)
        result, = align_references(frame, [ref], mask=np.zeros((800, 1400), np.uint8))
        self.assertEqual(result.reason, "insufficient_features")
        self.assertIsNone(ref.align(frame).reason)

    def test_reference_feature_scale_does_not_change_the_projection_coordinate_system(self):
        frame = Frame.from_image(landmarks(800, 600))
        tile = frame.crop(BoundingBox(137, 84, 350, 300))
        for invalid in (False, 0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                MapReference(tile, feature_scale=invalid)
        for scale in (0.8, 1.25):
            ref = MapReference(tile, feature_scale=scale)
            resized = cv2.resize(tile.pixels, None, fx=scale, fy=scale)
            result = ref.align(Frame.from_image(resized))
            self.assertAlmostEqual(result.scale, 1 / scale, delta=0.02)
            np.testing.assert_allclose(result.project((175 * scale, 150 * scale)), (312, 234), atol=1)

    def test_scale_rotation_and_independent_crops_preserve_source_coordinates(self):
        image = landmarks(1600, 900)
        ref = Frame.from_image(image).crop(BoundingBox(80, 40, 1440, 820))
        reference = MapReference(ref)
        matrix = cv2.getRotationMatrix2D((800, 450), 14, 0.83)
        matrix[:, 2] += (-210, -110)
        current = cv2.warpAffine(image, matrix, (1120, 700))
        view = Frame.from_image(current).crop(BoundingBox(60, 65, 990, 590))
        alignment = reference.align(view)
        self.assertIsNone(alignment.reason)
        self.assertAlmostEqual(alignment.scale, 1 / 0.83, delta=0.02)
        self.assertAlmostEqual(alignment.rotation_deg, 14, delta=0.4)
        self.assertEqual((alignment.current, alignment.reference), (view.info, ref.info))
        for x, y in ((560, 380), (800, 450), (900, 620)):
            screen = tuple(matrix @ (x, y, 1))
            np.testing.assert_allclose(alignment.project(screen), (x, y), atol=2)
            np.testing.assert_allclose(alignment.to_screen((x, y)), screen, atol=2)
        self.assertIsNone(alignment.project((20, 20)))
        self.assertIsNone(alignment.to_screen((1500, 40)))

    def test_blanks_other_maps_and_other_calibrations_have_no_coordinates(self):
        image = landmarks(640, 360)
        ref = MapReference(Frame.from_image(image, calibration_id="A"))
        blank = np.zeros_like(image)
        with self.assertRaises(ValueError):
            MapReference(Frame.from_image(blank))
        for pixels, key in ((blank, "A"), (image, "B"), (landmarks(640, 360, seed=17), "A")):
            result = ref.align(Frame.from_image(pixels, calibration_id=key))
            self.assertIsNotNone(result.reason)
            self.assertIsNone(result.project((320, 180)))
            self.assertIsNone(result.to_screen((320, 180)))
            self.assertIsNone(result.scale)
            self.assertIsNone(result.rotation_deg)

    def test_local_matches_do_not_authorize_extrapolation(self):
        image = np.zeros((600, 900, 3), np.uint8)
        image[50:500, 100:450] = landmarks(350, 450)
        reference = MapReference(Frame.from_image(image))
        alignment = reference.align(Frame.from_image(image))
        self.assertIsNone(alignment.reason)
        np.testing.assert_allclose(alignment.project((225, 200)), (225, 200), atol=0.01)
        self.assertIsNone(alignment.project((600, 200)))
        self.assertIsNone(alignment.to_screen((600, 200)))

    def test_matching_one_icon_is_not_enough_to_recognize_a_map(self):
        image = np.zeros((600, 900, 3), np.uint8)
        image[100:200, 100:200] = landmarks(100, 100)
        reference = MapReference(Frame.from_image(image))
        result = reference.align(Frame.from_image(image))
        self.assertEqual(result.reason, "insufficient_coverage")
        self.assertIsNone(result.project((150, 150)))
