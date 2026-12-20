"""Tk 主线程只展示最近一次导航结果，所有识别和磁盘写入都在 LiveRun 内完成。"""

import tkinter as tk
from pathlib import Path
from time import monotonic

from visual_agent.application.replay.manifest import Recording

from .follow import RouteFollower
from .live import LiveRun, Screen, Snapshot
from .live_map import BLUE, GOLD, INK, MINT, WHITE, LiveMap
from .minimap.global_search import GlobalIndex

PANEL = "#142735"
MUTED = "#9bb3c4"
LINE = "#294252"
STATUS = {"complete": "路线完成", "blocked": "路线节点缺失", "paused": "等待定位",
          "waiting_layer": "等待切层", "waiting_departure": "等待离开", "confirming": "到达确认中",
          "reached": "已到达", "off_route": "偏离路线", "following": "路线跟随中"}
REASONS = {"stale_frame": "画面过期", "no_new_frame": "等待新画面", "image_unavailable": "图片不可用",
           "confirming": "位置确认中", "ambiguous_player": "角色标记不唯一", "player_not_found": "未发现角色",
           "view_mismatch": "画面区域不符", "calibration_mismatch": "标定不符", "future_frame": "采集时间异常",
           "out_of_order": "帧时间倒退", "ambiguous_regions": "样区匹配不唯一"}


def label(parent, text="", size=14, color=WHITE, bold=False):
    return tk.Label(parent, text=text, fg=color, bg=parent["bg"], anchor="w", bd=0,
                    font=("Microsoft YaHei UI", -size, "bold" if bold else "normal"))


def button(parent, text, command, primary=False):
    return tk.Button(parent, text=text, command=command, font=("Microsoft YaHei UI", -15, "bold"),
                     width=10, pady=8, relief="flat", cursor="hand2", bg=MINT if primary else LINE,
                     fg=INK if primary else WHITE, disabledforeground=MUTED, activebackground=BLUE)


class NavigationWindow:
    def __init__(self, root: tk.Tk, name: str, index: GlobalIndex, source: Screen | Recording,
                 follower: RouteFollower, path: Path | None):
        self.root, self.source, self.follower = root, source, follower
        self.index, self.path = index, path
        self.worker = None
        self.last = Snapshot("ready")
        self.closing = False
        self.stopping = False
        self.pending = None
        self.expired = False
        root.title(f"Roco Guide · {name}")
        root.configure(bg=INK)
        root.geometry("960x700")
        root.minsize(780, 630)
        root.protocol("WM_DELETE_WINDOW", self.close)
        header = tk.Frame(root, bg=INK)
        header.pack(fill="x", padx=20, pady=16)
        label(header, "ROCO  /  GUIDE", 16, MINT, True).pack(side="left")
        self.pin = tk.BooleanVar(root)
        tk.Checkbutton(header, text="置顶", variable=self.pin, fg=WHITE, bg=INK, selectcolor=LINE,
                       activebackground=INK, activeforeground=MINT, font=("Microsoft YaHei UI", -14),
                       command=lambda: root.attributes("-topmost", self.pin.get())).pack(side="right", padx=(20, 0))
        kind = "屏幕采集" if isinstance(source, Screen) else "模拟输入"
        label(header, "●  " + kind, 14, GOLD if isinstance(source, Screen) else BLUE).pack(side="right")
        label(header, name, 18, WHITE, True).pack(side="left", padx=20, fill="x", expand=True)

        controls = tk.Frame(root, bg=INK)
        controls.pack(side="bottom", fill="x", padx=20, pady=15)
        self.primary = button(controls, "开始导航", self.toggle, True)
        self.primary.pack(side="right")
        self.stop = button(controls, "停止", self.stop_run)
        self.stop.pack(side="right", padx=10)
        self.stop.configure(state="disabled")
        self.message = label(controls, "已就绪", 13, MUTED)
        self.message.configure(wraplength=450, justify="left")
        self.message.pack(side="left", fill="x", expand=True)

        body = tk.Frame(root, bg=INK)
        body.pack(fill="both", expand=True, padx=20)
        side = tk.Frame(body, bg=PANEL, width=288)
        side.pack(side="right", fill="y", padx=(14, 0))
        side.pack_propagate(False)

        def field(title, size=17, color=WHITE):
            label(side, title, 13, MUTED).pack(fill="x", padx=20, pady=(16, 3))
            value = label(side, size=size, color=color, bold=True)
            value.pack(fill="x", padx=20)
            return value

        self.status = field("导航状态", 23, MINT)
        self.progress = field("访问进度", 20)
        self.bar = tk.Canvas(side, height=6, bg=LINE, highlightthickness=0)
        self.bar.pack(fill="x", padx=20, pady=(8, 0))
        self.target = field("下一目标 · 原始序号", 17, GOLD)
        self.target_xy = label(side, color=MUTED)
        self.target_xy.pack(fill="x", padx=20)
        self.position = field("当前位置 · 世界坐标", 17, BLUE)
        self.distance = field("目标距离  /  线段偏离")
        self.mode = field("定位方式  /  匹配耗时", 15)
        label(side, "进度自动保存" if path else "仅本次运行保留进度", 13, MUTED).pack(side="bottom", pady=14)

        panel = tk.Frame(body, bg=PANEL)
        panel.pack(fill="both", expand=True)
        toolbar = tk.Frame(panel, bg=PANEL)
        toolbar.pack(fill="x", padx=16, pady=7)
        self.preview = button(toolbar, "查看目标", self.toggle_target)
        self.preview.configure(pady=2, font=("Microsoft YaHei UI", -13))
        self.preview.pack(side="right")
        self.area = label(toolbar, size=14, bold=True)
        self.area.pack(fill="x")
        legend = tk.Frame(panel, bg=PANEL)
        legend.pack(side="bottom", fill="x", padx=12, pady=10)
        for text, color in [("●  当前位置", BLUE), ("◎  下一目标", GOLD), ("●  已访问", MINT), ("○  待访问", WHITE)]:
            label(legend, text, 13, color).pack(side="left", expand=True)
        self.map = LiveMap(panel, index, follower)
        self.map.pack(fill="both", expand=True)
        self.render(self.last)
        root.after(35, self.poll)

    def toggle_target(self):
        self.map.preview = None if self.map.preview else self.map.destination
        self.render(self.last)

    def toggle(self):
        if self.stopping or self.closing or self.pending:
            return
        # 按用户看到的按钮解释操作。线程可能已经结束，但终态还在等待下一次刷新。
        if self.last.state in ("running", "paused"):
            self.pending = "running" if self.last.state == "paused" else "paused"
            self.worker.request(self.pending)
            self.primary.configure(state="disabled")
            return
        if self.worker and self.worker.is_alive():
            return
        self.worker = LiveRun(self.index, self.source, self.follower, self.path)
        self.map.current = next(iter(self.index.maps))
        self.map.preview = None
        self.last = self.worker.latest
        self.render(self.last)
        self.stop.configure(state="normal")
        self.worker.start()

    def stop_run(self):
        self.stopping = True
        if self.worker:
            self.worker.request("stopped")
        self.primary.configure(state="disabled")
        self.stop.configure(state="disabled")
        self.message.configure(text="正在释放采集设备和进度文件…")

    def close(self):
        self.closing = True
        self.stop_run()

    def poll(self):
        worker = self.worker
        if self.closing and (not worker or not worker.is_alive()):
            self.root.destroy()
            return
        if worker and not self.closing:
            snap = worker.latest
            expired = bool(snap.state == "running" and snap.published and monotonic() - snap.published > 0.6)
            if snap is not self.last or expired != self.expired:
                # 主线程忙碌时可能跳过失联帧，不能将前后两个位置直接连成轨迹。
                if snap.frame > self.last.frame + 1:
                    self.map.trail.clear()
                self.last = snap
                self.expired = expired
                if snap.state == self.pending:
                    self.pending = None
                if snap.state in ("stopped", "error", "finished"):
                    self.stopping = False
                    self.pending = None
                self.render(snap)
        self.root.after(35, self.poll)

    def render(self, snap: Snapshot):
        state, update = snap.state, snap.update
        p = update.progress if update else None
        visited = p.visited if p else 0
        order = p.next_order if p else 0
        live = state == "running" and not self.expired
        fix = update.fix if live and update else None
        self.map.update_position(fix, visited, order)
        self._show_progress(visited, order)
        self.position.configure(text=f"{fix.region.layer}  {fix.world[0]:.2f} ,  {fix.world[1]:.2f}" if fix else "—")
        distances = (p.distance, p.deviation) if fix else (None, None)
        self.distance.configure(text="   /   ".join("—" if v is None else f"{v:.2f}" for v in distances))
        mode = "未定位"
        if fix:
            mode = "局部追踪" if update.mode == "local" else "全局定位"
        self.mode.configure(text=f"{mode}   /   {update.match_ns / 1e6:.1f} ms" if live and update else "—")
        self._show_status(snap, live)

    def _show_progress(self, visited: int, order: int | None):
        area = self.map.region
        title = "目标预览" if self.map.preview else "跟随地图"
        self.area.configure(text=f"{title}  /  {area.layer}    ·    瓦片 ({area.left}, {area.top})")
        available = self.map.destination and self.map.destination != self.map.current
        self.preview.configure(text="返回跟随" if self.map.preview else "查看目标",
                               state="normal" if available else "disabled")
        target = self.follower.points.get(order)
        suffix = " · 样区外" if target and not self.map.destination else ""
        self.target.configure(text="已完成" if order is None else f"#{order}   {target.layer if target else '缺失'}{suffix}")
        self.target_xy.configure(text=f"{target.x:.2f} ,  {target.y:.2f}" if target else "—")
        total = self.follower.total
        self.progress.configure(text=f"{visited} / {total}      剩余 {total-visited}")
        self.bar.delete("all")
        if total and visited:
            self.bar.create_rectangle(0, 0, 248 * visited / total, 6, fill=MINT, outline="")

    def _show_status(self, snap: Snapshot, live: bool):
        state, update = snap.state, snap.update
        p = update.progress if update else None
        status = {"ready": "准备就绪", "starting": "正在启动", "paused": "已暂停", "stopped": "已停止",
                  "error": "运行异常", "finished": "输入结束"}.get(state, "等待画面")
        if live and p:
            status = STATUS[p.status]
            if p.status == "paused":
                status = REASONS.get(update.reason, "等待定位")
        if state == "finished" and p and p.status == "complete":
            status = "路线完成"
        warn = state == "error" or (live and p and p.status in ("blocked", "off_route"))
        self.status.configure(text=status, fg=GOLD if warn else MINT)
        count = f"第 {snap.frame} 帧"
        if isinstance(self.source, Recording):
            count += f"  /  共 {len(self.source.frames)} 帧"
        if self.stopping:
            return
        self.message.configure(text=snap.error or count, fg=GOLD if snap.error else MUTED)
        if self.pending:
            return
        action = {"running": "暂停", "paused": "继续", "ready": "开始导航", "starting": "启动中"}
        self.primary.configure(text=action.get(state, "再次启动"), state="disabled" if state == "starting" else "normal")
        if state not in ("running", "paused", "starting"):
            self.stop.configure(state="disabled")


def run_window(name, index, source, follower, path) -> dict:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise RuntimeError(f"无法创建导航窗口，{exc}") from exc
    window = NavigationWindow(root, name, index, source, follower, path)
    try:
        root.mainloop()
    finally:
        if window.worker:
            window.worker.request("stopped")
            window.worker.join()
    return {"state": "closed"}
