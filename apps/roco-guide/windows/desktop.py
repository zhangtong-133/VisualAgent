"""Windows 无控制台入口。"""

import sys
from pathlib import Path

from roco_guide.live import LiveRun
from roco_guide.profile import Profile
from roco_guide.studio import run_studio


def check_replay(path: Path) -> int:
    """打包后用已知可完成的模拟路线验收，禁止采集屏幕和读写已有进度。"""
    profile = Profile.load(path)
    if profile.mode != "simulation":
        return 2
    _, index, source, follower, _ = profile.prepare()
    worker = LiveRun(index, source, follower)
    worker.start()
    # 错误的帧时间戳可能令无窗口验收长时间等待。超时后唤醒回放线程。
    worker.join(timeout=300)
    if worker.is_alive():
        worker.request("stopped")
        worker.join()
        return 1
    result = worker.latest
    if result.state != "finished" or not result.update:
        return 1
    return 0 if result.update.progress.status == "complete" else 3


def main(args: list[str]) -> int:
    if args[:1] == ["--check-profile"]:
        try:
            return check_replay(Path(args[1])) if len(args) == 2 else 2
        except Exception:
            return 1

    try:
        match args:
            case []:
                run_studio()
            case ["--profile", filename] | [filename] if not filename.startswith("--"):
                run_studio(Path(filename).resolve())
            case _:
                raise ValueError("请直接启动，或将导航配置 JSON 拖到程序图标上。")
    except Exception as error:
        # Tk 初始化失败时也能通过系统对话框提示错误。
        from ctypes import windll
        windll.user32.MessageBoxW(None, str(error) or type(error).__name__, "Roco Guide", 0x10)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
