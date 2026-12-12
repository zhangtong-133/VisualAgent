"""将地图区域内的识别框映射到栅格坐标，不依赖具体图像算法。"""

from datetime import datetime, timedelta

from visual_agent.capabilities.perception.models import BoundingBox, Observation

from .world import Cell, GridMap, WorldModel


def _cell_index(pixel: float, extent: int, count: int) -> int:
    # 用已知浮点值的精确分数做整除，避免乘法舍入把分界线左侧的点推入下一格。
    numerator, denominator = pixel.as_integer_ratio()
    return numerator * count // (denominator * extent)


def grid_cell(grid: GridMap, bounds: BoundingBox, point: tuple[float, float]) -> Cell | None:
    """把原图上的像素点映射到指定地图区域，右边界和下边界不属于地图。"""
    if bounds.width < grid.width or bounds.height < grid.height:
        raise ValueError("地图画面的每个格子至少需要一个像素")
    x, y = point
    if not (bounds.x <= x < bounds.x + bounds.width and bounds.y <= y < bounds.y + bounds.height):
        return None
    return (
        _cell_index(x - bounds.x, bounds.width, grid.width),
        _cell_index(y - bounds.y, bounds.height, grid.height),
    )


def _locate(grid: GridMap, observation: Observation) -> Cell | None:
    box = observation.box
    if box is None:
        return None
    width, height = observation.frame_size
    if not box.fits(observation.frame_size):
        raise ValueError("识别框必须完整位于地图画面内")

    # 优先用完整投影的中心。框被裁剪后，可见区域的中心可能已落入相邻格。
    center = observation.projected_center or (box.x + box.width / 2, box.y + box.height / 2)
    return grid_cell(grid, BoundingBox(0, 0, width, height), center)


def localize(
    grid: GridMap, start: Observation, goal: Observation, *,
    max_age: timedelta | None = None, now: datetime | None = None,
) -> WorldModel:
    """先验证两次识别的采集依据，再按地图局部坐标投影。"""
    frame = start.frame
    if frame is None or frame != goal.frame:
        raise ValueError("起点与终点必须来自同一帧、同一裁剪区域和标定版本")
    if start.frame_size != frame.size or goal.frame_size != frame.size:
        raise ValueError("识别结果与帧的区域尺寸不一致")
    if max_age is not None and not frame.is_fresh(max_age, now=now):
        raise RuntimeError("画面已过期或采集时间晚于当前时间，请重新采集")
    width, height = frame.size
    if width < grid.width or height < grid.height:
        raise ValueError("地图画面的每个格子至少需要一个像素")
    origin = _locate(grid, start)
    destination = _locate(grid, goal)
    # 两个模板可能只是同一图标的不同裁剪。一个框完全包含另一个框时，缺少独立定位依据。
    if start.box is not None and goal.box is not None and (
        start.box.contains_box(goal.box) or goal.box.contains_box(start.box)
    ):
        return WorldModel(grid, None, None, ambiguous_markers=True, frame=frame)
    ambiguous = "ambiguous_match" in (start.reason, goal.reason)
    return WorldModel(grid, origin, destination, ambiguous_markers=ambiguous, frame=frame)
