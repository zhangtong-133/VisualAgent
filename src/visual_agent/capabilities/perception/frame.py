"""像素只在视觉模块中使用。定位与规划仅持有不依赖 NumPy 的 FrameInfo。"""

from dataclasses import InitVar, dataclass, field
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
class _Capture:
    """原始帧信息和像素只在采集时绑定一次，视图不能单独替换其中一项。"""

    info: FrameInfo
    data: bytes = field(repr=False)


@dataclass(frozen=True, slots=True, eq=False)
class Frame:
    _capture: _Capture = field(repr=False)
    region: InitVar[BoundingBox]
    info: FrameInfo = field(init=False)

    def __post_init__(self, region: BoundingBox) -> None:
        if not isinstance(self._capture, _Capture):
            raise ValueError("请通过 Frame.from_image 创建帧")
        original = self._capture.info
        info = original if region == original.region else original.crop(region)
        object.__setattr__(self, "info", info)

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
        return cls(_Capture(info, image.tobytes()), info.region)

    @property
    def pixels(self) -> Image:
        width, height = self.info.source_size
        image = np.frombuffer(self._capture.data, dtype=np.uint8).reshape(height, width, 3)
        region = self.info.region
        return image[region.y:region.y + region.height, region.x:region.x + region.width]

    def crop(self, region: BoundingBox) -> "Frame":
        return Frame(self._capture, self.info.source_box(region))
