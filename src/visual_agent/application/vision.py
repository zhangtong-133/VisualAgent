"""单次视觉命令。普通任务和帮助命令无需安装视觉依赖。"""

import argparse
from pathlib import Path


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
    source = match.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", type=Path, help="待分析的图片路径")
    source.add_argument("--screen", action="store_true", help="采集 Windows 主屏一帧")
    for command in (demo, match):
        command.add_argument("--method", choices=("template", "orb"), default="template")
        command.add_argument("--threshold", type=_threshold, help="匹配分数下限，范围为 0 到 1")


def run_vision(args: argparse.Namespace) -> dict:
    try:
        from visual_agent.capabilities.perception.demo import demo_images
        from visual_agent.capabilities.perception.matching import observe, validate_target
        from visual_agent.capabilities.perception.sources import capture_screen, read_image
    except ImportError as error:
        raise RuntimeError('请在项目根目录运行 python -m pip install -e ".[vision]" 安装视觉依赖') from error

    if args.command == "demo":
        frame, target = demo_images(rotated=args.rotated)
        name = "station-07"
    else:
        target = read_image(args.template)
        name = args.template.name
        if args.screen:
            validate_target(target, args.method)
            frame = capture_screen()
        else:
            frame = read_image(args.image)
    result = observe(frame, target, name=name, method=args.method, threshold=args.threshold)
    return result.to_dict()
