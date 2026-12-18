"""Windows 系统媒体会话（SMTC）：直接读取播放器的播放位置，作为首选时钟。

播放器（QQ音乐/网易云/酷狗）会向系统媒体控制上报当前歌曲与播放进度，
拿到的是真实位置而非推测值：暂停、拖动进度、切歌都会立即反映。
播放器未上报时发出 None，悬浮窗自动退回 OCR 推算。
"""
import asyncio
import ctypes

from PySide6.QtCore import QThread, Signal

# 播放器应用 ID 里出现这些片段即视为目标播放器
_APP_HINTS = ("qqmusic", "cloudmusic", "kugou")
_PLAYING = 4  # GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING


class MediaClockThread(QThread):
    """后台轮询 SMTC 并发出采样：(位置ms, 播放中, 倍速, 总长ms, 歌名, 歌手)。

    发出 None 表示当前拿不到媒体会话。
    """

    sample = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = True

    def run(self):
        ctypes.windll.ole32.CoInitializeEx(None, 0x2)  # MTA：WinRT 要求
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(self._poll_forever())
        finally:
            loop.close()

    async def _poll_forever(self):
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Manager)
        try:
            mgr = await Manager.request_async()
        except Exception:
            mgr = None
        while self._running:
            try:
                if mgr is None:
                    mgr = await Manager.request_async()
                sess = self._pick(mgr)
                if sess is None:
                    self.sample.emit(None)
                else:
                    self.sample.emit(await self._read(sess))
            except Exception:
                # 会话失效或播放器退出：下一轮重新获取管理器
                mgr = None
                self.sample.emit(None)
            await asyncio.sleep(0.35)

    @staticmethod
    def _pick(mgr):
        """在多个媒体会话中优先选择正在播放的播放器。"""
        fallback = None
        try:
            sessions = mgr.get_sessions()
        except Exception:
            return None
        for s in sessions:
            app = (s.source_app_user_model_id or "").lower()
            if not any(h in app for h in _APP_HINTS):
                continue
            try:
                if int(s.get_playback_info().playback_status) == _PLAYING:
                    return s
            except Exception:
                pass
            fallback = fallback or s
        return fallback

    @staticmethod
    async def _read(sess):
        info = sess.get_playback_info()
        tl = sess.get_timeline_properties()
        title = artist = ""
        try:
            props = await sess.try_get_media_properties_async()
            title, artist = props.title or "", props.artist or ""
        except Exception:
            pass
        return (int(tl.position.total_seconds() * 1000),
                int(info.playback_status) == _PLAYING,
                float(info.playback_rate or 1.0),
                int(tl.end_time.total_seconds() * 1000),
                title, artist)

    def stop(self):
        self._running = False
        self.wait(3000)
