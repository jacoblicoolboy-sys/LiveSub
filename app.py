# -*- coding: utf-8 -*-
"""实时字幕主程序（界面 + 调度）。

流程：系统声音采集 → Whisper 流式识别 → 翻译 → 悬浮字幕窗
"""
from __future__ import annotations

import ctypes
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import config as cfgmod
from asr import LANG_NAME, StreamingASR, load_model
from audio_capture import LoopbackCapture, list_devices
from overlay import SubtitleOverlay
from translate import Translator

BG = "#14161A"
BG2 = "#1C1F26"
FG = "#E8ECF2"
FG_DIM = "#8A94A6"
ACCENT = "#3B82F6"

LANGS = [("自动识别", "auto"), ("日语", "ja"), ("英语", "en"), ("韩语", "ko"), ("中文", "zh")]
MODELS = [("tiny 极快·粗糙", "tiny"), ("base 快速", "base"),
          ("small 推荐·均衡", "small"), ("medium 准确·较慢", "medium")]
ENGINES = [("自动（推荐）", "auto"), ("大模型（需配置Key）", "llm"), ("有道", "youdao"),
           ("必应", "bing"), ("阿里", "alibaba"), ("只看原文", "none")]


def _dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = cfgmod.load_config()
        self.events: queue.Queue = queue.Queue()
        self.trans_queue: queue.Queue = queue.Queue()

        self.capture: LoopbackCapture | None = None
        self.asr: StreamingASR | None = None
        self.model = None
        self.model_desc = ""
        self.translator = Translator(self.cfg, log=lambda m: self.events.put(("log", m)))
        self.running = False
        self.loading = False
        self._loading_t0 = 0.0

        self.session_start = time.time()
        self.lines: list[dict] = []      # 已落定的字幕，用于导出 SRT
        self.cur_idx = -1
        self._mark_of: dict[int, str] = {}
        self._hist_seq = 0
        self._pending_partial = ""

        self._build_ui()
        self.overlay = SubtitleOverlay(root, self.cfg, on_font_change=self._font_changed)

        threading.Thread(target=self._trans_worker, daemon=True, name="TransWorker").start()
        threading.Thread(target=self.translator.warmup, daemon=True, name="TransWarmup").start()
        self.root.after(60, self._pump)

    # ================= UI =================
    def _build_ui(self):
        r = self.root
        r.title("实时字幕 LiveSub")
        r.configure(bg=BG)
        r.geometry("960x640")
        r.minsize(820, 560)
        r.option_add("*Font", ("Microsoft YaHei UI", 10))
        r.option_add("*TCombobox*Listbox.background", BG2)
        r.option_add("*TCombobox*Listbox.foreground", FG)
        r.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        r.option_add("*TCombobox*Listbox.selectForeground", "white")

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TCombobox",
                        fieldbackground=BG2, background=BG2, foreground=FG,
                        arrowcolor=FG, bordercolor="#2E3442", lightcolor=BG2, darkcolor=BG2,
                        selectbackground=BG2, selectforeground=FG, padding=4)
        # readonly 状态下必须单独指定，否则文字会和背景同色"消失"
        style.map("TCombobox",
                  fieldbackground=[("readonly", BG2), ("disabled", BG2)],
                  foreground=[("readonly", FG), ("disabled", FG_DIM)],
                  selectbackground=[("readonly", BG2)],
                  selectforeground=[("readonly", FG)],
                  background=[("readonly", BG2), ("active", "#2A3040")])
        style.configure("TButton", background=BG2, foreground=FG, borderwidth=0,
                        focusthickness=0, padding=(12, 7), font=("Microsoft YaHei UI", 10))
        style.map("TButton", background=[("active", "#2A3040"), ("pressed", "#333A4A")])
        style.configure("Accent.TButton", background=ACCENT, foreground="white",
                        font=("Microsoft YaHei UI", 10, "bold"))
        style.map("Accent.TButton", background=[("active", "#2563EB"), ("pressed", "#1D4ED8")])
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=FG)

        def label(parent, text, dim=True):
            return tk.Label(parent, text=text, bg=BG, fg=FG_DIM if dim else FG,
                            font=("Microsoft YaHei UI", 9))

        # ---- 参数区 ----
        top = tk.Frame(r, bg=BG)
        top.pack(fill="x", padx=18, pady=(16, 0))
        top.columnconfigure(1, weight=1)

        label(top, "音频来源").grid(row=0, column=0, sticky="w", pady=5)
        self.var_dev = tk.StringVar()
        self.cmb_dev = ttk.Combobox(top, textvariable=self.var_dev, state="readonly")
        self.cmb_dev.grid(row=0, column=1, columnspan=3, sticky="we", padx=(10, 10), pady=5)
        ttk.Button(top, text="刷新", width=6, command=self._refresh_devices).grid(row=0, column=4, sticky="e")

        label(top, "源语言").grid(row=1, column=0, sticky="w", pady=5)
        lang_name = dict((code, name) for name, code in LANGS).get(self.cfg["source_lang"], "自动识别")
        self.var_lang = tk.StringVar(value=lang_name)
        ttk.Combobox(top, textvariable=self.var_lang, width=12, state="readonly",
                     values=[n for n, _ in LANGS]).grid(row=1, column=1, sticky="w", padx=(10, 10), pady=5)

        label(top, "模型").grid(row=1, column=2, sticky="w", pady=5)
        model_name = dict((code, name) for name, code in MODELS).get(self.cfg["model_size"], "base 快速")
        self.var_model = tk.StringVar(value=model_name)
        ttk.Combobox(top, textvariable=self.var_model, width=18, state="readonly",
                     values=[n for n, _ in MODELS]).grid(row=1, column=3, sticky="w", padx=(10, 10), pady=5)
        ttk.Button(top, text="翻译设置", width=9, command=self._open_settings).grid(row=1, column=4, sticky="e")

        label(top, "翻译").grid(row=2, column=0, sticky="w", pady=5)
        engine_name = dict((code, name) for name, code in ENGINES).get(self.cfg["translator"], "自动（推荐）")
        self.var_engine = tk.StringVar(value=engine_name)
        ttk.Combobox(top, textvariable=self.var_engine, width=24, state="readonly",
                     values=[n for n, _ in ENGINES]).grid(row=2, column=1, columnspan=2, sticky="w",
                                                          padx=(10, 10), pady=5)

        # ---- 按钮区 ----
        bar = tk.Frame(r, bg=BG)
        bar.pack(fill="x", padx=18, pady=(14, 4))
        self.btn_start = ttk.Button(bar, text="▶ 开始监听", style="Accent.TButton", command=self.toggle_run)
        self.btn_start.pack(side="left")
        ttk.Button(bar, text="字幕窗", command=lambda: self.overlay.toggle()).pack(side="left", padx=8)
        self.btn_lock = ttk.Button(bar, text="锁定字幕窗", command=self._toggle_lock)
        self.btn_lock.pack(side="left")
        ttk.Button(bar, text="保存字幕", command=self._save_srt).pack(side="left", padx=8)
        ttk.Button(bar, text="清空", command=self._clear).pack(side="left")

        # ---- 状态行 ----
        stat = tk.Frame(r, bg=BG)
        stat.pack(fill="x", padx=18, pady=(6, 0))
        self.lbl_status = tk.Label(stat, text="就绲 · 选好音频来源后点「开始监听」", bg=BG, fg=FG_DIM,
                                   anchor="w", font=("Microsoft YaHei UI", 9))
        self.lbl_status.pack(side="left")
        self.lbl_level = tk.Label(stat, text="▁▁▁▁▁▁▁▁", bg=BG, fg=ACCENT,
                                  font=("Consolas", 11))
        self.lbl_level.pack(side="right")

        # ---- 临时字幕 ----
        pv = tk.Frame(r, bg=BG2, highlightthickness=1, highlightbackground="#252A36")
        pv.pack(fill="x", padx=18, pady=(10, 8))
        tk.Label(pv, text="识别中（未定稿）", bg=BG2, fg="#5F6B80",
                 font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=12, pady=(8, 0))
        self.lbl_partial = tk.Label(pv, text="—", bg=BG2, fg=FG_DIM, anchor="w", height=2,
                                    justify="left", wraplength=880, font=("Microsoft YaHei UI", 11))
        self.lbl_partial.pack(fill="x", padx=12, pady=(2, 8))

        # ---- 历史 ----
        hist = tk.Frame(r, bg=BG)
        hist.pack(fill="both", expand=True, padx=18, pady=(0, 6))
        self.txt = tk.Text(hist, bg=BG2, fg=FG, insertbackground=FG, relief="flat",
                           font=("Microsoft YaHei UI", 11), wrap="word", padx=12, pady=8,
                           borderwidth=0, highlightthickness=1, highlightbackground="#252A36")
        self.txt.pack(fill="both", expand=True)
        self.txt.tag_configure("zh", foreground="#FFFFFF", font=("Microsoft YaHei UI", 12, "bold"),
                               spacing1=4)
        self.txt.tag_configure("orig", foreground=FG_DIM, font=("Microsoft YaHei UI", 10),
                               spacing3=6)
        self.txt.configure(state="disabled")

        tk.Label(r, text="提示：播放器用「窗口化」或「无边框全屏」，独占全屏下悬浮字幕会被盖住。字幕条可拖动，右键有菜单。",
                 bg=BG, fg="#5F6B80", anchor="w", font=("Microsoft YaHei UI", 9)).pack(
            fill="x", padx=18, pady=(0, 12))

        self._refresh_devices()

        # 按实际内容高度撑开窗口（高 DPI 缩放下字体更大，固定高度会裁掉内容）
        r.update_idletasks()
        need_h = r.winfo_reqheight()
        max_h = int(r.winfo_screenheight() * 0.86)
        r.geometry(f"960x{max(640, min(need_h, max_h))}")

    # ================= 设备 =================
    def _refresh_devices(self):
        try:
            devs = list_devices()
        except Exception as e:
            devs = []
            self._set_status(f"枚举设备失败：{e}")
        self._devs = devs
        labels = []
        for d in devs:
            prefix = "[系统声音] " if d["loopback"] else "[麦克风]   "
            labels.append(prefix + d["name"])
        self.cmb_dev["values"] = labels
        if labels:
            idx = 0
            for i, d in enumerate(devs):
                if self.cfg.get("device_name") and self.cfg["device_name"] in (d["id"], d["name"], d["raw_name"]):
                    idx = i
                    break
            self.cmb_dev.current(idx)

    def _current_device(self) -> dict | None:
        i = self.cmb_dev.current()
        if i < 0 or i >= len(getattr(self, "_devs", [])):
            return self._devs[0] if getattr(self, "_devs", []) else None
        return self._devs[i]

    # ================= 运行控制 =================
    def toggle_run(self):
        if self.running:
            self.stop()
        else:
            self.start()

    def start(self):
        if self.loading:
            return
        dev = self._current_device()
        if dev is None:
            messagebox.showerror("没有设备", "没找到可用的音频设备，请确认扬声器正常工作。")
            return

        self.cfg["device_name"] = dev["id"]
        self.cfg["source_lang"] = dict(zip([n for n, _ in LANGS], [v for _, v in LANGS])).get(self.var_lang.get(), "auto")
        self.cfg["model_size"] = dict(zip([n for n, _ in MODELS], [v for _, v in MODELS])).get(self.var_model.get(), "small")
        self.cfg["translator"] = dict(zip([n for n, _ in ENGINES], [v for _, v in ENGINES])).get(self.var_engine.get(), "auto")
        cfgmod.save_config(self.cfg)
        self.translator.update_config(self.cfg)

        self.loading = True
        self._loading_t0 = time.time()
        self.btn_start.configure(text="加载模型…", state="disabled")
        self._set_status(f"正在加载模型 {self.cfg['model_size']}，首次使用需要下载（约几百 MB）…")

        def boot():
            try:
                model, desc = load_model(self.cfg["model_size"], self.cfg.get("asr_device", "auto"),
                                         log=lambda m: self.events.put(("log", m)))
                self.model, self.model_desc = model, desc
                self.events.put(("model_ready", None))
            except Exception as e:
                self.events.put(("error", f"模型加载失败：{e}"))

        threading.Thread(target=boot, daemon=True, name="ModelBoot").start()

    def _really_start(self):
        dev = self._current_device()
        self.asr = StreamingASR(
            self.model, self.cfg,
            on_commit=lambda text, a, b: self.events.put(("commit", (text, a, b))),
            on_partial=lambda text: self.events.put(("partial", text)),
            on_status=lambda s: self.events.put(("status", s)),
        )
        self.capture = LoopbackCapture(
            dev["id"] if dev else "", int(self.cfg["samplerate"]),
            on_audio=self.asr.feed,
            on_error=lambda msg, fatal=True: self.events.put(("error", msg)),
        )
        self.running = True
        self.loading = False
        self._loading_t0 = 0.0
        self.btn_start.configure(text="■ 停止监听", state="normal")
        self.asr.start()
        self.capture.start()
        self.overlay.show()
        self._set_status(f"监听中 · {dev['name'] if dev else ''} · {self.model_desc}")

    def stop(self):
        if self.capture:
            self.capture.stop()
        if self.asr:
            self.asr.stop()
        self.capture, self.asr = None, None
        self.running = False
        self.btn_start.configure(text="▶ 开始监听", state="normal")
        self._set_status("已停止")

    # ================= 翻译线程 =================
    def _trans_worker(self):
        while True:
            job = self.trans_queue.get()
            if job is None:
                continue
            # 台词太密的时候丢掉积压的旧句，优先保证"最新这句"及时翻出来
            while self.trans_queue.qsize() > 3:
                try:
                    job = self.trans_queue.get_nowait()
                except queue.Empty:
                    break
            idx, text, lang, ctx = job
            try:
                zh = self.translator.translate(text, lang, ctx)
            except Exception:
                zh = ""
            self.events.put(("tr_done", (idx, zh)))

    # ================= 事件循环 =================
    def _pump(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                self._handle(kind, payload)
        except queue.Empty:
            pass
        self._update_level()
        self.root.after(60, self._pump)

    def _update_level(self):
        if self.capture:
            lv = max(0.0, min(1.0, self.capture.level))
            n = int(lv * 8)
            self.lbl_level.configure(text="█" * n + "▁" * (8 - n))
        else:
            self.lbl_level.configure(text="▁" * 8)
        if self.loading and self._loading_t0:
            sec = int(time.time() - self._loading_t0)
            self.lbl_status.configure(text=f"正在加载/下载模型 {self.cfg['model_size']}… 已用 {sec} 秒（首次下载几百 MB，请耐心等）")

    def _handle(self, kind, payload):
        if kind == "model_ready":
            self._really_start()
        elif kind == "error":
            self.loading = False
            self.btn_start.configure(text="▶ 开始监听", state="normal")
            self._set_status(str(payload))
            if self.running:
                self.stop()
        elif kind == "status":
            self._set_status(str(payload))
        elif kind == "log":
            self._set_status(str(payload))
        elif kind == "partial":
            self._show_partial(str(payload))
        elif kind == "commit":
            text, a, b = payload
            self._on_commit(text, a, b)
        elif kind == "tr_done":
            idx, zh = payload
            self._on_translated(idx, zh)

    # ================= 字幕处理 =================
    def _on_commit(self, text: str, a: float, b: float):
        now = time.time()
        idx = len(self.lines)
        self.lines.append({"t0": a, "t1": max(b, a + 0.6), "orig": text, "zh": "", "wall": now})
        self.cur_idx = idx

        self._append_history(idx, text)
        if self.cfg.get("translator") == "none":
            self.overlay.update_text(text, "")
        else:
            self.overlay.update_pending(text)    # 先上原文，译文到了再替换
        self._show_partial("")

        lang = self.asr.locked_lang if self.asr else None
        ctx = [l["orig"] for l in self.lines[-3:-1]]
        if self.cfg.get("translator") != "none":
            self.trans_queue.put((idx, text, lang, ctx))

    def _on_translated(self, idx: int, zh: str):
        if idx >= len(self.lines):
            return
        self.lines[idx]["zh"] = zh
        if zh:
            self._rewrite_history_line(idx, zh)
            # 只有当这条还是"最新一条"时才更新悬浮窗，避免旧译文覆盖新字幕
            if idx == self.cur_idx:
                self.overlay.update_text(zh, self.lines[idx]["orig"])

    def _show_partial(self, text: str):
        self._pending_partial = text
        self.lbl_partial.configure(text=text or "…", fg="#C8D2E0" if text else FG_DIM)
        if self.cfg.get("show_live", True):
            self.overlay.update_live(text)

    def _append_history(self, idx: int, orig: str):
        self.txt.configure(state="normal")
        name = f"h{self._hist_seq}"
        self._hist_seq += 1
        self.txt.insert("end", f"· {orig}\n", "orig")
        self.txt.mark_set(name, "end-2l")      # 标记在刚插入这一行的行首，译文插它前面
        self._mark_of[idx] = name
        self.txt.see("end")
        self.txt.configure(state="disabled")

    def _rewrite_history_line(self, idx: int, zh: str):
        """把译文插到对应原文那一行的上方。"""
        self.txt.configure(state="normal")
        name = self._mark_of.get(idx)
        if name:
            self.txt.insert(name, zh + "\n", "zh")
        else:
            self.txt.insert("end", zh + "\n", "zh")
        self.txt.see("end")
        self.txt.configure(state="disabled")

    # ================= 其它按钮 =================
    def _toggle_lock(self):
        locked = self.overlay.toggle_lock()
        self.btn_lock.configure(text="解锁字幕窗" if locked else "锁定字幕窗")
        self.cfg["overlay_locked"] = locked
        cfgmod.save_config(self.cfg)
        self._set_status("字幕窗已锁定（鼠标穿透，用此按钮解锁）" if locked else "字幕窗已解锁")

    def _font_changed(self, size: int):
        self.cfg["font_size"] = size
        cfgmod.save_config(self.cfg)

    def _clear(self):
        self.lines.clear()
        self.cur_idx = -1
        self.txt.configure(state="normal")
        for name in self._mark_of.values():
            try:
                self.txt.mark_unset(name)
            except Exception:
                pass
        self._mark_of.clear()
        self.txt.delete("1.0", "end")
        self.txt.configure(state="disabled")
        self.overlay.update_text("", "")
        self.session_start = time.time()

    def _save_srt(self):
        if not self.lines:
            messagebox.showinfo("没有字幕", "还没有识别到任何台词。")
            return
        path = filedialog.asksaveasfilename(
            title="保存字幕", defaultextension=".srt",
            initialfile=f"字幕_{time.strftime('%m%d_%H%M')}.srt",
            filetypes=[("SRT 字幕", "*.srt")],
        )
        if not path:
            return
        with open(path, "w", encoding="utf-8") as f:
            for i, line in enumerate(self.lines, 1):
                f.write(f"{i}\n{_ts(line['t0'])} --> {_ts(line['t1'])}\n")
                f.write((line["zh"] or line["orig"]) + "\n")
                if line["zh"]:
                    f.write(line["orig"] + "\n")
                f.write("\n")
        self._set_status(f"已保存：{path}")

    def _set_status(self, text: str):
        self.lbl_status.configure(text=text[:160])

    # ================= 设置窗 =================
    def _open_settings(self):
        win = tk.Toplevel(self.root)
        win.title("翻译与识别设置")
        win.configure(bg=BG)
        win.geometry("520x460")
        win.transient(self.root)

        def row(label, var, show=""):
            f = tk.Frame(win, bg=BG)
            f.pack(fill="x", padx=16, pady=6)
            tk.Label(f, text=label, bg=BG, fg=FG_DIM, width=14, anchor="w").pack(side="left")
            e = tk.Entry(f, textvariable=var, bg=BG2, fg=FG, insertbackground=FG,
                         relief="flat", show=show)
            e.pack(side="left", fill="x", expand=True, ipady=4)
            return e

        v_base = tk.StringVar(value=self.cfg["llm_base_url"])
        v_key = tk.StringVar(value=self.cfg["llm_api_key"])
        v_model = tk.StringVar(value=self.cfg["llm_model"])
        v_lag = tk.StringVar(value=str(self.cfg["commit_lag"]))
        v_op = tk.StringVar(value=str(self.cfg["overlay_opacity"]))
        v_vad = tk.StringVar(value=str(self.cfg["vad_threshold"]))
        v_dev = tk.StringVar(value=self.cfg.get("asr_device", "auto"))

        tk.Label(win, text="大模型翻译（OpenAI 兼容接口）", bg=BG, fg=FG,
                 font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=16, pady=(14, 2))
        row("接口地址", v_base)
        row("API Key", v_key, show="*")
        row("模型名", v_model)

        tk.Label(win, text="识别与显示", bg=BG, fg=FG,
                 font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=16, pady=(14, 2))
        row("上屏延迟(秒)", v_lag)
        row("字幕透明度", v_op)
        row("静音阈值", v_vad)
        f = tk.Frame(win, bg=BG)
        f.pack(fill="x", padx=16, pady=6)
        tk.Label(f, text="计算设备", bg=BG, fg=FG_DIM, width=14, anchor="w").pack(side="left")
        cb = ttk.Combobox(f, textvariable=v_dev, values=["auto", "cuda", "cpu"], state="readonly", width=12)
        cb.pack(side="left")

        def apply():
            self.cfg["llm_base_url"] = v_base.get().strip()
            self.cfg["llm_api_key"] = v_key.get().strip()
            self.cfg["llm_model"] = v_model.get().strip()
            try:
                self.cfg["commit_lag"] = max(0.4, min(4.0, float(v_lag.get())))
            except ValueError:
                pass
            try:
                self.cfg["overlay_opacity"] = max(0.2, min(1.0, float(v_op.get())))
            except ValueError:
                pass
            try:
                self.cfg["vad_threshold"] = max(0.001, min(0.05, float(v_vad.get())))
            except ValueError:
                pass
            self.cfg["asr_device"] = v_dev.get()
            cfgmod.save_config(self.cfg)
            self.translator.update_config(self.cfg)
            self.overlay.win.attributes("-alpha", self.cfg["overlay_opacity"])

        def save():
            apply()
            self._set_status("设置已保存（识别参数需重新开始监听才生效）")
            win.destroy()

        ttk.Button(win, text="保存", style="Accent.TButton", command=save).pack(pady=(6, 2))

        lbl_test = tk.Label(win, text="", bg=BG, fg=FG_DIM, wraplength=470, justify="left")
        lbl_test.pack(fill="x", padx=16, pady=(0, 6))

        def test_translate():
            apply()
            lbl_test.configure(text="正在测试…")
            def run():
                zh = self.translator.translate("I never thought I'd see you again.", "en", [])
                msg = f"引擎：{self.translator.last_engine or '无'}  →  {zh or '全部失败，请检查网络或填 Key'}"
                self.root.after(0, lambda: lbl_test.configure(text=msg))
            threading.Thread(target=run, daemon=True).start()

        ttk.Button(win, text="测试翻译效果", command=test_translate).pack(pady=(0, 12))


def _ts(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = int(sec % 60)
    ms = int((sec - int(sec)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def main():
    _dpi_aware()
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
