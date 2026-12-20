"""全局定位和局部追踪切换。只有已确认的位置能进入后续追踪。"""

from collections import Counter
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from math import dist
from pathlib import Path
from time import perf_counter_ns

from visual_agent.application.replay.manifest import parse_recording, read_manifest
from visual_agent.application.replay.report import Hint
from visual_agent.application.replay.runner import replay_frames
from visual_agent.capabilities.perception.frame import Frame

from ..follow import RouteFollower
from ..progress import open_progress
from ..tiles import TileRegion
from .global_search import GlobalFix, GlobalIndex
from .matching import EdgeMap
from .tracking import JITTER, MAX_GAP, MAX_SPEED, marker_error

RECHECK = timedelta(seconds=1)
MIN_LOCAL_SCORE = 0.85


@dataclass(frozen=True)
class TrackHint(Hint):
    mode: str = "paused"
    fix: GlobalFix | None = None


class AutoTracker:
    def __init__(self, index: GlobalIndex):
        self.index = index
        self.reset()

    def reset(self) -> None:
        """新回放可以从更早的时间开始。单帧失效只清位置，保留时间水位。"""
        self.previous: datetime | None = None
        self._clear_position()

    def _clear_position(self) -> None:
        self.anchor: GlobalFix | None = None
        self.pending: GlobalFix | None = None
        self.edge: EdgeMap | None = None
        self.checked_at: datetime | None = None

    def _near(self, a: GlobalFix, b: GlobalFix, elapsed: timedelta) -> bool:
        # 不同裁剪块的像素原点不同，统一用世界坐标和同一缩放级别的运动上限。
        limit = (JITTER + MAX_SPEED * elapsed.total_seconds()) * self.index.scale
        return (a.region.layer == b.region.layer
                and dist(a.world, b.world) * a.region.scale <= limit)

    def _local(self, view: Frame, elapsed: timedelta) -> GlobalFix | None:
        anchor = self.anchor
        if self.edge is None:
            atlas = self.index.maps[anchor.region].atlas
            self.edge = EdgeMap(atlas, self.index.side, self.index.scale)
        match = self.edge.locate(view, anchor.pixel, anchor.rotation_deg)
        if match.point is None or (match.edge_score or 0) < MIN_LOCAL_SCORE:
            return None
        fix = GlobalFix(region=anchor.region, world=anchor.region.to_world(*match.point),
                        pixel=match.point, rotation_deg=match.rotation_deg)
        return fix if self._near(fix, anchor, elapsed) else None

    def locate(self, view: Frame) -> TrackHint:
        # 尺寸和标定异常的输入可能来自另一时钟，不能推进当前序列时间。
        if view.info.size != (self.index.side, self.index.side):
            self._clear_position()
            return TrackHint(reason="view_mismatch")
        if view.info.calibration_id != self.index.calibration_id:
            self._clear_position()
            return TrackHint(reason="calibration_mismatch")
        now = view.info.captured_at
        elapsed = now - self.previous if self.previous is not None else timedelta(0)
        if self.previous is not None and elapsed <= timedelta(0):
            self._clear_position()
            return TrackHint(reason="out_of_order")
        if elapsed > MAX_GAP:
            self._clear_position()
        self.previous = now
        if reason := marker_error(view):
            self._clear_position()
            return TrackHint(reason=reason)

        # 局部证据足够时避免遍历全部区域，但周期性复核以限制误锁持续时间。
        if self.anchor is not None and now - self.checked_at < RECHECK:
            local = self._local(view, elapsed)
            if local is not None:
                self.anchor = local
                return TrackHint(mode="local", fix=local)

        fix = self.index.search_validated(view)
        if fix.world is None:
            self._clear_position()
            return TrackHint(mode="global", reason=fix.reason)

        # 首次定位、失而复得或跨层跳变必须由连续两次全局搜索确认。
        previous = self.anchor or self.pending
        if previous is None or not self._near(fix, previous, elapsed):
            self._clear_position()
            self.pending = fix
            return TrackHint(mode="global", reason="confirming")

        if self.anchor is None or fix.region != self.anchor.region:
            self.edge = None
        self.anchor = fix
        self.pending = None
        self.checked_at = now
        return TrackHint(mode="global", fix=fix)


def track_recording(path: Path, root: Path, regions: list[TileRegion], scale: float | None,
                    *, follower: RouteFollower | None = None, progress_path: Path | None = None) -> dict:
    if progress_path is not None and follower is None:
        raise ValueError("--progress 需要同时指定 --route")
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
    index = GlobalIndex(root, regions, region.width, scale, calibration_id=recording.grid.calibration_id)
    tracker = AutoTracker(index)
    progress_rows = []

    def advance(fix: GlobalFix | None) -> None:
        if follower is None:
            return
        if fix is None or fix.region is None:
            progress = follower.update(None, None)
        else:
            progress = follower.update(fix.world, fix.region.layer)
        if save is not None:
            save()
        progress_rows.append(asdict(progress))

    def invalidate() -> None:
        # 回放器提前拒绝的帧也必须打断连续到达确认。
        tracker.reset()
        advance(None)

    def observe(view: Frame, times: dict[str, int]) -> TrackHint:
        start = perf_counter_ns()
        result = tracker.locate(view)
        times["match"] = perf_counter_ns() - start
        advance(result.fix)
        return result

    session = open_progress(progress_path, follower) if progress_path is not None else nullcontext()
    with session as save:
        start_visited = follower.visited if follower else 0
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
