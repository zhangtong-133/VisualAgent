"""每个本地数据库记录一次路线跟随，不保存画面或历史定位。"""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from .follow import RouteFollower


def _signature(follower: RouteFollower) -> str:
    # 绑定实际解析出的世界坐标和访问顺序，忽略拼图范围、文件位置和无关点库更新。
    data = {
        "closed": follower.source_closed,
        "points": [(i, asdict(p)) for i, p in sorted(follower.points.items())],
        "gaps": sorted(follower.gaps.items()),
        "radius": float(follower.radius),
        "corridor": float(follower.corridor),
    }
    return sha256(json.dumps(data, allow_nan=False).encode()).hexdigest()


@contextmanager
def open_progress(path: Path, follower: RouteFollower) -> Iterator[Callable[[], None]]:
    """恢复一次，随后每个已确认的状态变化独立提交，后续帧异常不会回滚先前进度。"""
    key = _signature(follower)
    new = not path.exists()
    try:
        with closing(sqlite3.connect(path)) as db:
            if new:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("CREATE TABLE route_progress (id INTEGER PRIMARY KEY CHECK(id=1), "
                               "version INTEGER, signature TEXT, visited INTEGER, departed INTEGER) STRICT")
                    db.execute("INSERT INTO route_progress VALUES (1, 1, ?, 0, 1)", (key,))
            row = db.execute("SELECT version, signature, visited, departed FROM route_progress WHERE id=1").fetchone()
            if row is None or row[0] != 1 or row[3] not in (0, 1):
                raise ValueError("路线进度格式或版本无效")
            if row[1] != key:
                raise ValueError("路线或跟随参数与已有进度不一致，请使用新的进度文件")
            follower.restore(row[2], bool(row[3]))
            saved = follower.visited, follower.departed

            def save() -> None:
                nonlocal saved
                current = follower.visited, follower.departed
                if current == saved:
                    return
                # 比对上次读取的状态，防止旧进程覆盖其他回放已提交的进度。
                with db:
                    result = db.execute(
                        "UPDATE route_progress SET visited=?, departed=? "
                        "WHERE id=1 AND version=1 AND signature=? AND visited=? AND departed=?",
                        (*current, key, *saved),
                    )
                    if result.rowcount != 1:
                        raise ValueError("路线进度已被其他回放修改，请重新加载")
                saved = current

            yield save
    except sqlite3.Error as error:
        raise ValueError(f"无法读写路线进度 {path}，请检查文件格式和权限") from error
