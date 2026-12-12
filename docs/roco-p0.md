# 洛克王国世界 · 小地图定位与路线跟随评估（P0）

**先选一条已走通、全程位于同一图层的短路线验证定位。** 起点未知时用 ORB 地标匹配找候选区域，位置可信后尝试在附近对齐道路和水岸的边缘。两种方法能否互补，留给同一批离线画面验证。首版只给路线提示。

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

## 下一步如何验证

在独立应用内复用[离线回放](../src/visual_agent/application/replay/runner.py)，保持通用 Runtime 不变。回放会跳过无效帧，跟踪器需用采集时间判断是否中断。准备同一条路线的参考图、时间戳、图层、位置和朝向标注，涵盖起步、原地转向、移动、相似路口、遮挡和传送。标注只用于评分，已知起点和未知起点分开比较。纯局部搜索无起点时记录为无法初始化。

用相同样本比较 ORB、局部边缘匹配和两者组合。记录定位误差、有效提示覆盖率、错误引导率、丢失后恢复时间和端到端 P95 延迟。歧义、遮挡或切图未确认时必须停提示，不能靠沿用旧坐标提高覆盖率。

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
