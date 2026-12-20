"""固定 1.0 倍跨区样本的持续负载。逐轮写 CSV，不积累帧、回放报告或历史指标。"""

import argparse
import csv
import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from global_search import NEW, REGIONS
from visual_agent.application.replay.manifest import Recording, parse_recording, read_manifest
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.sources import read_image

from roco_guide.capture import simulated_frames
from roco_guide.follow import RouteFollower
from roco_guide.minimap.global_search import GlobalIndex
from roco_guide.route_model import Route
from roco_guide.routes import load_route
from roco_guide.session import NavigationSession
from roco_guide.tiles import TileRegion


if os.name == "nt":
    import ctypes as ct
    from ctypes import wintypes as wt

    # PROCESS_MEMORY_COUNTERS_EX 仅声明一次，避免采样本身反复创建 ctypes 类型。
    class _MemoryCounters(ct.Structure):
        _fields_ = [("cb", wt.DWORD), ("faults", wt.DWORD)] + [
            (name, ct.c_size_t) for name in (
                "peak_rss", "rss", "peak_paged", "paged", "peak_nonpaged", "nonpaged",
                "pagefile", "peak_pagefile", "private",
            )
        ]


def memory_mib() -> tuple[float, float | None]:
    """统计进程工作集和 Windows 私有提交量，包含 OpenCV 原生内存。"""
    if os.name != "nt":
        with Path("/proc/self/statm").open() as stream:
            pages = int(stream.read().split()[1])
        return round(pages * os.sysconf("SC_PAGE_SIZE") / 2**20, 3), None

    counts = _MemoryCounters()
    counts.cb = ct.sizeof(counts)
    if not ct.windll.psapi.GetProcessMemoryInfo(wt.HANDLE(-1), ct.byref(counts), counts.cb):
        raise ct.WinError()
    return round(counts.rss / 2**20, 3), round(counts.private / 2**20, 3)


def steady(index: GlobalIndex, recording: Recording, route: Route, output: Path, minutes: int) -> None:
    """单会话加速测试。每分钟插入一帧丢失，静止重定位不应重复计点。"""
    sample = recording.frames[2][0]
    pixels = read_image(sample.image)
    origin = datetime.now(UTC)
    started = monotonic()
    failures = 0
    with output.open("x", encoding="utf-8", newline="") as stream, TemporaryDirectory() as folder:
        writer = csv.writer(stream)
        writer.writerow(["minute", "seconds", "frames", "located", "global", "local", "recovered",
                         "events", "pass", "rss_mib", "private_mib"])
        with NavigationSession(index, follower=RouteFollower(route),
                               progress_path=Path(folder) / "run.db") as session:
            for minute in range(minutes):
                counts = Counter()
                events = []
                for tick in range(600):
                    if tick == 300:
                        session.pause("no_new_frame")
                        continue
                    captured = origin + timedelta(milliseconds=(600 * minute + tick) * 100)
                    frame = Frame.from_image(pixels, captured_at=captured, calibration_id=sample.calibration_id)
                    result = session.update(frame.crop(recording.region), evaluated_at=captured)
                    counts[result.mode] += 1
                    counts["located"] += int(result.fix is not None)
                    if tick == 301:
                        confirming = result.reason == "confirming" and result.fix is None
                    if tick == 302:
                        recovered = confirming and result.fix is not None
                    if result.progress.reached_order is not None:
                        events.append(result.progress.reached_order)
                passed = (recovered and events == ([0] if minute == 0 else [])
                          and counts["located"] == 598 - int(minute == 0))
                failures += int(not passed)
                writer.writerow([minute + 1, round(monotonic() - started, 3), 600, counts["located"],
                                 counts["global"], counts["local"], int(recovered), len(events),
                                 int(passed), *memory_mib()])
                stream.flush()
    if failures:
        raise SystemExit(f"{failures} 个时间窗口异常，请检查 {output}")


def run(root: Path, sample: Path, output: Path, cycles: int, steady_minutes: int | None) -> None:
    data = read_manifest(sample / "minimap.json")
    scale = data.pop("minimap")["scale"]
    recording = parse_recording(data, sample, templates=False)
    route = load_route(sample / "route.json")
    if scale != 1 or not recording.region or len(recording.frames) != 77 or route.summary["nodes"] != 6:
        raise ValueError("请使用 switching.py 生成的 1.0 倍样本")
    areas = REGIONS | NEW
    selected = (areas[name] for name in ("town", "west", "lower", "cave2", "lake"))
    regions = [TileRegion(layer, 8, x, y, 2, 2) for layer, x, y in selected]
    index = GlobalIndex(root, regions, recording.region.width, scale,
                        calibration_id=recording.grid.calibration_id)
    if steady_minutes is not None:
        return steady(index, recording, route, output, steady_minutes)
    failures = 0
    with output.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["cycle", "seconds", "frames", "located", "stale", "future", "recovered",
                         "events", "pass", "rss_mib", "private_mib"])
        started = monotonic()
        for cycle in range(1, cycles + 1):
            counts = Counter()
            events = []
            lost = False
            # 一轮独立进度，复用昂贵的全局索引，不复用跟随状态或 SQLite 连接。
            with TemporaryDirectory() as folder:
                path = Path(folder) / "run.db"
                with NavigationSession(index, follower=RouteFollower(route), progress_path=path,
                                       max_age=recording.max_age) as session:
                    for item in simulated_frames(recording):
                        update = item.submit(session)
                        counts["frames"] += 1
                        counts[update.reason] += 1
                        if update.fix is None:
                            lost = counts["located"] > 0
                        else:
                            counts["located"] += 1
                            counts["recovered"] += int(lost)
                            lost = False
                        if update.progress.reached_order is not None:
                            events.append(update.progress.reached_order)
                with NavigationSession(index, follower=RouteFollower(route), progress_path=path) as resumed:
                    complete = resumed.pause().progress.status == "complete"
            passed = complete and events == list(range(6)) and counts["frames"] == 77
            failures += int(not passed)
            writer.writerow([cycle, round(monotonic() - started, 3), counts["frames"], counts["located"],
                             counts["stale_frame"], counts["future_frame"], counts["recovered"],
                             " ".join(map(str, events)), int(passed), *memory_mib()])
            stream.flush()
    if failures:
        raise SystemExit(f"{failures} 轮未按顺序完成，请检查 {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tile-root", type=Path, required=True)
    parser.add_argument("--sample", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cycles", type=int, default=70, help="按原节奏完成的跨区轮数")
    mode.add_argument("--steady-minutes", type=int, help="单会话加速模拟的分钟数，每分钟 600 个时隙")
    args = parser.parse_args()
    if args.cycles < 1 or (args.steady_minutes is not None and args.steady_minutes < 1):
        parser.error("轮数或分钟数必须为正数")
    run(args.tile_root, args.sample, args.output, args.cycles, args.steady_minutes)
