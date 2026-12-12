"""单帧视觉感知。仅在读取或分析像素时加载视觉依赖。"""

from importlib import import_module

VISION_INSTALL_HINT = '请在项目根目录运行 python -m pip install -e ".[vision]" 安装视觉依赖'


def vision_available() -> bool:
    """导航提交和重启核实都要检查依赖能否实际加载。"""
    try:
        import_module(".matching", __name__)
    except ImportError:
        return False
    return True
