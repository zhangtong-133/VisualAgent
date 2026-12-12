"""从本地录像等间隔取样，隐藏小地图区域以外的像素。不打开桌面或摄像头。"""

import json
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from visual_agent.capabilities.localization.registration import Pixel
from visual_agent.capabilities.perception.models import BoundingBox
from visual_agent.capabilities.perception.sources import read_image

from .dataset import load_dataset


def _sample(video: Path, root: Path, box: BoundingBox, interval_ms: int) -> tuple[tuple[int, int], list]:
    if not video.is_file():
        raise ValueError("请指定本地录像文件")
    if interval_ms <= 0:
        raise ValueError("抽帧间隔必须为正整数")
    capture = cv2.VideoCapture(str(video.resolve()))
    size = None
    frames = []
    try:
        fps = capture.get(cv2.CAP_PROP_FPS)
        if not capture.isOpened() or not isfinite(fps) or fps <= 0:
            raise ValueError("无法读取录像或帧率")
        index = next_ms = 0
        previous = -1
        while True:
            ok, image = capture.read()
            if not ok:
                break
            current_size = image.shape[1], image.shape[0]
            if size is None:
                size = current_size
                if not box.fits(size):
                    raise ValueError("小地图裁剪区域超出录像范围")
            if current_size != size:
                raise ValueError("录像分辨率发生变化，请分段导入")

            # 优先使用解码器时间戳。部分编解码器只返回 0，按帧序号及帧率退化估计。
            timestamp = capture.get(cv2.CAP_PROP_POS_MSEC)
            if not isfinite(timestamp) or timestamp <= previous:
                timestamp = index * 1000 / fps
            previous = timestamp
            index += 1
            if round(timestamp) < next_ms:
                continue
            ms = round(timestamp)
            next_ms = (ms // interval_ms + 1) * interval_ms
            # 保留原分辨率，避免把 192 像素的裁剪图误当成完整屏幕估计箭头尺寸。
            region = np.s_[box.y:box.y + box.height, box.x:box.x + box.width]
            masked = np.zeros_like(image)
            masked[region] = image[region]
            name = f"{ms:08}.png"
            (root / name).write_bytes(cv2.imencode(".png", masked)[1].tobytes())
            frames.append({"image": name, "calibration_id": "capture",
                           "captured_ms": ms, "evaluated_ms": ms})
    finally:
        capture.release()
    if not frames:
        raise ValueError("录像没有可用画面")
    return size, frames


def extract(video: Path, reference: Path, output: Path, region: BoundingBox, *,
            interval_ms: int = 200, scale: float = 1.0, seed: Pixel | None = None) -> dict:
    if output.exists():
        raise FileExistsError(f"导出目录已存在 {output}")
    if region.width != region.height or region.width < 96:
        raise ValueError("小地图需要边长至少 96 像素的正方形区域")
    atlas = read_image(reference)
    output.parent.mkdir(parents=True, exist_ok=True)
    # 在同一文件系统内暂存。解码或标定失败时不留下半份清单，也不覆盖已有样本。
    with TemporaryDirectory(dir=output.parent) as tmp:
        root = Path(tmp) / "frames"
        root.mkdir()
        size, frames = _sample(video, root, region, interval_ms)
        (root / "reference.png").write_bytes(cv2.imencode(".png", atlas)[1].tobytes())
        # 未标注通行性时不给任何路线建议。单个阻塞格只用于兼容通用回放清单。
        (root / "grid.txt").write_text("#", encoding="utf-8")
        settings = {"reference": "reference.png", "scale": scale}
        if seed is not None:
            settings["seed"] = seed
        path = root / "minimap.json"
        path.write_text(json.dumps({
            "map": "grid.txt", "source_size": size,
            "region": [region.x, region.y, region.width, region.height],
            "calibration_id": "capture", "max_frame_age_ms": 250,
            "minimap": settings, "frames": frames,
        }, indent=2), encoding="utf-8")
        load_dataset(path)
        root.rename(output)
    return {"manifest": str(output / "minimap.json"), "frames": len(frames), "source_size": size}
