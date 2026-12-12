"""受控栅格环境。每次尝试从已提交的快照创建，移动只改变当前实例。"""

from dataclasses import dataclass, replace

from visual_agent.capabilities.localization import Cell, GridMap, WorldModel, localize
from visual_agent.domain.models import JsonObject
from visual_agent.ports.executors import ActionSpec

from .mock_executor import milliseconds

# 每步都会渲染画面并持久化地图快照，限制单帧大小与单任务的动作总数。
MAX_CELLS = 1024
MAX_STEPS = 1024
GRID_STEP = "sandbox.grid_step"


def _cell(value: object, name: str, grid: GridMap) -> Cell:
    if not isinstance(value, list) or len(value) != 2 or any(type(n) is not int for n in value):
        raise ValueError(f"{name} 必须是两个整数构成的坐标")
    cell = (value[0], value[1])
    if not grid.walkable(cell):
        raise ValueError(f"{name} 必须位于地图可通行区域")
    return cell


@dataclass(frozen=True, slots=True)
class GridState:
    grid: GridMap
    position: Cell
    target: Cell
    hidden: frozenset[Cell]
    remaining: int
    delay_ms: int

    @classmethod
    def parse(cls, data: JsonObject) -> "GridState":
        if set(data) - {"rows", "start", "target", "hidden", "max_steps", "delay_ms"}:
            raise ValueError("导航参数仅支持 rows、start、target、hidden、max_steps 和 delay_ms")
        rows = data.get("rows")
        if not isinstance(rows, list) or not all(isinstance(row, str) for row in rows):
            raise ValueError("rows 必须是地图文本行数组")
        grid = GridMap(tuple(rows))
        if grid.width * grid.height > MAX_CELLS:
            raise ValueError(f"测试地图最多支持 {MAX_CELLS} 格")
        start = _cell(data.get("start"), "start", grid)
        target = _cell(data.get("target"), "target", grid)
        obstacles = data.get("hidden", [])
        if not isinstance(obstacles, list):
            raise ValueError("hidden 必须是坐标数组")
        hidden = frozenset(_cell(cell, "hidden", grid) for cell in obstacles)
        if start in hidden or target in hidden:
            raise ValueError("隐藏障碍不能占据起点或终点")
        remaining = data.get("max_steps", MAX_STEPS)
        if type(remaining) is not int or not 1 <= remaining <= MAX_STEPS:
            raise ValueError(f"max_steps 必须是 1 到 {MAX_STEPS} 的整数")
        return cls(grid, start, target, hidden, remaining, milliseconds(data.get("delay_ms", 0), "delay_ms"))

    def step(self) -> ActionSpec:
        return ActionSpec(GRID_STEP, {
            "rows": list(self.grid.rows), "start": list(self.position), "target": list(self.target),
            "hidden": [list(cell) for cell in sorted(self.hidden)],
            "max_steps": self.remaining, "delay_ms": self.delay_ms,
        }, max_attempts=3)

    def advance(self, position: Cell, blocked: Cell | None) -> "GridState":
        grid = self.grid
        hidden = self.hidden
        if blocked is not None:
            # 只有碰到障碍后才把它写入已知地图，规划器看不到尚未发现的障碍。
            x, y = blocked
            rows = list(grid.rows)
            rows[y] = rows[y][:x] + "#" + rows[y][x + 1:]
            grid = replace(grid, rows=tuple(rows))
            hidden = hidden.difference({blocked})
        return replace(self, grid=grid, position=position, hidden=hidden, remaining=self.remaining - 1)


class GridEnvironment:
    def __init__(self, state: GridState):
        self.state = state
        self.position = state.position

    def observe(self) -> WorldModel:
        from visual_agent.capabilities.perception.demo import navigation_images
        from visual_agent.capabilities.perception.frame import Frame
        from visual_agent.capabilities.perception.matching import observe

        pixels, marker, target = navigation_images(
            self.state.grid.rows, position=self.position, destination=self.state.target, side=56,
        )
        frame = Frame.from_image(pixels, source="synthetic", calibration_id=self.state.grid.calibration_id)
        return localize(
            self.state.grid, observe(frame, marker, name="self", reject_template_ties=True),
            observe(frame, target, name="target", reject_template_ties=True),
        )

    def move(self, destination: Cell) -> bool:
        """只接受相邻格。返回移动回执，最终位置仍须从新画面核实。"""
        x, y = self.position
        dx, dy = destination
        if abs(x - dx) + abs(y - dy) != 1 or not self.state.grid.walkable(destination):
            raise ValueError("移动必须指向相邻的通路")
        if destination in self.state.hidden:
            return False
        self.position = destination
        return True
