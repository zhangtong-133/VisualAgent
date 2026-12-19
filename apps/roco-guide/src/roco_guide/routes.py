"""离线解析两类地图路线，保留原始节点序号和无法连接的原因。"""

from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path

from visual_agent.application.replay.manifest import read_manifest

from .route_model import BreakReason, InvalidPoint, Point, Route, RouteBreak, RouteNode, RouteSegment
from .tiles import TileRegion


@dataclass
class PointIndex:
    entries: dict[str, Point | BreakReason] = field(default_factory=dict)
    duplicates: set[str] = field(default_factory=set)
    invalid: list[InvalidPoint] = field(default_factory=list)


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须是非空字符串")
    return value.strip()


def _coordinate(value: object, field: str) -> float:
    if type(value) in (int, float, str):
        try:
            result = float(value)
            if isfinite(result):
                return result
        except (ValueError, OverflowError):
            pass
    raise ValueError(f"{field} 必须是有限数值")


def _index_points(path: Path) -> PointIndex:
    index = PointIndex()
    for category, entries in read_manifest(path).items():
        if entries is None:
            continue
        if not isinstance(entries, list):
            raise ValueError(f"点位分类 {category} 必须是数组或 null")
        for offset, entry in enumerate(entries):
            key = None
            try:
                if not isinstance(entry, dict):
                    raise ValueError("点位必须是对象")
                key = _text(entry.get("id"), "点位 id")
                layer = _text(entry.get("layer"), f"{key}.layer")
                coord = entry.get("point")
                if not isinstance(coord, dict):
                    raise ValueError("缺少 point 坐标对象")
                value = Point(_coordinate(coord.get("lng"), f"{key}.lng"),
                              _coordinate(coord.get("lat"), f"{key}.lat"), layer, key)
            except ValueError as error:
                index.invalid.append(InvalidPoint(category, offset, key, str(error)))
                if key is None:
                    continue
                layer = entry.get("layer")
                value = (BreakReason.MISSING_LAYER if not isinstance(layer, str) or not layer.strip()
                         else BreakReason.INVALID_POINT)

            # 坏记录也占用 ID。不能因另一条同名记录可用就忽略冲突。
            if key in index.entries:
                index.duplicates.add(key)
                value = BreakReason.DUPLICATE_ID
            index.entries[key] = value
    return index


def _ordered_nodes(route: dict, nodes: list[dict]) -> list[dict]:
    if route.get("version") != "1.0":
        raise ValueError("只支持 LKMapTools 1.0 路线格式")
    if type(route.get("node_count")) is not int or route["node_count"] != len(nodes):
        raise ValueError("node_count 与实际节点数不符")
    if any(type(node.get("order")) is not int for node in nodes):
        raise ValueError("order 必须是整数")
    ordered = sorted(nodes, key=lambda node: node["order"])
    if any(node["order"] != i for i, node in enumerate(ordered)):
        raise ValueError("order 须从 0 开始连续且不重复")
    return ordered


def _resolve_id(node: dict, index: PointIndex) -> Point | RouteBreak:
    key = _text(node.get("id"), "节点 id")
    if type(node.get("is_custom", False)) is not bool:
        raise ValueError("is_custom 必须是布尔值")
    if node.get("is_custom"):
        return RouteBreak(node["order"], BreakReason.CUSTOM_POINT, key)
    value = index.entries.get(key, BreakReason.MISSING_ID)
    if isinstance(value, BreakReason):
        return RouteBreak(node["order"], value, key)
    return value


def _resolve_xy(node: dict, order: int) -> Point | RouteBreak:
    x = _coordinate(node.get("x"), f"nodes[{order}].x")
    y = _coordinate(node.get("y"), f"nodes[{order}].y")
    key = node.get("pointId")
    if key is not None:
        key = _text(key, "pointId")
    layer = node.get("layer")
    if layer is None or (isinstance(layer, str) and not layer.strip()):
        return RouteBreak(order, BreakReason.MISSING_LAYER, key)
    return Point(x, y, _text(layer, "layer"), key)


def import_route(path: Path, points_path: Path | None = None, region: TileRegion | None = None) -> dict:
    """保留原有字典接口，内部处理和绘图使用 load_route。"""
    return load_route(path, points_path, region).to_dict()


def load_route(path: Path, points_path: Path | None = None, region: TileRegion | None = None) -> Route:
    route = read_manifest(path)
    nodes = route.get("nodes")
    if not isinstance(nodes, list) or not nodes or not all(isinstance(n, dict) for n in nodes):
        raise ValueError("nodes 必须是非空的节点对象数组")
    closed = route.get("closed", False)
    if type(closed) is not bool:
        raise ValueError("closed 必须是布尔值")

    if points_path is not None:
        nodes = _ordered_nodes(route, nodes)
        index = _index_points(points_path)
        name = _text(route.get("route_name"), "route_name")
        result = Route(name, "LKMapTools", closed, region, sorted(index.duplicates), index.invalid)
        resolved = [_resolve_id(node, index) for node in nodes]
    else:
        if "node_count" in route or "route_name" in route:
            raise ValueError("LKMapTools 路线需要 --points 指定同版点位")
        name = _text(route.get("name"), "name")
        result = Route(name, "where-to-go", closed, region, [], [])
        resolved = [_resolve_xy(node, i) for i, node in enumerate(nodes)]
    _split_route(result, resolved)
    return result


def _split_route(route: Route, nodes: list[Point | RouteBreak]) -> None:
    region = route.region
    previous = None
    for order, point in enumerate(nodes):
        if isinstance(point, RouteBreak):
            route.breaks.append(point)
            previous = None
            continue

        # 断点后即使回到原图层也另起一段，重复经过同一点则保留。
        if previous != point.layer:
            if previous is not None:
                route.breaks.append(RouteBreak(order, BreakReason.LAYER_CHANGE,
                                               from_layer=previous, to_layer=point.layer))
            route.segments.append(RouteSegment(point.layer))
        previous = point.layer
        pixel = None
        if region and region.layer == point.layer:
            xy = region.to_pixel(point.x, point.y)
            if region.contains(*xy):
                pixel = xy
        route.segments[-1].nodes.append(RouteNode(order, point, pixel))

    # 闭环边指向原始序号 0。端点缺失时沿用已有断点，不用最近的有效节点代替。
    first, last = nodes[0], nodes[-1]
    if route.source_closed and isinstance(first, Point) and isinstance(last, Point):
        if first.layer != last.layer:
            route.breaks.append(RouteBreak(0, BreakReason.LAYER_CHANGE,
                                           from_layer=last.layer, to_layer=first.layer))
