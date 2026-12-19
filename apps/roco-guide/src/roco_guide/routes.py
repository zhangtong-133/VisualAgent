"""离线解析两类地图路线，保留原始节点序号和无法连接的原因。"""

from dataclasses import asdict, dataclass
from math import isfinite
from pathlib import Path

from visual_agent.application.replay.manifest import read_manifest

from .tiles import TileRegion


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    layer: str
    id: str | None = None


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


def _index_points(path: Path) -> tuple[dict[str, Point], set[str]]:
    points = {}
    duplicates = set()
    for category, entries in read_manifest(path).items():
        if entries is None:
            continue
        if not isinstance(entries, list):
            raise ValueError(f"点位分类 {category} 必须是数组或 null")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("point"), dict):
                raise ValueError(f"分类 {category} 的点位格式错误")
            key = _text(entry.get("id"), "点位 id")
            coord = entry["point"]
            point = Point(
                _coordinate(coord.get("lng"), f"{key}.lng"),
                _coordinate(coord.get("lat"), f"{key}.lat"),
                _text(entry.get("layer"), f"{key}.layer"), key,
            )
            # 跨分类重名也算冲突，索引只保留可唯一定位的 ID。
            if key in points or key in duplicates:
                duplicates.add(key)
                points.pop(key, None)
            else:
                points[key] = point
    return points, duplicates


def _ordered_nodes(route: dict, nodes: list[dict]) -> list[dict]:
    if route.get("version") != "1.0":
        raise ValueError("只支持 LKMapTools 1.0 路线格式")
    if type(route.get("node_count")) is not int or route["node_count"] != len(nodes):
        raise ValueError("node_count 与实际节点数不符")
    orders = [node.get("order") for node in nodes]
    if any(type(i) is not int for i in orders) or sorted(orders) != list(range(len(nodes))):
        raise ValueError("order 须从 0 开始连续且不重复")
    return sorted(nodes, key=lambda node: node["order"])


def _resolve_id(node: dict, points: dict[str, Point], duplicates: set[str]) -> Point | str:
    key = _text(node.get("id"), "节点 id")
    if type(node.get("is_custom", False)) is not bool:
        raise ValueError("is_custom 必须是布尔值")
    if node.get("is_custom"):
        return "custom_point"
    if key in duplicates:
        return "duplicate_id"
    return points.get(key, "missing_id")


def _resolve_xy(node: dict, order: int) -> Point | str:
    x = _coordinate(node.get("x"), f"nodes[{order}].x")
    y = _coordinate(node.get("y"), f"nodes[{order}].y")
    key = node.get("pointId")
    if key is not None:
        key = _text(key, "pointId")
    if node.get("layer") in (None, ""):
        return "missing_layer"
    return Point(x, y, _text(node["layer"], "layer"), key)


def import_route(path: Path, points_path: Path | None = None, region: TileRegion | None = None) -> dict:
    route = read_manifest(path)
    nodes = route.get("nodes")
    if not isinstance(nodes, list) or not nodes or not all(isinstance(n, dict) for n in nodes):
        raise ValueError("nodes 必须是非空的节点对象数组")

    if points_path is not None:
        nodes = _ordered_nodes(route, nodes)
        points, duplicates = _index_points(points_path)
        name = _text(route.get("route_name"), "route_name")
        source = "LKMapTools"
        results = [(n.get("id"), _resolve_id(n, points, duplicates)) for n in nodes]
    else:
        if "node_count" in route or "route_name" in route:
            raise ValueError("LKMapTools 路线需要 --points 指定同版点位")
        name = _text(route.get("name"), "name")
        duplicates = set()
        source = "where-to-go"
        results = [(n.get("pointId"), _resolve_xy(n, i)) for i, n in enumerate(nodes)]
    closed = route.get("closed", False)
    if type(closed) is not bool:
        raise ValueError("closed 必须是布尔值")

    return {
        "name": name, "source": source, "source_closed": closed,
        "region": asdict(region) if region else None,
        "duplicate_ids": sorted(duplicates),
        **_split_route(results, region),
    }


def _split_route(
    nodes: list[tuple[str | None, Point | str]], region: TileRegion | None,
) -> dict:
    segments = []
    breaks = []
    previous = None
    resolved = projected = 0
    for order, (key, point) in enumerate(nodes):
        if isinstance(point, str):
            breaks.append({"order": order, "reason": point, "id": key})
            previous = None
            continue

        # 断点后即使回到原图层也另起一段，避免跨过未知节点。重复经过同一点则保留。
        if previous is None or previous != point.layer:
            if previous is not None:
                breaks.append({"order": order, "reason": "layer_change", "from": previous, "to": point.layer})
            segments.append({"layer": point.layer, "nodes": []})
        previous = point.layer
        pixel = None
        if region and region.layer == point.layer:
            xy = region.to_pixel(point.x, point.y)
            if region.contains(*xy):
                pixel = list(xy)
                projected += 1
        segments[-1]["nodes"].append({
            "order": order, "id": point.id, "x": point.x, "y": point.y, "pixel": pixel,
        })
        resolved += 1

    return {
        "summary": {"nodes": len(nodes), "resolved": resolved, "projected": projected,
                    "segments": len(segments), "breaks": len(breaks)},
        "breaks": breaks, "segments": segments,
    }
