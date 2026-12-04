"""Replace only the verified dictation range of the currently focused UIA edit."""
import ctypes as c
from ctypes import wintypes as w
from difflib import SequenceMatcher
import time

from comtypes import COMError
from comtypes.client import CreateObject, GetModule

import desktop_input as d


class DraftChanged(ValueError):
    """The same field changed before any selection or write was attempted."""


class LiveDraft:
    def __init__(self, editor):
        self.editor = editor
        self.shown = ""
        self.anchor = ""
        self.edit = None
        self.since = 0

    def remaining(self, text):
        if text.startswith(self.anchor):
            return text[len(self.anchor):]
        # The offline pass can insert punctuation or revise words before the
        # keyboard edit. Align the boundary without writing the frozen prefix.
        match = SequenceMatcher(None, self.anchor, text, autojunk=False)
        for a, b, size in reversed(match.get_matching_blocks()):
            if size:
                return text[b + len(self.anchor) - a:]
        return text[len(self.anchor):]

    def update(self, text, final=False):
        editor = self.editor
        if any(d.key_state(k) & 0x8000 for k in (8, 46, 16, 17, 18, 91, 92)):
            return False
        try:
            editor.update(self.remaining(text))
        except DraftChanged:
            before, selected, after = editor.snapshot()[:3]
            old = editor.original if editor.previous is None else editor.previous
            if selected or before + after == editor.prefix + old + editor.suffix:
                return False
            # Wait for consecutive keystrokes to settle, then relinquish the
            # whole old draft. Only new speech belongs to the new caret.
            if self.edit != (before, after):
                self.edit = (before, after)
                self.since = time.monotonic()
            if not final and time.monotonic() - self.since < .3:
                return False
            editor.prefix, editor.original, editor.suffix = before, "", after
            editor.previous = editor.pending = None
            self.anchor = self.shown
            editor.update(self.remaining(text))
        self.shown = text
        self.edit = None
        return True


def confirmed(editor, snapshot, value):
    if snapshot == (editor.prefix + value, "", editor.suffix):
        return True
    # Slate and Chromium drop their zero-width spacer and/or <br> on
    # first input. Only accept this transition for an otherwise empty field.
    empty = editor.prefix + editor.suffix
    if (editor.previous is None and not editor.original and empty
            and empty.strip("\ufeff\u200b") in ("", "\n", "\r", "\r\n")
            and snapshot == (value, "", "")):
        editor.prefix = editor.suffix = ""
        return True
    return False


def resume(editor, text):
    """Retry only if our draft is still intact at the original caret."""
    try:
        snapshot = editor.snapshot()[:3]
    except (ValueError, COMError, OSError, AttributeError):
        return False
    for draft in (editor.pending, editor.previous):
        if draft and confirmed(editor, snapshot, draft):
            editor.previous = draft
            editor.pending = None
            editor.update(text)
            return True
    return False


class NativeEdit:
    """Use bounded Win32 messages for standard Edit fields, including long selection offsets."""
    def __init__(self, target):
        self.target = target
        self.prefix, self.original, self.suffix = self.snapshot()
        self.previous = None
        self.pending = None

    def send(self, msg, wp=0, lp=0):
        result = c.c_size_t()
        if not d.bounded_message(self.target.control,msg,wp,lp,2,350,c.byref(result)):
            raise ValueError("文字欄位沒有回應")
        return result.value

    def snapshot(self):
        current = d.Target.current()
        if (current.window,current.control,current.process) != (self.target.window,self.target.control,self.target.process):
            raise ValueError("輸入焦點已變動")
        length = self.send(0x0E)
        if length > 8192:
            raise ValueError("文字欄位過長")
        data = (c.c_uint16 * (length+1))()
        count = self.send(0x0D,length+1,c.addressof(data))
        start,end = w.DWORD(),w.DWORD()
        self.send(0xB0,c.addressof(start),c.addressof(end))
        if not 0 <= start.value <= end.value <= count:
            raise ValueError("選取範圍不一致")
        buf = bytes(data)[:count*2]
        a,b = start.value*2,end.value*2
        return tuple(chunk.decode("utf-16-le") for chunk in (buf[:a],buf[a:b],buf[b:]))

    def update(self,text):
        if self.previous == text or (self.previous is None and not text):
            return
        expected = ((self.prefix,self.original,self.suffix) if self.previous is None
                    else (self.prefix+self.previous,"",self.suffix))
        if self.snapshot()!=expected:
            raise DraftChanged("游標或文字已由你修改")
        if self.previous:
            a=len(self.prefix.encode("utf-16-le"))//2
            self.send(0xB1,a,a+len(self.previous.encode("utf-16-le"))//2)
            if self.snapshot()!=(self.prefix,self.previous,self.suffix):
                raise ValueError("選取範圍已改變")
        value=text or self.original
        buffer=c.create_unicode_buffer(value)
        self.pending=value
        self.send(0xc2,1,c.addressof(buffer))
        if self.snapshot()!=(self.prefix+value,"",self.suffix):
            raise ValueError("未確認更新")
        self.previous=value
        self.pending=None


class InlineInput:
    def __init__(self, target, paste, ui, api, element, pattern):
        self.target, self.paste = target, paste
        self.ui, self.api, self.element, self.pattern = ui, api, element, pattern
        self.prefix, self.original, self.suffix, _ = self.snapshot()
        self.previous = None
        self.pending = None

    @classmethod
    def open(cls, target, paste):
        if not target or not target.external or not target.control:
            return None
        try:
            name=c.create_unicode_buffer(128)
            d.class_name(target.control,name,len(name))
            if name.value.lower()=="edit":
                style=d.u.GetWindowLongW(target.control,-16)
                if style & (0x20 | 0x800):  # ES_PASSWORD, ES_READONLY
                    return None
                return NativeEdit(target)
            api = GetModule("UIAutomationCore.dll")
            ui = CreateObject(api.CUIAutomation, interface=api.IUIAutomation)
            el = ui.GetFocusedElement()
            # Chromium can expose its window briefly while it creates the edit provider.
            for _ in range(4):
                if el.CurrentControlType == api.UIA_EditControlTypeId or d.foreground() != target.window:
                    break
                time.sleep(.05)
                el = ui.GetFocusedElement()
            if (not el.CurrentHasKeyboardFocus or el.CurrentIsPassword or not el.CurrentIsEnabled
                    or el.CurrentControlType != api.UIA_EditControlTypeId
                    or d.foreground() != target.window or el.CurrentProcessId != target.process):
                return None
            pattern = el.GetCurrentPattern(api.UIA_TextPatternId).QueryInterface(api.IUIAutomationTextPattern)
            value = el.GetCurrentPattern(api.UIA_ValuePatternId)
            if value and value.QueryInterface(api.IUIAutomationValuePattern).CurrentIsReadOnly:
                return None
            return cls(target, paste, ui, api, el, pattern)
        except (COMError, ValueError, OSError, AttributeError):
            return None

    def snapshot(self):
        current = d.Target.current()
        if ((current.window, current.control, current.process) !=
                (self.target.window, self.target.control, self.target.process)
                or not self.ui.CompareElements(self.element, self.ui.GetFocusedElement())):
            raise ValueError("輸入焦點已變動")
        ranges = self.pattern.GetSelection()
        if ranges.Length != 1:
            raise ValueError("無法確認選取範圍")
        selection = ranges.GetElement(0)
        before = self.pattern.DocumentRange
        after = before.Clone()
        before.MoveEndpointByRange(1, selection, 0)
        after.MoveEndpointByRange(0, selection, 1)
        parts = [part.GetText(8193) or "" for part in (before, selection, after)]
        if any(len(x) >= 8193 for x in parts):
            raise ValueError("文字範圍過長")
        return (*parts, selection)

    def update(self, text):
        if self.previous == text or (self.previous is None and not text):
            return
        prefix, selected, suffix, span = self.snapshot()
        if self.previous is None:
            expected = (self.prefix, self.original, self.suffix)
        else:
            expected = (self.prefix + self.previous, "", self.suffix)
        if (prefix, selected, suffix) != expected:
            raise DraftChanged("游標或文字已由你修改")
        append = bool(self.previous and text.startswith(self.previous))
        if self.previous and not append:
            span.MoveEndpointByUnit(0, self.api.TextUnit_Character, -len(self.previous))
            if span.GetText(-1) != self.previous:
                raise ValueError("無法確認先前的預覽範圍")
            span.Select()
            limit = time.monotonic() + 0.35
            while self.snapshot()[:3] == expected and time.monotonic() < limit:
                time.sleep(.01)
        before, marked, after, _ = self.snapshot()
        if self.previous and not append:
            expected = (self.prefix, self.previous, self.suffix)
        if (before, marked, after) != expected:
            raise ValueError("選取範圍已改變")
        destination = d.Target.current()
        # An empty final restores any text the user had selected before dictating.
        value = text or self.original
        if value:
            destination.insert(value[len(self.previous):] if append else value, self.paste)
        elif marked:
            if any(d.key_state(vk) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5b, 0x5c)):
                raise ValueError("有修飾鍵按住")
            pair = (d.Input * 2)()
            for i, flags in enumerate((0, 2)):
                pair[i].type = 1
                pair[i].payload.keyboard = d.Keyboard(0x08, 0, flags, 0, 0)
            if d.send_input(2, pair, c.sizeof(d.Input)) != 2:
                raise ValueError("目標欄位沒有完成更新")
        self.pending = value
        limit = time.monotonic() + 0.8
        while True:
            try:
                snapshot = self.snapshot()[:3]
            except (ValueError, COMError):
                # An editor can rebuild the selection asynchronously. Only read
                # while waiting, never resend an unconfirmed write.
                snapshot = None
            if confirmed(self, snapshot, value):
                self.previous = value
                self.pending = None
                self.paste.restore(force=True)
                return
            if time.monotonic() >= limit:
                raise ValueError("目標編輯器未確認更新")
            time.sleep(.012)
