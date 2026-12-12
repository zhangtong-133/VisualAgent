"""在已定位的地图上计算路径，不执行移动。"""

from .astar import Route, plan_route

__all__ = ["Route", "plan_route"]
