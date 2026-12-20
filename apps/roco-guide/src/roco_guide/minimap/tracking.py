"""以采集时间维护短期跟踪状态。回放快慢不影响决策。"""

from dataclasses import replace
from datetime import datetime, timedelta
from math import dist

from visual_agent.capabilities.localization.registration import Pixel
from visual_agent.capabilities.perception.frame import Frame

from ..marker import player_candidates
from .matching import EdgeMap, Match, OrbMap

# 仅用于首轮对照。单位按小地图像素计，转换到参考图后再比较位移。
MAX_GAP = timedelta(milliseconds=600)
MAX_SPEED = 220.0
JITTER = 5.0


class Tracker:
    def __init__(self, method: str, atlas: Frame, side: int, scale: float, seed: Pixel | None):
        if method not in ("orb", "edge", "hybrid"):
            raise ValueError("未知定位算法")
        self.orb = OrbMap(atlas, side, scale) if method != "edge" else None
        self.edge = EdgeMap(atlas, side, scale) if method != "orb" else None
        self.scale = scale
        # 只有局部搜索使用人工起点，纯 ORB 每次都从全图定位。
        self.anchor = Match("seed", seed) if self.edge and seed is not None else None
        self.anchor_at: datetime | None = None
        self.pending: Match | None = None
        self.previous_at: datetime | None = None
        self.lost = False

    def reset(self) -> None:
        """换图、失序或长时间中断后，不能再把上一次定位当作搜索中心。"""
        self.anchor = None
        self.anchor_at = None
        self.pending = None
        self.previous_at = None
        self.lost = True

    def _observe(self, view: Frame) -> Match:
        # 只有角色标记唯一且确实居中，才允许把圆心作为角色位置。
        players = player_candidates(view)
        if len(players) != 1:
            return Match("marker", reason="ambiguous_player" if players else "player_not_found")
        side = view.info.size[0]
        if dist(players[0], view.info.to_source(side // 2, side // 2)) > side * 0.035:
            return Match("marker", reason="off_center")

        # 混合模式在丢失后改用全图搜索。纯边缘模式只能在短时间内沿用旧搜索中心。
        if self.edge and self.anchor and (not self.lost or not self.orb):
            local = self.edge.locate(view, self.anchor.point, self.anchor.rotation_deg)
            if local.point is not None or local.reason == "ambiguous_edges" or not self.orb:
                return local
        if self.orb:
            return self.orb.locate(view)
        return Match("edge", reason="needs_seed")

    def _near(self, current: Match, previous: Match, elapsed: timedelta) -> bool:
        limit = (JITTER + MAX_SPEED * elapsed.total_seconds()) * self.scale
        return dist(current.point, previous.point) <= limit

    def locate(self, view: Frame) -> Match:
        now = view.info.captured_at
        if self.previous_at is not None and not timedelta(0) < now - self.previous_at <= MAX_GAP:
            self.reset()
        # 人工起点只在首帧附近有效。连续收到遮挡帧也不能无限续用起点。
        if self.anchor is not None and self.anchor_at is None:
            self.anchor_at = now
        if self.anchor_at is not None and now - self.anchor_at > MAX_GAP:
            self.anchor = None
            self.anchor_at = None

        result = self._observe(view)
        previous_at, self.previous_at = self.previous_at, now
        if result.point is None:
            self.pending = None
            self.lost = True
            return result

        # 跳变和失而复得都要求下一张有效画面复核。待确认结果不参与提示和搜索中心更新。
        jumped = (
            self.anchor is not None and self.anchor.method != "seed" and self.anchor_at is not None
            and not self._near(result, self.anchor, now - self.anchor_at)
        )
        if self.lost or jumped:
            if self.pending is None or not self._near(result, self.pending, now - previous_at):
                self.pending = result
                self.lost = True
                return replace(result, point=None, reason="confirming")

        self.anchor = result
        self.anchor_at = now
        self.pending = None
        self.lost = False
        return result
