import json
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np

from roco_guide.demo import draw_marker
from roco_guide.marker import player_candidates
from roco_guide.minimap.dataset import load_dataset
from roco_guide.minimap.demo import write_demo
from roco_guide.resources import cache_areas, cache_tiles
from roco_guide.tiles import TileRegion
from visual_agent.capabilities.perception.frame import Frame


class ResourceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.region = TileRegion("G", 8, 4, -5, 2, 1)
        self.data = cv2.imencode(".png", np.full((256, 256, 3), 100, np.uint8))[1].tobytes()

    @patch("roco_guide.resources._download")
    def test_offline_and_resume(self, fetch):
        report = cache_tiles(self.root, self.region)
        self.assertEqual(len(report["missing"]), 2)
        fetch.assert_not_called()
        fetch.side_effect = [self.data, OSError("断开"), self.data]
        with self.assertRaises(OSError):
            cache_tiles(self.root, self.region, download=True)
        retry = cache_tiles(self.root, self.region, download=True)
        self.assertEqual((retry["cached"], retry["downloaded"]), (1, 1))
        self.assertTrue(cache_tiles(self.root, self.region, download=True)["ready"])
        self.assertEqual(fetch.call_count, 3)
        self.assertTrue(fetch.call_args.args[0].endswith("/tiles-G/8/tile-5_-5.png"))

    @patch("roco_guide.resources._download", return_value=b"not png")
    def test_bad_response_and_corrupt_cache(self, fetch):
        region = TileRegion("B1", 8, 4, -5, 1, 1)
        with self.assertRaises(ValueError):
            cache_tiles(self.root, region, download=True)
        self.assertFalse(list(self.root.rglob("*.png")))
        path = self.root / "tiles-B1/8/tile-4_-5.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"bad")
        report = cache_tiles(self.root, region, download=True)
        self.assertFalse(report["ready"])
        self.assertEqual(report["invalid"], ["tiles-B1/8/tile-4_-5.png"])
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(path.read_bytes(), b"bad")

    def test_directory_in_cache_reported_without_skipping_other_tiles(self):
        (self.root / "tiles-G/8/tile-4_-5.png").mkdir(parents=True)
        report = cache_tiles(self.root, self.region)
        self.assertEqual(report["invalid"], ["tiles-G/8/tile-4_-5.png"])
        self.assertEqual(report["missing"], ["tiles-G/8/tile-5_-5.png"])

    @patch("roco_guide.resources._download")
    def test_scan_deduplicates_overlapping_areas_offline(self, fetch):
        areas = (self.region, TileRegion("G", 8, 5, -5, 2, 1), TileRegion("B1", 8, 5, -5, 1, 1))
        updates = []
        report = cache_areas(self.root, areas, progress=lambda n, total: updates.append((n, total)))
        self.assertEqual(len(report["missing"]), 4)
        self.assertEqual(updates, [(i, 4) for i in range(5)])
        fetch.assert_not_called()

    @patch("roco_guide.resources._download")
    def test_validate_all_areas_before_first_download(self, fetch):
        for bad in (TileRegion("X", 8, 0, 0, 1, 1), TileRegion("G", 8, 0, 0, 16, 16)):
            with self.assertRaises(ValueError):
                cache_areas(self.root, (self.region, bad), download=True)
        fetch.assert_not_called()

    @patch("roco_guide.resources._download")
    def test_cancel_during_transfer_and_resume(self, fetch):
        fetch.return_value = self.data
        with self.assertRaises(CancelledError):
            cache_areas(self.root, (self.region,), download=True, cancelled=lambda: fetch.call_count == 2)
        report = cache_tiles(self.root, self.region, download=True)
        self.assertEqual((report["cached"], report["downloaded"]), (1, 1))
        self.assertTrue(report["ready"])

    @patch("roco_guide.resources._download")
    def test_download_respects_confirmed_list_when_cache_changes(self, fetch):
        fetch.return_value = self.data
        approved = frozenset({"tiles-G/8/tile-5_-5.png"})
        report = cache_areas(self.root, (self.region,), download=True, approved=approved)
        self.assertEqual(report["missing"], ["tiles-G/8/tile-4_-5.png"])
        self.assertEqual(report["downloaded"], 1)
        fetch.assert_called_once()

    @patch("roco_guide.resources.read_tile", side_effect=PermissionError)
    def test_unreadable_tile_does_not_abort_scan(self, read):
        path = self.root / "tiles-G/8/tile-4_-5.png"
        path.parent.mkdir(parents=True)
        path.write_bytes(self.data)
        report = cache_tiles(self.root, self.region)
        self.assertEqual(len(report["invalid"]), 1)
        self.assertEqual(len(report["missing"]), 1)

    def test_marker_inside_amber_terrain(self):
        image = np.zeros((540, 960, 3), np.uint8)
        cv2.circle(image, (480, 270), 60, (26, 142, 231), -1)
        draw_marker(image, (480, 270), 0)
        candidates = player_candidates(Frame.from_image(image, source="test"))
        self.assertEqual(len(candidates), 1)
        self.assertAlmostEqual(candidates[0][0], 480, delta=3)

    def test_reference_sequence_has_no_synthetic_navigation_labels(self):
        path = self.root / "sample.png"
        path.write_bytes(self.data)
        with self.assertRaises(ValueError):
            write_demo(self.root, reference=path)
        atlas = np.full((512, 768, 3), 100, np.uint8)
        path.write_bytes(cv2.imencode(".png", atlas)[1].tobytes())
        manifest = write_demo(self.root, scale=1.25, reference=path)
        dataset = load_dataset(manifest)
        self.assertEqual(dataset.seed, dataset.labels[0].point)
        self.assertIsNone(dataset.goal)
        self.assertEqual(len(dataset.labels), 47)
        self.assertEqual(sum(label.point is None for label in dataset.labels), 6)
        self.assertFalse(any("expected" in item for item in json.loads(manifest.read_text())["frames"]))
