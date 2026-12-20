"""将离线回放转换为独立的导航页面，底图每个样区只保存一份。"""

import json
from base64 import b64encode
from importlib.resources import files
from pathlib import Path

import cv2

from .follow import RouteFollower
from .output import write_new
from .render import stitch
from .tiles import TileRegion


def visible_nodes(region: TileRegion, follower: RouteFollower) -> list:
    nodes = []
    for order, point in follower.points.items():
        if point.layer != region.layer:
            continue
        pixel = region.to_pixel(point.x, point.y)
        if region.contains(*pixel):
            nodes.append([order, *pixel])
    return nodes


def _area(root: Path, region: TileRegion, follower: RouteFollower) -> dict:
    image = stitch(root, region)
    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise ValueError("无法编码导航底图")
    return {
        "layer": region.layer,
        "origin": region.to_pixel(0, 0),
        "size": [image.shape[1], image.shape[0]],
        "label": f"{region.layer} · ({region.left}, {region.top})",
        "image": b64encode(encoded).decode("ascii"),
        "nodes": visible_nodes(region, follower),
    }


def _frames(report: dict, regions: list[TileRegion]) -> list[dict]:
    result = []
    area = 0
    for row in report["frames"]:
        progress = row["progress"]
        fix = row["fix"]
        world = pixel = None
        if fix:
            region = TileRegion(**fix["region"])
            area = regions.index(region)
            world = fix["world"]
            pixel = region.to_pixel(*world)
        # 丢失定位只沿用视口，不沿用位置。保留每帧视口，使倒放和拖动结果一致。
        result.append({
            "area": area, "pixel": pixel, "world": world, "mode": row["mode"],
            "status": progress["status"], "visited": progress["visited"],
            "next": progress["next_order"], "distance": progress["distance"],
            "deviation": progress["deviation"], "reached": progress["reached_order"],
        })
    return result


def export_navigation(path: Path, root: Path, regions: list[TileRegion], follower: RouteFollower,
                      report: dict) -> None:
    regions = list(dict.fromkeys(regions))
    data = {
        "areas": [_area(root, region, follower) for region in regions],
        "targets": {i: [point.layer, point.x, point.y] for i, point in follower.points.items()},
        "count": follower.count, "total": follower.total,
        "frames": _frames(report, regions),
    }
    template = files(__package__).joinpath("navigation.html").read_text(encoding="utf-8")
    # 图层名称可能来自外部路线，不能让它闭合页面中的 JSON 脚本标签。
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    write_new(path, template.replace("__NAV_DATA__", payload).encode("utf-8"))
