"""只读栅格地图。坐标按 (x, y) 传递，访问文本行时先取 y。"""

from dataclasses import dataclass

from visual_agent.capabilities.perception.models import FrameInfo

type Cell = tuple[int, int]


@dataclass(frozen=True, slots=True)
class GridMap:
    rows: tuple[str, ...]
    calibration_id: str | None = None

    def __post_init__(self) -> None:
        if self.calibration_id is not None and (
            not isinstance(self.calibration_id, str) or not self.calibration_id.strip()
        ):
            raise ValueError("标定版本不能为空")
        if isinstance(self.rows, str):
            raise ValueError("地图需要按行传入")
        # 固化调用方提供的行，规划期间不能因外部修改而改变障碍布局。
        object.__setattr__(self, "rows", tuple(self.rows))
        if not self.rows or not all(isinstance(row, str) and row for row in self.rows):
            raise ValueError("地图不能为空或包含空行")
        for number, row in enumerate(self.rows, start=1):
            if len(row) != self.width:
                raise ValueError(f"地图第 {number} 行宽度不一致")
            if set(row) - {".", "#"}:
                raise ValueError(f"地图第 {number} 行只能包含 . 和 #")

    @property
    def width(self) -> int:
        return len(self.rows[0])

    @property
    def height(self) -> int:
        return len(self.rows)

    def contains(self, cell: Cell) -> bool:
        x, y = cell
        return 0 <= x < self.width and 0 <= y < self.height

    def walkable(self, cell: Cell) -> bool:
        x, y = cell
        return self.contains(cell) and self.rows[y][x] == "."


@dataclass(frozen=True, slots=True)
class WorldModel:
    """一次规划使用的地图与位置快照。None 表示对应标记未被识别。"""

    grid: GridMap
    start: Cell | None
    goal: Cell | None
    ambiguous_markers: bool = False
    frame: FrameInfo | None = None

    def __post_init__(self) -> None:
        # 直接构造和替换世界快照时也要遵守定位约束，避免长时间持有整张截图。
        if self.frame is not None:
            if not isinstance(self.frame, FrameInfo):
                raise ValueError("世界模型只能携带帧信息")
            if self.frame.calibration_id != self.grid.calibration_id:
                raise ValueError("画面与地图标定版本不一致")
        for cell in (self.start, self.goal):
            if cell is None:
                continue
            if not isinstance(cell, tuple) or len(cell) != 2 or any(type(n) is not int for n in cell):
                raise ValueError("栅格坐标必须是两个整数构成的元组")
