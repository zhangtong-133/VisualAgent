"""读取离线样本清单。时间相对录制起点，回放结果与本机日期、处理速度无关。"""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from visual_agent.capabilities.localization import GridMap, WorldModel
from visual_agent.capabilities.perception.models import BoundingBox

_ORIGIN = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Sample:
    image: Path
    calibration_id: str
    captured_at: datetime
    evaluated_at: datetime


# 标注与样本分开传递，识别和导航只接收 Sample。
type Case = tuple[Sample, WorldModel | None]


@dataclass(frozen=True, slots=True)
class Recording:
    grid: GridMap
    source_size: tuple[int, int]
    region: BoundingBox | None
    start_template: Path | None
    goal_template: Path | None
    max_age: timedelta
    frames: tuple[Case, ...]


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    # JSON 默认保留最后一个同名字段，这会悄悄替换图片、时间或人工标注。
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"回放清单包含重复字段 {key}")
        result[key] = value
    return result


def _fields(data: object, required: set[str], optional: tuple[str, ...] = ()) -> None:
    if not isinstance(data, dict):
        raise ValueError("需要 JSON 对象")
    if missing := required - data.keys():
        raise ValueError(f"缺少字段 {sorted(missing)}")
    if extra := data.keys() - required - set(optional):
        raise ValueError(f"未知字段 {sorted(extra)}")


def _text(data: dict, key: str) -> str:
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} 必须是非空字符串")
    return value


def _numbers(data: dict, key: str, count: int) -> tuple[int, ...]:
    values = data[key]
    if not isinstance(values, list) or len(values) != count or any(type(n) is not int for n in values):
        raise ValueError(f"{key} 必须包含 {count} 个整数")
    return tuple(values)


def _milliseconds(data: dict, key: str) -> timedelta:
    value = data[key]
    if type(value) is not int or value < 0:
        raise ValueError(f"{key} 必须是非负整数")
    try:
        return timedelta(milliseconds=value)
    except OverflowError as error:
        raise ValueError(f"{key} 超出可表示范围") from error


def _label(data: dict, grid: GridMap) -> WorldModel | None:
    if "expected" not in data:
        return None
    label = data["expected"]
    if label is None:
        # 显式 null 是负样本。即使识别出貌似可行的路线，也应计为错误引导。
        return WorldModel(grid, None, None)
    _fields(label, {"start", "goal"})
    start, goal = _numbers(label, "start", 2), _numbers(label, "goal", 2)
    if not grid.walkable(start) or not grid.walkable(goal):
        raise ValueError("标注坐标必须在地图可通行区域内")
    return WorldModel(grid, start, goal)


def _samples(root: Path, frames: object, grid: GridMap) -> Iterator[Case]:
    if not isinstance(frames, list) or not frames:
        raise ValueError("frames 必须是非空数组")
    for index, item in enumerate(frames):
        try:
            _fields(item, {"image", "calibration_id", "captured_ms", "evaluated_ms"}, ("expected",))
            sample = Sample(
                root / _text(item, "image"), _text(item, "calibration_id"),
                _ORIGIN + _milliseconds(item, "captured_ms"), _ORIGIN + _milliseconds(item, "evaluated_ms"),
            )
            yield sample, _label(item, grid)
        except (ValueError, OverflowError) as error:
            raise ValueError(f"frames[{index}] {error}") from error


def read_manifest(path: Path) -> dict:
    """应用可先取出自己的标定和标注，再把其余字段交给通用回放校验。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_fields)
    except (json.JSONDecodeError, RecursionError) as error:
        raise ValueError(f"回放清单 JSON 无效，{error}") from error
    if not isinstance(data, dict):
        raise ValueError("需要 JSON 对象")
    return data


def load_recording(path: Path, *, templates: bool = True) -> Recording:
    """默认读取双模板清单。自带识别逻辑的应用可单独使用画面、地图和标注。"""
    return parse_recording(read_manifest(path), path.parent, templates=templates)


def parse_recording(data: dict, root: Path, *, templates: bool = True) -> Recording:
    """校验已解码的清单，图片和地图路径相对于 root。"""
    required = {"map", "calibration_id", "source_size", "max_frame_age_ms", "frames"}
    if templates:
        required.update(("start_template", "goal_template"))
    _fields(data, required, ("region",))
    rows = (root / _text(data, "map")).read_text(encoding="utf-8-sig").splitlines()
    grid = GridMap(tuple(rows), _text(data, "calibration_id"))
    size = _numbers(data, "source_size", 2)
    region = BoundingBox(*_numbers(data, "region", 4)) if "region" in data else None
    view = region or BoundingBox(0, 0, *size)
    if not view.fits(size) or view.width < grid.width or view.height < grid.height:
        raise ValueError("地图区域须在原图内且每格至少一个像素")
    return Recording(
        grid, size, region,
        root / _text(data, "start_template") if templates else None,
        root / _text(data, "goal_template") if templates else None,
        _milliseconds(data, "max_frame_age_ms"), tuple(_samples(root, data["frames"], grid)),
    )
