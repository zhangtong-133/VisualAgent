"""用平面地标把当前画面配准到参考地图。只在导入此模块时加载视觉依赖。"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from math import atan2, degrees, hypot, isfinite

import cv2
import numpy as np

from visual_agent.capabilities.perception.features import distinct_pairs
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import FrameInfo

type Pixel = tuple[float, float]

# 地图的误匹配会直接影响移动方向，要求多个分布在不同位置的地标共同支持。
MIN_INLIERS = 16
MIN_INLIER_RATIO = 0.5
MIN_COVERAGE = 0.04
MAX_FEATURE_SIDE = 1200
REPROJECTION_PX = 4.0


def _features(
    view: Frame, mask: np.ndarray | None = None, *, feature_scale: float = 1.0,
) -> tuple[np.ndarray, np.ndarray | None]:
    width, height = view.info.size
    if mask is not None and (
        not isinstance(mask, np.ndarray) or mask.dtype != np.uint8 or mask.shape != (height, width)
    ):
        raise ValueError("地标掩码必须是与当前视图等大的单通道 uint8 图像")
    scale = min(feature_scale, MAX_FEATURE_SIDE / max(width, height))
    if min(width, height) * scale < 64:
        return np.empty((0, 2), np.float32), None
    gray = cv2.cvtColor(view.pixels, cv2.COLOR_BGR2GRAY)
    if scale != 1:
        interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=interpolation)
        if mask is not None:
            mask = cv2.resize(mask, gray.shape[::-1], interpolation=cv2.INTER_NEAREST)
    detector = cv2.ORB_create(nfeatures=2500, fastThreshold=12)
    keys, descriptors = detector.detectAndCompute(gray, mask)
    points = np.float32([key.pt for key in keys]).reshape(-1, 2)
    # 缩放仅用于提取特征。两帧的裁剪和缩放可能不同，拟合前各自还原到原图。
    points = (points + 0.5) / scale - 0.5
    points += (view.info.region.x, view.info.region.y)
    return points, descriptors


def _coverage(hull: np.ndarray, view: FrameInfo) -> float:
    width, height = view.size
    return cv2.contourArea(hull) / (width * height)


def _inside(view: FrameInfo, point: Pixel) -> bool:
    x, y = view.to_local(*point)
    width, height = view.size
    return 0 <= x < width and 0 <= y < height


@dataclass(frozen=True, slots=True, eq=False)
class Alignment:
    """坐标都基于各自的完整原图。配准失败时只返回诊断信息。"""

    current: FrameInfo
    reference: FrameInfo
    matches: int
    inliers: int
    reason: str | None = None
    _matrix: np.ndarray | None = field(default=None, repr=False)
    _support: np.ndarray | None = field(default=None, repr=False)

    @property
    def scale(self) -> float | None:
        return None if self._matrix is None else hypot(*self._matrix[:, 0])

    @property
    def rotation_deg(self) -> float | None:
        """当前画面转到参考图的角度。像素坐标的 y 轴向下，顺时针为正。"""
        if self._matrix is None:
            return None
        return degrees(atan2(self._matrix[1, 0], self._matrix[0, 0]))

    def project(self, point: Pixel) -> Pixel | None:
        """仅在有效地标包围的范围内定位，拒绝从局部相似纹理向远处外推。"""
        if self._matrix is None or self._support is None or not _inside(self.current, point):
            return None
        if cv2.pointPolygonTest(self._support, (float(point[0]), float(point[1])), False) < 0:
            return None
        x, y = self._matrix @ (*point, 1.0)
        result = float(x), float(y)
        return result if _inside(self.reference, result) else None

    def to_screen(self, point: Pixel) -> Pixel | None:
        """把地图上的建议点反投影回当前画面。画面外和缺少地标的区域不输出坐标。"""
        if self._matrix is None or not _inside(self.reference, point):
            return None
        x, y = cv2.invertAffineTransform(self._matrix) @ (*point, 1.0)
        result = float(x), float(y)
        return result if self.project(result) is not None else None


class MapReference:
    """参考图只提取一次特征。后续定位保留特征和视图信息，不缓存截图。"""

    def __init__(self, view: Frame, *, feature_scale: float = 1.0):
        if type(feature_scale) not in (float, int) or not isfinite(feature_scale) or feature_scale <= 0:
            raise ValueError("地标提取比例必须为正数")
        self.info = view.info
        self._points, self._descriptors = _features(view, feature_scale=feature_scale)
        if self._descriptors is None or len(self._points) < MIN_INLIERS:
            raise ValueError("参考地图缺少可用于配准的地标")

    def align(self, view: Frame) -> Alignment:
        return align_references(view, (self,))[0]

    def _align(
        self, current: FrameInfo, points: np.ndarray, descriptors: np.ndarray | None,
    ) -> Alignment:
        if descriptors is None:
            return Alignment(current, self.info, 0, 0, "insufficient_features")
        pairs = distinct_pairs(descriptors, self._descriptors)
        count = len(pairs)
        if count < MIN_INLIERS:
            return Alignment(current, self.info, count, 0, "insufficient_matches")

        source = points[[pair.queryIdx for pair in pairs]]
        target = self._points[[pair.trainIdx for pair in pairs]]
        # 允许平移、旋转和等比缩放。透视变化或非等比拉伸无法稳定拟合时停止提示。
        matrix, mask = cv2.estimateAffinePartial2D(
            source, target, method=cv2.RANSAC, ransacReprojThreshold=REPROJECTION_PX,
        )
        if matrix is None or mask is None or not np.isfinite(matrix).all():
            return Alignment(current, self.info, count, 0, "invalid_geometry")
        accepted = mask.ravel() != 0
        inliers = int(accepted.sum())
        if inliers < MIN_INLIERS or inliers / count < MIN_INLIER_RATIO:
            return Alignment(current, self.info, count, inliers, "insufficient_inliers")
        support = cv2.convexHull(source[accepted])
        mapped = cv2.convexHull(target[accepted])
        if min(_coverage(support, current), _coverage(mapped, self.info)) < MIN_COVERAGE:
            return Alignment(current, self.info, count, inliers, "insufficient_coverage")
        return Alignment(current, self.info, count, inliers, _matrix=matrix, _support=support)


def align_references(
    view: Frame, references: Sequence[MapReference], *, mask: np.ndarray | None = None,
) -> list[Alignment]:
    """一次提取当前帧的地标，按输入顺序分别验证各块参考图。掩码非零处参与提取。"""
    # 特征只在本次调用中共享，防止缓存的地标与下一帧的时间、裁剪区域混用。
    features = None
    results = []
    for ref in references:
        # 切图后可能没有任何可用参考块，先核对标定再付出提取成本。
        if view.info.calibration_id != ref.info.calibration_id:
            results.append(Alignment(view.info, ref.info, 0, 0, "calibration_mismatch"))
            continue
        if features is None:
            features = _features(view, mask)
        results.append(ref._align(view.info, *features))
    return results
