"""像素只在视觉模块中使用。定位与规划仅持有不依赖 NumPy 的 FrameInfo。"""

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

import numpy as np
from numpy.typing import NDArray

from .models import BoundingBox, FrameInfo

type Image = NDArray[np.uint8]


def validate_image(image: Image) -> None:
    if not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.size == 0:
        raise ValueError("图像必须是非空的 uint8 数组")
    if image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("图像必须采用 BGR 三通道格式")


@dataclass(frozen=True, slots=True, eq=False)
class Frame:
    info: FrameInfo
    _data: bytes = field(repr=False)

    def __post_init__(self) -> None:
        width, height = self.info.source_size
        if not isinstance(self._data, bytes) or len(self._data) != width * height * 3:
            raise ValueError("帧数据与原图尺寸不一致")

    @classmethod
    def from_image(
        cls, image: Image, *, source: str = "memory", captured_at: datetime | None = None,
        calibration_id: str | None = None,
    ) -> "Frame":
        validate_image(image)
        height, width = image.shape[:2]
        info = FrameInfo(
            source, (width, height), BoundingBox(0, 0, width, height),
            captured_at=datetime.now(UTC) if captured_at is None else captured_at,
            calibration_id=calibration_id,
        )
        # 摄像头或调用方可能复用输入数组。只在接收时复制一次，多个识别器共享只读像素。
        return cls(info, image.tobytes())

    @property
    def pixels(self) -> Image:
        width, height = self.info.source_size
        image = np.frombuffer(self._data, dtype=np.uint8).reshape(height, width, 3)
        region = self.info.region
        return image[region.y:region.y + region.height, region.x:region.x + region.width]

    def crop(self, region: BoundingBox) -> "Frame":
        return replace(self, info=self.info.crop(region))
