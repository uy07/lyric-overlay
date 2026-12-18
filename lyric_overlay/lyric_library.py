"""本地歌词库：按播放器分库存放用户粘贴的整首歌词，联网找不到时优先使用。

每个播放器（QQ音乐 / 酷狗音乐 / 网易云音乐）对应一个独立的歌词库文件
lyrics\\lyrics_library_<mode>.json，随播放器模式自动切换；旧版单文件
lyrics\\lyrics_library.json 在首次启动时自动复制到三个分库作为初始内容
（原文件保留不动）。库目录可随软件目录一起移动；若该目录不可写
（如安装在 Program Files），自动回退到 %APPDATA%/GameLyricOverlay。
每条记录为 {"title", "artist", "raw"}；raw 是原始粘贴文本，读取时再解析，
因此纯文本和带时间戳的 LRC 都可以保存。匹配时先按“歌名+歌手”，
歌手对不上时若歌名在库中唯一，也视为命中（播放器常把歌手显示为“群星”等）。
"""
import json
import os
import re
import sys

from .config import APP_DIR
from .lyric_source import parse_lyrics, parse_song_header

LEGACY_PATH = os.path.join(APP_DIR, "lyrics_library.json")
LEGACY_FILE = "lyrics_library.json"
PLAYER_LIBRARY_KEYS = ("qqmusic", "kugou", "cloudmusic")
PLAYER_LIBRARY_NAMES = {
    "qqmusic": "QQ音乐",
    "kugou": "酷狗音乐",
    "cloudmusic": "网易云音乐",
}
PLAYER_NAME_TO_KEY = {name: key for key, name in PLAYER_LIBRARY_NAMES.items()}
DEFAULT_LIBRARY_KEY = "kugou"
_KEY_RE = re.compile(r"[\s·・]+")
_PAREN_RE = re.compile(r"[（(\[].*?[)\]）]")


def library_dir() -> str:
    """歌词库目录：软件自身目录下的 lyrics 文件夹，不可写时回退 AppData。"""
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)  # 打包后：exe 所在目录
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    data = os.path.join(base, "lyrics")
    try:
        os.makedirs(data, exist_ok=True)
        probe = os.path.join(data, ".write_test")
        with open(probe, "w", encoding="utf-8"):
            pass
        os.remove(probe)
        return data
    except OSError:
        # 软件目录不可写：回退 AppData，并确保目录本身存在
        try:
            os.makedirs(APP_DIR, exist_ok=True)
        except OSError:
            pass
        return APP_DIR


def default_path() -> str:
    """旧版单库文件路径（首次升级时作为三个分库的初始内容来源）。"""
    return os.path.join(library_dir(), LEGACY_FILE)


def library_path(key: str, folder=None) -> str:
    """某个播放器对应歌词库的文件路径。"""
    return os.path.join(folder or library_dir(), f"lyrics_library_{key}.json")


def _write_entries(path, entries):
    """原子化写入歌词库文件。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _read_entries(path) -> list[dict]:
    """读取一个歌词库文件；缺失或损坏时返回空列表。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [e for e in data
            if isinstance(e, dict) and e.get("title") and e.get("raw")]


def _key(s: str) -> str:
    """归一化匹配键：去空白与间隔符、转小写。"""
    return _KEY_RE.sub("", s or "").lower()


def _title_key(s: str) -> str:
    """去掉括号内容后的歌名键，便于匹配不同版本标注。"""
    return _key(_PAREN_RE.sub("", s or ""))


def _repair_legacy_entry(entry: dict) -> bool:
    """修正旧版把酷狗滚动窗口标题保存成脏歌名/歌手的历史记录。"""
    title = (entry.get("title") or "").strip()
    artist = (entry.get("artist") or "").strip()
    raw = entry.get("raw") or ""
    new_title, new_artist = title, artist
    # 形如 artist="酷狗音乐 歌手 -"：去掉品牌前缀与尾部横线
    m = re.match(r"^酷狗音乐\s+(.+?)\s*[-–—]\s*$", artist)
    if m:
        new_artist = m.group(1).strip()
    # 形如 artist="歌名 - 酷狗音乐"、title="歌手"：标题歌手颠倒，用 raw 首行还原
    m = re.match(r"^(.+?)\s*[-–—]\s*酷狗音乐\s*$", artist)
    if m:
        header = parse_song_header(raw, m.group(1).strip(), title)
        if header:
            new_title, new_artist = header[0].strip(), header[1].strip()
        else:
            new_title, new_artist = m.group(1).strip(), title
    if (new_title, new_artist) == (title, artist):
        return False
    entry["title"], entry["artist"] = new_title, new_artist
    return True


class LyricLibrary:
    """歌词库的读写与查找。"""

    def __init__(self, path=None, migrate_legacy=True):
        self.path = path or default_path()
        self._entries = _read_entries(self.path)
        if path is None and migrate_legacy:
            self._migrate_legacy()
        changed = False
        for entry in self._entries:
            changed = _repair_legacy_entry(entry) or changed
        if changed:
            self.save()

    def _migrate_legacy(self):
        """把旧版 AppData 中的歌词库迁移到软件目录（新库为空时才迁移）。"""
        if self._entries or os.path.abspath(self.path) == os.path.abspath(LEGACY_PATH):
            return
        entries = _read_entries(LEGACY_PATH)
        if entries:
            self._entries = entries
            self.save()

    def save(self):
        """原子化写入磁盘，避免中途失败损坏文件。"""
        _write_entries(self.path, self._entries)

    def entries(self) -> list[dict]:
        """返回全部记录的副本（供界面列表使用）。"""
        return list(self._entries)

    def find(self, title, artist):
        """查找匹配记录：先精确匹配歌名+歌手，再退化到唯一歌名。"""
        tk, ak = _key(title), _key(artist)
        for e in self._entries:
            if _key(e.get("title")) == tk and _key(e.get("artist")) == ak:
                return e
        tkey = _title_key(title)
        if tkey:
            same = [e for e in self._entries if _title_key(e.get("title")) == tkey]
            if len(same) == 1:
                return same[0]
        return None

    def lookup_lines(self, title, artist):
        """按当前歌曲取库中歌词（已解析）；未命中返回空列表。"""
        raw = self.get_raw(title, artist)
        return parse_lyrics(raw, title, artist) if raw else []

    def get_raw(self, title, artist):
        """取库中原始粘贴文本；未命中返回 None。"""
        entry = self.find(title, artist)
        return entry.get("raw") if entry else None

    def upsert(self, title, artist, raw) -> bool:
        """新增或更新一条歌词；歌名或内容为空时拒绝。"""
        title, artist, raw = title.strip(), artist.strip(), (raw or "").strip()
        if not title or not raw:
            return False
        entry = self.find(title, artist)
        if entry is None:
            entry = {"title": title, "artist": artist, "raw": raw}
            self._entries.append(entry)
        else:
            entry["title"], entry["artist"], entry["raw"] = title, artist, raw
        self.save()
        return True

    def remove(self, title, artist) -> bool:
        """删除与歌名+歌手匹配的一条记录。"""
        entry = self.find(title, artist)
        if entry is None:
            return False
        self._entries.remove(entry)
        self.save()
        return True


class LyricLibraries:
    """按播放器区分的一组歌词库，随当前播放器/播放器模式自动切换。"""

    def __init__(self, folder=None):
        self.folder = folder or library_dir()
        self._seed_from_legacy(folder is None)
        self._libs = {
            key: LyricLibrary(library_path(key, self.folder), migrate_legacy=False)
            for key in PLAYER_LIBRARY_KEYS
        }
        self.mode = "auto"              # 与配置 player_mode 同步
        self.active_key = DEFAULT_LIBRARY_KEY

    def _seed_from_legacy(self, allow_appdata):
        """首次升级：把旧版单库内容复制到三个播放器分库（原文件保留不动）。"""
        paths = [library_path(key, self.folder) for key in PLAYER_LIBRARY_KEYS]
        if any(os.path.exists(p) for p in paths):
            return
        legacy = _read_entries(os.path.join(self.folder, LEGACY_FILE))
        if not legacy and allow_appdata:
            legacy = _read_entries(LEGACY_PATH)
        if not legacy:
            return
        for path in paths:
            entries = [dict(e) for e in legacy]
            for entry in entries:
                _repair_legacy_entry(entry)
            _write_entries(path, entries)

    def keys(self):
        """全部播放器歌词库的标识。"""
        return list(PLAYER_LIBRARY_KEYS)

    def name(self, key=None):
        """歌词库对应的显示名（即播放器名）。"""
        return PLAYER_LIBRARY_NAMES.get(key or self.active_key, "")

    def get(self, key=None):
        """取指定播放器的歌词库；key 无效时回退当前库。"""
        return self._libs.get(key) or self.current

    @property
    def current(self):
        """当前生效的歌词库。"""
        return self._libs.get(self.active_key) or self._libs[DEFAULT_LIBRARY_KEY]

    @property
    def path(self):
        return self.current.path

    def set_mode(self, mode):
        """同步播放器模式：手动模式固定对应库，auto 由播放器检测决定。"""
        self.mode = mode if mode in self._libs else "auto"
        if self.mode != "auto":
            self.active_key = self.mode

    def set_player(self, player_name):
        """自动模式下按当前活动播放器切换歌词库。"""
        key = PLAYER_NAME_TO_KEY.get(player_name)
        if key and self.mode == "auto":
            self.active_key = key

    def key_for_player(self, player_name):
        """取某播放器应使用的歌词库标识：手动模式返回固定库，否则按播放器名映射。"""
        if self.mode != "auto":
            return self.mode
        return PLAYER_NAME_TO_KEY.get(player_name) or self.active_key

    def entries(self):
        return self.current.entries()

    def find(self, title, artist):
        return self.current.find(title, artist)

    def lookup_lines(self, title, artist):
        return self.current.lookup_lines(title, artist)

    def get_raw(self, title, artist):
        return self.current.get_raw(title, artist)

    def upsert(self, title, artist, raw):
        return self.current.upsert(title, artist, raw)

    def remove(self, title, artist):
        return self.current.remove(title, artist)
