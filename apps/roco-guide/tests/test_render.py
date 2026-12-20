import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from roco_guide.cli import main
from roco_guide.render import draw_route, render_map, stitch
from roco_guide.routes import load_route
from roco_guide.tiles import TileRegion
from visual_agent.capabilities.perception.sources import read_image


class RenderTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "地图"
        self.region = TileRegion("G", 7, -1, -1, 2, 2)
        self.output = self.root / "预览.png"
        self.path = self.root / "路线.json"
        self.args = ["render-map", "--layer", "G", "--zoom", "7", "--tiles", "-1", "-1", "2", "2",
                     "--tile-root", str(self.root), "--output", str(self.output)]
        for x in (-1, 0):
            for y in (-1, 0):
                self.tile(x, y, 100 + x * 20 + y * 10)

    def tile(self, x, y, value, size=256):
        path = self.root / "G" / "7" / str(x) / f"{y}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        image = np.full((size, size, 3), value, np.uint8)
        path.write_bytes(cv2.imencode(".png", image)[1].tobytes())

    def route(self, coords, closed=False):
        nodes = [dict(x=x, y=y, layer=layer) for x, y, layer in coords]
        self.path.write_text(json.dumps(dict(name="demo", nodes=nodes, closed=closed)))
        return load_route(self.path, region=self.region)

    def test_stitch_exact_seams_and_cli(self):
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(main(self.args), 0)
        self.assertEqual(json.loads(stdout.getvalue())["width"], 512)
        image = read_image(self.output)
        self.assertEqual(image.shape, (512, 512, 3))
        self.assertEqual(image[255:257, 255:257, 0].tolist(), [[70, 90], [80, 100]])

    def test_wiki_layout_alpha_and_ambiguous_sources(self):
        folder = self.root / "tiles-G/7"
        folder.mkdir(parents=True)
        tile = np.full((256, 256, 4), 255, np.uint8)
        tile[0, :3, 3] = [0, 128, 255]
        (folder / "tile--1_-1.png").write_bytes(cv2.imencode(".png", tile)[1].tobytes())
        region = TileRegion("G", 7, -1, -1, 1, 1)
        with self.assertRaisesRegex(ValueError, "两种瓦片布局"):
            stitch(self.root, region)
        (self.root / "G").rename(self.root / "old")
        image = stitch(self.root, region)
        self.assertEqual(image[0, :3, 0].tolist(), [0, 128, 255])
        with self.assertRaises(FileNotFoundError):
            stitch(self.root, self.region)

    def test_nearby_labels_avoid_markers(self):
        route = self.route([(0, 0, "G"), (16, 0, "G")])
        image = stitch(self.root, self.region)
        draw_route(image, route)
        self.assertTrue(np.all(image[256, 272] == (96, 94, 255)))
        self.assertTrue(np.any(image[245:265, 225:244] > 150))
        self.assertTrue(np.any(image[245:265, 285:305] > 150))

    def test_bad_tiles_no_partial_output(self):
        (self.root / "G/7/0/0.png").unlink()
        with self.assertRaises(FileNotFoundError):
            render_map(self.root, self.region, self.output)
        self.tile(0, 0, 100, size=128)
        with self.assertRaises(ValueError):
            render_map(self.root, self.region, self.output)
        self.assertFalse(self.output.exists())
        for region in (TileRegion("..", 7, 0, 0, 1, 1), TileRegion("G", 7, 0, 0, 256, 256)):
            with self.assertRaises(ValueError):
                stitch(self.root, region)

    def test_no_bridge_across_gaps_or_offscreen_points(self):
        for middle in [(0, 0, None), (0, 0, "B1"), (256, 0, "G")]:
            with self.subTest(middle=middle):
                route = self.route([(-120, 0, "G"), middle, (120, 0, "G")])
                image = stitch(self.root, self.region)
                self.assertEqual(draw_route(image, route), 0)
                self.assertTrue(np.all(image[256, 256] == 100))

    def test_closure_and_cross_layer(self):
        for layer, expected in [("G", 3), ("B1", 1)]:
            route = self.route([(-100, -100, "G"), (100, -100, "G"), (100, 100, layer)], True)
            image = stitch(self.root, self.region)
            self.assertEqual(draw_route(image, route), expected)
            self.assertEqual(bool(np.any(image[256, 256] != 100)), layer == "G")

    def test_cli_overlay_across_seam_and_no_overwrite(self):
        self.route([(-128, 0, "G"), (128, 0, "G")])
        with redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()):
            self.assertEqual(main(self.args + ["--route", str(self.path)]), 0)
            self.assertEqual(main(self.args), 1)
        self.assertEqual(json.loads(stdout.getvalue())["lines"], 1)
        self.assertTrue(np.any(read_image(self.output)[256, 256] != 100))
