"""在已缓存的多个样区中搜索单帧位置。每次查询独立，不依赖上一帧或路线。"""

from dataclasses import dataclass
from functools import cached_property
from itertools import combinations
from math import dist, isfinite
from pathlib import Path

from visual_agent.capabilities.localization.registration import Pixel
from visual_agent.capabilities.perception.frame import Frame

from ..render import stitch
from ..resources import MAX_TILES
from ..tiles import TILE_SIZE, TileRegion
from .matching import HybridOrbMap, brighten, orb_candidates
from .tracking import marker_error


@dataclass(frozen=True)
class GlobalFix:
    reason: str | None = None
    region: TileRegion | None = None
    world: Pixel | None = None
    pixel: Pixel | None = None
    rotation_deg: float | None = None
    inliers: int = 0


class GlobalIndex:
    def __init__(self, root: Path, regions: list[TileRegion], side: int, scale: float,
                 *, calibration_id: str | None = None):
        regions = list(dict.fromkeys(regions))
        if not regions or len({r.zoom for r in regions}) != 1:
            raise ValueError("需要同一缩放级别的样区")
        if sum(r.columns * r.rows for r in regions) > MAX_TILES:
            raise ValueError(f"索引总量不能超过 {MAX_TILES} 张瓦片")
        if side < 96 or not isfinite(scale) or side * scale < 96:
            raise ValueError("小地图边长和按比例换算的底图范围均须至少 96 像素")
        self.side = side
        self.scale = scale
        self.calibration_id = calibration_id
        self.maps = {}
        for region in regions:
            if side * scale > min(region.columns, region.rows) * TILE_SIZE:
                raise ValueError("样区短边小于小地图的底图范围")
            atlas = Frame.from_image(stitch(root, region), calibration_id=calibration_id)
            self.maps[region] = HybridOrbMap(atlas, side, scale)
        # 所有样区共用同一小地图标定与圆形掩码。
        self.template = self.maps[regions[0]]

        self._normal = self._collect(False)

    @cached_property
    def _enhanced(self):
        return self._collect(True)

    def _collect(self, enhanced: bool):
        owners = []
        tiles = []
        for region, atlas in self.maps.items():
            index = atlas.enhanced_index() if enhanced else atlas
            tiles.extend(index.tiles)
            owners.extend([region] * len(index.tiles))
        return tiles, owners

    def _search(self, view: Frame, enhanced: bool) -> GlobalFix:
        tiles, owners = self._enhanced if enhanced else self._normal
        candidates = []
        for i, match in orb_candidates(view, tiles, self.template.mask, self.scale):
            region = owners[i]
            candidates.append(GlobalFix(region=region, world=region.to_world(*match.point),
                                        pixel=match.point, rotation_deg=match.rotation_deg,
                                        inliers=match.inliers))
        if not candidates:
            return GlobalFix("no_landmarks")
        best = max(candidates, key=lambda fix: fix.inliers)
        # 相邻样区可重叠，只有同层且世界坐标相近才视为同一地标。
        tolerance = 6 * self.scale / best.region.scale
        # 最高分候选位于中间时，两端也必须彼此一致，不能只与最高分比较。
        for first, other in combinations(candidates, 2):
            if other.region.layer != first.region.layer or dist(other.world, first.world) > tolerance:
                return GlobalFix("ambiguous_regions")
        return best

    def locate(self, view: Frame) -> GlobalFix:
        if view.info.size != (self.side, self.side):
            raise ValueError("小地图尺寸与索引不一致")
        if view.info.calibration_id != self.calibration_id:
            return GlobalFix("calibration_mismatch")
        reason = marker_error(view)
        if reason:
            return GlobalFix(reason)
        return self.search_validated(view)

    def search_validated(self, view: Frame) -> GlobalFix:
        """调用者已检查尺寸、标定及唯一的居中标记，局部失败时无需重复识别。"""
        result = self._search(view, False)
        if result.reason == "no_landmarks" and self.template.dark_view(view):
            return self._search(brighten(view), True)
        return result
