"""按参考图像素评估定位，和栅格路线提示分开计分。"""

from math import ceil, dist
from statistics import fmean

from .dataset import Dataset


def _distribution(values: list[float]) -> dict:
    ordered = sorted(values)
    if not ordered:
        return {"samples": 0, "mean": None, "p50": None, "p95": None}
    return {
        "samples": len(values), "mean": fmean(values),
        "p50": ordered[ceil(len(values) * 0.50) - 1],
        "p95": ordered[ceil(len(values) * 0.95) - 1],
    }


def _recovery(rows: list[dict]) -> dict:
    """只统计曾经锁定后发生的丢失。从再次可定位的第一帧计时，不把遮挡时长算进去。"""
    tracked = interrupted = False
    started = None
    attempts = 0
    recovered = []
    for row in rows:
        verdict = row["position_verdict"]
        if verdict is None:
            # 未标注区间无法判定何时恢复，不能当成连续的成功记录。
            tracked = interrupted = False
            started = None
            continue
        if verdict in ("withheld", "false_positive"):
            interrupted = tracked
            started = None
            continue
        now = row["captured_ms"]
        if tracked and (interrupted or verdict != "correct") and started is None:
            attempts += 1
            started = now
        if verdict == "correct":
            if started is not None and now >= started:
                recovered.append(now - started)
            tracked, interrupted, started = True, False, None
    return {**_distribution(recovered), "attempts": attempts, "unrecovered": attempts - len(recovered)}


def score_positions(report: dict, dataset: Dataset) -> None:
    errors = []
    correct = wrong = eligible = negatives = false_positives = 0
    cases = dataset.recording.frames
    for row, (sample, _), label in zip(report["frames"], cases, dataset.labels, strict=True):
        point = row.setdefault("position", None)
        error = verdict = None
        if label.point is not None:
            eligible += 1
            if point is None:
                verdict = "missed"
            else:
                error = dist(label.point, point)
                errors.append(error)
                verdict = "correct" if error <= dataset.tolerance_px else "wrong"
                correct += verdict == "correct"
                wrong += verdict == "wrong"
        elif label.labelled:
            negatives += 1
            verdict = "withheld" if point is None else "false_positive"
            false_positives += point is not None

        row.update(scene=label.scene, captured_ms=round(sample.captured_at.timestamp() * 1000),
                   position_verdict=verdict, error_px=error)
    issued = correct + wrong + false_positives
    report["summary"]["localization"] = {
        "eligible": eligible, "correct": correct, "wrong": wrong, "missed": eligible - correct - wrong,
        "negative": negatives, "false_positives": false_positives,
        "coverage": correct / eligible if eligible else None,
        "wrong_rate": (wrong + false_positives) / issued if issued else None,
        "error_px": _distribution(errors), "recovery_ms": _recovery(report["frames"]),
    }
