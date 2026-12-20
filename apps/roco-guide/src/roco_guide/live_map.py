"""实时窗口的地图画布。仅在主线程创建 Tk 图像，复用定位索引中的底图。"""

import tkinter as tk
from collections import deque

import cv2

from .follow import RouteFollower
from .minimap.global_search import GlobalFix, GlobalIndex
from .navigation import visible_nodes

INK = "#091720"
MINT = "#54e1bb"
GOLD = "#ffce56"
BLUE = "#53caff"
WHITE = "#f1f6fc"


class LiveMap(tk.Canvas):
    def __init__(self, parent, index: GlobalIndex, follower: RouteFollower):
        super().__init__(parent, bg=INK, highlightthickness=0, width=480, height=420)
        self.index = index
        self.follower = follower
        self.region = next(iter(index.maps))
        self.current = self.region
        self.preview = None
        self.destination = None
        self.trail = deque(maxlen=30)
        self.visited = 0
        self.target = 0
        self._background = None
        self.bind("<Configure>", lambda _: self.draw())

    def update_position(self, fix: GlobalFix | None, visited: int, target: int | None) -> None:
        if fix:
            self.current = fix.region
        point = self.follower.points.get(target)
        self.destination = None
        if point:
            for area in (self.current, *self.index.maps):
                if area.layer == point.layer and area.contains(*area.to_pixel(point.x, point.y)):
                    self.destination = area
                    break
        # 到达目标或切换目标后恢复跟随，预览异地时不显示本地位置。
        if self.target != target or self.current == self.destination:
            self.preview = None
        region = self.preview or self.current
        if not fix or self.region != region or region != fix.region:
            self.trail.clear()
        self.region = region
        if fix and self.region == fix.region:
            self.trail.append(self.region.to_pixel(*fix.world))
        self.visited, self.target = visited, target
        self.draw()

    def draw(self) -> None:
        width, height = self.winfo_width(), self.winfo_height()
        if min(width, height) < 2:
            return
        key = self.region, width, height
        if self._background != key:
            image = self.index.maps[self.region].atlas.pixels
            h, w = image.shape[:2]
            scale = min(width / w, height / h)
            size = max(1, round(w * scale)), max(1, round(h * scale))
            resized = cv2.resize(image, size, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
            self.photo = tk.PhotoImage(master=self, data=cv2.imencode(".ppm", resized)[1].tobytes(), format="PPM")
            self.delete("all")
            self.left, self.top = (width - size[0]) // 2, (height - size[1]) // 2
            self.create_image(self.left, self.top, image=self.photo, anchor="nw")
            self.sx, self.sy = size[0] / w, size[1] / h
            self.nodes = {i: self._point(x, y) for i, x, y in visible_nodes(self.region, self.follower)}
            self._background = key
            self._route = None

        # 同一张图只在确认到达后重画路线。不能跨越图外节点或缺失节点连线。
        if self._route != (self.visited, self.target):
            self.delete("route")
            for i, start in self.nodes.items():
                end = self.nodes.get((i + 1) % self.follower.count)
                if end and i + 1 < self.follower.total:
                    self.create_line(*start, *end, fill=INK, width=5, tags="route")
                    color = MINT if i + 1 < self.visited else WHITE
                    self.create_line(*start, *end, fill=color, width=2, tags="route")
            for i in sorted(self.nodes, reverse=True):
                self._dot(self.nodes[i], 5, MINT if i < self.visited else WHITE, INK, "route")
            if self.target in self.nodes:
                center = self.nodes[self.target]
                self._dot(center, 16, "", INK, "route")
                self._dot(center, 14, "", GOLD, "route")
            self._route = self.visited, self.target

        self.delete("track")
        if len(self.trail) > 1:
            self.create_line(*(self._point(*p) for p in self.trail), fill=BLUE, width=3, tags="track")
        if self.trail:
            center = self._point(*self.trail[-1])
            self._dot(center, 10, INK, WHITE, "track")
            self._dot(center, 6, BLUE, INK, "track")

    def _point(self, x, y):
        return self.left + x * self.sx, self.top + y * self.sy

    def _dot(self, center, radius, fill, outline, tag):
        x, y = center
        self.create_oval(x - radius, y - radius, x + radius, y + radius, fill=fill, outline=outline,
                         width=2, tags=tag)
