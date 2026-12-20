"""可迁移的导航配置。文件路径相对于配置所在目录，标定和进度各自单独保存。"""

import os
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from visual_agent.application.replay.manifest import read_manifest

from .calibration import Calibration, save_config
from .follow import RouteFollower
from .live import Screen
from .minimap.auto_tracking import load_tracking_input
from .minimap.global_search import GlobalIndex
from .resources import MAX_TILES
from .routes import load_route
from .tiles import TileRegion

PATHS = ("route", "tiles", "points", "manifest", "calibration", "progress")


@dataclass(frozen=True)
class Profile:
    route: Path
    tiles: Path
    areas: tuple[TileRegion, ...]
    mode: str
    points: Path | None = None
    manifest: Path | None = None
    calibration: Path | None = None
    progress: Path | None = None
    radius: float = 2
    corridor: float = 12

    def __post_init__(self):
        if not self.route or not self.tiles:
            raise ValueError("请选择路线和瓦片目录")
        if self.mode not in ("simulation", "screen"):
            raise ValueError("请选择模拟输入或屏幕采集")
        if self.mode == "screen" and not self.calibration:
            raise ValueError("屏幕模式需要小地图标定")
        if self.mode == "simulation" and not self.manifest:
            raise ValueError("模拟模式需要回放清单")
        if not self.areas or len(set(self.areas)) != len(self.areas):
            raise ValueError("请添加至少一个样区，不可重复")
        if len({r.zoom for r in self.areas}) != 1 or sum(r.rows * r.columns for r in self.areas) > MAX_TILES:
            raise ValueError(f"样区须使用同一缩放级别，最多共 {MAX_TILES} 块瓦片")
        if (type(self.radius) not in (float, int) or type(self.corridor) not in (float, int)
                or not 0 < self.radius < self.corridor < float("inf")):
            raise ValueError("到达半径须大于零且小于有限的偏航阈值")
        if self.progress and self.progress in (self.route, self.points, self.manifest, self.calibration):
            raise ValueError("进度文件不能与输入文件相同")

    def save(self, path: Path) -> None:
        if path.resolve() in (p.resolve() for key in PATHS if (p := getattr(self, key)) is not None):
            raise ValueError("导航配置需与其他文件分开保存")
        data = asdict(self)
        for key in PATHS:
            value = getattr(self, key)
            if value is not None:
                try:
                    data[key] = Path(os.path.relpath(value, path.parent)).as_posix()
                except ValueError:  # Windows 跨盘符路径不能表示为相对路径。
                    data[key] = str(value.resolve())
        save_config(path, {"format": "roco.profile.v1", **data})

    @classmethod
    def load(cls, path: Path) -> "Profile":
        data = read_manifest(path)
        if data.pop("format", None) != "roco.profile.v1":
            raise ValueError("导航配置格式或版本不兼容")
        try:
            for key in PATHS:
                value = data.get(key)
                if value is not None:
                    if not isinstance(value, str) or not value.strip():
                        raise ValueError("配置中的路径不能为空")
                    data[key] = (path.parent / value).resolve()
            areas = data["areas"]
            if not isinstance(areas, list):
                raise ValueError("样区列表无效")
            for area in areas:
                if not isinstance(area, dict) or not isinstance(area.get("layer"), str) or any(
                    type(area[k]) is not int for k in ("zoom", "left", "top", "columns", "rows")
                ):
                    raise ValueError("请检查样区参数")
            data["areas"] = tuple(TileRegion(**area) for area in areas)
            profile = cls(**data)
            if profile.progress == path.resolve():
                raise ValueError("进度文件不能指向导航配置")
            return profile
        except (KeyError, TypeError, OverflowError) as exc:
            raise ValueError("导航配置缺少必要参数或参数类型错误") from exc

    def source(self):
        settings = Calibration.load(self.calibration) if self.calibration else None
        if self.mode == "screen":
            return Screen(settings.region, settings.size, settings.identity), settings.scale, settings.identity
        recording, scale = load_tracking_input(self.manifest, None)
        if settings:
            if settings.size != recording.source_size:
                raise ValueError("标定截图尺寸与模拟输入不一致")
            # 保留样本的时间和来源标识，只覆盖小地图裁剪区域及比例。
            recording = replace(recording, region=settings.region)
            scale = settings.scale
        return recording, scale, recording.grid.calibration_id

    def prepare(self):
        """工作线程只构造数据，不打开设备或调用任何 Tk 控件。"""
        route = load_route(self.route, self.points)
        follower = RouteFollower(route, radius=self.radius, corridor=self.corridor)
        source, scale, calibration_id = self.source()
        index = GlobalIndex(self.tiles, list(self.areas), source.region.width, scale, calibration_id=calibration_id)
        return route.name, index, source, follower, self.progress
