"""多源歌词候选：网易云 / LRCLIB / QQ音乐 / 酷狗。

用于“在线搜索候选入库”：同时向多个来源查询，返回带时间戳的干净歌词，
由界面展示候选供用户选用。所有接口都是公开的非官方接口，失败时静默跳过，
不影响主流程。
"""
import base64
import json
import re
import time
import urllib.parse
import urllib.request

from PySide6.QtCore import QThread, Signal

from .lyric_source import (drop_header_lines, entries_to_raw, entry_text,
                           entry_trans, is_timed_entry, parse_lyrics)

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"


def _get(url, headers=None, timeout=5, data=None) -> bytes:
    """发起请求并返回原始字节。"""
    req = urllib.request.Request(
        url, headers={"User-Agent": _UA, **(headers or {})}, data=data)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _norm(s: str) -> str:
    """归一化：去全部空白并转小写。"""
    return "".join((s or "").split()).lower()


def _candidate(source, title, artist, raw, req_title=None, req_artist=None):
    """把原始 LRC/纯文本整理成候选记录；无有效歌词时返回 None。"""
    entries = parse_lyrics(raw or "", title, artist)
    entries = drop_header_lines(entries, title, artist)
    entries = drop_header_lines(entries, req_title or title, req_artist or artist)
    if not entries:
        return None
    timed = is_timed_entry(entries[0])
    rows = []
    for e in entries:
        text = entry_text(e)
        trans = entry_trans(e)
        rows.append(text + (f"\n{trans}" if trans else ""))
    preview = "\n".join(rows)
    return {
        "source": source,
        "title": (title or "").strip() or "未知歌曲",
        "artist": (artist or "").strip(),
        "raw": entries_to_raw(entries),
        "preview": preview,
        "count": len(entries),
        "timed": timed,
    }


# ---- 各来源 ----
def _netease(title, artist, limit, timeout):
    q = f"{title} {artist}".strip()
    url = ("https://music.163.com/api/search/get/?s="
           + urllib.parse.quote(q) + "&type=1&limit=8")
    data = json.loads(_get(url, {"Referer": "https://music.163.com/"}, timeout))
    songs = (data.get("result") or {}).get("songs") or []
    nt, na = _norm(title), _norm(artist)
    scored = []
    for s in songs:
        name = s.get("name", "")
        artists = [a.get("name", "") for a in s.get("artists", [])]
        score = 0
        if nt and nt in _norm(name):
            score += 2
        if na and any(na in _norm(a) or _norm(a) in na for a in artists):
            score += 2
        scored.append((score, s, name, "/".join(artists)))
    scored.sort(key=lambda x: -x[0])
    out = []
    for _, s, name, artist_name in scored[:limit]:
        lurl = (f"https://music.163.com/api/song/lyric?id={s.get('id')}"
                "&lv=1&kv=1&tv=-1")
        ldata = json.loads(_get(lurl, {"Referer": "https://music.163.com/"}, timeout))
        raw = (ldata.get("lrc") or {}).get("lyric") or ""
        cand = _candidate("网易云", name, artist_name, raw, title, artist)
        if cand:
            out.append(cand)
    return out


def _lrclib(title, artist, limit, timeout):
    url = ("https://lrclib.net/api/search?track_name="
           + urllib.parse.quote(title) + "&artist_name=" + urllib.parse.quote(artist))
    data = json.loads(_get(url, {"User-Agent": "GameLyricOverlay/1.0"}, timeout))
    out = []
    for item in (data or [])[:limit]:
        raw = item.get("syncedLyrics") or item.get("plainLyrics") or ""
        cand = _candidate("LRCLIB", item.get("trackName") or title,
                          item.get("artistName") or artist, raw, title, artist)
        if cand:
            out.append(cand)
    return out


def _qq(title, artist, limit, timeout):
    # 歌名智能匹配给出歌曲 mid，再取歌词（歌名检索比“歌名+歌手”稳定）
    box = ("https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg?key="
           + urllib.parse.quote(title)
           + "&format=json&inCharset=utf8&outCharset=utf-8")
    raw = _get(box, {"Referer": "https://y.qq.com/"}, timeout).decode("utf-8", "replace")
    data = json.loads(raw[raw.find("{"):])
    songs = ((data.get("data") or {}).get("song") or {}).get("itemlist") or []
    na = _norm(artist)
    scored = []
    for s in songs:
        singer = s.get("singer", "")
        score = 2 if na and (na in _norm(singer) or _norm(singer) in na) else 0
        if _norm(s.get("name", "")) == _norm(title):
            score += 2
        scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    out = []
    for _, s in scored[:limit]:
        mid = s.get("mid")
        if not mid:
            continue
        lurl = ("https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?songmid="
                + mid + "&format=json&nobase64=1&g_tk=5381&loginUin=0"
                "&hostUin=0&platform=yqq&needNewCode=0")
        lr = _get(lurl, {"Referer": "https://y.qq.com/"}, timeout).decode("utf-8", "replace")
        lj = json.loads(lr[lr.find("{"):])
        cand = _candidate("QQ音乐", s.get("name", ""), s.get("singer", ""),
                          lj.get("lyric", ""), title, artist)
        if cand:
            out.append(cand)
    return out


def _kugou(title, artist, limit, timeout):
    url = ("https://krcs.kugou.com/search?ver=1&man=yes&client=mobi&keyword="
           + urllib.parse.quote(title))
    data = json.loads(_get(url, {"Referer": "https://www.kugou.com/"},
                           timeout).decode("utf-8", "replace"))
    cands = data.get("candidates") or []
    na = _norm(artist)
    scored = []
    for c in cands:
        singer = c.get("singer", "")
        score = 4 if na and (na in _norm(singer) or _norm(singer) in na) else 0
        if _norm(c.get("song", "")) == _norm(title):
            score += 2
        scored.append((score, c))
    scored.sort(key=lambda x: -x[0])
    out = []
    for _, c in scored[:limit]:
        durl = ("https://lyrics.kugou.com/download?ver=1&client=pc&id="
                + str(c.get("id")) + "&accesskey="
                + urllib.parse.quote(str(c.get("accesskey", "")))
                + "&fmt=lrc&charset=utf8")
        ddata = json.loads(_get(durl, {"Referer": "https://www.kugou.com/"},
                                timeout).decode("utf-8", "replace"))
        try:
            content = base64.b64decode(ddata.get("content", "")).decode("utf-8", "replace")
        except Exception:
            continue
        # 酷狗返回的 singer 有时就是歌名，此时改用 LRC 里的 [ar:] 标签
        singer = c.get("singer", "")
        if not singer or _norm(singer) == _norm(c.get("song", "")):
            m = re.search(r"\[ar:([^\]]+)\]", content)
            singer = m.group(1).strip() if m else ""
        cand = _candidate("酷狗", c.get("song", ""), singer, content,
                          title, artist)
        if cand:
            out.append(cand)
    return out


def search_candidates(title, artist, per_source=2, timeout=4, deadline=14):
    """聚合多个来源的候选歌词；单源失败/超时不影响其他来源。

    结果去重后排序：歌手匹配优先、翻唱/改编版靠后，其余按来源顺序。
    """
    start = time.monotonic()
    out = []
    for fn in (_netease, _lrclib, _qq, _kugou):
        if time.monotonic() - start > deadline:
            break
        try:
            out.extend(fn(title, artist, per_source, timeout))
        except Exception:
            continue

    unique, seen = [], set()
    for c in out:
        key = (c["source"], _norm(c["title"]), _norm(c["artist"]), c["count"])
        if key not in seen:
            seen.add(key)
            unique.append(c)

    na = _norm(artist)
    order = {"网易云": 0, "LRCLIB": 1, "QQ音乐": 2, "酷狗": 3}
    covers = ("原唱", "翻唱", "cover", "Cover", "钢琴版", "女声版", "男声版")

    def rank(c):
        ca = _norm(c["artist"])
        match = bool(na and ca and (na in ca or ca in na))
        is_cover = (not match) and any(k in c["title"] for k in covers)
        return (0 if match else 1, 1 if is_cover else 0,
                order.get(c["source"], 9))

    unique.sort(key=rank)
    return unique


class CandidateFetchThread(QThread):
    """后台搜索候选歌词，避免网络请求阻塞设置界面。"""

    done = Signal(list)

    def __init__(self, title, artist, parent=None):
        super().__init__(parent)
        self.title, self.artist = title, artist

    def run(self):
        result = []
        try:
            result = search_candidates(self.title, self.artist)
        finally:
            if not self.isInterruptionRequested():
                self.done.emit(result)
