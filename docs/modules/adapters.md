# Adapters · 模拟动作执行器

[架构总览](../visual-agent-architecture-v1.0.md) · [源码目录](../../src/visual_agent/adapters/) · [开发与验收](../development.md)

MockActionExecutor 实现同步 [ActionExecutor 接口](ports.md#actionexecutor)。它根据 `action_type` 判断是否支持动作，读取动作输入和 [ExecutionContext](runtime.md#executioncontext)，将执行结果返回给 Runtime。任务状态由 Runtime 按[领域规则](domain.md)推进。

## 模拟场景

| 场景 | 模拟行为 | Runtime 验证重点 |
| --- | --- | --- |
| 成功 | 返回已确认的执行结果 | 保存输出和成功事件，继续下一步或结束任务 |
| 失败 | 返回明确的失败原因 | 检查重试预算，保留逻辑动作 ID |
| 超时 | 模拟超过执行期限 | 区分已确认失败与结果未知，避免重复执行 |
| 结果不确定 | 无法确认外部动作是否生效 | 进入恢复流程，确认结果前暂停重放 |
| 执行耗时 | 模拟动作持续运行 | 验证暂停和取消请求在安全边界生效 |

## 扩展适配器

新增视觉感知、规划或动作适配器时，沿用统一的调度入口。具体动作的中断能力、安全停止边界和最大等待时间由适配器说明。需要确认外部动作是否生效时，按[接口契约](ports.md)扩展验证能力。恢复判定见 [Runtime](runtime.md#恢复策略)，跨模块测试场景见[故障注入测试](../development.md#故障注入测试)。
