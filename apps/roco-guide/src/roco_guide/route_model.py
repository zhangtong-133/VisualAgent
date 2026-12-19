"""应用内部使用类型化路线，仅在导出时转换为兼容的 JSON 结构。"""

from dataclasses import asdict, dataclass, field
from enum import StrEnum

from .tiles import TileRegion


class BreakReason(StrEnum):
    MISSING_ID = "missing_id"
    DUPLICATE_ID = "duplicate_id"
    CUSTOM_POINT = "custom_point"
    INVALID_POINT = "invalid_point"
    MISSING_LAYER = "missing_layer"
    LAYER_CHANGE = "layer_change"


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    layer: str
    id: str | None = None


@dataclass(frozen=True)
class InvalidPoint:
    category: str
    index: int
    id: str | None
    message: str


@dataclass(frozen=True)
class RouteBreak:
    order: int
    reason: BreakReason
    id: str | None = None
    from_layer: str | None = None
    to_layer: str | None = None

    def to_dict(self) -> dict:
        data = {"order": self.order, "reason": self.reason.value}
        if self.reason == BreakReason.LAYER_CHANGE:
            return {**data, "from": self.from_layer, "to": self.to_layer}
        return {**data, "id": self.id}


@dataclass(frozen=True)
class RouteNode:
    order: int
    point: Point
    pixel: tuple[float, float] | None

    def to_dict(self) -> dict:
        return {
            "order": self.order, "id": self.point.id, "x": self.point.x, "y": self.point.y,
            "pixel": list(self.pixel) if self.pixel is not None else None,
        }


@dataclass
class RouteSegment:
    layer: str
    nodes: list[RouteNode] = field(default_factory=list)


@dataclass
class Route:
    name: str
    source: str
    source_closed: bool
    region: TileRegion | None
    duplicate_ids: list[str]
    invalid_points: list[InvalidPoint]
    segments: list[RouteSegment] = field(default_factory=list)
    breaks: list[RouteBreak] = field(default_factory=list)

    @property
    def can_close(self) -> bool:
        return (self.source_closed and not self.breaks and len(self.segments) == 1
                and len(self.segments[0].nodes) > 1)

    @property
    def summary(self) -> dict[str, int]:
        resolved = sum(len(segment.nodes) for segment in self.segments)
        missing = sum(b.reason != BreakReason.LAYER_CHANGE for b in self.breaks)
        projected = sum(n.pixel is not None for s in self.segments for n in s.nodes)
        return {"nodes": resolved + missing, "resolved": resolved, "projected": projected,
                "segments": len(self.segments), "breaks": len(self.breaks)}

    def to_dict(self) -> dict:
        return {
            "name": self.name, "source": self.source, "source_closed": self.source_closed,
            "can_close": self.can_close, "region": asdict(self.region) if self.region else None,
            "duplicate_ids": self.duplicate_ids, "invalid_points": [asdict(p) for p in self.invalid_points],
            "summary": self.summary, "breaks": [b.to_dict() for b in self.breaks],
            "segments": [{"layer": s.layer, "nodes": [n.to_dict() for n in s.nodes]} for s in self.segments],
        }
