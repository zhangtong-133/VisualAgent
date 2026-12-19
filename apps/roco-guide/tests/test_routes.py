import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from roco_guide.cli import main
from roco_guide.routes import import_route
from roco_guide.tiles import TileRegion


def point(key, layer="G"):
    return {"id": key, "layer": layer, "point": {"lng": "-30.5", "lat": "2.25"}}


def preset(*keys):
    nodes = [{"order": i, "id": key} for i, key in enumerate(keys)]
    return {"route_name": "测试", "version": "1.0", "node_count": len(nodes), "nodes": nodes}


class RouteTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.points = self.write("points", {"a": [point("A"), point("B", "B1")], "empty": None})
        self.region = TileRegion("G", 10, -1, 0, 1, 1)

    def write(self, name, data):
        path = self.root / (name + ".json")
        path.write_text(json.dumps(data), encoding="utf-8-sig")
        return path

    def test_order_revisits_and_floor_changes(self):
        route = preset("A", "A", "B", "A")
        route["nodes"].reverse()
        result = import_route(self.write("route", route), self.points, self.region)
        self.assertEqual(result["summary"], dict(nodes=4, resolved=4, projected=3, segments=3, breaks=2))
        self.assertEqual([item["order"] for item in result["breaks"]], [2, 3])
        first, second, last = result["segments"]
        self.assertEqual(first["nodes"][0]["pixel"], [12, 18])
        self.assertIsNone(second["nodes"][0]["pixel"])
        self.assertEqual(last["layer"], "G")

    def test_gaps_do_not_join_same_layer(self):
        points = self.write("index", {"a": [point("A"), point("B")], "b": [point("B")] * 2})
        route = preset("A", "X", "A", "B", "A", "A", "A")
        route["nodes"][5]["is_custom"] = True
        result = import_route(self.write("route", route), points)
        self.assertEqual(result["duplicate_ids"], ["B"])
        self.assertEqual([item["reason"] for item in result["breaks"]],
                         ["missing_id", "duplicate_id", "custom_point"])
        self.assertEqual([s["nodes"][0]["order"] for s in result["segments"]], [0, 2, 4, 6])

    def test_xy_no_implicit_layer_or_loop(self):
        route = {"name": "路径", "closed": True, "nodes": [
            {"x": -32, "y": 0, "layer": "G", "pointId": "P"},
            {"x": 0, "y": 0},
            {"x": 0, "y": 0, "layer": "G"},
        ]}
        result = import_route(self.write("xy", route), region=self.region)
        self.assertTrue(result["source_closed"])
        self.assertEqual(result["breaks"][0]["reason"], "missing_layer")
        first, second = result["segments"]
        self.assertEqual(first["nodes"][0]["pixel"], [0, 0])
        self.assertEqual(first["nodes"][0]["id"], "P")
        self.assertIsNone(second["nodes"][0]["pixel"])

    def test_invalid_schema(self):
        for change in ({"node_count": 1}, {"version": "2"}, {"nodes": [{"order": 0}] * 2},
                       {"nodes": [{"order": 0}, {"order": 1}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                import_route(self.write("route", preset("A", "B") | change), self.points)
        with self.assertRaisesRegex(ValueError, "--points"):
            import_route(self.write("route", preset("A")))

    def test_invalid_coordinates(self):
        for value in (True, "nan", "inf", None, "?", 10**400):
            route = {"name": "x", "nodes": [{"x": value, "y": 0, "layer": "G"}]}
            with self.subTest(value=value), self.assertRaises(ValueError):
                import_route(self.write("xy", route))

    def test_projection_inverse_and_edges(self):
        for x, y in [(-32, 0), (-0.2, 31.9), (123.45, -23.45)]:
            px, py = self.region.to_pixel(x, y)
            wx, wy = self.region.to_world(px, py)
            self.assertAlmostEqual(wx, x)
            self.assertAlmostEqual(wy, y)
        self.assertTrue(self.region.contains(255.99, 0))
        for pixel in [(256, 0), (-0.1, 0), (0, 256), (0, -1)]:
            self.assertFalse(self.region.contains(*pixel))

    def test_closure_requires_uninterrupted_same_layer(self):
        for layers, can_close, changes in [
            (["G", "G", "B1"], False, [2, 0]),
            (["G", "B1", "G"], False, [1, 2]),
            (["G", None, "G"], False, []),
            ([None, "G", "G"], False, []),
            (["G", "G", None], False, []),
            (["G", "G", "G"], True, []),
        ]:
            with self.subTest(layers=layers):
                nodes = [dict(x=i, y=i, layer=layer) for i, layer in enumerate(layers)]
                route = self.write("loop", dict(name="loop", closed=True, nodes=nodes))
                result = import_route(route)
                self.assertEqual(result["can_close"], can_close)
                self.assertEqual([b["order"] for b in result["breaks"]
                                  if b["reason"] == "layer_change"], changes)
                if 0 in changes:
                    self.assertEqual(result["breaks"][-1]["from"], "B1")
                    self.assertEqual(result["breaks"][-1]["to"], "G")

    def test_bad_entries_are_isolated_and_still_count_as_duplicates(self):
        bad = point("C")
        bad["point"]["lat"] = "nan"
        points = self.write("index", {"a": [point("A"), point("B", None), bad, None,
                                            point("D", ""), point("D")]})
        valid = import_route(self.write("route", preset("A")), points)
        self.assertEqual(valid["summary"]["resolved"], 1)
        self.assertEqual(len(valid["invalid_points"]), 4)
        self.assertEqual(valid["duplicate_ids"], ["D"])
        result = import_route(self.write("route", preset("A", "B", "A", "C", "D")), points)
        self.assertEqual([b["reason"] for b in result["breaks"]],
                         ["missing_layer", "invalid_point", "duplicate_id"])
        self.assertEqual(len(result["segments"]), 2)

    def test_region_layer_normalized(self):
        region = TileRegion(" G ", 10, -1, 0, 1, 1)
        self.assertEqual(region, self.region)
        result = import_route(self.write("route", preset("A")), self.points, region)
        self.assertEqual(result["summary"]["projected"], 1)

    def test_failed_export_can_retry_without_cleanup(self):
        route = self.write("xy", dict(name=chr(0xd800), nodes=[dict(x=0, y=0, layer="G")]))
        output = self.root / "out.json"
        args = ["import-route", "--route", str(route), "--output", str(output)]
        before = set(self.root.iterdir())
        with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            self.assertEqual(main(args), 2)
            self.assertEqual(set(self.root.iterdir()), before)
            self.write("xy", dict(name="ok", nodes=[dict(x=0, y=0, layer="G")]))
            self.assertEqual(main(args), 0)
            original = output.read_bytes()
            self.assertEqual(main(args), 1)
            self.assertEqual(output.read_bytes(), original)

    def test_cli_output_and_invalid_region(self):
        output = self.root / "result.json"
        args = ["import-route", "--route", str(self.write("route", preset("A"))),
                "--points", str(self.points), "--output", str(output), "--layer", "G"]
        with redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()):
            self.assertEqual(main(args), 2)
            args += ["--zoom", "10", "--tiles", "-1", "0", "1", "1"]
            self.assertEqual(main(args), 0)
            self.assertEqual(main(args), 1)
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["summary"], json.loads(stdout.getvalue())["summary"])
        self.assertEqual(report["summary"]["projected"], 1)
