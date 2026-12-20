import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from roco_guide.route_library import Entry, RouteLibrary


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "库" / "routes.sqlite3"
        self.library = RouteLibrary(self.db)
        self.xy = self.write("路线", {"name": "演示", "nodes": [{"x": 1, "y": 2, "layer": "G"}]})

    def write(self, name, data):
        path = self.root / (name + ".json")
        path.write_text(json.dumps(data), encoding="utf8")
        return path

    def test_update_reopen_remove_preserves_source(self):
        self.library.save(Entry.inspect(self.xy))
        self.write("路线", {"name": "更新", "nodes": [{"x": 3, "y": 2, "layer": "B1"}]})
        item = Entry.inspect(self.xy)
        self.library.save(item)
        self.assertEqual(RouteLibrary(self.db).entries(), [item])
        self.assertEqual(item.layers, "B1")
        self.library.remove(item)
        self.assertFalse(self.library.entries())
        self.assertEqual(Entry.inspect(self.xy), item)

    def test_refresh_does_not_restore_concurrently_removed_entry(self):
        item = Entry.inspect(self.xy)
        self.library.save(item)
        self.library.save(item, existing_only=True)
        RouteLibrary(self.db).remove(item)
        with self.assertRaises(ValueError):
            self.library.save(item, existing_only=True)
        self.assertEqual(self.library.entries(), [])

    def test_missing_file_remains_removable(self):
        item = Entry.inspect(self.xy)
        self.library.save(item)
        self.xy.unlink()
        with self.assertRaises(OSError):
            Entry.inspect(item.path)
        self.library.remove(self.library.entries()[0])
        self.assertEqual(self.library.entries(), [])

    def test_point_versions_are_distinct_and_gaps_visible(self):
        route = self.write("LK", {"route_name": "演示", "version": "1.0", "node_count": 2,
                                  "nodes": [{"id": "a", "order": 0}, {"id": "b", "order": 1}]})
        for layer in ("G", "B2"):
            points = self.write(layer, {"p": [{"id": "a", "layer": layer, "point": {"lng": 1, "lat": 2}}]})
            item = Entry.inspect(route, points)
            self.assertEqual((item.nodes, item.resolved, item.layers), (2, 1, layer))
            self.library.save(item)
        self.assertEqual(len(self.library.entries()), 2)
        with self.assertRaises(ValueError):
            Entry.inspect(route, self.write("空", {}))
        with self.assertRaises(ValueError):
            Entry.inspect(route)
