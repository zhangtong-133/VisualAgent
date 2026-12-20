import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roco_guide.follow import RouteFollower
from roco_guide.progress import open_progress
from roco_guide.routes import load_route


class FollowTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "progress.db"

    def route(self, *nodes, closed=False):
        path = Path(self.enterContext(TemporaryDirectory())) / "route.json"
        data = {"name": "路线", "closed": closed,
                "nodes": [dict(x=x, y=y, layer=layer) for x, y, layer in nodes]}
        path.write_text(json.dumps(data))
        return load_route(path)

    def reach(self, follower, point, layer="G"):
        self.assertEqual(follower.update(point, layer).status, "confirming")
        return follower.update(point, layer)

    def test_crossing_off_route_and_return(self):
        follower = RouteFollower(self.route((0, 0, "G"), (40, 40, "G"), (0, 40, "G"), (40, 0, "G")))
        self.assertEqual(self.reach(follower, (0, 0)).next_order, 1)
        middle = follower.update((20, 20), "G")
        self.assertEqual(middle.offset, (20, 20))
        self.assertAlmostEqual(middle.deviation, 0)
        for point in [(40, 0), (60, 60)]:
            away = follower.update(point, "G")
            self.assertEqual(away.status, "off_route")
            self.assertEqual(away.next_order, 1)
            self.assertIsNone(away.offset)
        self.assertEqual(follower.update((25, 25), "G").status, "following")
        self.assertEqual(self.reach(follower, (40, 40)).visited, 2)

    def test_loss_and_wrong_layer_cancel_confirmation(self):
        follower = RouteFollower(self.route((10, 20, "G"), (10, 20, "B1")))
        follower.update((10, 20), "G")
        self.assertEqual(follower.update(None, None).status, "paused")
        self.assertEqual(self.reach(follower, (10, 20)).visited, 1)
        wait = follower.update((10, 20), "G")
        self.assertEqual(wait.status, "waiting_layer")
        self.assertIsNone(wait.distance)
        self.assertIsNone(wait.offset)
        follower.update((10, 20), "B1")
        follower.update((10, 20), "G")
        done = self.reach(follower, (10, 20), "B1")
        self.assertEqual(done.status, "complete")
        self.assertEqual(follower.update(None, None).visited, 2)

    def test_missing_node_never_bridged(self):
        follower = RouteFollower(self.route((0, 0, "G"), (1, 2, None), (20, 0, "G")))
        self.reach(follower, (0, 0))
        for _ in range(3):
            result = follower.update((20, 0), "G")
            self.assertEqual((result.status, result.reason), ("blocked", "missing_layer"))
            self.assertEqual(result.visited, 1)

    def test_closed_route_requires_return_and_revisits_require_departure(self):
        follower = RouteFollower(self.route((0, 0, "G"), (0, 0, "G"), (20, 0, "G"), closed=True))
        self.reach(follower, (0, 0))
        for _ in range(4):
            self.assertEqual(follower.update((0, 0), "G").status, "waiting_departure")
        follower.update((5, 0), "G")
        self.reach(follower, (0, 0))
        self.assertEqual(self.reach(follower, (20, 0)).next_order, 0)
        done = self.reach(follower, (0, 0))
        self.assertEqual((done.status, done.visited, done.total), ("complete", 4, 4))

    def test_closed_route_with_explicit_return_finishes_at_last_node(self):
        follower = RouteFollower(self.route((0, 0, "G"), (20, 0, "G"), (0, 0, "G"), closed=True))
        self.reach(follower, (0, 0))
        self.assertEqual(self.reach(follower, (20, 0)).next_order, 2)
        done = self.reach(follower, (0, 0))
        self.assertEqual((done.status, done.total, done.reached_order), ("complete", 3, 2))

    def test_close_distinct_nodes_do_not_require_detour(self):
        follower = RouteFollower(self.route((0, 0, "G"), (1, 0, "G")))
        self.assertEqual(self.reach(follower, (0, 0)).visited, 1)
        for _ in range(3):
            self.assertEqual(follower.update((0, 0), "G").visited, 1)
        self.assertEqual(self.reach(follower, (1, 0)).status, "complete")

    def test_interrupted_initialization_can_retry_without_empty_file(self):
        follower = RouteFollower(self.route((0, 0, "G")))
        with patch("roco_guide.progress.write_new", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt), open_progress(self.path, follower):
                self.fail()
        self.assertFalse(self.path.exists())
        with open_progress(self.path, follower):
            self.assertEqual(follower.visited, 0)

    def test_first_writer_wins_initialization_race(self):
        first = RouteFollower(self.route((0, 0, "G")))
        second = RouteFollower(self.route((5, 0, "G")))
        with open_progress(self.path, first) as save:
            self.reach(first, (0, 0))
            save()
        with patch.object(Path, "exists", return_value=False):
            with self.assertRaisesRegex(ValueError, "不一致"), open_progress(self.path, second):
                self.fail()
        with open_progress(self.path, first):
            self.assertEqual(first.visited, 1)

    def test_resume_duplicate_before_and_after_departure(self):
        route = self.route((0, 0, "G"), (0, 0, "G"))
        follower = RouteFollower(route)
        with open_progress(self.path, follower) as save:
            self.reach(follower, (0, 0))
            save()
        follower = RouteFollower(route)
        with open_progress(self.path, follower) as save:
            self.assertEqual(follower.update((0, 0), "G").status, "waiting_departure")
            follower.update((5, 0), "G")
            save()
            follower.update((0, 0), "G")
            save()
        with open_progress(self.path, follower) as save:
            self.assertEqual(self.reach(follower, (0, 0)).status, "complete")
            save()

    def test_closed_resume_and_concurrent_update(self):
        route = self.route((0, 0, "G"), (10, 0, "G"), closed=True)
        first, stale = RouteFollower(route), RouteFollower(route)
        with open_progress(self.path, first) as save, open_progress(self.path, stale) as other:
            for point in [(0, 0), (10, 0)]:
                self.reach(first, point)
                save()
            self.reach(stale, (0, 0))
            with self.assertRaisesRegex(ValueError, "其他回放"):
                other()
        with open_progress(self.path, stale) as save:
            self.assertEqual(stale.visited, 2)
            self.assertEqual(self.reach(stale, (0, 0)).status, "complete")
            save()

    def test_reject_changed_route_parameters_or_unknown_file(self):
        route = self.route((0, 0, "G"))
        self.path.write_bytes(b"unrelated")
        with self.assertRaisesRegex(ValueError, "无法读写"), open_progress(self.path, RouteFollower(route)):
            self.fail()
        self.assertEqual(self.path.read_bytes(), b"unrelated")
        self.path.unlink()
        with open_progress(self.path, RouteFollower(route)):
            pass
        for changed in [RouteFollower(self.route((1, 0, "G"))), RouteFollower(self.route((0, 0, "B1"))),
                        RouteFollower(route, radius=1), RouteFollower(route, corridor=15)]:
            with self.assertRaisesRegex(ValueError, "不一致"), open_progress(self.path, changed):
                self.fail()

    def test_reject_incompatible_version_and_impossible_state(self):
        route = self.route((0, 0, "G"), (1, 0, None), (5, 0, "G"))
        follower = RouteFollower(route)
        with open_progress(self.path, follower):
            pass
        for values in [(2, 0, 1), (1, 2, 1), (1, -1, 1), (1, 1, 0), (1, 1, 2)]:
            db = sqlite3.connect(self.path)
            with db:
                db.execute("UPDATE route_progress SET version=?, visited=?, departed=?", values)
            db.close()
            with self.assertRaises(ValueError), open_progress(self.path, follower):
                self.fail()

    def test_invalid_thresholds_and_radius_boundary(self):
        route = self.route((0, 0, "G"))
        for radius, corridor in [(0, 12), (2, 2), (2, float("inf")), (float("nan"), 3)]:
            with self.assertRaises(ValueError):
                RouteFollower(route, radius=radius, corridor=corridor)
        follower = RouteFollower(route)
        self.assertEqual(follower.update((3, 4), "G").distance, 5)
        self.assertEqual(self.reach(follower, (2, 0)).status, "complete")
