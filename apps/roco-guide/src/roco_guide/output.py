"""离线导出文件的无覆盖发布。"""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_new(path: Path, data: bytes) -> None:
    # 同目录临时文件保证发布不跨卷。由系统在发布时检查重名，避免先检查再写入的竞态。
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        if os.name == "nt":
            temp.rename(path)
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)
