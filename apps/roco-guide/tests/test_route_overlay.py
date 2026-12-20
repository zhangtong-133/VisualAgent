import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from roco_guide.map_preview import CELL
from roco_guide.route_model import Point
from roco_guide.route_overlay import destinations, focus, project
from roco_guide.routes import load_route
from roco_guide.tiles import TileRegion


class OverlayTests(unittest.TestCase):
    view = TileRegion("G", 8, 0, 0, 2, 2)

    def route(self, *points, closed=False):
        path = Path(self.enterContext(TemporaryDirectory())) / "route.json"
        nodes = [dict(x=x, y=y, layer=layer) for x, y, layer in points]
        path.write_text(json.dumps(dict(name="demo", nodes=nodes, closed=closed)), encoding="utf8")
        return load_route(path)

    def test_projection_and_right_boundary(self):
        route = self.route((64, 64, "G"), (256, 64, "G"))
        overlay = project(route, self.view)
        self.assertEqual(overlay.markers, [(0, (CELL / 2, CELL / 2), "start")])
        self.assertEqual(overlay.lines[0][2], 2 * CELL)

    def test_clip_whole_crossing_without_inventing_nodes(self):
        route = self.route((-128, 128, "G"), (384, 128, "G"))
        overlay = project(route, self.view)
        self.assertEqual(overlay.lines, [(0, CELL, CELL * 2, CELL)])
        self.assertEqual(overlay.markers, [])

    def test_no_shortcut_across_hidden_node(self):
        route = self.route((1, 1, "G"), (300, 100, "G"), (1, 150, "G"))
        overlay = project(route, self.view)
        self.assertEqual(len(overlay.lines), 2)
        self.assertEqual(overlay.lines[0][2], 2 * CELL)
        self.assertEqual(overlay.lines[1][0], 2 * CELL)

    def test_preserve_breaks_and_original_order(self):
        route = self.route((1, 1, "G"), (2, 2, None), (3, 3, "G"),
                           (4, 4, "B1"), (5, 5, "G"), closed=True)
        rows = destinations(route)
        self.assertIsNone(rows[1][1])
        self.assertIn("缺少图层", rows[1][0])
        self.assertIn("切换图层", rows[3][0])
        overlay = project(route, self.view)
        self.assertEqual([m[0] for m in overlay.markers], [0, 2, 4])
        self.assertEqual(overlay.lines, [])

    def test_closed_continuous_route(self):
        route = self.route((1, 1, "G"), (2, 2, "G"), (3, 1, "G"), closed=True)
        self.assertEqual(len(project(route, self.view).lines), 3)

    def test_focus_negative_coordinates_and_unsupported_layer(self):
        view = focus(Point(-0.25, -128.1, "B2"), 8)
        self.assertEqual((view.layer, view.left, view.top), ("B2", -5, -5))
        with self.assertRaises(ValueError):
            focus(Point(0, 0, "unknown"), 8)
