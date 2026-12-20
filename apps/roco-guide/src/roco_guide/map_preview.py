"""固定比例的瓦片视口。所有坐标均使用当前缩放级别的瓦片编号。"""

from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event

import cv2
import numpy as np

from .resources import read_tile, tile_paths
from .tiles import TileRegion

CELL = 76
COLUMNS = 8
ROWS = 6


def viewport(area: TileRegion, dx=0, dy=0) -> TileRegion:
    # 平移的最后一步允许不足半屏，保证边缘瓦片也能被选中。
    def origin(start, count, size):
        return max(1 - 2**31, min(2**31 - size, start + (count - size) // 2))

    return TileRegion(area.layer, area.zoom, origin(area.left + dx, area.columns, COLUMNS),
                      origin(area.top + dy, area.rows, ROWS), COLUMNS, ROWS)


def selection(view: TileRegion, start: tuple[int, int], end: tuple[int, int]) -> TileRegion:
    """鼠标可移出画布，边缘裁剪后按首尾所在格闭区间取整。"""
    def span(a, b, limit):
        first, last = sorted(max(0, min(v // CELL, limit - 1)) for v in (a, b))
        return first, last - first + 1

    x, width = span(start[0], end[0], view.columns)
    y, height = span(start[1], end[1], view.rows)
    return TileRegion(view.layer, view.zoom, view.left + x, view.top + y, width, height)


def render(directory: Path, view: TileRegion, cancel: Event | None = None):
    """只读取可见范围的本地缓存，逐块缩小以限制峰值内存。"""
    if directory.exists() and not directory.is_dir():
        raise ValueError("瓦片目录不能是文件")
    paths = tile_paths(directory, view, bwiki=True)
    image = np.full((view.rows * CELL, view.columns * CELL, 3), (53, 39, 20), np.uint8)
    states = []
    for index, path in enumerate(paths):
        if cancel and cancel.is_set():
            raise CancelledError
        row, col = divmod(index, view.columns)
        y, x = row * CELL, col * CELL
        try:
            tile = read_tile(path)
        except FileNotFoundError:
            states.append("缺失")
        except (ValueError, OSError):
            states.append("异常")
        else:
            image[y:y + CELL, x:x + CELL] = cv2.resize(tile, (CELL, CELL), interpolation=cv2.INTER_AREA)
            states.append("")
    return image, states
