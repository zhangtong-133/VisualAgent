"""单次视觉命令。普通任务和帮助命令无需安装视觉依赖。"""

import argparse
from pathlib import Path

from visual_agent.capabilities.perception.models import Observation

VISION_INSTALL_HINT = '请在项目根目录运行 python -m pip install -e ".[vision]" 安装视觉依赖'


def _threshold(text: str) -> float:
    value = float(text)
    if not 0 <= value <= 1:
        raise argparse.ArgumentTypeError("匹配阈值须在 0 到 1 之间")
    return value


def configure_vision(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="查找内置测试画面中的识别卡")
    demo.add_argument("--rotated", action="store_true", help="旋转 20 度并放大 15%")
    match = commands.add_parser("match", allow_abbrev=False, help="在图片或屏幕上查找目标")
    match.add_argument("--template", type=Path, required=True, help="目标图片路径")
    add_image_source(match)
    add_matching_options(demo)
    add_matching_options(match)


def add_image_source(parser: argparse.ArgumentParser) -> None:
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", type=Path, help="待分析的图片路径")
    source.add_argument("--screen", action="store_true", help="采集 Windows 主屏一帧")


def add_matching_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--method", choices=("template", "orb"), default="template")
    parser.add_argument("--threshold", type=_threshold, help="匹配分数下限，范围为 0 到 1")


def observe_files(
    args: argparse.Namespace, *templates: Path, region: tuple[int, int, int, int] | None = None,
    reject_template_ties: bool = False,
) -> list[Observation]:
    """先校验所有模板，再读取一次画面，确保多个位置来自同一帧。"""
    try:
        from visual_agent.capabilities.perception.matching import observe, validate_target
        from visual_agent.capabilities.perception.sources import capture_screen, read_image
    except ImportError as error:
        raise RuntimeError(VISION_INSTALL_HINT) from error

    targets = [(path.name, read_image(path)) for path in templates]
    for _, target in targets:
        validate_target(target, args.method)
    frame = capture_screen() if args.screen else read_image(args.image)
    if region is not None:
        x, y, width, height = region
        if x + width > frame.shape[1] or y + height > frame.shape[0]:
            raise ValueError("地图区域超出画面范围")
        frame = frame[y:y + height, x:x + width]
    return [
        observe(
            frame, target, name=name, method=args.method, threshold=args.threshold,
            reject_template_ties=reject_template_ties,
        )
        for name, target in targets
    ]


def run_vision(args: argparse.Namespace) -> dict:
    if args.command == "match":
        return observe_files(args, args.template)[0].to_dict()
    try:
        from visual_agent.capabilities.perception.demo import demo_images
        from visual_agent.capabilities.perception.matching import observe
    except ImportError as error:
        raise RuntimeError(VISION_INSTALL_HINT) from error
    frame, target = demo_images(rotated=args.rotated)
    result = observe(frame, target, name="station-07", method=args.method, threshold=args.threshold)
    return result.to_dict()
