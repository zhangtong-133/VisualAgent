"""按原分辨率拼接本地瓦片，按图层和连续路段叠加节点。"""

from pathlib import Path

import cv2
import numpy as np

from visual_agent.capabilities.perception.sources import read_image

from .output import write_new
from .route_model import Route, RouteNode
from .tiles import TILE_SIZE, TileRegion

# 单张 BGR 底图最多 48 MiB，PNG 编码期间还要保留压缩缓冲区。
MAX_TILES = 256
INK = (52, 34, 19)
ROUTE = (64, 202, 255)
START = (152, 224, 38)
END = (96, 94, 255)


def stitch(root: Path, region: TileRegion) -> np.ndarray:
    if region.columns * region.rows > MAX_TILES:
        raise ValueError(f"单次最多拼接 {MAX_TILES} 张瓦片，请缩小样区")
    if not all(c.isalnum() or c in "-_" for c in region.layer):
        raise ValueError("图层目录仅支持字母、数字、下划线和连字符")
    folder = root / region.layer / str(region.zoom)
    image = np.empty((region.rows * TILE_SIZE, region.columns * TILE_SIZE, 3), np.uint8)
    for row in range(region.rows):
        for column in range(region.columns):
            path = folder / str(region.left + column) / f"{region.top + row}.png"
            tile = read_image(path)
            if tile.shape[:2] != (TILE_SIZE, TILE_SIZE):
                raise ValueError(f"瓦片尺寸应为 {TILE_SIZE}×{TILE_SIZE}，文件 {path}")
            x, y = column * TILE_SIZE, row * TILE_SIZE
            image[y:y + TILE_SIZE, x:x + TILE_SIZE] = tile
    return image


def _position(node: RouteNode, width: int, height: int) -> tuple[int, int] | None:
    if node.pixel is None:
        return None
    x, y = node.pixel
    # 右下边界内的亚像素坐标取整后仍应落在画布内。
    return min(round(x), width - 1), min(round(y), height - 1)


def _marker(image: np.ndarray, center: tuple[int, int], order: int, color: tuple[int, int, int]) -> None:
    cv2.circle(image, center, 8, INK, -1, cv2.LINE_AA)
    cv2.circle(image, center, 5, color, -1, cv2.LINE_AA)
    label = str(order)
    font = cv2.FONT_HERSHEY_SIMPLEX
    (w, h), _ = cv2.getTextSize(label, font, 0.52, 1)
    x, y = center
    left = x + 11 if x + w + 15 < image.shape[1] else x - w - 11
    baseline = max(h + 4, min(y + h // 2, image.shape[0] - 6))
    for thickness, text_color in [(4, INK), (1, (255, 255, 255))]:
        cv2.putText(image, label, (left, baseline), font, 0.52, text_color, thickness, cv2.LINE_AA)


def draw_route(image: np.ndarray, route: Route) -> int:
    """原地绘制，返回可见连线数。线只表示访问顺序，不证明可通行。"""
    height, width = image.shape[:2]
    region = route.region
    if region is None or (width, height) != (region.columns * TILE_SIZE, region.rows * TILE_SIZE):
        raise ValueError("路线投影区域与底图尺寸不匹配")
    markers = []
    lines = 0
    for segment in route.segments:
        if segment.layer != region.layer:
            continue
        positions = [_position(node, width, height) for node in segment.nodes]
        if route.can_close:
            positions.append(positions[0])
        # 必须先取相邻对再判断可见性，否则会把离开画布后返回的两个点错误连接。
        for a, b in zip(positions, positions[1:]):
            if a is None or b is None or a == b:
                continue
            cv2.line(image, a, b, INK, 7, cv2.LINE_AA)
            cv2.line(image, a, b, ROUTE, 3, cv2.LINE_AA)
            lines += 1
        for i, node in enumerate(segment.nodes):
            if positions[i] is not None:
                color = START if i == 0 else END if i == len(segment.nodes) - 1 else ROUTE
                markers.append((positions[i], node.order, color))
    for position, order, color in markers:
        _marker(image, position, order, color)
    return lines


def render_map(root: Path, region: TileRegion, output: Path, route: Route | None = None) -> dict:
    if output.suffix.lower() != ".png":
        raise ValueError("底图输出须为 .png 文件")
    if route is not None and route.region != region:
        raise ValueError("路线投影与拼图区域不一致")
    image = stitch(root, region)
    result = {"output": str(output), "width": image.shape[1], "height": image.shape[0]}
    if route is not None:
        result.update(summary=route.summary, lines=draw_route(image, route), can_close=route.can_close)
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise ValueError("无法编码 PNG 底图")
    write_new(output, encoded.tobytes())
    return result
