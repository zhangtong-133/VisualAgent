"""四方向、单位步长的 A* 路径规划。"""

from dataclasses import dataclass
from heapq import heappop, heappush

from visual_agent.capabilities.localization import Cell, GridMap, WorldModel


@dataclass(frozen=True, slots=True)
class Route:
    path: tuple[Cell, ...] = ()
    reason: str | None = None

    @property
    def found(self) -> bool:
        return bool(self.path)

    @property
    def cost(self) -> int | None:
        # 路径包含起点。已经到达时只有一个格子，代价为零。
        return len(self.path) - 1 if self.found else None


def _distance(a: Cell, b: Cell) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _reconstruct(parent: dict[Cell, Cell], goal: Cell) -> Route:
    # 搜索时只保存前驱，在确定最短路后回溯一次。
    path = [goal]
    while path[-1] in parent:
        path.append(parent[path[-1]])
    return Route(tuple(reversed(path)))


def _search(grid: GridMap, start: Cell, goal: Cell) -> Route:
    distance = _distance(start, goal)
    # 优先取预计总代价最小的格子，同分时优先靠近终点，再按坐标打破平局。
    frontier = [(distance, distance, start)]
    steps = {start: 0}
    parent: dict[Cell, Cell] = {}
    while frontier:
        total, remaining, current = heappop(frontier)
        # 找到更短路线时直接入堆，旧条目在弹出时丢弃。
        if total - remaining != steps[current]:
            continue
        if current == goal:
            return _reconstruct(parent, goal)

        x, y = current
        next_cost = steps[current] + 1
        for neighbor in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if not grid.walkable(neighbor):
                continue
            if neighbor in steps and steps[neighbor] <= next_cost:
                continue
            steps[neighbor] = next_cost
            parent[neighbor] = current
            estimate = _distance(neighbor, goal)
            heappush(frontier, (next_cost + estimate, estimate, neighbor))
    return Route(reason="unreachable")


def plan_route(world: WorldModel) -> Route:
    """位置无效时保留具体原因，避免把定位失败误报为道路不连通。"""
    grid = world.grid
    if world.ambiguous_markers:
        return Route(reason="ambiguous_markers")
    if world.start is None:
        return Route(reason="start_not_found")
    if world.goal is None:
        return Route(reason="goal_not_found")
    for name, cell in (("start", world.start), ("goal", world.goal)):
        if not grid.contains(cell):
            return Route(reason=f"{name}_out_of_bounds")
        if not grid.walkable(cell):
            return Route(reason=f"{name}_blocked")
    return _search(grid, world.start, world.goal)
