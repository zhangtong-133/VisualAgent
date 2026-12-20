"""原子发布导出文件与配置。"""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from visual_agent.application.replay.manifest import read_manifest


def save_config(path: Path, data: dict) -> None:
    """新建时不覆盖，更新时只允许同类配置，避免将路线或清单改写成配置。"""
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    if not path.exists():
        write_new(path, payload)
        return
    if read_manifest(path).get("format") != data["format"]:
        raise ValueError("已有文件不是同类配置，请另选文件名")
    _publish(path, payload, replace=True)


def write_new(path: Path, data: bytes) -> None:
    _publish(path, data, replace=False)


def _publish(path: Path, data: bytes, *, replace: bool) -> None:
    # 同目录临时文件保证发布不跨卷。由系统在发布时检查重名，避免先检查再写入的竞态。
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        if replace:
            os.replace(temp, path)
        elif os.name == "nt":
            temp.rename(path)
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)
