"""同一数据库只允许一个调度器。进程异常退出时操作系统会释放文件锁。"""

import errno
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class SessionBusy(RuntimeError):
    """另一个运行时正在调度同一数据库。"""


@contextmanager
def claim_session(database: Path) -> Iterator[None]:
    path = database.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    # 锁文件可长期存在。删除再创建会让并发进程锁住不同文件。
    with Path(f"{path}.lock").open("a+b") as file:
        try:
            if os.name == "nt":
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise SessionBusy("数据库已有运行中的调度器，请通过原运行时控制任务") from error
        yield


def session_active(database: Path) -> bool:
    try:
        with claim_session(database):
            return False
    except SessionBusy:
        return True
