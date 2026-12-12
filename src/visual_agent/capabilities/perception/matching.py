"""对一帧只返回一个最佳位置。分数和几何条件都通过后才输出坐标。"""

from dataclasses import dataclass
from datetime import UTC, datetime
from math import ceil, floor, isfinite

import cv2
import numpy as np

from .models import BoundingBox, Method, Observation
from .sources import Image

DEFAULT_THRESHOLDS = {"template": 0.85, "orb": 0.55}
MIN_INLIERS = 8
ORB_BORDER = 12


@dataclass(frozen=True, slots=True)
class _Candidate:
    box: BoundingBox | None
    score: float | None
    reason: str | None = None
    matches: int | None = None
    inliers: int | None = None


def _template(frame: Image, target: Image) -> _Candidate:
    height, width = target.shape[:2]
    if height > frame.shape[0] or width > frame.shape[1]:
        return _Candidate(None, None, "template_too_large")
    # 相关系数按通道去均值。纯色块方差为零，OpenCV 可能给所有位置满分。
    if not np.any(target != target[0, 0]):
        raise ValueError("模板必须包含明暗或颜色变化，请保留图标边缘")
    scores = cv2.matchTemplate(frame, target, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    return _Candidate(BoundingBox(x, y, width, height), score)


def _distinct_pairs(descriptors: np.ndarray, candidates: np.ndarray) -> list[cv2.DMatch]:
    # 每个模板点找两个最近邻。二者过于接近说明有歧义，同一个画面点最多投一票。
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
    unique = {}
    for best, second in matcher.knnMatch(descriptors, candidates, k=2):
        if best.distance < 0.75 * second.distance:
            previous = unique.get(best.trainIdx)
            if previous is None or best.distance < previous.distance:
                unique[best.trainIdx] = best
    return list(unique.values())


def _orb(frame: Image, target: Image) -> _Candidate:
    # 过小的图像没有可检测区域，继续构建多尺度图像可能产生零宽或零高。
    if min(*frame.shape[:2], *target.shape[:2]) <= 2 * ORB_BORDER:
        return _Candidate(None, None, "insufficient_features", 0, 0)
    detector = cv2.ORB_create(nfeatures=2000, edgeThreshold=ORB_BORDER, fastThreshold=10)
    points, descriptors = detector.detectAndCompute(cv2.cvtColor(target, cv2.COLOR_BGR2GRAY), None)
    scene, candidates = detector.detectAndCompute(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), None)
    if descriptors is None or candidates is None or len(candidates) < 2:
        return _Candidate(None, None, "insufficient_features", 0, 0)
    pairs = _distinct_pairs(descriptors, candidates)
    count = len(pairs)
    if count < MIN_INLIERS:
        return _Candidate(None, None, "insufficient_matches", count, 0)

    source = np.float32([points[p.queryIdx].pt for p in pairs])
    destination = np.float32([scene[p.trainIdx].pt for p in pairs])
    return _fit_box(source, destination, target.shape[:2], frame.shape[:2])


def _fit_box(
    source: np.ndarray, destination: np.ndarray,
    target_shape: tuple[int, int], frame_shape: tuple[int, int],
) -> _Candidate:
    count = len(source)
    # 屏幕平面目标只拟合平移、旋转和等比缩放，允许 3 像素的定位误差。
    transform, mask = cv2.estimateAffinePartial2D(
        source, destination, method=cv2.RANSAC, ransacReprojThreshold=3.0,
    )
    if transform is None or mask is None or not np.isfinite(transform).all():
        return _Candidate(None, None, "invalid_geometry", count, 0)
    inliers = int(mask.sum())
    score = inliers / count
    if inliers < MIN_INLIERS:
        return _Candidate(None, score, "insufficient_inliers", count, inliers)

    h, w = target_shape
    # 避免只有局部一小块重复纹理支撑整个目标框。
    hull = cv2.convexHull(source[mask.ravel() != 0])
    if cv2.contourArea(hull) < 0.04 * w * h:
        return _Candidate(None, score, "insufficient_coverage", count, inliers)

    corners = np.float32([[[0, 0], [w, 0], [w, h], [0, h]]])
    projected = cv2.transform(corners, transform)[0]
    left, top = projected.min(axis=0)
    right, bottom = projected.max(axis=0)
    x, y = max(0, floor(left)), max(0, floor(top))
    end_x, end_y = min(frame_shape[1], ceil(right)), min(frame_shape[0], ceil(bottom))
    if end_x <= x or end_y <= y:
        return _Candidate(None, score, "invalid_geometry", count, inliers)
    return _Candidate(BoundingBox(x, y, end_x - x, end_y - y), score, matches=count, inliers=inliers)


def observe(
    frame: Image, target: Image, *, name: str = "target",
    method: Method = "template", threshold: float | None = None,
) -> Observation:
    """输入两张 uint8 BGR 图像，按画面原始像素尺寸输出观察结果。"""
    observed_at = datetime.now(UTC)
    if method not in DEFAULT_THRESHOLDS:
        raise ValueError("匹配方式必须是 template 或 orb")
    if threshold is None:
        threshold = DEFAULT_THRESHOLDS[method]
    if not isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("匹配阈值须在 0 到 1 之间")
    for image in (frame, target):
        if not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.size == 0:
            raise ValueError("图像必须是非空的 uint8 数组")
        if image.ndim != 3 or image.shape[2] != 3:
            raise ValueError("图像必须采用 BGR 三通道格式")

    try:
        candidate = _template(frame, target) if method == "template" else _orb(frame, target)
    except cv2.error as error:
        raise RuntimeError(f"OpenCV 匹配失败，{error}") from error
    box, reason = candidate.box, candidate.reason
    if box is not None and (candidate.score is None or candidate.score < threshold):
        box, reason = None, "below_threshold"
    return Observation(
        observed_at=observed_at, target=name, frame_size=(frame.shape[1], frame.shape[0]),
        method=method, threshold=threshold, score=candidate.score, box=box, reason=reason,
        matches=candidate.matches, inliers=candidate.inliers,
    )
