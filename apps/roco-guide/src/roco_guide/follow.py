"""按访问顺序跟随世界坐标路线，不推断两点之间的可通行性。"""

from dataclasses import dataclass
from math import dist, isfinite

from .route_model import BreakReason, Point, Route

type XY = tuple[float, float]


@dataclass(frozen=True)
class Progress:
    status: str
    visited: int
    total: int
    next_order: int | None = None
    reached_order: int | None = None
    target: Point | None = None
    distance: float | None = None
    deviation: float | None = None
    offset: XY | None = None
    reason: str | None = None


def _deviation(position: XY, start: XY, end: XY) -> float:
    """投影限制在当前线段内，走过终点后不能继续按延长线计算。"""
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = dist(start, end)
    if not length:
        return dist(position, end)
    ux, uy = dx / length, dy / length
    along = (position[0] - start[0]) * ux + (position[1] - start[1]) * uy
    along = max(0, min(along, length))
    return dist(position, (start[0] + along * ux, start[1] + along * uy))


class RouteFollower:
    def __init__(self, route: Route, *, radius: float = 2.0, corridor: float = 12.0):
        if not 0 < radius < corridor or not isfinite(corridor):
            raise ValueError("到达半径必须为正且小于有限的偏航阈值")
        self.radius = radius
        self.corridor = corridor
        self.source_closed = route.source_closed
        self.points = {n.order: n.point for segment in route.segments for n in segment.nodes}
        self.gaps = {b.order: b.reason for b in route.breaks if b.reason != BreakReason.LAYER_CHANGE}
        # 断点占用原序号。闭环若已显式返回起点，保留该次访问，不再追加一次。
        self.count = route.summary["nodes"]
        self.total = self.count
        if route.can_close:
            first, last = self.points[0], self.points[self.count - 1]
            if (first.x, first.y) != (last.x, last.y):
                self.total += 1
        self.visited = 0
        self.inside = False
        self.departed = True

    def _requires_departure(self, visited: int) -> bool:
        if not 0 < visited < self.total:
            return False
        previous = self.points.get(visited - 1)
        target = self.points.get(visited % self.count)
        return (previous is not None and target is not None and previous.layer == target.layer
                and (previous.x, previous.y) == (target.x, target.y))

    def restore(self, visited: int, departed: bool) -> None:
        """只恢复已确认的访问和离开事件，禁止越过不可解析的目标。"""
        if type(visited) is not int or not 0 <= visited <= min(self.gaps, default=self.total):
            raise ValueError("路线进度超出可达范围")
        if type(departed) is not bool or (not departed and not self._requires_departure(visited)):
            raise ValueError("路线进度中的离开状态无效")
        self.visited = visited
        self.departed = departed
        self.inside = False

    def _arrival_radius(self, order: int, target: Point) -> float:
        # 相邻采集点可能小于默认半径。两个到达圆之间留出间隔，避免驻足时误计两次。
        radius = self.radius
        for neighbour in (order - 1, order + 1):
            if self.total > self.count:
                neighbour %= self.count
            point = self.points.get(neighbour)
            if point and point.layer == target.layer:
                spacing = dist((point.x, point.y), (target.x, target.y))
                if spacing > 0:
                    radius = min(radius, spacing * 0.45)
        return radius

    def update(self, position: XY | None, layer: str | None) -> Progress:
        if self.visited == self.total:
            return Progress("complete", self.visited, self.total)
        order = self.visited % self.count
        if order in self.gaps:
            return Progress("blocked", self.visited, self.total, order, reason=self.gaps[order].value)
        target = self.points[order]
        previous = self.points.get(self.visited - 1)
        if position is None or not all(map(isfinite, position)):
            self.inside = False
            return Progress("paused", self.visited, self.total, order, reason="no_fix")
        if layer != target.layer:
            self.inside = False
            return Progress("waiting_layer", self.visited, self.total, order, target=target)

        end = target.x, target.y
        distance = dist(position, end)
        if not isfinite(distance):
            raise ValueError("路线距离超出范围")
        deviation = None
        if previous and previous.layer == layer:
            start = previous.x, previous.y
            deviation = _deviation(position, start, end)
            if not self.departed:
                self.departed = dist(position, start) > self.radius
                if not self.departed:
                    return Progress("waiting_departure", self.visited, self.total, order,
                                    target=target, distance=distance)
        if distance <= self._arrival_radius(order, target):
            # 每一帧最多确认一个目标。交叉路口也只检查当前序号，不搜索最近的后续节点。
            if not self.inside:
                self.inside = True
                return Progress("confirming", self.visited, self.total, order, target=target, distance=distance)
            self.inside = False
            self.visited += 1
            if self.visited == self.total:
                return Progress("complete", self.visited, self.total, reached_order=order)
            next_order = self.visited % self.count
            # 同坐标的连续访问需要离开后重返，跨层同坐标则由图层区分。
            self.departed = not self._requires_departure(self.visited)
            return Progress("reached", self.visited, self.total, next_order, reached_order=order)

        self.inside = False
        if deviation is not None and deviation > self.corridor:
            return Progress("off_route", self.visited, self.total, order, target=target,
                            distance=distance, deviation=deviation)
        offset = end[0] - position[0], end[1] - position[1]
        return Progress("following", self.visited, self.total, order, target=target,
                        distance=distance, deviation=deviation, offset=offset)
