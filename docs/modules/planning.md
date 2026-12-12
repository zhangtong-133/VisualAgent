# Planning · 路径规划

[架构总览](../visual-agent-architecture-v1.0.md) · [源码](../../src/visual_agent/capabilities/planning/) · [示例](../../README.md#定位与路径规划)

`plan_route(world)` 在 [WorldModel](localization.md) 上执行 A*，上下左右每步代价为 1，以曼哈顿距离估计剩余步数。规划只读取静态快照，不控制桌面。

成功时 `path` 包含起终点，`cost` 是步数，同格时为 0。失败时 `found=false`、`path=[]`、`cost=null`。通过 `reason` 区分起终点未定位、越界、被占用和路径不连通（`unreachable`）。
