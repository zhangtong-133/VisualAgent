"""只读规划命令，手动坐标与视觉定位共用同一条规划路径。"""

import argparse
from pathlib import Path

from visual_agent.capabilities.localization import GridMap, WorldModel, localize
from visual_agent.capabilities.perception import VISION_INSTALL_HINT
from visual_agent.capabilities.planning import plan_route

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
    vision.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "W", "H"), help="地图像素区域")
    add_image_source(vision)
    add_matching_options(vision)


def _demo_world() -> WorldModel:
    try:
        from visual_agent.capabilities.perception.demo import navigation_images
        from visual_agent.capabilities.perception.matching import observe
    except ImportError as error:
        raise RuntimeError(VISION_INSTALL_HINT) from error

    grid = GridMap(("..#..", "..#..", "....."))
    frame, start, goal = navigation_images(grid.rows)
    return localize(grid, observe(frame, start, name="start"), observe(frame, goal, name="goal"))


def _load_world(args: argparse.Namespace) -> WorldModel:
    if args.command == "demo":
        return _demo_world()

    rows = args.map_file.read_text(encoding="utf-8-sig").splitlines()
    grid = GridMap(tuple(rows))
    if args.command == "route":
        return WorldModel(grid, tuple(args.start), tuple(args.goal))

    region = None
    if args.region is not None:
        x, y, width, height = args.region
        if x < 0 or y < 0 or width < grid.width or height < grid.height:
            raise ValueError("地图区域起点不能为负，每个格子至少需要一个像素")
        region = (x, y, width, height)
    start, goal = observe_files(
        args, args.start_template, args.goal_template, region=region, reject_template_ties=True,
    )
    return localize(grid, start, goal)


def run_plan(args: argparse.Namespace) -> dict:
    world = _load_world(args)
    route = plan_route(world)
    return {
        "start": world.start, "goal": world.goal, "found": route.found,
        "path": route.path, "cost": route.cost, "reason": route.reason,
    }
