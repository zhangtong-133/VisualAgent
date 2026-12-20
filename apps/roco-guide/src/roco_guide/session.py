"""单路小地图帧的同步导航会话，不读取录制清单，不累积帧历史。"""

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter_ns

from visual_agent.capabilities.perception.frame import Frame

from .follow import Progress, RouteFollower
from .minimap.global_search import GlobalIndex
from .minimap.tracker import AutoTracker, TrackingResult
from .progress import open_progress


@dataclass(frozen=True)
class NavigationUpdate(TrackingResult):
    progress: Progress | None = None
    match_ns: int = 0


class NavigationSession:
    """在 with 内串行提交裁剪帧。每个会话独占跟随器，地图索引可以复用。"""

    def __init__(self, index: GlobalIndex, *, follower: RouteFollower | None = None,
                 progress_path: Path | None = None, max_age: timedelta = timedelta(milliseconds=200)):
        if progress_path is not None and follower is None:
            raise ValueError("保存路线进度需要跟随器")
        if max_age < timedelta(0):
            raise ValueError("最大帧龄不能为负")
        self._tracker = AutoTracker(index)
        self._follower = follower
        self._path = progress_path
        self._max_age = max_age
        self._view = None
        self._last_evaluation: datetime | None = None
        self._stack = ExitStack()
        self._save = None
        self._active = False
        self._closed = False

    def __enter__(self) -> "NavigationSession":
        if self._active or self._closed:
            raise RuntimeError("导航会话不能重复开启")
        if self._path is not None:
            self._save = self._stack.enter_context(open_progress(self._path, self._follower))
        elif self._follower is not None:
            # 即便复用内存中的跟随器，也不能继承上一段画面的单帧到达确认。
            self._follower.update(None, None)
        self._active = True
        return self

    def close(self) -> None:
        self._active = False
        self._closed = True
        self._tracker.invalidate()
        self._stack.close()

    def __exit__(self, *exc) -> None:
        self.close()

    def _check_active(self) -> None:
        if not self._active:
            raise RuntimeError("请在已开启的导航会话中提交帧")

    def _advance(self, result: TrackingResult, match_ns: int) -> NavigationUpdate:
        fix = result.fix
        progress = None
        if self._follower is not None:
            follower = self._follower
            previous = follower.visited, follower.departed
            if fix is None:
                progress = follower.update(None, None)
            else:
                progress = follower.update(fix.world, fix.region.layer)
            if self._save is not None:
                try:
                    self._save()
                except BaseException:
                    # 写入冲突后不得继续使用内存中未提交的访问次数。
                    follower.restore(*previous)
                    self.close()
                    raise
        return NavigationUpdate(mode=result.mode, fix=fix, reason=result.reason,
                                progress=progress, match_ns=match_ns)

    def pause(self, reason: str = "paused") -> NavigationUpdate:
        """采集丢帧或主动暂停时丢弃定位和到达候选，保留时间水位及已确认进度。"""
        self._check_active()
        self._tracker.invalidate()
        return self._advance(TrackingResult(reason=reason), 0)

    def update(self, view: Frame, *, evaluated_at: datetime | None = None) -> NavigationUpdate:
        """实时调用使用系统时钟，确定性回放可显式传入带时区的评估时刻。"""
        self._check_active()
        info = view.info
        now = evaluated_at or datetime.now(UTC)
        if now.utcoffset() is None:
            raise ValueError("评估时间必须带时区")
        if info.captured_at > now:
            return self.pause("future_frame")
        if not info.is_fresh(self._max_age, now=now):
            return self.pause("stale_frame")
        if self._last_evaluation is not None and now < self._last_evaluation:
            return self.pause("out_of_order")
        if info.calibration_id != self._tracker.index.calibration_id:
            return self.pause("calibration_mismatch")
        if self._view is not None and not self._view.same_view(info):
            return self.pause("view_mismatch")

        start = perf_counter_ns()
        try:
            result = self._tracker.locate(view)
        except Exception:
            # 调用方即使捕获识别异常并继续送帧，也不能跨过失败帧累计到达确认。
            self.pause("match_failed")
            raise
        elapsed = perf_counter_ns() - start
        # 全局搜索可能耗时较长。到达判断和持久化前再次检查结果时效。
        if evaluated_at is None and not info.is_fresh(self._max_age):
            self._tracker.invalidate()
            return self._advance(TrackingResult(reason="stale_frame"), elapsed)
        if result.reason not in ("view_mismatch", "out_of_order"):
            self._view = info
            self._last_evaluation = now
        return self._advance(result, elapsed)
