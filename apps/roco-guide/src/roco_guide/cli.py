"""本地图片与清单入口。仅输出 JSON，不连接游戏进程、输入设备或任务数据库。"""

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from visual_agent.application.replay.manifest import load_recording
from visual_agent.application.replay.runner import replay_frames
from visual_agent.capabilities.localization import Cell
from visual_agent.capabilities.localization.registration import MapReference
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox
from visual_agent.capabilities.perception.sources import read_image

from .guide import RouteAdvisor, locate
from .marker import map_view


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="roco-guide", description="洛克王国世界 · 离线地图定位与路线提示")
    commands = parser.add_subparsers(dest="command", required=True)
    single = commands.add_parser("locate", allow_abbrev=False, help="在参考图上定位一张大地图截图中的角色")
    single.add_argument("--image", type=Path, required=True, help="当前地图截图")
    replay = commands.add_parser("replay", allow_abbrev=False, help="按标定区域和人工栅格逐帧评估")
    for command in (single, replay):
        command.add_argument("--reference", type=Path, required=True, help="同一地区的参考地图截图")
    replay.add_argument("--manifest", type=Path, required=True, help="无模板的 UTF-8 回放清单")
    replay.add_argument("--goal", type=int, nargs=2, required=True, metavar=("X", "Y"), help="目标格子")
    replay.add_argument(
        "--bounds", type=int, nargs=4, metavar=("X", "Y", "W", "H"),
        help="参考图中对应整个栅格的像素区域，默认使用整张参考图",
    )
    demo = commands.add_parser("demo", allow_abbrev=False, help="用合成地标和模拟箭头验证回放")
    demo.add_argument("--export", type=Path, help="将演示样本保留在新目录，方便制作清单")
    return parser


def _reference(path: Path, calibration_id: str | None = None) -> MapReference:
    frame = Frame.from_image(read_image(path), source="reference", calibration_id=calibration_id)
    return MapReference(map_view(frame))


def _replay(manifest: Path, reference: Path, goal: Cell, bounds: BoundingBox | None) -> dict:
    recording = load_recording(manifest, templates=False)
    atlas = _reference(reference, recording.grid.calibration_id)
    area = bounds or BoundingBox(0, 0, *atlas.info.source_size)
    advisor = RouteAdvisor(atlas, recording.grid, area, goal)
    result = replay_frames(recording, advisor)
    # 过期、切图等情况在进入应用前就会被拦截，仍保持逐帧输出字段一致。
    for row in result["frames"]:
        row.setdefault("position", None)
        row.setdefault("next_screen", None)
    return result


def _demo(directory: Path) -> dict:
    from .demo import BOUNDS, GOAL, write_demo

    write_demo(directory)
    return _replay(directory / "replay.json", directory / "reference.png", GOAL, BOUNDS)


def _run(args: argparse.Namespace) -> dict:
    if args.command == "locate":
        frame = Frame.from_image(read_image(args.image), source="file")
        position, _ = locate(_reference(args.reference), frame)
        return asdict(position)
    if args.command == "replay":
        bounds = BoundingBox(*args.bounds) if args.bounds is not None else None
        return _replay(args.manifest, args.reference, tuple(args.goal), bounds)
    if args.export is not None:
        args.export.mkdir(parents=True, exist_ok=False)
        return _demo(args.export)
    with TemporaryDirectory() as directory:
        return _demo(Path(directory))


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        print(json.dumps(_run(args), allow_nan=False))
    except (OSError, ValueError, RuntimeError) as error:
        print(f"无法完成地图分析，{error}", file=sys.stderr)
        return 2 if isinstance(error, ValueError) else 1
    return 0
