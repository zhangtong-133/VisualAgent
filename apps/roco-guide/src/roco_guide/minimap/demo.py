"""合成可复现的移动、遮挡和跳变。位置直接来自生成变换，不用任何待测算法反算。"""

import json
from pathlib import Path

import cv2
import numpy as np

from visual_agent.capabilities.perception.sources import read_image

from ..demo import draw_marker, terrain

SIDE = 192
REGION = (744, 24, SIDE, SIDE)
GOAL = (12, 6)
START = (210, 150)


def _atlas(seed: int) -> np.ndarray:
    image = terrain(seed)
    # 模拟水岸和道路交叉。这里有长轮廓，但可重复识别的角点较少。
    image[48:252, 360:680] = (182, 194, 178)
    cv2.ellipse(image, (505, 139), (101, 76), 24, 0, 360, (116, 170, 121), -1)
    cv2.line(image, (365, 92), (628, 238), (214, 226, 238), 6)
    cv2.line(image, (465, 55), (372, 237), (195, 222, 249), 7)
    # 两处相同的地标用来排除“在一个候选块上成功就输出坐标”的实现。
    image[40:260, 700:920] = image[280:500, 40:260]
    return image


def _scene(atlas: np.ndarray, point: tuple[int, int], rotation: float, heading: float,
           kind: str, rng: np.random.Generator, scale: float = 1.0) -> np.ndarray:
    center = SIDE // 2
    matrix = cv2.getRotationMatrix2D(point, rotation, 1 / scale)
    matrix[:, 2] += center - np.array(point)
    tile = cv2.warpAffine(atlas, matrix, (SIDE, SIDE))
    if kind == "flat":
        tile[:] = 145
    elif kind == "dim":
        tile = cv2.convertScaleAbs(tile, alpha=0.7, beta=18)
    elif kind == "noise":
        noise = rng.normal(0, 10, tile.shape)
        tile = np.clip(tile + noise, 0, 255).astype(np.uint8)
    cv2.circle(tile, (center, center), 92, (144, 144, 144), 3)
    cv2.circle(tile, (54, 53), 6, (250, 250, 250), -1)
    draw_marker(tile, (center, center), heading)
    if kind == "covered":
        tile[:] = 0
    if kind == "two_players":
        draw_marker(tile, (142, 84), 50)

    image = np.full((540, 960, 3), 42, np.uint8)
    x, y, w, h = REGION
    roi = image[y:y + h, x:x + w]
    mask = np.zeros((SIDE, SIDE), np.uint8)
    cv2.circle(mask, (center, center), 94, 255, -1)
    cv2.copyTo(tile, mask, roi)
    return image


def write_demo(root: Path, seed: int = 42, scale: float = 1.0, *, reference: Path | None = None) -> Path:
    if not 0.75 <= scale <= 1.25:
        raise ValueError("合成路线支持的底图比例为 0.75 到 1.25")
    atlas = _atlas(seed) if reference is None else read_image(reference)
    height, width = atlas.shape[:2]
    if reference is not None and min(height, width) < 384:
        raise ValueError("底图短边至少需要 384 像素，以容纳移动、旋转及缩放")

    def project(point):
        if reference is None:
            return point
        # 同一底图的各比例使用相同轨迹，预留最大缩放下圆形视野的边距。
        x, y = point
        return (128 + round((x - 150) * (width - 257) / 600),
                128 + round((y - 150) * (height - 257) / 240))

    rng = np.random.default_rng(seed)
    (root / "reference.png").write_bytes(cv2.imencode(".png", atlas)[1].tobytes())
    rows = ["........#......."] * 5 + ["................"] * 4
    if reference is not None:
        rows = ["."]  # 回放协议要求栅格，真实底图未标注通行性，不评估路线提示。
    (root / "grid.txt").write_text("\n".join(rows), encoding="utf-8")
    frames = []

    def add(point, scene="move", *, angle=0, dt=100, valid=True):
        point = project(point)
        i = len(frames)
        captured = frames[-1]["captured_ms"] + dt if frames else 0
        image = _scene(atlas, point, angle, i * 37 % 360, scene, rng, scale)
        name = f"{i:03}.png"
        if scene == "jpeg":
            name = f"{i:03}.jpg"
            encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 72])[1]
        else:
            encoded = cv2.imencode(".png", image)[1]
        (root / name).write_bytes(encoded.tobytes())
        frames.append({
            "image": name, "scene": scene, "captured_ms": captured,
            "evaluated_ms": captured + (300 if scene == "stale" else 25),
            "calibration_id": "other" if scene == "layer" else "field-a",
            "position": point if valid else None,
        })
        if reference is None:
            cell = (point[0] // 60, point[1] // 60)
            frames[-1]["expected"] = {"start": cell, "goal": GOAL} if valid else None

    add(START, "start")
    for _ in range(3):
        add(START, "turn")
    for x in (220, 230, 250, 260, 270):
        add((x, 150))
    for kind in ("dim", "noise", "jpeg"):
        add((270, 150), kind)
    add((270, 150), "covered", valid=False)
    add((270, 150), "flat", valid=False)
    for x in (270, 280, 290):
        add((x, 150), "return")
    for x in (310, 320, 330):
        add((x, 150), "rotating_map", angle=18)
    add((330, 150), "two_players", valid=False)
    add((330, 150))
    add((340, 150))
    for x in (350, 370, 380, 390, 400, 410, 430, 440, 450, 460, 470):
        add((x, 150), "shore" if reference is None else "move")
    for x in (630, 640, 650):
        add((x, 390), "teleport")
    add((650, 390), "stale", valid=False)
    add((650, 390), "layer", valid=False)
    # 只有合成地形刻意植入重复地标，真实样区用遮挡代替。
    add((150, 390), "duplicate" if reference is None else "covered", valid=False)
    for x in (670, 680, 690):
        add((x, 390), "return")
    add((710, 390), "gap", dt=1200)
    for x in (730, 740, 750):
        add((x, 390), "finish")

    path = root / "minimap.json"
    config = {"reference": "reference.png", "scale": scale, "seed": project(START), "tolerance_px": 5}
    if reference is None:
        config["goal"] = GOAL
    path.write_text(json.dumps({
        "map": "grid.txt", "source_size": [960, 540], "region": REGION,
        "calibration_id": "field-a", "max_frame_age_ms": 200,
        "minimap": config,
        "frames": frames,
    }, indent=2), encoding="utf-8")
    return path
