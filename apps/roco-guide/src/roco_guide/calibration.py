"""标定使用原图像素。窗口缩放只影响鼠标与画布之间的换算。"""

import json
import os
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

from visual_agent.application.replay.manifest import read_manifest
from visual_agent.capabilities.perception.models import BoundingBox

from .output import write_new


def save_config(path: Path, data: dict) -> None:
    """新建时不覆盖，更新时只允许同类配置，避免将路线或清单改写成配置。"""
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    if not path.exists():
        write_new(path, payload)
        return
    if read_manifest(path).get("format") != data["format"]:
        raise ValueError("已有文件不是同类配置，请另选文件名")
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(payload)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@dataclass(frozen=True)
class Calibration:
    size: tuple[int, int]
    region: BoundingBox
    scale: float

    def __post_init__(self):
        if len(self.size) != 2 or any(type(v) is not int or v <= 0 for v in self.size):
            raise ValueError("需要有效的原图尺寸")
        box = self.region
        if not box.fits(self.size) or box.width != box.height or box.width < 96:
            raise ValueError("框选区域须为原图内至少 96 像素的正方形")
        if (type(self.scale) not in (int, float) or not isfinite(self.scale)
                or not 96 <= box.width * self.scale < float("inf")):
            raise ValueError("请检查比例，换算后的小地图边长须为至少 96 的有限数值")

    @property
    def identity(self) -> str:
        box = self.region
        return f"{self.size[0]}x{self.size[1]}-{box.x}-{box.y}-{box.width}-{float(self.scale)}"

    def save(self, path: Path) -> None:
        box = self.region
        save_config(path, {"format": "roco.calibration.v1", "size": self.size,
                           "region": [box.x, box.y, box.width, box.height], "scale": self.scale})

    @classmethod
    def load(cls, path: Path) -> "Calibration":
        data = read_manifest(path)
        if data.get("format") != "roco.calibration.v1":
            raise ValueError("标定文件格式或版本不兼容")
        try:
            if not isinstance(data["size"], list) or not isinstance(data["region"], list):
                raise ValueError("标定尺寸和区域须为数组")
            return cls(tuple(data["size"]), BoundingBox(*data["region"]), data["scale"])
        except (KeyError, TypeError, OverflowError) as exc:
            raise ValueError("标定参数无效") from exc


@dataclass(frozen=True)
class Viewport:
    size: tuple[int, int]
    rect: BoundingBox

    @classmethod
    def fit(cls, size: tuple[int, int], width: int, height: int) -> "Viewport":
        ratio = min(width / size[0], height / size[1])
        w, h = (max(1, round(v * ratio)) for v in size)
        return cls(size, BoundingBox((width - w) // 2, (height - h) // 2, w, h))

    def original(self, x: int, y: int) -> tuple[int, int]:
        # 右下端是开区间边界，允许取原图宽高。
        box = self.rect
        w, h = self.size
        return (min(w, max(0, round((x - box.x) * w / box.width))),
                min(h, max(0, round((y - box.y) * h / box.height))))

    def square(self, start: tuple[int, int], end: tuple[int, int]) -> BoundingBox:
        x, y = start
        dx, dy = end[0] - x, end[1] - y
        side = min(max(abs(dx), abs(dy)), x if dx < 0 else self.size[0] - x,
                   y if dy < 0 else self.size[1] - y)
        return BoundingBox(x - side if dx < 0 else x, y - side if dy < 0 else y, side, side)
