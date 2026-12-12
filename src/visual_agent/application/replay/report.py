"""对已经给出的建议评分。标注、对照规划与输出序列化都不计入提示耗时。"""

from collections import defaultdict
from dataclasses import asdict, dataclass
from math import ceil

from visual_agent.capabilities.localization import Cell, WorldModel
from visual_agent.capabilities.navigation import Guidance
from visual_agent.capabilities.planning import plan_route


@dataclass(frozen=True, slots=True)
class Hint:
    start: Cell | None = None
    goal: Cell | None = None
    next_cell: Cell | None = None
    arrived: bool = False
    reason: str | None = None

    @classmethod
    def from_guidance(cls, guidance: Guidance) -> "Hint":
        world = guidance.world
        return cls(world.start, world.goal, guidance.next_cell, guidance.arrived, guidance.route.reason)

    @property
    def issued(self) -> bool:
        return self.next_cell is not None or self.arrived


def _distance(a: Cell, b: Cell) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _correct(hint: Hint, expected: WorldModel, cost: int | None) -> bool:
    if cost is None or hint.start != expected.start or hint.goal != expected.goal:
        return False
    if hint.arrived:
        return cost == 0 and hint.next_cell is None
    if hint.next_cell is None or expected.start is None or _distance(expected.start, hint.next_cell) != 1:
        return False
    # 同一张地图可以有多条最短路。只要求沿任一合法方向前进后，剩余代价减少一步。
    remainder = plan_route(WorldModel(expected.grid, hint.next_cell, expected.goal))
    return remainder.cost == cost - 1


def _percentiles(samples: list[int]) -> dict:
    ordered = sorted(samples)

    def milliseconds(percent: int) -> float | None:
        if not ordered:
            return None
        rank = ceil(len(ordered) * percent / 100)
        return round(ordered[rank - 1] / 1_000_000, 3)

    return {"samples": len(samples), "p50": milliseconds(50), "p95": milliseconds(95)}


class Report:
    def __init__(self):
        self.frames: list[dict] = []
        self.times: dict[str, list[int]] = defaultdict(list)
        self.errors: dict[str, list[int]] = {"start": [], "goal": []}
        self.labelled = self.eligible = self.correct = self.wrong = 0

    def _score(self, hint: Hint, expected: WorldModel) -> str:
        self.labelled += 1
        if expected.start is not None and hint.start is not None:
            self.errors["start"].append(_distance(expected.start, hint.start))
        if expected.goal is not None and hint.goal is not None:
            self.errors["goal"].append(_distance(expected.goal, hint.goal))
        cost = plan_route(expected).cost
        if cost is not None:
            self.eligible += 1
        if not hint.issued:
            return "missed" if cost is not None else "withheld"
        if _correct(hint, expected, cost):
            self.correct += 1
            return "correct"
        self.wrong += 1
        return "wrong"

    def record(self, hint: Hint, expected: WorldModel | None, timings_ns: dict[str, int]) -> None:
        for stage, duration in timings_ns.items():
            self.times[stage].append(duration)
        if hint.issued:
            self.times["hint"].append(timings_ns["total"])
        verdict = self._score(hint, expected) if expected is not None else None
        self.frames.append({"index": len(self.frames), **asdict(hint), "verdict": verdict})

    def result(self) -> dict:
        # 合格样本和已发出的提示分别作分母。无样本时返回 null，避免误报零错误。
        issued = self.correct + self.wrong
        stages = ("read", "crop", "match", "localize", "plan", "total", "hint")
        summary = {
            "frames": len(self.frames), "labelled": self.labelled, "eligible": self.eligible,
            "correct": self.correct, "wrong": self.wrong, "labelled_hints": issued,
            "coverage": self.correct / self.eligible if self.eligible else None,
            "wrong_hint_rate": self.wrong / issued if issued else None,
            "position_error_cells": {
                key: {"samples": len(values), "mean": sum(values) / len(values) if values else None}
                for key, values in self.errors.items()
            },
            "latency_ms": {stage: _percentiles(self.times[stage]) for stage in stages},
        }
        return {"frames": self.frames, "summary": summary}
