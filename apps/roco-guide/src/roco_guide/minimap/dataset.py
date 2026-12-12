"""从回放清单中分离小地图标定与逐帧真值。"""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from visual_agent.application.replay.manifest import Recording, parse_recording, read_manifest
from visual_agent.capabilities.localization import Cell
from visual_agent.capabilities.localization.registration import Pixel
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.sources import read_image


@dataclass(frozen=True, slots=True)
class Label:
    # 省略 position 不参与评分，显式 null 要求停止定位。
    labelled: bool
    point: Pixel | None
    scene: str | None


@dataclass(frozen=True, slots=True)
class Dataset:
    recording: Recording
    reference: Frame
    scale: float
    seed: Pixel | None
    goal: Cell | None
    tolerance_px: float
    labels: tuple[Label, ...]


def _number(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def _point(value: object, size: tuple[int, int], field: str) -> Pixel:
    if not (isinstance(value, list) and len(value) == 2 and
            all(_number(v) and 0 <= v < limit for v, limit in zip(value, size))):
        raise ValueError(f"{field} 需要底图范围内的两个像素坐标")
    return tuple(value)


def load_dataset(path: Path) -> Dataset:
    data = read_manifest(path)
    config = data.pop("minimap", None)
    if not isinstance(config, dict) or set(config) - {"reference", "scale", "seed", "goal", "tolerance_px"}:
        raise ValueError("缺少 minimap 标定或包含未知设置")
    reference = config.get("reference")
    if not isinstance(reference, str) or not reference.strip():
        raise ValueError("需要指定 minimap.reference 底图文件")
    scale = config.get("scale", 1.0)
    tolerance = config.get("tolerance_px", 5.0)
    if not _number(scale) or scale <= 0 or not _number(tolerance) or tolerance <= 0:
        raise ValueError("scale 和 tolerance_px 必须是正数")

    # 识别器只接触校验后的 Frame。位置和场景说明留到所有决策结束后使用。
    raw_labels = []
    frames = data.get("frames")
    if not isinstance(frames, list):
        raise ValueError("frames 必须是非空数组")
    for index, item in enumerate(frames):
        if not isinstance(item, dict):
            raise ValueError(f"frames[{index}] 需要 JSON 对象")
        raw_labels.append(("position" in item, item.pop("position", None), item.pop("scene", None)))
    recording = parse_recording(data, path.parent, templates=False)
    region = recording.region
    if region is None or region.width != region.height or region.width < 96:
        raise ValueError("region 需要完整小地图的正方形裁剪框，边长至少 96 像素")
    atlas = Frame.from_image(read_image(path.parent / reference), source="reference",
                             calibration_id=recording.grid.calibration_id)
    size = atlas.info.size
    if not 96 <= region.width * scale <= min(size):
        raise ValueError("按 scale 换算的小地图边长须至少为 96 像素且不超过底图短边")
    seed = _point(config["seed"], size, "seed") if "seed" in config else None
    goal = None
    if "goal" in config:
        cell = config["goal"]
        if (not isinstance(cell, list) or len(cell) != 2 or any(type(n) is not int for n in cell)
                or not recording.grid.walkable(tuple(cell))):
            raise ValueError("goal 需要地图中可通行的目标格子")
        goal = tuple(cell)
    elif any(expected is not None for _, expected in recording.frames):
        raise ValueError("评估路线提示时须指定 minimap.goal")

    labels = []
    for index, (labelled, point, scene) in enumerate(raw_labels):
        if scene is not None and not isinstance(scene, str):
            raise ValueError(f"frames[{index}].scene 应为场景名称")
        if point is not None:
            point = _point(point, size, f"frames[{index}].position")
        labels.append(Label(labelled, point, scene))
    return Dataset(recording, atlas, scale, seed, goal, tolerance, tuple(labels))
