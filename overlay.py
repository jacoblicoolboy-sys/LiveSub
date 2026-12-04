# -*- coding: utf-8 -*-
"""字幕悬浮窗：置顶、半透明、可拖动、可调字号、可锁定点击穿透。"""
from __future__ import annotations

import ctypes
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import font as _font

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080


class SubtitleOverlay:
    def __init__(self, master: tk.Tk, cfg: dict, on_font_change=None):
        self.cfg = cfg
        self.on_font_change = on_font_change
        self.visible = True
        self.locked = bool(cfg.get("overlay_locked", False))
        self.show_original = bool(cfg.get("show_original", True))
        self.font_size = int(cfg.get("font_size", 28))
        self._last_update = 0.0
        self._drag = None

        win = tk.Toplevel(master)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", float(cfg.get("overlay_opacity", 0.55)))
        win.configure(bg="black")
        self.win = win

        family_zh = self._pick_font(["Microsoft YaHei UI", "Microsoft YaHei", "SimHei"])
        family_ja = self._pick_font(["Yu Gothic UI", "Meiryo", "MS Gothic", "Microsoft YaHei UI"])
        self.zh_font = tkfont.Font(family=family_zh, size=self.font_size, weight="bold")
        self.orig_font = tkfont.Font(family=family_ja, size=max(12, int(self.font_size * 0.6)))

        self.frame = tk.Frame(win, bg="black")
        self.frame.pack(fill="both", expand=True)

        self.lbl_zh = tk.Label(
            self.frame, text="", font=self.zh_font, fg="#FFFFFF", bg="black",
            justify="center", wraplength=900,
        )
        self.lbl_zh.pack(fill="x", padx=18, pady=(10, 0))
        self.lbl_orig = tk.Label(
            self.frame, text="", font=self.orig_font, fg="#9AD1FF", bg="black",
            justify="center", wraplength=900,
        )
        self.lbl_orig.pack(fill="x", padx=18, pady=(2, 10))
        # 识别中的临时文本（还在说的那半句），放在主字幕上方，灰色小字
        self.lbl_live = tk.Label(
            self.frame, text="", font=self.orig_font, fg="#7E8AA0", bg="black",
            justify="center", wraplength=900,
        )

        self._apply_styles()
        self._build_menu()
        self._bind_events()
        self._place_default()
        win.withdraw()
        self.visible = False
        self._tick_idle()

    # ---------- 初始化辅助 ----------
    @staticmethod
    def _pick_font(candidates):
        available = set(_font.families())
        for c in candidates:
            if c in available:
                return c
        return "TkDefaultFont"

    def _apply_styles(self):
        try:
            hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id())
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            style |= WS_EX_TOOLWINDOW | WS_EX_LAYERED
            if self.locked:
                style |= WS_EX_TRANSPARENT
            else:
                style &= ~WS_EX_TRANSPARENT
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        except Exception:
            pass

    def _build_menu(self):
        self.menu = tk.Menu(self.win, tearoff=0)
        self.menu.add_command(label="字号 +", command=lambda: self.change_font(2))
        self.menu.add_command(label="字号 −", command=lambda: self.change_font(-2))
        self.menu.add_separator()
        self.menu.add_command(label="切换 双语/仅译文", command=self.toggle_original)
        self.menu.add_command(label="锁定（鼠标穿透）", command=self.toggle_lock)
        self.menu.add_separator()
        self.menu.add_command(label="隐藏字幕窗", command=self.hide)

    def _bind_events(self):
        for w in (self.frame, self.lbl_zh, self.lbl_orig):
            w.bind("<ButtonPress-1>", self._on_press)
            w.bind("<B1-Motion>", self._on_drag)
            w.bind("<Button-3>", self._on_menu)
            w.bind("<Control-MouseWheel>", self._on_wheel)

    def _place_default(self):
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        w = int(sw * float(self.cfg.get("overlay_width_ratio", 0.7)))
        h = 130
        x = (sw - w) // 2
        y = int(sh * float(self.cfg.get("overlay_y_ratio", 0.87)))
        self.width = w
        self.win.geometry(f"{w}x{h}+{x}+{y}")
        self._resize_children(w)

    def _resize_children(self, w):
        wrap = max(200, w - 40)
        self.lbl_zh.configure(wraplength=wrap)
        self.lbl_orig.configure(wraplength=wrap)

    # ---------- 交互 ----------
    def _on_press(self, e):
        if self.locked:
            return
        self._drag = (e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y())

    def _on_drag(self, e):
        if self.locked or not self._drag:
            return
        x = e.x_root - self._drag[0]
        y = e.y_root - self._drag[1]
        self.win.geometry(f"+{x}+{y}")

    def _on_menu(self, e):
        if self.locked:
            return
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def _on_wheel(self, e):
        self.change_font(2 if e.delta > 0 else -2)

    # ---------- 对外 ----------
    def update_live(self, text: str):
        """识别中的临时文本：边说边出，让画面不那么空。"""
        text = (text or "").strip()
        if not getattr(self, "lbl_live", None):
            return
        if not text:
            if self.lbl_live.winfo_ismapped():
                self.lbl_live.pack_forget()
                self.update_idletasks_and_resize()
            return
        self.lbl_live.configure(text="… " + text)
        if not self.lbl_live.winfo_ismapped():
            self.lbl_live.pack(fill="x", padx=18, pady=(8, 0), before=self.lbl_zh)
            self.update_idletasks_and_resize()

    def update_pending(self, orig: str):
        """译文还没回来时，先把原文用浅色顶上去，避免空档。"""
        if not orig:
            return
        self.update_live("")
        self.lbl_zh.configure(text=orig, fg="#AFC0D6")
        self.lbl_orig.configure(text="")
        self.lbl_orig.pack_forget()
        self._last_update = time.time()
        self.win.update_idletasks()
        h = max(60, self.frame.winfo_reqheight())
        self.win.geometry(f"{getattr(self, 'width', 1200)}x{h}")
        if not self.visible:
            self.show()

    def update_text(self, zh: str, orig: str = ""):
        zh = (zh or "").strip()
        orig = (orig or "").strip() if self.show_original else ""
        self.update_live("")
        self.lbl_zh.configure(fg="#FFFFFF")
        if not zh and not orig:
            self.lbl_zh.configure(text="")
            self.lbl_orig.configure(text="")
            return
        self.lbl_zh.configure(text=zh)
        self.lbl_orig.configure(text=orig)
        if orig:
            self.lbl_orig.pack(fill="x", padx=18, pady=(2, 10))
        else:
            self.lbl_orig.pack_forget()
        self._last_update = time.time()
        # 根据内容自适应高度
        self.win.update_idletasks()
        w = getattr(self, "width", 1200)
        h = max(60, self.frame.winfo_reqheight())
        self.win.geometry(f"{w}x{h}")
        if not self.visible:
            self.show()

    def show(self):
        self.visible = True
        self.win.deiconify()
        self.win.attributes("-topmost", True)

    def hide(self):
        self.visible = False
        self.win.withdraw()

    def toggle(self):
        self.hide() if self.visible else self.show()

    def change_font(self, delta: int):
        self.font_size = max(14, min(60, self.font_size + delta))
        self.zh_font.configure(size=self.font_size)
        self.orig_font.configure(size=max(12, int(self.font_size * 0.6)))
        self.update_idletasks_and_resize()
        if self.on_font_change:
            self.on_font_change(self.font_size)

    def update_idletasks_and_resize(self):
        self.win.update_idletasks()
        h = max(60, self.frame.winfo_reqheight())
        self.win.geometry(f"{getattr(self, 'width', 1200)}x{h}")

    def toggle_original(self):
        self.show_original = not self.show_original
        if not self.show_original:
            self.lbl_orig.configure(text="")
            self.lbl_orig.pack_forget()
            self.update_idletasks_and_resize()

    def toggle_lock(self):
        self.locked = not self.locked
        self._apply_styles()
        return self.locked

    def _tick_idle(self):
        # 长时间没有新台词就清空，避免旧字幕一直挂在屏幕上
        if self.visible and self.lbl_zh.cget("text") and time.time() - self._last_update > 8.0:
            self.lbl_zh.configure(text="")
            self.lbl_orig.configure(text="")
        self.win.after(1000, self._tick_idle)
