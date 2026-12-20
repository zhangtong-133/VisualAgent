"""BWIKI S3 样区管理。后台只处理文件和网络，窗口线程消费进度。"""

import tkinter as tk
from concurrent.futures import CancelledError
from queue import Empty, SimpleQueue
from threading import Event
from tkinter import messagebox, ttk

from .resources import cache_areas
from .widgets import GOLD, INK, MINT, MUTED, PANEL, WHITE, button, label


class ResourceWindow(tk.Toplevel):
    def __init__(self, parent, pool, directory, areas):
        super().__init__(parent, bg=INK, padx=22, pady=20)
        self.pool = pool
        self.directory = directory
        self.areas = areas
        self.cancel = Event()
        self.updates = SimpleQueue()
        self.task = None
        self.missing = frozenset()
        self.title("Roco Guide · 地图资源")
        self.transient(parent)
        self.minsize(680, 430)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Destroy>", self.on_destroy)
        label(self, f"BWIKI S3    /    {len(areas)} 个样区    ·    缩放 {areas[0].zoom}",
              18, MINT, True).pack(fill="x")
        location = label(self, str(directory), 13, MUTED)
        location.configure(wraplength=620, justify="left")
        location.pack(fill="x", pady=(6, 16))
        self.status = label(self, size=16, bold=True)
        self.status.pack(fill="x")
        self.bar = ttk.Progressbar(self)
        self.bar.pack(fill="x", pady=10)
        self.details = tk.Listbox(self, bg=PANEL, fg=WHITE, relief="flat", highlightthickness=0,
                                  font=("Microsoft YaHei UI", -14), height=10)
        scroll = ttk.Scrollbar(self, command=self.details.yview)
        self.details.configure(yscrollcommand=scroll.set)
        actions = tk.Frame(self, bg=INK)
        actions.pack(side="bottom", fill="x", pady=(14, 0))
        self.refresh = button(actions, "重新检查", self.start)
        self.refresh.pack(side="left")
        self.stop = button(actions, "取消", self.close)
        self.stop.pack(side="right")
        self.fetch = button(actions, "下载缺块", self.confirm, True)
        self.fetch.pack(side="right", padx=10)
        scroll.pack(side="right", fill="y")
        self.details.pack(fill="both", expand=True)
        self.grab_set()
        self.start()

    def on_destroy(self, event):
        if event.widget is self:
            self.cancel.set()

    def confirm(self):
        if self.missing and messagebox.askyesno(
                "下载地图瓦片", f"从 BWIKI S3 补齐 {len(self.missing)} 块缺失瓦片？\n"
                f"{self.directory}\n已有文件不会被覆盖。", parent=self):
            self.start(download=True)

    def start(self, download=False):
        if self.task is not None:
            return
        self.cancel.clear()
        self.refresh.configure(state="disabled")
        self.fetch.configure(state="disabled")
        self.stop.configure(text="取消", state="normal")
        self.details.delete(0, "end")
        self.bar.configure(value=0)
        self.action = "正在补齐瓦片" if download else "正在检查本地瓦片"
        self.status.configure(text=self.action, fg=WHITE)
        queue = self.updates
        self.task = self.pool.submit(cache_areas, self.directory, self.areas, download=download,
                                     approved=self.missing if download else None,
                                     cancelled=self.cancel.is_set,
                                     progress=lambda done, total: queue.put((done, total)))
        self.after(80, self.poll)

    def poll(self):
        finished = self.task.done()
        while True:
            try:
                done, total = self.updates.get_nowait()
            except Empty:
                break
            self.bar.configure(value=done, maximum=total)
            if not self.cancel.is_set():
                self.status.configure(text=f"{self.action}    {done} / {total}")
        if not finished:
            self.after(80, self.poll)
            return
        task, self.task = self.task, None
        self.refresh.configure(state="normal")
        self.stop.configure(text="关闭", state="normal")
        self.missing = frozenset()
        try:
            report = task.result()
        except CancelledError:
            self.status.configure(text="已取消，已保存的瓦片可继续使用。请重新检查。", fg=GOLD)
        except Exception as exc:
            self.status.configure(text="处理失败，请核对目录和网络后重新检查。", fg=GOLD)
            messagebox.showerror("地图资源", str(exc), parent=self)
        else:
            self.show_report(report)

    def show_report(self, report):
        self.missing = frozenset(report["missing"])
        self.fetch.configure(state="normal" if self.missing else "disabled")
        summary = (f"共 {report['total']} 块    已有 {report['cached']}    新增 {report['downloaded']}"
                   f"    缺失 {len(self.missing)}    异常 {len(report['invalid'])}")
        self.status.configure(text=summary, fg=MINT if report["ready"] else GOLD)
        if report["ready"]:
            self.details.insert("end", "全部瓦片校验通过，可以关闭窗口继续配置导航。")
        if report["invalid"]:
            self.details.insert("end", "请先核对异常文件，移出缓存后重新检查。")
        for key, title in (("invalid", "异常"), ("missing", "缺失")):
            for path in report[key]:
                self.details.insert("end", f"{title}     {path}")

    def close(self):
        if self.task is None:
            self.destroy()
            return
        self.cancel.set()
        self.stop.configure(state="disabled")
        self.status.configure(text="正在取消，等待当前文件或网络请求结束…", fg=GOLD)
