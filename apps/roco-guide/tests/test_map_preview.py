import unittest
from concurrent.futures import CancelledError
from threading import Event
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from roco_guide.map_preview import CELL, render, selection, viewport
from roco_guide.tiles import TileRegion


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.view = TileRegion("B1", 8, -4, -3, 8, 6)

    def test_reverse_drag_across_origin(self):
        start, end = (5 * CELL, 4 * CELL), (2 * CELL, CELL)
        expected = TileRegion("B1", 8, -2, -2, 4, 4)
        self.assertEqual(selection(self.view, start, end), expected)
        self.assertEqual(selection(self.view, end, start), expected)

    def test_clamp_and_single_cell(self):
        self.assertEqual(selection(self.view, (-1, -5), (999, 999)), self.view)
        point = (CELL - 1, CELL - 1)
        self.assertEqual(selection(self.view, point, point), TileRegion("B1", 8, -4, -3, 1, 1))

    def test_viewport_centers_and_limits_coordinates(self):
        self.assertEqual(viewport(TileRegion("B1", 8, 0, 0, 1, 1)), self.view)
        edge = viewport(TileRegion("G", 8, 2**31 - 1, 0, 1, 1))
        self.assertEqual(selection(edge, (999, 0), (999, 0)).left, 2**31 - 1)

    def test_pan_clamps_partial_step_at_both_edges(self):
        v = TileRegion("G", 8, 2**31 - 9, 2 - 2**31, 8, 6)
        edge = viewport(v, 4, -3)
        self.assertEqual((edge.left + 7, edge.top), (2**31 - 1, 1 - 2**31))

    def test_render_cancels_and_rejects_file_as_directory(self):
        cancel = Event()
        cancel.set()
        with TemporaryDirectory() as folder:
            with self.assertRaises(CancelledError):
                render(Path(folder), self.view, cancel)
            with self.assertRaises(ValueError):
                render(Path(__file__), self.view)

    def test_render_cached_missing_and_invalid_in_row_order(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "tiles-B1/8"
            folder.mkdir(parents=True)
            tile = np.full((256, 256, 3), 77, np.uint8)
            (folder / "tile--4_-3.png").write_bytes(cv2.imencode(".png", tile)[1].tobytes())
            (folder / "tile--4_-2.png").write_bytes(b"invalid")
            image, states = render(root, self.view)
            self.assertEqual(image.shape, (6 * CELL, 8 * CELL, 3))
            self.assertTrue(np.all(image[:CELL, :CELL] == 77))
            self.assertEqual((states[0], states[1], states[8]), ("", "缺失", "异常"))
