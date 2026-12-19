"""Wiki 瓦片拼图的世界坐标与局部像素转换。"""

from dataclasses import dataclass
from math import isfinite

TILE_SIZE = 256


@dataclass(frozen=True)
class TileRegion:
    layer: str
    zoom: int
    left: int
    top: int
    columns: int
    rows: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "layer", self.layer.strip())
        if not self.layer or self.columns <= 0 or self.rows <= 0:
            raise ValueError("图层不能为空，瓦片列数和行数必须为正")
        if not 0 <= self.zoom <= 30:
            raise ValueError("缩放级别须在 0 到 30 之间")
        if any(abs(v) >= 2**31 for v in (self.left, self.top, self.columns, self.rows)):
            raise ValueError("瓦片参数超出范围")

    @property
    def scale(self) -> float:
        return 2 ** self.zoom / 128

    def to_pixel(self, x: float, y: float) -> tuple[float, float]:
        # Wiki 的 Y 轴向下。按拼图实际起始瓦片平移，负坐标也不截断。
        px = x * self.scale - self.left * TILE_SIZE
        py = y * self.scale - self.top * TILE_SIZE
        if not isfinite(px) or not isfinite(py):
            raise ValueError("投影结果超出范围")
        return px, py

    def to_world(self, px: float, py: float) -> tuple[float, float]:
        return ((px + self.left * TILE_SIZE) / self.scale,
                (py + self.top * TILE_SIZE) / self.scale)

    def contains(self, px: float, py: float) -> bool:
        return 0 <= px < self.columns * TILE_SIZE and 0 <= py < self.rows * TILE_SIZE
