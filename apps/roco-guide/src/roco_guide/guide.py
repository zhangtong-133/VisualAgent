"""在独立标定的参考图上定位。目标和可通行区域来自配置，不从美术纹理猜测。"""

from dataclasses import dataclass
from time import perf_counter_ns

from visual_agent.application.replay.report import Hint
from visual_agent.capabilities.localization import Cell, GridMap, WorldModel, grid_cell
from visual_agent.capabilities.localization.registration import Alignment, MapReference, Pixel
from visual_agent.capabilities.navigation import Guidance
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox

from .marker import map_view, player_candidates

# 当前离线样本中为地标配准和箭头中心误差预留的参考图像素数。
CELL_MARGIN_PX = 4


@dataclass(frozen=True, slots=True)
class Position:
    player_pixel: Pixel | None
    reference_pixel: Pixel | None
    matches: int
    inliers: int
    scale: float | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class RouteHint(Hint):
    position: Position | None = None
    next_screen: Pixel | None = None


def locate(reference: MapReference, frame: Frame) -> tuple[Position, Alignment]:
    """地图和箭头必须来自当前帧的同一视图。配准失败时仍保留匹配统计。"""
    view = map_view(frame)
    alignment = reference.align(view)
    point = mapped = None
    reason = alignment.reason
    if reason is None:
        candidates = player_candidates(view)
        if len(candidates) == 1:
            point = candidates[0]
            mapped = alignment.project(point)
            if mapped is None:
                reason = "outside_landmarks"
        else:
            reason = "ambiguous_player" if candidates else "player_not_found"
    position = Position(point, mapped, alignment.matches, alignment.inliers, alignment.scale, reason)
    return position, alignment


class RouteAdvisor:
    def __init__(self, reference: MapReference, grid: GridMap, bounds: BoundingBox, goal: Cell):
        if not bounds.fits(reference.info.source_size):
            raise ValueError("地图区域超出参考图")
        if min(bounds.width / grid.width, bounds.height / grid.height) <= 2 * CELL_MARGIN_PX:
            raise ValueError(f"栅格过密，每格的宽高须大于 {2 * CELL_MARGIN_PX} 个参考图像素")
        if not grid.walkable(goal):
            raise ValueError("目标必须在可通行的格子中")
        if reference.info.calibration_id != grid.calibration_id:
            raise ValueError("参考图和地图标定版本不一致")
        self.reference = reference
        self.grid = grid
        self.bounds = bounds
        self.goal = goal

    def _cell(self, point: Pixel) -> tuple[Cell | None, str | None]:
        cell = grid_cell(self.grid, self.bounds, point)
        if cell is None:
            return None, "outside_map"
        # 误差范围跨越分格线时不强行选边。
        x, y = point
        margin = CELL_MARGIN_PX
        for corner in ((x - margin, y - margin), (x + margin, y + margin)):
            if grid_cell(self.grid, self.bounds, corner) != cell:
                return None, "uncertain_cell"
        return cell, None

    def _center(self, cell: Cell) -> Pixel:
        x, y = cell
        return (
            self.bounds.x + (x + 0.5) * self.bounds.width / self.grid.width,
            self.bounds.y + (y + 0.5) * self.bounds.height / self.grid.height,
        )

    def __call__(self, frame: Frame, times: dict[str, int]) -> RouteHint:
        started = perf_counter_ns()
        position, alignment = locate(self.reference, frame)
        times["match"] = perf_counter_ns() - started
        if position.reference_pixel is None:
            return RouteHint(reason=position.reason, position=position)

        started = perf_counter_ns()
        start, reason = self._cell(position.reference_pixel)
        times["localize"] = perf_counter_ns() - started
        if start is None:
            return RouteHint(reason=reason, position=position)

        started = perf_counter_ns()
        guidance = Guidance(WorldModel(self.grid, start, self.goal, frame=alignment.current))
        next_cell = guidance.next_cell
        reason = guidance.route.reason
        screen = None
        if next_cell is not None:
            screen = alignment.to_screen(self._center(next_cell))
            if screen is None:
                # 地图上有路线，但画面没有足够证据支撑下一步的具体位置。
                next_cell = None
                reason = "next_not_visible"
        times["plan"] = perf_counter_ns() - started
        return RouteHint(
            start=start, goal=self.goal, next_cell=next_cell, arrived=guidance.arrived,
            reason=reason, position=position, next_screen=screen,
        )
