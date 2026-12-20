"""未知位置单帧搜索对照。新样区参与检索，另留一个未入库样区检验拒判。"""

import argparse
import csv
from math import dist
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
from regions import REGIONS

from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox
from roco_guide.minimap.demo import REGION, SIDE, _scene
from roco_guide.minimap.global_search import GlobalIndex
from roco_guide.render import stitch
from roco_guide.resources import cache_tiles
from roco_guide.tiles import TileRegion

NEW = {"west": ("G", -2, 0), "south": ("G", -6, 2), "lower": ("B1", 0, 0)}
OUTSIDE = {"outside": ("G", -8, -4)}
SCENES = [
    ("move", (171, 210), 0),
    ("rotating_map", (267, 256), 18),
    ("noise", (321, 331), 0),
    ("covered", (238, 218), 0),
    ("two_players", (211, 283), 0),
]


def run(root: Path, output: Path, download: bool) -> None:
    areas = {key: TileRegion(layer, 8, x, y, 2, 2)
             for key, (layer, x, y) in (REGIONS | NEW | OUTSIDE).items()}
    for region in areas.values():
        status = cache_tiles(root, region, download=download)
        if not status["ready"]:
            raise ValueError(status)
    output.mkdir(parents=True, exist_ok=False)
    indexed = [value for key, value in areas.items() if key not in OUTSIDE]
    rng = np.random.default_rng(81)
    with (output / "results.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["area", "scale", "scene", "verdict", "reason", "error_px", "query_ms"])
        for scale in (1.0, 0.75, 1.25):
            start = perf_counter()
            index = GlobalIndex(root, indexed, SIDE, scale)
            print(f"比例 {scale} 建索引 {perf_counter() - start:.3f} 秒", flush=True)
            # 每帧切换区域，查询函数只接收截图，标签和裁剪位置仅供评分。
            for scene, point, angle in SCENES:
                for name, region in areas.items():
                    image = _scene(stitch(root, region), point, angle, 45, scene, rng, scale)
                    if scale == 1 and scene == "move" and name in NEW:
                        (output / f"{name}.png").write_bytes(cv2.imencode(".png", image)[1].tobytes())
                    view = Frame.from_image(image).crop(BoundingBox(*REGION))
                    start = perf_counter()
                    fix = index.locate(view)
                    elapsed = (perf_counter() - start) * 1000
                    error = None
                    if name in OUTSIDE or scene in ("covered", "two_players"):
                        verdict = "withheld" if fix.world is None else "false_positive"
                    elif fix.world is None:
                        verdict = "missed"
                    else:
                        error = dist(region.to_pixel(*fix.world), point)
                        verdict = "correct" if fix.region.layer == region.layer and error <= 5 else "wrong"
                    writer.writerow([name, scale, scene, verdict, fix.reason, error, round(elapsed, 3)])
            stream.flush()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tile-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    run(args.tile_root, args.output, args.download)
