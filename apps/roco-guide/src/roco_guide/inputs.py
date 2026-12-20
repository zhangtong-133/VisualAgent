"""屏幕与离线回放共用的导航输入定义。"""

from dataclasses import dataclass
from pathlib import Path

from visual_agent.application.replay.manifest import Recording, parse_recording, read_manifest
from visual_agent.capabilities.perception.models import BoundingBox


@dataclass(frozen=True)
class Screen:
    region: BoundingBox
    size: tuple[int, int]
    calibration_id: str


def load_tracking_input(path: Path, scale: float | None) -> tuple[Recording, float]:
    data = read_manifest(path)
    config = data.pop("minimap", {})
    if not isinstance(config, dict):
        raise ValueError("minimap 必须是标定对象")
    if scale is None:
        scale = config.get("scale", 1.0)
    if type(scale) not in (int, float):
        raise ValueError("scale 必须是数值")
    try:
        scale = float(scale)
    except OverflowError as error:
        raise ValueError("scale 超出范围") from error
    # 忽略单图标注、路线目标和已知起点，保留通用回放的时间、图层标定和尺寸校验。
    frames = data.get("frames")
    if isinstance(frames, list):
        for item in frames:
            if isinstance(item, dict):
                for key in ("position", "scene", "expected"):
                    item.pop(key, None)
    recording = parse_recording(data, path.parent, templates=False)
    region = recording.region
    if region is None or region.width != region.height:
        raise ValueError("需要正方形小地图 region")
    return recording, scale
