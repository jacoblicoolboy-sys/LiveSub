# -*- coding: utf-8 -*-
"""字幕翻译。

优先级（自动模式）：大模型 → 有道 → 必应 → 阿里 → 谷歌
- 大模型：任意 OpenAI 兼容接口，质量最好，需自己配 Key
- 有道/必应/阿里：免费免密钥，本机实测可用
翻译失败不影响字幕显示，最差情况只显示原文。
"""
from __future__ import annotations

import re
import threading

import requests

SYSTEM_PROMPT = (
    "你是专业的影视字幕翻译。把用户给的外语台词翻译成简体中文，要求："
    "1) 只输出译文，不要解释、不要加引号；"
    "2) 口语化、简短，符合中文电影字幕的表达习惯；"
    "3) 保持人物称呼和语气一致；"
    "4) 一行台词对应一行译文。"
)

FREE_ENGINES = [
    ("有道", "youdao"),
    ("必应", "bing"),
    ("阿里", "alibaba"),
]

LANG_CODE = {"ja": "ja", "en": "en", "ko": "ko", "zh": "zh", "auto": "auto"}


class Translator:
    def __init__(self, cfg: dict, log=None):
        self.cfg = dict(cfg)
        self.log = log
        self._cache: dict[str, str] = {}
        self._lock = threading.Lock()
        self._session = requests.Session()
        self._session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        })
        self.last_engine = ""
        self._ts = None
        self._ts_error = None

    # ---------------- 对外 ----------------
    def update_config(self, cfg: dict):
        self.cfg = dict(cfg)

    def _lib(self):
        if self._ts is None and self._ts_error is None:
            try:
                import translators as ts
                try:
                    ts.set_log_level("error")
                except Exception:
                    pass
                self._ts = ts
            except Exception as e:
                self._ts_error = str(e)
        return self._ts

    def warmup(self):
        """预热：第一次调用要拿票据，提前跑一次，避免第一句字幕卡顿。"""
        try:
            self.translate("hello", "en", [])
        except Exception:
            pass

    def translate(self, text: str, src_lang: str | None = None,
                  context: list[str] | None = None) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        engine = self.cfg.get("translator", "auto")
        if engine == "none":
            return ""

        key = f"{engine}|{src_lang}|{text}"
        with self._lock:
            if key in self._cache:
                return self._cache[key]

        out = ""
        for name, fn in self._chain(engine):
            try:
                out = fn(text, src_lang, context or [])
            except Exception as e:
                self._log(f"{name} 翻译失败：{str(e)[:60]}")
                out = ""
            if out:
                self.last_engine = name
                break

        if out:
            with self._lock:
                if len(self._cache) > 1000:
                    self._cache.clear()
                self._cache[key] = out
        return out

    def _chain(self, engine: str):
        if engine == "llm":
            return [("大模型", self._via_llm)] + [(n, self._free(f)) for n, f in FREE_ENGINES]
        if engine in ("youdao", "bing", "alibaba"):
            code2name = {code: name for name, code in FREE_ENGINES}
            first = [(code2name[engine], self._free(engine))]
            rest = [(n, self._free(f)) for n, f in FREE_ENGINES if f != engine]
            return first + rest
        chain = []
        if self._llm_ready():
            chain.append(("大模型", self._via_llm))
        chain += [(n, self._free(f)) for n, f in FREE_ENGINES]
        return chain

    def _llm_ready(self) -> bool:
        return bool((self.cfg.get("llm_base_url") or "").strip()
                    and (self.cfg.get("llm_api_key") or "").strip()
                    and (self.cfg.get("llm_model") or "").strip())

    # ---------------- 引擎实现 ----------------
    def _free(self, engine_name: str):
        def run(text, src_lang, context):
            ts = self._lib()
            if ts is None:
                raise RuntimeError(f"翻译库不可用：{self._ts_error}")
            src = LANG_CODE.get(src_lang or "auto", "auto")
            res = ts.translate_text(text, translator=engine_name,
                                    from_language=src, to_language="zh")
            res = (res or "").strip()
            # 有些引擎会把提示信息当译文返回
            if not res or len(res) > 200 or "Error" in res[:20]:
                return ""
            return res
        return run

    def _via_llm(self, text, src_lang, context) -> str:
        base = (self.cfg.get("llm_base_url") or "").rstrip("/")
        api_key = (self.cfg.get("llm_api_key") or "").strip()
        model = (self.cfg.get("llm_model") or "").strip()
        if not (base and api_key and model):
            raise RuntimeError("大模型未配置")

        user = ""
        if context:
            user += "【上文】\n" + "\n".join(context[-2:]) + "\n\n"
        lang_hint = {"ja": "日语", "en": "英语", "ko": "韩语"}.get(src_lang or "", "外语")
        user += f"【待翻译{lang_hint}台词】\n{text}"

        r = self._session.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user},
                ],
                "temperature": 0.2,
                "max_tokens": 200,
                "stream": False,
            },
            timeout=10,
        )
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"].strip()
        content = re.sub(r"^[\"'“”「」]+|[\"'“”「」]+$", "", content).strip()
        return content.splitlines()[0].strip() if content else ""

    def _log(self, msg: str):
        if self.log:
            self.log(msg)
