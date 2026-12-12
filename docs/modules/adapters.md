# Adapters · 模拟动作执行器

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

## 扩展适配器

新增适配器时说明可中断条件、停止边界和最长等待时间。外部效果无法确认时返回 `UNKNOWN`，交由 [Runtime 核实](runtime.md#恢复策略)。
