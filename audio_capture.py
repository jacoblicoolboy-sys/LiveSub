# -*- coding: utf-8 -*-
"""系统声音（扬声器回环）采集。

Windows 上通过 WASAPI loopback 抓取"电脑正在播放的声音"，
不需要虚拟声卡，也不需要打开"立体声混音"。
"""
from __future__ import annotations

import threading
import time

import numpy as np
import soundcard as sc


def list_devices() -> list[dict]:
    """列出可采集的设备：先是系统声音回环，再是麦克风。"""
    devices: list[dict] = []
    try:
        default_spk = sc.default_speaker()
        default_spk_name = str(default_spk.name) if default_spk else ""
    except Exception:
        default_spk_name = ""

    try:
        mics = sc.all_microphones(include_loopback=True)
    except Exception:
        mics = []

    loopbacks, inputs = [], []
    for m in mics:
        name = str(m.name)
        is_lb = bool(getattr(m, "isloopback", False)) or name.endswith("[Loopback]")
        # Windows 上 loopback 设备名通常就是扬声器名，去掉后缀便于阅读
        clean = name.replace(" [Loopback]", "").replace("[Loopback]", "").strip()
        item = {"id": str(m.id), "name": clean, "raw_name": name, "loopback": is_lb}
        (loopbacks if is_lb else inputs).append(item)

    # 默认扬声器对应的回环排在第一位
    loopbacks.sort(key=lambda d: (0 if default_spk_name and default_spk_name in d["raw_name"] else 1, d["name"]))
    inputs.sort(key=lambda d: d["name"])
    devices.extend(loopbacks)
    devices.extend(inputs)
    return devices


def _resolve_device(device_name: str):
    """按 id 或名字找到设备；空则返回默认扬声器回环。"""
    if device_name:
        try:
            return sc.get_microphone(id=device_name, include_loopback=True)
        except Exception:
            pass
        for d in list_devices():
            if device_name in (d["name"], d["raw_name"], d["id"]):
                try:
                    return sc.get_microphone(id=d["id"], include_loopback=True)
                except Exception:
                    continue
    # 默认：默认扬声器的回环
    spk = sc.default_speaker()
    if spk is None:
        raise RuntimeError("没有找到可用的扬声器设备")
    return sc.get_microphone(id=str(spk.name), include_loopback=True)


class LoopbackCapture(threading.Thread):
    """持续采集音频，转成 16k 单声道 float32 后回调给上层。"""

    def __init__(self, device_name: str, samplerate: int, on_audio, on_error=None):
        super().__init__(daemon=True, name="LoopbackCapture")
        self.device_name = device_name
        self.samplerate = samplerate
        self.on_audio = on_audio
        self.on_error = on_error
        self._stop_evt = threading.Event()
        self.level = 0.0          # 最近的音量（0~1），给界面画电平用
        self.block_seconds = 0.05

    def stop(self):
        self._stop_evt.set()

    def run(self):
        blocksize = int(self.samplerate * self.block_seconds)
        channels_to_try = [1, 2, None]
        last_err = None

        while not self._stop_evt.is_set():
            try:
                mic = _resolve_device(self.device_name)
            except Exception as e:
                self._fail(f"找不到采集设备：{e}")
                return

            recorder = None
            for ch in channels_to_try:
                try:
                    recorder = mic.recorder(samplerate=self.samplerate, channels=ch, blocksize=blocksize)
                    recorder.__enter__()
                    break
                except Exception as e:
                    last_err = e
                    recorder = None
                    continue
            if recorder is None:
                self._fail(f"打开音频设备失败：{last_err}")
                return

            try:
                while not self._stop_evt.is_set():
                    data = recorder.record(numframes=blocksize)
                    if data is None or len(data) == 0:
                        continue
                    data = np.asarray(data, dtype=np.float32)
                    if data.ndim > 1:
                        data = data.mean(axis=1)
                    if data.size == 0:
                        continue
                    self.level = float(np.sqrt(np.mean(np.square(data))) * 8.0)
                    self.on_audio(data)
            except Exception as e:
                last_err = e
            finally:
                try:
                    recorder.__exit__(None, None, None)
                except Exception:
                    pass

            if self._stop_evt.is_set():
                break
            # 设备被占用/切换后自动重连
            self._fail(f"音频流中断，正在重连…（{last_err}）", fatal=False)
            time.sleep(1.0)

    def _fail(self, msg: str, fatal: bool = True):
        if self.on_error:
            try:
                self.on_error(msg, fatal)
            except Exception:
                pass
