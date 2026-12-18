"""配置读写：全部选项持久化到 %APPDATA%/GameLyricOverlay/config.json。"""
import json
import os

APP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "GameLyricOverlay")
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

# 默认配置（也是允许持久化的键集合）。height=0 表示高度自动。
DEFAULTS = {
    "x": 200,                 # 面板左上角坐标
    "y": 80,
    "width": 520,             # 面板宽度
    "height": 0,              # 面板高度：0=自动（按行数计算）
    "opacity": 0.95,          # 整体不透明度
    "bg_opacity": 0.35,       # 背景不透明度
    "bg_color": "#101014",    # 背景颜色
    "font_size": 20,          # 歌词字号
    "font_family": "Microsoft YaHei UI",
    "text_color": "#E8E8E8",  # 非当前句颜色
    "highlight_color": "#E9A63A",  # 当前句颜色
    "line_count": 9,          # 同屏歌词行数
    "align": "center",        # 文字位置：left/center/right
    "display_mode": "flat",   # 显示方式：flat=平面；projection=立体投影
    "depth": 70,              # 立体强度（仅立体投影模式，0-100）
    "translate_enabled": True,  # 英/日歌词中文翻译
    "player_mode": "auto",    # 播放器模式：auto=自动识别 / qqmusic / kugou / cloudmusic
    "online_lyrics": True,    # 是否联网加载整首歌词（居中显示上下句）
    "current_line_pick": "auto",  # 双行桌面歌词中当前句的位置：auto/first/last
    "sync_offset": 0.0,       # 歌词同步偏移（秒）：时间轴正=提前；桌面歌词同步负=延后
    "clipboard_import": True,  # 支持 Ctrl+Alt+K 从剪贴板一键入库
    "locked": True,           # 是否锁定（鼠标穿透）
}


def load() -> dict:
    """读取配置：以默认值为底，仅覆盖已保存的已知键。"""
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        for k in DEFAULTS:
            if k in saved:
                cfg[k] = saved[k]
    except (OSError, ValueError):
        pass  # 文件不存在或损坏时直接用默认值
    return cfg


def save(cfg: dict):
    """保存配置：只写 DEFAULTS 中定义的键，避免写入临时字段。"""
    os.makedirs(APP_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({k: cfg[k] for k in DEFAULTS}, f, ensure_ascii=False, indent=2)
