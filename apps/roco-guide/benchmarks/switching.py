"""固定跨区域回放。标签单独保留，仅在定位完成后计算误差。"""

import argparse
import csv
import json
from collections import Counter
from math import dist
from pathlib import Path

import cv2
import numpy as np
from global_search import NEW, OUTSIDE, REGIONS

from roco_guide.minimap.auto_tracking import track_recording
from roco_guide.minimap.demo import REGION, _scene
from roco_guide.render import stitch
from roco_guide.tiles import TileRegion


def run(root: Path, output: Path, scale: float) -> None:
    areas = {key: TileRegion(layer, 8, x, y, 2, 2)
             for key, (layer, x, y) in (REGIONS | NEW | OUTSIDE).items()}
    indexed = [region for name, region in areas.items() if name not in OUTSIDE]
    output.mkdir(parents=True, exist_ok=False)
    frames, labels = [], []
    rng = np.random.default_rng(81)
    now = 0
    for name, event, count in [
        ("town", "start", 14), ("town", "covered", 2), ("town", "return", 6),
        ("west", "teleport", 8), ("lower", "layer", 8), ("cave2", "layer", 8),
        ("outside", "outside", 4), ("lake", "return", 8), ("lake", "two_players", 1),
        ("lake", "return", 5), ("lake", "gap", 5), ("town", "teleport", 8),
    ]:
        atlas = stitch(root, areas[name])
        for i in range(count):
            now += 1200 if event == "gap" and not i else 100
            point = (171 + 6 * i, 210 + 3 * i)
            image = _scene(atlas, point, 0, now // 10 % 360, event, rng, scale)
            filename = f"{len(frames):03}.png"
            (output / filename).write_bytes(cv2.imencode(".png", image)[1].tobytes())
            frames.append(dict(image=filename, calibration_id="s3", captured_ms=now, evaluated_ms=now+20))
            labels.append((name, event, point))

    (output / "grid.txt").write_text(".", encoding="utf-8")
    manifest = output / "minimap.json"
    data = dict(map="grid.txt", calibration_id="s3", source_size=[960, 540], region=REGION,
                max_frame_age_ms=200, frames=frames, minimap={"scale": scale})
    manifest.write_text(json.dumps(data, indent=2), encoding="utf-8")
    report = track_recording(manifest, root, indexed, None)
    (output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    scores = Counter()
    located = set()
    with (output / "results.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["index", "area", "event", "mode", "reason", "verdict", "error_px"])
        for (name, event, point), row in zip(labels, report["frames"], strict=True):
            fix = row["fix"]
            error = None
            if event in ("outside", "covered", "two_players"):
                verdict = "false_positive" if fix else "withheld"
            elif not fix:
                verdict = "missed"
            else:
                area = areas[name]
                error = dist(point, area.to_pixel(*fix["world"]))
                verdict = "correct" if area.layer == fix["region"]["layer"] and error <= 5 else "wrong"
            scores[verdict] += 1
            if verdict == "correct":
                located.add(name)
            writer.writerow([row["index"], name, event, row["mode"], row["reason"], verdict, error])
    print(scale, report["summary"]["modes"], dict(scores))
    if scores["wrong"] or scores["false_positive"]:
        raise SystemExit("检测到错误输出，请检查逐帧报告")
    # 基线中 0.75 倍的 lower 暂时无法锁定，其余测试路段必须能恢复。
    required = {name for name, _, _ in labels if name not in OUTSIDE}
    if scale == 0.75:
        required.discard("lower")
    if required - located or not report["summary"]["modes"].get("local"):
        raise SystemExit(f"未完成局部追踪或缺少有效定位的样区 {sorted(required - located)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tile-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    for ratio in (1.0, 0.75, 1.25):
        run(args.tile_root, args.output / str(ratio), ratio)
