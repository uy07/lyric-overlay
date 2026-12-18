"""检测音乐播放器，采集歌曲信息与桌面歌词文本。

歌词来源（按优先级）：
1. 歌词窗口的标题（旧版播放器会把当前句放在标题里）；
2. PrintWindow(PW_RENDERFULLCONTENT) 截图 + Windows 内置 OCR 识别。
"""
import asyncio
import ctypes
import ctypes.wintypes as wt
import difflib
import re
import time

from PySide6.QtCore import QThread, Signal

from . import win32
from .lyric_source import is_credit_line

# 播放器里与歌词无关的固定窗口标题，命中则不当作歌词文本
STATIC_TITLES = {
    "", "桌面歌词", "QQ音乐", "网易云音乐", "酷狗音乐", "TXMenuWindow",
    "QQMusic Dummy Window", "DynamicLyricWindow", "TipWindow",
    "QQMusic_MolePluginWnd", "Default IME", "MSCTFIME UI",
}

# 歌词清洗用正则（制作名单词表在 lyric_source.is_credit_line 中维护）
_CJK_GAP_RE = re.compile(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])")  # OCR 在中文字之间插入的空格
# 窗口标题若形如“桌面歌词 - 酷狗音乐”“歌词窗口”等，只是窗口名称而非歌词内容
_TITLE_LABEL_RE = re.compile(r"^\s*(桌面歌词|歌词窗口|歌词)\s*(?:[-–—|｜·:：].*)?$")
_PLAYER_HINT_RE = re.compile(r"酷狗|QQ音乐|网易云|播放器", re.I)


def _is_static_title(title: str) -> bool:
    """判断窗口标题是否只是固定的窗口名称（如“桌面歌词 - 酷狗音乐”），而非歌词文本。"""
    t = (title or "").strip()
    if not t or t in STATIC_TITLES:
        return True
    if _TITLE_LABEL_RE.match(t):
        return True
    return "歌词" in t and bool(_PLAYER_HINT_RE.search(t))


def _title_lyrics(title: str) -> str | None:
    """旧式播放器会直接把当前歌词写在窗口标题里：标题不是窗口名时返回歌词文本。"""
    t = (title or "").strip()
    if not t or _is_static_title(t):
        return None
    return t


def _norm(s: str) -> str:
    """归一化：去空白、统一全角括号，便于相似度比较。"""
    return re.sub(r"\s+", "", s).replace("（", "(").replace("）", ")")


def _split_song(raw: str):
    """把 '歌名 - 歌手' 拆成 (歌名, 歌手)。"""
    raw = raw.strip()
    for sep in (" - ", " – ", " — "):
        if sep in raw:
            a, b = raw.split(sep, 1)
            return a.strip(), b.strip()
    return raw, ""


_KUGOU_BRAND = "酷狗音乐"


def _parse_kugou_title(raw: str):
    """解析酷狗主窗口标题：它是“酷狗音乐 歌手 - 歌名 - ”的循环滚动字幕。

    每次读到的标题只是整串在循环中某个位置的片段（可能把“酷狗音乐”拆到首尾），
    这里把任意旋转还原为 (歌名, 歌手)；片段不完整（锚点被截断、尾部分隔符
    缺失等）时返回 None，避免把半截标题当成一首新歌。
    """
    t = raw or ""
    if len(t) < 8 or not t.strip():
        return None
    doubled = t + t
    a = doubled.find(_KUGOU_BRAND)
    while 0 <= a < len(t):
        # 从锚点开始旋转出一个窗口长度的片段
        r = doubled[a:a + len(t)]
        rest = r[len(_KUGOU_BRAND):]
        nxt = rest.find(_KUGOU_BRAND)
        if nxt >= 0:
            core = rest[:nxt]  # 窗口比一整圈还长：截到下一次锚点
        else:
            core = rest
        # 完整的一圈以分隔符“ - ”结尾（含尾随空格），截断的片段不满足
        if core.endswith(" - "):
            body = core[:-3].strip()
            if " - " in body:
                artist, title = body.split(" - ", 1)
                artist, title = artist.strip(), title.strip()
                if artist and title:
                    return title, artist
        a = doubled.find(_KUGOU_BRAND, a + 1)
    return None


class PlayerWindows:
    """某个播放器进程的窗口信息集合。"""
    def __init__(self):
        self.name = ""          # 播放器显示名
        self.proc = ""          # 进程名
        self.song = None        # (歌名, 歌手)，从主窗口标题解析得到
        self.lyric_hwnd = 0     # 桌面歌词窗口句柄（0 表示未找到）
        self.lyric_title = ""   # 歌词窗口标题（旧版播放器可能直接放歌词）


# ---- 各播放器独立的采集策略 ----
# 三个模式各用一套策略（窗口识别、歌曲信息、歌词来源互不影响），
# 后续针对某个播放器的优化只改对应策略类，不会波及其他播放器。
# 注意：KugouStrategy 包含“酷狗歌词窗标题固定为『桌面歌词 - 酷狗音乐』，
# 不能当歌词显示”的判定（见 lyric_from_title）。

class PlayerStrategy:
    """单个播放器的歌词采集策略基类。"""
    proc = ""
    name = ""
    confirm_song = False  # True：歌曲信息需稳定一小段时间才生效（防滚动字幕瞬态误判）

    def pick_song(self, cls, title, vis, w, h):
        """从窗口特征提取歌曲信息 (歌名, 歌手)，不是则返回 None。"""
        return None

    def is_lyric_window(self, cls, title, ex, vis, on_screen, w, h) -> bool:
        """判断窗口是否为该播放器的桌面歌词窗口。"""
        return False

    def lyric_from_title(self, title):
        """窗口标题里直接是歌词时返回歌词文本；返回 None 走 OCR 截图识别。"""
        return None


class QQMusicStrategy(PlayerStrategy):
    proc, name = "qqmusic.exe", "QQ音乐"

    def pick_song(self, cls, title, vis, w, h):
        if cls == "QQMusic_Daemon_Wnd" and title.strip():
            return _split_song(title)
        return None

    def is_lyric_window(self, cls, title, ex, vis, on_screen, w, h):
        return (vis and on_screen and cls == "TXGuiFoundation"
                and bool(ex & win32.WS_EX_LAYERED) and 200 < w and 40 < h < 400)

    def lyric_from_title(self, title):
        return _title_lyrics(title)


class KugouStrategy(PlayerStrategy):
    proc, name = "kugou.exe", "酷狗音乐"
    confirm_song = True

    def pick_song(self, cls, title, vis, w, h):
        # 主窗口标题是“酷狗音乐 歌手 - 歌名 - ”循环滚动字幕（每次读到的是不同旋转片段），
        # 由 _parse_kugou_title 还原；窗口最小化/收起时尺寸很小但标题仍可用，因此不限尺寸
        return _parse_kugou_title(title)

    def is_lyric_window(self, cls, title, ex, vis, on_screen, w, h):
        return (vis and on_screen and cls == "kugou_ui"
                and bool(ex & win32.WS_EX_LAYERED) and 40 < h < 400 and w > 150)

    def lyric_from_title(self, title):
        # 酷狗桌面歌词窗标题固定为“桌面歌词 - 酷狗音乐”，不是歌词；
        # 真正歌词由截图 + OCR 识别
        return _title_lyrics(title)


class CloudMusicStrategy(PlayerStrategy):
    proc, name = "cloudmusic.exe", "网易云音乐"

    def pick_song(self, cls, title, vis, w, h):
        if cls == "OrpheusBrowserHost" and title.strip() and not _is_static_title(title):
            return _split_song(title)
        return None

    def is_lyric_window(self, cls, title, ex, vis, on_screen, w, h):
        return (vis and on_screen and bool(ex & win32.WS_EX_LAYERED)
                and 40 < h < 400 and w > 150)

    def lyric_from_title(self, title):
        return _title_lyrics(title)


# 播放器模式取值 -> (进程名, 显示名)；设置项 player_mode 为 "auto" 时自动识别
STRATEGIES = {s.proc: s for s in (QQMusicStrategy(), KugouStrategy(), CloudMusicStrategy())}
PLAYER_MODES = {s.proc.rsplit(".", 1)[0]: (s.proc, s.name) for s in STRATEGIES.values()}


def _find_player_windows(mode="auto") -> list[PlayerWindows]:
    """扫描系统窗口，找出播放器及其桌面歌词窗口。

    mode 为 "auto" 时检测全部播放器；否则只检测指定播放器（qqmusic/kugou/cloudmusic）。
    """
    procs = [PLAYER_MODES[mode][0]] if mode in PLAYER_MODES else list(STRATEGIES)
    # 按 PID 归组，便于一次拿到同一进程的所有窗口
    by_pid: dict[int, list[int]] = {}
    for hwnd in win32.enum_windows():
        pid = win32.window_pid(hwnd)
        if pid:
            by_pid.setdefault(pid, []).append(hwnd)

    players = []
    for pid, hwnds in by_pid.items():
        proc = win32.process_name(pid)
        if proc not in procs:
            continue
        strategy = STRATEGIES[proc]
        pw = PlayerWindows()
        pw.name, pw.proc = strategy.name, proc
        candidates = []  # 疑似桌面歌词窗口 (hwnd, title)
        for hwnd in hwnds:
            cls = win32.window_class(hwnd)
            title = win32.window_text(hwnd)
            ex = win32.ex_style(hwnd)
            vis = win32.is_visible(hwnd)
            l, t, r, b = win32.window_rect(hwnd)
            w, h = r - l, b - t
            on_screen = l > -10000 and t > -10000
            if not pw.song:
                song = strategy.pick_song(cls, title, vis, w, h)
                if song:
                    pw.song = song
            if strategy.is_lyric_window(cls, title, ex, vis, on_screen, w, h):
                candidates.append((hwnd, title))
        if candidates:
            pw.lyric_hwnd, pw.lyric_title = candidates[0]
        if pw.song or pw.lyric_hwnd:
            players.append(pw)
    return players


# ---- 窗口截图 + OCR ----

class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


def _print_window(hwnd):
    """用 PrintWindow 抓取窗口自身渲染的画面，返回 (宽, 高, BGRA 字节) 或 None。

    尺寸异常（过小/过大）或抓取失败时返回 None。
    """
    g = ctypes.windll.gdi32
    r = wt.RECT()
    win32.user32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0 or w > 4000 or h > 2000:
        return None
    hdc_screen = win32.user32.GetDC(None)
    hdc_mem = g.CreateCompatibleDC(hdc_screen)
    hbmp = g.CreateCompatibleBitmap(hdc_screen, w, h)
    old = g.SelectObject(hdc_mem, hbmp)
    ok = win32.user32.PrintWindow(hwnd, hdc_mem, 2)  # PW_RENDERFULLCONTENT
    bmi = _BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.biWidth, bmi.biHeight = w, -h
    bmi.biPlanes, bmi.biBitCount, bmi.biCompression = 1, 32, 0
    buf = ctypes.create_string_buffer(w * h * 4)
    g.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
    g.SelectObject(hdc_mem, old)
    g.DeleteObject(hbmp)
    g.DeleteDC(hdc_mem)
    win32.user32.ReleaseDC(None, hdc_screen)
    if not ok:
        return None
    return w, h, buf.raw


class OcrReader:
    """调用 Windows 内置 OCR 识别歌词窗口截图。

    先用中文引擎；若系统装了日语引擎且结果含假名，则改用日语结果。
    """

    def __init__(self):
        self._engine = None       # 用户默认语言引擎（通常中文）
        self._ja = None           # 日语引擎（可能不存在）
        self._ja_checked = False
        self._loop = asyncio.new_event_loop()

    def _ensure_engine(self):
        """惰性创建默认（中文）OCR 引擎。"""
        if self._engine is None:
            from winrt.windows.media.ocr import OcrEngine
            self._engine = OcrEngine.try_create_from_user_profile_languages()
        return self._engine

    def _ensure_ja(self):
        """惰性尝试创建日语引擎；只尝试一次。"""
        if not self._ja_checked:
            self._ja_checked = True
            from winrt.windows.globalization import Language
            from winrt.windows.media.ocr import OcrEngine
            self._ja = OcrEngine.try_create_from_language(Language("ja-JP"))
        return self._ja

    def _recognize(self, sb, engine):
        """对一张 SoftwareBitmap 识别，按行从上到下返回 [(文本, 字形高度, 外接框)]。

        高度和外接框用于判断哪一行是正在唱的高亮句（桌面歌词里当前句
        通常字号更大、颜色更亮）。
        """
        result = self._loop.run_until_complete(engine.recognize_async(sb))
        lines = []
        for ln in sorted(result.lines,
                         key=lambda l: l.words[0].bounding_rect.y if l.words else 0):
            text = _CJK_GAP_RE.sub("", ln.text).strip()
            text = re.sub(r"\s+", " ", text)
            if not text:
                continue
            rects = [w.bounding_rect for w in ln.words]
            if rects:
                x0 = min(r.x for r in rects)
                y0 = min(r.y for r in rects)
                x1 = max(r.x + r.width for r in rects)
                y1 = max(r.y + r.height for r in rects)
                h = max(r.height for r in rects)
                rect = (int(x0), int(y0), int(x1 - x0), int(y1 - y0))
            else:
                h, rect = 0.0, (0, 0, 0, 0)
            lines.append((text, float(h), rect))
        return lines

    def _brightness(self, gray, rect, uw, uh):
        """取某一行区域内文字笔画的代表亮度（90 分位，0-255）。"""
        x, y, bw, bh = rect
        if bw <= 0 or bh <= 0:
            return 0.0
        box = (max(0, x), max(0, y), min(uw, x + bw), min(uh, y + bh))
        if box[2] <= box[0] or box[3] <= box[1]:
            return 0.0
        hist = gray.crop(box).histogram()
        total = sum(hist)
        if not total:
            return 0.0
        acc = 0
        for val, cnt in enumerate(hist):
            acc += cnt
            if acc >= total * 0.9:
                return float(val)
        return 0.0

    def _chroma(self, rgb, rect, uw, uh):
        """取某一行文字笔画的代表色度（RGB 通道极差的 90 分位，0-255）。

        播放器桌面歌词常用彩色高亮当前句、灰色显示其他句，
        色度差异是判断“哪一行在唱”的补充信号（与字号/亮度互补）。
        """
        from PIL import ImageChops
        x, y, bw, bh = rect
        if bw <= 0 or bh <= 0:
            return 0.0
        box = (max(0, x), max(0, y), min(uw, x + bw), min(uh, y + bh))
        if box[2] <= box[0] or box[3] <= box[1]:
            return 0.0
        r, g, b = rgb.crop(box).split()
        mx = ImageChops.lighter(ImageChops.lighter(r, g), b)
        mn = ImageChops.darker(ImageChops.darker(r, g), b)
        hist = ImageChops.subtract(mx, mn).histogram()
        total = sum(hist)
        if not total:
            return 0.0
        acc = 0
        for val, cnt in enumerate(hist):
            acc += cnt
            if acc >= total * 0.9:
                return float(val)
        return 0.0

    def read(self, cap) -> list[tuple[str, float, float, float]]:
        """把截图(BGRA)放大后做 OCR，返回 [(歌词行, 字形高度, 亮度, 色度)]。"""
        from PIL import Image
        from winrt.windows.graphics.imaging import (BitmapAlphaMode,
                                                    BitmapPixelFormat,
                                                    SoftwareBitmap)
        from winrt.windows.storage.streams import DataWriter

        w, h, raw = cap
        # 截图原始像素是 BGRA
        img = Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRA", 0, 1)
        # 放大 2 倍提升小字识别率
        img = img.resize((w * 2, h * 2), Image.Resampling.LANCZOS)
        uw, uh = img.size
        dw = DataWriter()
        dw.write_bytes(img.tobytes("raw", "BGRA"))
        sb = SoftwareBitmap(BitmapPixelFormat.BGRA8, uw, uh, BitmapAlphaMode.PREMULTIPLIED)
        sb.copy_from_buffer(dw.detach_buffer())
        engine = self._ensure_engine()
        if engine is None:
            return []
        lines = self._recognize(sb, engine)
        # 日语引擎可用且结果含假名时，优先用日语结果
        ja = self._ensure_ja()
        if ja is not None:
            ja_lines = self._recognize(sb, ja)
            if any(re.search(r"[぀-ヿ]", t) for t, _, _ in ja_lines):
                lines = ja_lines
        # 补充每行亮度/色度：高亮句通常更亮或带彩色，用于自动判断当前句
        gray = img.convert("L")
        rgb = img.convert("RGB")
        return [(text, h, self._brightness(gray, rect, uw, uh),
                 self._chroma(rgb, rect, uw, uh))
                for text, h, rect in lines]


class CaptureThread(QThread):
    """后台轮询线程：检测播放器、读取歌曲信息与桌面歌词。"""

    song_changed = Signal(str, str, str)   # 歌名, 歌手, 播放器名
    lyric_lines = Signal(list, int, bool)  # 窗口全部行(上→下), 当前句下标, 高亮信号是否可信
    status = Signal(str)

    def __init__(self, config=None, parent=None):
        super().__init__(parent)
        self._cfg = config if config is not None else {}
        self._running = True
        self._last_song = None      # 上次歌曲 key，用于判断切歌
        self._last_lyric = None     # 上次发出的歌词，去重
        self._last_status = None
        self._last_capture = None   # 上帧哈希，用于判断画面是否稳定
        self._pending_pairs = None  # 待确认的 OCR 结果（含高度/亮度，动画未稳定）
        self._pending_texts = None  # 待确认结果的纯文本，用于比较
        self._song_at = 0.0         # 切歌时刻，用于前 6 秒过滤片头
        self._ocr = None
        self._ocr_failed = False
        self._mode = None           # 上次轮询使用的播放器模式（切换时重置状态）
        self._pending_song = None   # 待确认的歌曲 key（需连续稳定后才切歌）
        self._pending_song_at = 0.0

    def run(self):
        # MTA 模式：WinRT OCR 要求
        ctypes.windll.ole32.CoInitializeEx(None, 0x2)
        while self._running:
            try:
                self._poll()
            except Exception:
                pass  # 单次轮询失败不影响后续
            self.msleep(300)

    def stop(self):
        self._running = False
        self.wait(3000)

    def _emit_status(self, s):
        """仅当状态变化时发信号，避免刷屏。"""
        if s != self._last_status:
            self._last_status = s
            self.status.emit(s)

    def _accept_song(self, title, artist, player):
        """确认切歌：重置歌词采集状态并通知界面。"""
        self._last_song = (title, artist, player)
        self._last_lyric = None
        self._pending_pairs = None
        self._pending_texts = None
        self._song_at = time.monotonic()
        self.song_changed.emit(title, artist, player)

    def _emit_lyrics(self, lines, pick=0, confident=False):
        """仅当歌词（或当前句判定）变化时发信号。"""
        key = (list(lines), pick, confident)
        if lines and key != self._last_lyric:
            self._last_lyric = key
            self.lyric_lines.emit(list(lines), int(pick), bool(confident))

    def _clean_pairs(self, pairs):
        """过滤片头/制作信息等非歌词行（保留高度/亮度信息）。"""
        song = self._last_song
        title = _norm(song[0]) if song else ""
        artist = _norm(song[1]) if song else ""
        # 切歌后短时间内容易出现歌名/歌手横幅，只在此时用名字相似度过滤
        intro_window = (time.monotonic() - getattr(self, "_song_at", 0)) < 6
        return [(text, h, b, c) for text, h, b, c in pairs
                if not self._is_intro(text, title, artist, intro_window)]

    def _pick_index(self, pairs):
        """判断批内哪一行是“正在唱”的当前句，返回 (下标, 信号是否可信)。

        双行桌面歌词常见两种布局：当前句在上（下方是预告），或上一句在上、
        当前句在下。自动模式依次看字号、亮度、色度——高亮句通常更大、
        更亮或带彩色。都分辨不出时返回不可信（由悬浮窗按“当前句仍在窗口
        里就不前跳”的规则处理，避免提前一句）。
        """
        n = len(pairs)
        if n <= 1:
            return 0, True
        hint = str(self._cfg.get("current_line_pick", "auto"))
        if hint == "first":
            return 0, True
        if hint == "last":
            return n - 1, True
        sizes = [h for _, h, _, _ in pairs]
        top = max(sizes)
        if top > 0 and top - min(sizes) >= top * 0.08:
            # 字号差异明显：取最后一行的最大字号行（并列偏向下方）
            return max(i for i, h in enumerate(sizes) if h >= top * 0.92), True
        brights = [b for _, _, b, _ in pairs]
        hi = max(brights)
        if hi > 0 and hi - min(brights) >= 15:
            # 亮度差异明显：高亮句更亮
            return max(i for i, b in enumerate(brights) if b >= hi - 12), True
        chromas = [c for _, _, _, c in pairs]
        hi = max(chromas)
        if hi > 0 and hi - min(chromas) >= 25:
            # 色度差异明显：当前句带彩色高亮，其他句是灰/白
            return max(i for i, c in enumerate(chromas) if c >= hi - 15), True
        return n - 1, False

    def _window(self, pairs):
        """把一批 OCR 行整理为 (窗口全部行[上→下], 当前句下标, 是否可信)。"""
        if not pairs:
            return [], 0, False
        k, confident = self._pick_index(pairs)
        return [text for text, _, _, _ in pairs], k, confident

    @staticmethod
    def _is_intro(line, title, artist, intro_window):
        """判断是否为片头信息/制作名单，而非真正演唱的歌词。"""
        if is_credit_line(line):
            return True
        n = _norm(line)
        if not n:
            return True
        if "/" in line and re.search(r"[:：]", line):  # 制作名单，如 词：X / Y
            return True
        if title and artist and title in n and artist in n:  # 歌名+歌手横幅
            return True
        if intro_window:
            # 仅切歌初期：与歌名/歌手高度相似的行视为横幅
            for name in (title, artist):
                if name and len(n) <= len(name) + 2 and (
                        n in name or name in n
                        or difflib.SequenceMatcher(None, n, name).ratio() > 0.6):
                    return True
        return False

    def _poll(self):
        """一次检测周期：找播放器 -> 读歌名 -> 读歌词（标题或 OCR）。"""
        mode = str(self._cfg.get("player_mode", "auto"))
        if mode != self._mode:
            # 切换播放器模式：清空上次状态，按新模式重新识别
            self._mode = mode
            self._last_song = None
            self._last_lyric = None
            self._last_capture = None
            self._pending_pairs = None
            self._pending_texts = None
            self._pending_song = None
        players = _find_player_windows(mode)
        if not players:
            if mode in PLAYER_MODES:
                self._emit_status(f"未检测到{PLAYER_MODES[mode][1]}（请先打开并播放）")
            else:
                self._emit_status("未检测到音乐播放器（网易云 / QQ音乐 / 酷狗）")
            return
        # 优先选择有桌面歌词窗口的播放器
        active = next((p for p in players if p.lyric_hwnd), players[0])

        # 1) 歌名变化 -> 重置歌词状态并通知界面
        if active.song:
            title, artist = active.song
            key = (title, artist, active.name)
            if key == self._last_song:
                self._pending_song = None
            else:
                strategy = STRATEGIES.get(active.proc)
                if strategy is not None and strategy.confirm_song:
                    # 需稳定确认：酷狗标题滚动时个别旋转片段可能被误解析，
                    # 连续一小段时间得到同一首歌才真正切歌，避免悬浮窗反复重置
                    now = time.monotonic()
                    if self._pending_song != key:
                        self._pending_song = key
                        self._pending_song_at = now
                    elif now - self._pending_song_at >= 0.8:
                        self._pending_song = None
                        self._accept_song(title, artist, active.name)
                else:
                    self._accept_song(title, artist, active.name)

        if not active.lyric_hwnd:
            self._emit_status(f"{active.name} 正在播放，但未找到桌面歌词窗口 —— 请在播放器中开启「桌面歌词」")
            return

        # 2) 廉价路径：播放器策略判定窗口标题本身就是歌词（窗口名类标题不会当成歌词）
        strategy = STRATEGIES.get(active.proc)
        title_lyrics = strategy.lyric_from_title(active.lyric_title) if strategy else None
        if title_lyrics:
            pairs = [(ln.strip(), 0.0, 0.0, 0.0) for ln in title_lyrics.splitlines()
                     if ln.strip()]
            self._emit_lyrics(*self._window(self._clean_pairs(pairs)))
            self._emit_status("")
            return

        # 3) OCR 路径：截取桌面歌词窗口并识别
        if self._ocr_failed:
            self._emit_status("当前播放器需要 OCR 识别歌词，但系统缺少中文 OCR 语言包")
            return
        cap = _print_window(active.lyric_hwnd)
        if cap is None:
            self._emit_status("无法截取桌面歌词窗口画面")
            return
        # 画面未变化：确认待定结果（滚动动画已稳定）
        digest = hash(cap[2])
        if digest == self._last_capture:
            if self._pending_pairs is not None:
                self._emit_lyrics(*self._window(self._pending_pairs))
                self._pending_pairs = None
                self._pending_texts = None
                self._emit_status("")
            return
        self._last_capture = digest
        try:
            if self._ocr is None:
                self._ocr = OcrReader()
            pairs = self._ocr.read(cap)
        except Exception:
            self._ocr_failed = True
            return
        if not pairs:
            self._emit_status(f"{active.name} 正在播放，等待歌词…")
            return
        pairs = self._clean_pairs(pairs)
        if not pairs:
            return
        texts = [text for text, _, _, _ in pairs]
        # 连续两次识别一致才发出，避免动画中间态
        if texts == self._pending_texts:
            self._emit_lyrics(*self._window(pairs))
            self._pending_pairs = None
            self._pending_texts = None
            self._emit_status("")
        else:
            self._pending_pairs = pairs
            self._pending_texts = texts