# 洛克王国世界 · 小地图定位与路线跟随评估（P0）

**首轮实机验证优先采用混合定位。** 起点未知时用 ORB 找候选区域，连续移动时在附近匹配轮廓，丢失后再用 ORB 搜索。仅在离线回放中给出栅格提示。下一步按[实机录制清单](roco-capture.md)采集一条已走通的短路线。

本次核对 [where-to-go @ 700711e][go] 和 [LKMapTools @ 26a5d14][py] 的源码，并用 VisualAgent 的合成样本检查接口边界。未运行第三方程序或实测游戏。

## 两个项目各能解决什么

| 问题 | 上游实现 | 本项目的取舍 |
| --- | --- | --- |
| 如何标定比例 | where-to-go 在[已知位置试算比例][cal]，用[当前图层的地图瓦片][mosaic]拼出附近底图，排除缺失像素。[世界坐标转瓦片像素][coord]还需知道底图缩放级别 | 首轮固定图层和界面缩放，记录每个小地图像素对应的参考图像素数。切层或缩放变化后重新标定 |
| 起点未知时如何定位 | LKMapTools [分块提取多尺度 ORB 特征][pool]，把坐标还原到原图，用 [RANSAC 拟合平移、旋转和等比缩放][fit]，再投影小地图中心 | 复用本地配准。先验证箭头是否居中，再按全图坐标合并重叠区域的结果。相距很远的候选同样可信时暂停提示 |
| 连续移动时如何跟踪 | where-to-go 的[实时定位][live]会先[遮掉圆外、箭头和干扰图标][mask]，用 [Sobel 提取轮廓][edge]，在附近[平移比对边缘误差][ssd]，另行[估计箭头朝向][heading] | 先用原地转向样本确认底图是否跟着旋转。若底图也转，需先对齐角度。朝向未知时不给左右转提示 |
| 丢失后怎么恢复 | LKMapTools [扩大搜索区域][search]并在全局搜索时[跨帧表决][vote]。where-to-go [围绕多个已知点粗搜][coarse]后[用新截图复核][verify] | 失配立即停提示，旧位置只用于缩小搜索范围。跳变、切图或长时间中断后，等新帧确认再恢复 |
| 路线能否绕障 | where-to-go [路线编辑器][order]按[直线距离][euclid]优化访问顺序，锁定路线后只在[当前段和下一段][segment]投影。另有[近邻图 A*][graph]，按距离连边。LKMapTools [依次选最近点][nearest] | 相邻的两个点可能隔着山壁。只跟随已验证路段，偏离过远时冻结进度。跨层需单独标注出入口和通行方向 |

## 本地复现的三个边界

用 [landmarks](../tests/test_registration.py) 的种子 42、43、44 各生成一块 180 × 180 的纹理，放在 1000 × 1000 浅灰底图中心。前两项在 Python 3.12、OpenCV 4.14 下复现，箭头测试另用应用原型的合成画面。

- **整图会拒绝正确匹配。** [MapReference](../src/visual_agent/capabilities/localization/registration.py) 要求两边匹配地标围出的面积各占至少 4%。同尺度下这块纹理最多占整图 3.24%。三次均有超过 300 个符合变换的地标（内点），仍返回 `insufficient_coverage`。用中心 360 × 360 的参考图裁剪区重试，三次都投影回原图 (500, 500) 附近，误差小于 1 像素。保留通用阈值。
- **局部成功仍可能认错位置。** 把同一纹理放在 (250, 500) 和 (750, 500)，各截取 360 × 360 的参考区，三组都在两处通过配准，内点数也成对相同。冷启动遇到这种情况应等待新地标或人工指定起点。
- **裁剪时要保留原图尺寸。** 工作区原型 `roco_guide.marker.player_candidates` 按原图高度估算箭头面积。在 960 × 540 合成画面中每隔 30° 旋转一次箭头，用 [Frame.crop](../src/visual_agent/capabilities/perception/frame.py) 截取 180 × 180 区域，12 次均识别。相同像素单独建帧时为 0 次。采样应保留原始分辨率和裁剪框。

## 移植时要避开的风险

- **边缘分数不代表位置唯一。** 按[上游公式][score]推算，所有候选误差都为零时，分母下限会使得分达到 1。先检查有效边缘，比较不同位置的次优解。上游在[速度校验][speed]之前已[更新跟踪起点][live]，误匹配即使被拒绝也可能影响下一帧。本项目应在所有检查通过后再更新。
- **全局搜索可能遗漏区域。** [等步长抽样][search]在 7.5 万个特征中限取 5 万时，步长为 1，末尾 2.5 万个完全不会参与。应按区域和尺度分配名额。[缓存][cache]应校验底图指纹、图层、缩放和提取参数，变更后重建。
- **地图数据单独管理。** where-to-go 有 [MIT 许可全文][license]，复制或实质性移植代码时保留版权和许可声明。LKMapTools 的 [README 标注 MIT][notice]，该版本未附独立许可文件。直接复用本地配准与回放接口，按需在应用内实现小地图处理。未引入上游代码、地图、点位或特征缓存。地图素材另行确认使用范围。

## 合成对照结果

[样本生成器](../apps/roco-guide/src/roco_guide/minimap/demo.py)用地形种子 42、13、86 和比例 0.75、1、1.25 交叉生成 9 组，每组 47 帧。各方法使用相同的 369 帧有效位置和 54 帧应暂停画面。定位误差不超过 5 个底图像素算正确。已知起点来自独立配置，标注仅供评分。

| 方法 | 已知起点正确定位 | 未知起点正确定位 | 已知起点丢失后恢复 | 已知起点耗时 |
| --- | ---: | ---: | ---: | ---: |
| ORB 全图分块 | 257 / 369 | 257 / 369 | 43 / 46 | 14.3 ms |
| 边缘局部搜索 | 198 / 369 | 需要起点 | 15 / 42 | 5.1 ms |
| 混合 | 317 / 369 | 312 / 369 | 43 / 45 | 13.0 ms |

混合方案在水岸路段比 ORB 多定位 53 帧。跳变、遮挡或中断后要用新帧确认，等待也计为漏定位。恢复次数按各方法首次锁定后的丢失事件统计。三种方法均未在这批样本中误引导，实际游戏效果待验证。耗时取本机 9 组读图到决策的 P95 中位数，不含底图初始化和评分。

## 复测

在项目根目录使用 Python 3.12 和[视觉环境](../README.md#视觉感知)。[独立应用](../apps/roco-guide/src/roco_guide/minimap/)复用通用回放和路径规划，不采集桌面或操作游戏。

```powershell
.\.venv\Scripts\python -m pip install ".[vision]" .\apps\roco-guide
$guide = '.\.venv\Scripts\roco-guide.exe'
& $guide compare --demo --demo-seed 42 --demo-scale 1 --details
& $guide extract --video route.mp4 --reference map.png --region 744 24 192 192 --output data/roco/run01
& $guide compare --manifest data/roco/run01/minimap.json --details
```

- `--region` 依次为录像中小地图外接正方形的左上角和宽高，示例值须按录像改。抽帧默认间隔 200 ms，框外填黑，参考底图原样保留。`--scale` 表示每个小地图像素对应的底图像素数，`--seed X Y` 是可选的底图起点。
- 在[回放清单](modules/replay.md)的每帧添加 `"position": [x, y]` 标注底图像素，显式 `null` 表示应暂停，省略则不评分。导入的录像默认只评估定位。要评估路线，另提供覆盖底图的可通行栅格、`minimap.goal` 和逐帧 `expected`。
- `summary.localization` 统计像素误差、覆盖率和丢失恢复。恢复时间从重新可定位的第一帧算起，未恢复单列。`summary.wrong_hint_rate` 只评价已标注帧的栅格提示。`rotation_deg` 是底图对齐角度，不代表角色朝向。

[go]: https://github.com/Pycnocline/where-to-go/tree/700711e95d94f184f7e2b4e43ff52599a35b3953
[py]: https://github.com/HCskia/LKMapTools/tree/26a5d14a45ace8535aebedb135cfb508708bcc2f
[cal]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/ui/app.go#L1118-L1156
[mosaic]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/locator/mosaic.go#L33-L69
[pool]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/main_orb.py#L1542-L1589
[fit]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/main_orb.py#L1965-L2001
[live]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/ui/app.go#L909-L949
[edge]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/locator/edge_matcher.go#L190-L235
[heading]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/locator/heading.go#L95-L170
[search]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/main_orb.py#L1905-L1938
[vote]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/main_orb.py#L2016-L2049
[coarse]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/ui/app.go#L1361-L1371
[verify]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/ui/app.go#L1402-L1444
[order]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/ui/pathedit.go#L582-L614
[segment]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/ui/navigation.go#L48-L75
[nearest]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/main_orb.py#L1668-L1690
[score]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/locator/edge_matcher.go#L429-L458
[cache]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/main_orb.py#L2276-L2328
[license]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/LICENSE#L1-L21
[notice]: https://github.com/HCskia/LKMapTools/blob/26a5d14a45ace8535aebedb135cfb508708bcc2f/README.md#L74-L75
[coord]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/mapdata/coord.go#L17-L38
[graph]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/pathfind/astar.go#L38-L94
[speed]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/ui/app.go#L1695-L1723
[mask]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/locator/mask.go#L25-L88
[ssd]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/locator/edge_matcher.go#L388-L421
[euclid]: https://github.com/Pycnocline/where-to-go/blob/700711e95d94f184f7e2b4e43ff52599a35b3953/internal/pathfind/tsp.go#L267-L271
