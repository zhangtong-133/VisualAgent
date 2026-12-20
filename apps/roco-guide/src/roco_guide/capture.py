"""小地图输入流。屏幕采集需显式开启，模拟输入只读取本地图片。"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from threading import Lock
from time import monotonic, sleep

from visual_agent.application.replay.manifest import Recording
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox
from visual_agent.capabilities.perception.sources import read_image

from .session import NavigationSession, NavigationUpdate

_screen_lock = Lock()


@dataclass(frozen=True)
class Capture:
    """一次采集只产生一个小地图视图或一个暂停原因。"""

    view: Frame | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        if (self.view is None) == (self.reason is None):
            raise ValueError("采集结果必须且只能包含画面或暂停原因")

    def submit(self, session: NavigationSession) -> NavigationUpdate:
        """缺帧也要通知会话，不能隔着采集失败累计到达确认。"""
        if self.reason is not None:
            return session.pause(self.reason)
        return session.update(self.view)


def _wait(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining > 0:
        sleep(remaining)
    return 0.0


def simulated_frames(recording: Recording, *, wait_until: Callable[[float], float] = _wait) -> Iterator[Capture]:
    """按采集间隔调度，读图和处理延迟计入帧龄，落后时不重置时钟。"""
    region = recording.region
    if region is None or region.width != region.height:
        raise ValueError("模拟输入需要正方形小地图 region")
    previous = None
    for sample, _ in recording.frames:
        if sample.captured_at > sample.evaluated_at:
            yield Capture(reason="future_frame")
            continue
        if previous and (sample.captured_at <= previous.captured_at or sample.evaluated_at < previous.evaluated_at):
            yield Capture(reason="out_of_order")
            continue
        if sample.calibration_id != recording.grid.calibration_id:
            yield Capture(reason="calibration_mismatch")
            continue
        if sample.evaluated_at - sample.captured_at > recording.max_age:
            yield Capture(reason="stale_frame")
            continue
        # 首个有效采集时间作为基准，避免异常首帧使整段输入过期。
        if previous is None:
            origin = sample.captured_at
            started = monotonic()
        offset = sample.captured_at - origin
        deadline = started + offset.total_seconds()
        # 交互式暂停时整体平移时间线。普通处理耗时仍计入延迟。
        paused = wait_until(deadline)
        started += paused
        deadline += paused
        # 单调时钟与系统时钟可能漂移。按本次实际落后量回推时间，避免产生未来帧。
        delay = timedelta(seconds=max(0, monotonic() - deadline))
        captured = datetime.now(UTC) - delay
        if delay > recording.max_age:
            yield Capture(reason="stale_frame")
            continue
        try:
            image = read_image(sample.image)
        except (OSError, ValueError):
            yield Capture(reason="image_unavailable")
            continue
        height, width = image.shape[:2]
        if (width, height) != recording.source_size:
            del image
            yield Capture(reason="view_mismatch")
            continue
        frame = Frame.from_image(image, source="simulation", captured_at=captured,
                                 calibration_id=sample.calibration_id)
        del image
        previous = sample
        yield Capture(view=frame.crop(region))
        del frame


@contextmanager
def screen_frames(region: BoundingBox, source_size: tuple[int, int], calibration_id: str,
                  *, fps: float = 10) -> Iterator[Iterator[Capture]]:
    """显式打开默认屏幕，仅请求小地图矩形。离开 with 即释放设备。"""
    if not region.fits(source_size) or region.width != region.height:
        raise ValueError("小地图必须为屏幕范围内的正方形")
    if not isfinite(fps) or fps <= 0 or not calibration_id.strip():
        raise ValueError("采集帧率必须为有限正数，且标定不能为空")
    try:
        import dxcam
    except ImportError as error:
        raise RuntimeError("屏幕采集需要 Windows 和 visual-agent[vision]") from error

    bounds = region.x, region.y, region.x + region.width, region.y + region.height

    def stream() -> Iterator[Capture]:
        deadline = monotonic()
        while True:
            _wait(deadline)
            deadline = monotonic() + 1 / fps
            if (camera.width, camera.height) != source_size:
                raise ValueError("屏幕尺寸与标定不一致，请重新标定")
            captured = datetime.now(UTC)
            image = camera.grab(region=bounds, new_frame_only=True)
            # DXcam 可能在 grab 内重建显示输出，旧标定不能用于新分辨率。
            if (camera.width, camera.height) != source_size:
                raise ValueError("采集期间屏幕尺寸改变，请重新标定")
            if image is None:
                yield Capture(reason="no_new_frame")
            elif image.shape[:2] != (region.height, region.width):
                yield Capture(reason="view_mismatch")
            else:
                # DXcam 已完成裁剪，将原始屏幕与矩形纳入来源身份，避免同尺寸错位。
                yield Capture(view=Frame.from_image(image, source=f"screen:{source_size}:{bounds}",
                                                    captured_at=captured, calibration_id=calibration_id))

    # 默认输出的设备可能被 DXcam 复用。后台缓冲模式无法保证只返回新帧，
    # 也不能由本上下文关闭其他调用方正在使用的设备。
    if not _screen_lock.acquire(blocking=False):
        raise RuntimeError("默认屏幕采集流已打开")
    try:
        device = dxcam.create(output_color="BGR")
        if device.is_capturing:
            raise RuntimeError("默认屏幕正在后台采集，无法保证帧的新鲜度")
        with device as camera:
            frames = stream()
            try:
                yield frames
            finally:
                frames.close()
    finally:
        _screen_lock.release()
