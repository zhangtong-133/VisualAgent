"""按原始节点序号投影到地图预览。裁剪只影响显示，不改变路线。"""

from dataclasses import dataclass, field
from math import floor

from .map_preview import CELL, viewport
from .route_model import BreakReason, Point, Route
from .tiles import TILE_SIZE, TileRegion

REASONS = {
    BreakReason.MISSING_ID: "缺少点位",
    BreakReason.DUPLICATE_ID: "点位重复",
    BreakReason.CUSTOM_POINT: "自定义点",
    BreakReason.INVALID_POINT: "无效点位",
    BreakReason.MISSING_LAYER: "缺少图层",
    BreakReason.LAYER_CHANGE: "切换图层",
}


def destinations(route: Route) -> list[tuple[str, Point | None]]:
    """保留无法定位的节点，避免后续序号错位。"""
    points = {n.order: n.point for segment in route.segments for n in segment.nodes}
    gaps = {b.order: REASONS[b.reason] for b in route.breaks}
    rows = []
    for order in range(route.summary["nodes"]):
        point = points.get(order)
        layer = point.layer if point else "断点"
        rows.append((f"#{order}   {layer}   {gaps.get(order, '')}".rstrip(), point))
    return rows


def focus(point: Point, zoom: int) -> TileRegion:
    if point.layer not in {"G", "B1", "B2"}:
        raise ValueError(f"BWIKI S3 不支持图层 {point.layer}")
    grid = TileRegion(point.layer, zoom, 0, 0, 1, 1)
    x, y = grid.to_pixel(point.x, point.y)
    return viewport(TileRegion(point.layer, zoom, floor(x / TILE_SIZE), floor(y / TILE_SIZE), 1, 1))


Pixel = tuple[float, float]


def _clip(a: Pixel, b: Pixel, width: int, height: int):
    # 参数方程 a + t(b-a)，依次与横纵两个可见区间求交。
    start, end = 0.0, 1.0
    for origin, target, limit in zip(a, b, (width, height)):
        delta = target - origin
        if not delta:
            if not 0 <= origin < limit:
                return None
            continue
        near, far = sorted((-origin / delta, (limit - origin) / delta))
        start, end = max(start, near), min(end, far)
        if start >= end:
            return None
    return tuple(x + t * (y - x) for t in (start, end) for x, y in zip(a, b))


@dataclass
class Overlay:
    lines: list[tuple] = field(default_factory=list)
    markers: list[tuple[int, Pixel, str]] = field(default_factory=list)


def project(route: Route, view: TileRegion) -> Overlay:
    result = Overlay()
    for segment in route.segments:
        if segment.layer != view.layer:
            continue
        positions = []
        for i, node in enumerate(segment.nodes):
            x, y = view.to_pixel(node.point.x, node.point.y)
            if max(abs(x), abs(y)) > 2**32 * TILE_SIZE:
                raise ValueError("路线点超出瓦片坐标范围")
            pos = (x / TILE_SIZE * CELL, y / TILE_SIZE * CELL)
            positions.append(pos)
            if view.contains(x, y):
                role = "start" if i == 0 else "end" if i == len(segment.nodes) - 1 else "via"
                result.markers.append((node.order, pos, role))
        if route.can_close:
            positions.append(positions[0])
        # 先取原始相邻对，再裁剪。不能跨断点、跨层或跳过视野外的中间节点连线。
        for a, b in zip(positions, positions[1:]):
            if a != b:
                line = _clip(a, b, view.columns * CELL, view.rows * CELL)
                if line:
                    result.lines.append(line)
    return result
