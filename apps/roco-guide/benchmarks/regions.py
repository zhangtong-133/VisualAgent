"""在固定的 S3 样区上复测。默认只用缓存，详细报告与汇总写入新目录。"""

import argparse
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from roco_guide.minimap.benchmark import compare
from roco_guide.minimap.demo import write_demo
from roco_guide.render import render_map
from roco_guide.resources import cache_tiles
from roco_guide.tiles import TileRegion

# 名称仅描述瓦片纹理。地下层包含暗区，轨迹不代表实际可通行路径。
REGIONS = {
    "town": ("G", 6, -2),
    "sand": ("G", -6, -6),
    "grass": ("G", -2, -2),
    "lake": ("G", -8, 0),
    "snow": ("G", -12, -6),
    "forest": ("G", 4, 2),
    "cave1": ("B1", 6, 2),
    "cave2": ("B2", 0, 2),
    "ridge": ("G", 4, -5),
}


def run(root: Path, output: Path, download: bool) -> None:
    regions = {name: TileRegion(layer, 8, x, y, 2, 2) for name, (layer, x, y) in REGIONS.items()}
    if output.exists():
        raise FileExistsError(output)
    for name, region in regions.items():
        status = cache_tiles(root, region, download=download)
        if not status["ready"]:
            raise ValueError(f"{name} 缓存不完整，{status}")
    output.mkdir(parents=True)
    with (output / "summary.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["region", "layer", "left", "top", "scale", "start", "method", "eligible",
                         "correct", "missed", "wrong", "negative", "false_positives", "error_p95_px"])
        for name, region in regions.items():
            atlas = output / f"{name}.png"
            render_map(root, region, atlas)
            for scale in (0.75, 1.0, 1.25):
                with TemporaryDirectory() as temp:
                    manifest = write_demo(Path(temp), scale=scale, reference=atlas)
                    report = compare(manifest, details=True)
                path = output / f"{name}-{scale}.json"
                path.write_text(json.dumps(report, allow_nan=False), encoding="utf-8")
                for trial in report["runs"]:
                    # 无起点的边缘搜索无法独立运行，不把它算成零正确率。
                    if trial["status"] == "needs_seed":
                        continue
                    score = trial["summary"]["localization"]
                    writer.writerow([name, region.layer, region.left, region.top, scale,
                                     trial["start"], trial["method"], score["eligible"], score["correct"],
                                     score["missed"], score["wrong"], score["negative"],
                                     score["false_positives"], score["error_px"]["p95"]])
            stream.flush()
            print(f"{name} 完成", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tile-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--download", action="store_true", help="从 BWIKI 补齐缺块")
    args = parser.parse_args()
    run(args.tile_root, args.output, args.download)
