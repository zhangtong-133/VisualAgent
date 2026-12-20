"""全局定位和局部追踪切换。只有已确认的位置能进入后续追踪。"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import dist

from visual_agent.capabilities.perception.frame import Frame

from .global_search import GlobalFix, GlobalIndex
from .matching import EdgeMap
from .tracking import JITTER, MAX_GAP, MAX_SPEED, marker_error

RECHECK = timedelta(seconds=1)
MIN_LOCAL_SCORE = 0.85


@dataclass(frozen=True)
class TrackingResult:
    reason: str | None = None
    mode: str = "paused"
    fix: GlobalFix | None = None


class AutoTracker:
    def __init__(self, index: GlobalIndex):
        self.index = index
        self.reset()

    def reset(self) -> None:
        """新回放可以从更早的时间开始。单帧失效只清位置，保留时间水位。"""
        self.previous: datetime | None = None
        self.invalidate()

    def invalidate(self) -> None:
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

    def locate(self, view: Frame) -> TrackingResult:
        # 尺寸和标定异常的输入可能来自另一时钟，不能推进当前序列时间。
        if view.info.size != (self.index.side, self.index.side):
            self.invalidate()
            return TrackingResult(reason="view_mismatch")
        if view.info.calibration_id != self.index.calibration_id:
            self.invalidate()
            return TrackingResult(reason="calibration_mismatch")
        now = view.info.captured_at
        elapsed = now - self.previous if self.previous is not None else timedelta(0)
        if self.previous is not None and elapsed <= timedelta(0):
            self.invalidate()
            return TrackingResult(reason="out_of_order")
        if elapsed > MAX_GAP:
            self.invalidate()
        self.previous = now
        if reason := marker_error(view):
            self.invalidate()
            return TrackingResult(reason=reason)

        # 局部证据足够时避免遍历全部区域，但周期性复核以限制误锁持续时间。
        if self.anchor is not None and now - self.checked_at < RECHECK:
            local = self._local(view, elapsed)
            if local is not None:
                self.anchor = local
                return TrackingResult(mode="local", fix=local)

        fix = self.index.search_validated(view)
        if fix.world is None:
            self.invalidate()
            return TrackingResult(mode="global", reason=fix.reason)

        # 首次定位、失而复得或跨层跳变必须由连续两次全局搜索确认。
        previous = self.anchor or self.pending
        if previous is None or not self._near(fix, previous, elapsed):
            self.invalidate()
            self.pending = fix
            return TrackingResult(mode="global", reason="confirming")

        if self.anchor is None or fix.region != self.anchor.region:
            self.edge = None
        self.anchor = fix
        self.pending = None
        self.checked_at = now
        return TrackingResult(mode="global", fix=fix)
