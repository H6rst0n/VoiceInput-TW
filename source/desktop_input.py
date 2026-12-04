"""System hotkey, non-activating caption and Unicode input for Windows."""
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import os
import json
from pathlib import Path
import threading
import time


u = c.WinDLL("user32", use_last_error=True)
g = c.WinDLL("gdi32", use_last_error=True)
k = c.WinDLL("kernel32", use_last_error=True)


def api(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


class GuiInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD)] + [
        (name, w.HWND) for name in ("active", "focus", "capture", "menu", "move", "caret")
    ] + [("rect", w.RECT)]


class MonitorInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("monitor", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]


class Keyboard(c.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


class Mouse(c.Structure):
    _fields_ = [("x", w.LONG), ("y", w.LONG), ("data", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


class Payload(c.Union):
    _fields_ = [("keyboard", Keyboard), ("mouse", Mouse)]


class Input(c.Structure):
    _fields_ = [("type", w.DWORD), ("payload", Payload)]


foreground = api(u, "GetForegroundWindow", w.HWND)
thread_of = api(u, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
gui_info = api(u, "GetGUIThreadInfo", w.BOOL, w.DWORD, c.POINTER(GuiInfo))
register = api(u, "RegisterHotKey", w.BOOL, w.HWND, c.c_int, w.UINT, w.UINT)
unregister = api(u, "UnregisterHotKey", w.BOOL, w.HWND, c.c_int)
get_message = api(u, "GetMessageW", c.c_int, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
post_thread = api(u, "PostThreadMessageW", w.BOOL, w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
thread_id = api(k, "GetCurrentThreadId", w.DWORD)
send_input = api(u, "SendInput", w.UINT, w.UINT, c.POINTER(Input), c.c_int)
key_state = api(u, "GetAsyncKeyState", c.c_short, c.c_int)
create_window = api(u, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                    c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
set_pos = api(u, "SetWindowPos", w.BOOL, w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT)
set_text = api(u, "SetWindowTextW", w.BOOL, w.HWND, w.LPCWSTR)
show = api(u, "ShowWindow", w.BOOL, w.HWND, c.c_int)
destroy = api(u, "DestroyWindow", w.BOOL, w.HWND)
monitor_of = api(u, "MonitorFromWindow", w.HANDLE, w.HWND, w.DWORD)
monitor_info = api(u, "GetMonitorInfoW", w.BOOL, w.HANDLE, c.POINTER(MonitorInfo))
message = api(u, "SendMessageW", c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
bounded_message = api(u, "SendMessageTimeoutW", c.c_ssize_t, w.HWND, w.UINT, w.WPARAM,
                      w.LPARAM, w.UINT, w.UINT, c.POINTER(c.c_size_t))
class_name = api(u, "GetClassNameW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
alpha = api(u, "SetLayeredWindowAttributes", w.BOOL, w.HWND, w.DWORD, w.BYTE, w.DWORD)
stock = api(g, "GetStockObject", w.HANDLE, c.c_int)
open_clip = api(u, "OpenClipboard", w.BOOL, w.HWND)
close_clip = api(u, "CloseClipboard", w.BOOL)
empty_clip = api(u, "EmptyClipboard", w.BOOL)
clip_sequence = api(u, "GetClipboardSequenceNumber", w.DWORD)
clip_owner = api(u, "GetClipboardOwner", w.HWND)
enum_clip = api(u, "EnumClipboardFormats", w.UINT, w.UINT)
get_clip = api(u, "GetClipboardData", w.HANDLE, w.UINT)
set_clip = api(u, "SetClipboardData", w.HANDLE, w.UINT, w.HANDLE)
duplicate = api(c.WinDLL("ole32", use_last_error=True), "OleDuplicateData", w.HANDLE, w.HANDLE, w.WORD, w.UINT)
alloc = api(k, "GlobalAlloc", w.HANDLE, w.UINT, c.c_size_t)
lock = api(k, "GlobalLock", w.LPVOID, w.HANDLE)
unlock = api(k, "GlobalUnlock", w.BOOL, w.HANDLE)
free = api(k, "GlobalFree", w.HANDLE, w.HANDLE)
delete_object = api(g, "DeleteObject", w.BOOL, w.HANDLE)


class ClipboardUnavailable(ValueError):
    """Raised only before any paste keystrokes have been sent."""


class Paste:
    """Use a real paste in web/IME editors, restoring the clipboard after consumption."""
    def __init__(self, owner):
        self.owner = owner
        self.backup = []
        self.sequence = None
        self.deadline = 0
        self.restoring = False
        self.sent_text = None

    def discard(self):
        for fmt, handle in self.backup:
            if handle:
                (delete_object if fmt in (2, 9, 0x82) else free)(handle)
        self.backup.clear()
        self.sequence = None
        self.restoring = False
        self.sent_text = None

    def still_ours(self):
        if clip_sequence() == self.sequence:
            return True
        # Windows may synthesize CF_TEXT/CF_LOCALE on close or on the editor's read.
        if clip_owner() != self.owner or self.sent_text is None:
            return False
        handle = get_clip(13)
        ptr = lock(handle) if handle else None
        if not ptr:
            return False
        try:
            return c.wstring_at(ptr) == self.sent_text
        finally:
            unlock(handle)

    def restore(self, force=False):
        if self.sequence is None:
            return True
        if not force and time.monotonic() < self.deadline:
            return False
        if not open_clip(self.owner):
            return False
        try:
            if self.still_ours():
                if not self.restoring and not empty_clip():
                    return False
                self.restoring = True
                for idx, (fmt, handle) in enumerate(self.backup):
                    if handle and set_clip(fmt, handle):
                        self.backup[idx] = (fmt, None)
                if any(handle for _, handle in self.backup):
                    self.sequence = clip_sequence()
                    return False
            self.discard()
            return True
        finally:
            close_clip()

    def insert(self, target, text):
        if not self.restore(force=True) or not open_clip(self.owner):
            raise ClipboardUnavailable("剪貼簿忙碌")
        owned = None
        try:
            fmt = 0
            while True:
                fmt = enum_clip(fmt)
                if not fmt:
                    break
                # These handles have special ownership rules and cannot be safely cloned here.
                if fmt in (3, 14, 0x80, 0x83, 0x8E) or 0x200 <= fmt < 0x400:
                    raise ClipboardUnavailable("剪貼簿有特殊格式")
                data = get_clip(fmt)
                clone = duplicate(data, fmt, 0) if data else None
                if not clone:
                    raise ClipboardUnavailable("無法備份現有剪貼簿")
                self.backup.append((fmt, clone))
            payload = (text + "\0").encode("utf-16-le")
            owned = alloc(2, len(payload))
            dest = lock(owned) if owned else None
            if not dest:
                raise ValueError("無法準備貼上；文字保留在小窗")
            c.memmove(dest, payload, len(payload))
            unlock(owned)
            if target != Target.current() or not empty_clip():
                raise ValueError("焦點已變動或剪貼簿忙碌；文字保留在小窗")
            self.sequence = clip_sequence()
            if not set_clip(13, owned):
                raise ValueError("無法放入剪貼簿；文字保留在小窗")
            owned = None  # transferred to Windows
            self.sent_text = text
            self.sequence = clip_sequence()
            self.deadline = time.monotonic() + 1.2
        finally:
            if owned:
                free(owned)
            close_clip()
            if self.sequence is None:
                self.discard()
        if target != Target.current():
            self.restore(force=True)
            raise ValueError("輸入焦點已變動；文字保留在小窗")
        keys = (Input * 4)()
        for event, (vk, flags) in zip(keys, ((0x11,0),(0x56,0),(0x56,2),(0x11,2))):
            event.type = 1
            event.payload.keyboard = Keyboard(vk, 0, flags, 0, 0)
        if send_input(4, keys, c.sizeof(Input)) != 4:
            raise ValueError("目標未收到貼上指令；文字保留在小窗")


@dataclass(frozen=True)
class Target:
    window: int
    control: int
    process: int
    caret: tuple

    @classmethod
    def current(cls):
        window = foreground()
        pid = w.DWORD()
        thread = thread_of(window, c.byref(pid)) if window else 0
        info = GuiInfo(size=c.sizeof(GuiInfo))
        if not thread or not gui_info(thread, c.byref(info)):
            return cls(window or 0, 0, pid.value, ())
        rect = info.rect
        caret = (info.caret, rect.left, rect.top) if info.caret else ()
        return cls(window, info.focus or 0, pid.value, caret)

    @property
    def external(self):
        return self.process != os.getpid()

    def insert(self, text, paste):
        if not self.control or not self.external or self != Target.current():
            raise ValueError("輸入焦點已變動；文字保留在小窗")
        if any(key_state(vk) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C)):
            raise ValueError("有修飾鍵按住；文字保留在小窗")
        name = c.create_unicode_buffer(128)
        class_name(self.control, name, len(name))
        result = c.c_size_t()
        if name.value.lower() == "edit" or name.value.lower().startswith("richedit"):
            # EM_REPLACESEL also replaces selected text and is a single undo action.
            buffer = c.create_unicode_buffer(text)
            if not bounded_message(self.control, 0xC2, 1, c.addressof(buffer), 2, 1000, c.byref(result)):
                raise ValueError("輸入欄位未回應；全文保留在小窗")
            return
        try:
            paste.insert(self, text)
        except ClipboardUnavailable:
            if any(ord(char) < 32 for char in text):
                raise
            units = memoryview(text.encode("utf-16-le")).cast("H")
            keys = (Input * (2 * len(units)))()
            for i, unit in enumerate(units):
                for j, flags in enumerate((4, 6)):  # KEYEVENTF_UNICODE, down and up
                    event = keys[2*i+j]
                    event.type = 1
                    event.payload.keyboard = Keyboard(0, unit, flags, 0, 0)
            if self != Target.current() or send_input(len(keys), keys, c.sizeof(Input)) != len(keys):
                raise ValueError("無法確認輸入，請檢查欄位")


class Hotkey:
    def __init__(self, events):
        self.events = events
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.listen, daemon=True)
        self.thread.start()
        self.ready.wait()

    def listen(self):
        self.id = thread_id()
        self.active = bool(register(None, 1, 0x4000, 0x77))  # MOD_NOREPEAT, F8
        self.recover = self.active and bool(register(None, 2, 0x4000, 0x78))  # F9
        self.ready.set()
        if self.active:
            msg = w.MSG()
            try:
                while get_message(c.byref(msg), None, 0, 0) > 0:
                    if msg.message == 0x0312:
                        kind = "shortcut" if msg.wParam == 1 else "recover"
                        self.events.put((kind, Target.current()))
            finally:
                unregister(None, 1)
                if self.recover:
                    unregister(None, 2)

    def close(self):
        if self.active:
            post_thread(self.id, 0x0012, 0, 0)
            self.thread.join(timeout=1)


class PaintInfo(c.Structure):
    _fields_ = [("dc", w.HDC), ("erase", w.BOOL), ("rect", w.RECT), ("restore", w.BOOL),
                ("update", w.BOOL), ("reserved", w.BYTE * 32)]


class Caption:
    def __init__(self, position_file=None):
        self.path = Path(position_file) if position_file else None
        self.position = None
        try:
            point = json.loads(self.path.read_text("utf-8")) if self.path else None
            if isinstance(point, list) and len(point) == 2 and all(type(n) is int and abs(n)<100000 for n in point):
                self.position = tuple(point)
        except (OSError, ValueError):
            pass
        self.drag = None
        self.text = ""
        self.phase = ""
        self.compact = False
        self.hwnd = create_window(0x08000080, "STATIC", "", 0x80000100, 0, 0, 0, 0,
                                  None, None, None, None)
        if not self.hwnd:
            raise c.WinError(c.get_last_error())
        self.rect = api(u, "GetWindowRect", w.BOOL, w.HWND, c.POINTER(w.RECT))
        self.cursor = api(u, "GetCursorPos", w.BOOL, c.POINTER(w.POINT))
        self.capture = api(u, "SetCapture", w.HWND, w.HWND)
        self.invalidate = api(u, "InvalidateRect", w.BOOL, w.HWND, c.POINTER(w.RECT), w.BOOL)
        self.draw = api(u, "DrawTextW", c.c_int, w.HDC, w.LPCWSTR, c.c_int, c.POINTER(w.RECT), w.UINT)
        self.paint_start = api(u, "BeginPaint", w.HDC, w.HWND, c.POINTER(PaintInfo))
        self.paint_end = api(u, "EndPaint", w.BOOL, w.HWND, c.POINTER(PaintInfo))
        self.fill = api(u, "FillRect", c.c_int, w.HDC, c.POINTER(w.RECT), w.HBRUSH)
        self.select = api(g, "SelectObject", w.HANDLE, w.HDC, w.HANDLE)
        self.color = api(g, "SetTextColor", w.DWORD, w.HDC, w.DWORD)
        self.bk_mode = api(g, "SetBkMode", c.c_int, w.HDC, c.c_int)
        self.round_rect = api(g, "CreateRoundRectRgn", w.HANDLE, *([c.c_int] * 6))
        self.apply_region = api(u, "SetWindowRgn", c.c_int, w.HWND, w.HANDLE, w.BOOL)
        self.monitor_point = api(u, "MonitorFromPoint", w.HANDLE, w.POINT, w.DWORD)
        font = api(g, "CreateFontW", w.HANDLE, *([c.c_int]*5), *([w.DWORD]*8), w.LPCWSTR)
        self.font = font(-19,0,0,0,500,0,0,0,1,0,0,5,0,"Microsoft JhengHei UI")
        self.small = font(-14,0,0,0,600,0,0,0,1,0,0,5,0,"Microsoft JhengHei UI")
        self.brush = api(g, "CreateSolidBrush", w.HBRUSH, w.DWORD)(0x36291F)
        self.callback = c.WINFUNCTYPE(c.c_ssize_t,w.HWND,w.UINT,w.WPARAM,w.LPARAM)(self.handle)
        self.set_proc = api(u, "SetWindowLongPtrW", c.c_void_p,w.HWND,c.c_int,c.c_void_p)
        self.call_proc = api(u, "CallWindowProcW", c.c_ssize_t,c.c_void_p,w.HWND,w.UINT,w.WPARAM,w.LPARAM)
        self.original = self.set_proc(self.hwnd,-4,c.cast(self.callback,c.c_void_p))
        self.width, self.height = 480, 88

    def handle(self, hwnd, msg, wp, lp):
        if msg == 0x21:  # WM_MOUSEACTIVATE
            return 3
        if msg == 0x14:
            return 1
        if msg == 0x0F:
            info = PaintInfo()
            dc = self.paint_start(hwnd,c.byref(info))
            self.fill(dc,c.byref(info.rect),self.brush)
            self.bk_mode(dc,1)
            previous = self.select(dc,self.small)
            self.color(dc,0x83A1FF if self.phase.startswith("錄音中") else 0xCDD999)
            self.draw(dc,"●",-1,c.byref(w.RECT(13,10,30,32)),0x820)
            self.color(dc,0xFAF7F3)
            self.draw(dc,self.phase or "語音輸入",-1,c.byref(w.RECT(34,10,self.width-30,32)),0x820)
            self.color(dc,0xA99D8B)
            self.draw(dc,"⠿",-1,c.byref(w.RECT(self.width-32,8,self.width-9,30)),0x820)
            if not self.compact:
                self.select(dc,self.font)
                self.color(dc,0xFAF7F3)
                self.draw(dc,self.text,-1,c.byref(w.RECT(16,31,self.width-16,self.height-5)),0x810)
            self.select(dc,previous)
            self.paint_end(hwnd,c.byref(info))
            return 0
        if msg in (0x201,0x200,0x202):
            pos, rect = w.POINT(), w.RECT()
            self.cursor(c.byref(pos))
            self.rect(hwnd,c.byref(rect))
            if msg == 0x201:
                self.drag = (pos.x-rect.left,pos.y-rect.top)
                self.capture(hwnd)
            elif self.drag and msg == 0x200:
                self.position = (pos.x-self.drag[0],pos.y-self.drag[1])
                set_pos(hwnd,-1,*self.position,0,0,0x11)
            elif self.drag and msg == 0x202:
                self.drag = None
                u.ReleaseCapture()
                if self.position and self.path:
                    try:
                        self.path.write_text(json.dumps(self.position),"utf-8")
                    except OSError:
                        pass
            return 0
        return self.call_proc(self.original,hwnd,msg,wp,lp)

    def display(self, target, text=""):
        self.compact = not text
        info = MonitorInfo(size=c.sizeof(MonitorInfo))
        window = target.window if target else foreground()
        monitor = self.monitor_point(w.POINT(*self.position),2) if self.position else monitor_of(window,2)
        if not monitor_info(monitor, c.byref(info)):
            return
        bounds = info.work
        self.width = min(196 if self.compact else 480, bounds.right - bounds.left)
        self.height = 40 if self.compact else 88
        x,y = self.position or ((bounds.left + bounds.right-self.width)//2,bounds.bottom-self.height-22)
        x = max(bounds.left,min(bounds.right-self.width,x))
        y = max(bounds.top,min(bounds.bottom-self.height,y))
        self.text = ("…" + text[-41:]) if len(text)>42 else text
        region = self.round_rect(0,0,self.width+1,self.height+1,22,22)
        if not self.apply_region(self.hwnd,region,False):
            delete_object(region)
        set_pos(self.hwnd,-1,x,y,self.width,self.height,0x0050)
        self.invalidate(self.hwnd,None,False)

    def hide(self):
        show(self.hwnd, 0)

    def close(self):
        self.set_proc(self.hwnd,-4,self.original)
        destroy(self.hwnd)
        for obj in (self.font,self.small,self.brush):
            delete_object(obj)
