"""联网获取整首歌词（目前数据源为网易云音乐）。

思路：用“歌名 + 歌手”搜索歌曲，取最匹配的一条，再拉取 LRC 歌词，
解析为 (毫秒时间, 文本) 列表并过滤制作名单等非歌词行。任何一步失败都
静默返回空列表，由上层（悬浮窗）自动回退到滚动历史模式。
"""
import difflib
import html
import json
import queue
import re
import urllib.parse
import urllib.request
import zlib

from PySide6.QtCore import QThread, Signal

# 请求头：伪装成浏览器，避免接口拒绝
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://music.163.com/",
}
# 行首连续的时间标签，如 "[00:12.34][01:20.00]"
_TAG_RE = re.compile(r"^(?:\[[^\]]*\])+")
# 单个时间标签，如 "[00:12.34]"（分隔符可为 . 或 :，小数 1~3 位）
_TIME_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_NORM_RE = re.compile(r"[\s]+")
# 制作名单/版权行：作词、作曲、编曲、混音、监制……
_CREDIT_RE = re.compile(
    r"^\s*(作词|作曲|编曲|词曲|词|曲|混音|母带|录音|和声|制作人|制作|监制|出品人|出品|发行|"
    r"吉他|贝斯|鼓|键盘|弦乐|乐器|配唱|后期|统筹|企划|策划|宣传|艺人|演唱|原唱|翻唱|人声|伴唱|"
    r"封面|推广|摄影|美术|设计|录音师|录音室|混音室|混缩|音频编辑|声音技术|指挥|版权|声明|"
    r"OP|SP)\s*[:：#＃·]", re.IGNORECASE)
# 强署名标签：OCR 常把冒号吃掉（如“作词天赐”“制作黄成成”），或改用空格 / # / / 分隔，
# 这些词位于行首基本都是制作名单，不要求后面有冒号。
_CREDIT_PREFIX_RE = re.compile(
    r"^\s*(作词|作曲|编曲|词曲|编曲制作|作词作曲|混音|母带|录音师|录音室|混音室|混音师|"
    r"制作人|制作|监制|出品人|联合出品|音乐出品|总出品|封面设计|音频编辑|人声录音|"
    r"配唱制作|后期制作|艺人统筹|版权声明|著作权|企划|策划|统筹|宣传|发行)\s*[:：#＃·/\-－]?\s*",
    re.IGNORECASE)
# 版权声明行（如“TME享有本翻译作品的著作权”）
_COPYRIGHT_RE = re.compile(
    r"TME享有|本翻译作品|著作权|版权所有|未经许可不得|未经授权|不得翻唱|"
    r"all rights reserved", re.IGNORECASE)
# 英文制作名单标签（如“Recording & Mix：…”“Executive Produce：…”）
_EN_CREDIT_RE = re.compile(
    r"^\s*(?:Executive\s+Produce\w*|Sound\s+Produce\w*|Recording(?:\s*(?:&|and)\s*\w+)?|"
    r"Mix(?:ing)?|Master(?:ing)?|Producer|Lyrics?|Composer|Arranger|Arrangement|"
    r"Assistant|Vocal(?:s)?|Guitar|Bass|Drums?|Keyboard|Strings?|Engineer(?:ing)?|"
    r"Studio|Director|Production|Music|Words?|OP|SP)\b[^:：]{0,40}[:：]", re.IGNORECASE)
# 一般署名/信息行：“短标签：内容”（如“封面：左意辰”“录音师：音桃”
# “人声录音室：Hot Music Studio”）。左侧是不超过 12 字的短标签，右侧有内容。
_LABEL_LINE_RE = re.compile(
    r"^\s*([^:：，。！？、,.!?;；\"'“”‘’]{1,12})[:：]\s*\S")
# 以说话动词结尾的前缀（“我说：”“她问：”“I said:”）更像歌词对白，不算署名标签
_SPEECH_PREFIX_RE = re.compile(r"[说道问答喊唱想]$|\b(?:said|says|asked|replied)$", re.I)
# 仅以冒号结尾的段落名（如 "cubi:"、"Chorus:"），不是歌词
_SECTION_RE = re.compile(r"^[^:：]{1,12}[:：]\s*$")
# 括号包裹的段落标记行（如 [Chorus]、【副歌】、(Verse 2)），不是歌词
_SECTION_TAG_RE = re.compile(
    r"^[\[【(（]\s*(前奏|间奏|尾奏|主歌|副歌|预副歌|桥段|高潮|过渡|说唱|"
    r"verse|chorus|bridge|intro|outro|hook|rap|pre[- ]?chorus|interlude|"
    r"instrumental|solo|refrain)\s*\d*\s*[\]】)）]$", re.IGNORECASE)
# 纯音乐等占位提示
_PLACEHOLDER_RE = re.compile(r"纯音乐|暂无歌词|此歌曲为没有填词的纯音乐")
# 双语对照歌词识别用：假名/谚文=日韩原文；拉丁字母为主=英文原文；汉字为主=中文
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
# 复制歌词首行“歌名 - 歌手”（无空格写法仅用于结合当前歌曲信息校验）
_HEADER_SPLIT_RE = re.compile(r"\s+[-–—－]\s+")
_TIGHT_SPLIT_RE = re.compile(r"\s*[-–—－]\s*")
# 歌名/歌手里的括号附注，如“Memento (纯音乐)”
_PAREN_NOTE_RE = re.compile(r"[（(\[].*?[)\]）]")
# 已成功取到的歌词缓存：(歌名, 歌手) -> [(毫秒, 文本)]
_CACHE: dict[tuple[str, str], list[tuple[int, str]]] = {}


# ---- 基础请求 ----
def _get_json(url, timeout=8):
    """发起 GET 请求并把响应解析为 JSON。"""
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _norm(s: str) -> str:
    """归一化文本：去掉全部空白并转小写，用于宽松匹配。"""
    return _NORM_RE.sub("", s).lower()


# ---- 搜索与解析 ----
def _search_song(title: str, artist: str):
    """按“歌名 歌手”搜索，返回最匹配歌曲的 id（无结果返回 None）。

    打分规则：歌名被包含 +2、完全相同再 +1；歌手名互相包含 +2；
    歌名带额外后缀（DJ版/翻唱等）且原标题没有时 -0.5，偏向原版。
    """
    q = f"{title} {artist}".strip()
    url = ("https://music.163.com/api/search/get/?s="
           + urllib.parse.quote(q) + "&type=1&limit=8")
    data = _get_json(url)
    songs = (data.get("result") or {}).get("songs") or []
    best, best_score = None, -1.0
    nt = _norm(title)
    for s in songs:
        artists = [a.get("name", "") for a in s.get("artists", [])]
        name = s.get("name", "")
        nn = _norm(name)
        score = 0.0
        if nt and nt in nn:
            score += 2
            if nt == nn:
                score += 1
            else:
                score -= 0.5
        if artist and any(_norm(artist) in _norm(a) or _norm(a) in _norm(artist)
                          for a in artists if a):
            score += 2
        if score > best_score:
            best, best_score = s, score
    return best.get("id") if best else None


def is_credit_line(text: str) -> bool:
    """是否为制作名单/署名信息/占位提示等非歌词行（用于 OCR 行过滤）。"""
    if (_CREDIT_RE.match(text) or _CREDIT_PREFIX_RE.match(text)
            or _COPYRIGHT_RE.search(text) or _EN_CREDIT_RE.match(text or "")
            or _PLACEHOLDER_RE.search(text)):
        return True
    m = _LABEL_LINE_RE.match(text or "")
    return bool(m and not _SPEECH_PREFIX_RE.search(m.group(1)))


def is_noise_line(text: str) -> bool:
    """是否为制作名单、段落名或占位提示等非歌词内容。"""
    return bool(is_credit_line(text) or _SECTION_RE.match(text)
                or _SECTION_TAG_RE.match(text))


def _line_kind(line: str) -> str:
    """粗略判断一行歌词的语种：foreign=日/韩/英文等外文，zh=中文，other=其他。"""
    if _KANA_RE.search(line) or _HANGUL_RE.search(line):
        return "foreign"
    han = len(_HAN_RE.findall(line))
    latin = len(_LATIN_RE.findall(line))
    if han and latin <= han:
        return "zh"
    if latin and latin > han:
        return "foreign"
    return "other"


def pair_bilingual_lines(lines: list[str]):
    """识别“原文 + 中文译文”逐行交替的双语歌词并配对。

    酷狗等播放器复制非中文歌曲的歌词时，会把中文译文紧跟在每句原文后面。
    若外文行绝大多数都紧跟着中文行（如一半原文一半译文），返回
    [(原文, 译文), ...]（个别没有译文的行译文为 ""）；否则返回 None。
    中文歌里零星夹英文句（如副歌英文）外文占比低、成对率也低，不会被误判。
    """
    if not lines:
        return None
    kinds = [_line_kind(ln) for ln in lines]
    n = len(lines)
    foreign = kinds.count("foreign")
    zh = kinds.count("zh")
    pairs = sum(1 for i in range(n - 1)
                if kinds[i] == "foreign" and kinds[i + 1] == "zh")
    if pairs < 4 or foreign < 4 or zh < 4:
        return None
    if pairs < 0.7 * foreign or foreign < 0.25 * n or zh < 0.25 * n:
        return None
    out: list[tuple[str, str]] = []
    i = 0
    while i < n:
        if kinds[i] == "foreign" and i + 1 < n and kinds[i + 1] == "zh":
            out.append((lines[i], lines[i + 1]))
            i += 2
        else:
            out.append((lines[i], ""))
            i += 1
    return out


def is_timed_entry(entry) -> bool:
    """歌词条目是否为带时间戳的 (毫秒, 文本[, 译文])。"""
    return (isinstance(entry, (tuple, list)) and len(entry) >= 2
            and isinstance(entry[0], (int, float)))


def entry_text(entry) -> str:
    """取歌词条目的原文（时间戳 / 译文之外的正文）。"""
    if isinstance(entry, (tuple, list)):
        return str(entry[1] if is_timed_entry(entry) else entry[0])
    return str(entry)


def entry_trans(entry) -> str:
    """取歌词条目附带的译文；没有则返回空串。"""
    if isinstance(entry, (tuple, list)):
        if is_timed_entry(entry):
            return str(entry[2]) if len(entry) > 2 and entry[2] else ""
        return str(entry[1]) if len(entry) > 1 and entry[1] else ""
    return ""


def _clean_name(name: str) -> str:
    """归一化歌名/歌手用于比对：去括号附注、空白并转小写。"""
    return _NORM_RE.sub("", _PAREN_NOTE_RE.sub("", name or "")).lower()


def _name_hit(a: str, b: str) -> int:
    """两个名称的匹配程度：0 不匹配，2 相同，1 包含或高度相似。"""
    ca, cb = _clean_name(a), _clean_name(b)
    if not ca or not cb:
        return 0
    if ca == cb:
        return 2
    if min(len(ca), len(cb)) >= 4 and (ca in cb or cb in ca):
        return 1
    if min(len(ca), len(cb)) >= 4 and difflib.SequenceMatcher(None, ca, cb).ratio() >= 0.8:
        return 1
    return 0


def _hints_are_dirty(title: str, artist: str) -> bool:
    """当前歌名/歌手是否混入了酷狗滚动标题残留，不能用来校验首行顺序。"""
    if any(b in title or b in artist for b in ("酷狗音乐", "QQ音乐", "网易云音乐")):
        return True
    return bool(re.search(r"[-–—]\s*$", artist) or re.search(r"[-–—]\s*$", title))


def _split_header_candidates(line: str, allow_tight: bool):
    """把首行按分隔符拆成可能的 (歌名, 歌手) 候选（不同切分位置都保留）。"""
    cands = []
    for m in _HEADER_SPLIT_RE.finditer(line):
        title, artist = line[:m.start()].strip(), line[m.end():].strip()
        if title and artist:
            cands.append((title, artist))
    if not cands and allow_tight:
        for m in _TIGHT_SPLIT_RE.finditer(line):
            title, artist = line[:m.start()].strip(), line[m.end():].strip()
            if title and artist:
                cands.append((title, artist))
    return cands


def parse_song_header(text: str, known_title: str = "", known_artist: str = ""):
    """从复制来的歌词首行提取 (歌名, 歌手)。

    酷狗等播放器「复制歌词」的首行是横幅，但顺序不固定：有的为“歌名 - 歌手”，
    有的为“歌手 - 歌名”（如“Memento - nonoc (ノノック)”“en - 逾矩”）。
    只检查第一个有效行；传入当前歌曲的歌名/歌手后，用它们判断首行顺序并在
    两种顺序间选择匹配的一种，对不上则视为普通歌词行返回 None，避免误判。
    """
    known_title = (known_title or "").strip()
    known_artist = (known_artist or "").strip()
    have_hints = bool(known_title or known_artist) and not _hints_are_dirty(
        known_title, known_artist)
    for raw in (text or "").splitlines():
        raw = raw.lstrip("\ufeff")
        line = _TAG_RE.sub("", raw).strip()
        if not line:
            continue
        # 第一个有效行带时间戳或是署名/版权行：不是首行横幅
        if _TIME_RE.search(raw) or is_noise_line(line):
            return None
        if len(line) > 80:
            return None
        cands = _split_header_candidates(line, allow_tight=have_hints)
        if not cands:
            return None
        if not have_hints:
            title, artist = cands[0]
            if len(title) <= 50 and len(artist) <= 50:
                return title, artist
            return None
        best = None  # ((得分, 是否原顺序, 候选序号), 歌名, 歌手)
        for idx, (title, artist) in enumerate(cands):
            if len(title) > 50 or len(artist) > 50:
                continue
            for swapped in (False, True):
                ct, ca = (artist, title) if swapped else (title, artist)
                th = _name_hit(ct, known_title) if known_title else 0
                ah = _name_hit(ca, known_artist) if known_artist else 0
                total = th + ah
                if total <= 0:
                    continue
                key = (total, 0 if swapped else 1, -idx)
                if best is None or key > best[0]:
                    best = (key, ct, ca)
        if best is not None:
            return best[1], best[2]
        return None
    return None


def _name_keys(name: str) -> set[str]:
    """歌名/歌手用于识别横幅的归一化形式（含去括号附注的基础名）。"""
    out = set()
    if not name:
        return out
    for part in (name, _PAREN_NOTE_RE.sub("", name)):
        key = _norm(part)
        if key:
            out.add(key)
    return out


def _is_header_line(line: str, title: str, artist: str) -> bool:
    """是否为“歌名/歌名-歌手/歌手-歌名”横幅行（入库或解析时需剔除）。"""
    nt = _name_keys(title)
    if not nt:
        return False
    n = _norm(line)
    if not n:
        return True
    plain = _norm(_PAREN_NOTE_RE.sub("", line or ""))
    na = _name_keys(artist)
    for text in {n, plain}:
        if text in nt:
            return True
        if not na:
            continue
        if any(text == t + a or text == a + t for t in nt for a in na):
            return True
        for sep in ("-", "–", "—"):
            for t in nt:
                if text.startswith(t + sep):
                    rest = text[len(t) + 1:]
                    if not rest or any(
                            rest == a or rest.startswith(a) or a.startswith(rest)
                            for a in na):
                        return True
            for a in na:
                if text.startswith(a + sep):
                    rest = text[len(a) + 1:]
                    if rest and any(
                            rest == t or rest.startswith(t) or t.startswith(rest)
                            for t in nt):
                        return True
    return False


def clean_library_text(text: str, title: str = "", artist: str = "") -> str:
    """从待入库歌词中删掉非歌词行：制作名单、段落标记、歌名/歌手横幅。

    带时间戳的 LRC 保留时间标签，只删整行；纯文本输出清理后的行。
    """
    timed = bool(_TIME_RE.search(text or ""))
    kept = []
    for raw in (text or "").splitlines():
        line = _TAG_RE.sub("", raw).strip()
        if not line or is_noise_line(line) or _is_header_line(line, title, artist):
            continue
        kept.append(raw.strip() if timed else line)
    return "\n".join(kept)


def _parse_lrc(lrc: str) -> list[tuple[int, str]]:
    """把 LRC 文本解析为 [(毫秒, 文本)]，过滤空行与非歌词行，按时间排序。

    同一行带多个时间标签（如副歌复用）会展开成多条记录。
    """
    entries: list[tuple[int, str]] = []
    for raw in lrc.splitlines():
        times = _TIME_RE.findall(raw)
        if not times:
            continue
        text = _TAG_RE.sub("", raw).strip()
        if not text or is_noise_line(text):
            continue
        for mm, ss, frac in times:
            ms = int(mm) * 60000 + int(ss) * 1000
            if frac:
                # "26" -> 260ms，"260" -> 260ms，"5" -> 500ms
                ms += int(frac.ljust(3, "0"))
            entries.append((ms, text))
    entries.sort(key=lambda e: e[0])  # 稳定排序，保留同时间的原始先后
    return entries


def parse_lyrics(text: str, title: str = "", artist: str = ""):
    """解析用户粘贴的歌词：有 LRC 时间戳则返回 [(毫秒, 文本)]，否则返回纯文本行。

    纯文本行无法按时间轴切句，只作为“标准歌词文本”供 OCR 对齐与显示。
    非中文歌词里逐行对照的中文译文会自动配对成 (原文, 译文) 元组，
    不再把译文当成独立歌词行。
    """
    timed = _parse_lrc(text)
    if timed:
        return [(ms, t) for ms, t in timed
                if not _is_header_line(t, title, artist)]
    lines: list[str] = []
    for raw in (text or "").splitlines():
        line = _TAG_RE.sub("", raw).strip()
        if line and not is_noise_line(line) and not _is_header_line(line, title, artist):
            lines.append(line)
    paired = pair_bilingual_lines(lines)
    return paired if paired else lines


def drop_header_lines(entries, title: str, artist: str):
    """去掉歌词开头的“歌名 - 歌手”标题行（QQ/酷狗 LRC 常见）。"""
    if not entries:
        return entries
    first = entry_text(entries[0])
    if len(first) <= 60 and _is_header_line(first, title, artist):
        return entries[1:]
    return entries


def entries_to_raw(entries) -> str:
    """把解析后的歌词还原为可保存的文本（有时间戳则输出 LRC，双语则恢复逐行对照）。"""
    if not entries:
        return ""
    out = []
    for e in entries:
        if is_timed_entry(e):
            line = (f"[{int(e[0]) // 60000:02d}:"
                    f"{int(e[0]) % 60000 / 1000:05.2f}]{entry_text(e)}")
            trans = entry_trans(e)
            out.append(line + (("\n" + trans) if trans else ""))
        elif isinstance(e, (tuple, list)):
            trans = entry_trans(e)
            out.append(entry_text(e) + (("\n" + trans) if trans else ""))
        else:
            out.append(str(e))
    return "\n".join(out)


def parse_qrc(data: bytes):
    """解析 QQ音乐的 .qrc 歌词文件，返回 [(毫秒, 文本)]；无法解析返回 None。

    常见 .qrc 为「QRC」魔数 + 4 字节长度 + zlib 压缩的 XML，
    歌词在 LyricContent="[起始ms,时长ms](词起始,词时长)字..." 中；
    新版部分 .qrc 为加密格式，当前不支持（返回 None，由界面提示替代办法）。
    """
    if not data:
        return None
    body = None
    # 各版本头部长度不一（QRC 魔数、4 字节长度、加密标记……）：
    # 直接尝试前 13 个偏移，zlib 校验会排除错误位置
    for off in range(0, min(13, len(data))):
        try:
            body = zlib.decompress(data[off:])
            break
        except Exception:
            continue
    if not body:
        return None
    xml = body.decode("utf-8", "ignore")
    m = re.search(r"LyricContent\s*=\s*([\"'])(.*?)\1", xml, re.S)
    if not m:
        return None
    entries: list[tuple[int, str]] = []
    lines = html.unescape(m.group(2)).replace("\r", "").split("\n")
    for line in lines:
        line = line.strip()
        if not line:
            continue
        qm = re.match(r"\[(\d+),(\d+)\]", line)
        if qm:
            ms = int(qm.group(1))
            text = re.sub(r"\(\d+,\d+\)", "", line[qm.end():]).strip()
            if text and not is_noise_line(text):
                entries.append((ms, text))
            continue
        times = _TIME_RE.findall(line)  # 兼容个别已转成 LRC 的 qrc
        text = _TAG_RE.sub("", line).strip()
        if times and text and not is_noise_line(text):
            for mm, ss, frac in times:
                ms = int(mm) * 60000 + int(ss) * 1000
                if frac:
                    ms += int(frac.ljust(3, "0"))
                entries.append((ms, text))
    entries.sort(key=lambda e: e[0])
    return entries or None


def fetch_lyrics(title: str, artist: str) -> list[tuple[int, str]]:
    """获取整首歌的带时间歌词；失败返回空列表，成功则写入缓存。

    注意：只缓存非空结果，避免“临时失败”被永久记住导致无法重试。
    """
    key = (title.strip(), artist.strip())
    if key in _CACHE:
        return _CACHE[key]
    result: list[tuple[int, str]] = []
    try:
        song_id = _search_song(title, artist)
        if song_id:
            url = (f"https://music.163.com/api/song/lyric?id={song_id}"
                   "&lv=1&kv=1&tv=-1")
            data = _get_json(url)
            lrc = (data.get("lrc") or {}).get("lyric") or ""
            result = drop_header_lines(_parse_lrc(lrc), title, artist)
    except Exception:
        result = []
    if result:
        _CACHE[key] = result
    return result


# ---- 后台拉取线程 ----
class LyricFetchThread(QThread):
    """常驻线程：从队列取请求、联网抓歌词、通过信号回传给主线程。

    之所以用线程，是因为网络请求会阻塞；直接放在 UI 线程会让界面卡住。
    """
    fetched = Signal(str, str, list)  # 歌名, 歌手, 歌词行

    def __init__(self, parent=None):
        super().__init__(parent)
        self._q: queue.Queue = queue.Queue()
        self._running = True
        self._pending: set = set()  # 正在排队/抓取中的歌曲，防止重复提交

    def request(self, title: str, artist: str):
        """提交一次抓取请求（同曲已缓存或已在队列中则忽略）。"""
        title, artist = title.strip(), artist.strip()
        if not title:
            return
        key = (title, artist)
        if key in _CACHE or key in self._pending:
            return
        self._pending.add(key)
        self._q.put(key)

    def run(self):
        """线程主循环：阻塞取任务，抓取完成后发信号。"""
        while self._running:
            try:
                key = self._q.get(timeout=0.3)
            except queue.Empty:
                continue
            if not self._running:
                break
            try:
                lines = fetch_lyrics(*key)
            finally:
                self._pending.discard(key)
            if self._running:
                self.fetched.emit(key[0], key[1], lines)

    def stop(self):
        """请求停止并等待线程退出（最多 2 秒）。"""
        self._running = False
        self.wait(2000)
