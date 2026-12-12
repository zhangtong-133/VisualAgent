"""对一帧只返回一个最佳位置。分数和几何条件都通过后才输出坐标。"""

from dataclasses import dataclass
from datetime import UTC, datetime
from math import ceil, floor, isfinite

import cv2
import numpy as np

from .frame import Frame, Image, validate_image
from .models import BoundingBox, Method, Observation

DEFAULT_THRESHOLDS = {"template": 0.85, "orb": 0.55}
MIN_INLIERS = 8
ORB_BORDER = 12
REPROJECTION_TOLERANCE = 3.0
MIN_TEMPLATE_COVERAGE = 0.04
TEMPLATE_TIE_TOLERANCE = 1e-5


@dataclass(frozen=True, slots=True)
class _Candidate:
    box: BoundingBox | None
    score: float | None
    reason: str | None = None
    matches: int | None = None
    inliers: int | None = None
    projected_center: tuple[float, float] | None = None


def _is_uniform(image: Image) -> bool:
    return not np.any(image != image[0, 0])


def validate_target(target: Image, method: Method) -> None:
    """允许调用方在采集屏幕前检查目标图，校验规则与 observe 保持一致。"""
    if method not in DEFAULT_THRESHOLDS:
        raise ValueError("匹配方式必须是 template 或 orb")
    validate_image(target)
    if method == "template" and _is_uniform(target):
        raise ValueError("模板必须包含明暗或颜色变化，请保留图标边缘")


def _correlation_scores(frame: Image, target: Image) -> np.ndarray:
    mean, deviation = cv2.meanStdDev(target)
    if deviation.max() < 1.0:
        # 各通道的标准差都不足一个色阶时，先减去均值，避免亮底上的细微差值
        # 在单精度相关运算中被舍入。OpenCV 要求两张输入图的数据类型一致。
        target = target.astype(np.float32) - mean.ravel().astype(np.float32)
        frame = frame.astype(np.float32)
    return cv2.matchTemplate(frame, target, cv2.TM_CCOEFF_NORMED)


def _has_second_match(scores: np.ndarray, box: BoundingBox, minimum: float) -> bool:
    # 相邻窗口可能来自同一个图标。原地排除与最佳框相交的窗口，再比较独立峰值。
    left = max(0, box.x - box.width + 1)
    top = max(0, box.y - box.height + 1)
    scores[top:box.y + box.height, left:box.x + box.width] = -np.inf
    return float(scores.max()) >= minimum


def _template(
    frame: Image, target: Image, *, threshold: float, reject_ties: bool, require_unique: bool,
) -> _Candidate:
    height, width = target.shape[:2]
    if height > frame.shape[0] or width > frame.shape[1]:
        return _Candidate(None, None, "template_too_large")
    scores = _correlation_scores(frame, target)
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    window = frame[y:y + height, x:x + width]
    # 纯色窗口的相关系数无定义，不能让 OpenCV 的占位分数 0 通过零阈值。
    if _is_uniform(window):
        return _Candidate(None, None, "insufficient_contrast")
    # 完全相同的像素也可能因浮点舍入得到略小于 1 的分数。
    if np.array_equal(window, target):
        score = 1.0
    box = BoundingBox(x, y, width, height)
    if (reject_ties or require_unique) and score >= threshold:
        # 两个清晰的候选可能仅差几个像素。要求唯一时，独立候选达到阈值就暂停定位。
        minimum = score - TEMPLATE_TIE_TOLERANCE
        if require_unique:
            minimum = min(minimum, threshold)
        if _has_second_match(scores, box, minimum):
            return _Candidate(None, score, "ambiguous_match")
    return _Candidate(box, score)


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
    # 屏幕平面目标只拟合平移、旋转和等比缩放。
    transform, mask = cv2.estimateAffinePartial2D(
        source, destination, method=cv2.RANSAC, ransacReprojThreshold=REPROJECTION_TOLERANCE,
    )
    if transform is None or mask is None or not np.isfinite(transform).all():
        return _Candidate(None, None, "invalid_geometry", count, 0)
    inliers = int(mask.sum())
    score = inliers / count
    if inliers < MIN_INLIERS:
        return _Candidate(None, score, "insufficient_inliers", count, inliers)

    h, w = target_shape
    # 模板点要覆盖足够的纹理。画面点若都落在一个误差半径内，无法区分目标与单点。
    accepted = mask.ravel() != 0
    hull = cv2.convexHull(source[accepted])
    _, radius = cv2.minEnclosingCircle(destination[accepted])
    if cv2.contourArea(hull) < MIN_TEMPLATE_COVERAGE * w * h or radius <= REPROJECTION_TOLERANCE:
        return _Candidate(None, score, "insufficient_coverage", count, inliers)

    corners = np.float32([[[0, 0], [w, 0], [w, h], [0, h]]])
    projected = cv2.transform(corners, transform)[0]
    left, top = projected.min(axis=0)
    right, bottom = projected.max(axis=0)
    x, y = max(0, floor(left)), max(0, floor(top))
    end_x, end_y = min(frame_shape[1], ceil(right)), min(frame_shape[0], ceil(bottom))
    if end_x <= x or end_y <= y:
        return _Candidate(None, score, "invalid_geometry", count, inliers)
    # 先用完整投影求中心，避免边界裁剪把中心推向地图内部。
    center = ((float(left) + float(right)) / 2, (float(top) + float(bottom)) / 2)
    return _Candidate(
        BoundingBox(x, y, end_x - x, end_y - y), score,
        matches=count, inliers=inliers, projected_center=center,
    )


def observe(
    frame: Frame | Image, target: Image, *, name: str = "target",
    method: Method = "template", threshold: float | None = None,
    reject_template_ties: bool = False, require_unique_template: bool = False,
) -> Observation:
    """返回当前视图内的局部坐标。多目标定位须复用同一个 Frame。"""
    validate_target(target, method)
    if not isinstance(frame, Frame):
        frame = Frame.from_image(frame)
    if threshold is None:
        threshold = DEFAULT_THRESHOLDS[method]
    threshold = float(threshold)
    if not isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("匹配阈值须在 0 到 1 之间")

    try:
        if method == "template":
            candidate = _template(
                frame.pixels, target, threshold=threshold,
                reject_ties=reject_template_ties, require_unique=require_unique_template,
            )
        else:
            candidate = _orb(frame.pixels, target)
    except cv2.error as error:
        raise RuntimeError(f"OpenCV 匹配失败，{error}") from error
    box, reason = candidate.box, candidate.reason
    if box is not None and (candidate.score is None or candidate.score < threshold):
        box, reason = None, "below_threshold"
    return Observation(
        observed_at=datetime.now(UTC), target=name, frame_size=frame.info.size, frame=frame.info,
        method=method, threshold=threshold, score=candidate.score, box=box, reason=reason,
        matches=candidate.matches, inliers=candidate.inliers,
        projected_center=candidate.projected_center if box is not None else None,
    )
