import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from visual_agent.capabilities.perception.models import BoundingBox
from roco_guide.calibration import Calibration
from roco_guide.live import Screen
from roco_guide.profile import Profile
from roco_guide.tiles import TileRegion


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.profile = Profile(self.root / "路线.json", self.root / "地图", (TileRegion("G", 8, -2, 1, 2, 2),),
                               "simulation", manifest=self.root / "清单.json", calibration=self.root / "标定.json")
        self.path = self.root / "方案.json"
        self.calibration = Calibration((960, 540), BoundingBox(744, 24, 192, 192), 1.25)
        self.calibration.save(self.profile.calibration)
        (self.root / "grid").write_text(".")
        sample = dict(image="missing.png", captured_ms=100, evaluated_ms=120, calibration_id="demo")
        data = dict(map="grid", calibration_id="demo", source_size=[960, 540], max_frame_age_ms=200,
                    region=[10, 10, 150, 150], frames=[sample])
        self.profile.manifest.write_text(json.dumps(data))
        self.profile.route.write_text(json.dumps(dict(name="loop", nodes=[dict(x=1, y=2, layer="G")])))

    def test_save_load_relative_to_profile_not_current_directory(self):
        self.profile.save(self.path)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["route"], "路线.json")
        self.assertEqual(Profile.load(self.path), self.profile)
        updated = replace(self.profile, mode="screen", progress=self.root / "progress.db")
        updated.save(self.path)
        self.assertEqual(Profile.load(self.path), updated)

    def test_simulation_uses_calibration_without_changing_frame_identity(self):
        with patch("roco_guide.profile.GlobalIndex") as build:
            name, index, recording, follower, progress = self.profile.prepare()
        self.assertEqual((name, follower.total, progress), ("loop", 1, None))
        self.assertEqual(recording.region, self.calibration.region)
        self.assertEqual(recording.frames[0][0].calibration_id, "demo")
        build.assert_called_once_with(self.profile.tiles, list(self.profile.areas), 192, 1.25, calibration_id="demo")
        self.assertIs(index, build.return_value)
        original, scale, _ = replace(self.profile, calibration=None).source()
        self.assertEqual((original.region.width, scale), (150, 1.0))

    def test_source_selection_is_explicit(self):
        screen, scale, identifier = replace(self.profile, mode="screen").source()
        self.assertIsInstance(screen, Screen)
        self.assertEqual((screen.region, scale, identifier),
                         (self.calibration.region, 1.25, self.calibration.identity))
        replace(self.calibration, size=(1920, 1080)).save(self.profile.calibration)
        with self.assertRaisesRegex(ValueError, "尺寸"):
            self.profile.source()

    def test_reject_bad_areas_parameters_and_path_collisions(self):
        for changes in [dict(mode="screen", calibration=None), dict(manifest=None), dict(areas=()),
                        dict(areas=self.profile.areas * 2), dict(radius=float("nan")), dict(corridor=2),
                        dict(progress=self.profile.route)]:
            with self.assertRaises(ValueError):
                replace(self.profile, **changes)
        with self.assertRaises(ValueError):
            self.profile.save(self.profile.route)
        self.profile.save(self.path)
        bad = json.loads(self.path.read_text(encoding="utf-8"))
        bad["areas"][0]["rows"] = True
        self.path.write_text(json.dumps(bad))
        with self.assertRaises(ValueError):
            Profile.load(self.path)
