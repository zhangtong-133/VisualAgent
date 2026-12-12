# Perception · 视觉感知

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/capabilities/perception/) · [运行示例](../../README.md#视觉感知)

`vision match --template 目标.png` 配合 `--image 场景.png` 或 `--screen`。前者读文件，后者用 DXcam 采集主屏一帧。两者均提供 BGR 像素，分析完成后不保存画面。此命令独立于任务调度。

| `--method` | 适用目标 | `score` 与默认门槛 |
| --- | --- | --- |
| `template` | 大小、方向固定的图标 | 归一化相关系数，默认 0.85。纯色模板无法计算有效相关性 |
| `orb` | 有纹理、可能旋转或缩放的平面目标 | 支持同一几何变换的点对占比，默认 0.55，至少 8 对内点 |

`--threshold` 可设为 0 到 1。两种分数含义不同，都不代表概率。未命中时 `found=false`、`box=null`，用 `reason` 区分分数不足与缺少特征。读图或采集失败返回错误。

模板匹配默认取最高分。调用 `observe` 时，`reject_template_ties=True` 排除并列最高分，`require_unique_template=True` 还会排除其他达到门槛的独立候选。两种检查都忽略与最佳框相交的窗口，避免将同一图标重复计数。

## 帧与坐标

[Frame](../../src/visual_agent/capabilities/perception/frame.py) 接收 BGR 数组时复制一次，裁剪视图共享整帧只读像素。长期保留小视图也会保留原图，记录结果时只保存不含像素的 [Observation](../../src/visual_agent/capabilities/perception/models.py)。每次采集分配新 ID，`captured_at` 为收到画面的时间，`observed_at` 为识别完成时间，均使用 UTC。屏幕采集在驱动释放前固定像素。离线回放可显式传入原始采集时间。

`vision match` 和 `plan vision` 可用 `--region X Y W H` 裁剪。坐标从左上角向右、向下递增，右下边界不含在区域内。`box` 与 `frame_size` 使用局部像素，`source_box` 和 `frame.region` 使用原图像素。屏幕来源的原点为主屏左上角。`to_source` 和 `to_local` 转换点坐标，保留小数。

Python 中单次 `observe` 仍可直接传数组。多个目标参与[定位](localization.md)时，应先用 `frame = Frame.from_image(image)` 固定快照，再把同一份 `frame` 传给各次识别。直接传两次数组会创建两个独立帧。
