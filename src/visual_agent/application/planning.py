"""只读规划命令，手动坐标与视觉定位共用同一条规划路径。"""

import argparse
from datetime import timedelta
from pathlib import Path

from visual_agent.capabilities.localization import GridMap, WorldModel, localize
from visual_agent.capabilities.perception import VISION_INSTALL_HINT
from visual_agent.capabilities.planning import plan_route

from .replay import run_replay
from .vision import add_image_source, add_matching_options, observe_files


def configure_plan(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="在合成画面中定位并绕开障碍")
    route = commands.add_parser("route", help="用已知的栅格坐标规划路径")
    vision = commands.add_parser("vision", allow_abbrev=False, help="在同一帧中定位起终点并规划路径")
    for command in (route, vision):
        command.add_argument("--map", dest="map_file", type=Path, required=True, help="UTF-8 栅格地图")
    route.add_argument("--start", type=int, nargs=2, required=True, metavar=("X", "Y"))
    route.add_argument("--goal", type=int, nargs=2, required=True, metavar=("X", "Y"))
    vision.add_argument("--start-template", type=Path, required=True, help="自身位置标记")
    vision.add_argument("--goal-template", type=Path, required=True, help="目标位置标记")
    vision.add_argument("--max-frame-age-ms", type=int, help="定位时允许的最大帧龄，单位为毫秒")
    add_image_source(vision)
    add_matching_options(vision)
    replay = commands.add_parser("replay", allow_abbrev=False, help="逐帧回放本地画面并评估只读导航建议")
    source = replay.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="使用内置的合成样本")
    source.add_argument("--manifest", type=Path, help="UTF-8 回放清单 JSON")
    add_matching_options(replay)


def _demo_world() -> WorldModel:
    try:
        from visual_agent.capabilities.perception.demo import navigation_images
        from visual_agent.capabilities.perception.frame import Frame
        from visual_agent.capabilities.perception.matching import observe
    except ImportError as error:
        raise RuntimeError(VISION_INSTALL_HINT) from error

    grid = GridMap(("..#..", "..#..", "....."))
    pixels, start, goal = navigation_images(grid.rows)
    frame = Frame.from_image(pixels, source="synthetic")
    return localize(grid, observe(frame, start, name="start"), observe(frame, goal, name="goal"))


def _load_world(args: argparse.Namespace) -> WorldModel:
    if args.command == "demo":
        return _demo_world()

    rows = args.map_file.read_text(encoding="utf-8-sig").splitlines()
    grid = GridMap(tuple(rows))
    if args.command == "route":
        return WorldModel(grid, tuple(args.start), tuple(args.goal))

    max_age = None
    if args.max_frame_age_ms is not None:
        if args.max_frame_age_ms < 0:
            raise ValueError("最大帧龄不能为负")
        try:
            max_age = timedelta(milliseconds=args.max_frame_age_ms)
        except OverflowError as error:
            raise ValueError("最大帧龄超出可表示范围") from error
    start, goal = observe_files(
        args, args.start_template, args.goal_template, min_size=(grid.width, grid.height),
        reject_template_ties=True,
    )
    return localize(grid, start, goal, max_age=max_age)


def run_plan(args: argparse.Namespace) -> dict:
    if args.command == "replay":
        return run_replay(args)
    world = _load_world(args)
    route = plan_route(world)
    return {
        "start": world.start, "goal": world.goal, "found": route.found,
        "path": route.path, "cost": route.cost, "reason": route.reason,
    }
