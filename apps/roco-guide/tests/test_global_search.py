"""多样区冷启动、跨层歧义和离线命令。"""

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np

from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox
from roco_guide.cli import main
from roco_guide.minimap.auto_tracking import AutoTracker
from roco_guide.minimap.demo import REGION, SIDE, _atlas, _scene
from roco_guide.minimap.global_search import GlobalFix, GlobalIndex
from roco_guide.minimap.matching import Match
from roco_guide.tiles import TileRegion


class GlobalSearchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ground = TileRegion("G", 8, -2, 1, 2, 2)
        self.lower = TileRegion("B1", 8, 2, -1, 2, 2)
        self.a = _atlas(22)[:512, :512]
        self.b = _atlas(73)[:512, :512]
        self.save(self.ground, self.a)
        self.save(self.lower, self.b)

    def save(self, region, image):
        for x in range(region.columns):
            folder = self.root / region.layer / str(region.zoom) / str(region.left + x)
            folder.mkdir(parents=True, exist_ok=True)
            for y in range(region.rows):
                tile = image[y*256:y*256+256, x*256:x*256+256]
                (folder / f"{region.top + y}.png").write_bytes(cv2.imencode(".png", tile)[1].tobytes())

    def scene(self, image, point=(210, 150), kind="move"):
        return _scene(image, point, 0, 45, kind, np.random.default_rng(7))

    def view(self, *args, **kwargs):
        return Frame.from_image(self.scene(*args, **kwargs)).crop(BoundingBox(*REGION))

    def test_same_index_switches_layer_and_rejects_invalid_views(self):
        index = GlobalIndex(self.root, [self.ground, self.lower], SIDE, 1)
        for atlas, region in [(self.a, self.ground), (self.b, self.lower), (self.a, self.ground)]:
            fix = index.locate(self.view(atlas))
            self.assertEqual(fix.region, region)
            np.testing.assert_allclose(fix.world, region.to_world(210, 150), atol=1)
        for kind in ("covered", "two_players"):
            self.assertIsNone(index.locate(self.view(self.a, kind=kind)).world)
        other = Frame.from_image(self.scene(self.a), calibration_id="other").crop(BoundingBox(*REGION))
        self.assertEqual(index.locate(other).reason, "calibration_mismatch")
        with self.assertRaises(ValueError):
            index.locate(Frame.from_image(self.a))

    def test_middle_candidate_cannot_merge_conflicting_extremes(self):
        index = GlobalIndex(self.root, [self.ground] * 70, SIDE, 1)
        self.assertEqual(len(index.maps), 1)
        candidates = [(0, Match("orb", (x, 150), inliers=count))
                      for x, count in [(210, 100), (205, 70), (215, 80)]]
        with patch("roco_guide.minimap.global_search.orb_candidates", return_value=candidates):
            self.assertEqual(index.locate(self.view(self.a)).reason, "ambiguous_regions")

    def test_identical_maps_on_different_layers_or_at_distance_are_rejected(self):
        for region in [TileRegion("B1", 8, -2, 1, 2, 2), TileRegion("G", 8, 2, 1, 2, 2)]:
            self.save(region, self.a)
            index = GlobalIndex(self.root, [self.ground, region], SIDE, 1)
            self.assertEqual(index.locate(self.view(self.a)).reason, "ambiguous_regions")

    def test_overlapping_regions_merge_by_world_location(self):
        image = _atlas(25)[:512, :768]
        second = TileRegion("G", 8, -1, 1, 2, 2)
        self.save(self.ground, image)
        self.save(second, image[:, 256:])
        fix = GlobalIndex(self.root, [self.ground, second], SIDE, 1).locate(self.view(image, (365, 320)))
        np.testing.assert_allclose(fix.world, self.ground.to_world(365, 320), atol=1)

    def sample(self, image, ms, kind="move"):
        at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(milliseconds=ms)
        return Frame.from_image(self.scene(image, kind=kind), captured_at=at).crop(BoundingBox(*REGION))

    def test_auto_switching_requires_two_consistent_global_fixes(self):
        index = GlobalIndex(self.root, [self.ground, self.lower], SIDE, 1)
        tracker = AutoTracker(index)
        self.assertEqual(tracker.locate(self.sample(self.a, 0)).reason, "confirming")
        self.assertEqual(tracker.locate(self.sample(self.a, 100)).fix.region, self.ground)
        with patch.object(index, "search_validated", side_effect=AssertionError("不应全局搜索")):
            self.assertEqual(tracker.locate(self.sample(self.a, 200)).mode, "local")
        for ms, image in [(300, self.b), (400, self.a), (500, self.b)]:
            result = tracker.locate(self.sample(image, ms))
            self.assertEqual(result.reason, "confirming")
            self.assertIsNone(result.fix)
        self.assertEqual(tracker.locate(self.sample(self.b, 600)).fix.region, self.lower)
        self.assertEqual(tracker.locate(self.sample(self.b, 700)).mode, "local")
        self.assertEqual(tracker.locate(self.sample(self.b, 800, "covered")).mode, "paused")
        self.assertIsNone(tracker.locate(self.sample(self.b, 900)).fix)
        self.assertEqual(tracker.locate(self.sample(self.b, 900)).reason, "out_of_order")
        self.assertIsNone(tracker.locate(self.sample(self.b, 1000)).fix)
        self.assertIsNone(tracker.locate(self.sample(self.b, 1700)).fix)

    def test_invalid_clock_cannot_block_valid_frames_or_restart(self):
        tracker = AutoTracker(GlobalIndex(self.root, [self.ground], SIDE, 1))
        tracker.locate(self.sample(self.a, 0))
        future = Frame.from_image(self.scene(self.a), captured_at=datetime(2026, 1, 2, tzinfo=UTC))
        self.assertEqual(tracker.locate(future).reason, "view_mismatch")
        self.assertEqual(tracker.locate(self.sample(self.a, 100)).reason, "confirming")
        self.assertIsNotNone(tracker.locate(self.sample(self.a, 200)).fix)
        tracker.reset()
        self.assertEqual(tracker.locate(self.sample(self.a, 0)).reason, "confirming")

    def test_periodic_global_check_rejects_conflict(self):
        tracker = AutoTracker(GlobalIndex(self.root, [self.ground], SIDE, 1))
        for ms in (0, 100, 600):
            tracker.locate(self.sample(self.a, ms))
        with patch.object(tracker.index, "search_validated", return_value=GlobalFix("ambiguous_regions")):
            result = tracker.locate(self.sample(self.a, 1100))
        self.assertEqual(result.reason, "ambiguous_regions")
        self.assertIsNone(tracker.anchor)
        self.assertIsNone(tracker.locate(self.sample(self.a, 1200)).fix)

    def test_track_cli_stale_frame_clears_anchor(self):
        (self.root / "frame.png").write_bytes(cv2.imencode(".png", self.scene(self.a))[1].tobytes())
        (self.root / "grid.txt").write_text(".")
        frames = [dict(image="frame.png", calibration_id="a", captured_ms=t,
                       evaluated_ms=t + (90 if t == 300 else 1)) for t in range(0, 600, 100)]
        manifest = self.root / "recording.json"
        manifest.write_text(json.dumps(dict(map="grid.txt", source_size=[960, 540], region=REGION,
                                            calibration_id="a", max_frame_age_ms=50, frames=frames)))
        with redirect_stdout(StringIO()) as stdout:
            status = main(["track-global", "--manifest", str(manifest), "--tile-root", str(self.root),
                           "--zoom", "8", "--area", "G", "-2", "1", "2", "2"])
        self.assertEqual(status, 0)
        rows = json.loads(stdout.getvalue())["frames"]
        self.assertEqual([row["mode"] for row in rows], ["global", "global", "local", "paused", "global", "global"])
        self.assertEqual(rows[3]["reason"], "stale_frame")
        self.assertEqual(rows[4]["reason"], "confirming")
        self.assertIsNone(rows[4]["fix"])

    def test_simulated_cli_reports_missing_frames_without_using_desktop(self):
        (self.root / "grid.txt").write_text(".")
        manifest = self.root / "recording.json"
        sample = dict(image="missing.png", calibration_id="a", captured_ms=0, evaluated_ms=1)
        manifest.write_text(json.dumps(dict(map="grid.txt", source_size=[960, 540], region=REGION,
                                            calibration_id="a", max_frame_age_ms=500, frames=[sample])))
        with redirect_stdout(StringIO()) as stdout:
            status = main(["track-global", "--simulate", "--manifest", str(manifest),
                           "--tile-root", str(self.root), "--zoom", "8", "--area", "G", "-2", "1", "2", "2"])
        self.assertEqual(status, 0)
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["summary"]["input"], "simulation")
        self.assertEqual(report["frames"][0]["reason"], "image_unavailable")
        self.assertEqual(report["summary"]["located"], 0)

    def test_cli_follow_uses_confirmed_world_positions_only(self):
        (self.root / "frame.png").write_bytes(cv2.imencode(".png", self.scene(self.a))[1].tobytes())
        (self.root / "grid.txt").write_text(".")
        frames = [dict(image="frame.png", calibration_id="a", captured_ms=t, evaluated_ms=t+1)
                  for t in (0, 100, 200)]
        manifest = self.root / "recording.json"
        manifest.write_text(json.dumps(dict(map="grid.txt", source_size=[960, 540], region=REGION,
                                            calibration_id="a", max_frame_age_ms=50, frames=frames)))
        x, y = self.ground.to_world(210, 150)
        route = self.root / "route.json"
        route.write_text(json.dumps(dict(name="test", nodes=[dict(x=x, y=y, layer="G")])))
        args = ["track-global", "--manifest", str(manifest), "--tile-root", str(self.root),
                "--zoom", "8", "--area", "G", "-2", "1", "2", "2", "--route", str(route)]
        with redirect_stdout(StringIO()) as stdout:
            status = main(args)
        self.assertEqual(status, 0)
        report = json.loads(stdout.getvalue())
        self.assertEqual([row["progress"]["status"] for row in report["frames"]],
                         ["paused", "confirming", "complete"])
        self.assertEqual(report["summary"]["progress"]["visited"], 1)
        self.assertNotIn("start_visited", report["summary"])

        output = self.root / "导航.html"
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(main([*args, "--navigation", str(output)]), 0)
        self.assertEqual(json.loads(stdout.getvalue())["summary"]["navigation"], str(output))
        html = output.read_text(encoding="utf-8")
        data = json.loads(html.split('<script id="data" type="application/json">')[1].split("</script>")[0])
        self.assertEqual(data["areas"][0]["nodes"], [[0, 210, 150]])
        self.assertIsNone(data["frames"][0]["pixel"])
        self.assertEqual(data["frames"][-1]["reached"], 0)
        self.assertEqual(data["frames"][-1]["status"], "complete")
        with redirect_stderr(StringIO()):
            self.assertEqual(main([*args, "--navigation", str(output), "--progress", str(self.root / "x.db")]), 2)
        self.assertFalse((self.root / "x.db").exists())
        self.assertEqual(html, output.read_text(encoding="utf-8"))

        # 模拟整段回放尚未返回就退出，已到达的目标仍应写入，重启后不重复发事件。
        args.extend(["--progress", str(self.root / "run.db")])
        with patch("visual_agent.application.replay.runner.Report.result", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                main(args)
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(main(args), 0)
        resumed = json.loads(stdout.getvalue())
        self.assertEqual(resumed["summary"]["start_visited"], 1)
        for row in resumed["frames"]:
            self.assertEqual(row["progress"]["status"], "complete")
            self.assertIsNone(row["progress"]["reached_order"])

    def test_cli_and_unknown_region(self):
        image = self.root / "帧.png"
        image.write_bytes(cv2.imencode(".png", self.scene(self.b))[1].tobytes())
        args = ["locate-global", "--image", str(image), "--tile-root", str(self.root),
                "--zoom", "8", "--region", *map(str, REGION), "--area", "G", "-2", "1", "2", "2"]
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(main(args), 0)
        self.assertIsNone(json.loads(stdout.getvalue())["world"])
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(main(args + ["--area", "B1", "2", "-1", "2", "2"]), 0)
        self.assertEqual(json.loads(stdout.getvalue())["region"]["layer"], "B1")
