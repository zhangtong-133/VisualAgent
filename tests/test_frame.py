"""帧身份、坐标和时效检查在未安装视觉依赖时也能运行。"""

import json
import math
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

from visual_agent.capabilities.localization import GridMap, WorldModel, localize
from visual_agent.capabilities.perception.models import BoundingBox, FrameInfo, Observation


class FrameInfoTests(unittest.TestCase):
    def setUp(self):
        self.captured = datetime(2026, 1, 1, 8, tzinfo=timezone(timedelta(hours=8)))
        self.info = FrameInfo("screen", (800, 600), BoundingBox(100, 70, 300, 200), self.captured)
        self.grid = GridMap(("...", "..."))
        self.start = Observation(
            self.captured + timedelta(seconds=2), "start", self.info.size, "template",
            0.85, 1.0, BoundingBox(0, 0, 3, 3), frame=self.info,
        )
        self.goal = replace(self.start, target="goal", box=BoundingBox(280, 180, 20, 20))

    def test_nested_crop_keeps_origin_time_and_subpixel_precision(self):
        child = self.info.crop(BoundingBox(7, 11, 100, 80))
        self.assertEqual(child.region, BoundingBox(107, 81, 100, 80))
        self.assertEqual(child.to_source(2.5, 3.5), (109.5, 84.5))
        self.assertEqual(child.to_local(109.5, 84.5), (2.5, 3.5))
        self.assertEqual(child.frame_id, self.info.frame_id)
        self.assertEqual(child.captured_at, datetime(2026, 1, 1, tzinfo=UTC))
        self.assertIs(child.captured_at.tzinfo, UTC)
        self.assertEqual(child.source_size, self.info.source_size)

    def test_invalid_geometry_and_unzoned_times_are_rejected(self):
        for region in (
            BoundingBox(-1, 0, 1, 1), BoundingBox(0, 0, 0, 2), BoundingBox(299, 1, 2, 2),
            BoundingBox(1, 200, 2, 3), BoundingBox(False, 0, 1, 1),
        ):
            with self.subTest(region=region), self.assertRaises(ValueError):
                self.info.crop(region)
        with self.assertRaises(ValueError):
            replace(self.info, captured_at=datetime(2026, 1, 1))
        with self.assertRaises(ValueError):
            self.info.is_fresh(timedelta(seconds=5), now=datetime(2026, 1, 1))
        with self.assertRaises(ValueError):
            self.info.is_fresh(timedelta(seconds=-1))

    def test_local_coordinates_project_without_adding_screen_offset(self):
        world = localize(self.grid, self.start, self.goal)
        self.assertEqual((world.start, world.goal), ((0, 0), (2, 1)))
        self.assertIs(world.frame, self.info)
        output = json.loads(json.dumps(self.goal.to_dict()))
        self.assertEqual(output["source_box"], {"x": 380, "y": 250, "width": 20, "height": 20})
        self.assertEqual(output["frame"]["frame_id"], str(self.info.frame_id))
        self.assertEqual(output["frame"]["captured_at"], "2026-01-01T00:00:00+00:00")

    def test_same_size_is_not_evidence_of_a_common_frame(self):
        for change in (
            {"frame_id": uuid4()}, {"region": BoundingBox(101, 70, 300, 200)},
            {"source": "file"}, {"source_size": (801, 600)}, {"calibration_id": "v2"},
            {"captured_at": self.captured + timedelta(microseconds=1)},
        ):
            other = replace(self.goal, frame=replace(self.info, **change))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "同一帧"):
                localize(self.grid, self.start, other)

    def test_calibration_must_match_the_map(self):
        info = replace(self.info, calibration_id="v2")
        start, goal = replace(self.start, frame=info), replace(self.goal, frame=info)
        for version in ("v1", None):
            with self.assertRaisesRegex(ValueError, "标定"):
                localize(replace(self.grid, calibration_id=version), start, goal)
        world = localize(replace(self.grid, calibration_id="v2"), start, goal)
        self.assertEqual(world.frame.calibration_id, "v2")
        with self.assertRaisesRegex(ValueError, "标定"):
            WorldModel(self.grid, world.start, world.goal, frame=world.frame)

    def test_projection_stays_on_the_correct_side_of_a_fractional_boundary(self):
        info = self.info.crop(BoundingBox(1, 2, 8, 8))
        grid = GridMap(("......",) * 6)
        start = replace(self.start, frame=info, frame_size=info.size)
        goal = replace(self.goal, frame=info, frame_size=info.size, box=BoundingBox(6, 6, 2, 2))
        # 最接近分界线 40/6 的两个浮点值。先乘 6 再取整会把左侧的点舍入到右侧。
        right = 40 / 6
        left = math.nextafter(right, 0)
        world = localize(grid, start, replace(goal, projected_center=(left, right)))
        self.assertEqual(world.goal, (4, 5))

    def test_age_uses_capture_time_even_if_detection_just_finished(self):
        limit = timedelta(seconds=2)
        world = localize(self.grid, self.start, self.goal, max_age=limit, now=self.start.observed_at)
        self.assertEqual(world.goal, (2, 1))
        for delta in (timedelta(microseconds=-1), limit + timedelta(microseconds=1)):
            with self.assertRaisesRegex(RuntimeError, "过期"):
                localize(self.grid, self.start, self.goal, max_age=limit, now=self.captured + delta)
        # 离线数据默认允许历史帧，不依赖测试机时钟。
        self.assertEqual(localize(self.grid, self.start, self.goal), world)
