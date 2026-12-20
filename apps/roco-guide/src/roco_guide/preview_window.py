"""离线地图预览与选区操作。下载仍由资源窗口逐项检查并确认。"""

import tkinter as tk
from dataclasses import replace
from threading import Event
from tkinter import ttk

from .map_preview import CELL, COLUMNS, ROWS, render, selection, viewport
from .overlay_bar import OverlayBar
from .resource_window import ResourceWindow
from .routes import load_route
from .widgets import GOLD, INK, LINE, MINT, MUTED, WHITE, button, label, photo


class PreviewWindow(tk.Toplevel):
    def __init__(self, parent, pool, directory, area, route_path=None, points=None, *, center_route=False):
        super().__init__(parent, bg=INK, padx=16, pady=14)
        self.title("Roco Guide · 地图预览")
        self.transient(parent)
        self.resizable(False, False)
        self.pool = pool
        self.directory = directory
        self.view = viewport(area)
        self.restore = None
        self.result = self.selected = self.anchor = None
        self.task = None
        self.cancel = Event()
        self.timer = None
        self.overlay = None
        self.center_route = center_route
        self.header = tk.Frame(self, bg=INK)
        self.header.pack(side="top", fill="x")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.canvas = tk.Canvas(self, width=COLUMNS * CELL, height=ROWS * CELL,
                                bg=INK, highlightthickness=0, cursor="crosshair")
        self.canvas.pack(side="left")
        self.canvas.bind("<Button-1>", self.begin)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.finish)
        panel = tk.Frame(self, bg=INK, width=210, height=ROWS * CELL)
        panel.pack(side="right", padx=(16, 0))
        panel.pack_propagate(False)
        label(panel, f"BWIKI S3   /   Z{area.zoom}", 17, MINT, True).pack(fill="x")
        self.layers = ttk.Combobox(panel, values=("G", "B1", "B2"), state="readonly")
        self.layers.set(area.layer)
        self.layers.pack(fill="x", pady=9)
        self.layers.bind("<<ComboboxSelected>>", lambda event: self.move(0, 0))
        tools = tk.Frame(panel, bg=INK)
        tools.pack(fill="x")
        for title, x, y in (("←", -4, 0), ("↑", 0, -3), ("↓", 0, 3), ("→", 4, 0)):
            control = button(tools, title, lambda dx=x, dy=y: self.move(dx, dy))
            control.configure(width=3)
            control.pack(side="left", expand=True, fill="x", padx=1)
        label(panel, "拖动框选，单击选择一块。\n空白格可先框选再下载。", 13, MUTED).pack(fill="x", pady=12)
        self.info = label(panel, color=WHITE)
        self.info.configure(wraplength=204, justify="left")
        self.info.pack(fill="x")
        button(panel, "关闭", self.close).pack(side="bottom", fill="x")
        self.add = button(panel, "加入导航样区", self.accept)
        self.add.pack(side="bottom", fill="x", pady=7)
        self.fetch = button(panel, "检查并下载选区", self.download, True)
        self.fetch.pack(side="bottom", fill="x")
        self.grab_set()
        if route_path:
            self.layers.configure(state="disabled")
            self.info.configure(text="正在读取路线…")
            self.task = self.pool.submit(load_route, route_path, points)
            self.timer = self.after(40, self.route_ready)
        else:
            self.load()

    def route_ready(self):
        if not self.task.done():
            self.timer = self.after(40, self.route_ready)
            return
        task, self.task = self.task, None
        try:
            route = task.result()
        except Exception as exc:
            warning = label(self.header, f"未叠加路线 · {exc}", 13, GOLD)
            warning.configure(wraplength=805)
            warning.pack(fill="x", pady=6)
        else:
            self.overlay = OverlayBar(self, route)
            self.overlay.pack(fill="x", pady=(0, 6))
            label(self.header, "绿点为分段起点，红点为分段终点。连线仅表示访问顺序。", 13, MUTED).pack(
                fill="x", pady=(0, 8))
            if self.center_route:
                self.overlay.locate()
                if self.task:
                    return
        self.load()

    def close(self):
        self.cancel.set()
        if self.timer is not None:
            self.after_cancel(self.timer)
        if self.task:
            self.task.cancel()
        self.destroy()

    def reset_selection(self):
        self.anchor = self.selected = None
        self.canvas.delete("selection")
        self.fetch.configure(state="disabled")
        self.add.configure(state="disabled")

    def move(self, dx, dy):
        if self.task:
            return
        self.view = replace(viewport(self.view, dx, dy), layer=self.layers.get())
        self.restore = None
        self.load()

    def load(self):
        self.reset_selection()
        self.canvas.delete("all")
        self.layers.configure(state="disabled")
        self.info.configure(text="读取本地地图…", fg=MUTED)
        self.task = self.pool.submit(render, self.directory, self.view, self.cancel)
        self.timer = self.after(40, self.poll)

    def poll(self):
        if not self.task.done():
            self.timer = self.after(40, self.poll)
            return
        self.timer = None
        task, self.task = self.task, None
        self.layers.configure(state="readonly")
        try:
            image, states = task.result()
        except Exception as exc:
            self.info.configure(text=str(exc), fg=GOLD)
            return
        self.image = photo(self.canvas, image, COLUMNS * CELL, ROWS * CELL)
        self.canvas.create_image(0, 0, image=self.image, anchor="nw", tags="map")
        for i, state in enumerate(states):
            row, col = divmod(i, COLUMNS)
            x, y = col * CELL, row * CELL
            self.canvas.create_rectangle(x, y, x + CELL, y + CELL, outline=LINE)
            self.canvas.create_rectangle(x, y, x + CELL, y + 17, fill=INK, outline="")
            self.canvas.create_text(x + CELL // 2, y + 8, fill=WHITE,
                                    text=f"{self.view.left + col}, {self.view.top + row}")
            if state:
                self.canvas.create_text(x + CELL // 2, y + 42, text=state,
                                        fill=GOLD if state == "异常" else MUTED)
        self.info.configure(text=f"当前视野  ·  已缓存 {states.count('')} / {len(states)}", fg=WHITE)
        if self.overlay:
            try:
                self.overlay.draw()
            except ValueError as exc:
                self.info.configure(text=str(exc), fg=GOLD)
        if self.restore:
            self.selected, self.restore = self.restore, None
            self.draw_selection(self.selected)
            self.fetch.configure(state="normal")
            self.add.configure(state="normal")

    def begin(self, event):
        if self.canvas.find_withtag("map"):
            self.reset_selection()
            self.anchor = (event.x, event.y)
            self.drag(event)

    def drag(self, event):
        if self.anchor is None:
            return
        self.draw_selection(selection(self.view, self.anchor, (event.x, event.y)))

    def draw_selection(self, area):
        v = self.view
        self.canvas.delete("selection")
        x, y = (area.left - v.left) * CELL, (area.top - v.top) * CELL
        self.canvas.create_rectangle(x + 2, y + 2, x + area.columns * CELL - 2,
                                     y + area.rows * CELL - 2, outline=MINT, width=3, tags="selection")
        self.info.configure(text=f"{area.layer}   起点 ({area.left}, {area.top})\n"
                                 f"{area.columns} × {area.rows}   共 {area.columns * area.rows} 块", fg=MINT)

    def finish(self, event):
        if self.anchor is not None:
            self.drag(event)
            self.selected = selection(self.view, self.anchor, (event.x, event.y))
            self.anchor = None
            self.fetch.configure(state="normal")
            self.add.configure(state="normal")

    def download(self):
        dialog = ResourceWindow(self, self.pool, self.directory, (self.selected,))
        self.wait_window(dialog)
        if self.winfo_exists():
            self.grab_set()
            self.restore = self.selected
            self.load()

    def accept(self):
        self.result = self.selected
        self.close()
