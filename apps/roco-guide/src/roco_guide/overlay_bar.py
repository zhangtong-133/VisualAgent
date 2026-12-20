"""地图预览的路线开关、节点跳转与画布标记。"""

import tkinter as tk
from tkinter import ttk

from .map_preview import CELL
from .route_overlay import destinations, focus, project
from .widgets import GOLD, INK, LINE, MINT, WHITE, button, label


class OverlayBar(tk.Frame):
    def __init__(self, parent, route):
        super().__init__(parent.header, bg=INK)
        self.preview = parent
        self.route = route
        self.rows = destinations(route)
        self.focused = None
        self.visible = tk.BooleanVar(self, True)
        tk.Checkbutton(self, text="显示路线", variable=self.visible, command=self.toggle,
                       bg=INK, fg=WHITE, selectcolor=LINE, activebackground=INK,
                       activeforeground=MINT).pack(side="left")
        self.jump = button(self, "定位节点", self.locate)
        self.jump.pack(side="right")
        self.nodes = ttk.Combobox(self, state="readonly", width=25, values=[s for s, _ in self.rows])
        self.nodes.pack(side="right", padx=8)
        self.nodes.current(next((i for i, (_, p) in enumerate(self.rows)
                                 if p and p.layer in {"G", "B1", "B2"}), 0))
        missing = sum(p is None for _, p in self.rows)
        label(self, f"{len(self.rows)} 点  ·  {len(route.segments)} 段  ·  缺失 {missing}",
              13, GOLD if missing else MINT).pack(side="right")
        title = label(self, route.name, 15, WHITE, True)
        title.configure(width=18)
        title.pack(side="left", padx=6)

    def locate(self):
        if self.preview.task:
            return
        point = self.rows[self.nodes.current()][1]
        try:
            if point is None:
                raise ValueError("此节点缺少可用坐标，请核对路线和点位库。")
            view = focus(point, self.preview.view.zoom)
        except ValueError as exc:
            self.preview.info.configure(text=str(exc), fg=GOLD)
            return
        self.visible.set(True)
        self.focused = self.nodes.current()
        self.preview.view = view
        self.preview.layers.set(view.layer)
        self.preview.restore = None
        self.preview.load()

    def toggle(self):
        self.preview.canvas.itemconfigure("route", state="normal" if self.visible.get() else "hidden")

    def draw(self):
        canvas, view = self.preview.canvas, self.preview.view
        overlay = project(self.route, view)
        for line in overlay.lines:
            canvas.create_line(*line, fill=INK, width=5, tags="route")
            canvas.create_line(*line, fill=GOLD, width=2, tags="route")
        colors = {"start": MINT, "via": GOLD, "end": "#ff7770"}
        # 先放置点，再尝试在空白处写序号。密集点仍可从下拉列表逐个定位。
        for order, (x, y), role in overlay.markers:
            if order == self.focused:
                canvas.create_oval(x - 10, y - 10, x + 10, y + 10, outline=WHITE, width=2, tags="route")
            canvas.create_oval(x - 6, y - 6, x + 6, y + 6, fill=colors[role], outline=INK,
                               width=2, tags=("route", "marker"))
        for order, (x, y), _ in sorted(overlay.markers, key=lambda m: m[0] != self.focused):
            w = 6 + len(str(order)) * 9
            for left in (x + 8, x - 8 - w):
                top = min(max(y - 9, 0), view.rows * CELL - 18)
                if left < 0 or left + w > view.columns * CELL:
                    continue
                box = (left, top, left + w, top + 18)
                if any("marker" in canvas.gettags(i) for i in canvas.find_overlapping(*box)):
                    continue
                canvas.create_rectangle(*box, fill=INK, outline="", tags=("route", "marker"))
                canvas.create_text(left + w / 2, top + 9, text=str(order), fill=WHITE, tags="route")
                break
        self.toggle()
