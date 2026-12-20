"""导航工作线程。采集设备、定位会话和 SQLite 连接均由同一线程使用。"""

from contextlib import closing
from copy import copy
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from threading import Condition, Thread
from time import monotonic

from visual_agent.application.replay.manifest import Recording
from visual_agent.capabilities.perception.models import BoundingBox

from .capture import screen_frames, simulated_frames
from .follow import RouteFollower
from .minimap.global_search import GlobalIndex
from .session import NavigationSession, NavigationUpdate
from .tiles import TileRegion


@dataclass(frozen=True)
class Screen:
    region: BoundingBox
    size: tuple[int, int]
    calibration_id: str


@dataclass(frozen=True)
class Snapshot:
    state: str
    frame: int = 0
    update: NavigationUpdate | None = None
    published: float = 0
    error: str = ""


class _Stopped(Exception):
    """中断长间隔的模拟等待，仍走上下文清理。"""


class LiveRun(Thread):
    def __init__(self, index: GlobalIndex, source: Recording | Screen,
                 follower: RouteFollower, progress_path: Path | None = None):
        super().__init__(name="roco-navigation")
        self.index = index
        self.source = source
        # 路线点只读共享，访问次数和到达候选属于本次运行。
        self.follower = copy(follower)
        self.follower.restore(0, True)
        self.path = progress_path
        self._control = Condition()
        self._requested = "running"
        self.latest = Snapshot("starting")

    def request(self, state: str) -> None:
        if state not in ("running", "paused", "stopped"):
            raise ValueError("未知导航控制指令")
        with self._control:
            if self._requested != "stopped":
                self._requested = state
                self._control.notify_all()

    def _wait(self, session: NavigationSession, deadline: float) -> float:
        """返回人为暂停时长。停止可以唤醒正在暂停或等待下一张图片的线程。"""
        paused = 0.0
        with self._control:
            while True:
                if self._requested == "stopped":
                    raise _Stopped
                if self._requested == "paused":
                    start = monotonic()
                    update = session.pause()
                    self.latest = Snapshot("paused", self.latest.frame, update)
                    self._control.wait_for(lambda: self._requested != "paused")
                    paused += monotonic() - start
                    self.latest = Snapshot("running", self.latest.frame, update)
                    continue
                remaining = deadline + paused - monotonic()
                if remaining <= 0:
                    return paused
                self._control.wait(remaining)

    def _process(self, session: NavigationSession) -> None:
        self._wait(session, monotonic())
        initial = session.pause()
        self.latest = Snapshot("running", update=initial)
        if initial.progress.status == "complete":
            return
        if isinstance(self.source, Screen):
            source = screen_frames(self.source.region, self.source.size, self.source.calibration_id)
        else:
            source = closing(simulated_frames(self.source, wait_until=lambda t: self._wait(session, t)))

        with source as frames:
            for item in frames:
                if isinstance(self.source, Screen):
                    # 取帧过程中收到暂停时，恢复后必须另取新画面。
                    if self._wait(session, monotonic()) > 0:
                        continue
                # 取帧期间请求停止时，不能再提交刚刚读到的结果。
                with self._control:
                    if self._requested == "stopped":
                        raise _Stopped
                update = item.submit(session)
                # 只保留最新的不可变结果，界面绘制速度不会造成像素队列积压。
                self.latest = Snapshot("running", self.latest.frame + 1, update, monotonic())
                if isinstance(self.source, Screen) and update.progress.status == "complete":
                    break
                if isinstance(self.source, Screen):
                    # 匹配期间收到控制指令，先处理再向设备请求下一帧。
                    self._wait(session, monotonic())

    def run(self) -> None:
        age = self.source.max_age if isinstance(self.source, Recording) else timedelta(milliseconds=200)
        state, error = "finished", ""
        try:
            with NavigationSession(self.index, follower=self.follower, progress_path=self.path, max_age=age) as session:
                self._process(session)
        except _Stopped:
            state = "stopped"
        except Exception as exc:
            state, error = "error", str(exc) or type(exc).__name__
        self.latest = Snapshot(state, self.latest.frame, self.latest.update, error=error)


def launch(args, regions: list[TileRegion], name: str, follower: RouteFollower) -> dict:
    if args.calibration:
        from .calibration import Calibration

        if not args.screen or any(v is not None for v in (args.region, args.source_size, args.calibration_id, args.scale)):
            raise ValueError("--calibration 应与 --screen 配合使用，不能混用手动标定参数")
        settings = Calibration.load(args.calibration)
        calibration, scale = settings.identity, settings.scale
        source = Screen(settings.region, settings.size, calibration)
    elif args.screen:
        if not (args.region and args.source_size and (args.calibration_id or "").strip()):
            raise ValueError("--screen 需要 --region、--source-size 和 --calibration-id")
        region, size = BoundingBox(*args.region), tuple(args.source_size)
        if region.width != region.height or not region.fits(size):
            raise ValueError("小地图必须为屏幕范围内的正方形")
        source = Screen(region, size, args.calibration_id)
        scale = args.scale if args.scale is not None else 1.0
        calibration = args.calibration_id
    else:
        from .minimap.auto_tracking import load_tracking_input

        if any(v is not None for v in (args.region, args.source_size, args.calibration_id)):
            raise ValueError("模拟输入使用清单中的标定，不能覆盖屏幕参数")
        source, scale = load_tracking_input(args.manifest, args.scale)
        calibration = source.grid.calibration_id
    index = GlobalIndex(args.tile_root, regions, source.region.width, scale, calibration_id=calibration)
    try:
        from .window import run_window
    except ImportError as exc:
        raise RuntimeError("导航窗口需要安装 Python 的 Tcl/Tk 组件") from exc
    return run_window(name, index, source, follower, args.progress)
