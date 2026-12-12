# 开发计划与验收

[架构与模块索引](visual-agent-architecture-v1.0.md) · [安装与测试](../README.md#本地运行) · [扩展性评估](assessment.md)

## 已交付能力

| 阶段 | 验收边界 | 自动化用例 |
| --- | --- | --- |
| V1.0 · M0.1–M0.2 | 可安装的包、状态机、幂等与事务回滚 | [模型](../tests/test_models.py) · [转换](../tests/test_transitions.py) · [持久化](../tests/test_persistence.py) |
| V1.0 · M0.3–M0.5 | 串行调度、模拟执行、任务控制与中断核实 | [调度](../tests/test_runtime.py) · [模拟](../tests/test_mock_executor.py) · [恢复](../tests/test_recovery.py) |
| V1.0 · M0.6 | Windows CLI 单次命令、交互会话与进程互斥 | [应用服务](../tests/test_service.py) · [命令行](../tests/test_cli.py) |
| V1.1 | 本地图片、DXcam 单帧输入、模板与 ORB 匹配 | [视觉感知](../tests/test_perception.py) |
| V1.2 | 全图栅格定位和四方向最短路径 | [路径对照](../tests/test_planning.py) · [视觉集成](../tests/test_plan_vision.py) |
| V1.3 | 内存栅格逐步验证、动态追加、绕障与恢复 | [受控导航](../tests/test_navigation.py) |

## V1.4 架构优化

- V1.4.1 已加入[依赖边界测试](../tests/test_architecture.py)和 [Windows 双环境持续集成](../.github/workflows/tests.yml)，基础安装与视觉安装分别验收。
- V1.4.2 已统一[任务注册与调度范围](modules/application.md#任务注册与调度范围)。[回归测试](../tests/test_task_registry.py)覆盖跨应用队列、重启核实、请求冲突和动态追加。
- V1.4.3 已统一[帧与坐标](modules/perception.md#帧与坐标)。[帧模型测试](../tests/test_frame.py)和[视觉规划测试](../tests/test_plan_vision.py)覆盖混帧、时效、裁剪与标定一致性。
- V1.4.4 已分离[导航决策](modules/navigation.md)和[受控环境](modules/adapters.md#受控导航)。[脚本环境测试](../tests/test_guidance.py)覆盖回执缺失、画面冲突、时钟回退与障碍更新。
- V1.4.5 已支持[离线回放与性能对照](modules/replay.md)。[评分测试](../tests/test_replay.py)和[视觉回放测试](../tests/test_replay_vision.py)覆盖误引导、时序、切图、遮挡与恢复提示。

首个应用已完成[小地图定位的合成对照](roco-p0.md#合成对照结果)。下一步按[实机录制清单](roco-capture.md)采集同一条短路线，依据[验收条件](assessment.md#首个应用如何验收)复测。

## 后续架构演进规划

下列方向按需求选择，进入下一版本前先复现问题并确定验收指标。

| 阶段 | 何时考虑 | 可选能力 |
| --- | --- | --- |
| V2.0 · Runtime 增强 | 出现可测的排队延迟、资源冲突、阻塞隔离或恢复成本问题 | 异步 I/O、多任务调度、多 Worker、资源管理、独立进程执行器、检查点 |
| V3.0 · AI Agent | 确定性规则难以解释目标或动态调整计划 | LLM 规划、多模态、工具注册、记忆、多 Agent 协作、人工确认。执行约束和恢复仍归 Runtime |
| V4.0 · 通用基础设施 | 单机性能、部署或租户隔离成为限制 | Rust 核心、独立执行服务、分布式调度、消息总线、统一工具协议、多租户权限 |

## 工程约束与验证

- Domain 管理状态转换。Runtime 通过接口协调执行和持久化，业务代码不直接操作 SQLite，执行器不修改任务生命周期。
- 关键状态与事件原子提交。外部效果未知时先核实，确认失败后才按预算重试。
- 新增能力先明确接口和行为，再补实现与测试。避免为未经验证的并发需求引入分布式依赖。
- 单元测试覆盖模型、状态、重试、时间与 ID。集成测试覆盖请求去重、动作调度、控制、事件顺序和数据库重开。
- 故障测试覆盖创建回滚、执行失败与超时、运行中取消或退出、结果落库前崩溃和重复重启。未知效果不得重复执行。
- 分别在基础环境和安装 `[vision]` 的环境运行测试。发布前在干净的 Windows Python 3.12 环境安装 wheel，验证 CLI 与测试。

## 中文注释与提交规范

核心代码使用中文注释解释设计原因、状态约束和异常边界。修改重试、并发或事务逻辑时，同步检查相关注释和测试是否仍符合实际行为。保留代码标识符和事件名的原始拼写，方便检索。

提交采用 Angular 格式 `type(scope): 中文摘要`。类型和模块名使用小写英文，摘要以动词开头，末尾省略句号。正文与标题之间空一行，用中文说明变更动机和影响。每次提交聚焦一个可以独立验证的改动。
