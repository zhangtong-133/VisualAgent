"""把本地图片和 DXcam 单帧采集统一为 OpenCV 使用的 BGR 数组。"""

from collections.abc import Callable
from pathlib import Path
from time import sleep

import cv2
import numpy as np

from .frame import Frame, Image


def read_frame(path: Path | None = None, *, screen: bool = False) -> Frame:
    """文件和屏幕都在读取完成时建立快照，只有显式请求才允许采集屏幕。"""
    if screen and path is None:
        return _grab_screen(lambda pixels: Frame.from_image(pixels, source="screen"))
    if not screen and path is not None:
        return Frame.from_image(read_image(path), source="file")
    raise ValueError("须指定且仅指定一个画面来源")


def read_image(path: Path) -> Image:
    # 由 pathlib 处理中文路径，OpenCV 只负责解码。
    data = path.read_bytes()
    try:
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    except cv2.error as error:
        raise ValueError(f"图片解码失败 {path}") from error
    if image is None:
        raise ValueError(f"无法读取有效图片 {path}")
    return image


def capture_screen() -> Image:
    """兼容单次识别的数组接口，返回独立于采集设备的可写副本。"""
    return _grab_screen(lambda pixels: pixels.copy())


def _grab_screen[T](snapshot: Callable[[Image], T]) -> T:
    """只采一帧。没有新帧时短暂重试，避免把采集失败误报成目标不存在。"""
    try:
        import dxcam

        with dxcam.create(output_color="BGR") as camera:
            for _ in range(10):
                frame = camera.grab(new_frame_only=False)
                if frame is not None:
                    # 驱动退出时可能复用缓冲区，必须在释放前记录时间并固定像素。
                    return snapshot(frame)
                sleep(0.02)
    except ImportError as error:
        raise RuntimeError("屏幕采集需要在 Windows 安装 visual-agent[vision]") from error
    except Exception as error:
        raise RuntimeError(f"DXcam 采集失败，{error}") from error
    raise RuntimeError("DXcam 未返回画面，请检查当前桌面是否可用")
