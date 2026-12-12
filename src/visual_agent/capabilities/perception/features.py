"""图标匹配和地图配准共用的二进制特征筛选。"""

import cv2
import numpy as np


def distinct_pairs(descriptors: np.ndarray, candidates: np.ndarray) -> list[cv2.DMatch]:
    # 每个点找两个最近邻。二者过于接近说明有歧义，同一个候选点最多投一票。
    if len(candidates) < 2:
        return []
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
    unique = {}
    for best, second in matcher.knnMatch(descriptors, candidates, k=2):
        if best.distance < 0.75 * second.distance:
            previous = unique.get(best.trainIdx)
            if previous is None or best.distance < previous.distance:
                unique[best.trainIdx] = best
    return list(unique.values())
