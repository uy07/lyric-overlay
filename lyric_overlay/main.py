"""程序入口与总装：创建悬浮窗、托盘菜单、全局快捷键，并把各线程连起来。

线程分工：
- CaptureThread    识别播放器窗口并 OCR 歌词（capture.py）
- LyricFetchThread 联网取整首歌词（lyric_source.py）
- TranslateThread  外语歌词翻译（translate.py）
三者都通过 Qt 信号与主线程（UI）交互，避免阻塞界面。
"""
import ctypes
import os
import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QAction, QBrush, QColor, QIcon, QLinearGradient,
                           QPainter, QPainterPath, QPen, QPixmap, QTransform)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import config, hotkeys, win32
from .capture import CaptureThread
from .lyric_library import LyricLibraries
from .lyric_source import LyricFetchThread
from .media_session import MediaClockThread
from .overlay import LyricOverlay
from .settings_dialog import SettingsDialog
from .translate import TranslateThread

VERSION = "1.0.1"  # 正式版本号
BUILD_TAG = "2026-12-21a"  # 构建标识：显示在托盘提示与菜单底部，便于确认版本

_ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


# ---- 工具函数 ----
def _icon_pixmap(size: int) -> QPixmap:
    """绘制应用图标：深色圆角方块 + 橙黄渐变八分音符（按 256 坐标系矢量缩放）。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 256.0, size / 256.0)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(28, 31, 40))
    p.drawRoundedRect(QRectF(0, 0, 256, 256), 56, 56)

    grad = QLinearGradient(150, 40, 90, 210)
    grad.setColorAt(0.0, QColor(255, 214, 92))
    grad.setColorAt(0.5, QColor(250, 170, 58))
    grad.setColorAt(1.0, QColor(230, 128, 44))
    brush = QBrush(grad)

    head = QPainterPath()
    head.addEllipse(QPointF(0, 0), 36, 28)
    t = QTransform()
    t.translate(104, 184)
    t.rotate(-24)
    p.setBrush(brush)
    p.drawPath(t.map(head))

    stem = QPainterPath()
    stem.moveTo(131, 180)
    stem.lineTo(131, 66)
    stem.cubicTo(131, 42, 160, 42, 175, 62)
    stem.cubicTo(184, 74, 184, 90, 176, 104)
    pen = QPen(brush, 21)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(stem)
    p.end()
    return pm


def make_icon() -> QIcon:
    """多尺寸应用图标（托盘、窗口、对话框共用）。"""
    icon = QIcon()
    for size in _ICON_SIZES:
        icon.addPixmap(_icon_pixmap(size))
    return icon


def single_instance():
    """用命名互斥体保证只有一个实例；已存在则返回 False。"""
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW(None, False, "GameLyricOverlay_SingleInstance")
    return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


class App:
    """应用总装：持有各组件与线程，负责信号连接、托盘、快捷键与退出。"""

    def __init__(self):
        # ---- 配置与组件 ----
        self.cfg = config.load()
        self.overlay = LyricOverlay(self.cfg)
        self.libraries = LyricLibraries()   # 按播放器分库，随播放器/模式自动切换
        self.libraries.set_mode(self.cfg.get("player_mode", "auto"))
        self.overlay.libraries = self.libraries  # 设置面板与热键入库共享同一组库
        self._fetch_keys = {}   # (歌名, 歌手) -> 发起联网请求时的歌词库标识
        self.capture = CaptureThread(self.cfg)
        self.translator = TranslateThread()
        self.lyrics = LyricFetchThread()
        self.media = MediaClockThread()   # 首选时钟：系统媒体会话（SMTC）
        # ---- 信号连接：把线程与界面串起来 ----
        self.overlay.request_translation.connect(self.translator.request)     # 需翻译 -> 翻译线程
        self.translator.done.connect(self.overlay.on_translation)             # 译文 -> 悬浮窗缓存
        self.media.sample.connect(self.overlay.set_media_clock)               # 真实播放位置 -> 悬浮窗
        self.capture.song_changed.connect(self.overlay.set_song)              # 切歌 -> 重置状态
        self.capture.song_changed.connect(self._on_song_lyrics)               # 切歌 -> 本地/联网歌词
        self.lyrics.fetched.connect(self._on_fetched)                         # 联网结果 -> 悬浮窗
        self.overlay.online_lyrics_requested.connect(self._request_lyrics)    # 开启联网 -> 本地优先
        self.overlay.geometry_changed.connect(self._on_overlay_resized)       # 拖拽缩放 -> 刷新面板
        self.capture.lyric_lines.connect(self.overlay.feed_lyrics)            # 识别歌词 -> 悬浮窗
        self.capture.status.connect(self.overlay.set_status)                  # 状态提示 -> 悬浮窗
        if os.environ.get("LYRIC_DEBUG"):
            # 调试模式：把采集过程打印到控制台
            self.capture.song_changed.connect(lambda *a: print("SONG", a, flush=True))
            self.capture.lyric_lines.connect(lambda *a: print("LYRIC", a, flush=True))
            self.capture.status.connect(lambda s: print("STATUS", s, flush=True))
        self._dialog = None  # 常驻设置面板（懒创建）

        # ---- 托盘图标与菜单动作 ----
        self.tray = QSystemTrayIcon(make_icon())
        self.tray.setToolTip(f"歌词投影 v{VERSION} · {BUILD_TAG}")
        self.act_visible = QAction("显示/隐藏悬浮窗 (Ctrl+Alt+H)")
        self.act_visible.triggered.connect(self.toggle_visible)
        self.act_lock = QAction("锁定/解锁悬浮窗 (Ctrl+Alt+L)")
        self.act_lock.triggered.connect(self.toggle_lock)
        self.act_settings = QAction("设置 (Ctrl+Alt+S)")
        self.act_settings.triggered.connect(self.open_settings)
        self.act_quit = QAction("退出")
        self.act_quit.triggered.connect(self.quit)
        self.act_kill = QAction("彻底退出（强制结束进程）")
        self.act_kill.triggered.connect(self.force_quit)
        self.menu = QMenu()
        self.menu.aboutToShow.connect(self._rebuild_menu)  # 每次弹出前重建，保证文字/版本最新
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(
            lambda r: self.open_settings() if r == QSystemTrayIcon.ActivationReason.DoubleClick else None)
        self.tray.show()

        # ---- 全局快捷键 ----
        self.filter = hotkeys.HotkeyFilter(self._on_hotkey)
        QApplication.instance().installNativeEventFilter(self.filter)
        self.registered = hotkeys.register_all()

        self._started = False
        self._open_settings()  # 启动即弹设置面板（不自动开始采集）

    # ---- 托盘菜单 ----
    def _rebuild_menu(self):
        """重建托盘菜单项（清空后按当前状态重新添加）。"""
        m = self.menu
        m.clear()
        m.addAction(self.act_visible)
        m.addAction(self.act_lock)
        m.addAction(self.act_settings)
        m.addSeparator()
        m.addAction(self.act_quit)
        m.addAction(self.act_kill)
        m.addSeparator()
        ver = QAction(f"v{VERSION} · 构建 {BUILD_TAG}", m)  # 禁用项，仅用于确认运行的是哪个版本
        ver.setEnabled(False)
        m.addAction(ver)

    # ---- 各组件回调 ----
    def _on_overlay_resized(self):
        """用户拖拽缩放悬浮窗后：把新尺寸同步回设置面板。"""
        if self._dialog is not None:
            self._dialog.refresh()

    def _on_song_lyrics(self, title, artist, player):
        """切歌时：按当前播放器切换到对应歌词库，再优先取本地歌词，否则联网。"""
        self.libraries.set_player(player)
        if self._dialog is not None:
            self._dialog.refresh_library_status()
        self._request_lyrics(title, artist)

    def _request_lyrics(self, title, artist):
        """歌词请求入口：对应歌词库命中则直接使用，否则交给联网线程。"""
        if not self.cfg.get("online_lyrics", True):
            return
        self.libraries.set_player(self.overlay.player_name)
        key = self.libraries.key_for_player(self.overlay.player_name)
        lines = self.libraries.get(key).lookup_lines(title, artist)
        if lines:
            self.overlay.set_lyrics(title, artist, lines, source="library")
        else:
            self._fetch_keys[(title, artist)] = key
            self.lyrics.request(title, artist)

    def _on_fetched(self, title, artist, lines):
        """联网结果：对应歌词库已有同一首歌时忽略，保证本地歌词优先。"""
        key = self._fetch_keys.pop((title, artist), None)
        if key is not None and key != self.libraries.key_for_player(self.overlay.player_name):
            return
        if self.libraries.get(key or self.libraries.active_key).lookup_lines(title, artist):
            return
        self.overlay.set_lyrics(title, artist, lines)

    def import_clipboard(self):
        """Ctrl+Alt+K：把剪贴板里的歌词一键填入当前歌曲的入库窗口。"""
        if not self.cfg.get("clipboard_import", True):
            return
        text = QApplication.clipboard().text().strip()
        if len(text) < 6:
            self.tray.showMessage("歌词投影", "剪贴板里没有可用歌词，请先在音乐软件中复制歌词",
                                  QSystemTrayIcon.MessageIcon.Warning)
            return
        self._open_settings()
        self._dialog.open_library_dialog(prefill=True, clipboard_raw=text)

    def _open_settings(self):
        """打开（或唤起）常驻设置面板。"""
        if self._dialog is None:
            self._dialog = SettingsDialog(self.cfg, self.overlay,
                                          started=self._started, on_start=self._on_start)
            self._dialog.player_mode_changed.connect(self._on_player_mode_changed)
        else:
            self._dialog.refresh()
            self._dialog.set_started(self._started)
        self._dialog.show()
        self._dialog.raise_()
        self._dialog.activateWindow()

    def _on_player_mode_changed(self, mode):
        """设置面板切换播放器模式：手动模式固定对应歌词库，auto 继续跟随播放器。"""
        self.libraries.set_mode(mode)
        if self._dialog is not None:
            self._dialog.refresh_library_status()

    def _on_start(self):
        """点击“开始使用”：显示悬浮窗并启动各后台线程。"""
        if self._started:
            return
        self.overlay.apply_config()
        self.overlay.show()
        self.overlay.set_locked(self.cfg["locked"])
        win32.keep_topmost(int(self.overlay.winId()))
        self.capture.start()
        self.translator.start()
        self.lyrics.start()
        self.media.start()
        self._started = True
        config.save(self.cfg)
        self._sync_labels()

    def _on_hotkey(self, hid):
        """全局快捷键回调：1=锁定 2=显隐 3=设置 4=剪贴板歌词入库。"""
        if hid == 1:
            self.toggle_lock()
        elif hid == 2:
            self.toggle_visible()
        elif hid == 3:
            self.open_settings()
        elif hid == 4:
            self.import_clipboard()

    def _sync_labels(self):
        """根据当前状态刷新菜单动作的文案。"""
        self.act_lock.setText(
            "解锁悬浮窗 (Ctrl+Alt+L)" if self.cfg["locked"] else "锁定悬浮窗 (Ctrl+Alt+L)")
        self.act_visible.setText(
            "隐藏悬浮窗 (Ctrl+Alt+H)" if self.overlay.isVisible() else "显示悬浮窗 (Ctrl+Alt+H)")

    # ---- 托盘/快捷键动作 ----
    def toggle_lock(self):
        """切换锁定/解锁（锁定后鼠标穿透，不挡游戏操作）。"""
        self.overlay.set_locked(not self.cfg["locked"])
        if not self.cfg["locked"]:
            self.overlay.show()
            self.overlay.raise_()
        self._sync_labels()
        config.save(self.cfg)

    def toggle_visible(self):
        """显示/隐藏悬浮窗。"""
        if self.overlay.isVisible():
            self.overlay.hide()
        else:
            self.overlay.show()
            win32.keep_topmost(int(self.overlay.winId()))
        self._sync_labels()

    def open_settings(self):
        """对外入口：打开设置面板（供托盘与快捷键调用）。"""
        self._open_settings()

    def quit(self):
        """正常退出：停线程、注销快捷键、保存配置后退出。"""
        if self._dialog is not None:
            self._dialog.blockSignals(True)
            self._dialog.close()
            self._dialog = None
        self.capture.stop()
        self.translator.stop()
        if self.media.isRunning():
            self.media.stop()
        if self.lyrics.isRunning():
            self.lyrics.stop()
        hotkeys.unregister_all()
        config.save(self.cfg)
        QApplication.instance().quit()

    def force_quit(self):
        """强制退出：保存配置后直接结束进程（兜底，防止残留）。"""
        try:
            config.save(self.cfg)
        except Exception:
            pass
        os._exit(0)


def main():
    """应用入口：单实例检查 -> 创建 QApplication -> 组装 App -> 事件循环。"""
    if not single_instance():
        return
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # 关闭所有窗口不退出（常驻托盘）
    app.setApplicationName("歌词投影")
    app.setWindowIcon(make_icon())
    holder = App()
    if not all(holder.registered.values()):
        holder.tray.showMessage("歌词投影", "部分全局快捷键注册失败（可能被其他软件占用）",
                                QSystemTrayIcon.MessageIcon.Warning)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()