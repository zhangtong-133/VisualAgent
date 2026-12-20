"""以采集时间维护短期跟踪状态。回放快慢不影响决策。"""

from dataclasses import replace
from datetime import datetime, timedelta
from math import dist

from visual_agent.capabilities.localization.registration import Pixel
from visual_agent.capabilities.perception.frame import Frame

from ..marker import player_candidates
from .matching import EdgeMap, HybridOrbMap, Match, OrbMap

# 仅用于首轮对照。单位按小地图像素计，转换到参考图后再比较位移。
MAX_GAP = timedelta(milliseconds=600)
MAX_SPEED = 220.0
JITTER = 5.0
SHORT_LOSS = timedelta(milliseconds=300)


def marker_error(view: Frame) -> str | None:
    """标记唯一且居中时，才允许用小地图圆心定位。"""
    players = player_candidates(view)
    if len(players) != 1:
        return "ambiguous_player" if players else "player_not_found"
    side = view.info.size[0]
    if dist(players[0], view.info.to_source(side // 2, side // 2)) > side * 0.035:
        return "off_center"
    return None


class Tracker:
    def __init__(self, method: str, atlas: Frame, side: int, scale: float, seed: Pixel | None):
        if method not in ("orb", "edge", "hybrid"):
            raise ValueError("未知定位算法")
        orb_type = HybridOrbMap if method == "hybrid" else OrbMap
        self.orb = orb_type(atlas, side, scale) if method != "edge" else None
        self.edge = EdgeMap(atlas, side, scale) if method != "orb" else None
        self.scale = scale
        # 只有局部搜索使用人工起点，纯 ORB 每次都从全图定位。
        self.anchor = Match("seed", seed) if self.edge and seed is not None else None
        self.anchor_at: datetime | None = None
        self.pending: Match | None = None
        self.previous_at: datetime | None = None
        self.lost = False
        self.short_occlusion = False

    def reset(self) -> None:
        """换图、失序或长时间中断后，不能再把上一次定位当作搜索中心。"""
        self.anchor = None
        self.anchor_at = None
        self.pending = None
        self.previous_at = None
        self.lost = True
        self.short_occlusion = False

    def _observe(self, view: Frame) -> Match:
        reason = marker_error(view)
        if reason:
            return Match("marker", reason=reason)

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

    def _corroborated(self, view: Frame, result: Match) -> bool:
        # 只允许短暂遮挡后沿原位置恢复。局部搜索由旧锚点启动，不拿 ORB 答案当种子。
        if (not self.short_occlusion or self.pending is not None or self.edge is None
                or self.anchor is None or self.anchor.method == "seed" or self.anchor_at is None
                or view.info.captured_at - self.anchor_at > SHORT_LOSS
                or result.method != "orb" or (result.inliers or 0) < 30):
            return False
        local = self.edge.locate(view, self.anchor.point, self.anchor.rotation_deg)
        return (local.point is not None and (local.edge_score or 0) >= 0.85
                and dist(result.point, local.point) <= 2 * self.scale)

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
            self.short_occlusion = (
                (not self.lost and result.reason == "player_not_found")
                or (self.short_occlusion and self.pending is None
                    and result.reason in ("player_not_found", "no_landmarks"))
            )
            self.pending = None
            self.lost = True
            return result

        # 跳变或缺乏独立证据时仍等待下一帧，待确认位置不能更新搜索中心。
        jumped = (
            self.anchor is not None and self.anchor.method != "seed" and self.anchor_at is not None
            and not self._near(result, self.anchor, now - self.anchor_at)
        )
        if jumped or (self.lost and not self._corroborated(view, result)):
            if self.pending is None or not self._near(result, self.pending, now - previous_at):
                self.pending = result
                self.lost = True
                return replace(result, point=None, reason="confirming")

        self.anchor = result
        self.anchor_at = now
        self.pending = None
        self.lost = False
        self.short_occlusion = False
        return result
