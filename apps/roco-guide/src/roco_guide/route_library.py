"""按用户保存路线引用和最近校验的摘要。原始路线和点位库始终只读。"""

import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .routes import load_route


@dataclass(frozen=True)
class Entry:
    path: Path
    points: Path | None
    name: str
    source: str
    resolved: int
    nodes: int
    segments: int
    layers: str

    @property
    def key(self):
        # Windows 下同一路径的大小写差异不应产生重复项。
        return os.path.normcase(str(self.path)), os.path.normcase(str(self.points or ""))

    @classmethod
    def inspect(cls, path: Path, points: Path | None = None):
        path = path.resolve()
        points = points.resolve() if points else None
        route = load_route(path, points)
        count = route.summary
        if not count["resolved"]:
            raise ValueError("没有可定位的节点，请检查图层和点位库版本。")
        layers = " / ".join(dict.fromkeys(segment.layer for segment in route.segments))
        return cls(path, points, route.name, route.source, count["resolved"], count["nodes"],
                   count["segments"], layers)


class RouteLibrary:
    def __init__(self, database: Path | None = None):
        if database is None:
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
            database = base / "RocoGuide" / "routes.sqlite3"
        self.database = database
        database.parent.mkdir(exist_ok=True, parents=True)
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS routes (
                route_key TEXT, points_key TEXT, path TEXT, points TEXT, name TEXT, source TEXT,
                resolved INTEGER, nodes INTEGER, segments INTEGER, layers TEXT,
                PRIMARY KEY(route_key, points_key))""")

    def connect(self):
        return sqlite3.connect(self.database, timeout=0.25)

    def entries(self) -> list[Entry]:
        with closing(self.connect()) as db:
            rows = db.execute("""SELECT path, points, name, source, resolved, nodes, segments, layers
                                 FROM routes ORDER BY name, path, points""")
            return [Entry(Path(path), Path(points) if points else None, *values)
                    for path, points, *values in rows]

    def save(self, entry: Entry, *, existing_only=False):
        values = (str(entry.path), str(entry.points or ""), entry.name, entry.source,
                  entry.resolved, entry.nodes, entry.segments, entry.layers)
        with closing(self.connect()) as db, db:
            if existing_only:
                # 校验期间另一个窗口可能已移出记录，选用不能隐式重新导入。
                updated = db.execute("""UPDATE routes SET path=?, points=?, name=?, source=?,
                                        resolved=?, nodes=?, segments=?, layers=?
                                        WHERE route_key=? AND points_key=?""", (*values, *entry.key))
                if not updated.rowcount:
                    raise ValueError("该记录已移出路线库，请重新打开路线库或手动导入。")
            else:
                db.execute("INSERT OR REPLACE INTO routes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (*entry.key, *values))

    def remove(self, entry: Entry):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM routes WHERE route_key=? AND points_key=?", entry.key)
