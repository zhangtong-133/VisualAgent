# Adapters · 动作执行器

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/adapters/) · [开发与验收](../development.md)

`MockActionExecutor` 实现[同步执行器接口](ports.md#actionexecutor)。`demo_steps()` 提供[三步演示任务](../../README.md#运行模拟任务)。

## 模拟场景

通过 `ActionSpec.input` 设置 `outcomes`，例如 `["failure", "success"]`。按动作的 `attempt` 取值，超出列表时沿用最后一项。默认成功，重试次数由 `max_attempts` 限定。

| 结果 | 行为 |
| --- | --- |
| `success` | 返回步骤名与尝试次数 |
| `failure` | 已确认失败，可重试 |
| `timeout` | 已确认未生效的超时，可重试 |
| `unknown` | 外部效果未知，任务进入恢复状态 |

`delay_ms` 模拟耗时，`timeout_ms` 限制等待时间，均为非负整数。达到时限按超时处理，结果未知时仍须核实。等待可被取消信号打断，暂停在步骤结束后生效。

## 受控导航

`task create --type navigate` 默认使用[内置场景](../../README.md#受控导航)。可将以下 JSON 传给 `--goal`。

```json
{"rows":[".....","....."],"start":[0,0],"target":[4,0],"hidden":[[2,0]],"max_steps":12}
```

`rows` 遵循[栅格约定](localization.md)。`hidden` 可省略，只有碰到障碍才更新已知地图。每次决策只走一格。动作成功表示反馈已验证，只有 `arrived` 才表示到达。地图最多 1024 格，默认最多 1024 次决策，包含受阻步骤。

沙箱在移动前后各同步观察一次。复用旧帧或采集时间超出本次观察窗口时返回 `STALE_FRAME`。核实画面的来源、原图尺寸、裁剪区域、标定或地图发生变化时返回 `VIEW_MISMATCH`。两种情况都不会据此标记障碍。

[栅格环境](../../src/visual_agent/adapters/grid.py)用已知状态生成模拟画面，受阻时将对应格子永久标为障碍。[导航执行器](../../src/visual_agent/adapters/navigation.py)每次尝试使用独立内存副本，验证失败时丢弃副本，单步最多尝试 3 次。重启时仅 `sandbox.grid_step` 可根据未提交的结果确认该步没有持久化效果。外部动作仍须查询独立回执。

## 扩展适配器

新增适配器时说明可中断条件、停止边界和最长等待时间。外部效果无法确认时返回 `UNKNOWN`，交由 [Runtime 核实](runtime.md#恢复策略)。
