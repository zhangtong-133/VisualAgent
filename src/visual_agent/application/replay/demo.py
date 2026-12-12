"""把合成样本写入调用方的临时目录，演示和用户清单走相同的解码与计时路径。"""

import json
from pathlib import Path

import cv2

from visual_agent.capabilities.perception.demo import navigation_images
from visual_agent.capabilities.perception.frame import Image


def write_demo(root: Path) -> Path:
    rows = ("..#..", "..#..", ".....")
    (root / "map.txt").write_text("\n".join(rows), encoding="utf-8")
    first, start, goal = navigation_images(rows, side=56)
    second, _, _ = navigation_images(rows, position=(1, 0), side=56)
    arrived, _, _ = navigation_images(rows, position=(4, 0), side=56)
    occluded = first.copy()
    occluded[:56, :56] = 240
    duplicate = first.copy()
    duplicate[:56, 56:112] = first[:56, :56]

    def save(name: str, image: Image) -> str:
        path = root / (name + ".png")
        path.write_bytes(cv2.imencode(".png", image)[1].tobytes())
        return path.name

    frames = []

    def add(name, image, position=None, *, age=20, calibration="demo"):
        captured = len(frames) * 1000
        frames.append({
            "image": save(name, image), "calibration_id": calibration,
            "captured_ms": captured, "evaluated_ms": captured + age,
            "expected": {"start": position, "goal": (4, 0)} if position is not None else None,
        })

    add("first", first, (0, 0))
    add("occluded", occluded)
    add("duplicate", duplicate)
    add("stale", second, age=201)
    add("other-map", second, calibration="other")
    add("resumed", second, (1, 0))
    add("arrived", arrived, (4, 0))
    manifest = root / "replay.json"
    manifest.write_text(json.dumps({
        "map": "map.txt", "calibration_id": "demo", "source_size": [first.shape[1], first.shape[0]],
        "start_template": save("start", start), "goal_template": save("goal", goal),
        "max_frame_age_ms": 200, "frames": frames,
    }), encoding="utf-8")
    return manifest
