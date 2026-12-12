"""只读单步导航。决策和核实只依赖已定位的快照，不调用移动接口。"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from .localization import Cell, WorldModel
from .planning import Route, plan_route


class Feedback(StrEnum):
    MOVED = "moved"
    BLOCKED = "blocked"
    ARRIVED = "arrived"
    STALE_FRAME = "stale_frame"
    VIEW_MISMATCH = "view_mismatch"
    UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True, slots=True)
class Guidance:
    """一次观察只产生一个建议。后续步骤必须从新的世界快照重新规划。"""

    world: WorldModel
    route: Route = field(init=False)

    def __post_init__(self) -> None:
        # 路线与生成它的快照绑定，核实时不能换用其他帧的起点或目标。
        object.__setattr__(self, "route", plan_route(self.world))

    @property
    def next_cell(self) -> Cell | None:
        return self.route.path[1] if len(self.route.path) > 1 else None

    @property
    def arrived(self) -> bool:
        return self.route.cost == 0

    def verify(
        self, after: WorldModel, *, moved: bool | None, observed_since: datetime, now: datetime,
    ) -> Feedback:
        """核对移动回执与新画面。调用方提供移动结束时间和核实时钟。"""
        requested = self.next_cell
        if requested is None:
            return Feedback.UNCONFIRMED
        if observed_since.utcoffset() is None or now.utcoffset() is None:
            raise ValueError("核实窗口的时间必须带时区")

        before = self.world
        first, last = before.frame, after.frame
        if (
            first is None or last is None or first.frame_id == last.frame_id
            or not first.captured_at <= observed_since <= last.captured_at <= now
        ):
            return Feedback.STALE_FRAME
        if before.grid != after.grid or not first.same_view(last):
            return Feedback.VIEW_MISMATCH
        if after.ambiguous_markers or after.goal != before.goal:
            return Feedback.UNCONFIRMED

        # 位置没变也可能是延迟、遮挡或回执丢失。只有明确拒绝且仍在原地才算受阻。
        if moved is False and after.start == before.start:
            return Feedback.BLOCKED
        if moved is True and after.start == requested:
            return Feedback.ARRIVED if requested == before.goal else Feedback.MOVED
        return Feedback.UNCONFIRMED
