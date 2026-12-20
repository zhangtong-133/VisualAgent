"""大地图上的角色标记。仅按图标外观识别，不能假定角色一定在屏幕中心。"""

import cv2
import numpy as np

from visual_agent.capabilities.localization.registration import Pixel
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox


def map_view(frame: Frame) -> Frame:
    """已裁剪的画面服从清单配置。完整截图默认避开标题栏、缩放条和底栏。"""
    width, height = frame.info.source_size
    if frame.info.size != (width, height):
        return frame
    return frame.crop(BoundingBox(
        round(width * 0.12), round(height * 0.10), round(width * 0.78), round(height * 0.80),
    ))


def _arrow_shape(contour: np.ndarray, ratio: float) -> bool:
    # 图标随界面分辨率变化，地图本身的缩放不应改变图标面积。
    area = cv2.contourArea(contour)
    if not 180 <= area / (ratio * ratio) <= 900:
        return False
    _, radius = cv2.minEnclosingCircle(contour)
    fill = area / (np.pi * radius * radius)
    solidity = area / cv2.contourArea(cv2.convexHull(contour))
    return 0.25 <= fill <= 0.65 and 0.63 <= solidity <= 0.96


def _arrow_colors(hsv: np.ndarray, mask: np.ndarray, kernel: np.ndarray) -> bool:
    # 压缩会使橙色边缘褪色。用宽松的外缘恢复轮廓，仅在高饱和度核心检查深浅两色。
    pixels = hsv[mask != 0]
    core = pixels[pixels[:, 1] > 130]
    if not len(core) or len(core) < 0.45 * len(pixels):
        return False
    dark = (core[:, 0] <= 19) & (core[:, 2] <= 236)
    bright = (core[:, 0] >= 18) & (core[:, 2] >= 237)
    if min(dark.mean(), bright.mean()) < 0.12:
        return False
    ring = hsv[cv2.dilate(mask, kernel) > mask]
    return len(ring) > 0 and np.mean((ring[:, 1] < 82) & (ring[:, 2] >= 185)) >= 0.45


def player_candidates(view: Frame) -> list[Pixel]:
    """返回原图坐标。朝向变化时仍要求双色橙色填充、非凸轮廓和浅色描边。"""
    hsv = cv2.cvtColor(view.pixels, cv2.COLOR_BGR2HSV)
    orange = cv2.inRange(hsv, (11, 95, 155), (26, 255, 255))
    # 暖色地形可能围住整枚箭头。保留嵌套的前景岛，跳过背景孔洞。
    contours, hierarchy = cv2.findContours(orange, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    ratio = view.info.source_size[1] / 1080
    pad = max(1, round(3 * ratio))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * pad + 1, 2 * pad + 1))
    candidates = []
    for index, contour in enumerate(contours):
        if hierarchy[0, index, 3] >= 0:
            continue
        if not _arrow_shape(contour, ratio):
            continue
        x, y, width, height = cv2.boundingRect(contour)
        if x < pad or y < pad or x + width + pad > orange.shape[1] or y + height + pad > orange.shape[0]:
            continue
        region = np.s_[y - pad:y + height + pad, x - pad:x + width + pad]
        # 只统计当前轮廓中的色块，避免相邻装饰物凑出第二种颜色。
        mask = np.zeros_like(orange[region])
        cv2.drawContours(mask, [contour], -1, 255, -1, offset=(pad - x, pad - y))
        mask &= orange[region]
        if not _arrow_colors(hsv[region], mask, kernel):
            continue
        moments = cv2.moments(contour)
        center = moments["m10"] / moments["m00"], moments["m01"] / moments["m00"]
        candidates.append(view.info.to_source(*center))
    return candidates
