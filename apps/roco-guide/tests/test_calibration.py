import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from visual_agent.capabilities.perception.models import BoundingBox
from roco_guide.calibration import Calibration, Viewport


class CalibrationTests(unittest.TestCase):
    def test_letterbox_reverse_drag_and_edge_clamping(self):
        view = Viewport.fit((960, 540), 640, 480)
        self.assertEqual(view.rect, BoundingBox(0, 60, 640, 360))
        self.assertEqual(view.original(-10, 0), (0, 0))
        self.assertEqual(view.original(645, 481), (960, 540))
        start, end = view.original(496, 76), view.original(624, 204)
        expected = BoundingBox(744, 24, 192, 192)
        self.assertEqual(view.square(start, end), expected)
        self.assertEqual(view.square(end, start), expected)
        self.assertEqual(view.square((800, 50), (960, 500)), BoundingBox(800, 50, 160, 160))

    def test_round_trip_and_unrelated_file_protection(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "标定.json"
        box = BoundingBox(744, 24, 192, 192)
        for scale in (1.0, 1.25):
            config = Calibration((960, 540), box, scale)
            config.save(path)
            self.assertEqual(Calibration.load(path), config)
        route = json.dumps({"name": "test", "nodes": []})
        path.write_text(route)
        with self.assertRaises(ValueError):
            config.save(path)
        self.assertEqual(path.read_text(), route)

    def test_bad_geometry_and_invalid_scale(self):
        for box in [BoundingBox(0, 0, 90, 90), BoundingBox(0, 0, 192, 180), BoundingBox(900, 0, 100, 100)]:
            with self.assertRaises(ValueError):
                Calibration((960, 540), box, 1)
        for scale in (True, 0.2, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                Calibration((960, 540), BoundingBox(0, 0, 192, 192), scale)
