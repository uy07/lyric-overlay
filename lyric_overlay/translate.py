"""英文/日文歌词的机器翻译（MyMemory 免费接口）-> 中文。

只对“看起来是外语”的行做翻译：含假名判为日文；拉丁字母明显多于汉字判为英文；
其余（中文、纯音乐符号等）不翻译，返回 None。
"""
import json
import queue
import re
import urllib.parse
import urllib.request

from PySide6.QtCore import QThread, Signal

# 语种判定用正则：假名 / 拉丁字母 / 汉字
_KANA = re.compile(r"[぀-ヿ]")
_LATIN = re.compile(r"[A-Za-z]")
_CJK = re.compile(r"[一-鿿]")

# 翻译缓存：原文 -> 译文（空串表示“判定无需/无法翻译”，避免重复请求）
_CACHE: dict[str, str] = {}


def detect_lang(text: str):
    """判别语言，返回 'ja' / 'en' / None（不翻译）。"""
    if _KANA.search(text):
        return "ja"
    latin = len(_LATIN.findall(text))
    cjk = len(_CJK.findall(text))
    if latin > cjk and latin >= 2:
        return "en"
    return None


def translate(text: str):
    """翻译一行歌词，返回中文；不适用或失败返回 None。"""
    text = text.strip()
    if not text:
        return None
    if text in _CACHE:
        return _CACHE[text] or None
    lang = detect_lang(text)
    if lang is None:
        _CACHE[text] = ""
        return None
    url = ("https://api.mymemory.translated.net/get?q="
           + urllib.parse.quote(text)
           + f"&langpair={lang}|zh-CN")
    try:
        with urllib.request.urlopen(url, timeout=6) as r:
            data = json.load(r)
    except Exception:
        return None
    if data.get("responseStatus") != 200 or data.get("quotaFinished"):
        return None
    zh = (data.get("responseData") or {}).get("translatedText") or ""
    zh = zh.strip()
    if not zh or zh.lower() == text.lower():
        _CACHE[text] = ""
        return None
    _CACHE[text] = zh
    return zh


class TranslateThread(QThread):
    """常驻翻译线程：从队列取原文、调用接口、成功则发信号回主线程。"""
    done = Signal(str, str)  # 原文, 译文

    def __init__(self, parent=None):
        super().__init__(parent)
        self._q = queue.Queue()
        self._pending = set()   # 排队中的原文，去重
        self._running = True

    def request(self, text):
        """提交一次翻译请求（已缓存或排队中则忽略）。"""
        if text and text not in _CACHE and text not in self._pending:
            self._pending.add(text)
            self._q.put(text)

    def run(self):
        """线程主循环。"""
        while self._running:
            try:
                text = self._q.get(timeout=0.3)
            except queue.Empty:
                continue
            self._pending.discard(text)
            zh = translate(text)
            if zh:
                self.done.emit(text, zh)

    def stop(self):
        """请求停止并等待线程退出（最多 2 秒）。"""
        self._running = False
        self.wait(2000)
