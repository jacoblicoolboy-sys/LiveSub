# -*- coding: utf-8 -*-
"""流式语音识别：把连续的音频喂给 Whisper，边听边出字幕。

思路：
- 采集到的音频持续追加到缓冲区；
- 每 0.3 秒把"还没上屏的那一段"（最多 max_window 秒）送进 Whisper；
- Whisper 给出带时间戳的句子，结束时间已经过去 commit_lag 秒的句子就"落定"上屏；
- 还没说完的部分作为"临时字幕"显示，说完后会被正式行替换。
"""
from __future__ import annotations

import difflib
import os
import re
import threading
import time

import numpy as np

from config import MODELS_DIR

LANG_NAME = {
    "ja": "日语", "en": "英语", "ko": "韩语", "zh": "中文", "fr": "法语",
    "de": "德语", "es": "西班牙语", "it": "意大利语", "ru": "俄语", "th": "泰语",
}

INITIAL_PROMPTS = {
    "ja": "これは映画のセリフです。",
    "en": "This is dialogue from a movie.",
}


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


_SENT_END = re.compile(r"[^。！？!?；;.\n]*[。！？!?；;.]+|[^。！？!?；;.\n]+$")


def _split_long(text: str, a: int, b: int, min_len: int = 22):
    """把一长句按标点切成几条，并按字符数分配时间，避免一条字幕太长。"""
    text = text.strip()
    if len(text) <= min_len * 1.6:
        return [(a, b, text)]
    parts = [m.group(0).strip() for m in _SENT_END.finditer(text)]
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return [(a, b, text)]
    total = sum(len(p) for p in parts) or 1
    out, cur = [], a
    for p in parts:
        span = int((b - a) * len(p) / total)
        out.append((cur, cur + span, p))
        cur += span
    out[-1] = (out[-1][0], b, out[-1][2])
    return out


def _enable_cuda_dlls():
    """把 pip 安装的 cuBLAS / cuDNN 目录加进 DLL 搜索路径，让 GPU 推理可用。"""
    try:
        import glob
        import nvidia  # 由 nvidia-cublas-cu12 / nvidia-cudnn-cu12 提供
        base = os.path.dirname(os.path.dirname(nvidia.__file__))
        dirs = []
        for pkg in ("cublas", "cudnn", "cuda_nvrtc"):
            dirs += glob.glob(os.path.join(base, "nvidia", pkg, "bin"))
        for d in dirs:
            try:
                os.add_dll_directory(d)
            except Exception:
                pass
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
    except Exception:
        pass


def _cuda_ready() -> bool:
    """粗略判断 CUDA 运行库在不在，避免每次都走一遍注定失败的 GPU 加载。"""
    try:
        import glob
        import nvidia
        base = os.path.dirname(os.path.dirname(nvidia.__file__))
        has_blas = bool(glob.glob(os.path.join(base, "nvidia", "cublas", "bin", "cublas64_12.dll")))
        has_cudnn = bool(glob.glob(os.path.join(base, "nvidia", "cudnn", "bin", "cudnn_ops64_9.dll")))
        return has_blas and has_cudnn
    except Exception:
        return False


def load_model(model_size: str, device: str = "auto", log=None):
    """加载 faster-whisper 模型，返回 (model, 实际设备说明)。"""
    _enable_cuda_dlls()
    from faster_whisper import WhisperModel

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    candidates: list[tuple[str, str]] = []
    if device in ("auto", "cuda"):
        if device == "cuda" or _cuda_ready():
            candidates.append(("cuda", "float16"))
            candidates.append(("cuda", "int8_float16"))
        elif log:
            log("未检测到 CUDA 运行库，使用 CPU（体积小、速度够用）")
    if device in ("auto", "cpu"):
        candidates.append(("cpu", "int8"))

    last_err = None
    for dev, ctype in candidates:
        try:
            if log:
                log(f"正在加载模型 {model_size}（{dev}/{ctype}）…")
            model = WhisperModel(
                model_size,
                device=dev,
                compute_type=ctype,
                download_root=str(MODELS_DIR),
                cpu_threads=max(4, min(12, os.cpu_count() or 8)),
                num_workers=1,
            )
            # 真跑一次静音，确认这套后端真的能用（GPU 常常是"能加载但缺 DLL"）
            if dev == "cuda":
                segs, _ = model.transcribe(np.zeros(16000, dtype=np.float32), language="en", beam_size=1)
                list(segs)
            return model, f"{dev}/{ctype}"
        except Exception as e:  # GPU 缺库、显存不足等都会走到这里
            last_err = e
            if log:
                log(f"{dev} 不可用：{str(e)[:120]}")
            continue
    raise RuntimeError(f"模型加载失败：{last_err}")


class StreamingASR(threading.Thread):
    def __init__(self, model, cfg: dict, on_commit, on_partial, on_status=None):
        super().__init__(daemon=True, name="StreamingASR")
        self.model = model
        self.sr = int(cfg.get("samplerate", 16000))
        self.language = None if cfg.get("source_lang", "auto") == "auto" else cfg["source_lang"]
        self.max_window = float(cfg.get("max_window", 9.0))
        self.commit_lag = float(cfg.get("commit_lag", 1.0))
        self.vad_threshold = float(cfg.get("vad_threshold", 0.0045))
        self.on_commit = on_commit
        self.on_partial = on_partial
        self.on_status = on_status

        self._lock = threading.Lock()
        self._buf = np.zeros(0, dtype=np.float32)
        self._buf_start = 0          # self._buf[0] 对应的全局采样点序号
        self._total = 0              # 已收到的采样点总数
        self._commit_pos = 0         # 已上屏到的全局采样点
        self._last_run_total = 0     # 上次跑识别的采样点位置
        self._pending = ("", 0, 0)   # 还没上屏的临时句（文本, 起点, 终点）
        self._stop_evt = threading.Event()
        self.last_cost = 0.0

        self.last_emitted = ""
        self.locked_lang: str | None = self.language
        self._lang_votes: dict[str, int] = {}
        self.last_voice_time = 0.0
        self.is_busy = False

    # ---------- 外部接口 ----------
    def feed(self, chunk: np.ndarray):
        with self._lock:
            self._buf = np.concatenate([self._buf, chunk.astype(np.float32, copy=False)])
            self._total += chunk.size

    def stop(self):
        self._stop_evt.set()

    def reset(self):
        with self._lock:
            self._buf = np.zeros(0, dtype=np.float32)
            self._buf_start = 0
            self._total = 0
            self._commit_pos = 0
        self.last_emitted = ""
        self._lang_votes.clear()

    # ---------- 主循环 ----------
    def run(self):
        fails = 0
        while not self._stop_evt.is_set():
            try:
                self._step()
                fails = 0
            except Exception as e:
                fails += 1
                if self.on_status:
                    self.on_status(f"识别出错：{str(e)[:100]}")
                if fails >= 5:
                    if self.on_status:
                        self.on_status(f"识别连续失败，已停止：{str(e)[:100]}")
                    break
                time.sleep(0.5)
            self._stop_evt.wait(0.28)
        if self.on_status:
            self.on_status("已停止")

    def _step(self):
        sr = self.sr
        with self._lock:
            total = self._total
            buf = self._buf
            buf_start = self._buf_start

        window_start = max(self._commit_pos, total - int(self.max_window * sr), buf_start)
        if total - window_start < int(0.6 * sr):
            return
        # 控制算力：最多每 0.5 秒音频跑一次识别
        if total - self._last_run_total < int(0.5 * sr):
            return
        self._last_run_total = total
        audio = buf[window_start - buf_start:].copy()
        if audio.size < int(0.6 * sr):
            return

        rms_win = float(np.sqrt(np.mean(np.square(audio))))
        if rms_win < self.vad_threshold:
            # 整段静音：先把还没上屏的尾巴补上，再清空，避免最后半句丢掉
            pend_text, pend_a, pend_b = self._pending
            if pend_text:
                self._commit(pend_text, pend_a, pend_b)
                self._pending = ("", 0, 0)
                if self.on_partial:
                    self.on_partial("")
            with self._lock:
                cur = self._total
                self._buf = np.zeros(0, dtype=np.float32)
                self._buf_start = cur
            self._commit_pos = cur
            self._last_run_total = cur
            if self.on_status:
                self.on_status("等待声音…")
            return
        self.last_voice_time = time.time()

        lang = self.locked_lang
        prompt = INITIAL_PROMPTS.get(lang or "", None)
        self.is_busy = True
        t0 = time.time()
        segments, info = self.model.transcribe(
            audio,
            language=lang,
            task="transcribe",
            beam_size=1,
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=False,
            without_timestamps=False,
            word_timestamps=False,
            initial_prompt=prompt,
        )
        segs = list(segments)          # 生成器，必须消费掉
        self.is_busy = False
        cost = time.time() - t0

        # 自动语言：连续两次识别到同一语言且置信度高，就锁定，避免逐句乱跳
        if self.locked_lang is None and info is not None:
            det = getattr(info, "language", None)
            prob = getattr(info, "language_probability", 0.0) or 0.0
            if det and audio.size > 2 * sr and prob > 0.75:
                self._lang_votes[det] = self._lang_votes.get(det, 0) + 1
                if self._lang_votes[det] >= 2:
                    self.locked_lang = det
                    if self.on_status:
                        self.on_status(f"识别语言：{LANG_NAME.get(det, det)}（识别耗时 {cost:.1f}s）")
        self.last_cost = cost

        commit_limit = self._total - int(self.commit_lag * sr)
        commits, partial = [], ""
        for s in segs:
            text = (s.text or "").strip()
            if not text:
                continue
            # 过滤噪声/音乐产生的幻觉
            if getattr(s, "no_speech_prob", 0) > 0.75 and getattr(s, "avg_logprob", 0) < -1.0:
                continue
            a = window_start + int(s.start * sr)
            b = window_start + int(s.end * sr)
            if b <= commit_limit and b > self._commit_pos + int(0.12 * sr):
                commits.append((a, b, text))
            else:
                partial = (partial + " " + text).strip()

        # 长时间不停顿的台词，强行落定，避免字幕卡住
        if not commits and partial and (self._total - self._commit_pos) > (self.max_window - 1.2) * sr and segs:
            last = None
            for s in segs:
                if (s.text or "").strip():
                    last = s
            if last is not None:
                commits.append((window_start, window_start + int(last.end * sr), (last.text or "").strip()))
                partial = ""

        if commits:
            for a, b, text in commits:
                self._commit(text, a, b)

        # 回收已经上屏的音频，只留一点余量给上下文
        keep_from = max(0, self._commit_pos - int(0.3 * sr))
        with self._lock:
            drop = keep_from - self._buf_start
            if drop > self.sr * 3:
                self._buf = self._buf[drop:]
                self._buf_start = keep_from

        if partial:
            self._pending = (partial, window_start, self._total)
            self.on_partial(partial)
        elif commits:
            self._pending = ("", 0, 0)
            self.on_partial("")

    def _commit(self, text: str, a: int, b: int):
        """上屏一句话：去重、按标点拆成合适长度，再回调。"""
        text = (text or "").strip()
        if not text:
            return
        if self.last_emitted and _ratio(text, self.last_emitted) > 0.86:
            self._commit_pos = max(self._commit_pos, b)
            return
        for pa, pb, piece in _split_long(text, a, b):
            if not piece.strip():
                continue
            if self.last_emitted and _ratio(piece, self.last_emitted) > 0.9:
                continue
            self.last_emitted = piece
            self._commit_pos = max(self._commit_pos, pb)
            self.on_commit(piece, pa / self.sr, pb / self.sr)
