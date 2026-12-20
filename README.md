# Visual Agent Runtime

面向 Windows 10/11 x64 的桌面视觉自动化运行时。支持模拟任务和受控栅格导航，状态与事件保存在 SQLite 中。演示不会操作真实桌面。

[架构与模块索引](docs/visual-agent-architecture-v1.0.md) · [开发计划与验收](docs/development.md)

独立应用 [洛克王国世界路线助手](apps/roco-guide/README.md) 支持瓦片拼接、路线导入与预览、离线定位、路线进度判断和录像抽帧。参见[地图资源与复测](docs/roco-p0.md)和[实机录制清单](docs/roco-capture.md)。

## 本地运行

需要 Python 3.12+。在项目根目录用 PowerShell 安装并运行基础测试。未安装视觉依赖时会跳过相关用例。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\python -m unittest discover -s tests
$agent = '.\.venv\Scripts\visual-agent.exe'
```

基础安装即可[运行模拟任务](#运行模拟任务)和[规划栅格路径](#定位与路径规划)。任务默认保存在 `data/agent.db`。不同应用建议通过 `--db` 指定独立文件，详见[任务注册与调度范围](docs/modules/application.md#任务注册与调度范围)。

## 视觉感知

安装视觉依赖后重新运行全套测试。三条演示先匹配原图，再用模板匹配和 ORB 分别识别旋转放大的卡片。

```powershell
.\.venv\Scripts\python -m pip install -e ".[vision]"
.\.venv\Scripts\python -m unittest discover -s tests
& $agent vision demo
& $agent vision demo --rotated
& $agent vision demo --rotated --method orb
& $agent vision match --template .\target.png --image .\scene.png
```

三条演示的 `found` 依次应为 `true`、`false`、`true`。第二条展示固定模板在旋转和缩放后的局限。

最后一条使用自备的目标图和场景图。仅当把 `--image .\scene.png` 换成 `--screen` 时才采集主屏一帧。可加 `--region X Y W H` 限定识别区域，输出同时给出局部坐标和[原图坐标](docs/modules/perception.md#帧与坐标)。命令输出 JSON，不保存截图或操作桌面。

## 定位与路径规划

[示例地图](examples/grid.txt)用 `.` 表示通路、`#` 表示障碍。首条命令只需基础安装。第二条使用视觉依赖，在合成画面中识别起终点。两条命令都应绕过中间的墙，返回 `cost=8`。

```powershell
& $agent plan route --map .\examples\grid.txt --start 0 0 --goal 4 0
& $agent plan demo
```

使用自己的地图和标记时，运行 `plan vision --map grid.txt --image map.png --start-template self.png --goal-template goal.png`。画面范围见[定位说明](docs/modules/localization.md)。命令只返回路径，不执行移动。

## 离线回放

安装视觉依赖后，用合成截图检查逐帧提示。遮挡、重复标记、过期和切图时应暂停提示，恢复后重新定位。全程不采集桌面、不移动角色、不创建任务。

```powershell
$replay = & $agent plan replay --demo | ConvertFrom-Json
$replay.frames | Format-Table index, start, goal, next_cell, arrived, reason, verdict
$replay.summary
```

用 `plan replay --manifest .\replay.json` 读取自己的截图。[清单格式、指标与性能对照](docs/modules/replay.md)

## 受控导航

安装上方视觉依赖后，在内存地图中从 `(0, 0)` 前往 `(4, 0)`。第二步遇到隐藏障碍，位置不变。程序根据新画面验证结果、更新地图并绕行。

```powershell
$nav = & $agent task create --type navigate | ConvertFrom-Json
$nav.actions | ForEach-Object { $_.output } | Format-Table before, requested, after, feedback, verified
```

默认应看到 `blocked`，最后一行是 `arrived`。自定义地图和重试规则见[导航适配器](docs/modules/adapters.md#受控导航)。

## 运行模拟任务

**创建与查询**　移动步骤首次失败、重试成功，三个动作的尝试次数应为 1、2、1。重复使用 `--request-id` 返回原任务，任务类型或动作不兼容时会报冲突。改变目标时请使用新 ID。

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
