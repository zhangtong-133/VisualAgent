# 洛克王国世界 · 地图资源与离线定位

[开发顺序](development.md#洛克王国世界路线助手) · [实机录制清单](roco-capture.md) · [复测命令](#复测)

## 地图与路线资源

应用读取本地点位、路线和瓦片。资源放在 `data/roco/`，按来源、版本和图层分开。LKMapTools 的路线版本 `1.0` 表示格式，点位与路线仍需取自同一次提交。

| 来源 | 可用内容 | 接入要求 |
| --- | --- | --- |
| [BWIKI 大地图](https://wiki.biligame.com/rocom/大地图) | where-to-go [读取图层和点位][fetch]，按需加载瓦片 | 先选一个图层和缩放级别，检查瓦片缺口及细节。完整高清底图覆盖范围待验证 |
| [where-to-go 坐标][coord] | 256 像素瓦片。世界坐标 `(lng, lat)` 乘 `2^z / 128` 得到像素坐标 | 减去拼图左上角的像素偏移，再投影到底图。保留负坐标，验证正反转换和边界 |
| [where-to-go 路线][path] | 节点自带 X、Y，可附图层和点位 ID | 图层缺失时需确认归属，跨层时分段，单独标注出入口 |
| [LKMapTools 点位][points]与[预设路线][routes] | 点位按类别分组，坐标为字符串。路线通过顺序号和 ID 引用点位 | 跳过空类别，按同版 ID 关联，缺失或多解时报告异常。原项目的[固定偏移][offset]仅适用其底图 |

用 LKMapTools 版本 `26a5d14` 的 4,880 个点位复测，4 条路线的 4,345 个节点均可唯一关联，共 167 处跨层。「全紫眠枭之星S3」的 86 个节点分为 10 段。分段只保留原顺序，通行性和底图地标对齐仍需实测。

[站点授权说明](https://wiki.biligame.com/rocom/首页)标注 Wiki 数据采用 CC BY-NC-SA 4.0。使用前核对具体图片和路线的来源及授权，记录署名、版本和修改。两个项目的[代码许可][license]和[许可声明][notice]不替代素材授权。

## 定位方案

- 借鉴 LKMapTools 的[分块特征][pool]和[跨帧复核][vote]，用 ORB 搜索起点。保留截图原尺寸和裁剪位置，多个远距候选同时成立时暂停。
- 借鉴 where-to-go 的[边缘跟踪][edge]和[重定位][verify]，持续移动时优先局部匹配。底图转角和角色朝向分别处理。仅确认过的位置可更新搜索中心。
- 首轮只在离线回放中输出栅格提示。实机复测需验证箭头是否居中、底图是否旋转，以及遮挡和传送后的恢复表现。

## 合成对照结果

[样本生成器](../apps/roco-guide/src/roco_guide/minimap/demo.py)用地形种子 42、13、86 和比例 0.75、1、1.25 交叉生成 9 组，每组 47 帧。各方法使用相同的 369 帧有效位置和 54 帧应暂停画面。定位误差不超过 5 个底图像素算正确。已知起点来自独立配置，标注仅供评分。

| 方法 | 已知起点正确定位 | 未知起点正确定位 | 已知起点丢失后恢复 | 已知起点耗时 |
| --- | ---: | ---: | ---: | ---: |
| ORB 全图分块 | 257 / 369 | 257 / 369 | 43 / 46 | 14.3 ms |
| 边缘局部搜索 | 198 / 369 | 需要起点 | 15 / 42 | 5.1 ms |
| 混合 | 317 / 369 | 312 / 369 | 43 / 45 | 13.0 ms |

混合方案在水岸路段比 ORB 多定位 53 帧。跳变、遮挡或中断后要用新帧确认，等待也计为漏定位。恢复次数按各方法首次锁定后的丢失事件统计。三种方法均未在这批样本中误引导，实际游戏效果待验证。耗时取本机 9 组读图到决策的 P95 中位数，不含底图初始化和评分。

## 真实底图模拟对照

0.5.0 在 S3 地面层的原样区和向西扩展一列的样区上，分别按 0.75、1、1.25 生成模拟画面。两个区域重叠。每组 41 帧有效、6 帧应暂停，位置误差不超过 5 像素算正确。模拟箭头、已知缩放和同源裁剪不能代替实机录像。

| 方法 | 已知起点正确帧 / 246 | 未知起点正确帧 / 246 |
| --- | ---: | ---: |
| ORB | 188 | 188 |
| 边缘 | 144 | 需要起点 |
| 混合 | 207 | 201 |

各方法在 36 帧应暂停画面中均未误报。暖色地形包围箭头时，改用双层轮廓检索后，原样区混合定位由 31/123 提升到 104/123。已知起点的两组混合测试共漏定位 39 帧，其中 31 帧在等待确认，8 帧缺少地标。

### 多区域压力测试

0.5.1 用 [9 个固定样区](../apps/roco-guide/benchmarks/regions.py)分别生成三种比例的模拟序列。每个样区单独定位，未测试跨区搜索。已知起点下，混合、ORB、边缘分别正确定位 951、903、702 帧（共 1,107 帧），未知起点下混合为 939 帧。各方法均无错定位，162 帧应暂停画面无误报。

0.5.2 在普通 ORB 未找到地标时按需增强暗部。短暂遮挡后，若全图匹配与旧位置附近的边缘匹配一致且置信度足够，可提前恢复。跳变、长中断和歧义仍需复核。混合定位已知起点为 992/1,107，未知起点为 980/1,107。B1 在 0.75 倍时由 21/41 提升到 37/41。地下暗区轨迹不代表可行走路线。

固定[0.5.1 基线](../apps/roco-guide/benchmarks/baseline-v051.json)记录输入文件指纹及逐帧判定。复测时给下方多区域命令加 `--check-baseline`。原正确帧必须保留，暂停帧不得输出，漏定位帧只允许保持或改善。素材或图像编码环境变化可能导致指纹不符，请保留原基线并另做对照。

### 全局定位

`locate-global` 在指定的同级瓦片样区内搜索，无需起点。每次 `--area` 指定图层、左上瓦片 X、Y、列数和行数。返回 `region`、世界坐标 `world` 和样区像素 `pixel`。同层重叠区域按世界坐标合并，跨层或远距离多解时返回 `ambiguous_regions`。程序内可复用 [GlobalIndex](../apps/roco-guide/src/roco_guide/minimap/global_search.py)，单次查询不继承上次位置。

0.6.0 用 12 个样区同时搜索，按 3 种已知比例模拟移动、旋转和噪声。正确 94/108（新增样区 17/27），未定位 14 帧。另有 87 帧遮挡、双箭头或未收录画面均未输出。此测试验证单帧搜索，未验证连续传送恢复或完整世界地图。

### 自动切换

`track-global` 复用全局搜索的 `--tile-root`、`--zoom` 和多个 `--area`，用 `--manifest` 读取连续帧与小地图区域。比例优先取 `--scale`，其次为 `minimap.scale`，默认 1。忽略已知起点与路线标注。逐帧 `mode` 为全局搜索、局部追踪或暂停，只有 `fix` 非空才有确认位置。

启动、失联及跳变后需两帧一致。稳定时仅搜索上一位置附近，低分或位移异常时当帧回退全局，每秒按采集时间复核。局部相似纹理仍可能造成短时误锁。0.7.0 在 12 个候选样区的三组模拟回放中正确定位 175/210，21 帧应暂停画面均未输出。0.75 倍时新增 B1 样区连续 8 帧缺少地标。

### 路线进度

`track-global` 加 `--route` 可回放原始路线，LKMapTools 另加 `--points`。每帧 `progress` 记录已访问数、总数、下一目标原始序号和到达事件。仅按顺序推进，连续两次有效定位进入半径才确认。默认 `--radius 2`，密集点最多取邻点间距的 45%。同坐标重复点需先离开再返回，可闭合路线以回到起点完成一圈。

距离和偏移均使用地图世界单位。只对当前同层线段计算偏离距离，超过 `--corridor 12` 暂停方向提示，回到范围内继续。失联、图层不符或缺失节点时不推进。直线偏移仅描述相对位置，无法判定地形通行或采集成功。

续跑时给 `track-global --route ...` 加 `--progress data/roco/run-01.sqlite3`。首次创建，后续使用同一文件和**下一段录制**。每次确认到达或离开重复点都会提交，`summary.start_visited` 表示恢复时的已访问数。重启后重新定位和确认，不保存录像帧号或半次确认。路线坐标、顺序、图层或跟随参数不匹配时拒绝续用。已完成的进度不会自动重置，新一轮请换新文件名。不传此选项则只在内存中运行。

### 实时导航会话

应用侧用 [NavigationSession](../apps/roco-guide/src/roco_guide/session.py) 串行处理同一来源、裁剪区域和标定的小地图帧。索引只构建一次，每次运行独占一个跟随器。切换采集区域或标定时新建会话。

在下方 `track-global` 命令中加入 `--simulate`，即可按原采集间隔从图片模拟输入，无需屏幕权限。可同时指定 `--progress` 与 `--navigation`。超出清单 `max_frame_age_ms` 的积压帧会暂停定位。模拟报告的 `total` 统计提交到会话后的处理时间，不含调度等待和读图。省略该开关则按录制时间离线回放，适合稳定复测。

```python
from roco_guide.capture import simulated_frames
from roco_guide.session import NavigationSession

with NavigationSession(index, follower=follower, progress_path=path) as session:
    for item in simulated_frames(recording):
        update = item.submit(session)
        print(update.mode, update.reason, update.fix, update.progress)
```

`recording` 为解析后的 `Recording`，`index` 是 `GlobalIndex`，`follower` 是 `RouteFollower`，`path` 为可选 SQLite 路径。匹配前后均检查帧龄，会话默认上限 200 毫秒。

### 路线配置与小地图标定

在安装应用的 Python 环境运行 `roco-guide studio`，或用 `studio --profile 文件.json` 打开已保存的配置。窗口需要 Tcl/Tk。

1. 选择路线 JSON 和本地瓦片目录。只有 LKMapTools 路线需要同版点位库。按地图缩放级别填写样区图层、起始瓦片 X/Y、列数和行数，点“添加”。选中已有行后可修改或移除。
2. 模拟模式选择 `minimap.json`，标定留空时使用清单参数。点“框选标定”可在第一帧上拖动正方形，按原图像素微调，核对圆心和比例后保存。独立标定可运行 `roco-guide calibrate --image 完整截图.png`。标定文件只保存原图尺寸、区域和比例，比例需自行指定。
3. 保存或另存导航配置，点“打开导航”再点“开始导航”。关闭导航返回配置。配置引用的路线、标定和瓦片需一并保留。进度文件可留空，切换路线或输入模式后请分别指定。

### 实时导航窗口

使用下方 `live` 命令打开独立窗口（需要 Python 的 Tcl/Tk 组件）。`--manifest` 按原节奏模拟输入，全程不读取屏幕。点击“开始导航”后可暂停、继续、停止或置顶。暂停冻结模拟时间，继续时重新定位。目标在另一已加载样区时可点击“查看目标”，再点“返回跟随”。连线只表示访问顺序。

Windows 实机需选“屏幕采集”并加载对应标定，命令行可把 `--manifest 文件` 换成 `--screen --calibration 标定.json`。按默认屏幕实际像素标定，窗口避开采集区域。点击开始后才请求该矩形，停止或关闭窗口释放设备。可选 `--progress 文件.sqlite3` 续用已确认进度。

持续测试使用下方 `switching.py` 生成的 1.0 倍样本。跨区模式按实际节奏运行，每轮重开进度库核验完成状态。单会话模式加速重复静止画面，每模拟分钟插入一次丢帧，检查恢复和重复计点。CSV 中 `seconds` 为实际耗时，`rss_mib` 和 Windows 的 `private_mib` 为每轮末的工作集和私有提交量。比较预热后的多轮趋势，不能据此估算瞬时峰值或真实驱动占用。

### 导航回放

给下方带 `--route` 的 `track-global` 命令加 `--navigation data/roco/navigation.html`，指定新文件名。浏览器离线打开即可播放、逐帧查看、跳转到达记录或切换样区。可与 `--progress` 同用，页面只回放本段录制，进度包含此前已访问的节点。

蓝点是确认位置，蓝线最多回溯 30 帧，失联或切换样区即断开。黄圈是下一目标，白绿线只连接同一样区内序号相邻的节点。目标在图外时可按侧栏坐标切换查看。页面内嵌底图和坐标，保存在本地即可。

## 复测

在项目根目录使用 Python 3.12 和[视觉环境](../README.md#视觉感知)。[独立应用](../apps/roco-guide/src/roco_guide/minimap/)复用通用回放和路径规划，不采集桌面或操作游戏。

```powershell
.\.venv\Scripts\python -m pip install ".[vision]" .\apps\roco-guide
$guide = '.\.venv\Scripts\roco-guide.exe'
& $guide import-route --points data/roco/points.json --route data/roco/route.json --layer G --zoom 10 --tiles 23 -11 4 4 --output data/roco/segments.json
$d = 'data/roco/bwiki-s3-26a5d14'
# 全局搜索复测生成 results.csv 和模拟截图，输出目录须未使用。
.\.venv\Scripts\python apps/roco-guide/benchmarks/global_search.py --tile-root $d --output data/roco/global-run --download
& $guide locate-global --image data/roco/global-run/west.png --region 744 24 192 192 --zoom 8 --tile-root $d --area G -2 0 2 2 --area B1 0 0 2 2
# 复用上一步缓存，生成切换回放及逐帧报告。下面的命令仅检索回放途经的五个已收录区域。
.\.venv\Scripts\python apps/roco-guide/benchmarks/switching.py --tile-root $d --output data/roco/switch-run
& $guide live --manifest data/roco/switch-run/1.0/minimap.json --route data/roco/switch-run/1.0/route.json --tile-root $d --zoom 8 --area G 6 -2 2 2 --area G -2 0 2 2 --area B1 0 0 2 2 --area B2 0 2 2 2 --area G -8 0 2 2
.\.venv\Scripts\python apps/roco-guide/benchmarks/soak.py --tile-root $d --sample data/roco/switch-run/1.0 --cycles 70 --output data/roco/soak.csv
.\.venv\Scripts\python apps/roco-guide/benchmarks/soak.py --tile-root $d --sample data/roco/switch-run/1.0 --steady-minutes 60 --output data/roco/steady.csv
& $guide track-global --manifest data/roco/switch-run/1.0/minimap.json --route data/roco/switch-run/1.0/route.json --tile-root $d --zoom 8 --area G 6 -2 2 2 --area G -2 0 2 2 --area B1 0 0 2 2 --area B2 0 2 2 2 --area G -8 0 2 2
# 多区域复测输出每组 JSON 和汇总 CSV。缓存齐全后可去掉 --download，每次使用新输出目录。
.\.venv\Scripts\python apps/roco-guide/benchmarks/regions.py --tile-root $d --output data/roco/stress-run --download
& $guide cache-tiles --tile-root $d --layer G --zoom 8 --tiles 4 -5 3 3 --download
& $guide render-map --tile-root $d --layer G --zoom 8 --tiles 4 -5 3 3 --output "$d/atlas.png"
foreach ($s in 0.75, 1, 1.25) { & $guide compare --reference "$d/atlas.png" --demo-scale $s --details }
& $guide render-map --tile-root $d --layer G --zoom 8 --tiles 5 -5 2 3 --points "$d/points.json" --route "$d/route.json" --output "$d/preview.png"
& $guide compare --demo --demo-seed 42 --demo-scale 1 --details
& $guide extract --video route.mp4 --reference map.png --region 744 24 192 192 --output data/roco/run01
& $guide compare --manifest data/roco/run01/minimap.json --details
```

- 导入单条 where-to-go 路线时省略 `--points`。仅检查分段时可同时省略 `--layer --zoom --tiles`。示例拼图从瓦片 (23, -11) 开始，共 4 列 4 行，每块 256 像素，不能直接套用到任意截图。
- `segments` 保留世界坐标，仅同层且在拼图内的节点有 `pixel`。`invalid_points` 和 `duplicate_ids` 记录坏点位和冲突，引用时产生断点。`breaks` 按目标序号记录断点，闭环跨层指向 0。仅 `can_close` 为真时连接首尾。
- `render-map` 支持 `图层/缩放/X/Y.png` 和 BWIKI 的 `tiles-图层/缩放/tile-X_Y.png`，同一区域仅保留一种布局。每次最多 256 块 8 位 PNG，缺图或尺寸错误会终止。省略路线与点位可导出干净底图。输出须为新文件。
- `cache-tiles` 默认离线检查 BWIKI S3 缓存，指定 `--download` 才补缺。中断后可重跑。检查 `ready`、`missing`、`invalid`，损坏文件须先移出缓存。原样区用 `--tiles 5 -5 2 3`。定位用纯净底图，短边至少 384 像素，`--export` 可保留模拟序列。
- 叠加路线另需同版[点位][points]和[全紫眠枭之星S3][routes]，分别保存为 `points.json` 和 `route.json`。首段 0–5 共 6 点与 [BWIKI S3 点位](https://wiki.biligame.com/rocom/Data:MapS3/point.json)一致。
- 预览按原始序号从 0 标注，绿色为段首、红色为段尾，黄线只连相邻可见节点。密集区域可放大缩放级别并调整瓦片范围。实测时用未标记底图核对地标。
- `--region` 依次为录像中小地图外接正方形的左上角和宽高，示例值须按录像改。抽帧默认间隔 200 ms，框外填黑，参考底图原样保留。`--scale` 表示每个小地图像素对应的底图像素数，`--seed X Y` 是可选的底图起点。
- 在[回放清单](modules/replay.md)的每帧添加 `"position": [x, y]` 标注底图像素，显式 `null` 表示应暂停，省略则不评分。导入的录像默认只评估定位。要评估路线，另提供覆盖底图的可通行栅格、`minimap.goal` 和逐帧 `expected`。
- `summary.localization` 统计像素误差、覆盖率和丢失恢复。恢复时间从重新可定位的第一帧算起，未恢复单列。`summary.wrong_hint_rate` 只评价已标注帧的栅格提示。`rotation_deg` 是底图对齐角度，不代表角色朝向。

[fetch]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/wiki/fetcher.go#L84-L143
[path]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/mapdata/path.go#L6-L25
[points]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/assest/points.json
[routes]: https://github.com/HCskia/LKMapTools/tree/26a5d14a45ace8535aebedb135cfb508708bcc2f/assest/custom/routes
[offset]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/main_orb.py#L1734-L1788
[pool]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/main_orb.py#L1542-L1589
[edge]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/locator/edge_matcher.go#L190-L235
[vote]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/main_orb.py#L2016-L2049
[verify]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/ui/app.go#L1402-L1444
[license]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/LICENSE#L1-L21
[notice]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/README.md#L74-L75
[coord]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/mapdata/coord.go#L17-L38
