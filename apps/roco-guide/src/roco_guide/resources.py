"""BWIKI S3 样区缓存与本地瓦片读取。仅在显式请求时下载缺块。"""

from collections.abc import Callable
from concurrent.futures import CancelledError
from http.client import HTTPException
from pathlib import Path
from urllib.request import urlopen

import cv2
import numpy as np

from .output import write_new
from .tiles import TILE_SIZE, TileRegion

BASE_URL = "https://wiki-dev-patch-oss.oss-cn-hangzhou.aliyuncs.com/res/lkwg/S3"
MAX_BYTES = 1024 * 1024
MAX_TILES = 256


def _decode(data: bytes, path: Path) -> np.ndarray:
    # 先验证尺寸，再交给 OpenCV 分配图像内存。
    if len(data) > MAX_BYTES:
        raise ValueError(f"瓦片文件过大 {path}")
    header = data[:24]
    if header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        raise ValueError(f"瓦片不是 PNG 文件 {path}")
    if header[16:24] != TILE_SIZE.to_bytes(4, "big") * 2:
        raise ValueError(f"瓦片尺寸应为 {TILE_SIZE}×{TILE_SIZE}，文件 {path}")
    try:
        tile = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    except cv2.error as error:
        raise ValueError(f"无法解码瓦片 {path}") from error
    if tile is None or tile.dtype != np.uint8 or tile.shape[:2] != (TILE_SIZE, TILE_SIZE):
        raise ValueError(f"需要有效的 8 位 PNG 瓦片 {path}")
    if tile.ndim == 2:
        return cv2.cvtColor(tile, cv2.COLOR_GRAY2BGR)
    if tile.shape[2] == 4:
        # 透明区的隐藏 RGB 不能作为底图特征，按黑底合成。
        alpha = tile[:, :, 3:].astype(np.uint16)
        return ((tile[:, :, :3] * alpha + 127) // 255).astype(np.uint8)
    return tile


def read_tile(path: Path) -> np.ndarray:
    with path.open("rb") as stream:
        return _decode(stream.read(MAX_BYTES + 1), path)


def tile_paths(root: Path, region: TileRegion, *, bwiki: bool = False) -> list[Path]:
    if region.columns * region.rows > MAX_TILES:
        raise ValueError(f"单次最多拼接 {MAX_TILES} 张瓦片，请缩小样区")
    if not all(c.isalnum() or c in "-_" for c in region.layer):
        raise ValueError("图层目录仅支持字母、数字、下划线和连字符")
    folder = root / region.layer / str(region.zoom)
    wiki = root / f"tiles-{region.layer}" / str(region.zoom)
    # 在整张图的粒度选择布局，禁止按缺块回退到另一份地图。
    use_wiki = bwiki or wiki.is_dir()
    if use_wiki and folder.is_dir():
        raise ValueError("同一图层存在两种瓦片布局，请分开放置")
    paths = []
    for y in range(region.top, region.top + region.rows):
        for x in range(region.left, region.left + region.columns):
            paths.append(wiki / f"tile-{x}_{y}.png" if use_wiki else folder / str(x) / f"{y}.png")
    return paths


def _download(url: str) -> bytes:
    try:
        with urlopen(url, timeout=15) as response:
            return response.read(MAX_BYTES + 1)
    except (OSError, HTTPException) as error:
        raise OSError(f"瓦片下载失败 {url}，{error}") from error


def cache_tiles(root: Path, region: TileRegion, *, download: bool = False) -> dict:
    """逐块校验后发布。中断后可重跑，已有损坏文件交给用户核对。"""
    return cache_areas(root, (region,), download=download)


def cache_areas(root: Path, areas: tuple[TileRegion, ...], *, download: bool = False,
                approved: frozenset[str] | None = None,
                cancelled: Callable[[], bool] | None = None,
                progress: Callable[[int, int], None] | None = None) -> dict:
    """先校验整批范围，再按路径去重，避免相邻样区重复下载。"""
    if not areas or sum(r.columns * r.rows for r in areas) > MAX_TILES:
        raise ValueError(f"请添加样区，总计不超过 {MAX_TILES} 块瓦片")
    if root.exists() and not root.is_dir():
        raise ValueError("瓦片目录不能是文件")
    paths = {}
    for region in areas:
        if region.layer not in {"G", "B1", "B2"}:
            raise ValueError("S3 仅支持 G、B1、B2 图层")
        paths.update(dict.fromkeys(tile_paths(root, region, bwiki=True)))
    hits = fetched = 0
    missing = []
    invalid = []
    for index, path in enumerate(paths):
        if cancelled and cancelled():
            raise CancelledError
        if progress:
            progress(index, len(paths))
        relative = path.relative_to(root).as_posix()
        if path.exists():
            if not path.is_file():
                invalid.append(relative)
                continue
            try:
                read_tile(path)
                hits += 1
            except (ValueError, OSError):
                invalid.append(relative)
        # 两次扫描之间文件可能被移走。仅下载用户确认时列出的缺块。
        elif not download or (approved is not None and relative not in approved):
            missing.append(relative)
        else:
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError(f"瓦片路径指向缓存目录之外：{relative}")
            data = _download(f"{BASE_URL}/{relative}")
            if cancelled and cancelled():
                raise CancelledError
            _decode(data, path)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_new(path, data)
            fetched += 1
    if progress:
        progress(len(paths), len(paths))
    return {"source": BASE_URL, "total": len(paths), "cached": hits, "downloaded": fetched,
            "missing": missing, "invalid": invalid, "ready": not missing and not invalid}
