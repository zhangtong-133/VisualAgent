# Navigation · 单步导航

[架构总览](../visual-agent-architecture-v1.0.md) · [源码](../../src/visual_agent/capabilities/navigation.py) · [受控导航](adapters.md#受控导航)

`Guidance(world)` 从一次[定位快照](localization.md)计算[路线](planning.md)。只读应用取 `next_cell` 提示下一格。没有下一格时，`arrived` 表示已到达，其他情况查看 `route.reason`。换帧后重新计算，不沿用上一次提示。

需要核实移动时，调用方提供移动回执、移动结束后的观察和核实时间窗口。`verify` 要求帧 ID 更新、视图与地图一致、目标明确且未变化。移动成功且观察到达建议格时返回 `moved` 或 `arrived`。只有明确受阻且仍在原位才返回 `blocked`。缺少回执或位置与回执不符时返回 `unconfirmed`。

导航能力不发出移动指令，也不推断能否重试。沙箱自行决定是否更新障碍和追加步骤。
