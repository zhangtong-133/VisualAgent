# Replay · 离线回放

[运行演示](../../README.md#离线回放) · [源码](../../src/visual_agent/application/replay/) · [生成样本的例子](../../src/visual_agent/application/replay/demo.py)

`plan replay --manifest replay.json` 依次解码本地图片，用同一帧匹配两个标记，按[栅格定位](localization.md)生成[单步建议](navigation.md)。默认模板匹配，有多个独立候选达到阈值时暂停提示。可用 `--method orb` 和 `--threshold` 比较[匹配方法](perception.md)。ORB 需要足够纹理，不能推断地图标定。

应用自带识别逻辑时，用 `load_recording(path, templates=False)` 读取省略两个模板字段的清单。若有应用专属字段，用 `read_manifest(path)` 读取并分离，剩余字段交给 `parse_recording(data, path.parent, templates=False)` 校验。

[replay_frames(recording, advise)](../../src/visual_agent/application/replay/runner.py) 将有效帧和以纳秒为单位的计时表传给应用，应用返回 [Hint](../../src/visual_agent/application/replay/report.py)。无效帧跳过识别，可传入无参数的 `on_invalid` 回调清空跟踪状态。

## 样本清单

文件使用 UTF-8，资源路径相对清单目录。下例对应一张 5×3 的固定地图。原图尺寸为宽、高，选填的 `region` 为地图区域的左上角 x、y、宽、高，单位均为像素。

```json
{
  "map": "grid.txt", "start_template": "self.png", "goal_template": "goal.png",
  "calibration_id": "map-a", "source_size": [1280, 720], "region": [0, 0, 500, 300],
  "max_frame_age_ms": 200,
  "frames": [
    {"image": "01.png", "calibration_id": "map-a", "captured_ms": 0, "evaluated_ms": 20,
     "expected": {"start": [0, 0], "goal": [4, 0]}},
    {"image": "02.png", "calibration_id": "map-b", "captured_ms": 100, "evaluated_ms": 120,
     "expected": null}
  ]
}
```

- `calibration_id` 由样本提供方标明。切图、缩放或地图位置变化时应更换版本。程序无法自动发现未标记的同尺寸切图。
- 时间从录制起点算起。采集时间须严格递增，评估时间不得回退。两者之差须在 0 到 `max_frame_age_ms` 之间，含边界。回放使用记录时间，示例中的 200 毫秒仅用于演示。
- `expected` 只用于评分。填入人工标注的起终点，填 `null` 表示此帧应暂停提示，省略表示不评分。无提示时查看 `reason`。图片缺失或损坏时记录 `image_unavailable`，后续帧仍可独立处理。

## 如何读报告

给出下一格或确认到达都算提示。起终点须与标注一致，下一格须能让最短路减少一步。正确到达也计入 `correct`。不可达或应暂停时发出提示计入 `wrong`。

- `coverage` 为正确提示数除以应提示帧数。`wrong_hint_rate` 为错误提示数除以已标注帧发出的提示数。分母为零时返回 `null`。
- `position_error_cells` 分别统计起终点的平均曼哈顿距离和可比较样本数。未定位的位置不参与平均。
- `latency_ms` 按实际执行的阶段统计样本数、P50 和 P95，采用最近秩。`total` 包含全部帧，`hint` 只统计给出提示的帧。计时覆盖读图到生成建议，排除模板加载、评分和输出。

运行 `.\.venv\Scripts\python examples\compare_replay.py` 可对比[同一批 50 帧合成截图](../../examples/compare_replay.py)的全图与裁剪结果。样本刻意在地图外放置相似标记，仅用于验证方法。
