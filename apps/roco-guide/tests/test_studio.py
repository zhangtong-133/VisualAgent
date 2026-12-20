"""用无显示的 Tcl 变量测试编辑状态，不打开窗口或启动定位。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from roco_guide.profile import PATHS, Profile
from roco_guide.route_library import Entry
from roco_guide.tiles import TileRegion

try:
    import tkinter as tk
    from roco_guide.studio import Studio
except ModuleNotFoundError as exc:
    if exc.name not in {"tkinter", "_tkinter"}:
        raise
    tk = None


@unittest.skipIf(tk is None, "当前 Python 未安装 Tk")
class StudioTests(unittest.TestCase):
    def setUp(self):
        root = tk.Tcl()
        self.folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path = self.folder / "配置.json"
        self.profile = Profile(self.folder / "route.json", self.folder / "tiles",
                               (TileRegion("G", 8, 0, 0, 2, 2),), "simulation",
                               manifest=self.folder / "recording.json")
        self.profile.save(self.path)
        ui = self.ui = Studio.__new__(Studio)
        ui.paths = {key: tk.StringVar(root) for key in PATHS}
        ui.values = [tk.StringVar(root) for _ in range(5)]
        for key in ("mode", "radius", "corridor", "zoom"):
            setattr(ui, key, tk.StringVar(root))
        ui.notice, ui.listing, ui.title = Mock(), Mock(), Mock()
        ui.load(self.path)

    def test_library_applies_route_and_points_together(self):
        path = self.ui.input_path("route")
        self.ui.paths["progress"].set("progress.db")
        xy = Entry(path, None, "演示", "where-to-go", 1, 1, 1, "G")
        self.ui.use_route(xy)
        self.assertEqual(self.ui.paths["progress"].get(), "progress.db")
        self.ui.use_route(Entry(path, self.folder / "points.json", "演示", "LKMapTools", 1, 1, 1, "G"))
        self.assertEqual(self.ui.paths["progress"].get(), "")
        self.ui.use_route(xy)
        self.assertIsNone(self.ui.input_path("points"))

    def test_manual_edit_clears_progress_but_sync_keeps_it(self):
        self.ui.paths["progress"].set("saved.db")
        self.assertTrue(self.ui.path_edit("forced"))
        self.assertEqual(self.ui.paths["progress"].get(), "saved.db")
        self.assertTrue(self.ui.path_edit("key"))
        self.assertEqual(self.ui.paths["progress"].get(), "")

    def test_unapplied_area_blocks_save_and_launch(self):
        self.ui.values[1].set("5")
        self.assertNotEqual(self.ui.saved_fields, self.ui.fields())
        with self.assertRaisesRegex(ValueError, "尚未应用"):
            self.ui.profile()
        self.ui.add_area(0)
        self.assertEqual(self.ui.profile().areas[0].left, 5)

    def test_relative_path_survives_save_as(self):
        self.ui.paths["route"].set("route.json")
        new = self.folder / "子目录" / "新配置.json"
        new.parent.mkdir()
        self.ui.save(new)
        self.assertEqual(Profile.load(new), self.profile)
        self.assertEqual(self.ui.profile(), self.profile)

    def test_save_refuses_external_edit(self):
        self.path.write_text("{}", encoding="utf8")
        self.ui.save()
        self.assertEqual(self.path.read_text(), "{}")
        self.assertIn("外部修改", self.ui.notice.configure.call_args.kwargs["text"])
