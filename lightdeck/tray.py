"""LightDeck in the background: the icon next to the Windows clock, and "only one LightDeck at a time".

TrayIcon runs its own small thread with a hidden window (plain Windows calls, nothing extra to install).
Background connects it to a LightDeck window: closing the window hides it and the lights keep running."""
import ctypes
import ctypes.wintypes as wt
import queue
import sys
import threading
import time

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_sh = ctypes.WinDLL("shell32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)

CLASS = "LightDeckTrayWindow"
RESTART = "--restart"              # passed when LightDeck restarts itself (e.g. to change its window style)
WM_DESTROY, WM_CLOSE, WM_COMMAND, WM_USER = 0x02, 0x10, 0x111, 0x400
WM_TRAY, WM_SHOW, WM_UPDATE, WM_GONE = WM_USER + 1, WM_USER + 2, WM_USER + 3, WM_USER + 4
WM_LBUTTONUP, WM_RBUTTONUP, NIN_BALLOONUSERCLICK = 0x202, 0x205, WM_USER + 5
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 1, 2, 4, 0x10
OPEN, RESYNC, QUIT = 1, 2, 3

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HANDLE),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HANDLE), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wt.HANDLE)]


_u32.DefWindowProcW.restype = LRESULT
_u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_u32.CreateWindowExW.restype = wt.HWND
_u32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD] + [ctypes.c_int] * 4 + \
                                [wt.HWND, wt.HANDLE, wt.HINSTANCE, ctypes.c_void_p]
_u32.FindWindowW.restype = wt.HWND
_u32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
_u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_u32.DestroyWindow.argtypes = [wt.HWND]
_u32.SetForegroundWindow.argtypes = [wt.HWND]
_u32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
_u32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
_u32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
_u32.LoadImageW.restype = wt.HANDLE
_u32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
_u32.LoadIconW.restype = wt.HANDLE
_u32.LoadIconW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
_u32.CreatePopupMenu.restype = wt.HANDLE
_u32.AppendMenuW.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
_u32.SetMenuDefaultItem.argtypes = [wt.HANDLE, wt.UINT, wt.UINT]
_u32.TrackPopupMenu.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p]
_u32.DestroyMenu.argtypes = [wt.HANDLE]
_u32.AllowSetForegroundWindow.argtypes = [wt.DWORD]
_u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_sh.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATA)]
_k32.GetModuleHandleW.restype = wt.HMODULE
_k32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
_k32.CreateMutexW.restype = wt.HANDLE
_k32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
_k32.CloseHandle.argtypes = [wt.HANDLE]

_mutex = None


def claim():
    """True if this is the only LightDeck. Otherwise the running one shows its window, and this returns False."""
    global _mutex
    tries = 80 if RESTART in sys.argv[1:] else 1     # restarting: wait until the old one has gone (8 s at most)
    for i in range(tries):
        h = _k32.CreateMutexW(None, False, "Local\\LightDeck one at a time")
        if h and ctypes.get_last_error() != 183:     # 183 = it exists already
            _mutex = h
            return True
        if h:
            _k32.CloseHandle(h)
        elif not h:
            return True                              # can't tell: better to start than not
        if i < tries - 1:
            time.sleep(0.1)
    for _ in range(30):                              # it may have only just started
        hwnd = _u32.FindWindowW(CLASS, None)
        if hwnd:
            pid = wt.DWORD()
            _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            _u32.AllowSetForegroundWindow(pid)
            _u32.PostMessageW(hwnd, WM_SHOW, 0, 0)
            break
        time.sleep(0.1)
    return False


def release():
    """Let another LightDeck start (called right before this one restarts itself)."""
    global _mutex
    if _mutex:
        _k32.CloseHandle(_mutex)
        _mutex = None


class TrayIcon:
    def __init__(self, icon_path, events):
        self.icon_path = str(icon_path or "")
        self.events = events            # queue that receives "open", "resync", "quit"
        self.hwnd = None
        self.ok = False                 # the icon is really there
        self._tip = "LightDeck"
        self._info = None               # (title, text) of a notice to show
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="tray icon")
        self._thread.start()
        self._ready.wait(3)

    def tip(self, text):
        if text != self._tip:
            self._tip = text
            self._post(WM_UPDATE)

    def notice(self, title, text):
        self._info = (title, text)
        self._post(WM_UPDATE)

    def close(self):
        self._post(WM_GONE)
        self._thread.join(timeout=2)

    def _post(self, msg):
        if self.hwnd:
            _u32.PostMessageW(self.hwnd, msg, 0, 0)

    # ---------- everything below runs on the icon's own thread ----------
    def _run(self):
        try:
            self._proc = WNDPROC(self._on_message)        # keep a reference: Windows calls it
            hinst = _k32.GetModuleHandleW(None)
            cls = WNDCLASS(lpfnWndProc=self._proc, hInstance=hinst, lpszClassName=CLASS)
            _u32.RegisterClassW(ctypes.byref(cls))
            self._explorer_started = _u32.RegisterWindowMessageW("TaskbarCreated")
            self.hwnd = _u32.CreateWindowExW(0, CLASS, "LightDeck", 0, 0, 0, 0, 0, None, None, hinst, None)
            if not self.hwnd:
                return
            self._icon = (_u32.LoadImageW(None, self.icon_path, 1, 0, 0, 0x10 | 0x40) if self.icon_path else None) \
                or _u32.LoadIconW(None, 32512)
            for _ in range(5):                            # at sign-in the taskbar may not be there yet
                self.ok = bool(self._send(NIM_ADD))
                if self.ok:
                    break
                time.sleep(0.4)
        finally:
            self._ready.set()
        msg = wt.MSG()
        while _u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            _u32.TranslateMessage(ctypes.byref(msg))
            _u32.DispatchMessageW(ctypes.byref(msg))

    def _send(self, what):
        d = NOTIFYICONDATA(cbSize=ctypes.sizeof(NOTIFYICONDATA), hWnd=self.hwnd, uID=1,
                           uFlags=NIF_MESSAGE | NIF_ICON | NIF_TIP, uCallbackMessage=WM_TRAY, hIcon=self._icon,
                           szTip=self._tip[:127])
        if what != NIM_DELETE and self._info:
            (title, text), self._info = self._info, None
            d.uFlags |= NIF_INFO
            d.szInfoTitle, d.szInfo, d.dwInfoFlags = title[:63], text[:255], 4 | 0x20     # our icon, large
            d.hBalloonIcon = self._icon
        return _sh.Shell_NotifyIconW(what, ctypes.byref(d))

    def _on_message(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_TRAY:
                what = lp & 0xFFFF
                if what in (WM_LBUTTONUP, NIN_BALLOONUSERCLICK):
                    self.events.put("open")
                elif what == WM_RBUTTONUP:
                    self._menu()
                return 0
            if msg == WM_SHOW:
                self.events.put("open")
                return 0
            if msg == WM_UPDATE:
                if not self._send(NIM_MODIFY):
                    self.ok = bool(self._send(NIM_ADD))
                return 0
            if msg == getattr(self, "_explorer_started", -1):
                self.ok = bool(self._send(NIM_ADD))       # the taskbar restarted: put the icon back
                return 0
            if msg == WM_CLOSE:                           # asked to close from outside (installer, taskkill): really quit
                self.events.put("quit")
                return 0
            if msg == WM_GONE:
                self._send(NIM_DELETE)
                self.ok = False
                _u32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self.hwnd = None
                _u32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return _u32.DefWindowProcW(hwnd, msg, wp, lp)

    def _menu(self):
        menu = _u32.CreatePopupMenu()
        _u32.AppendMenuW(menu, 2, 0, self._tip)           # grey first line: how the lights are doing
        _u32.AppendMenuW(menu, 0x800, 0, None)
        _u32.AppendMenuW(menu, 0, OPEN, "Open LightDeck")
        _u32.AppendMenuW(menu, 0, RESYNC, "Re-sync lights")
        _u32.AppendMenuW(menu, 0x800, 0, None)
        _u32.AppendMenuW(menu, 0, QUIT, "Quit LightDeck")
        _u32.SetMenuDefaultItem(menu, OPEN, 0)
        pos = wt.POINT()
        _u32.GetCursorPos(ctypes.byref(pos))
        _u32.SetForegroundWindow(self.hwnd)               # so a click elsewhere closes the menu
        picked = _u32.TrackPopupMenu(menu, 0x100 | 0x2, pos.x, pos.y, 0, self.hwnd, None)
        _u32.DestroyMenu(menu)
        word = {OPEN: "open", RESYNC: "resync", QUIT: "quit"}.get(picked)
        if word:
            self.events.put(word)


class Background:
    """Closing the window keeps LightDeck running. `ui` needs `quit()` (really close) and may have `on_shown()`."""

    def __init__(self, ui, icon_path):
        self.ui, self.root, self.engine = ui, ui.root, ui.engine
        self.events = queue.Queue()
        self.icon = TrayIcon(icon_path, self.events)
        self.hidden = False
        self.closed = False
        self._poll()

    def on_close(self):
        """The window's X button."""
        if self.engine.cfg.get("background", True) and self.icon.ok:
            self.hide(tell=True)
        else:
            self.ui.quit()

    def hide(self, tell=False):
        if not self.icon.ok:                     # no icon to come back with: stay in the taskbar
            self.root.iconify()
            return
        self.hidden = True
        self.root.withdraw()
        if tell and not self.engine.cfg.get("background_told"):
            self.engine.cfg["background_told"] = True
            self.icon.notice("LightDeck is still running",
                             "Your lights keep going. Click this icon to open LightDeck again; "
                             "right-click it to quit.")
        try:
            self.engine.save_config()
        except OSError:
            pass

    def show(self):
        self.hidden = False
        r = self.root
        r.deiconify()
        r.lift()
        r.attributes("-topmost", True)           # Windows may open it behind other windows otherwise
        r.after(300, lambda: r.attributes("-topmost", False))
        r.focus_force()
        getattr(self.ui, "on_shown", lambda: None)()

    def close(self):
        self.closed = True
        self.icon.close()

    def _poll(self):
        if self.closed:
            return
        try:
            while True:
                word = self.events.get_nowait()
                if word == "open":
                    self.show()
                elif word == "resync":
                    self.engine.resync()
                elif word == "quit":
                    self.ui.quit()
                    return
        except queue.Empty:
            pass
        self.icon.tip("LightDeck: " + self.engine.sync_status()[1])
        self.root.after(250, self._poll)
