"""用相同的逐帧校验、路线规划和评分对照三种定位方法。"""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter_ns

from visual_agent.application.replay.report import Hint
from visual_agent.application.replay.runner import replay_frames
from visual_agent.capabilities.localization import Cell, GridMap, WorldModel
from visual_agent.capabilities.localization.registration import Pixel
from visual_agent.capabilities.navigation import Guidance
from visual_agent.capabilities.perception.frame import Frame
from visual_agent.capabilities.perception.models import BoundingBox

from ..guide import confident_cell
from .dataset import Dataset, load_dataset
from .scoring import score_positions
from .tracking import Tracker


@dataclass(frozen=True, slots=True)
class MiniHint(Hint):
    position: Pixel | None = None
    detector: str | None = None
    inliers: int | None = None
    edge_score: float | None = None
    rotation_deg: float | None = None


@dataclass
class _Advisor:
    tracker: Tracker
    grid: GridMap
    bounds: BoundingBox
    goal: Cell | None

    def __call__(self, frame: Frame, times: dict[str, int]) -> MiniHint:
        started = perf_counter_ns()
        match = self.tracker.locate(frame)
        times["match"] = perf_counter_ns() - started
        evidence = dict(position=match.point, detector=match.method, inliers=match.inliers,
                        edge_score=match.edge_score, rotation_deg=match.rotation_deg if match.point else None)
        if match.point is None or self.goal is None:
            return MiniHint(reason=match.reason, **evidence)

        started = perf_counter_ns()
        start, reason = confident_cell(self.grid, self.bounds, match.point)
        times["localize"] = perf_counter_ns() - started
        if start is None:
            return MiniHint(reason=reason, **evidence)

        # 对照仅评估参考地图上的下一格，不把屏幕方向误当成角色朝向。
        started = perf_counter_ns()
        guidance = Guidance(WorldModel(self.grid, start, self.goal, frame=frame.info))
        times["plan"] = perf_counter_ns() - started
        return MiniHint(start, self.goal, guidance.next_cell, guidance.arrived, guidance.route.reason,
                        **evidence)


def _run(dataset: Dataset, method: str, seed: Pixel | None) -> dict:
    recording = dataset.recording
    started = perf_counter_ns()
    tracker = Tracker(method, dataset.reference, recording.region.width, dataset.scale, seed)
    setup_ms = (perf_counter_ns() - started) / 1_000_000
    advisor = _Advisor(tracker, recording.grid, dataset.reference.info.region, dataset.goal)
    result = replay_frames(recording, advisor, on_invalid=tracker.reset)
    score_positions(result, dataset)
    result["summary"]["setup_ms"] = round(setup_ms, 3)
    result["summary"]["fixes_by_detector"] = dict(Counter(
        row["detector"] for row in result["frames"] if row["position"] is not None
    ))
    result["summary"]["reasons"] = dict(Counter(
        row["reason"] for row in result["frames"] if row["reason"] is not None
    ))
    return result


def compare(path: Path, *, details: bool = False) -> dict:
    dataset = load_dataset(path)
    runs = []
    starts = [("unknown", None)]
    if dataset.seed is not None:
        starts.append(("known", dataset.seed))
    for condition, seed in starts:
        for method in ("orb", "edge", "hybrid"):
            run = {"start": condition, "method": method}
            if method == "edge" and seed is None:
                # 局部搜索缺少初始中心时没有有效试验，不能让空耗时参与比较。
                run["status"] = "needs_seed"
            else:
                report = _run(dataset, method, seed)
                run.update(status="ok", summary=report["summary"])
                if details:
                    run["frames"] = report["frames"]
            runs.append(run)
    return {"frame_count": len(dataset.labels), "tolerance_px": dataset.tolerance_px, "runs": runs}
