# 洛克王国世界路线助手

本工具提供定位和路线提示，不操作游戏。路线连线仅表示访问顺序。准备[地图瓦片、路线及模拟帧](../../docs/roco-p0.md)后即可离线验证。

## Windows 启动

双击 `RocoGuide.exe` 打开配置窗口，无需安装 Python。也可以把导航配置 JSON 拖到 EXE 图标上，或运行 `RocoGuide.exe --profile 文件.json`。地图、路线和回放素材单独存放，移动时保留它们相对于配置文件的路径。

## 配置和标定

源码开发时在带 Tcl/Tk 的 Python 环境运行 `roco-guide studio`，或用 `roco-guide studio --profile 文件.json` 打开已有配置。

1. 选择路线 JSON 和本地瓦片目录。只有 LKMapTools 路线需要同版点位库。按地图缩放级别填写样区图层、起始瓦片 X/Y、列数和行数，点“添加”。选中已有行后可修改或移除。
2. 模拟模式选择 `minimap.json`，标定留空时使用清单参数。点“框选标定”可在第一帧上拖动正方形，按原图像素微调，核对圆心和比例后保存。独立标定可运行 `roco-guide calibrate --image 完整截图.png`。标定文件只保存原图尺寸、区域和比例，比例需自行指定。
3. 保存或另存导航配置，点“打开导航”再点“开始导航”。关闭导航返回配置。配置引用的路线、标定和瓦片需一并保留。进度文件可留空，切换路线或输入模式后请分别指定。

屏幕采集需使用默认屏幕原始分辨率的完整截图做标定。让导航窗口避开小地图，点击开始后才采集。实机定位精度仍待[录制验证](../../docs/roco-capture.md)。

## 地图资源

先选瓦片目录并添加样区，再点“地图资源”。窗口自动离线检查 BWIKI S3 的 G、B1、B2 图层，合并重叠瓦片，样区合计上限 256 块。无需先配置路线或回放。自定义目录布局仍可直接用于导航，请与 BWIKI 缓存分开。

点“下载缺块”并确认后才联网。取消时等待当前请求结束，已保存的文件会保留。中断后点“重新检查”再补缺。异常文件不会被覆盖，核对后将其移出缓存再检查。

## 构建与验收

在 Windows x64 上使用带 Tcl/Tk 的 Python 3.12，激活虚拟环境后从仓库根目录执行以下命令。输出为 `dist/RocoGuide.exe`。

```powershell
python -m pip install ".[vision]" ./apps/roco-guide pyinstaller==6.22.3
python apps/roco-guide/windows/build.py
```

选用五分钟内能走完的模拟配置验收。下面的命令不采集屏幕，也不读写导航进度。退出码 0 表示完成，1 表示加载失败、运行失败或回放超时，2 表示参数或模式不符，3 表示回放结束但路线未完成。

```powershell
(Start-Process .\dist\RocoGuide.exe -ArgumentList '--check-profile "D:\回放\配置.json"' -Wait -PassThru -WindowStyle Hidden).ExitCode
```
