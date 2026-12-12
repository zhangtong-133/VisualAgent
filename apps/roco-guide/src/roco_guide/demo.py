"""合成地图只用于测试几何关系，不包含游戏截图、资源或真实道路信息。"""

import json
from pathlib import Path

import cv2
import numpy as np

from visual_agent.capabilities.perception.frame import Image
from visual_agent.capabilities.perception.models import BoundingBox

BOUNDS = BoundingBox(270, 180, 420, 180)
GOAL = (5, 1)
ROWS = ("...#...", "...#...", ".......")


def terrain(seed: int = 42) -> Image:
    rng = np.random.default_rng(seed)
    image = np.full((540, 960, 3), (198, 224, 229), np.uint8)
    for x, y, radius in rng.integers((0, 0, 3), (960, 540, 19), size=(450, 3)):
        color = tuple(int(v) for v in rng.integers(0, 200, size=3))
        cv2.circle(image, (int(x), int(y)), int(radius), color, -1)
    return image


def draw_marker(image: Image, center: tuple[int, int], angle: float) -> None:
    """双色凹多边形模拟方向变化，便于测试时明确知道标记位置。"""
    shape = np.float32([[-10, 0], [7, -7], [4, 0], [7, 7]])
    rotation = cv2.getRotationMatrix2D((0, 0), angle, 1)[:, :2]
    points = np.rint(shape @ rotation.T + center).astype(np.int32)
    cv2.polylines(image, [points], True, (255, 255, 255), 4)
    cv2.fillConvexPoly(image, points[:3], (26, 142, 231))
    cv2.fillConvexPoly(image, points[[0, 2, 3]], (48, 185, 254))


def write_demo(directory: Path) -> None:
    def save(name: str, image: Image) -> str:
        (directory / name).write_bytes(cv2.imencode(".png", image)[1].tobytes())
        return name

    reference = terrain()
    save("reference.png", reference)
    (directory / "grid.txt").write_text("\n".join(ROWS), encoding="utf-8")
    frames = []

    def add(cell=None, *, zoom=1.0, angle=0, duplicate=False, other_map=False):
        i = len(frames)
        transform = cv2.getRotationMatrix2D((480, 270), 0, zoom)
        transform[:, 2] += (i * 4, i * 2)
        pixels = cv2.warpAffine(terrain(7) if other_map else reference, transform, (960, 540))
        if cell is not None:
            x, y = cell
            point = transform @ (300 + 60 * x, 210 + 60 * y, 1)
            draw_marker(pixels, tuple(np.rint(point).astype(int)), angle)
        if duplicate:
            draw_marker(pixels, (520, 260), 0)
        frames.append({
            "image": save(f"{i}.png", pixels), "calibration_id": "demo",
            "captured_ms": i * 100, "evaluated_ms": i * 100 + 25,
            "expected": {"start": cell, "goal": GOAL} if cell and not (duplicate or other_map) else None,
        })

    add((1, 1))
    add((2, 1), zoom=1.2, angle=90)
    add()
    add((2, 1), duplicate=True)
    add((1, 1), other_map=True)
    add((2, 2), zoom=0.9, angle=45)
    add(GOAL, angle=180)
    (directory / "replay.json").write_text(json.dumps({
        "map": "grid.txt", "source_size": [960, 540], "calibration_id": "demo",
        "max_frame_age_ms": 200, "frames": frames,
    }, indent=2), encoding="utf-8")
