import json
import unittest
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from roco_guide.follow import RouteFollower
from roco_guide.navigation import export_navigation
from roco_guide.routes import load_route
from roco_guide.tiles import TileRegion


class NavigationTests(unittest.TestCase):
    def test_multi_area_visibility_loss_and_escaping(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        layer = "</script><script>alert(1)</script>"
        areas = [TileRegion(name, 8, -1, 0, 1, 1) for name in ("G", layer)]
        nodes = [dict(x=-10, y=2, layer="G"), dict(x=0, y=2, layer="G"),
                 dict(x=-20, y=2, layer="G"), dict(x=-20, y=2, layer=layer)]
        path = root / "route.json"
        path.write_text(json.dumps(dict(name="test", nodes=nodes)))
        follower = RouteFollower(load_route(path))
        follower.restore(3, True)
        rows = []
        for xy in [(-20, 2), None]:
            rows.append(dict(fix=dict(world=xy, region=asdict(areas[1])) if xy else None,
                             mode="global", progress=asdict(follower.update(xy, layer))))
        output = root / "review.html"
        with patch("roco_guide.navigation.stitch", return_value=np.zeros((256, 256, 3), np.uint8)):
            export_navigation(output, root, areas, follower, {"frames": rows})
        html = output.read_text(encoding="utf-8")
        self.assertNotIn(layer, html)
        data = json.loads(html.split('<script id="data" type="application/json">')[1].split("</script>")[0])
        self.assertEqual(data["areas"][0]["nodes"], [[0, 236, 4], [2, 216, 4]])
        self.assertEqual(data["areas"][1]["nodes"], [[3, 216, 4]])
        self.assertEqual(data["areas"][1]["origin"], [256, 0])
        self.assertEqual(data["areas"][1]["size"], [256, 256])
        self.assertEqual(data["targets"]["3"][0], layer)
        first, lost = data["frames"]
        self.assertEqual((first["visited"], first["pixel"]), (3, [216, 4]))
        self.assertEqual((lost["area"], lost["pixel"], lost["world"]), (1, None, None))
