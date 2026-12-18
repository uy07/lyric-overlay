"""设置 / 启动控制面板（深色主题）。

使用者在这里调整外观与行为；点「开始使用」启动投影，窗口保持常驻。
"""
import os

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QApplication, QCheckBox, QColorDialog, QComboBox,
                             QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
                             QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QMessageBox,
                             QPlainTextEdit, QPushButton, QSlider, QSpinBox,
                             QVBoxLayout)

from .lyric_library import (PLAYER_LIBRARY_KEYS, PLAYER_LIBRARY_NAMES,
                            LyricLibraries, library_dir)
from .lyric_source import (clean_library_text, entries_to_raw, is_timed_entry,
                           parse_lyrics, parse_qrc, parse_song_header)
from .lyric_sources import CandidateFetchThread

# 深色主题样式表
_QSS = """
QDialog { background: #1b1e26; }
QLabel { color: #cfd3dc; }
QGroupBox {
    border: 1px solid #333a48; border-radius: 10px;
    margin-top: 16px; padding: 12px 12px 8px 12px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin; left: 12px; padding: 0 4px; color: #E9A63A;
}
QSpinBox, QDoubleSpinBox, QComboBox {
    background: #22262f; color: #e6e8ee; border: 1px solid #3a4152;
    border-radius: 6px; padding: 4px 8px; min-height: 20px;
}
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color: #E9A63A; }
QLineEdit, QPlainTextEdit {
    background: #22262f; color: #e6e8ee; border: 1px solid #3a4152;
    border-radius: 6px; padding: 4px 8px;
}
QLineEdit:focus, QPlainTextEdit:focus { border-color: #E9A63A; }
QListWidget {
    background: #22262f; color: #e6e8ee; border: 1px solid #3a4152;
    border-radius: 6px; padding: 4px;
}
QListWidget::item:selected { background: #E9A63A; color: #1a1a1a; }
QComboBox QAbstractItemView {
    background: #22262f; color: #e6e8ee; border: 1px solid #3a4152;
    selection-background-color: #E9A63A; selection-color: #1a1a1a;
}
QSlider::groove:horizontal { height: 4px; background: #333a48; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #E9A63A; border-radius: 2px; }
QSlider::handle:horizontal {
    background: #f2f3f7; width: 14px; height: 14px; margin: -6px 0; border-radius: 7px;
}
QCheckBox { color: #cfd3dc; spacing: 8px; }
QPushButton {
    background: #2b3140; color: #e6e8ee; border: 1px solid #3a4152;
    border-radius: 8px; padding: 6px 16px; min-height: 22px;
}
QPushButton:hover { background: #333a4b; }
QPushButton:pressed { background: #262b38; }
QPushButton#primary { background: #E9A63A; color: #1a1a1a; font-weight: 700; border: none; }
QPushButton#primary:hover { background: #f2b455; }
QPushButton#primary:disabled { background: #5a4a2a; color: #b9a882; }
QPushButton#win_min {
    background: transparent; border: none; border-radius: 5px;
    color: #cfd3dc; font-size: 17px; font-weight: 600;
    padding: 0; min-height: 24px; max-height: 24px;
}
QPushButton#win_min:hover { background: #333a4b; color: #ffffff; }
QPushButton#win_min:pressed { background: #262b38; }
"""


NETEASE_COPY_TIP = "网易云音乐软件内无一键复制功能，可使用 Ctrl+A 全选，然后 Ctrl+C 复制。"


def _show_netease_copy_tip(parent=None):
    """弹窗提示：网易云音乐没有一键复制，需要手动全选复制。"""
    QMessageBox.information(parent, "网易云音乐复制歌词提示", NETEASE_COPY_TIP)


def _read_text_file(path: str) -> str:
    """读取歌词文本文件：依次尝试常见编码，保证 LRC 不因编码报错。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(path, "rb") as f:
        return f.read().decode("utf-8", errors="replace")


class SettingsDialog(QDialog):
    """Persistent control panel.

    Clicking 开始使用 starts the projection but keeps this window open; it stays
    until the user actively closes it (window X / 右上角 — 按钮).
    """

    player_mode_changed = Signal(str)

    def __init__(self, config, overlay, parent=None, started=False, on_start=None):
        super().__init__(parent)
        self.config = config
        self.overlay = overlay
        self.libraries = getattr(overlay, "libraries", None) or LyricLibraries()
        self._last_mode = str(config.get("player_mode", "auto"))
        self.on_start = on_start
        self.hi_color = QColor(config["highlight_color"])
        self.txt_color = QColor(config["text_color"])
        self.bg_color = QColor(config["bg_color"])

        self.setWindowTitle("歌词投影 · 设置")
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self.setMinimumWidth(540)
        self.setStyleSheet(_QSS)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        header = QHBoxLayout()
        logo = QLabel("♪")
        logo.setStyleSheet("font-size: 30px; color: #E9A63A; font-weight: 700;")
        logo.setFixedWidth(38)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        title = QLabel("歌词投影")
        title.setStyleSheet("font-size: 19px; font-weight: 700; color: #f4f5f9;")
        subtitle = QLabel("调整外观与行为，点击「开始使用」启动投影；本窗口会保留，可随时微调。")
        subtitle.setStyleSheet("color: #8b93a4; font-size: 12px;")
        subtitle.setWordWrap(True)
        tcol.addWidget(title)
        tcol.addWidget(subtitle)
        header.addWidget(logo)
        header.addLayout(tcol, 1)
        self.btn_min = QPushButton("—")
        self.btn_min.setObjectName("win_min")
        self.btn_min.setFixedSize(30, 24)
        self.btn_min.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_min.setToolTip("收起面板（最小化到托盘，Ctrl+Alt+S 或双击托盘图标恢复）")
        self.btn_min.clicked.connect(self.hide)
        header.addWidget(self.btn_min, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(header)

        root.addWidget(self._build_look())
        root.addWidget(self._build_behavior())
        root.addWidget(self._build_library())

        hint = QLabel("快捷键：Ctrl+Alt+L 锁定/解锁 · Ctrl+Alt+H 显示/隐藏 · Ctrl+Alt+S 打开设置 · Ctrl+Alt+K 剪贴板歌词入库\n"
                      "提示：游戏请使用「无边框窗口化 / 窗口化」模式，独占全屏下无法覆盖。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #6f7787; font-size: 11px;")
        root.addWidget(hint)

        actions = QHBoxLayout()
        actions.addStretch(1)
        self.btn_start = QPushButton("开始使用")
        self.btn_start.setObjectName("primary")
        self.btn_start.clicked.connect(self._start_clicked)
        actions.addWidget(self.btn_start)
        root.addLayout(actions)

        self._wire_live()
        self.set_started(started)
        if self.config.get("player_mode", "auto") == "cloudmusic":
            QTimer.singleShot(0, lambda: _show_netease_copy_tip(self))

    # ---- 界面构建 ----
    def _build_look(self):
        """构建“外观”分组：不透明度、字号、宽高、行数、对齐、颜色。"""
        c = self.config
        look = QGroupBox("外观")
        form = QFormLayout(look)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)

        # 显示方式：平面 / 立体投影
        self.mode = QComboBox()
        self.mode.addItem("平面（默认）", "flat")
        self.mode.addItem("立体投影（3D）", "projection")
        self.mode.setCurrentIndex(0 if c.get("display_mode", "flat") == "flat" else 1)
        self.mode.setToolTip(
            "立体投影：歌词区域呈上窄下宽的透视梯形，当前句带光晕，\n"
            "整体更像投射到前方空间中的投影幕布。")
        form.addRow("显示方式", self.mode)

        # 立体强度：控制透视倾斜、阴影与光晕的强弱
        self.depth = self._slider(0, 100, int(c.get("depth", 70)))
        self.depth.setToolTip("仅「立体投影」生效：越大透视越明显、立体阴影越重。")
        form.addRow("立体强度 %", self.depth)

        self.opacity = self._slider(30, 100, int(c["opacity"] * 100))
        form.addRow("整体不透明度 %", self.opacity)

        self.bg = self._slider(0, 85, int(c["bg_opacity"] * 100))
        form.addRow("背景不透明度 %", self.bg)

        self.font_size = QSpinBox()
        self.font_size.setRange(12, 72)
        self.font_size.setValue(c["font_size"])
        form.addRow("歌词字号", self.font_size)

        self.panel_width = QSpinBox()
        self.panel_width.setRange(360, 1600)
        self.panel_width.setSingleStep(20)
        self.panel_width.setValue(c["width"])
        form.addRow("面板宽度", self.panel_width)

        self.panel_height = QSpinBox()
        self.panel_height.setRange(0, 2200)
        self.panel_height.setSingleStep(20)
        self.panel_height.setSpecialValueText("自动")
        self.panel_height.setValue(c.get("height", 0))
        form.addRow("面板高度", self.panel_height)

        self.lines = QSpinBox()
        self.lines.setRange(1, 15)
        self.lines.setSuffix(" 行")
        self.lines.setValue(c["line_count"])
        form.addRow("同屏歌词行数", self.lines)

        self.align = QComboBox()
        self.align.addItem("靠左", "left")
        self.align.addItem("居中", "center")
        self.align.addItem("靠右", "right")
        self.align.setCurrentIndex({"left": 0, "center": 1, "right": 2}.get(c["align"], 1))
        form.addRow("文字位置", self.align)

        colors = QHBoxLayout()
        colors.setSpacing(8)
        self.hi_btn = QPushButton()
        self.txt_btn = QPushButton()
        self.bg_btn = QPushButton()
        self._paint_btn(self.hi_btn, self.hi_color)
        self._paint_btn(self.txt_btn, self.txt_color)
        self._paint_btn(self.bg_btn, self.bg_color)
        self.hi_btn.clicked.connect(lambda: self._pick("hi"))
        self.txt_btn.clicked.connect(lambda: self._pick("txt"))
        self.bg_btn.clicked.connect(lambda: self._pick("bg"))
        for text, btn in (("当前句", self.hi_btn), ("其他句", self.txt_btn), ("背景", self.bg_btn)):
            colors.addWidget(QLabel(text))
            colors.addWidget(btn)
        colors.addStretch(1)
        form.addRow("颜色", colors)
        return look

    def _build_behavior(self):
        """构建“行为”分组：播放器模式、锁定、翻译、联网整首歌词。"""
        c = self.config
        behavior = QGroupBox("行为")
        bform = QFormLayout(behavior)
        bform.setVerticalSpacing(10)

        # 播放器模式：三个播放器各自独立的歌词采集策略，互不影响
        self.player_mode = QComboBox()
        self.player_mode.addItem("自动识别（默认）", "auto")
        self.player_mode.addItem("QQ音乐", "qqmusic")
        self.player_mode.addItem("酷狗音乐", "kugou")
        self.player_mode.addItem("网易云音乐", "cloudmusic")
        self.player_mode.setCurrentIndex(
            {"auto": 0, "qqmusic": 1, "kugou": 2, "cloudmusic": 3}.get(
                c.get("player_mode", "auto"), 0))
        self.player_mode.setToolTip(
            "三种播放器各用一套独立的歌词采集策略（窗口识别、歌曲信息、歌词来源各不相同）。\n"
            "自动识别：按正在运行的播放器自动选择；\n"
            "也可手动指定某一播放器，同时开着多个播放器或遇到误判时更稳。")
        bform.addRow("播放器模式", self.player_mode)

        self.locked = QCheckBox("锁定（鼠标穿透，不影响游戏操作；双击悬浮窗也可锁定）")
        self.locked.setChecked(c["locked"])
        bform.addRow(self.locked)
        self.translate = QCheckBox("英/日歌词显示中文翻译（联网，当前句下方小字）")
        self.translate.setChecked(c["translate_enabled"])
        bform.addRow(self.translate)
        self.online = QCheckBox("加载整首歌词（需联网或当前播放歌曲歌词已载入歌词库）")
        self.online.setChecked(c.get("online_lyrics", True))
        self.online.setToolTip(
            "开启后按「歌名+歌手」加载整首歌歌词（优先歌词库，其次联网）并定位当前句，\n"
            "使当前句居中、下方也显示待唱的歌词。\n"
            "关闭则只显示已唱过的历史歌词（离线可用，但下方没有待唱歌词）。")
        bform.addRow(self.online)
        note = QLabel("开启：当前句居中、下方显示待唱歌词；关闭：仅显示已唱历史（离线）。")
        note.setWordWrap(True)
        note.setStyleSheet("color: #6f7787; font-size: 11px;")
        bform.addRow(note)

        # 双行桌面歌词里，哪一行才是正在唱的一句
        self.pick = QComboBox()
        self.pick.addItem("自动（按字号判断）", "auto")
        self.pick.addItem("第一行（上方）", "first")
        self.pick.addItem("最后一行（下方）", "last")
        self.pick.setCurrentIndex(
            {"auto": 0, "first": 1, "last": 2}.get(c.get("current_line_pick", "auto"), 0))
        self.pick.setToolTip(
            "桌面歌词窗口同时显示两行时，选择哪一行是正在唱的一句。\n"
            "自动：按字号判断（高亮句通常更大），判断不出时取最后一行。\n"
            "若发现歌词总是“晚一句/早一句”，可手动指定。")
        bform.addRow("当前句位置", self.pick)

        # 同步偏移：整体偏早/偏晚时手动微调
        self.offset = QDoubleSpinBox()
        self.offset.setRange(-3.0, 3.0)
        self.offset.setSingleStep(0.1)
        self.offset.setDecimals(1)
        self.offset.setSuffix(" 秒")
        self.offset.setValue(float(c.get("sync_offset", 0.0)))
        self.offset.setToolTip(
            "整首歌词总是偏早或偏晚时微调：\n"
            "· 在线歌词（LRC 时间轴）：正值=提前切句，负值=延后切句；\n"
            "· 歌词库/无时间戳歌词（跟随桌面歌词高亮）：负值=比桌面歌词高亮延后切换（修正提前），\n"
            "  正值只能立即跟随，无法早于桌面歌词高亮。\n"
            "建议先调回 0；仍有个别偏差时每次调整 0.1~0.2 秒。")
        bform.addRow("同步偏移", self.offset)
        return behavior

    def _build_library(self):
        """构建“歌词库”分组：本地歌词优先于联网结果，按播放器分库自动切换。"""
        c = self.config
        box = QGroupBox("歌词库（本地优先 · 按播放器分库）")
        lay = QVBoxLayout(box)
        lay.setSpacing(8)
        tip = QLabel("QQ音乐 / 酷狗音乐 / 网易云音乐 各有一个独立歌词库，按播放器模式自动切换"
                     "（自动识别时跟随正在播放的播放器；手动模式使用所指定播放器的库）。"
                     "联网找不到或歌词不准的歌曲，可在库窗口中粘贴/导入整首歌词，"
                     "也可在线搜索多源候选；保存后按「歌名+歌手」匹配，命中时优先于联网歌词。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #6f7787; font-size: 11px;")
        lay.addWidget(tip)
        self.lib_info = QLabel("")
        self.lib_info.setWordWrap(True)
        self.lib_info.setStyleSheet("color: #cfd3dc; font-size: 12px;")
        lay.addWidget(self.lib_info)
        row = QHBoxLayout()
        self.lib_edit = QPushButton("编辑当前歌曲歌词…")
        self.lib_manage = QPushButton("管理歌词库…")
        self.lib_edit.setToolTip(
            "用当前播放歌曲填充歌名/歌手，保存到当前播放器对应的歌词库并立即生效。")
        self.lib_edit.clicked.connect(lambda: self._open_library(prefill=True))
        self.lib_manage.clicked.connect(lambda: self._open_library(prefill=False))
        row.addWidget(self.lib_edit)
        row.addWidget(self.lib_manage)
        row.addStretch(1)
        lay.addLayout(row)

        self.clip_enabled = QCheckBox("支持 Ctrl+Alt+K 从剪贴板一键入库（复制歌词后按热键）")
        self.clip_enabled.setChecked(c.get("clipboard_import", True))
        self.clip_enabled.setToolTip(
            "在音乐软件中复制歌词后按 Ctrl+Alt+K，会自动用当前歌曲打开入库窗口，\n"
            "保存到当前播放器对应的歌词库并立即生效。\n"
            "（网易云音乐电脑版没有一键复制：需先在歌词页选中歌词再 Ctrl+C）")
        lay.addWidget(self.clip_enabled)
        self.refresh_library_status()
        return box

    def refresh_library_status(self):
        """刷新“当前歌词库”说明（播放器模式或当前播放器变化时调用）。"""
        if not hasattr(self, "lib_info"):
            return
        mode = self.config.get("player_mode", "auto")
        if mode in PLAYER_LIBRARY_KEYS:
            key, suffix = mode, "手动指定模式"
        else:
            key = self.libraries.active_key
            suffix = "自动识别模式，随正在播放的播放器自动切换"
        self.lib_info.setText(
            f"当前歌词库：{PLAYER_LIBRARY_NAMES.get(key, key)} · {suffix}")
        self.lib_info.setToolTip(f"库文件：{self.libraries.get(key).path}")

    def _open_library(self, prefill: bool, clipboard_raw=None):
        """打开歌词库编辑窗口（默认定位到当前播放器对应的库）。"""
        if self.libraries is None:
            self.libraries = LyricLibraries()
        LyricLibraryDialog(self.libraries, self.overlay, self,
                           prefill_current=prefill,
                           clipboard_raw=clipboard_raw).exec()

    def open_library_dialog(self, prefill=True, clipboard_raw=None):
        """对外入口：供全局热键等调用。"""
        self._open_library(prefill, clipboard_raw)

    def _slider(self, lo, hi, val):
        """创建一个水平滑块。"""
        s = QSlider(Qt.Orientation.Horizontal)
        s.setRange(lo, hi)
        s.setValue(val)
        return s

    def _paint_btn(self, btn, color: QColor):
        """把颜色按钮绘制成对应颜色的色块。"""
        btn.setFixedSize(68, 26)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(color.name())
        btn.setStyleSheet(
            f"QPushButton{{background:{color.name()}; border:1px solid #555b6a;"
            f" border-radius:6px; padding:0;}}"
            f"QPushButton:hover{{border-color:#E9A63A;}}")

    # ---- 实时联动 ----
    def _wire_live(self):
        """把所有控件的变更连到实时应用。"""
        for w in (self.opacity, self.bg, self.font_size, self.panel_width,
                  self.panel_height, self.lines, self.depth, self.offset):
            w.valueChanged.connect(self._live)
        self.mode.currentIndexChanged.connect(self._live)
        self.align.currentIndexChanged.connect(self._live)
        self.pick.currentIndexChanged.connect(self._live)
        self.player_mode.currentIndexChanged.connect(self._live)
        self.locked.stateChanged.connect(lambda _: self._live())
        self.translate.stateChanged.connect(lambda _: self._live())
        self.online.stateChanged.connect(lambda _: self._live())
        self.clip_enabled.stateChanged.connect(lambda _: self._live())

    def _pick(self, which):
        """弹出取色器并更新对应颜色块。"""
        cur = {"hi": self.hi_color, "txt": self.txt_color, "bg": self.bg_color}[which]
        c = QColorDialog.getColor(cur, self, "选择颜色")
        if c.isValid():
            if which == "hi":
                self.hi_color = c
                self._paint_btn(self.hi_btn, c)
            elif which == "txt":
                self.txt_color = c
                self._paint_btn(self.txt_btn, c)
            else:
                self.bg_color = c
                self._paint_btn(self.bg_btn, c)
            self._live()

    def _collect(self):
        """把界面上所有控件的值写回配置字典。"""
        c = self.config
        c["opacity"] = self.opacity.value() / 100
        c["bg_opacity"] = self.bg.value() / 100
        c["font_size"] = self.font_size.value()
        c["width"] = self.panel_width.value()
        c["height"] = self.panel_height.value()
        c["line_count"] = self.lines.value()
        c["align"] = self.align.currentData()
        c["display_mode"] = self.mode.currentData()
        c["depth"] = self.depth.value()
        c["highlight_color"] = self.hi_color.name()
        c["text_color"] = self.txt_color.name()
        c["bg_color"] = self.bg_color.name()
        c["locked"] = self.locked.isChecked()
        c["translate_enabled"] = self.translate.isChecked()
        c["player_mode"] = self.player_mode.currentData()
        c["online_lyrics"] = self.online.isChecked()
        c["current_line_pick"] = self.pick.currentData()
        c["sync_offset"] = round(self.offset.value(), 1)
        c["clipboard_import"] = self.clip_enabled.isChecked()

    def _live(self):
        """控件变化时：收集配置并实时应用到悬浮窗。"""
        self._collect()
        mode = self.config.get("player_mode", "auto")
        if mode != self._last_mode:
            self._last_mode = mode
            self.player_mode_changed.emit(mode)
            if mode == "cloudmusic":
                QTimer.singleShot(0, lambda: _show_netease_copy_tip(self))
        self.overlay.apply_config()
        self.overlay.set_locked(self.config["locked"])
        self.overlay.set_online_lyrics(self.config["online_lyrics"])
        self.refresh_library_status()

    # ---- 对外接口 ----
    def set_started(self, flag):
        """切换“开始使用/已启动”按钮状态。"""
        self.btn_start.setEnabled(not flag)
        self.btn_start.setText("已启动" if flag else "开始使用")

    def refresh(self):
        """按当前配置回填全部控件（期间屏蔽信号，避免触发实时联动）。"""
        c = self.config
        widgets = (self.mode, self.depth, self.opacity, self.bg, self.font_size,
                   self.panel_width, self.panel_height, self.lines, self.align,
                   self.locked, self.translate, self.online, self.pick, self.offset,
                   self.clip_enabled, self.player_mode)
        for w in widgets:
            w.blockSignals(True)
        self.mode.setCurrentIndex(0 if c.get("display_mode", "flat") == "flat" else 1)
        self.depth.setValue(int(c.get("depth", 70)))
        self.opacity.setValue(int(c["opacity"] * 100))
        self.bg.setValue(int(c["bg_opacity"] * 100))
        self.font_size.setValue(c["font_size"])
        self.panel_width.setValue(c["width"])
        self.panel_height.setValue(c.get("height", 0))
        self.lines.setValue(c["line_count"])
        self.align.setCurrentIndex({"left": 0, "center": 1, "right": 2}.get(c["align"], 1))
        self.locked.setChecked(c["locked"])
        self.translate.setChecked(c["translate_enabled"])
        self.player_mode.setCurrentIndex(
            {"auto": 0, "qqmusic": 1, "kugou": 2, "cloudmusic": 3}.get(
                c.get("player_mode", "auto"), 0))
        self.online.setChecked(c.get("online_lyrics", True))
        self.pick.setCurrentIndex(
            {"auto": 0, "first": 1, "last": 2}.get(c.get("current_line_pick", "auto"), 0))
        self.offset.setValue(float(c.get("sync_offset", 0.0)))
        self.clip_enabled.setChecked(c.get("clipboard_import", True))
        self.hi_color = QColor(c["highlight_color"])
        self.txt_color = QColor(c["text_color"])
        self.bg_color = QColor(c["bg_color"])
        self._paint_btn(self.hi_btn, self.hi_color)
        self._paint_btn(self.txt_btn, self.txt_color)
        self._paint_btn(self.bg_btn, self.bg_color)
        self._last_mode = str(c.get("player_mode", "auto"))
        self.refresh_library_status()
        for w in widgets:
            w.blockSignals(False)

    def _start_clicked(self):
        """点击“开始使用”：应用配置并通知外部启动采集。"""
        self._collect()
        if self.on_start:
            self.on_start()
        self.set_started(True)


class LyricLibraryDialog(QDialog):
    """本地歌词库编辑窗口：左侧列表，右侧歌名/歌手/歌词正文。"""

    def __init__(self, libraries: LyricLibraries, overlay, parent=None,
                 prefill_current=True, clipboard_raw=None):
        super().__init__(parent)
        self.libraries = libraries
        self.lib_key = self.libraries.active_key
        self.library = self.libraries.get(self.lib_key)
        self.overlay = overlay
        self._clipboard_raw = clipboard_raw
        self.setWindowTitle("歌词库")
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(680, 560)
        self.setStyleSheet(_QSS)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("所属播放器歌词库"))
        self.lib_combo = QComboBox()
        for key in self.libraries.keys():
            self.lib_combo.addItem(f"{PLAYER_LIBRARY_NAMES[key]}歌词库", key)
        self.lib_combo.setCurrentIndex(max(0, self.lib_combo.findData(self.lib_key)))
        top.addWidget(self.lib_combo)
        note = QLabel("默认随播放器自动切换；这里可切换查看或编辑其他播放器的歌词库")
        note.setStyleSheet("color: #6f7787; font-size: 11px;")
        top.addWidget(note)
        top.addStretch(1)
        root.addLayout(top)
        tip = QLabel("点「导入歌词…」会自动读取剪贴板里的歌词（剪贴板没有歌词时改为选择文件），"
                     "并自动过滤制作名单、署名信息等非歌词行；从剪贴板导入时会按首行"
                     "（“歌名 - 歌手”或“歌手 - 歌名”，自动判断顺序）识别歌名/歌手；"
                     "非中文歌词自带的中文译文会自动与原文配对，只显示主要原文语言"
                     "（译文不显示，仅用于同步当前句）。"
                     "保存后按「歌名+歌手」自动匹配，命中时优先于联网歌词。支持纯文本或带 [00:12.34] 时间戳的 LRC。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #8b93a4; font-size: 12px;")
        root.addWidget(tip)
        self.path_label = QLabel("")
        self.path_label.setWordWrap(True)
        self.path_label.setStyleSheet("color: #5f6675; font-size: 10px;")
        self.path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.path_label)
        self.lib_combo.currentIndexChanged.connect(self._switch_library)
        self._update_path_label()

        body = QHBoxLayout()
        body.setSpacing(12)
        left = QVBoxLayout()
        left.addWidget(QLabel("库中歌曲"))
        self.lst = QListWidget()
        self.lst.setMinimumWidth(190)
        self.lst.itemSelectionChanged.connect(self._on_select)
        left.addWidget(self.lst, 1)
        body.addLayout(left, 0)

        right = QVBoxLayout()
        form = QFormLayout()
        form.setHorizontalSpacing(10)
        self.ed_title = QLineEdit()
        self.ed_artist = QLineEdit()
        form.addRow("歌名", self.ed_title)
        form.addRow("歌手", self.ed_artist)
        right.addLayout(form)
        self.hint = QLabel(
            "提示：导入音乐软件自带的歌词时，当前句同步最准"
            "（QQ音乐/酷狗右键歌词「复制歌词」；网易云电脑版需在歌词页选中歌词后 Ctrl+C；"
            "再点下方「导入歌词…」自动读取并清理，或按 Ctrl+Alt+K；"
            "右键「保存歌词」得到 .lrc、QQ音乐缓存目录里的 .qrc 也可导入）。")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color: #8a93a6; font-size: 11px;")
        right.addWidget(self.hint)
        self.ed_raw = QPlainTextEdit()
        self.ed_raw.setPlaceholderText(
            "在此粘贴整首歌词……\n"
            "获取方法：QQ音乐/酷狗右键歌词「复制歌词」；网易云电脑版在歌词页选中歌词后 Ctrl+C；\n"
            "再点下方「导入歌词…」（自动读取剪贴板并过滤非歌词行），或按 Ctrl+Alt+K。\n"
            "可带 [00:12.34] 时间戳，也可以直接粘贴多行纯文本。")
        right.addWidget(self.ed_raw, 1)
        body.addLayout(right, 1)
        root.addLayout(body, 1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color: #7bbf86; font-size: 11px;")
        root.addWidget(self.status)

        btns = QHBoxLayout()
        self.btn_current = QPushButton("填充当前播放歌曲")
        self.btn_current.clicked.connect(self._fill_current)
        self.btn_import = QPushButton("导入歌词…")
        self.btn_import.setToolTip(
            "剪贴板里有歌词时：直接导入剪贴板内容并自动过滤非歌词行；\n"
            "剪贴板没有歌词（或已导入过同一份）时：选择 .txt / .lrc / .qrc 文件，\n"
            "同样自动过滤；浏览从歌词库文件夹开始。")
        self.btn_import.clicked.connect(self._import_lyrics)
        self.btn_search = QPushButton("在线搜索候选…")
        self.btn_search.setToolTip("同时搜索网易云 / LRCLIB / QQ音乐 / 酷狗，选一个候选填入。")
        self.btn_search.clicked.connect(self._search_online)
        self.btn_folder = QPushButton("打开歌词库文件夹")
        self.btn_folder.setToolTip(
            "打开软件自带的 lyrics 文件夹（内含各播放器独立的歌词库文件）。\n"
            "找不到播放器缓存目录时，可以把歌词文件直接粘贴到该文件夹，\n"
            "再点「导入歌词…」（会从这里开始浏览）。")
        self.btn_folder.clicked.connect(self._open_library_folder)
        self.btn_clean = QPushButton("清理非歌词行")
        self.btn_clean.setToolTip(
            "手动再清理一次：删除制作名单/署名信息（含“标签：内容”行）、\n"
            "段落标记（[Chorus]/【副歌】）和歌名/歌手横幅行，清理结果回填编辑区。\n"
            "（导入和保存时也会自动清理）")
        self.btn_clean.clicked.connect(self._clean_editor)
        self.btn_help = QPushButton("导入歌词流程…")
        self.btn_help.setToolTip("查看从音乐软件获取歌词并导入歌词库的具体步骤。")
        self.btn_help.clicked.connect(self._show_import_help)
        self.btn_del = QPushButton("删除选中")
        self.btn_del.clicked.connect(self._delete)
        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.accept)
        self.btn_save = QPushButton("保存并应用")
        self.btn_save.setObjectName("primary")
        self.btn_save.clicked.connect(self._save)
        btns.addWidget(self.btn_current)
        btns.addWidget(self.btn_import)
        btns.addWidget(self.btn_search)
        btns.addWidget(self.btn_folder)
        btns.addWidget(self.btn_clean)
        btns.addWidget(self.btn_help)
        btns.addWidget(self.btn_del)
        btns.addStretch(1)
        btns.addWidget(self.btn_save)
        btns.addWidget(self.btn_close)
        root.addLayout(btns)

        self._refresh()
        if prefill_current:
            self._fill_current()
        if clipboard_raw:
            self._load_text(clipboard_raw, "剪贴板")
        if self.lib_key == "cloudmusic":
            QTimer.singleShot(0, lambda: _show_netease_copy_tip(self))

    def _update_path_label(self):
        """刷新当前编辑库的路径说明。"""
        self.path_label.setText(
            f"当前编辑：{PLAYER_LIBRARY_NAMES.get(self.lib_key, self.lib_key)}歌词库 · {self.library.path}")

    def _switch_library(self, _index):
        """切换要查看/编辑的播放器歌词库（不影响正在播放的自动选库）。"""
        key = self.lib_combo.currentData()
        if not key or key == self.lib_key:
            return
        self.lib_key = key
        self.library = self.libraries.get(key)
        self._update_path_label()
        self.ed_title.clear()
        self.ed_artist.clear()
        self.ed_raw.clear()
        self._refresh()
        if key == "cloudmusic":
            QTimer.singleShot(0, lambda: _show_netease_copy_tip(self))
        self.status.setText(f"已切换到 {PLAYER_LIBRARY_NAMES.get(key, key)} 歌词库。")

    def _refresh(self):
        """按库内容重建左侧列表。"""
        self.lst.blockSignals(True)
        self.lst.clear()
        for e in self.library.entries():
            artist = e.get("artist", "")
            label = f"{e['title']} — {artist}" if artist else e["title"]
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, (e["title"], artist))
            self.lst.addItem(item)
        self.lst.blockSignals(False)

    def _select(self, title, artist):
        """在列表中选中指定歌曲。"""
        for i in range(self.lst.count()):
            item = self.lst.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == (title, artist):
                self.lst.setCurrentItem(item)
                return

    def _on_select(self):
        """选中列表项时把内容载入右侧编辑区。"""
        item = self.lst.currentItem()
        if item is None:
            return
        title, artist = item.data(Qt.ItemDataRole.UserRole)
        self.ed_title.setText(title)
        self.ed_artist.setText(artist)
        raw = self.library.get_raw(title, artist) or ""
        self.ed_raw.setPlainText(raw)
        self.status.setText("")

    def _fill_current(self):
        """用当前播放歌曲填充歌名/歌手，并载入库中已有内容。"""
        title, artist = self.overlay.song_title, self.overlay.song_artist
        if not title:
            self.status.setText("当前没有检测到正在播放的歌曲，请手动填写歌名与歌手。")
            return
        self.ed_title.setText(title)
        self.ed_artist.setText(artist)
        raw = self.library.get_raw(title, artist)
        if raw:
            self.ed_raw.setPlainText(raw)
            self.status.setText("已载入库中已有的歌词，可修改后保存。")
        else:
            self.status.setText("已填入当前歌曲，请粘贴歌词后点击「保存并应用」。")

    def _show_import_help(self):
        """说明如何从音乐软件取得歌词并导入歌词库。"""
        QMessageBox.information(self, "导入歌词流程", (
            "方法一：复制歌词后一键导入（最快，推荐）\n"
            "1. 播放歌曲，在播放器里打开歌词页或桌面歌词；\n"
            "2. 复制歌词：\n"
            "   · QQ音乐 / 酷狗音乐：右键歌词 →「复制歌词」；\n"
            "   · 网易云音乐电脑版没有「复制歌词」按钮：在歌词页拖选或\n"
            "     Ctrl+A 选中歌词后按 Ctrl+C 复制；\n"
            "3. 回到本软件点「导入歌词…」：会自动读取剪贴板里的歌词，\n"
            "   并自动过滤制作名单、署名信息等非歌词行；\n"
            "   （按 Ctrl+Alt+K 可直接打开当前歌曲的入库窗口并填入）\n"
            "4. 核对歌名/歌手，点「保存并应用」。\n\n"
            "方法二：导入 .lrc / .txt / .qrc 文件（与桌面歌词同版本时同步最准）\n"
            "1. 获取歌词文件：\n"
            "   · 播放器里右键歌词 →「保存歌词 / 另存为」，得到 .lrc 文件；\n"
            "   · 或在本窗口点「在线搜索候选…」，直接选用网易云 / LRCLIB /\n"
            "     QQ音乐 / 酷狗的歌词（不需要手动复制）；\n"
            "   · 播放器缓存里通常也有歌词文件（各版本位置不同，一般在\n"
            "     %APPDATA% 或 %LOCALAPPDATA% 下以播放器命名的目录中；\n"
            "     部分版本缓存为加密/JSON 格式，不一定能直接导入，优先用前两种）。\n"
            "   · QQ音乐缓存目录里的 .qrc 可直接导入（未加密的常见版本支持）；\n"
            "     若提示无法解析（新版加密），改走「复制歌词」或「在线搜索候选」。\n"
            "2. 让剪贴板里没有歌词（或已完成一次剪贴板导入）后，点「导入歌词…」\n"
            "   选择 .lrc / .txt / .qrc 文件；导入后同样自动过滤非歌词行；\n"
            "3. 核对歌名/歌手 →「保存并应用」。\n\n"
            "方法三：找不到播放器缓存目录时（如 QQ音乐的 D 盘缓存）\n"
            "1. 点「打开歌词库文件夹」，把要用的 .qrc / .lrc / .txt 文件\n"
            "   直接复制粘贴到这个文件夹；\n"
            "2. 回到本窗口点「导入歌词…」，浏览会从该文件夹开始；\n"
            "3. 选中文件 → 保存。导入后原文件可自行删除。\n\n"
            "说明：每个播放器（QQ音乐 / 酷狗音乐 / 网易云音乐）使用独立的歌词库，\n"
            "按播放器模式自动切换；本窗口顶部下拉可切换查看/编辑其他播放器的歌词库。\n"
            "纯文本歌词（无时间戳）由桌面歌词同步当前句；\n"
            "带时间戳的 LRC 会保留时间标签；导入与播放器桌面歌词同一版本的\n"
            "歌词时，当前句对得最准。酷狗复制非中文歌曲歌词时自带的中文译文\n"
            "会自动与原文配对、只显示主要原文语言（译文不显示，仅用于同步当前句）。"))

    def _open_library_folder(self):
        """打开歌词库文件夹，提示可把歌词文件粘贴进去再导入。"""
        folder = library_dir()
        try:
            os.startfile(folder)
        except OSError as exc:
            QMessageBox.warning(self, "歌词库文件夹",
                                f"无法打开文件夹：\n{folder}\n{exc}")
            return
        files = "\n".join(
            f"· {PLAYER_LIBRARY_NAMES[k]}：lyrics_library_{k}.json"
            for k in self.libraries.keys())
        QMessageBox.information(
            self, "把歌词文件粘贴到歌词库文件夹",
            f"已打开歌词库文件夹：\n{folder}\n\n"
            f"各播放器歌词库文件：\n{files}\n"
            f"当前编辑：{self.library.path}\n\n"
            "找不到播放器缓存目录时，可以这样做：\n"
            "1. 把 .lrc / .txt / .qrc 歌词文件复制粘贴到该文件夹；\n"
            "2. 回到本窗口点「导入歌词…」（浏览会从这个文件夹开始）；\n"
            "3. 选择文件，确认歌名/歌手后保存。导入后原文件可自行删除。")

    @staticmethod
    def _looks_like_lyrics(text):
        """粗略判断剪贴板文本像不像歌词（用于“导入歌词”优先读剪贴板）。"""
        t = (text or "").strip()
        return bool(t) and ("\n" in t or len(t) >= 10)

    def _load_text(self, raw, source_label, extra=""):
        """把外部文本载入编辑区：自动过滤非歌词行，并提示清理了多少行。"""
        raw = (raw or "").strip()
        if not raw:
            self.status.setText("没有可导入的歌词内容。")
            return
        # 剪贴板/空字段时：按首行“歌名 - 歌手”（顺序可能相反）识别歌名与歌手
        header_applied = False
        field_title = self.ed_title.text().strip()
        field_artist = self.ed_artist.text().strip()
        hint_title, hint_artist = field_title, field_artist
        if source_label == "剪贴板" and not hint_title:
            # 字段为空时用当前播放歌曲辅助判断首行顺序，不直接填错
            hint_title = (getattr(self.overlay, "song_title", "") or "").strip()
            hint_artist = (getattr(self.overlay, "song_artist", "") or "").strip()
        if source_label == "剪贴板" or not field_title:
            header = parse_song_header(raw, hint_title, hint_artist)
            if header:
                self.ed_title.setText(header[0])
                self.ed_artist.setText(header[1])
                header_applied = True
        title, artist = self.ed_title.text().strip(), self.ed_artist.text().strip()
        cleaned = clean_library_text(raw, title, artist)
        removed = 0
        if cleaned.strip():
            removed = (len([ln for ln in raw.splitlines() if ln.strip()])
                       - len([ln for ln in cleaned.splitlines() if ln.strip()]))
            raw = cleaned
        self.ed_raw.setPlainText(raw)
        notes = []
        if header_applied:
            notes.append("已从首行识别歌名/歌手")
        elif source_label == "剪贴板":
            if field_title:
                notes.append("未确认首行歌名/歌手顺序，保留原歌名/歌手")
            else:
                notes.append("未识别到可确认的歌名/歌手首行，请手动填写")
        if raw.strip():
            entries = parse_lyrics(raw, title, artist)
            if (entries and isinstance(entries[0], (tuple, list))
                    and not is_timed_entry(entries[0])):
                paired = sum(1 for e in entries if len(e) > 1 and e[1])
                if paired:
                    notes.append(f"识别到双语对照 {paired} 句，只显示主要原文语言（译文不显示）")
        if removed:
            notes.append(f"已自动过滤 {removed} 行非歌词内容")
        note = ("，" + "；".join(notes)) if notes else ""
        self.status.setText(
            f"已从{source_label}导入{extra}{note}，确认歌名/歌手后点「保存并应用」。")

    def _import_lyrics(self):
        """一键导入：优先读取剪贴板（并自动清理），否则选择歌词文件。"""
        clip = QApplication.clipboard().text().strip()
        if self._looks_like_lyrics(clip):
            # 剪贴板内容清理后和编辑区不同才导入；导入后可再次点击改为选文件
            cleaned_clip = clean_library_text(
                clip, self.ed_title.text().strip(), self.ed_artist.text().strip())
            if cleaned_clip.strip() and cleaned_clip != self.ed_raw.toPlainText().strip():
                self._load_text(clip, "剪贴板")
                return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择歌词文件", library_dir(),
            "歌词文件 (*.txt *.lrc *.qrc);;所有文件 (*.*)")
        if not path:
            return
        if not self.ed_title.text().strip():
            self.ed_title.setText(os.path.splitext(os.path.basename(path))[0])
        if path.lower().endswith(".qrc"):
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError as exc:
                QMessageBox.warning(self, "歌词库", f"读取文件失败：{exc}")
                return
            entries = parse_qrc(data)
            if not entries:
                QMessageBox.warning(
                    self, "歌词库",
                    "无法解析这个 .qrc（QQ音乐新版可能是加密格式）。\n\n"
                    "替代办法：\n"
                    "1. QQ音乐里右键歌词 →「复制歌词」，回到本软件按 Ctrl+Alt+K；\n"
                    "2. 或在库窗口点「在线搜索候选…」直接选用网易云 / LRCLIB / QQ音乐的歌词。")
                return
            self._load_text(entries_to_raw(entries), ".qrc 文件",
                            f"（{len(entries)} 行，带时间戳）")
            return
        try:
            raw = _read_text_file(path)
        except OSError as exc:
            QMessageBox.warning(self, "歌词库", f"读取文件失败：{exc}")
            return
        self._load_text(raw, "文件")

    def _search_online(self):
        """在线搜索多源候选歌词，选用后填入编辑区。"""
        title = self.ed_title.text().strip()
        if not title:
            QMessageBox.information(self, "在线搜索", "请先填写歌名。")
            return
        dlg = LyricCandidatesDialog(title, self.ed_artist.text().strip(), self)
        ok = dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected
        cand = dlg.selected if ok else None
        dlg.deleteLater()
        if cand:
            self.ed_title.setText(cand["title"])
            self.ed_artist.setText(cand["artist"])
            self._load_text(cand["raw"], f"「{cand['source']}」")
            if dlg.save_direct:
                self._save()

    def _clean_editor(self):
        """手动触发清理：删除非歌词行后回填编辑区，供预览与再编辑。"""
        raw = self.ed_raw.toPlainText()
        if not raw.strip():
            self.status.setText("编辑区为空，请先粘贴或导入歌词。")
            return
        cleaned = clean_library_text(raw, self.ed_title.text().strip(),
                                     self.ed_artist.text().strip())
        if not cleaned:
            self.status.setText("清理后没有剩余歌词，请检查内容。")
            return
        removed = len([ln for ln in raw.splitlines() if ln.strip()]) \
            - len(cleaned.splitlines())
        self.ed_raw.setPlainText(cleaned)
        self.status.setText(f"已移除 {removed} 行非歌词内容，确认后可保存。")

    def _save(self):
        """保存到歌词库；若正是当前播放歌曲则立即应用。"""
        title = self.ed_title.text().strip()
        artist = self.ed_artist.text().strip()
        raw = self.ed_raw.toPlainText()
        if not title:
            QMessageBox.warning(self, "歌词库", "请填写歌名。")
            return
        # 入库前自动去掉制作名单、段落标记、歌名/歌手横幅，保证库内只有正式歌词
        cleaned = clean_library_text(raw, title, artist)
        if cleaned.strip():
            raw = cleaned
            self.ed_raw.setPlainText(raw)
        if not self.library.upsert(title, artist, raw):
            QMessageBox.warning(self, "歌词库", "歌词内容为空，未保存。")
            return
        lines = self.library.lookup_lines(title, artist)
        self._refresh()
        self._select(title, artist)
        if not lines:
            self.status.setText("已保存，但没有解析出歌词行，请检查粘贴内容。")
            return
        words = "句" if (isinstance(lines[0], (tuple, list))
                         and not is_timed_entry(lines[0])) else "行"
        self.status.setText(f"已保存（{len(lines)} {words}）。")
        self._apply_if_current(title, artist)

    def _apply_if_current(self, title, artist):
        """保存的歌词若匹配当前播放歌曲，立即套用（含时间轴）。"""
        ov = self.overlay
        if not ov.song_title:
            return
        if self.lib_key != self.libraries.active_key:
            self.status.setText(
                f"已保存到 {PLAYER_LIBRARY_NAMES.get(self.lib_key, self.lib_key)} 歌词库；"
                f"当前使用的是 {PLAYER_LIBRARY_NAMES.get(self.libraries.active_key, '')} 歌词库，"
                "未应用到当前歌曲。")
            return
        if self.library.find(ov.song_title, ov.song_artist) is not self.library.find(title, artist):
            return
        lines = self.library.lookup_lines(ov.song_title, ov.song_artist)
        if not lines:
            return
        if not ov.config.get("online_lyrics", True):
            self.status.setText("已保存。当前未开启「加载整首歌词」，开启后才会显示。")
            return
        ov.set_lyrics(ov.song_title, ov.song_artist, lines, source="library")
        self.status.setText("已保存，并已应用到当前播放歌曲。")

    def _delete(self):
        """删除选中的歌词记录（需确认）。"""
        item = self.lst.currentItem()
        if item is None:
            return
        title, artist = item.data(Qt.ItemDataRole.UserRole)
        name = f"{title} — {artist}" if artist else title
        if QMessageBox.question(self, "歌词库", f"确定从歌词库删除「{name}」？") \
                != QMessageBox.StandardButton.Yes:
            return
        self.library.remove(title, artist)
        self._refresh()
        self.ed_raw.clear()
        self.status.setText("已删除。")


class LyricCandidatesDialog(QDialog):
    """在线多源候选歌词：搜索网易云 / LRCLIB / QQ音乐 / 酷狗并预览选用。"""

    def __init__(self, title, artist, parent=None):
        super().__init__(parent)
        self.selected = None
        self.save_direct = False
        self._worker = None
        self.setWindowTitle("在线搜索候选歌词")
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(720, 560)
        self.setStyleSheet(_QSS)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.addWidget(QLabel("歌名"))
        self.ed_title = QLineEdit(title)
        top.addWidget(self.ed_title, 3)
        top.addWidget(QLabel("歌手"))
        self.ed_artist = QLineEdit(artist)
        top.addWidget(self.ed_artist, 2)
        self.btn_go = QPushButton("搜索")
        self.btn_go.clicked.connect(self._start_search)
        top.addWidget(self.btn_go)
        root.addLayout(top)

        body = QHBoxLayout()
        body.setSpacing(10)
        self.lst = QListWidget()
        self.lst.setMinimumWidth(250)
        self.lst.currentItemChanged.connect(self._show_preview)
        body.addWidget(self.lst, 0)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText("选择左侧候选后在此预览歌词。")
        body.addWidget(self.preview, 1)
        root.addLayout(body, 1)

        self.status = QLabel("")
        self.status.setStyleSheet("color: #8b93a4; font-size: 11px;")
        root.addWidget(self.status)

        btns = QHBoxLayout()
        self.btn_use = QPushButton("填入编辑区")
        self.btn_use.clicked.connect(lambda: self._use(False))
        self.btn_save = QPushButton("直接保存并应用")
        self.btn_save.setObjectName("primary")
        self.btn_save.clicked.connect(lambda: self._use(True))
        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.reject)
        btns.addStretch(1)
        btns.addWidget(self.btn_use)
        btns.addWidget(self.btn_save)
        btns.addWidget(self.btn_close)
        root.addLayout(btns)

        self._start_search()

    def _start_search(self):
        """启动后台多源搜索。"""
        title = self.ed_title.text().strip()
        if not title:
            self.status.setText("请填写歌名。")
            return
        if self._worker is not None and self._worker.isRunning():
            return
        self.lst.clear()
        self.preview.clear()
        self.status.setText("正在搜索多源候选歌词…")
        self.btn_go.setEnabled(False)
        self._worker = CandidateFetchThread(title, self.ed_artist.text().strip(), self)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_done(self, items):
        """搜索完成：填充候选列表。"""
        self.btn_go.setEnabled(True)
        self.status.setText(f"找到 {len(items)} 条候选。")
        for c in items:
            item = QListWidgetItem(
                f"{c['source']} · {c['title']} — {c['artist'] or '未知歌手'}"
                f"（{c['count']} 行）")
            item.setData(Qt.ItemDataRole.UserRole, c)
            self.lst.addItem(item)
        if items:
            self.lst.setCurrentRow(0)
        else:
            self.status.setText("没有找到候选，可尝试修改歌名后重新搜索。")

    def _show_preview(self, *_):
        """显示所选候选的歌词预览。"""
        item = self.lst.currentItem()
        if item is not None:
            self.preview.setPlainText(item.data(Qt.ItemDataRole.UserRole)["preview"])

    def _use(self, save_direct):
        """选中候选并关闭窗口；save_direct=True 表示直接保存。"""
        item = self.lst.currentItem()
        if item is None:
            self.status.setText("请先选择一条候选。")
            return
        self.selected = item.data(Qt.ItemDataRole.UserRole)
        self.save_direct = save_direct
        self.accept()

    def closeEvent(self, event):
        """关闭前等待后台搜索结束，避免销毁运行中的线程。"""
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(16000)
        super().closeEvent(event)
