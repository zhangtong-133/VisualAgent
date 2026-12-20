"""从工作区源码打包，构建产物留在仓库的 build 和 dist 目录下。"""

from importlib.util import find_spec
from pathlib import Path
from subprocess import run
from sys import executable, platform


def build() -> None:
    if platform != "win32":
        raise SystemExit("请在 Windows 上打包")
    # PyInstaller 可能把缺失的延迟导入记为警告，生成无法采集的程序。
    required = ("PyInstaller", "_tkinter", "cv2", "numpy", "dxcam", "comtypes")
    missing = [name for name in required if find_spec(name) is None]
    if missing:
        raise SystemExit("缺少打包依赖：" + ", ".join(missing))
    entry = Path(__file__).resolve().with_name("desktop.py")
    app = entry.parents[1]
    root = app.parents[1]
    work = root / "build" / "roco-windows"
    run([
        executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed",
        "--name", "RocoGuide", "--noupx", "--workpath", str(work),
        "--specpath", str(work), "--distpath", str(root / "dist"),
        "--paths", str(app / "src"), "--paths", str(root / "src"),
        # DXcam 按处理器类型动态导入扩展模块。
        "--hidden-import", "dxcam.processor._numpy_kernels", str(entry),
    ], cwd=root, check=True)


if __name__ == "__main__":
    build()
