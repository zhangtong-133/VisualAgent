"""将地图区域内的识别框映射到栅格坐标，不依赖具体图像算法。"""

from visual_agent.capabilities.perception.models import Observation

from .world import Cell, GridMap, WorldModel


def _locate(grid: GridMap, observation: Observation) -> Cell | None:
    box = observation.box
    if box is None:
        return None
    width, height = observation.frame_size
    if not (0 <= box.x < box.x + box.width <= width and 0 <= box.y < box.y + box.height <= height):
        raise ValueError("识别框必须完整位于地图画面内")

    # 用两倍中心坐标参与整除，保留奇数宽高产生的半像素，避免提前取整跨格。
    x = (2 * box.x + box.width) * grid.width // (2 * width)
    y = (2 * box.y + box.height) * grid.height // (2 * height)
    return x, y


def localize(grid: GridMap, start: Observation, goal: Observation) -> WorldModel:
    """调用方须从同一帧、同一地图区域识别两个标记。"""
    if start.frame_size != goal.frame_size:
        raise ValueError("起点与终点必须使用相同尺寸的地图画面")
    width, height = start.frame_size
    if width < grid.width or height < grid.height:
        raise ValueError("地图画面的每个格子至少需要一个像素")
    return WorldModel(grid, _locate(grid, start), _locate(grid, goal))
