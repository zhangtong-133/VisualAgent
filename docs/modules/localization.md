# Localization · 地图与定位

[架构总览](../visual-agent-architecture-v1.0.md) · [源码](../../src/visual_agent/capabilities/localization/) · [示例](../../README.md#定位与路径规划)

`GridMap` 使用等长文本行，`.` 可通行，`#` 为障碍。坐标 `(x, y)` 从左上角 `(0, 0)` 开始，向右、向下递增。地图由调用方提供，画面中的标记分别代表自身和目标。

`localize(grid, start, goal)` 将同一帧的两个 [Observation](perception.md) 转成 `WorldModel`。画面按行列均分，模板匹配取框中心，ORB 取裁剪前的投影中心。分界线归右侧或下侧。未命中或中心在画面外时位置为空。

`plan vision` 从 `--image` 或显式指定的 `--screen` 读取一帧，按[视觉匹配参数](perception.md)查找两个标记。画面须正对并覆盖整张地图，可用 `--region X Y W H` 在匹配前裁出地图区域，单位为原图像素。旋转、透视和局部滚动地图需要额外校准。
