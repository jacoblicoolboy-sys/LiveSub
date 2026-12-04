# -*- coding: utf-8 -*-
"""配置文件读写。所有设置都存在程序目录下的 config.json。"""
import json
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
MODELS_DIR = APP_DIR / "models"

# 国内访问 HuggingFace 走镜像，必须在导入 faster_whisper / huggingface_hub 之前设置
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "0")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

DEFAULTS = {
    # 音频
    "device_name": "",            # 空 = 默认扬声器回环
    "samplerate": 16000,
    "vad_threshold": 0.0045,      # 能量阈值，低于它认为没人在说话
    # 识别
    "source_lang": "auto",        # auto / ja / en / ko / ...
    "model_size": "base",         # tiny / base / small / medium / large-v3
    "asr_device": "auto",         # auto / cuda / cpu
    "commit_lag": 0.9,            # 一句话结束后多久上屏（秒），越大越稳、越小越快
    "max_window": 9.0,            # 单次送入模型的最长音频
    # 翻译
    "translator": "auto",         # auto / llm / youdao / bing / alibaba / none
    "target_lang": "zh-CN",
    "llm_base_url": "https://api.deepseek.com/v1",
    "llm_api_key": "",
    "llm_model": "deepseek-chat",
    # 字幕窗
    "font_size": 28,
    "show_original": True,
    "show_live": True,           # 字幕窗是否显示"正在说的半句"
    "overlay_opacity": 0.55,
    "overlay_width_ratio": 0.7,
    "overlay_y_ratio": 0.87,
    "overlay_locked": False,
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    data = {k: cfg.get(k, v) for k, v in DEFAULTS.items()}
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
