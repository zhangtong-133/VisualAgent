"""在固定的 S3 样区上复测。默认只用缓存，详细报告与汇总写入新目录。"""

import argparse
import csv
import hashlib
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


def fingerprint(directory: Path) -> str:
    """包括底图、模拟画面和标注，防止改动输入后仍把分数当成算法提升。"""
    digest = hashlib.sha256()
    for path in sorted(directory.iterdir()):
        digest.update(path.name.encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def regressions(report: dict, scores: dict[str, str]) -> list[str]:
    # + 正确定位，- 未输出，. 正确暂停。逐帧比较，不让新增成功掩盖旧成功丢失。
    actual = {}
    seen = set()
    for trial in report["runs"]:
        key = f"{trial['start']}/{trial['method']}"
        if key in seen:
            raise ValueError(f"重复的对照条件 {key}")
        seen.add(key)
        if trial["status"] == "ok":
            actual[key] = trial["frames"]
        elif (key, trial["status"]) != ("unknown/edge", "needs_seed"):
            raise ValueError(f"异常的对照状态 {key}")
    if actual.keys() != scores.keys():
        raise ValueError("参与对照的算法或起点条件与基线不一致")
    allowed = {"+": {"correct"}, "-": {"correct", "missed"}, ".": {"withheld"}}
    failures = []
    for key, expected in scores.items():
        for index, (code, frame) in enumerate(zip(expected, actual[key], strict=True)):
            if frame["position_verdict"] not in allowed[code]:
                failures.append(f"{key} 第 {index} 帧 {code} → {frame['position_verdict']}")
    return failures


def run(root: Path, output: Path, download: bool, check_baseline: bool = False) -> None:
    regions = {name: TileRegion(layer, 8, x, y, 2, 2) for name, (layer, x, y) in REGIONS.items()}
    if output.exists():
        raise FileExistsError(output)
    for name, region in regions.items():
        status = cache_tiles(root, region, download=download)
        if not status["ready"]:
            raise ValueError(f"{name} 缓存不完整，{status}")
    baseline = None
    if check_baseline:
        baseline = json.loads(Path(__file__).with_name("baseline-v051.json").read_text(encoding="utf-8"))
    failures = []
    output.mkdir(parents=True)
    with (output / "summary.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["region", "layer", "left", "top", "scale", "start", "method", "eligible",
                         "correct", "missed", "wrong", "negative", "false_positives", "error_p95_px"])
        for name, region in regions.items():
            atlas = output / f"{name}.png"
            render_map(root, region, atlas)
            for scale in (0.75, 1.0, 1.25):
                case = f"{name}-{scale}"
                with TemporaryDirectory() as temp:
                    manifest = write_demo(Path(temp), scale=scale, reference=atlas)
                    if baseline is not None:
                        expected = baseline.pop(case)
                        if fingerprint(Path(temp)) != expected["sha256"]:
                            raise ValueError(f"{case} 输入与 0.5.1 基线不一致，请检查地图和样本生成环境")
                    report = compare(manifest, details=True)
                    if baseline is not None:
                        failures.extend(f"{case} {msg}" for msg in regressions(report, expected["scores"]))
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
    if baseline:
        raise ValueError(f"遗漏基线样区 {list(baseline)}")
    if failures:
        raise SystemExit("\n".join(failures))
    if check_baseline:
        print("0.5.1 基线逐帧检查通过")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tile-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--download", action="store_true", help="从 BWIKI 补齐缺块")
    parser.add_argument("--check-baseline", action="store_true", help="校验固定输入及 0.5.1 逐帧结果")
    args = parser.parse_args()
    run(args.tile_root, args.output, args.download, args.check_baseline)
