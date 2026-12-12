"""生成可复现的测试场景，不依赖桌面、图片文件或网络。"""

import cv2
import numpy as np

from .sources import Image


def demo_images(*, rotated: bool = False) -> tuple[Image, Image]:
    """640×360 的场景中放置一张 160×120 的识别卡，中心固定在 (400, 180)。"""
    target = np.full((120, 160, 3), (238, 245, 249), dtype=np.uint8)
    blue = (124, 63, 23)
    cv2.rectangle(target, (0, 0), (159, 27), blue, -1)
    cv2.putText(target, "STATION 07", (12, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    # 固定种子生成分散的标记，让特征匹配能找到分布在不同位置的角点。
    rng = np.random.default_rng(7)
    for x, y in rng.integers((14, 40), (146, 106), size=(48, 2)):
        cv2.circle(target, (int(x), int(y)), 3, blue, -1)

    frame = np.full((360, 640, 3), (209, 221, 227), dtype=np.uint8)
    frame[120:240, 320:480] = target
    # 遮挡一角使最佳分数低于 1，可以通过调节阈值观察漏检。
    cv2.rectangle(frame, (438, 194), (479, 239), (135, 166, 187), -1)
    if rotated:
        matrix = cv2.getRotationMatrix2D((400, 180), 20, 1.15)
        frame = cv2.warpAffine(frame, matrix, (640, 360), borderMode=cv2.BORDER_REPLICATE)
    return frame, target


def navigation_images(
    rows: tuple[str, ...], *, position: tuple[int, int] = (0, 0),
    destination: tuple[int, int] | None = None, side: int = 40,
) -> tuple[Image, Image, Image]:
    """生成地图和两个独立标记。到达时同格并排显示，避免一个标记盖住另一个。"""
    if destination is None:
        destination = (len(rows[0]) - 1, 0)
    arrived = position == destination
    if side < 24 or (arrived and side < 50):
        raise ValueError("演示栅格容纳不下位置标记")
    frame = np.full((len(rows) * side, len(rows[0]) * side, 3), 240, dtype=np.uint8)
    for y, row in enumerate(rows):
        for x, tile in enumerate(row):
            if tile == "#":
                frame[y * side:(y + 1) * side, x * side:(x + 1) * side] = 65

    start = np.full((24, 24, 3), 240, dtype=np.uint8)
    goal = start.copy()
    cv2.circle(start, (12, 12), 8, (175, 87, 20), -1)
    cv2.drawMarker(goal, (12, 12), (35, 70, 190), cv2.MARKER_CROSS, 18, 3)
    for (x, y), marker, offset in ((position, start, -13), (destination, goal, 13)):
        left = x * side + (side - 24) // 2 + (offset if arrived else 0)
        top = y * side + (side - 24) // 2
        frame[top:top + 24, left:left + 24] = marker
    return frame, start, goal
