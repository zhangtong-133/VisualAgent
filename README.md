# Visual Agent Runtime

面向 Windows 10/11 x64 的桌面视觉自动化运行时。支持模拟任务和受控栅格导航，状态与事件保存在 SQLite 中。演示不会操作真实桌面。详见[架构总览](docs/visual-agent-architecture-v1.0.md)和[开发计划](docs/development.md)。

## 本地运行

需要 Python 3.12+。在项目根目录用 PowerShell 安装并运行测试。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\python -m unittest discover -s tests
$agent = '.\.venv\Scripts\visual-agent.exe'
```

## 视觉感知

安装可选依赖后，先用同一张识别卡比较两种方法。第二条演示会旋转并放大卡片，第三条切换到 ORB 特征匹配。

```powershell
.\.venv\Scripts\python -m pip install -e ".[vision]"
& $agent vision demo
& $agent vision demo --rotated
& $agent vision demo --rotated --method orb
& $agent vision match --template .\target.png --image .\scene.png
```

最后一条使用自备的目标图和场景图。仅当把 `--image .\scene.png` 换成 `--screen` 时才采集主屏一帧。命令输出 JSON，不保存截图或操作桌面。如何选择算法和设置阈值见[视觉感知模块](docs/modules/perception.md)。

## 定位与路径规划

[示例地图](examples/grid.txt)用 `.` 表示通路、`#` 表示障碍。首条命令只需基础安装。第二条使用视觉依赖，在合成画面中识别起终点。两条命令都应绕过中间的墙，返回 `cost=8`。

```powershell
& $agent plan route --map .\examples\grid.txt --start 0 0 --goal 4 0
& $agent plan demo
```

使用自己的地图和标记时，运行 `plan vision --map grid.txt --image map.png --start-template self.png --goal-template goal.png`。画面范围见[定位说明](docs/modules/localization.md)。命令只返回路径，不执行移动。

## 受控导航

安装上方视觉依赖后，在内存地图中从 `(0, 0)` 前往 `(4, 0)`。第二步遇到隐藏障碍，位置不变。程序根据新画面验证结果、更新地图并绕行。

```powershell
$nav = & $agent task create --type navigate | ConvertFrom-Json
$nav.actions | ForEach-Object { $_.output } | Format-Table before, requested, after, feedback, verified
```

默认应看到 `blocked`，最后一行是 `arrived`。自定义地图和重试规则见[导航适配器](docs/modules/adapters.md#受控导航)。

## 运行模拟任务

**创建与查询**　移动步骤首次失败、重试成功，三个动作的尝试次数应为 1、2、1。相同 `--request-id` 返回同一任务。

```powershell
$task = & $agent task create --type demo --request-id demo-1 | ConvertFrom-Json
$task.actions | Select-Object action_type, attempt, status
& $agent task events $task.task_id
```

**暂停、恢复和取消**　将下面的命令一起粘贴到 PowerShell。会话内的 `last` 指向刚提交的任务，最终应看到 `CANCELLED`。

```powershell
@'
task create --delay-ms 1000
task pause last
task resume last
task cancel last
task status last
exit
'@ | & $agent runtime start
```

**中断后重启**　在单独的 PowerShell 窗口运行 `.\.venv\Scripts\visual-agent.exe --db data/restart.db runtime start`。输入 `task create --delay-ms 30000`，看到 `RUNNING` 后立即关闭该窗口。回到项目目录，重新运行同一启动命令并输入 `task list`。缺少外部回执的任务会停在 `RECOVERING`。输入 `exit` 正常退出。

[命令和退出码](docs/modules/application.md) · [模拟场景](docs/modules/adapters.md#模拟场景) · [恢复策略](docs/modules/runtime.md#恢复策略)

## 模块设计与实现进度

| 包（位于 `src/visual_agent/`） | 职责与当前进度 |
| --- | --- |
| [`domain`](docs/modules/domain.md) | 领域模型、状态机、重试策略与异常 |
| [`ports`](docs/modules/ports.md) | 执行器、仓储、工作单元、时钟与 ID 生成协议 |
| [`application`](docs/modules/application.md) | 应用服务、单次命令和交互会话 |
| [`runtime`](docs/modules/runtime.md) | 串行调度、任务控制、状态查询与[重启恢复](docs/modules/runtime.md#恢复策略) |
| [`infrastructure`](docs/modules/infrastructure.md) | SQLite 持久化、JSON 日志、UTC 时钟与 UUID |
| [`adapters`](docs/modules/adapters.md) | 模拟动作执行器、栅格环境与导航验证 |
| [`capabilities/perception`](docs/modules/perception.md) | 单帧采集、模板匹配与特征匹配 |
| [`capabilities/localization`](docs/modules/localization.md) | 栅格地图、视觉定位与世界模型 |
| [`capabilities/planning`](docs/modules/planning.md) | 四方向 A* 最短路径规划 |

省略数据库路径时，任务保存在 `data/agent.db`。存储示例见[创建任务并读取事件](docs/modules/infrastructure.md#创建任务并读取事件)。
