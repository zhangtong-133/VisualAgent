"""本地路线库。后台解析文件，主线程负责选择、确认和提交。"""

import sqlite3
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .route_library import Entry, RouteLibrary
from .widgets import GOLD, INK, LINE, MINT, MUTED, WHITE, button, label


class RouteWindow(tk.Toplevel):
    def __init__(self, parent, pool, library: RouteLibrary):
        self.library = library
        self.items = library.entries()
        super().__init__(parent, bg=INK, padx=20, pady=18)
        self.title("Roco Guide · 路线库")
        self.transient(parent)
        self.minsize(800, 490)
        self.pool = pool
        self.result = self.task = self.timer = None
        self.protocol("WM_DELETE_WINDOW", self.close)

        top = tk.Frame(self, bg=INK)
        top.pack(fill="x", pady=(0, 14))
        label(top, "路线库", 19, MINT, True).pack(side="left")
        self.import_xy = button(top, "导入坐标路线", lambda: self.choose(False))
        self.import_lk = button(top, "导入 LKMapTools", lambda: self.choose(True))
        self.import_lk.configure(width=16)
        self.import_lk.pack(side="right")
        self.import_xy.pack(side="right", padx=8)
        label(top, "搜索", 14, MUTED).pack(side="left", padx=(20, 6))
        self.query = tk.StringVar(self)
        self.search = tk.Entry(top, textvariable=self.query, bg=LINE, fg=WHITE, insertbackground=WHITE,
                               relief="flat", font=("Microsoft YaHei UI", -14))
        self.search.pack(side="left", fill="x", expand=True, ipady=6)

        actions = tk.Frame(self, bg=INK)
        actions.pack(side="bottom", fill="x", pady=(14, 0))
        self.remove = button(actions, "移出路线库", self.forget)
        self.remove.pack(side="left")
        self.use = button(actions, "使用路线", self.apply, True)
        self.use.pack(side="right")
        button(actions, "关闭", self.close).pack(side="right", padx=8)
        self.notice = label(self, color=MUTED)
        self.notice.pack(side="bottom", fill="x")
        self.details = label(self, size=13)
        self.details.configure(wraplength=745, justify="left")
        self.details.pack(side="bottom", fill="x", pady=10)
        columns = [("name", "路线名称", 220), ("source", "来源", 124), ("nodes", "有效 / 全部", 98),
                   ("segments", "分段", 58), ("layers", "图层", 120), ("file", "文件", 140)]
        self.listing = ttk.Treeview(self, columns=[c[0] for c in columns], show="headings",
                                    selectmode="browse", height=11)
        for key, title, width in columns:
            self.listing.heading(key, text=title)
            self.listing.column(key, width=width, minwidth=40)
        scroll = ttk.Scrollbar(self, command=self.listing.yview)
        self.listing.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listing.pack(fill="both", expand=True)
        self.listing.bind("<<TreeviewSelect>>", self.describe)
        self.listing.bind("<Return>", self.apply)
        self.query.trace_add("write", lambda *_: self.refresh())
        self.refresh()
        self.grab_set()

    def selected(self):
        rows = self.listing.selection()
        return self.items[int(rows[0])] if rows else None

    def refresh(self, focus=None):
        term = self.query.get().strip().casefold()
        self.listing.delete(*self.listing.get_children())
        for i, item in enumerate(self.items):
            if term not in f"{item.name} {item.path} {item.layers} {item.source}".casefold():
                continue
            row = self.listing.insert("", "end", iid=str(i), values=(
                item.name, item.source, f"{item.resolved} / {item.nodes}", item.segments,
                item.layers, item.path.name))
            if item.key == focus:
                self.listing.selection_set(row)
                self.listing.see(row)
        self.notice.configure(text=f"显示 {len(self.listing.get_children())} / {len(self.items)} 条    ·    "
                                   "导入只保存引用，移出不会删除原文件。", fg=MUTED)
        self.describe()

    def describe(self, event=None):
        item = self.selected()
        state = "normal" if item and not self.task else "disabled"
        self.remove.configure(state=state)
        self.use.configure(state=state)
        if not item:
            self.details.configure(text="选择一条路线查看路径，或从 JSON 文件导入。", fg=MUTED)
            return
        warning = "部分节点缺失，导航可能中断。\n" if item.nodes != item.resolved else ""
        self.details.configure(text=f"{warning}路线    {item.path}\n点位    {item.points or '无需点位库'}",
                               fg=GOLD if warning else WHITE)

    def choose(self, needs_points):
        def pick(title):
            return filedialog.askopenfilename(parent=self, title=title, filetypes=[("JSON", "*.json")])

        path = pick("选择 LKMapTools 1.0 路线" if needs_points else "选择 where-to-go 坐标路线")
        if not path:
            return
        points = pick("选择同版点位库") if needs_points else None
        if needs_points and not points:
            return
        self.inspect(Path(path), Path(points) if points else None, use=False)

    def apply(self, event=None):
        item = self.selected()
        if item and not self.task:
            self.inspect(item.path, item.points, use=True)

    def inspect(self, path, points, use):
        # 选用时重新读磁盘，不能用旧摘要代替当前文件。
        self.task = self.pool.submit(Entry.inspect, path, points)
        self.notice.configure(text="正在解析路线和点位…", fg=MINT)
        self.import_xy.configure(state="disabled")
        self.import_lk.configure(state="disabled")
        self.describe()
        self.timer = self.after(50, self.poll, use)

    def poll(self, use):
        if not self.task.done():
            self.timer = self.after(50, self.poll, use)
            return
        task, self.task, self.timer = self.task, None, None
        self.import_xy.configure(state="normal")
        self.import_lk.configure(state="normal")
        self.describe()
        try:
            item = task.result()
            current = self.selected()
            if use and (not current or current.key != item.key):
                self.notice.configure(text="选择已改变，请重新点击使用路线。", fg=GOLD)
                return
            self.library.save(item, existing_only=use)
            self.items = self.library.entries()
        except Exception as exc:
            messagebox.showerror("路线读取失败", str(exc), parent=self)
            self.notice.configure(text="请核对路线格式、文件路径和点位库版本。", fg=GOLD)
            return
        self.query.set("")
        self.refresh(item.key)
        if use:
            if item.nodes != item.resolved and not messagebox.askyesno(
                    "路线不完整", f"有 {item.nodes - item.resolved} 个节点未解析，仍要使用吗？", parent=self):
                return
            self.result = item
            self.close()

    def forget(self):
        item = self.selected()
        if item and not self.task and messagebox.askyesno(
                "移出路线库", f"移出「{item.name}」？原文件和已保存配置将保留。", parent=self):
            try:
                self.library.remove(item)
                self.items = self.library.entries()
                self.refresh()
            except sqlite3.Error as exc:
                messagebox.showerror("移出失败", str(exc), parent=self)

    def close(self):
        if self.timer:
            self.after_cancel(self.timer)
            self.task.cancel()
        self.destroy()
