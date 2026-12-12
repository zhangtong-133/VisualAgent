"""逐帧读取本地图片。一次只保留当前帧像素，两次匹配共享同一个裁剪视图。"""

from collections.abc import Callable
from time import perf_counter_ns

from visual_agent.capabilities.localization import localize
from visual_agent.capabilities.navigation import Guidance
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.matching import observe, validate_target
from visual_agent.capabilities.perception.models import Method
from visual_agent.capabilities.perception.sources import read_image

from .manifest import Recording, Sample
from .report import Hint, Report

type Advisor = Callable[[Frame, dict[str, int]], Hint]


class _Reader:
    def __init__(self, recording: Recording):
        self.grid = recording.grid
        self.size = recording.source_size
        self.region = recording.region
        self.max_age = recording.max_age
        self.previous: Sample | None = None

    def _check_time(self, sample: Sample) -> str | None:
        if sample.captured_at > sample.evaluated_at:
            return "future_frame"
        previous = self.previous
        if previous is not None and (
            sample.captured_at <= previous.captured_at or sample.evaluated_at < previous.evaluated_at
        ):
            return "out_of_order"
        return None

    def read(self, sample: Sample, times: dict[str, int]) -> Frame | Hint:
        if reason := self._check_time(sample):
            return Hint(reason=reason)
        if sample.calibration_id != self.grid.calibration_id:
            return Hint(reason="calibration_mismatch")

        started = perf_counter_ns()
        try:
            frame = Frame.from_image(
                read_image(sample.image), source="replay", captured_at=sample.captured_at,
                calibration_id=sample.calibration_id,
            )
        except (OSError, ValueError):
            return Hint(reason="image_unavailable")
        finally:
            times["read"] = perf_counter_ns() - started
        if frame.info.source_size != self.size:
            return Hint(reason="view_mismatch")
        if not frame.info.is_fresh(self.max_age, now=sample.evaluated_at):
            return Hint(reason="stale_frame")
        # 只接受同一标定下的有效时间。过期或切图样本可能带有异常时钟，
        # 若提前推进记录，后面正常的帧也会被当成乱序。
        self.previous = sample

        if self.region is not None:
            started = perf_counter_ns()
            frame = frame.crop(self.region)
            times["crop"] = perf_counter_ns() - started
        return frame


class _TemplateAdvisor:
    def __init__(self, recording: Recording, method: Method, threshold: float | None):
        if recording.start_template is None or recording.goal_template is None:
            raise ValueError("模板回放需要起终点模板")
        self.grid = recording.grid
        self.start = read_image(recording.start_template)
        self.goal = read_image(recording.goal_template)
        validate_target(self.start, method)
        validate_target(self.goal, method)
        self.method = method
        self.threshold = threshold

    def __call__(self, frame: Frame, times: dict[str, int]) -> Hint:
        started = perf_counter_ns()
        start = observe(
            frame, self.start, name="start", method=self.method, threshold=self.threshold,
            require_unique_template=True,
        )
        goal = observe(
            frame, self.goal, name="goal", method=self.method, threshold=self.threshold,
            require_unique_template=True,
        )
        times["match"] = perf_counter_ns() - started

        started = perf_counter_ns()
        world = localize(self.grid, start, goal)
        times["localize"] = perf_counter_ns() - started

        started = perf_counter_ns()
        hint = Hint.from_guidance(Guidance(world))
        times["plan"] = perf_counter_ns() - started
        return hint


def replay_frames(
    recording: Recording, advise: Advisor, *, on_invalid: Callable[[], None] | None = None,
) -> dict:
    """应用只接收校验后的帧。无效帧可通知有状态的跟踪器清空历史，不传递标注。"""
    reader = _Reader(recording)
    report = Report()
    for sample, expected in recording.frames:
        times = {}
        started = perf_counter_ns()
        item = reader.read(sample, times)
        if isinstance(item, Frame):
            hint = advise(item, times)
        else:
            if on_invalid is not None:
                on_invalid()
            hint = item
        times["total"] = perf_counter_ns() - started
        report.record(hint, expected, times)
        # 下一帧解码前释放上一帧，避免循环变量额外保留整幅像素。
        del item
    return report.result()


def replay(recording: Recording, *, method: Method = "template", threshold: float | None = None) -> dict:
    return replay_frames(recording, _TemplateAdvisor(recording, method, threshold))
