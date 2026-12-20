"""路线和输入源配置窗口。导航窗口关闭后回到当前方案。"""

import sqlite3
import sys
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox

from .calibration import Calibration
from .calibration_window import CalibrationWindow
from .inputs import load_tracking_input
from .preview_window import PreviewWindow
from .profile import PATHS, Profile
from .resources import MAX_TILES
from .resource_window import ResourceWindow
from .route_library import RouteLibrary
from .route_window import RouteWindow
from .routes import load_route
from .tiles import TileRegion
from .widgets import GOLD, INK, LINE, MINT, MUTED, PANEL, WHITE, button, label
from .window import NavigationWindow

TITLES = dict(route="路线文件", points="点位库", tiles="瓦片目录", manifest="模拟清单",
              calibration="标定文件", progress="进度文件")


def entry(parent, variable, width=8):
    return tk.Entry(parent, textvariable=variable, width=width, relief="flat", insertbackground=WHITE,
                    bg=LINE, fg=WHITE, font=("Microsoft YaHei UI", -14))


def small_button(parent, text, command):
    control = button(parent, text, command)
    control.configure(width=7, pady=3, font=("Microsoft YaHei UI", -13))
    return control


class Studio:
    def __init__(self, root: tk.Tk, profile: Path | None = None):
        self.root = root
        self.path = None
        self.busy = False
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="map-loader")
        root.title("Roco Guide · 路线与配置")
        root.configure(bg=INK)
        root.geometry("1070x670")
        root.minsize(980, 630)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.paths = {k: tk.StringVar(root) for k in PATHS}
        self.mode = tk.StringVar(root, "simulation")
        self.radius = tk.StringVar(root, "2")
        self.corridor = tk.StringVar(root, "12")
        self.zoom = tk.StringVar(root, "8")
        self.areas = []

        top = tk.Frame(root, bg=INK)
        top.pack(fill="x", padx=18, pady=16)
        for title, action in [("另存为", self.save_as), ("保存", self.save), ("打开配置", self.open),
                              ("新建", self.new)]:
            small_button(top, title, action).pack(side="right", padx=4)
        self.title = label(top, "ROCO  /  GUIDE     新建导航配置", 18, MINT, True)
        self.title.pack(fill="x", side="left", expand=True)
        footer = tk.Frame(root, bg=INK)
        footer.pack(side="bottom", fill="x", padx=18, pady=16)
        self.launch = button(footer, "打开导航", self.start, True)
        self.launch.pack(side="right")
        self.notice = label(footer, "选择路线和输入源，添加地图样区后打开导航。", 14, MUTED)
        self.notice.configure(wraplength=790, justify="left")
        self.notice.pack(side="left")
        body = tk.Frame(root, bg=INK)
        body.pack(fill="both", expand=True, padx=18)
        left = tk.Frame(body, bg=PANEL, padx=18, pady=14)
        right = tk.Frame(body, bg=PANEL, padx=18, pady=14)
        right.pack(side="right", fill="y")
        left.pack(side="left", fill="both", expand=True, padx=(0, 12))
        route_bar = tk.Frame(left, bg=PANEL)
        route_bar.pack(fill="x")
        label(route_bar, "路线与地图", 17, WHITE, True).pack(side="left")
        small_button(route_bar, "路线库", self.manage_routes).pack(side="right")
        for key in ("route", "points", "tiles"):
            self.path_row(left, key)
        label(left, "点位库仅供 LKMapTools 路线使用。", 13, MUTED).pack(fill="x", pady=6)
        modes = tk.Frame(left, bg=PANEL)
        modes.pack(fill="x", pady=(10, 0))
        label(modes, "输入源", 17, WHITE, True).pack(side="left", padx=(0, 12))
        for text, value in [("模拟输入", "simulation"), ("屏幕采集", "screen")]:
            tk.Radiobutton(modes, text=text, variable=self.mode, value=value, fg=WHITE, bg=PANEL,
                           selectcolor=INK, activebackground=LINE, activeforeground=WHITE,
                           command=self.change_mode, font=("Microsoft YaHei UI", -14)).pack(side="left")
        self.path_row(left, "manifest")
        self.path_row(left, "calibration")
        small_button(left, "框选标定", self.calibrate).pack(anchor="e", pady=6)
        self.path_row(left, "progress")
        label(left, "进度留空时每次从头开始。切换路线或输入模式后请分开保存。",
              13, MUTED).pack(fill="x", pady=10)

        heading = tk.Frame(right, bg=PANEL)
        heading.pack(fill="x")
        label(heading, "地图样区", 17, WHITE, True).pack(side="left")
        small_button(heading, "地图资源", self.manage_resources).pack(side="right")
        small_button(heading, "地图预览", self.preview).pack(side="right", padx=6)
        self.numbers(right, [("缩放级别", self.zoom), ("到达半径", self.radius), ("偏航阈值", self.corridor)])
        self.values = [tk.StringVar(root, v) for v in ("G", "0", "0", "2", "2")]
        self.area_baseline = self.area_fields()
        self.numbers(right, list(zip(("图层", "起始 X", "起始 Y", "列数", "行数"), self.values)))
        tools = tk.Frame(right, bg=PANEL)
        tools.pack(fill="x", pady=8)
        for text, action in [("添加", self.add_area), ("修改", self.edit_area), ("移除", self.remove_area)]:
            small_button(tools, text, action).pack(side="left", padx=(0, 8))
        self.listing = tk.Listbox(right, bg=INK, fg=WHITE, selectbackground=LINE, highlightthickness=0,
                                  relief="flat", exportselection=False, font=("Consolas", -16), width=37, height=8)
        self.listing.pack(fill="both", expand=True)
        self.listing.bind("<<ListboxSelect>>", self.select_area)
        label(right, "按瓦片坐标填写，支持负数。选中一行可修改或移除。", 13, MUTED).pack(pady=(12, 0))
        self.saved_fields = self.fields()
        if profile:
            self.load(profile)

    def numbers(self, parent, items):
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=9)
        for i, (text, variable) in enumerate(items):
            row.columnconfigure(i, weight=1, uniform="number")
            label(row, text, 13, MUTED).grid(row=0, column=i, sticky="w")
            entry(row, variable, 6).grid(row=1, column=i, sticky="ew", padx=(0, 5), ipady=3)

    def path_row(self, parent, key):
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=(10, 0))
        label(row, TITLES[key]).pack(side="left", padx=(0, 10))
        small_button(row, "选择", lambda: self.browse(key)).pack(side="right", padx=(8, 0))
        field = entry(row, self.paths[key])
        field.pack(fill="x", expand=True, ipady=4)
        if key in ("route", "points"):
            # 仅处理用户键入、剪切和粘贴，加载配置时 StringVar 的同步不能清除进度。
            field.configure(validate="key", validatecommand=(field.register(self.path_edit), "%V"))

    def path_edit(self, reason):
        if reason == "key":
            self.paths["progress"].set("")
        return True

    def browse(self, key):
        if key == "tiles":
            path = filedialog.askdirectory(parent=self.root)
        elif key == "progress":
            path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".sqlite3",
                                               title="选择已有进度或指定新文件", confirmoverwrite=False)
        else:
            path = filedialog.askopenfilename(parent=self.root, filetypes=[("JSON", "*.json")])
        if path:
            if key in ("route", "points") and path != self.paths[key].get():
                self.paths["progress"].set("")
                if key == "route":
                    self.paths["points"].set("")
            self.paths[key].set(path)
            if key in ("route", "points"):
                self.describe()

    def manage_routes(self):
        if self.busy:
            return
        try:
            dialog = RouteWindow(self.root, self.pool, RouteLibrary())
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror("无法打开路线库", str(exc), parent=self.root)
            return
        self.root.wait_window(dialog)
        if dialog.result:
            self.use_route(dialog.result)

    def use_route(self, item):
        # 路线和点位库共同决定节点位置，任一变化都不能沿用旧进度。
        try:
            previous = self.input_path("route"), self.input_path("points")
        except (ValueError, OSError, RuntimeError):
            previous = None
        if previous != (item.path, item.points):
            self.paths["progress"].set("")
        self.paths["route"].set(str(item.path))
        self.paths["points"].set(str(item.points or ""))
        self.notice.configure(text=f"{item.name}   ·   已解析 {item.resolved} / {item.nodes} 个节点"
                                   f"   ·   {item.segments} 段", fg=MINT if item.resolved == item.nodes else GOLD)

    def describe(self):
        try:
            route = load_route(self.input_path("route") or Path(), self.input_path("points"))
            count = route.summary
            self.notice.configure(text=f"{route.name}   ·   已解析 {count['resolved']} / {count['nodes']} 个节点"
                                       f"   ·   {count['segments']} 段", fg=MINT)
        except (ValueError, OSError) as exc:
            self.notice.configure(text=str(exc), fg=GOLD)

    def change_mode(self):
        self.paths["progress"].set("")
        screen = self.mode.get() == "screen"
        self.notice.configure(text="屏幕模式仅在导航窗口点击开始后取图。" if screen else "模拟输入只读取本地图片。",
                              fg=GOLD if screen else MINT)

    def calibrate(self):
        image = None
        if self.mode.get() == "simulation" and self.paths["manifest"].get():
            try:
                recording, _ = load_tracking_input(self.input_path("manifest"), None)
                image = recording.frames[0][0].image
            except (ValueError, OSError) as exc:
                self.notice.configure(text=str(exc), fg=GOLD)
                return
        dialog = tk.Toplevel(self.root)
        try:
            editor = CalibrationWindow(dialog, image)
        except (ValueError, OSError) as exc:
            dialog.destroy()
            self.notice.configure(text=str(exc), fg=GOLD)
            return
        saved = self.paths["calibration"].get()
        if image and saved:
            try:
                editor.apply(Calibration.load(self.input_path("calibration")))
            except (OSError, ValueError) as exc:
                messagebox.showwarning("请重新标定", str(exc), parent=dialog)
        dialog.grab_set()
        self.root.wait_window(dialog)
        if editor.saved:
            self.paths["calibration"].set(str(editor.saved))

    def show_areas(self):
        self.area_baseline = self.area_fields()
        self.listing.delete(0, "end")
        for layer, x, y, cols, rows in self.areas:
            self.listing.insert("end", f" {layer:<7} ({x:>4}, {y:>4})      {cols} × {rows}")

    def area_fields(self):
        return tuple(value.get().strip() for value in self.values)

    def reset_area(self):
        for field, value in zip(self.values, ("G", "0", "0", "2", "2")):
            field.set(value)
        self.show_areas()

    def fields(self):
        return (self.mode.get(), self.radius.get(), self.corridor.get(), self.zoom.get(),
                tuple(v.get() for v in self.paths.values()), tuple(self.areas),
                self.area_fields() != self.area_baseline)

    def discard_changes(self):
        return self.fields() == self.saved_fields or messagebox.askyesno(
            "尚未保存", "放弃本次导航配置的修改吗？", parent=self.root)

    def new(self):
        if not self.discard_changes():
            return
        self.path = None
        self.mode.set("simulation")
        self.zoom.set("8")
        self.radius.set("2")
        self.corridor.set("12")
        for field in self.paths.values():
            field.set("")
        self.areas.clear()
        self.reset_area()
        self.saved_fields = self.fields()
        self.title.configure(text="ROCO  /  GUIDE     新建导航配置")
        self.notice.configure(text="选择路线和输入源，添加地图样区后打开导航。", fg=MUTED)

    def select_area(self, event):
        if self.listing.curselection():
            if self.area_fields() != self.area_baseline and not messagebox.askyesno(
                    "样区尚未应用", "放弃当前样区输入并切换到选中行吗？", parent=self.root):
                self.listing.selection_clear(0, "end")
                return
            for field, value in zip(self.values, self.areas[self.listing.curselection()[0]]):
                field.set(str(value))
            self.area_baseline = self.area_fields()

    def add_area(self, index=None):
        try:
            layer, *coords = [field.get().strip() for field in self.values]
            item = (layer, *map(int, coords))
            TileRegion(layer, int(self.zoom.get()), *item[1:])
            if item in self.areas and self.areas.index(item) != index:
                raise ValueError("该样区已经存在")
            if index is None:
                self.areas.append(item)
            else:
                self.areas[index] = item
            self.show_areas()
        except ValueError as exc:
            self.notice.configure(text=str(exc), fg=GOLD)

    def edit_area(self):
        if self.listing.curselection():
            self.add_area(self.listing.curselection()[0])
        else:
            self.notice.configure(text="请先选中要修改的样区。", fg=GOLD)

    def remove_area(self):
        if self.listing.curselection():
            if self.area_fields() != self.area_baseline:
                self.notice.configure(text="请先应用或撤销样区修改。", fg=GOLD)
                return
            self.areas.pop(self.listing.curselection()[0])
            self.show_areas()

    def input_path(self, key):
        value = self.paths[key].get().strip()
        base = self.path.parent if self.path else Path.cwd()
        return (base / value).resolve() if value else None

    def regions(self):
        if self.area_fields() != self.area_baseline:
            raise ValueError("样区输入尚未应用，请先点击“添加”或“修改”。")
        return tuple(TileRegion(layer, int(self.zoom.get()), *coords) for layer, *coords in self.areas)

    def tile_directory(self):
        if not self.paths["tiles"].get().strip():
            self.browse("tiles")
        return self.input_path("tiles")

    def preview(self):
        if self.busy:
            return
        try:
            areas = self.regions()
            selected = self.listing.curselection()
            area = areas[selected[0] if selected else 0] if areas else TileRegion("G", int(self.zoom.get()), 0, 0, 1, 1)
            if area.layer not in {"G", "B1", "B2"}:
                raise ValueError("地图预览仅支持 BWIKI S3 的 G、B1、B2 图层。")
            directory = self.tile_directory()
            if not directory:
                return
            route = self.input_path("route")
            window = PreviewWindow(self.root, self.pool, directory, area, route,
                                   self.input_path("points") if route else None, center_route=not areas)
            self.root.wait_window(window)
            region = window.result
            if not region:
                return
            if region in areas:
                raise ValueError("该样区已经存在。")
            if sum(r.columns * r.rows for r in (*areas, region)) > MAX_TILES:
                raise ValueError(f"添加后将超过 {MAX_TILES} 块瓦片，请缩小选区。")
            self.areas.append((region.layer, region.left, region.top, region.columns, region.rows))
            self.show_areas()
            self.notice.configure(text="已添加框选样区，请保存导航配置。", fg=MINT)
        except (OSError, ValueError) as exc:
            self.notice.configure(text=str(exc), fg=GOLD)

    def manage_resources(self):
        if self.busy:
            return
        try:
            areas = self.regions()
            if not areas:
                raise ValueError("请先添加地图样区。")
            root = self.tile_directory()
            if not root:
                return
        except (ValueError, OSError) as exc:
            self.notice.configure(text=str(exc), fg=GOLD)
            return
        dialog = ResourceWindow(self.root, self.pool, root, areas)
        self.root.wait_window(dialog)

    def profile(self):
        areas = self.regions()
        paths = {key: self.input_path(key) for key in PATHS}
        return Profile(**paths, mode=self.mode.get(), areas=areas, radius=float(self.radius.get()),
                       corridor=float(self.corridor.get()))

    def load(self, path):
        path = path.resolve()
        content = path.read_bytes()
        data = Profile.load(path)
        self.mode.set(data.mode)
        for key, field in self.paths.items():
            field.set(str(getattr(data, key) or ""))
        self.zoom.set(str(data.areas[0].zoom))
        self.radius.set(str(data.radius))
        self.corridor.set(str(data.corridor))
        self.areas = [(r.layer, r.left, r.top, r.columns, r.rows) for r in data.areas]
        self.reset_area()
        self.path = path
        self.saved_content = content
        self.saved_fields = self.fields()
        self.title.configure(text=f"ROCO  /  GUIDE     {path.name}")
        self.describe()

    def open(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("导航配置", "*.json")])
        if path and self.discard_changes():
            try:
                self.load(Path(path))
            except (ValueError, OSError) as exc:
                self.notice.configure(text=str(exc), fg=GOLD)

    def save_as(self):
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".json",
                                           filetypes=[("导航配置", "*.json")])
        if path:
            self.save(Path(path))

    def save(self, path=None):
        path = path or self.path
        if not path:
            return self.save_as()
        try:
            path = path.resolve()
            if self.path == path and (not path.exists() or path.read_bytes() != self.saved_content):
                raise ValueError("原配置已被外部修改或删除，请重新打开或另存。")
            profile = self.profile()
            profile.save(path)
            # 另存到其他目录时继续指向原来的资源。
            for key in PATHS:
                self.paths[key].set(str(getattr(profile, key) or ""))
            self.path = path
            self.saved_content = path.read_bytes()
            self.saved_fields = self.fields()
            self.title.configure(text=f"ROCO  /  GUIDE     {path.name}")
            self.notice.configure(text=f"已保存 {path.name}", fg=MINT)
        except (ValueError, OSError) as exc:
            self.notice.configure(text=str(exc), fg=GOLD)

    def start(self):
        if self.busy:
            return
        try:
            profile = self.profile()
        except (OSError, ValueError) as exc:
            self.notice.configure(text=str(exc), fg=GOLD)
            return
        self.busy = True
        self.launch.configure(state="disabled")
        self.notice.configure(text="正在读取路线与地图索引…", fg=MINT)
        self.root.after(60, self.check, self.pool.submit(profile.prepare), self.fields())

    def check(self, task, requested):
        if not task.done():
            self.root.after(60, self.check, task, requested)
            return
        self.busy = False
        self.launch.configure(state="normal")
        # 加载索引期间允许编辑；配置已变时绝不能继续打开旧输入源。
        if requested != self.fields():
            self.notice.configure(text="配置已改变，请重新打开导航。", fg=GOLD)
            return
        try:
            prepared = task.result()
        except Exception as exc:
            self.notice.configure(text=str(exc), fg=GOLD)
            return
        self.root.withdraw()
        child = tk.Toplevel(self.root)
        try:
            NavigationWindow(child, *prepared)
            self.root.wait_window(child)
        finally:
            if child.winfo_exists():
                child.destroy()
            self.root.deiconify()
        self.describe()

    def close(self):
        if not self.discard_changes():
            return
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()


def run_studio(path=None):
    root = tk.Tk()
    if sys.stderr is None:
        # 无控制台时 Tk 默认会丢失事件回调异常。
        def report_error(kind, error, traceback):
            messagebox.showerror("操作失败", str(error) or kind.__name__, parent=root)

        root.report_callback_exception = report_error
    try:
        Studio(root, path)
    except Exception:
        root.destroy()
        raise
    root.mainloop()
    return {"state": "closed"}
