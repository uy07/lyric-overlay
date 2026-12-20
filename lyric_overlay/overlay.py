"""无边框、半透明、置顶的歌词悬浮窗。"""
import difflib
import re
import time

from PySide6.QtCore import (Qt, QPoint, QPointF, QRectF, QTimer,
                          QVariantAnimation, Property, Signal)
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QPainter, QPainterPath,
                         QPolygonF, QRadialGradient, QTransform)
from PySide6.QtWidgets import QWidget

from . import win32
from .lyric_source import is_credit_line, is_timed_entry


class LyricHistory:
    """按时间顺序记录歌词历史。

    lines 只追加：每句新歌词按到达顺序追加（最新一句的 OCR 抖动原地修正）；
    next_lines 单独保存播放器给出的预告句，避免它们被乱序插入到历史里。
    """

    def __init__(self):
        self.lines: list[str] = []
        self.next_lines: list[str] = []

    def reset(self):
        self.lines = []
        self.next_lines = []

    def feed(self, incoming: list[str]):
        """喂入一次识别结果（incoming[0] 为当前句，其余为预告）。"""
        if not incoming:
            return False
        current = incoming[0]
        advanced = False
        if self.lines and self.lines[-1] == current:
            pass  # 同一句：无变化
        elif (self.lines
              and difflib.SequenceMatcher(None, self.lines[-1], current).ratio() > 0.75):
            self.lines[-1] = current  # 末句是 OCR 抖动：原地修正
        else:
            self.lines.append(current)  # 新的一句：追加到历史
            advanced = True
        # 预告句单列保存，排除与当前句重复/相似的项
        self.next_lines = [
            nxt for nxt in incoming[1:]
            if nxt != current
            and not (self.lines
                     and difflib.SequenceMatcher(None, current, nxt).ratio() > 0.75)
        ]
        return advanced

    def window(self, before: int, after: int):
        """取显示窗口：返回 [(相对偏移, 文本, 是否当前)]，负=过去，正=未来。"""
        if not self.lines:
            return []
        idx = len(self.lines) - 1
        rows = [(i - idx, self.lines[i], i == idx)
                for i in range(max(0, idx - before), idx + 1)]
        rows += [(k + 1, t, False) for k, t in enumerate(self.next_lines[:after])]
        return rows


class LyricOverlay(QWidget):
    request_translation = Signal(str)
    online_lyrics_requested = Signal(str, str)
    geometry_changed = Signal()

    # OCR 对齐参数：OCR 只负责“定位起点 / 纠正大偏移”，逐句推进以 LRC 时间轴为准。
    # 播放器桌面歌词的高亮切换常比真实演唱早半句左右，不能拿来直接跳句。
    _OCR_LAG = 0.6           # OCR 连续确认后发出的平均滞后（秒），用于回推行起点
    _SEEK_DESYNC = 3.0       # 位置差超过该值才视为拖动进度/重播（秒）
    _CONFIRM = 0.45          # 大偏移需 OCR 持续确认的时长（秒）
    _PHASE_DEADZONE = 0.45   # 相位误差小于该值不修正（秒）
    _PHASE_CLAMP = 0.9       # 单次相位修正上限（秒），防止误读造成跳变
    _KANA_RE = re.compile(r"[\u3040-\u30ff]")
    _HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
    _LATIN_RE = re.compile(r"[A-Za-z]")
    _HAN_RE = re.compile(r"[\u4e00-\u9fff]")
    _CLEAN_ZH_RE = re.compile(
        r"[\u4e00-\u9fff0-9０-９，。！？、；：“”‘’（）《》〈〉·—…\.\,\!\?\-~～\s]+")

    def __init__(self, config):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.config = config
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        # ---- 歌词状态 ----
        self.history = LyricHistory()   # 已唱历史（离线回退用）
        self.lyrics: list[str] = []     # 联网取到的整首歌歌词
        self.lyric_times: list[int] = []  # 与 lyrics 一一对应的时间戳(毫秒)
        self.lyric_trans: list[str] = []  # 与 lyrics 一一对应的随歌词自带译文（双语对照）
        self._bilingual = False         # 双语对照歌词：只显示主要原文，不显示/不联网翻译
        self._foreign_lyrics = False    # 整首歌词是否为日/韩/英等外文（用于原文行/汉字匹配）
        self.lyric_index = None         # 当前句在整首歌词中的下标
        self.translations = {}          # 原文 -> 中文翻译缓存
        self.song_title = ""
        self.song_artist = ""
        self.player_name = ""
        self.status_text = "等待播放器…"
        # 时间轴： (单调时钟秒, 该秒对应的歌词毫秒, 下标)，用于按时切句
        self._anchor = None
        self._paused = False            # 播放器疑似暂停时冻结时间轴
        self._ocr_index = None          # 最近一次 OCR 对齐到的下标
        self._ocr_since = 0.0           # 该下标首次出现的时间
        self._fwd_index = None          # 待确认的前跳下标（大偏移纠错）
        self._fwd_since = 0.0
        self._back_index = None         # 待确认的回退下标（重播/拖动进度）
        self._back_since = 0.0
        self._song_at = 0.0             # 切歌时刻（无 OCR 时按歌曲开头推算）
        # 系统媒体会话时钟（首选）： (位置毫秒, 采样时单调时钟, 播放中, 倍速)
        self._media = None
        # 歌词来源与“当前句同步方式”：库歌词/无时间戳歌词由桌面歌词同步
        self._lyric_src = "online"
        self._ocr_sync = False
        self._sync_pos = None           # 上次同步时的媒体位置，用于发现拖动进度
        self._ocr_at = 0.0              # 最近一次收到 OCR 歌词的时刻
        self._sync_at = 0.0             # 最近一次库歌词换句的时刻
        self._pending_sync = None       # OCR 同步模式下延后切换：(目标下标, 首次检测时刻)
        self._jump_index = None         # 待确认的大跨度跳句目标
        self._jump_at = 0.0
        self._last_window = []          # 最近一次 OCR 窗口，供歌词晚到时定位当前句
        self._last_pick = 0
        self._last_confident = False
        self._orig_row = ""             # 外文歌：最近一次桌面原文行（用于无法匹配时顺序推进）
        self._orig_cand = ""            # 外文歌：疑似新原文行候选
        self._orig_cand_at = 0.0        # 候选首次出现时刻
        self._orig_cand_n = 0
        # ---- 交互状态 ----
        self._drag_pos = None           # 拖动起点
        self._resizing = False          # 是否正在拖拽缩放
        self._resize_start = None       # 缩放起点(全局坐标, 宽, 高)
        self._scroll_offset = 0.0       # 滚动动画偏移（1->0）

        # 切歌/换句时的滚动动画
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.valueChanged.connect(self._on_anim)

        # 100ms 时间轴：按 LRC 时间戳推进当前句，OCR 只做校准
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        self.apply_config()

    # ---- 配置应用 ----
    def apply_config(self):
        """按当前配置设置透明度、尺寸与位置。"""
        c = self.config
        self.setWindowOpacity(c["opacity"])
        self.setFixedWidth(c["width"])
        if c.get("height", 0) > 0:
            self.setFixedHeight(c["height"])  # 用户指定高度
        else:
            self._recalc_height()             # 自动高度
        self.move(c["x"], c["y"])
        self.update()

    def _font(self, size, bold=False):
        """构造统一的字体（关闭 hinting 让缩放更平滑）。"""
        f = QFont(self.config["font_family"], size)
        f.setBold(bold)
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        return f

    def _recalc_height(self):
        """按行数与字号自动计算面板高度。"""
        c = self.config
        line_h = QFontMetrics(self._font(c["font_size"])).height()
        slot = line_h + int(line_h * 0.55)  # 每行占位（含行距）
        title_h = QFontMetrics(self._font(self._title_size(), True)).height()
        artist_h = QFontMetrics(self._font(self._artist_size())).height()
        header = title_h + artist_h + 14
        self.setFixedHeight(header + c["line_count"] * slot + 28)

    def _title_size(self):
        return max(14, int(self.config["font_size"] * 0.62))

    def _artist_size(self):
        return max(11, int(self.config["font_size"] * 0.45))

    # ---- 公开槽函数 ----
    @staticmethod
    def _ratio(a, b):
        return difflib.SequenceMatcher(None, a or "", b or "").ratio()

    @classmethod
    def _detect_foreign(cls, lines):
        """整首歌词是否为日/韩/英等外文（日文汉字行占比高也会被假名行带出）。"""
        rows = [t for t in (lines or []) if t and not is_credit_line(t)]
        if not rows:
            return False
        n = len(rows)
        kana = sum(1 for t in rows if cls._KANA_RE.search(t) or cls._HANGUL_RE.search(t))
        latin = sum(1 for t in rows
                    if cls._LATIN_RE.search(t) and not cls._HAN_RE.search(t))
        return kana >= max(2, n * 0.12) or latin >= max(4, n * 0.30)

    @classmethod
    def _has_kana(cls, text):
        return bool(cls._KANA_RE.search(text or "") or cls._HANGUL_RE.search(text or ""))

    @classmethod
    def _looks_clean_zh(cls, text):
        """是否像干净的中文译文行（纯汉字/中文标点，没有外文假名、拉丁字母或乱码符号）。"""
        t = (text or "").strip()
        if not t or cls._has_kana(t) or cls._LATIN_RE.search(t):
            return False
        return bool(cls._CLEAN_ZH_RE.fullmatch(t))

    @classmethod
    def _foreign_primary(cls, rows, pick=0, confident=False):
        """外文歌桌面歌词窗口：找出“原文行”（而不是中文译文行）。

        双语布局通常上行是原文、下行是中文译文；中文 OCR 引擎识别假名常吐成
        ℃/数字/符号，译文行则保持干净的汉字。若窗口行带假名，优先按高亮行
        （高亮行带假名时）或第一条带假名的行；没有假名时按“译文行特征”区分。
        """
        if not rows:
            return None, 0
        if len(rows) == 1:
            return rows[0], 0
        pick = max(0, min(int(pick), len(rows) - 1))
        kana_flags = [cls._has_kana(t) for t in rows]
        if any(kana_flags):
            if confident and kana_flags[pick]:
                return rows[pick], pick
            idx = kana_flags.index(True)
            return rows[idx], idx
        zh_flags = [cls._looks_clean_zh(t) for t in rows]
        if all(zh_flags):
            # 两行都是纯汉字：上行通常是被汉字化的日文原文，下行是中文译文
            return rows[0], 0
        if not any(zh_flags):
            # 两行都带乱码符号（可能都是原文，双语翻译没开/或邻句窗口）：信高亮否则取首行
            idx = pick if confident else 0
            return rows[idx], idx
        if zh_flags[-1] and not zh_flags[0]:
            return rows[0], 0        # 上原文（乱码）+ 下中文译文
        if zh_flags[0] and not zh_flags[-1]:
            return rows[-1], len(rows) - 1
        idx = pick if confident else 0
        return rows[idx], idx

    @classmethod
    def _kanji_sim(cls, text, target):
        """日文 OCR 乱码时的汉字序列相似度。

        中文 OCR 把假名识别成乱码符号，但原文里的汉字大多能保留；
        按汉字子序列的覆盖率和相似度比对，可把乱码原文行对回歌词库原句。
        """
        if not text or not target:
            return 0.0
        full = difflib.SequenceMatcher(None, text, target).ratio()
        a = "".join(cls._HAN_RE.findall(text))
        b = "".join(cls._HAN_RE.findall(target))
        if not a or not b:
            return full
        sm = difflib.SequenceMatcher(None, a, b)
        matched = sum(bl.size for bl in sm.get_matching_blocks())
        if matched == 0:
            return full
        precision = matched / len(a)
        if len(b) <= 2 and matched < 2:
            # 目标句只有单个汉字：只靠一个汉字撞车太多，仍需整句相似
            return full if full >= 0.5 else min(full, 0.45)
        contain = matched / len(b)
        ratio_h = 2.0 * matched / (len(a) + len(b))
        # 精度权重压低：OCR 乱码会多吐出一些伪汉字，不能因此否定原文匹配
        return max(full, 0.55 * contain + 0.30 * ratio_h + 0.15 * precision)

    def set_song(self, title, artist, player):
        """切歌：清空历史、时间轴与整首歌词状态。"""
        self.song_title, self.song_artist, self.player_name = title, artist, player
        self.history.reset()
        self.lyrics, self.lyric_times, self.lyric_trans = [], [], []
        self._bilingual = False
        self._foreign_lyrics = False
        self.lyric_index = None
        self._anchor = None
        self._paused = False
        self._ocr_index = None
        self._ocr_since = 0.0
        self._fwd_index = None
        self._fwd_since = 0.0
        self._back_index = None
        self._back_since = 0.0
        self._sync_pos = None
        self._ocr_at = 0.0
        self._sync_at = 0.0
        self._pending_sync = None
        self._jump_index = None
        self._jump_at = 0.0
        self._last_window = []
        self._last_pick = 0
        self._last_confident = False
        self._orig_row = ""
        self._orig_cand = ""
        self._orig_cand_at = 0.0
        self._orig_cand_n = 0
        self._song_at = time.monotonic()
        self.update()

    def set_lyrics(self, title, artist, lines, source="online"):
        """收到联网整首歌词：加载文本与时间戳，尝试定位当前句。"""
        # 迟到的结果（歌曲已切换）直接丢弃
        if title != self.song_title or artist != self.song_artist:
            return
        if not self.config.get("online_lyrics", True):
            return
        now = time.monotonic()
        self.lyric_trans = []
        if lines and isinstance(lines[0], (tuple, list)) and is_timed_entry(lines[0]):
            self.lyric_times = [int(e[0]) for e in lines]
            self.lyrics = [str(e[1]) for e in lines]
            self.lyric_trans = [str(e[2]) if len(e) > 2 and e[2] else ""
                                for e in lines]
        elif lines and isinstance(lines[0], (tuple, list)):
            # 无时间戳的双语对照歌词：(原文, 译文)
            self.lyrics = [str(e[0]) for e in lines]
            self.lyric_trans = [str(e[1]) if len(e) > 1 and e[1] else ""
                                for e in lines]
            self.lyric_times = []
        else:
            # 兼容无时间戳的纯文本歌词（此时只能靠 OCR 定位）
            self.lyrics = list(lines or [])
            self.lyric_times = []
            self.lyric_trans = [""] * len(self.lyrics)
        self._bilingual = any(self.lyric_trans)
        self._foreign_lyrics = self._detect_foreign(self.lyrics)
        self.lyric_index = None
        self._anchor = None
        self._paused = False
        self._ocr_index = None
        self._ocr_since = 0.0
        self._fwd_index = None
        self._fwd_since = 0.0
        self._back_index = None
        self._back_since = 0.0
        self._orig_row = ""
        self._orig_cand = ""
        self._orig_cand_at = 0.0
        self._orig_cand_n = 0
        # 歌词库歌词（以及无时间戳歌词）的当前句由桌面歌词同步，内容仍用库内原文
        self._lyric_src = source
        self._ocr_sync = source == "library" or not self.lyric_times
        self._sync_pos = None
        self._ocr_at = now
        self._sync_at = 0.0
        self._pending_sync = None
        self._jump_index = None
        self._jump_at = 0.0
        # 歌词在切歌后很快到达：以切歌时刻为歌曲 0 点，OCR 失效也能按时推进
        if self.lyric_times and 0 <= now - self._song_at <= 20:
            self._anchor = (self._song_at, 0, -1)
        if self._ocr_sync:
            if self._last_window:
                self._sync_from_ocr(self._last_window, self._last_pick,
                                    self._last_confident)
            elif self.history.lines:
                self._sync_from_ocr([self.history.lines[-1]])
        elif self._last_window:
            self._apply_alignment(self._align_window(
                self._last_window, self._last_pick, self._last_confident))
        elif self.history.lines:
            self._apply_alignment(self._align(self.history.lines[-1]))
        self.update()

    def set_online_lyrics(self, flag):
        """开关“整首歌词（联网）”模式。"""
        if not flag:
            # 关闭：清空整首歌词，回退历史模式
            self.lyrics, self.lyric_times = [], []
            self.lyric_trans = []
            self._bilingual = False
            self._foreign_lyrics = False
            self.lyric_index = None
            self._anchor = None
            self._ocr_sync = False
            self._pending_sync = None
            self._orig_row = ""
            self._orig_cand = ""
            self._orig_cand_at = 0.0
            self._orig_cand_n = 0
            self.update()
        elif self.song_title and not self.lyrics:
            # 开启：若当前有歌且未加载，则请求联网获取
            self.online_lyrics_requested.emit(self.song_title, self.song_artist)

    def set_media_clock(self, sample):
        """系统媒体会话采样（首选时钟）；None 表示不可用，退回 OCR 推算。"""
        if sample is None:
            if self._media is not None:
                # 会话消失：把最后的位置固化回锚点，时钟不中断
                pos = self._media_position()
                self._media = None
                if pos is not None and self.lyric_times:
                    self._anchor = (time.monotonic(), pos, self.lyric_index or 0)
            return
        pos_ms, playing, rate, _dur, title, artist = sample
        if not self._media_matches_song(title, artist):
            # 媒体会话来自另一首歌/另一个播放器：不采用，避免拿错时钟
            self._media = None
            return
        self._media = (float(pos_ms), time.monotonic(), bool(playing), float(rate or 1.0))
        self._paused = False

    def _media_matches_song(self, title, artist):
        """核对媒体会话是否是当前显示的歌（宁可退回 OCR 也不拿错时钟）。"""
        if not title or not self.song_title:
            return True

        def n(s):
            return "".join(str(s or "").lower().split())

        nt, nm = n(title), n(self.song_title)
        if nt and nm and nt != nm and nt not in nm and nm not in nt:
            import difflib
            if difflib.SequenceMatcher(None, nt, nm).ratio() < 0.5:
                return False
        na, nb = n(artist), n(self.song_artist)
        if na and nb and na not in nb and nb not in na:
            import difflib
            if difflib.SequenceMatcher(None, na, nb).ratio() < 0.4:
                return False
        return True

    def _media_position(self, now=None):
        """媒体会话给出的播放位置（毫秒）；不可用或数据过旧时返回 None。"""
        if self._media is None:
            return None
        pos_ms, at, playing, rate = self._media
        now = time.monotonic() if now is None else now
        if now - at > 4.0:  # 采样线程停了：不能继续外推
            return None
        return pos_ms + ((now - at) * rate * 1000.0 if playing else 0.0)

    def _raw_position(self, now=None):
        """估算不含同步偏移的播放位置（毫秒）；无法估算时返回 None。

        优先用系统媒体会话的真实位置；拿不到时才用“锚点 + 墙钟”推算。
        """
        media = self._media_position(now)
        if media is not None:
            return media
        if self._anchor is not None:
            a_t, a_ms, _ = self._anchor
            now = time.monotonic() if now is None else now
            return a_ms + (now - a_t) * 1000.0
        t = time.monotonic()
        if self.lyric_times and 0 <= t - self._song_at <= 20:
            return (t - self._song_at) * 1000.0
        return None

    def _position_ms(self):
        """用于显示的播放位置：时间轴位置 + 用户同步偏移。"""
        pos = self._raw_position()
        if pos is None:
            return None
        return pos + float(self.config.get("sync_offset", 0.0)) * 1000.0

    def _align(self, current):
        """把当前演唱行定位到整首歌词列表中的下标，无法定位时返回 None。

        文本相似度优先；重复句（副歌）再按“离当前播放位置最近”挑选，
        这样歌曲中途加载歌词也不会落到第一次出现的位置。
        """
        if not self.lyrics or not current:
            return None

        def r(a, b):
            return difflib.SequenceMatcher(None, a, b).ratio()

        n = len(self.lyrics)
        pos = self._raw_position()
        best_score = -1.0
        best_i = None
        for i in range(n):
            v = r(current, self.lyrics[i])
            if v < 0.7:
                continue
            score = v
            if pos is not None and self.lyric_times:
                # 距播放位置越远扣分越多（最多 0.2），用于区分重复句
                score -= min(abs(self.lyric_times[i] - pos) / 15000.0, 0.2)
            if score > best_score + 1e-9:
                best_score, best_i = score, i
        return best_i

    def _align_window(self, window, pick=0, confident=True):
        """从 OCR 窗口找能与整首歌词对齐的一行。

        高亮可信时优先看判定行；不可信时优先看首行（窗口首行通常是当前句，
        如网易云的双行窗口是“原文 + 译文”，翻译行亮度略高会被误判为判定行）。
        """
        if not window:
            return None
        order = []
        if confident and 0 <= pick < len(window):
            order.append(window[pick])
        order.extend(window)
        for text in order:
            if text:
                idx = self._align(text)
                if idx is not None:
                    return idx
        return None

    def _sync_delay(self):
        """桌面歌词同步模式下同步偏移的延后秒数（负偏移 = 比高亮晚切换）。"""
        try:
            offset = float(self.config.get("sync_offset", 0.0) or 0.0)
        except (TypeError, ValueError):
            offset = 0.0
        return max(0.0, -offset)

    def _apply_pending_sync(self, now=None):
        """到点后应用 OCR 同步模式下延后的换句。"""
        pending = self._pending_sync
        if pending is None:
            return False
        index, since = pending
        now = time.monotonic() if now is None else now
        if now - since < self._sync_delay():
            return False
        self._pending_sync = None
        if not self.lyrics or index == self.lyric_index:
            return False
        self._jump_index = None
        self._paused = False
        self._sync_at = now
        self._set_index(index)
        self.update()
        return True

    def _reanchor(self, index):
        """以 OCR 观测重设时间轴：观测时刻回推 OCR 滞后，得到该句的真实起点。"""
        if not self.lyric_times:
            return
        index = max(0, min(int(index), len(self.lyric_times) - 1))
        self._anchor = (time.monotonic() - self._OCR_LAG,
                        self.lyric_times[index], index)

    def _nudge_phase(self, index, now):
        """用一次真实的换句观测微调整首歌的相位，纠正整体偏早/偏晚。

        观测时刻约等于“该句起点 + OCR 滞后”，与时间轴当前位置对比即可得到
        相位误差；小误差不动，大误差限幅修正，避免把误读当成跳转。
        """
        if self._anchor is None or not self.lyric_times:
            return
        pos = self._raw_position(now)
        if pos is None:
            return
        err = (self.lyric_times[index] + self._OCR_LAG * 1000.0) - pos
        if abs(err) < self._PHASE_DEADZONE * 1000.0:
            return
        err = max(-self._PHASE_CLAMP * 1000.0,
                  min(self._PHASE_CLAMP * 1000.0, err))
        a_t, a_ms, idx = self._anchor
        self._anchor = (a_t, a_ms + err, idx)

    def _set_index(self, index):
        """更新当前句下标（只负责显示，不调整时间轴）。"""
        if not self.lyrics:
            return
        index = max(0, min(int(index), len(self.lyrics) - 1))
        self.lyric_index = index
        self._pending_sync = None
        self._scroll_to_new()
        self._announce_current()

    def _apply_alignment(self, index, transition=False):
        """处理一次 OCR 对齐结果。

        时间轴负责逐句推进；OCR 只在三种情况下介入：
        - 尚未定位（歌曲中途加载）：以 OCR 为起点重锚；
        - 暂停恢复 / 大偏移（拖动进度、重播）：确认后重锚；
        - 真实换句时微调相位（纠正整首歌偏早/偏晚）。
        OCR 比时间轴“超前”且差距不大时一律忽略——播放器桌面歌词的高亮
        常比真实演唱早半句，若直接跟随就会半句一跳。
        """
        if index is None:
            return
        now = time.monotonic()
        if index != self._ocr_index:
            self._ocr_index = index
            self._ocr_since = now
        if self._media_position(now) is not None:
            return  # 有真实播放位置时，OCR 不参与切句
        if self._paused:
            # 恢复播放后 OCR 给出的位置最可靠，重新对时
            self._paused = False
            self._reanchor(index)
            self._set_index(index)
            return
        if self.lyric_index is None:
            self._reanchor(index)
            self._set_index(index)
            return
        cur = self.lyric_index
        if index == cur:
            if transition:
                self._nudge_phase(index, now)
            return
        if index > cur:
            pos = self._raw_position(now)
            if pos is None:
                return
            desync = self.lyric_times[index] - pos
            if desync <= self._SEEK_DESYNC * 1000.0:
                return  # OCR 领先时间轴：等时间轴自己推进到该句
            # 大偏移（拖动进度）：需持续确认后再重锚
            if self._fwd_index != index:
                self._fwd_index = index
                self._fwd_since = now
                return
            if now - self._fwd_since >= self._CONFIRM:
                self._fwd_index = None
                self._reanchor(index)
                self._set_index(index)
            return
        # 回退：仅落后一句通常是 OCR 确认延迟；但若正好是真实换句观测（transition）
        # 且时间轴只领先一行，说明时间轴整体提前：按观测重锚并把当前句退回。
        if cur - index == 1 and transition:
            self._reanchor(index)
            self._set_index(index)
            return
        if cur - index < 2:
            return
        if self._back_index != index:
            self._back_index = index
            self._back_since = now
            return
        if now - self._back_since >= self._CONFIRM:
            self._back_index = None
            self._reanchor(index)
            self._set_index(index)

    def _apply_sync_target(self, index, now, cur, seek):
        """应用 OCR 同步目标（负同步偏移时先挂起，到点再由 _tick 应用）。"""
        if cur is not None and not seek and self._sync_delay() > 0:
            if self._pending_sync is None or self._pending_sync[0] != index:
                self._pending_sync = (index, now)
            elif now - self._pending_sync[1] >= self._sync_delay():
                self._apply_pending_sync(now)
            return False
        self._pending_sync = None
        self._paused = False
        self._sync_at = now
        self._set_index(index)
        self.update()
        return True

    def _reset_orig_tracking(self, row=""):
        """重置外文原文行的顺序推进状态。"""
        self._orig_row = row or ""
        self._orig_cand = ""
        self._orig_cand_at = 0.0
        self._orig_cand_n = 0

    def _confirm_foreign_new_line(self, now, orig):
        """判断外文桌面歌词的原文行是否确实换到了新的一句。

        OCR 对同一句的抖动变体相似度通常很高；出现明显不同的新行后，
        连续两次读到或稳定 0.7 秒即确认换句（供乱码匹配不上时顺序推进）。
        """
        if not orig:
            return False
        if not self._orig_row:
            self._orig_row = orig
            self._orig_cand = ""
            self._orig_cand_at = 0.0
            self._orig_cand_n = 0
            return False
        if self._ratio(orig, self._orig_row) >= 0.5:
            self._orig_cand = ""
            self._orig_cand_at = 0.0
            self._orig_cand_n = 0
            return False
        if self._orig_cand and self._ratio(orig, self._orig_cand) >= 0.5:
            self._orig_cand = orig
            self._orig_cand_n += 1
        else:
            self._orig_cand = orig
            self._orig_cand_at = now
            self._orig_cand_n = 1
        if self._orig_cand_n >= 2 or (
                self._orig_cand_at and now - self._orig_cand_at >= 0.7):
            self._orig_row = orig
            self._orig_cand = ""
            self._orig_cand_at = 0.0
            self._orig_cand_n = 0
            return True
        return False

    def _flush_foreign_candidate(self, now=None):
        """外文原文新行只出现一次（去重后不再重复）时，稳定超时后确认换句。"""
        if not (self._ocr_sync and self._foreign_lyrics and self._orig_cand):
            return
        now = time.monotonic() if now is None else now
        if self._orig_cand_at and now - self._orig_cand_at < 0.7:
            return
        orig = self._orig_cand
        if not self._orig_row or self._ratio(orig, self._orig_row) >= 0.5:
            self._orig_cand = ""
            self._orig_cand_at = 0.0
            self._orig_cand_n = 0
            return
        cur = self.lyric_index
        self._orig_row = orig
        self._orig_cand = ""
        self._orig_cand_at = 0.0
        self._orig_cand_n = 0
        if cur is None or not self.lyrics:
            return
        target = min(len(self.lyrics) - 1, cur + 1)
        if target != cur:
            self._apply_sync_target(target, now, cur, False)
            self.update()

    def _flush_pending_jump(self, now):
        """弱匹配的大跨度跳句稳定一段时间后自动确认，避免去重导致永远卡在待确认。"""
        if self._jump_index is None or now - self._jump_at < 0.7:
            return
        target = self._jump_index
        self._jump_index = None
        if self.lyrics and target != self.lyric_index:
            self._apply_sync_target(target, now, self.lyric_index, False)
            self.update()

    def _sync_from_ocr(self, window, pick=0, confident=False):
        """歌词库/无时间戳歌词：用桌面歌词窗口同步当前句。

        显示内容始终是库内原文；OCR 只提供“唱到哪一句”。规则：
        - 中文歌：高亮可信直接采信高亮行；否则当前句仍在窗口里就不前跳；
        - 外文歌（日文等）：QQ/网易云桌面歌词常是“原文行 + 中文译文行”，
          只取原文行同步与匹配，避免把中文译文当原文/当成只显示中文；
          中文 OCR 把假名识别成乱码时，用保留的汉字按汉字序列匹配整首歌词；
        - 某句乱码太重完全匹配不上时，按原文行稳定换句顺序推进一句，避免卡死；
          本地窗口匹配不到时会扩大整首搜索，防止卡住后突然跳十几秒；
        - 制作名单行过滤；大跨度弱匹配跳句需稳定确认（拖动进度立即生效）。
        """
        if not self.lyrics or not window:
            return
        old_pick_text = window[max(0, min(int(pick), len(window) - 1))]
        window = [t for t in window if t and not is_credit_line(t)]
        if not window:
            return
        if old_pick_text in window:
            pick = window.index(old_pick_text)
        else:
            pick = max(0, min(int(pick), len(window) - 1))
            confident = False
        cur = self.lyric_index
        now = time.monotonic()
        media = self._media_position(now)
        seek = False
        if media is not None:
            if self._sync_pos is not None and abs(media - self._sync_pos) > 4000:
                seek = True
            self._sync_pos = media

        hint = str(self.config.get("current_line_pick", "auto"))
        if hint == "first":
            pick, confident = 0, True
        elif hint == "last":
            pick, confident = len(window) - 1, True
        pick = max(0, min(int(pick), len(window) - 1))

        foreign = self._foreign_lyrics
        orig_for_track = None
        index, score = None, 0.0
        if foreign:
            primary, pidx = self._foreign_primary(window, pick, confident)
            if not primary:
                return
            # 窗口只剩单独一行中文译文（日文原文行暂缺）：不采信、不喂给历史
            if len(window) == 1 and self._looks_clean_zh(primary) and not seek:
                return
            orig_for_track = primary
            if (not confident and cur is not None and not seek
                    and now - self._sync_at <= 20.0):
                cur_views = [self.lyrics[cur]]
                baked = self._baked_translation(cur)
                if baked:
                    cur_views.append(baked)
                if any(self._ratio(v, t) >= 0.88
                       for v in cur_views for t in window):
                    self._jump_index = None
                    self._pending_sync = None
                    self._orig_cand = ""
                    self._orig_cand_at = 0.0
                    self._orig_cand_n = 0
                    return
            index, score, _ = self._match_pair_score(
                [primary], cur, seek, allow_kanji=True)
            if index is None:
                for i, t in enumerate(window):
                    if i == pidx or not t or t == primary:
                        continue
                    index, score, _ = self._match_pair_score(
                        [t], cur, seek, allow_kanji=True)
                    if index is not None:
                        break
        else:
            if (not confident and cur is not None and not seek
                    and now - self._sync_at <= 20.0):
                # 当前句只要还在窗口任意一行里，就视为尚未换句
                cur_views = [self.lyrics[cur]]
                baked = self._baked_translation(cur)
                if baked:
                    cur_views.append(baked)
                if any(self._ratio(v, t) >= 0.88
                       for v in cur_views for t in window):
                    self._jump_index = None
                    self._pending_sync = None
                    return
            if len(window) >= 2 and (
                    not confident or self.player_name == "QQ音乐"):
                # QQ音乐桌面歌词是「当前句 + 下一句预告」两行，当前句不一定在上面
                # （按句序奇偶固定槽位），且卡拉OK渐变会让高亮判定误选预告句。
                # 两种行序都做一次成对匹配，成对加分会让靠前的那句（当前句）胜出。
                index, score, total = self._match_pair_score(
                    window, cur, seek, allow_kanji=False)
                index2, score2, total2 = self._match_pair_score(
                    window[::-1], cur, seek, allow_kanji=False)
                if index2 is not None and (
                        index is None or total2 > total + 1e-6 or (
                            abs(total2 - total) <= 1e-6 and index2 < index)):
                    index, score = index2, score2
            else:
                incoming = window[pick:] if confident else window
                index, score, _ = self._match_pair_score(
                    incoming, cur, seek, allow_kanji=False)
                if index is None and confident and pick > 0:
                    # 高亮行没匹配上（如译文与库内译文版本不同）：退回整窗匹配
                    index, score, _ = self._match_pair_score(
                        window, cur, seek, allow_kanji=False)

        if index is None:
            if foreign and orig_for_track and cur is not None and not seek:
                if self._confirm_foreign_new_line(now, orig_for_track):
                    target = min(len(self.lyrics) - 1, cur + 1)
                    if target != cur:
                        self._apply_sync_target(target, now, cur, seek)
            return
        if foreign and orig_for_track:
            self._reset_orig_tracking(orig_for_track)
        if index == cur:
            self._jump_index = None
            self._pending_sync = None
            return
        # 大跨度弱匹配跳句需连续两次/稳定确认；高匹配或拖动进度立即应用
        if cur is not None and not seek and abs(index - cur) > 2:
            strong = confident or score >= 0.60
            if not strong:
                if not (self._jump_index == index and now - self._jump_at <= 3.0):
                    self._jump_index = index
                    self._jump_at = now
                    return
        self._jump_index = None
        # 同步偏移为负时：桌面歌词高亮切到新句后，延后相应秒数再切换，
        # 用来修正网易云等桌面歌词高亮先于演唱的问题；拖动进度/首次定位不延后
        self._apply_sync_target(index, now, cur, seek)

    def _match_pair(self, incoming, cur, seek):
        """兼容入口：返回匹配到的下标。"""
        return self._match_pair_score(incoming, cur, seek,
                                      allow_kanji=self._foreign_lyrics)[0]

    def _match_pair_score(self, incoming, cur, seek, allow_kanji=False):
        """把 OCR 的当前句（及其预告句）匹配到歌词库中的下标。

        返回 (下标, 主行基础相似度, 含下一句预告加分的总得分)。
        双语对照歌词的每句可能是原文或译文（桌面歌词窗口常两行都显示，
        且高亮在译文上），因此原文与随歌词自带的译文都参与匹配。
        外文歌 allow_kanji=True 时额外用汉字序列相似度匹配 OCR 乱码原文行。
        """
        if not incoming:
            return None, 0.0, 0.0
        current = incoming[0]
        nxt = next((t for t in incoming[1:] if t), None)
        n = len(self.lyrics)

        def r(a, b):
            return difflib.SequenceMatcher(None, a or "", b or "").ratio()

        def sim(text, i):
            v = r(text, self.lyrics[i])
            trans = self._baked_translation(i)
            if trans:
                v = max(v, r(text, trans))
            if allow_kanji:
                v = max(v, self._kanji_sim(text, self.lyrics[i]))
            return v

        threshold = 0.48 if allow_kanji else 0.5

        def search(lo, hi, far_penalty):
            best_i, best_score, best_base = None, 0.0, 0.0
            for i in range(lo, hi):
                base = sim(current, i)
                if base < threshold:
                    continue
                v = base
                if nxt and i + 1 < n:
                    # 桌面歌词的第二行可能是当前句自己的译文，不算下一句的加分
                    if nxt not in (self.lyrics[i], self._baked_translation(i)):
                        v += 0.5 * sim(nxt, i + 1)
                # 轻微偏好顺序推进：避免重复句在窗口内来回跳
                if cur is not None:
                    if i > cur + 1:
                        v -= 0.01 * (i - cur - 1)
                    elif i < cur:
                        v -= 0.02 * (cur - i)
                    if far_penalty:
                        v -= min(abs(i - cur) * 0.004, 0.18)
                if v > best_score + 1e-9 or (
                        cur is not None and best_i == cur and i == cur + 1
                        and abs(v - best_score) <= 1e-9):
                    # 相邻两句极像（如只差一个假名）时优先推进到下一句
                    best_i, best_score, best_base = i, v, base
            return best_i, best_base, best_score

        if cur is not None and not seek:
            lo = max(0, cur - 3)
            hi = min(n, cur + 13)
            best_i, best_base, best_total = search(lo, hi, far_penalty=False)
            if best_i is None:
                # 掉队太多时本地窗口（原为 +8 行）永远追不上：扩大整首搜索
                best_i, best_base, best_total = search(0, n, far_penalty=True)
                if (allow_kanji and best_i is not None
                        and best_base < 0.60):
                    # 外文乱码里的汉字偶合容易误配到远处的句子；
                    # 远处匹配证据不足时宁可交给原文行顺序推进，避免跳句/回跳
                    best_i = None
        else:
            best_i, best_base, best_total = search(0, n, far_penalty=False)
        if best_i is None or best_base < threshold:
            return None, 0.0, 0.0
        return best_i, best_base, best_total

    def _baked_translation(self, index):
        """库里随歌词自带的中文译文（双语对照歌词）；没有返回空串。"""
        if index is not None and 0 <= index < len(self.lyric_trans):
            return self.lyric_trans[index] or ""
        return ""

    def _announce_current(self):
        """当前句变化时，按需请求翻译（双语对照歌词只显示原文，不联网翻译）。"""
        if (self.config["translate_enabled"] and self.lyrics
                and self.lyric_index is not None and not self._bilingual):
            self.request_translation.emit(self.lyrics[self.lyric_index])

    def _scroll_to_new(self):
        """换句滚动动画。"""
        self._anim.stop()
        self._scroll_offset = 1.0
        self._anim.setStartValue(1.0)
        self._anim.setEndValue(0.0)
        self._anim.start()

    def _tick(self):
        """每 100ms 按时间轴推进当前句；无真实播放位置时用 OCR 判暂停。"""
        if self._pending_sync is not None:
            self._apply_pending_sync()  # 未到点则继续等下一次 tick
        if not self.lyrics:
            return
        now = time.monotonic()
        if self._ocr_sync:
            self._flush_foreign_candidate(now)
            self._flush_pending_jump(now)
        if not self.lyric_times:
            return
        if self._ocr_sync:
            # 库歌词/无时间戳歌词的当前句由桌面歌词同步；
            # 仅当长时间收不到 OCR（如桌面歌词被关掉）且歌词带时间戳时才退回时间轴
            if time.monotonic() - self._ocr_at <= 15.0:
                return
        target = self._position_ms()
        if target is None:
            return
        media = self._media_position(now) is not None
        n = len(self.lyrics)

        if self.lyric_index is None:
            # 尚未定位：等时间轴走到第一句再进入
            i = -1
            for j in range(n):
                if self.lyric_times[j] <= target:
                    i = j
                else:
                    break
            if i >= 0:
                self._set_index(i)
                self.update()
            return

        if self._paused and not media:
            return

        # 先按时推进到“应显示”的句子，但不急着应用
        cur = self.lyric_index
        i = cur
        while i + 1 < n and self.lyric_times[i + 1] <= target:
            i += 1

        if not media:
            # 暂停检测：本应换句，但 OCR 已落后且长期没动 -> 判定播放器暂停
            if i > cur and self._ocr_index is not None and i > self._ocr_index:
                ref = self._ocr_index
                gap = ((self.lyric_times[ref + 1] - self.lyric_times[ref]) / 1000.0
                       if ref + 1 < n else 8.0)
                if now - self._ocr_since > max(3.0, gap + 1.2):
                    self._paused = True
                    return

        if i > cur:
            self._set_index(i)
            self.update()

    def _rows(self, focus, after):
        """生成要显示的歌词行。

        有整首歌词且已定位 -> 以当前句为中心取前后若干行（上方已唱、下方待唱）；
        整首歌词已加载但尚未定位（片头/刚切歌）不显示 OCR 历史，避免把制作名单、
        中文译文当成歌词刷出来；没有整首歌词时才回退到历史模式。
        """
        if self.lyrics:
            if self.lyric_index is None:
                return []
            idx = self.lyric_index
            rows = []
            for k in range(focus + 1 + after):
                i = idx - focus + k
                if 0 <= i < len(self.lyrics):
                    rows.append((k - focus, self.lyrics[i], i == idx))
            return rows
        return self.history.window(focus, after)

    def feed_lyrics(self, window, pick=0, confident=False):
        """接收一次识别结果（窗口全部行 + 当前句判定）。

        历史模式按判定行追加；库歌词/无时间戳歌词由窗口同步当前句。
        """
        window = [t for t in (window or []) if t]
        if not window:
            return
        pick = max(0, min(int(pick), len(window) - 1))
        self._ocr_at = time.monotonic()
        self._last_window = list(window)
        self._last_pick = pick
        self._last_confident = bool(confident)
        advanced = False
        if self._foreign_lyrics:
            # 外文歌只把原文行喂给历史，中文译文行不进历史（避免只显示中文）
            primary, pidx = self._foreign_primary(window, pick, confident)
            if primary and not (len(window) == 1 and self._looks_clean_zh(primary)):
                hist_rows = [primary] + [
                    t for i, t in enumerate(window)
                    if i != pidx and not self._looks_clean_zh(t)]
                advanced = self.history.feed(hist_rows)
        else:
            rows = [t for t in window if not is_credit_line(t)]
            if rows:
                hp = rows.index(window[pick]) if window[pick] in rows else 0
                advanced = self.history.feed(rows[hp:])
        # 出现新句 -> 触发滚动动画；只有“真实换句”才允许用于相位校准
        if advanced:
            self._scroll_to_new()
        if self._ocr_sync:
            self._sync_from_ocr(window, pick, confident)
        else:
            self._apply_alignment(
                self._align_window(window, pick, confident), transition=advanced)
        self.update()

    def on_translation(self, original, chinese):
        """收到翻译结果：缓存并重绘。"""
        self.translations[original] = chinese
        self.update()

    def set_status(self, text):
        """更新状态提示（无歌词时显示）。"""
        self.status_text = text
        self.update()

    def set_locked(self, locked):
        """锁定/解锁：锁定后鼠标穿透，不影响游戏操作。"""
        self.config["locked"] = locked
        win32.make_click_through(int(self.winId()), locked)
        self.update()

    # ---- 滚动动画 ----
    def _on_anim(self, v):
        self._scroll_offset = float(v)
        self.update()

    def get_scroll(self):
        return self._scroll_offset

    def set_scroll(self, v):
        self._scroll_offset = v

    scrollOffset = Property(float, get_scroll, set_scroll)

    # ---- 窗口事件 ----
    def showEvent(self, e):
        """显示时恢复穿透状态并置顶。"""
        super().showEvent(e)
        hwnd = int(self.winId())
        win32.make_click_through(hwnd, self.config["locked"])
        win32.keep_topmost(hwnd)

    def _on_grip(self, pos):
        """判断是否点在右下角缩放热区。"""
        return pos.x() >= self.width() - 22 and pos.y() >= self.height() - 22

    def mousePressEvent(self, e):
        """解锁状态下：右下角开始缩放，其余区域开始拖动。"""
        if self.config["locked"] or e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position().toPoint()
        if self._on_grip(pos):
            self._resizing = True
            self._resize_start = (e.globalPosition().toPoint(), self.width(), self.height())
            return
        self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        """处理缩放 / 拖动 / 光标形状。"""
        if self.config["locked"]:
            return
        if self._resizing and self._resize_start:
            gp, sw, sh = self._resize_start
            cur = e.globalPosition().toPoint()
            nw = max(240, sw + (cur.x() - gp.x()))
            nh = max(120, sh + (cur.y() - gp.y()))
            self.setFixedWidth(nw)
            self.setFixedHeight(nh)
            self.config["width"], self.config["height"] = nw, nh
            self.update()
            return
        if self._drag_pos:
            p = e.globalPosition().toPoint() - self._drag_pos
            self.move(p)
            self.config["x"], self.config["y"] = p.x(), p.y()
            return
        pos = e.position().toPoint()
        self.setCursor(Qt.CursorShape.SizeFDiagCursor
                       if self._on_grip(pos) else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, e):
        """结束缩放/拖动；缩放结束通知外部刷新设置面板。"""
        if self._resizing:
            self._resizing = False
            self._resize_start = None
            self.geometry_changed.emit()
        self._drag_pos = None

    def mouseDoubleClickEvent(self, e):
        """双击面板重新锁定。"""
        if not self.config["locked"]:
            self.set_locked(True)

    # ---- 绘制 ----
    def paintEvent(self, _):
        """绘制：半透明圆角背景 + 标题抬头 + 居中歌词列 + 当前句翻译。"""
        c = self.config
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        w, h = self.width(), self.height()

        # 1) 背景：圆角矩形，按 bg_opacity 半透明
        bg_alpha = int(c["bg_opacity"] * 255)
        if bg_alpha > 0:
            path = QPainterPath()
            path.addRoundedRect(QRectF(0, 0, w, h), 16, 16)
            bg = QColor(c["bg_color"])
            bg.setAlpha(bg_alpha)
            p.fillPath(path, bg)

        pad = 24
        # 文字对齐方式
        align = {"left": Qt.AlignmentFlag.AlignLeft,
                 "center": Qt.AlignmentFlag.AlignHCenter,
                 "right": Qt.AlignmentFlag.AlignRight}.get(
                     c["align"], Qt.AlignmentFlag.AlignHCenter)
        tw = w - pad * 2

        # 2) 抬头：歌名（粗）+ 歌手（淡）
        title_font = self._font(self._title_size(), True)
        artist_font = self._font(self._artist_size())
        title_h = QFontMetrics(title_font).height()
        artist_h = QFontMetrics(artist_font).height()
        p.setFont(title_font)
        p.setPen(QColor(255, 255, 255, 235))
        p.drawText(QRectF(pad, 12, tw, title_h),
                   align | Qt.AlignmentFlag.AlignVCenter, self.song_title or "未在播放")
        p.setFont(artist_font)
        p.setPen(QColor(255, 255, 255, 140))
        p.drawText(QRectF(pad, 12 + title_h + 2, tw, artist_h),
                   align | Qt.AlignmentFlag.AlignVCenter, self.song_artist or "")
        header_bottom = 12 + title_h + 2 + artist_h + 12

        line_font = self._font(c["font_size"])
        line_h = QFontMetrics(line_font).height()
        slot = line_h + int(line_h * 0.55)
        focus = (c["line_count"] - 1) // 2
        after = c["line_count"] - 1 - focus
        offset_px = self._scroll_offset * slot
        # 当前句固定在中间焦点行，上方为已唱、下方为待唱
        current_y = header_bottom + focus * slot + offset_px

        rows = self._rows(focus, after)
        if not rows:
            p.setFont(line_font)
            p.setPen(QColor(255, 255, 255, 120))
            msg = self.status_text or "♪ 纯音乐 / 等待歌词 ♪"
            if self.lyrics and self.lyric_index is None:
                msg = "♪ 正在同步歌词… ♪"
            p.drawText(QRectF(pad, current_y, tw, line_h),
                       align | Qt.AlignmentFlag.AlignVCenter, msg)
            self._draw_grip(p, w, h, pad)
            p.end()
            return

        base = QColor(c["text_color"])
        accent = QColor(c["highlight_color"])
        projection = c.get("display_mode", "flat") == "projection"
        s = min(1.0, max(0.0, c.get("depth", 70) / 100)) if projection else 0.0
        # 3) 歌词列：遍历窗口行，按相对偏移定位
        if projection:
            # 立体投影：整列做透视变换（上远下近、略向左偏航）
            p.save()
            p.setTransform(self._projection_transform(w, h, header_bottom))
            self._draw_projection_glow(p, w, h, current_y, line_h, accent, s)
        for rel, line, is_current in rows:
            y = current_y + rel * slot
            if y + line_h < header_bottom - slot or y > h:
                continue  # 超出可视区域，跳过
            if is_current:
                # 当前句：投影模式下再放大一点，像离观众更近
                size = c["font_size"] + max(0, int(3 * s)) if projection else c["font_size"]
                font = self._font(size, True)
                col, alpha = accent, 255
            else:
                font = line_font
                col = base
                if projection:
                    # 越往上的“过去句”淡出更快，强化向远处收拢的纵深感
                    alpha = max(55, int(235 - abs(rel) * (34 if rel >= 0 else 48)))
                else:
                    alpha = max(60, 235 - abs(rel) * 38)
            p.setFont(font)
            if projection:
                # 立体投影：按距离给多层错位深阴影，文字像“浮”在投影幕上
                d = (1.0 + 3.6 * s) * max(0.4, 1 - abs(rel) * 0.08)
                p.setPen(QColor(0, 0, 0, 145))
                p.drawText(QRectF(pad + d, y + d, tw, line_h),
                           align | Qt.AlignmentFlag.AlignVCenter, line)
                p.setPen(QColor(0, 0, 0, 80))
                p.drawText(QRectF(pad + d * 0.42, y + d * 0.42, tw, line_h),
                           align | Qt.AlignmentFlag.AlignVCenter, line)
            else:
                # 柔和描影，保证在复杂游戏画面上也清晰
                p.setPen(QColor(0, 0, 0, 150))
                p.drawText(QRectF(pad + 1.5, y + 1.5, tw, line_h),
                           align | Qt.AlignmentFlag.AlignVCenter, line)
            if is_current and projection and s > 0:
                # 当前句：八向黑色描边（参考图那种立体字效果）+ 强调色辉光
                p.setPen(QColor(0, 0, 0, 150))
                for dx, dy in ((-1.5, 0), (1.5, 0), (0, -1.5), (0, 1.5),
                               (-1, -1), (1, 1), (-1, 1), (1, -1)):
                    p.drawText(QRectF(pad + dx, y + dy, tw, line_h),
                               align | Qt.AlignmentFlag.AlignVCenter, line)
                halo = QColor(accent)
                halo.setAlpha(int(46 * s))
                p.setPen(halo)
                for dx, dy in ((-2.5, 0), (2.5, 0), (0, -2.5), (0, 2.5)):
                    p.drawText(QRectF(pad + dx, y + dy, tw, line_h),
                               align | Qt.AlignmentFlag.AlignVCenter, line)
            draw = QColor(col)
            draw.setAlpha(alpha)
            p.setPen(draw)
            p.drawText(QRectF(pad, y, tw, line_h),
                       align | Qt.AlignmentFlag.AlignVCenter, line)
            # 当前句下方：显示中文翻译（小字；双语对照歌词只显示原文，不显示译文）
            if is_current and c["translate_enabled"] and not self._bilingual:
                zh = self.translations.get(line)
                if zh:
                    p.setFont(self._font(max(10, int(c["font_size"] * 0.5))))
                    p.setPen(QColor(255, 255, 255, 175))
                    p.drawText(QRectF(pad, y + line_h, tw, slot - line_h),
                               align | Qt.AlignmentFlag.AlignVCenter, zh)
        if projection:
            p.restore()
        self._draw_grip(p, w, h, pad)
        p.end()

    def _projection_quad(self, w, h, top):
        """计算投影四边形：上窄下宽、整体略向左收（带一点偏航感）。

        返回 (源矩形, 目标梯形, 强度) 或 None；强度 0 时视为平面。
        """
        s = min(1.0, max(0.0, self.config.get("depth", 70) / 100))
        bottom = h - 4
        if s <= 0.01 or bottom - top < 40:
            return None
        src = QPolygonF([QPointF(0, top), QPointF(w, top),
                         QPointF(w, bottom), QPointF(0, bottom)])
        tl = w * 0.015 * s         # 顶部左边略靠左
        tr = w * (1 - 0.21 * s)    # 顶部右边大幅收窄 -> 远处变小
        bl = w * 0.075 * s         # 底部左边稍靠右 -> 左边缘向下斜（偏航感）
        br = w * (1 - 0.02 * s)
        drop = (bottom - top) * 0.10 * s  # 顶部下移，制造纵深远近
        dst = QPolygonF([QPointF(tl, top + drop), QPointF(tr, top + drop),
                         QPointF(br, bottom), QPointF(bl, bottom)])
        return src, dst, s

    def _projection_transform(self, w, h, top):
        """把歌词区域映射到透视梯形，模拟向后倾斜的投影平面。"""
        quad = self._projection_quad(w, h, top)
        if quad is None:
            return QTransform()
        src, dst, _ = quad
        t = QTransform()
        return t if QTransform.quadToQuad(src, dst, t) else QTransform()

    def _draw_projection_glow(self, p, w, h, current_y, line_h, accent, s):
        """当前句后方一层很淡的光晕（暗示上方有“光源”照下来）。"""
        if s <= 0:
            return
        cy = current_y + line_h / 2
        grad = QRadialGradient(QPointF(w / 2, cy), max(w * 0.30, 100))
        inner = QColor(accent)
        inner.setAlpha(int(24 * s))
        mid = QColor(accent)
        mid.setAlpha(int(7 * s))
        outer = QColor(accent)
        outer.setAlpha(0)
        grad.setColorAt(0.0, inner)
        grad.setColorAt(0.55, mid)
        grad.setColorAt(1.0, outer)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawEllipse(QRectF(w * 0.12, cy - line_h * 1.1, w * 0.76, line_h * 2.2))
        p.setBrush(Qt.BrushStyle.NoBrush)

    def _draw_grip(self, p, w, h, pad):
        """解锁状态下在右下角画缩放提示（斜线）。"""
        if self.config["locked"]:
            return
        p.setPen(QColor(255, 255, 255, 120))
        for i in range(3):
            d = 5 + i * 5
            p.drawLine(w - 10 - d, h - 10, w - 10, h - 10 - d)