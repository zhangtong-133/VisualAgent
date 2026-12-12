# Localization · 地图与定位

[架构总览](../visual-agent-architecture-v1.0.md) · [源码](../../src/visual_agent/capabilities/localization/) · [示例](../../README.md#定位与路径规划)

`GridMap` 使用等长文本行，`.` 可通行，`#` 为障碍。坐标 `(x, y)` 从左上角 `(0, 0)` 开始，向右、向下递增。地图由调用方提供，画面中的标记分别代表自身和目标。

`localize(grid, start, goal)` 将同一帧的两个 [Observation](perception.md) 转成 `WorldModel`。画面按行列均分，模板匹配取框中心，ORB 取裁剪前的投影中心。分界线归右侧或下侧。未命中或中心在画面外时位置为空。

[定位函数](../../src/visual_agent/capabilities/localization/projection.py)校验[帧身份和视图](perception.md#帧与坐标)。不同帧、不同裁剪区域或不同标定版本的观察不能合并。`GridMap` 与画面的 `calibration_id` 必须一致，默认均为空。视觉定位后的 `WorldModel.frame` 保留帧信息，手工指定坐标时为空。

用 `plan vision --max-frame-age-ms 500` 或 `localize(..., max_age=timedelta(milliseconds=500))` 可限制定位时的帧龄。超过限制或时间来自未来时停止定位。默认不限帧龄以支持离线图片，回放可通过 `now` 指定参考时间。

`plan vision` 从 `--image` 或显式指定的 `--screen` 读取一帧，按[视觉匹配参数](perception.md)查找两个标记。画面须正对并覆盖整张地图，可用 `--region X Y W H` 在匹配前裁出地图区域，单位为原图像素。旋转、透视和局部滚动地图需要额外校准。

## 平面地图配准

安装视觉依赖后，可用 [MapReference](../../src/visual_agent/capabilities/localization/registration.py) 缓存参考图的地标特征。`align(view)` 用 ORB 对应点和 RANSAC 估计平移、旋转及等比缩放。两张图可分别裁剪，`project` 和 `to_screen` 都使用各自原图的像素坐标。

同一视图匹配多块底图可调用 `align_references(view, references, mask=...)`，只提取一次当前帧特征。可选掩码与视图等大，非零位置参与提取。`MapReference` 的 `feature_scale` 只改变地标提取尺度，投影仍使用原图坐标。`Alignment.rotation_deg` 表示从当前画面转到底图的顺时针角度。

地标不足、分布过于集中或标定版本不符时停止定位。仅对有效地标包围的区域做转换，得到参考图坐标后调用 `grid_cell(grid, bounds, point)` 映射到指定栅格区域。地图的可通行性由应用提供。
