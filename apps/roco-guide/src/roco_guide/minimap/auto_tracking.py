"""将通用回放的帧交给导航会话，并保留原有报告格式。"""

from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter_ns

from visual_agent.application.replay.manifest import Recording, parse_recording, read_manifest
from visual_agent.application.replay.report import Hint, Report
from visual_agent.application.replay.runner import replay_frames
from visual_agent.capabilities.perception.frame import Frame

from ..capture import simulated_frames
from ..follow import RouteFollower
from ..session import NavigationSession, NavigationUpdate
from ..tiles import TileRegion
from .global_search import GlobalFix, GlobalIndex
from .tracker import AutoTracker as AutoTracker


@dataclass(frozen=True)
class TrackHint(Hint):
    mode: str = "paused"
    fix: GlobalFix | None = None


def load_tracking_input(path: Path, scale: float | None) -> tuple[Recording, float]:
    data = read_manifest(path)
    config = data.pop("minimap", {})
    if not isinstance(config, dict):
        raise ValueError("minimap 必须是标定对象")
    if scale is None:
        scale = config.get("scale", 1.0)
    if type(scale) not in (int, float):
        raise ValueError("scale 必须是数值")
    try:
        scale = float(scale)
    except OverflowError as error:
        raise ValueError("scale 超出范围") from error
    # 忽略单图标注、路线目标和已知起点，保留通用回放的时间、图层标定和尺寸校验。
    frames = data.get("frames")
    if isinstance(frames, list):
        for item in frames:
            if isinstance(item, dict):
                for key in ("position", "scene", "expected"):
                    item.pop(key, None)
    recording = parse_recording(data, path.parent, templates=False)
    region = recording.region
    if region is None or region.width != region.height:
        raise ValueError("需要正方形小地图 region")
    return recording, scale


def track_recording(path: Path, root: Path, regions: list[TileRegion], scale: float | None,
                    *, follower: RouteFollower | None = None, progress_path: Path | None = None,
                    simulate: bool = False) -> dict:
    if progress_path is not None and follower is None:
        raise ValueError("--progress 需要同时指定 --route")
    recording, scale = load_tracking_input(path, scale)
    index = GlobalIndex(root, regions, recording.region.width, scale, calibration_id=recording.grid.calibration_id)
    progress_rows = []

    def record(update: NavigationUpdate) -> TrackHint:
        if update.progress is not None:
            progress_rows.append(asdict(update.progress))
        return TrackHint(mode=update.mode, fix=update.fix, reason=update.reason)

    def invalidate() -> None:
        # 通用回放器已记录具体拒绝原因，这里只补齐被拒帧的路线状态。
        record(session.pause())

    def observe(view: Frame, times: dict[str, int]) -> TrackHint:
        # 回放器已用录制时的评估时刻检查帧龄，离线处理速度不影响路线结果。
        update = session.update(view, evaluated_at=view.info.captured_at)
        times["match"] = update.match_ns
        return record(update)

    with NavigationSession(index, follower=follower, progress_path=progress_path,
                           max_age=recording.max_age) as session:
        start_visited = follower.visited if follower else 0
        if simulate:
            output = Report()
            for item in simulated_frames(recording):
                # 模拟采集的等待不应计入导航处理耗时。
                started = perf_counter_ns()
                update = item.submit(session)
                elapsed = perf_counter_ns() - started
                times = {"total": elapsed}
                if update.match_ns:
                    times["match"] = update.match_ns
                output.record(record(update), None, times)
            report = output.result()
            report["summary"]["input"] = "simulation"
        else:
            report = replay_frames(recording, observe, on_invalid=invalidate)
    for row in report["frames"]:
        row.setdefault("mode", "paused")
        row.setdefault("fix", None)
    if follower is not None:
        for row, progress in zip(report["frames"], progress_rows, strict=True):
            row["progress"] = progress
        report["summary"]["progress"] = progress_rows[-1]
        if progress_path is not None:
            report["summary"]["start_visited"] = start_visited
    report["summary"]["modes"] = dict(Counter(row["mode"] for row in report["frames"]))
    report["summary"]["located"] = sum(row["fix"] is not None for row in report["frames"])
    return report
