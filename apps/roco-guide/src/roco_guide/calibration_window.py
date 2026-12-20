"""从完整截图框选小地图。保存配置时不写入图像或截图路径。"""

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import cv2

from visual_agent.capabilities.perception.models import BoundingBox
from visual_agent.capabilities.perception.sources import read_image

from .calibration import Calibration, Viewport
from .window import GOLD, INK, LINE, MINT, MUTED, PANEL, WHITE, button, label


def _photo(canvas, image, width, height):
    resized = cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)
    return tk.PhotoImage(master=canvas, data=cv2.imencode(".ppm", resized)[1].tobytes(), format="PPM")


class CalibrationWindow:
    def __init__(self, root, image: Path | None = None):
        self.root = root
        self.image = self.start = self.view = self.saved = None
        root.title("Roco Guide · 小地图标定")
        root.configure(bg=INK)
        root.geometry("1080x700")
        root.minsize(840, 620)
        header = tk.Frame(root, bg=INK)
        header.pack(fill="x", padx=18, pady=14)
        button(header, "打开截图", self.choose).pack(side="right")
        self.caption = label(header, "小地图标定    /    选择未经缩放的完整截图", 16, MINT, True)
        self.caption.pack(side="left")
        side = tk.Frame(root, bg=PANEL, padx=16, pady=14)
        side.pack(side="right", fill="y", padx=(0, 18), pady=(0, 18))
        label(side, "选区预览", 16, WHITE, True).pack(fill="x")
        self.preview = tk.Canvas(side, width=208, height=208, bg=INK, highlightthickness=0)
        self.preview.pack(pady=10)
        self.fields = []
        for title, value in [("左侧 X", "0"), ("顶部 Y", "0"), ("边长", "0"), ("比例", "1.0")]:
            row = tk.Frame(side, bg=PANEL)
            row.pack(fill="x", pady=3)
            label(row, title).pack(side="left")
            field = tk.StringVar(root, value)
            self.fields.append(field)
            tk.Entry(row, textvariable=field, width=12, fg=WHITE, bg=LINE, insertbackground=WHITE,
                     relief="flat", font=("Consolas", -16)).pack(side="right", ipady=3)
            field.trace_add("write", lambda *_: self.refresh())
        self.notice = label(side, "拖动鼠标框住小地图外圆", 13, MUTED)
        self.notice.configure(wraplength=205, justify="left")
        self.notice.pack(fill="x", pady=8)
        self.save_button = button(side, "保存标定", self.save, True)
        self.save_button.pack(side="bottom", fill="x")
        self.save_button.configure(state="disabled")
        self.canvas = tk.Canvas(root, bg=PANEL, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=18, pady=(0, 18))
        self.canvas.bind("<Configure>", self.draw)
        self.canvas.bind("<Button-1>", self.begin)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.drag)
        if image:
            self.load(image)

    def choose(self):
        path = filedialog.askopenfilename(parent=self.root, title="选择完整截图",
                                          filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp *.webp")])
        if path:
            try:
                self.load(Path(path))
            except (OSError, ValueError) as exc:
                messagebox.showerror("无法读取截图", str(exc), parent=self.root)

    def load(self, path: Path):
        self.image = read_image(path)
        h, w = self.image.shape[:2]
        self.caption.configure(text=f"小地图标定    /    {w} × {h}    ·    拖动框选外圆，右侧可微调")
        self.start = self.view = None
        for var, value in zip(self.fields, ("0", "0", "0", "1.0")):
            var.set(value)
        self.draw()

    def apply(self, calibration: Calibration):
        if self.image is None or calibration.size != self.image.shape[1::-1]:
            raise ValueError("已选标定与截图尺寸不同，请重新框选")
        box = calibration.region
        for field, value in zip(self.fields, (box.x, box.y, box.width, calibration.scale)):
            field.set(str(value))

    def draw(self, event=None):
        self.canvas.delete("all")
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if self.image is None:
            self.canvas.create_text(w / 2, h / 2, text="打开截图后，在这里拖动鼠标框选小地图", fill=MUTED)
            return
        if min(w, h) < 2:
            return
        self.view = Viewport.fit(self.image.shape[1::-1], w, h)
        box = self.view.rect
        self.photo = _photo(self.canvas, self.image, box.width, box.height)
        self.canvas.create_image(box.x, box.y, anchor="nw", image=self.photo)
        self.refresh()

    def begin(self, event):
        self.start = None
        if self.view:
            box = self.view.rect
            if box.x <= event.x <= box.x + box.width and box.y <= event.y <= box.y + box.height:
                self.start = self.view.original(event.x, event.y)
                # 新框尚未有效时，禁用保存，不能误存上次选区。
                self.fields[2].set("0")

    def drag(self, event):
        if self.start is None:
            return
        box = self.view.square(self.start, self.view.original(event.x, event.y))
        for field, value in zip(self.fields, (box.x, box.y, box.width)):
            if field.get() != str(value):
                field.set(str(value))
        if event.type == tk.EventType.ButtonRelease:
            self.start = None

    def selection(self) -> Calibration:
        try:
            x, y, side = (int(v.get()) for v in self.fields[:3])
            scale = float(self.fields[3].get())
        except ValueError as exc:
            raise ValueError("坐标与边长需为整数，比例为数值") from exc
        return Calibration(self.view.size, BoundingBox(x, y, side, side), scale)

    def refresh(self):
        self.save_button.configure(state="disabled")
        self.preview.delete("all")
        self.canvas.delete("selection")
        if not self.view:
            return
        try:
            selected = self.selection()
        except ValueError as exc:
            self.notice.configure(text=str(exc), fg=GOLD)
            return
        box, rect = selected.region, self.view.rect
        sx, sy = rect.width / self.view.size[0], rect.height / self.view.size[1]
        x, y = rect.x + sx * box.x, rect.y + sy * box.y
        self.canvas.create_rectangle(x, y, x + sx * box.width, y + sy * box.height,
                                     outline=MINT, width=2, tags="selection")
        crop = self.image[box.y:box.y + box.height, box.x:box.x + box.width]
        self.detail = _photo(self.preview, crop, 208, 208)
        self.preview.create_image(0, 0, anchor="nw", image=self.detail)
        self.preview.create_oval(1, 1, 207, 207, outline=MINT, width=2)
        self.preview.create_line(95, 104, 113, 104, fill=GOLD)
        self.preview.create_line(104, 95, 104, 113, fill=GOLD)
        self.notice.configure(text="检查圆心与边缘。比例为每个小地图像素对应的底图像素数。", fg=MUTED)
        self.save_button.configure(state="normal")

    def save(self):
        path = filedialog.asksaveasfilename(parent=self.root, title="保存小地图标定",
                                            defaultextension=".json", filetypes=[("标定", "*.json")])
        if path:
            try:
                self.selection().save(Path(path))
            except (ValueError, OSError) as exc:
                messagebox.showerror("无法保存", str(exc), parent=self.root)
                return
            self.saved = Path(path)
            self.root.destroy()


def run_calibration(image: Path | None) -> dict:
    root = tk.Tk()
    editor = CalibrationWindow(root, image)
    root.mainloop()
    return {"calibration": str(editor.saved) if editor.saved else None}
