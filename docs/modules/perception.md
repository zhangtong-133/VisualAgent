# Perception · 视觉感知

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/capabilities/perception/) · [运行示例](../../README.md#视觉感知)

`vision match --template 目标.png` 配合 `--image 场景.png` 或 `--screen`。前者读文件，后者用 DXcam 采集主屏一帧。两者均提供 BGR 像素，分析完成后不保存画面。此命令独立于任务调度。

| `--method` | 适用目标 | `score` 与默认门槛 |
| --- | --- | --- |
| `template` | 大小、方向固定的图标 | 归一化相关系数，默认 0.85。纯色模板无法计算有效相关性 |
| `orb` | 有纹理、可能旋转或缩放的平面目标 | 支持同一几何变换的点对占比，默认 0.55，至少 8 对内点 |

`--threshold` 可设为 0 到 1。两种分数含义不同，都不代表概率。`Observation` 以画面左上为原点，向右为 x，向下为 y，单位为像素。未命中时 `found=false`、`box=null`，用 `reason` 区分分数不足与缺少特征。读图或采集失败返回错误。
