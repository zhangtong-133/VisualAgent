"""用同一批合成截图比较全图和地图区域。每五帧特意安排一次重复图标和一次遮挡。"""

import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from visual_agent.application.replay.manifest import load_recording
from visual_agent.application.replay.runner import replay
from visual_agent.capabilities.perception.demo import navigation_images
from visual_agent.capabilities.perception.models import BoundingBox


def make_recording(root: Path):
    rows = ("...", ".#.", "...")
    (root / "grid.txt").write_text("\n".join(rows), encoding="utf-8")
    _, start, goal = navigation_images(rows)
    for name, marker in (("start", start), ("goal", goal)):
        (root / f"{name}.png").write_bytes(cv2.imencode(".png", marker)[1].tobytes())

    # 选择两种视图中都投影到相同栅格的位置，单独观察搜索范围和外部干扰的影响。
    xs, ys = (376, 640, 904), (210, 360, 510)
    positions = ((0, 0), (0, 1), (1, 2), (2, 0), (2, 1))
    frames = []
    for index in range(50):
        x, y = positions[(index // 5) % len(positions)]
        case = index % 5
        scene = np.full((720, 1280, 3), 215, dtype=np.uint8)
        scene[180:540, 320:960] = 240
        scene[300:420, 534:746] = 65
        scene[498:522, 892:916] = goal
        if case != 4:
            scene[ys[y] - 12:ys[y] + 12, xs[x] - 12:xs[x] + 12] = start
        if case >= 3:
            scene[60:84, 60:84] = start
        image = root / f"{index}.png"
        image.write_bytes(cv2.imencode(".png", scene)[1].tobytes())
        frames.append({
            "image": image.name, "calibration_id": "sample",
            "captured_ms": index * 100, "evaluated_ms": index * 100 + 20,
            "expected": {"start": [x, y], "goal": [2, 2]} if case != 4 else None,
        })

    path = root / "replay.json"
    path.write_text(json.dumps({
        "map": "grid.txt", "calibration_id": "sample", "source_size": [1280, 720],
        "start_template": "start.png", "goal_template": "goal.png",
        "max_frame_age_ms": 200, "frames": frames,
    }), encoding="utf-8")
    return load_recording(path)


def main():
    with TemporaryDirectory() as directory:
        recording = make_recording(Path(directory))
        results = {}
        for name, region in (("full", None), ("crop", BoundingBox(320, 180, 640, 360))):
            view = replace(recording, region=region)
            replay(replace(view, frames=view.frames[:1]))
            results[name] = replay(view)["summary"]
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
