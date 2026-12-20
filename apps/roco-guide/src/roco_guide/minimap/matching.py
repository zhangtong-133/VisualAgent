"""同一小地图视图的两种观测方式。匹配器本身不保存上一帧位置。"""

from dataclasses import dataclass, replace
from math import ceil, dist

import cv2
import numpy as np

from visual_agent.capabilities.localization.registration import MapReference, Pixel, align_references
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox

# 合成回放使用的候选筛选条件。绝对相关度和独立峰之间的差值分别限制弱匹配与多解。
MIN_EDGE_SCORE = 0.60
MIN_PEAK_GAP = 0.06


@dataclass(frozen=True, slots=True)
class Match:
    method: str
    point: Pixel | None = None
    reason: str | None = None
    rotation_deg: float = 0.0
    inliers: int | None = None
    edge_score: float | None = None


def terrain_mask(side: int) -> np.ndarray:
    """圆外、装饰边框和中央箭头随界面变化，不能充当地形证据。"""
    mask = np.zeros((side, side), np.uint8)
    center = (side // 2, side // 2)
    cv2.circle(mask, center, round(side * 0.45), 255, -1)
    cv2.circle(mask, center, round(side * 0.12), 0, -1)
    return mask


def _offsets(length: int, width: int) -> list[int]:
    # 约半块重叠，让跨界的小地图在相邻块中也能看到足够多的地标。
    end = length - width
    if not end:
        return [0]
    steps = ceil(end / (width / 2))
    return [round(i * end / steps) for i in range(steps + 1)]


def brighten(frame: Frame) -> Frame:
    # 增强图有独立的局部坐标系。底图和视图必须使用相同增益，原帧仍供角色和边缘检测。
    return Frame.from_image(cv2.convertScaleAbs(frame.pixels, alpha=4),
                            captured_at=frame.info.captured_at, calibration_id=frame.info.calibration_id)


def orb_candidates(view: Frame, tiles: list[MapReference], mask: np.ndarray, scale: float):
    """一次提取小地图特征。保留参考块序号，便于跨样区查询时还原坐标。"""
    half = view.info.size[0] // 2
    center = view.info.to_source(half, half)
    for index, alignment in enumerate(align_references(view, tiles, mask=mask)):
        point = alignment.project(center)
        if point is not None and 0.8 <= alignment.scale / scale <= 1.2:
            yield index, Match("orb", point, rotation_deg=alignment.rotation_deg,
                               inliers=alignment.inliers)


class OrbMap:
    def __init__(self, atlas: Frame, side: int, scale: float):
        width, height = atlas.info.size
        window = round(1.75 * side * scale)
        w, h = min(width, window), min(height, window)
        self.scale = scale
        self.tiles = []
        for y in _offsets(height, h):
            for x in _offsets(width, w):
                # Frame.crop 保留底图原点，投影结果无需再加分块偏移。
                tile = atlas.crop(BoundingBox(x, y, w, h))
                try:
                    # scale 表示一个小地图像素对应的底图像素数。统一提取尺度后仍在底图坐标下拟合。
                    self.tiles.append(MapReference(tile, feature_scale=1 / scale))
                except ValueError:
                    # 海面等纯色块可能没有任何可用的地标。
                    continue
        self.mask = terrain_mask(side)

    def dark_view(self, view: Frame) -> bool:
        gray = cv2.cvtColor(view.pixels, cv2.COLOR_BGR2GRAY)
        # 亮色道路会拉高洞穴的平均亮度。按四倍增益后仍能保留灰度差异的面积判断。
        dark = cv2.inRange(gray, 0, 63)
        return cv2.countNonZero(cv2.bitwise_and(dark, self.mask)) >= cv2.countNonZero(self.mask) / 4

    def locate(self, view: Frame) -> Match:
        candidates = [match for _, match in orb_candidates(view, self.tiles, self.mask, self.scale)]
        if not candidates:
            return Match("orb", reason="no_landmarks")
        best = max(candidates, key=lambda match: match.inliers)
        # 多块都投影到同一处是重叠造成的。远处也通过几何校验则无法确定是哪一处。
        if any(dist(best.point, other.point) > 6 * self.scale for other in candidates):
            return Match("orb", reason="ambiguous_landmarks")
        return best


class HybridOrbMap(OrbMap):
    """只有普通 ORB 无地标且视野偏暗时，才建立并复用增强索引。"""

    def __init__(self, atlas: Frame, side: int, scale: float):
        super().__init__(atlas, side, scale)
        self.atlas = atlas
        self.enhanced: OrbMap | None = None

    def enhanced_index(self) -> OrbMap:
        if self.enhanced is None:
            self.enhanced = OrbMap(brighten(self.atlas), self.mask.shape[0], self.scale)
        return self.enhanced

    def locate(self, view: Frame) -> Match:
        result = super().locate(view)
        if result.reason != "no_landmarks" or not self.dark_view(view):
            return result
        enhanced = self.enhanced_index().locate(brighten(view))
        if enhanced.point is None:
            return enhanced
        # 增强图重建了局部原点，输出仍遵循原始底图坐标。
        return replace(enhanced, point=self.atlas.info.to_source(*enhanced.point))


def _edges(image: np.ndarray) -> np.ndarray:
    gray = cv2.GaussianBlur(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (5, 5), 1)
    dx = cv2.Sobel(gray, cv2.CV_32F, 1, 0)
    dy = cv2.Sobel(gray, cv2.CV_32F, 0, 1)
    return cv2.magnitude(dx, dy)


class EdgeMap:
    def __init__(self, atlas: Frame, side: int, scale: float):
        self.edges = _edges(atlas.pixels)
        self.origin = atlas.info.to_source(0, 0)
        self.scale = scale
        self.size = round(side * scale)
        self.mask = terrain_mask(self.size)
        self.radius = max(16, round(self.size * 0.25))

    def locate(self, view: Frame, seed: Pixel, rotation_deg: float = 0.0) -> Match:
        # 用已确认的底图转角和标定比例对齐当前图。OpenCV 的正角度是逆时针。
        center = view.info.size[0] // 2
        half = self.size // 2
        matrix = cv2.getRotationMatrix2D((center, center), -rotation_deg, self.scale)
        matrix[:, 2] += half - center
        patch = cv2.warpAffine(view.pixels, matrix, (self.size, self.size))
        template = _edges(patch)
        if np.count_nonzero((template > 24) & (self.mask != 0)) < self.size ** 2 * 0.01:
            return Match("edge", reason="weak_edges")

        x, y = (round(value - origin) for value, origin in zip(seed, self.origin))
        left = max(0, x - half - self.radius)
        top = max(0, y - half - self.radius)
        extent = self.size - half + self.radius
        window = self.edges[top:y + extent, left:x + extent]
        if min(window.shape) < self.size:
            return Match("edge", reason="outside_reference")
        scores = cv2.matchTemplate(window, template, cv2.TM_CCORR_NORMED, mask=self.mask)
        # 零能量的候选可能得到 NaN 或无穷大，不能把它们当成完美匹配。
        scores[~np.isfinite(scores) | (scores > 1.001)] = -1
        _, peak, _, (u, v) = cv2.minMaxLoc(scores)
        if peak < MIN_EDGE_SCORE:
            return Match("edge", reason="weak_edges", edge_score=peak)
        # 相邻几个像素属于同一个峰，压掉主峰再检查是否存在独立的第二个位置。
        cv2.circle(scores, (u, v), max(4, round(5 * self.scale)), -1, -1)
        if peak - scores.max() < MIN_PEAK_GAP:
            return Match("edge", reason="ambiguous_edges", edge_score=peak)
        point = (float(left + u + half + self.origin[0]), float(top + v + half + self.origin[1]))
        return Match("edge", point, rotation_deg=rotation_deg, edge_score=peak)
