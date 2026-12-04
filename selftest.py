# -*- coding: utf-8 -*-
"""自检脚本：确认环境是否正常（声卡、模型、翻译、字幕窗）。

用法：
    .venv\Scripts\python.exe selftest.py
    .venv\Scripts\python.exe selftest.py --wav 某个音频.wav --lang ja
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np


def test_imports():
    import faster_whisper, soundcard, requests  # noqa: F401
    print("[1/4] 依赖导入正常")
    print("      faster-whisper", faster_whisper.__version__)


def test_devices():
    from audio_capture import list_devices
    devs = list_devices()
    print(f"[2/4] 找到 {len(devs)} 个音频设备")
    for d in devs[:8]:
        print("      ", "系统声音" if d["loopback"] else "麦克风  ", d["name"])
    return devs


def test_capture(devs, seconds=3.0):
    from audio_capture import LoopbackCapture
    if not devs:
        print("[!] 没有设备可测")
        return
    dev = devs[0]
    chunks = []
    cap = LoopbackCapture(dev["id"], 16000, on_audio=lambda c: chunks.append(c))
    cap.start()
    time.sleep(seconds)
    cap.stop()
    cap.join(timeout=2)
    if not chunks:
        print("[3/4] 采集失败：没有收到音频数据")
        return
    audio = np.concatenate(chunks)
    rms = float(np.sqrt(np.mean(np.square(audio))))
    peak = float(np.max(np.abs(audio)))
    print(f"[3/4] 采集正常：{audio.size/16000:.1f}s，RMS={rms:.4f}，峰值={peak:.3f}")
    if peak < 0.001:
        print("      提示：现在电脑没在放声音，所以接近静音，这是正常的")


def test_translate(text="I never thought I'd see you again.", lang="en"):
    from translate import Translator
    t = Translator({"translator": "auto", "target_lang": "zh-CN"})
    out = t.translate(text, lang, [])
    print(f"[4/4] 翻译测试：{text}  ->  {out or '失败'}")


def test_asr(wav=None, model_size="base", lang=None):
    from asr import load_model
    from config import load_config
    cfg = load_config()
    model, desc = load_model(model_size, cfg.get("asr_device", "auto"), log=print)
    print("模型就绪：", desc)
    if not wav:
        print("（未提供 wav，跳过识别测试）")
        return
    import wave
    with wave.open(wav, "rb") as w:
        sr = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        if w.getnchannels() > 1:
            data = data.reshape(-1, w.getnchannels()).mean(axis=1)
    if sr != 16000:
        # 简单线性重采样
        idx = np.linspace(0, len(data) - 1, int(len(data) * 16000 / sr))
        data = np.interp(idx, np.arange(len(data)), data).astype(np.float32)
    t0 = time.time()
    segs, info = model.transcribe(data, language=lang, beam_size=1, vad_filter=False)
    text = " ".join(s.text.strip() for s in segs)
    print(f"识别耗时 {time.time()-t0:.2f}s，语种 {info.language}({info.language_probability:.2f})")
    print("识别结果：", text)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", default=None)
    ap.add_argument("--lang", default=None)
    ap.add_argument("--model", default="base")
    args = ap.parse_args()
    test_imports()
    devs = test_devices()
    test_capture(devs)
    test_translate()
    test_asr(args.wav, args.model, args.lang)
