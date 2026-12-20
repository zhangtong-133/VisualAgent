"""本地地图分析与瓦片缓存入口，不连接游戏进程、输入设备或任务数据库。"""

import argparse
import json
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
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
from .output import write_new


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="roco-guide", description="洛克王国世界 · 离线地图定位与路线提示")
    commands = parser.add_subparsers(dest="command", required=True)
    studio = commands.add_parser("studio", allow_abbrev=False, help="选择路线、标定小地图并管理导航配置")
    studio.add_argument("--profile", type=Path, help="打开已保存的导航配置")
    calibrate = commands.add_parser("calibrate", allow_abbrev=False, help="在截图上框选并保存小地图标定")
    calibrate.add_argument("--image", type=Path, help="原始分辨率的完整截图")
    search = commands.add_parser("locate-global", allow_abbrev=False, help="在多个本地样区搜索小地图位置")
    search.add_argument("--image", required=True, type=Path, help="完整截图，保留原分辨率")
    search.add_argument("--region", type=int, nargs=4, required=True, metavar=("X", "Y", "W", "H"))
    track = commands.add_parser("track-global", allow_abbrev=False, help="回放小地图并自动切换全局搜索与局部追踪")
    track.add_argument("--manifest", required=True, type=Path, help="回放清单或 minimap.json")
    track.add_argument("--simulate", action="store_true", help="按录制间隔模拟实时输入，不读取屏幕")
    track.add_argument("--navigation", type=Path, help="导出新的离线导航回放 HTML，需要 --route")
    live = commands.add_parser("live", allow_abbrev=False, help="打开独立实时导航窗口")
    source = live.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", type=Path, help="按原节奏模拟输入，不读取屏幕")
    source.add_argument("--screen", action="store_true", help="点击开始后采集已标定的屏幕区域")
    live.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "W", "H"))
    live.add_argument("--source-size", type=int, nargs=2, metavar=("WIDTH", "HEIGHT"))
    live.add_argument("--calibration-id", help="屏幕小地图标定版本")
    live.add_argument("--calibration", type=Path, help="使用已保存的屏幕标定文件")
    for command in (track, live):
        command.add_argument("--route", type=Path, required=command is live, help="按顺序跟随原始路线 JSON")
        command.add_argument("--progress", type=Path, help="新建或续用路线进度 SQLite 文件")
        command.add_argument("--points", type=Path, help="LKMapTools 同版点位库")
        command.add_argument("--radius", type=float, help="到达半径，默认 2 个世界单位")
        command.add_argument("--corridor", type=float, help="偏航距离，默认 12 个世界单位")
    for command in (search, track, live):
        command.add_argument("--tile-root", type=Path, required=True)
        command.add_argument("--zoom", type=int, required=True)
        command.add_argument("--scale", type=float, help="每个小地图像素对应的底图像素数")
        command.add_argument("--area", nargs=5, action="append", required=True,
                             metavar=("LAYER", "X", "Y", "COLS", "ROWS"), help="可重复指定候选样区")
    search.set_defaults(scale=1.0)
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
    compare = commands.add_parser("compare", allow_abbrev=False, help="对照小地图 ORB、边缘和混合定位")
    source = compare.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="使用合成小地图序列")
    source.add_argument("--reference", type=Path, help="从未叠加路线的底图生成模拟小地图序列")
    source.add_argument("--manifest", type=Path, help="本地小地图清单 minimap.json")
    compare.add_argument("--export", type=Path, help="把合成对照样本导出到新目录")
    compare.add_argument("--demo-seed", type=int, help="合成地形随机种子，默认 42")
    compare.add_argument("--demo-scale", type=float, help="合成底图比例，默认 1")
    compare.add_argument("--details", action="store_true", help="附带逐帧判定和定位误差")
    video = commands.add_parser("extract", allow_abbrev=False, help="将本地录像转换为待标注的小地图样本")
    video.add_argument("--video", required=True, type=Path, help="本地录像路径")
    video.add_argument("--reference", required=True, type=Path, help="同一区域的底图")
    video.add_argument("--region", required=True, type=int, nargs=4, metavar=("X", "Y", "W", "H"),
                       help="小地图的正方形区域，原录像像素坐标")
    video.add_argument("--output", required=True, type=Path, help="保存抽帧和清单的新目录")
    video.add_argument("--interval-ms", default=200, type=int, help="抽帧间隔，默认 200 毫秒")
    video.add_argument("--scale", default=1.0, type=float, help="每个小地图像素对应的底图像素数")
    video.add_argument("--seed", nargs=2, type=float, metavar=("X", "Y"), help="可选的底图起点")
    route = commands.add_parser("import-route", allow_abbrev=False, help="导入离线路线并报告断点")
    render = commands.add_parser("render-map", allow_abbrev=False, help="拼接本地瓦片，可叠加路线")
    for command in (route, render):
        command.add_argument("--route", required=command is route, type=Path, help="单条路线 JSON")
        command.add_argument("--points", type=Path, help="LKMapTools 同版 points.json，坐标路线省略")
    cache = commands.add_parser("cache-tiles", allow_abbrev=False, help="检查 BWIKI S3 样区缓存")
    cache.add_argument("--download", action="store_true", help="联网补齐缺失瓦片，已有文件不覆盖")
    for command in (route, render, cache):
        command.add_argument("--layer", required=command is not route, help="瓦片拼图所在图层")
        command.add_argument("--zoom", required=command is not route, type=int, help="瓦片缩放级别")
        command.add_argument("--tiles", required=command is not route, type=int, nargs=4,
                             metavar=("X", "Y", "COLS", "ROWS"), help="左上瓦片索引、列数和行数")
    render.add_argument("--tile-root", required=True, type=Path, help="本地瓦片根目录，支持 BWIKI 和 图层/缩放/X/Y.png")
    cache.add_argument("--tile-root", required=True, type=Path, help="BWIKI S3 独立缓存目录")
    render.add_argument("--output", required=True, type=Path, help="新 PNG 文件")
    route.add_argument("--output", type=Path, help="将完整结果写入新文件，终端只显示统计")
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


@contextmanager
def _sample_directory(export: Path | None) -> Iterator[Path]:
    """仅保留显式导出的样本，已有目录中的素材不得覆盖。"""
    if export is not None:
        export.mkdir(parents=True, exist_ok=False)
        yield export
    else:
        with TemporaryDirectory() as directory:
            yield Path(directory)


def _compare(args: argparse.Namespace) -> dict:
    from .minimap.benchmark import compare
    from .minimap.demo import write_demo

    if args.manifest is not None:
        if args.export is not None or args.demo_seed is not None or args.demo_scale is not None:
            raise ValueError("--export、--demo-seed 和 --demo-scale 只用于合成样本")
        return compare(args.manifest, details=args.details)
    seed = 42 if args.demo_seed is None else args.demo_seed
    scale = 1.0 if args.demo_scale is None else args.demo_scale
    if seed < 0:
        raise ValueError("合成地形种子必须非负")
    with _sample_directory(args.export) as directory:
        path = write_demo(directory, seed, scale, reference=args.reference)
        result = compare(path, details=args.details)
        if args.reference is not None:
            result["simulation"] = {"reference": str(args.reference), "scale": scale, "seed": seed}
        return result


def _map_command(args: argparse.Namespace) -> dict:
    from .routes import load_route
    from .tiles import TileRegion

    region = None
    if any(value is not None for value in (args.layer, args.zoom, args.tiles)):
        if args.layer is None or args.zoom is None or args.tiles is None:
            raise ValueError("--layer、--zoom 和 --tiles 须一起提供")
        region = TileRegion(args.layer, args.zoom, *args.tiles)
    if args.command == "cache-tiles":
        from .resources import cache_tiles

        return cache_tiles(args.tile_root, region, download=args.download)
    if args.points is not None and args.route is None:
        raise ValueError("--points 需要同时提供 --route")
    if args.command == "render-map":
        from .render import render_map

        route = load_route(args.route, args.points, region) if args.route else None
        return render_map(args.tile_root, region, args.output, route)
    result = load_route(args.route, args.points, region).to_dict()
    if args.output is None:
        return result
    data = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    write_new(args.output, data.encode("utf-8"))
    return {"output": str(args.output), "summary": result["summary"]}


def _run(args: argparse.Namespace) -> dict:
    if args.command in ("studio", "calibrate"):
        try:
            if args.command == "studio":
                from .studio import run_studio

                return run_studio(args.profile)
            from .calibration_window import run_calibration

            return run_calibration(args.image)
        except ImportError as exc:
            raise RuntimeError("配置和标定窗口需要 Python 的 Tcl/Tk 组件") from exc
    if args.command in ("locate-global", "track-global", "live"):
        from .minimap.global_search import GlobalIndex
        from .tiles import TileRegion

        regions = [TileRegion(layer, args.zoom, *map(int, values)) for layer, *values in args.area]
        if args.command in ("track-global", "live"):
            from .follow import RouteFollower
            from .minimap.auto_tracking import track_recording
            from .routes import load_route

            follower = None
            if args.command == "track-global" and args.navigation:
                if not args.route:
                    raise ValueError("--navigation 需要同时指定 --route")
                if args.navigation.exists() or not args.navigation.parent.is_dir():
                    raise ValueError("导航输出目录必须存在，请指定新的文件名")
                if args.progress and args.navigation.resolve() == args.progress.resolve():
                    raise ValueError("导航文件和进度文件不能相同")
            if args.route:
                options = {key: vars(args)[key] for key in ("radius", "corridor") if vars(args)[key] is not None}
                route = load_route(args.route, args.points)
                follower = RouteFollower(route, **options)
                if args.command == "live":
                    from .live import launch

                    return launch(args, regions, route.name, follower)
            elif any(value is not None for value in (args.points, args.radius, args.corridor)):
                raise ValueError("--points、--radius 和 --corridor 需要同时指定 --route")
            report = track_recording(args.manifest, args.tile_root, regions, args.scale,
                                     follower=follower, progress_path=args.progress, simulate=args.simulate)
            if args.navigation:
                from .navigation import export_navigation

                export_navigation(args.navigation, args.tile_root, regions, follower, report)
                report["summary"]["navigation"] = str(args.navigation)
            return report
        view = Frame.from_image(read_image(args.image)).crop(BoundingBox(*args.region))
        if view.info.size[0] != view.info.size[1]:
            raise ValueError("小地图裁剪区域必须为正方形")
        index = GlobalIndex(args.tile_root, regions, view.info.size[0], args.scale)
        return asdict(index.locate(view))
    if args.command in ("import-route", "render-map", "cache-tiles"):
        return _map_command(args)
    if args.command == "compare":
        return _compare(args)
    if args.command == "extract":
        from .minimap.video import extract

        return extract(args.video, args.reference, args.output, BoundingBox(*args.region),
                       interval_ms=args.interval_ms, scale=args.scale, seed=args.seed)
    if args.command == "locate":
        frame = Frame.from_image(read_image(args.image), source="file")
        position, _ = locate(_reference(args.reference), frame)
        return asdict(position)
    if args.command == "replay":
        bounds = BoundingBox(*args.bounds) if args.bounds is not None else None
        return _replay(args.manifest, args.reference, tuple(args.goal), bounds)
    from .demo import BOUNDS, GOAL, write_demo

    with _sample_directory(args.export) as directory:
        write_demo(directory)
        return _replay(directory / "replay.json", directory / "reference.png", GOAL, BOUNDS)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        print(json.dumps(_run(args), allow_nan=False))
    except (OSError, ValueError, RuntimeError) as error:
        print(f"无法完成地图分析，{error}", file=sys.stderr)
        return 2 if isinstance(error, ValueError) else 1
    return 0
