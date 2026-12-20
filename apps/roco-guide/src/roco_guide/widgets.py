"""Tk 共用控件与图像转换。"""

import tkinter as tk

import cv2

INK = "#091720"
MINT = "#54e1bb"
GOLD = "#ffce56"
BLUE = "#53caff"
WHITE = "#f1f6fc"
PANEL = "#142735"
MUTED = "#9bb3c4"
LINE = "#294252"


def label(parent, text="", size=14, color=WHITE, bold=False):
    return tk.Label(parent, text=text, fg=color, bg=parent["bg"], anchor="w", bd=0,
                    font=("Microsoft YaHei UI", -size, "bold" if bold else "normal"))


def button(parent, text, command, primary=False):
    return tk.Button(parent, text=text, command=command, font=("Microsoft YaHei UI", -15, "bold"),
                     width=10, pady=8, relief="flat", cursor="hand2", bg=MINT if primary else LINE,
                     fg=INK if primary else WHITE, disabledforeground=MUTED, activebackground=BLUE)


def photo(canvas, image, width, height):
    method = cv2.INTER_AREA if width < image.shape[1] else cv2.INTER_LINEAR
    resized = cv2.resize(image, (width, height), interpolation=method)
    return tk.PhotoImage(master=canvas, data=cv2.imencode(".ppm", resized)[1].tobytes(), format="PPM")
