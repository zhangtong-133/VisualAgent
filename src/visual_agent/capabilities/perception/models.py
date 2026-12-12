"""只保留检测依据和位置，观察结果可直接序列化，不携带原始像素。"""

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Literal

type Method = Literal["template", "orb"]


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """画面局部像素坐标，左上角包含在框内，右下边界不包含。"""

    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class Observation:
    observed_at: datetime
    target: str
    frame_size: tuple[int, int]
    method: Method
    threshold: float
    score: float | None
    box: BoundingBox | None
    reason: str | None = None
    matches: int | None = None
    inliers: int | None = None

    @property
    def found(self) -> bool:
        return self.box is not None

    def to_dict(self) -> dict:
        return {**asdict(self), "observed_at": self.observed_at.isoformat(), "found": self.found}
