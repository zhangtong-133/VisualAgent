"""定位和路径规划的核心规则不依赖视觉库。"""

import unittest
from collections import deque
from dataclasses import replace
from datetime import UTC, datetime
from itertools import product

from visual_agent.capabilities.localization import Cell, GridMap, WorldModel, grid_cell, localize
from visual_agent.capabilities.perception.models import BoundingBox, Observation
from visual_agent.capabilities.planning import plan_route


class LocalizationTests(unittest.TestCase):
    def setUp(self):
        self.grid = GridMap(("...", "..."))
        self.start = Observation(
            datetime.now(UTC), "start", (10, 8), "template", 0.85, 1.0, BoundingBox(0, 0, 1, 1),
        )

    def test_half_pixels_and_exact_grid_boundaries(self):
        # x 中心为 3.5，位于第二列。y 中心恰好为 4，归下方一行。
        goal = replace(self.start, box=BoundingBox(2, 3, 3, 2))
        world = localize(self.grid, self.start, goal)
        self.assertEqual((world.start, world.goal), ((0, 0), (1, 1)))
        corner = replace(goal, box=BoundingBox(9, 7, 1, 1))
        self.assertEqual(localize(self.grid, self.start, corner).goal, (2, 1))

    def test_reference_map_pixels_use_the_declared_bounds(self):
        bounds = BoundingBox(100, 20, 60, 30)
        self.assertEqual(grid_cell(self.grid, bounds, (100, 20)), (0, 0))
        self.assertEqual(grid_cell(self.grid, bounds, (119.999, 35)), (0, 1))
        self.assertEqual(grid_cell(self.grid, bounds, (120, 35)), (1, 1))
        for point in ((99, 20), (160, 20), (100, 50), (float("nan"), 25)):
            self.assertIsNone(grid_cell(self.grid, bounds, point))
        with self.assertRaises(ValueError):
            grid_cell(self.grid, BoundingBox(100, 20, 1, 1), (100, 20))

    def test_missing_detection_never_defaults_to_origin(self):
        miss = replace(self.start, box=None, score=0.1, reason="below_threshold")
        world = localize(self.grid, miss, self.start)
        self.assertIsNone(world.start)
        self.assertEqual(plan_route(world).reason, "start_not_found")

    def test_distinct_markers_in_one_cell_still_mean_arrival(self):
        goal = replace(self.start, target="goal", box=BoundingBox(2, 1, 1, 1))
        route = plan_route(localize(self.grid, self.start, goal))
        self.assertEqual((route.path, route.cost, route.reason), (((0, 0),), 0, None))

    def test_nested_boxes_are_not_independent_markers(self):
        inner = replace(self.start, box=BoundingBox(1, 1, 2, 2))
        outer = replace(self.start, box=BoundingBox(0, 0, 4, 4))
        for start, goal in ((inner, outer), (outer, inner), (inner, inner)):
            world = localize(self.grid, start, goal)
            self.assertEqual((world.start, world.goal), (None, None))
            self.assertEqual(plan_route(world).reason, "ambiguous_markers")

    def test_reject_inconsistent_geometry(self):
        for other in (
            replace(self.start, frame_size=(20, 8)),
            replace(self.start, box=BoundingBox(-1, 2, 4, 4)),
            replace(self.start, box=BoundingBox(0, 0, 0, 1)),
            replace(self.start, box=BoundingBox(9, 7, 2, 1)),
        ):
            with self.assertRaises(ValueError):
                localize(self.grid, self.start, other)
        tiny = replace(self.start, frame_size=(2, 2))
        with self.assertRaises(ValueError):
            localize(self.grid, tiny, tiny)


def _breadth_first(cells: set[Cell], start: Cell) -> dict[Cell, int]:
    """独立按层扩展，作为最少步数的对照，不复用 A* 的邻居判断。"""
    distance = {start: 0}
    queue = deque([start])
    while queue:
        x, y = queue.popleft()
        for a, b in cells:
            if (a, b) not in distance and abs(a - x) + abs(b - y) == 1:
                distance[a, b] = distance[x, y] + 1
                queue.append((a, b))
    return distance


class PlanningTests(unittest.TestCase):
    def test_invalid_maps_and_coordinates(self):
        for rows in ((), ("",), ("..", "."), ("..", " ."), "##"):
            with self.assertRaises(ValueError):
                GridMap(rows)
        for cell in ((True, 1), (0.5, 1), (0,), "00"):
            with self.assertRaises(ValueError):
                WorldModel(GridMap(("..",)), cell, (0, 0))

    def test_invalid_endpoints_and_unreachable_are_distinct(self):
        grid = GridMap((".#", "#."))
        for start, goal, reason in (
            (None, (0, 0), "start_not_found"),
            ((0, 0), None, "goal_not_found"),
            ((-1, 0), (1, 1), "start_out_of_bounds"),
            ((0, 0), (0, 2), "goal_out_of_bounds"),
            ((1, 0), (1, 0), "start_blocked"),
            ((0, 0), (0, 1), "goal_blocked"),
            ((0, 0), (1, 1), "unreachable"),
        ):
            route = plan_route(WorldModel(grid, start, goal))
            self.assertEqual((route.found, route.path, route.cost, route.reason), (False, (), None, reason))

    def test_equal_cost_paths_are_deterministic(self):
        world = WorldModel(GridMap(("...", ".#.", "...")), (0, 1), (2, 1))
        route = plan_route(world)
        self.assertEqual(route.cost, 4)
        self.assertEqual(plan_route(world), route)

    def test_all_three_by_three_maps_against_breadth_first_search(self):
        for layout in product(".#", repeat=9):
            grid = GridMap(tuple("".join(layout[i:i + 3]) for i in (0, 3, 6)))
            free = {(i % 3, i // 3) for i, tile in enumerate(layout) if tile == "."}
            for start in free:
                distances = _breadth_first(free, start)
                for goal in free:
                    world = WorldModel(grid, start, goal)
                    route = plan_route(world)
                    self.assertEqual(route.cost, distances.get(goal), world)
                    if goal not in distances:
                        self.assertEqual(route.reason, "unreachable", world)
                        continue
                    self.assertEqual((route.path[0], route.path[-1]), (start, goal), world)
                    self.assertTrue(free.issuperset(route.path), world)
                    for (a, b), (x, y) in zip(route.path, route.path[1:]):
                        self.assertEqual(abs(a - x) + abs(b - y), 1, world)
