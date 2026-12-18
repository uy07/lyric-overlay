"""全局快捷键：RegisterHotKey + Qt 原生事件过滤器。

即使焦点在游戏里也能触发锁定/显隐/打开设置。
"""
import ctypes
import ctypes.wintypes

from PySide6.QtCore import QAbstractNativeEventFilter

user32 = ctypes.windll.user32

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
WM_HOTKEY = 0x0312

# 快捷键 ID -> (修饰键, 虚拟键码)
HOTKEYS = {
    1: (MOD_CONTROL | MOD_ALT, ord("L")),  # 锁定/解锁
    2: (MOD_CONTROL | MOD_ALT, ord("H")),  # 显示/隐藏
    3: (MOD_CONTROL | MOD_ALT, ord("S")),  # 打开设置
    4: (MOD_CONTROL | MOD_ALT, ord("K")),  # 剪贴板歌词一键入库
}


def register_all():
    """注册全部全局快捷键，返回 {id: 是否成功}。"""
    ok = {}
    for hid, (mods, vk) in HOTKEYS.items():
        ok[hid] = bool(user32.RegisterHotKey(None, hid, mods, vk))
    return ok


def unregister_all():
    """注销全部快捷键（退出时调用）。"""
    for hid in HOTKEYS:
        user32.UnregisterHotKey(None, hid)


class HotkeyFilter(QAbstractNativeEventFilter):
    """拦截 Windows 的 WM_HOTKEY 消息并回调。"""

    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def nativeEventFilter(self, event_type, message):
        # 仅处理 Windows 原生消息（PySide6 的 event_type 是 QByteArray）
        try:
            is_msg = bytes(event_type) == b"windows_generic_MSG"
        except Exception:
            is_msg = event_type == b"windows_generic_MSG"
        if is_msg:
            # PySide6 传入的是 shiboken 指针对象，int() 取地址
            msg = ctypes.wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam in HOTKEYS:
                self.callback(msg.wParam)
                return True, 0  # 已消费
        return False, 0
