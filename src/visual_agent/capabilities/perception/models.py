"""只保留检测依据和位置，观察结果可直接序列化，不携带原始像素。"""

from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

type Method = Literal["template", "orb"]


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """画面局部像素坐标，左上角包含在框内，右下边界不包含。"""

    x: int
    y: int
    width: int
    height: int

    def fits(self, size: tuple[int, int]) -> bool:
        width, height = size
        return (
            all(type(n) is int for n in (self.x, self.y, self.width, self.height))
            and 0 <= self.x < self.x + self.width <= width
            and 0 <= self.y < self.y + self.height <= height
        )

    def contains_box(self, other: "BoundingBox") -> bool:
        """比较同一视图内的两个框，边界相同也视为包含。"""
        return (
            self.x <= other.x < other.x + other.width <= self.x + self.width
            and self.y <= other.y < other.y + other.height <= self.y + self.height
        )


@dataclass(frozen=True, slots=True)
class FrameInfo:
    """一次采集的身份与当前视图。region 始终使用原图像素坐标。"""

    source: str
    source_size: tuple[int, int]
    region: BoundingBox
    captured_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    frame_id: UUID = field(default_factory=uuid4)
    calibration_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.frame_id, UUID) or not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("帧需要有效的 ID 和来源")
        if self.calibration_id is not None and (
            not isinstance(self.calibration_id, str) or not self.calibration_id.strip()
        ):
            raise ValueError("标定版本不能为空")
        if not isinstance(self.captured_at, datetime) or self.captured_at.utcoffset() is None:
            raise ValueError("采集时间必须带时区")
        object.__setattr__(self, "captured_at", self.captured_at.astimezone(UTC))
        size = tuple(self.source_size)
        if len(size) != 2 or any(type(n) is not int or n <= 0 for n in size):
            raise ValueError("原图尺寸必须是两个正整数")
        object.__setattr__(self, "source_size", size)
        if not isinstance(self.region, BoundingBox) or not self.region.fits(size):
            raise ValueError("裁剪区域超出原图范围")

    @property
    def size(self) -> tuple[int, int]:
        return self.region.width, self.region.height

    def to_source(self, x: float, y: float) -> tuple[float, float]:
        return self.region.x + x, self.region.y + y

    def to_local(self, x: float, y: float) -> tuple[float, float]:
        return x - self.region.x, y - self.region.y

    def source_box(self, box: BoundingBox) -> BoundingBox:
        if not box.fits(self.size):
            raise ValueError("局部区域超出当前画面范围")
        return replace(box, x=self.region.x + box.x, y=self.region.y + box.y)

    def crop(self, region: BoundingBox) -> "FrameInfo":
        # 连续裁剪只累加偏移，不能刷新时间或分配新的帧 ID。
        return replace(self, region=self.source_box(region))

    def same_view(self, other: "FrameInfo") -> bool:
        """跨帧比较位置时，来源、原图尺寸、裁剪区域和标定必须一致。"""
        return (
            self.source == other.source and self.source_size == other.source_size
            and self.region == other.region and self.calibration_id == other.calibration_id
        )

    def is_fresh(self, max_age: timedelta, *, now: datetime | None = None) -> bool:
        current = datetime.now(UTC) if now is None else now
        if current.utcoffset() is None or max_age < timedelta(0):
            raise ValueError("检查时间必须带时区，最大帧龄不能为负")
        # 未来时间可能表示时钟不一致，不能当作刚刚采集的画面。
        return timedelta(0) <= current.astimezone(UTC) - self.captured_at <= max_age

    def to_dict(self) -> dict:
        return {
            **asdict(self), "frame_id": str(self.frame_id), "captured_at": self.captured_at.isoformat(),
        }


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
    # ORB 投影中心可能位于画面外。box 始终只描述可见部分。
    projected_center: tuple[float, float] | None = None
    frame: FrameInfo | None = None

    def __post_init__(self) -> None:
        # 兼容手工构造的单个观察。无来源时独立分配身份，不能靠尺寸或时间猜测同帧。
        if self.frame is None:
            info = FrameInfo(
                "memory", self.frame_size, BoundingBox(0, 0, *self.frame_size), self.observed_at,
            )
            object.__setattr__(self, "frame", info)
        elif not isinstance(self.frame, FrameInfo):
            raise ValueError("观察结果只能携带帧信息，不能携带原始画面")

    @property
    def found(self) -> bool:
        return self.box is not None

    def to_dict(self) -> dict:
        assert self.frame is not None
        return {
            **asdict(self), "observed_at": self.observed_at.isoformat(), "found": self.found,
            "frame": self.frame.to_dict(),
            "source_box": asdict(self.frame.source_box(self.box)) if self.box else None,
        }
