"""Win32 API 封装（基于 ctypes，不依赖 pywin32）。

集中提供本项目用到的窗口枚举、进程名查询、窗口样式读写、
鼠标穿透与置顶等底层操作，供 capture / overlay 使用。
"""
import ctypes
import ctypes.wintypes as wt

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# ---- 窗口样式常量 ----
GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000      # 分层窗口（支持逐像素透明）
WS_EX_TRANSPARENT = 0x00000020  # 鼠标穿透
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000   # 点击不抢焦点
WS_VISIBLE = 0x10000000

# ---- ShowWindow 命令 ----
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

# ---- SetWindowPos 常量 ----
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

# 枚举窗口回调函数类型
_ENUM_PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

# 显式声明参数类型，避免 64 位下指针截断
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]


# ---- 窗口信息读取 ----
def window_text(hwnd) -> str:
    """读取窗口标题文本。"""
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def window_class(hwnd) -> str:
    """读取窗口类名（用于区分播放器主窗/桌面歌词窗）。"""
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd) -> int:
    """读取窗口所属进程 PID。"""
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def process_name(pid) -> str:
    """按 PID 取进程可执行文件名（小写，如 qqmusic.exe）。"""
    h = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1].lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


# ---- 窗口枚举 ----
def enum_windows():
    """枚举所有顶层窗口，返回 HWND 列表。"""
    result = []

    def cb(hwnd, _):
        result.append(hwnd)
        return True

    user32.EnumWindows(_ENUM_PROC(cb), 0)
    return result


def enum_child_windows(hwnd):
    """枚举指定窗口的子窗口。"""
    result = []

    def cb(h, _):
        result.append(h)
        return True

    user32.EnumChildWindows(hwnd, _ENUM_PROC(cb), 0)
    return result


# ---- 窗口状态查询 ----
def is_visible(hwnd) -> bool:
    """窗口是否可见。"""
    return bool(user32.IsWindowVisible(hwnd))


def ex_style(hwnd) -> int:
    """读取扩展样式位（用于判断分层窗口等）。"""
    return user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF


def style(hwnd) -> int:
    """读取普通样式位。"""
    return user32.GetWindowLongW(hwnd, GWL_STYLE) & 0xFFFFFFFF


def window_rect(hwnd):
    """读取窗口屏幕坐标，返回 (left, top, right, bottom)。"""
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


# ---- 窗口行为设置 ----
def make_click_through(hwnd, enabled: bool):
    """开启/关闭鼠标穿透。

    开启时同时加分层+不抢焦点，保证悬浮歌词不阻挡游戏操作。
    """
    ex = ex_style(hwnd)
    if enabled:
        ex |= WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE
    else:
        ex &= ~WS_EX_TRANSPARENT
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ctypes.c_long(ex))


def keep_topmost(hwnd):
    """把窗口重新置顶（不影响位置与焦点）。"""
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


def show_window(hwnd, cmd):
    """调用 ShowWindow（cmd 取 SW_HIDE / SW_SHOWNOACTIVATE 等）。"""
    user32.ShowWindow(hwnd, cmd)
