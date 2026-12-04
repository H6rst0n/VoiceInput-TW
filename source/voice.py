"""Local Windows streaming dictation and user vocabulary."""
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

import numpy as np
import sherpa_onnx
import sounddevice as sd
from opencc import OpenCC
from desktop_input import Caption, Hotkey, Paste, Target
from comtypes import COMError
from inline_input import InlineInput, LiveDraft, resume
from models import prepare
from languages import NAMES, STREAMING, decode_hints, load_selection, permits_text, preview_text, save_selection


HOME_DIR = (Path(sys.executable).parent if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[1])
MODEL = HOME_DIR / "model"
WORDS = HOME_DIR / "常用詞.txt"
LANGUAGES = HOME_DIR / "辨識語言.json"
SIMPLIFY = OpenCC("t2s")
TRADITIONAL = OpenCC("s2tw")


class Vocabulary:
    def __init__(self, source):
        allowed = {line.split()[0] for line in (MODEL / "tokens.txt").read_text("utf-8").splitlines()}
        self.forms = {}
        expressions = []
        for number, line in enumerate(source.splitlines(), 1):
            if not line.strip():
                continue
            spoken, arrow, display = line.partition("→")
            spoken = " ".join(spoken.split())
            display = display.strip() if arrow else spoken
            key = SIMPLIFY.convert(spoken).upper()
            if not display or not re.fullmatch(r"[A-Z\u3400-\u9fff ]+", key):
                raise ValueError(f"第 {number} 行請填中文或英文字詞。數字與符號可放在箭頭右側。")
            unknown = [c for c in key if ord(c) > 127 and c not in allowed]
            if unknown:
                raise ValueError(f"第 {number} 行的「{unknown[0]}」超出模型字表，請換個念法，把原字放在箭頭右側。")
            if key in self.forms:
                raise ValueError(f"第 {number} 行的「{spoken}」已經有相同念法。")
            self.forms[key] = display
        for key in sorted(self.forms, key=len, reverse=True):
            pattern = re.escape(key)
            if key[0].isascii():
                pattern = r"(?<![A-Za-z0-9])" + pattern
            if key[-1].isascii():
                pattern += r"(?![A-Za-z0-9])"
            expressions.append(pattern)
        self.pattern = re.compile("|".join(expressions), re.I) if expressions else None

    def matches(self, raw):
        return {m.group().upper() for m in self.pattern.finditer(raw)} if self.pattern else set()

    def render(self, raw):
        raw = raw.strip()
        if not self.pattern:
            return TRADITIONAL.convert(raw)
        parts = []
        start = 0
        for match in self.pattern.finditer(raw):
            parts.extend((TRADITIONAL.convert(raw[start:match.start()]), self.forms[match.group().upper()]))
            start = match.end()
        return "".join(parts) + TRADITIONAL.convert(raw[start:])


def save_words(source):
    vocabulary = Vocabulary(source)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=HOME_DIR, delete=False) as out:
        tmp = Path(out.name)
        out.write(source.strip() + "\n")
    try:
        tmp.replace(WORDS)
    finally:
        tmp.unlink(missing_ok=True)
    return vocabulary


def load_engine():
    # The native Windows BPE reader requires an ASCII path; resolve model files relative to model/.
    files = {part: f"{part}-epoch-99-avg-1.int8.onnx" for part in ("encoder", "decoder", "joiner")}
    for name in [*files.values(), "tokens.txt", "bpe.vocab"]:
        if not (MODEL / name).is_file():
            raise FileNotFoundError(f"找不到 model/{name}，請保留完整工具資料夾。")
    os.chdir(MODEL)
    return sherpa_onnx.OnlineRecognizer.from_transducer(
        **files, tokens="tokens.txt", bpe_vocab="bpe.vocab", modeling_unit="cjkchar+bpe",
        decoding_method="modified_beam_search", provider="cpu", num_threads=2,
        enable_endpoint_detection=True, rule2_min_trailing_silence=0.9)


class FinalPass:
    def __init__(self):
        self.engine = None

    def transcribe(self, rate, samples, hint):
        if self.engine is None:
            for filename in ("final/model.int8.onnx", "final/tokens.txt"):
                if not Path(filename).is_file():
                    raise FileNotFoundError(filename)
            self.engine = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model="final/model.int8.onnx", tokens="final/tokens.txt", language=hint,
                use_itn=True, num_threads=2, provider="cpu")
        elif self.engine.config.model_config.sense_voice.language != hint:
            self.engine.config.model_config.sense_voice.language = hint
            self.engine.recognizer.set_config(self.engine.config)
        stream = self.engine.create_stream()
        stream.accept_waveform(rate, samples)
        self.engine.decode_stream(stream)
        result = stream.result
        return result.lang.removeprefix("<|").removesuffix("|>"), result.text.strip()


class Session:
    def __init__(self, engine, vocabulary, emit, final_pass=None, selected=STREAMING, use_refined=True):
        self.engine = engine
        self.vocab = vocabulary
        self.stream = engine.create_stream("/".join(vocabulary.forms) or None)
        self.emit = emit
        self.previous = ""
        self.rate = 16000
        self.final_pass = FinalPass() if final_pass is None else final_pass
        self.selected = selected
        self.use_refined = use_refined
        self.audio = []
        self.elapsed = 0.0
        self.last_voice = 0.0
        self.pending_audio = False
        self.finished = False

    def resolve(self, draft):
        if not self.use_refined and self.selected <= STREAMING and draft:
            return self.vocab.render(draft)
        samples = np.concatenate(self.audio)
        compatible_retry = ""
        for hint in decode_hints(self.selected, draft):
            lang, refined = self.final_pass.transcribe(self.rate, samples, hint)
            if not any(c.isalnum() for c in refined) or not permits_text(refined, self.selected):
                continue
            if lang not in self.selected:
                # A wrong language tag can accompany usable Chinese/English text.
                if hint in STREAMING and not compatible_retry:
                    compatible_retry = preview_text(refined, {hint})
                continue
            if lang in STREAMING:
                if draft and (not self.use_refined or self.vocab.matches(draft) - self.vocab.matches(refined)):
                    return self.vocab.render(draft)
                return self.vocab.render(refined)
            return self.vocab.render(refined) if lang == "yue" else refined
        if draft:
            self.emit("notice", "指定語言複核未取得合適結果，已保留即時辨識")
        elif compatible_retry:
            self.emit("notice", "語言判斷不一致，請確認重聽結果")
            return self.vocab.render(compatible_retry)
        else:
            self.emit("notice", "已用所選語言重聽，仍無可用文字，請重講這一段")
        return self.vocab.render(draft)

    def commit(self, raw):
        if not self.pending_audio:
            return
        self.pending_audio = False
        draft = preview_text(raw, self.selected)
        text = self.vocab.render(draft)
        if self.audio and self.final_pass and (raw or self.last_voice > 0):
            try:
                text = self.resolve(draft)
            except (RuntimeError, OSError, ValueError) as exc:
                self.final_pass = None
                self.emit("notice", f"本次複核無法使用，已保留可用的即時辨識：{exc}")
        self.audio.clear()
        self.elapsed = self.last_voice = 0.0
        self.emit("commit", text)

    def decode(self):
        while self.engine.is_ready(self.stream):
            self.engine.decode_stream(self.stream)
            raw = self.engine.get_result(self.stream)
            # With non-Mandarin/English speech Zipformer can report prolonged silence
            # while the person is still speaking. Give the language check a full phrase.
            can_split = (raw or self.finished or self.elapsed >= 20
                         or self.elapsed - self.last_voice >= 0.6)
            if self.engine.is_endpoint(self.stream) and can_split:
                self.commit(raw)
                self.engine.reset(self.stream)
                self.previous = ""
            elif raw != self.previous:
                self.emit("partial", self.vocab.render(preview_text(raw, self.selected)))
                self.previous = raw

    def accept(self, rate, samples):
        self.rate = rate
        self.pending_audio = True
        if self.final_pass:
            self.audio.append(samples)
            self.elapsed += len(samples) / rate
            if np.sqrt(np.mean(np.square(samples))) >= 0.004:
                self.last_voice = self.elapsed
        self.stream.accept_waveform(rate, samples)
        self.decode()

    def finish(self):
        if self.finished:
            return
        self.finished = True
        self.stream.accept_waveform(self.rate, np.zeros(self.rate, dtype="float32"))
        self.stream.input_finished()
        self.decode()
        self.commit(self.engine.get_result(self.stream))


def record(session, stop, ready):
    info = sd.query_devices(kind="input")
    rate = int(info["default_samplerate"])
    blocks = queue.Queue(maxsize=100)
    lost = threading.Event()

    def audio_callback(data, frames, timing, status):
        if status.input_overflow:
            lost.set()
        try:
            blocks.put_nowait(data[:, 0].copy())
        except queue.Full:
            lost.set()

    with sd.InputStream(channels=1, samplerate=rate, dtype="float32",
                        blocksize=rate // 10, callback=audio_callback) as microphone:
        ready(info["name"])
        while not stop.is_set() and not lost.is_set():
            try:
                block = blocks.get(timeout=0.15)
            except queue.Empty:
                if not microphone.active:
                    raise RuntimeError("麥克風已中斷。請確認 Windows 的預設輸入裝置。")
                continue
            session.accept(rate, block)
    while not blocks.empty():
        session.accept(rate, blocks.get_nowait())
    session.finish()
    if lost.is_set():
        raise RuntimeError("錄音中有片段遺失，請檢查最後一句並重新錄製。")


class Window:
    def __init__(self, root):
        self.root = root
        root.title("語音小窗")
        root.geometry("650x480")
        root.minsize(480, 360)
        frame = ttk.Frame(root, padding=18)
        frame.pack(fill="both", expand=True)
        self.state = tk.StringVar(value="就緒")
        self.live = tk.StringVar()
        self.events = queue.Queue()
        self.target = None
        self.parts = []
        self.notice = ""
        self.caption = Caption(HOME_DIR / "字幕位置.json")
        self.inline = None
        self.last_text = ""
        self.last_tail = ""
        self.last_editor = None
        self.retry_timer = None
        self.interrupted = ""
        self.paste = Paste(self.caption.hwnd)
        self.caption_timer = None
        self.hotkey = Hotkey(self.events)
        self.refine = tk.BooleanVar(value=True)
        self.final_pass = FinalPass()
        try:
            self.selected = load_selection(LANGUAGES)
        except (ValueError, OSError):
            self.selected = STREAMING
            messagebox.showwarning("辨識語言", "無法讀取設定，本次使用華語與英語。", parent=root)
        self.stop = None
        self.engine = None
        self.closing = False
        self.editor_window = None
        self.words = Vocabulary("")
        try:
            self.words = Vocabulary(WORDS.read_text("utf-8-sig") if WORDS.exists() else "")
        except (ValueError, OSError) as error:
            messagebox.showwarning("請檢查常用詞", str(error), parent=root)
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        self.button = ttk.Button(bar, text="開始說話  F8", command=self.toggle)
        self.button.pack(side="left")
        self.dictionary = ttk.Button(bar, text="常用詞", command=self.edit_words)
        self.dictionary.pack(side="left", padx=8)
        self.language_button = ttk.Button(bar, text="辨識語言", command=self.edit_languages)
        self.language_button.pack(side="left", padx=(0, 8))
        self.review = ttk.Checkbutton(bar, text="離線複核", variable=self.refine)
        self.review.pack(side="left")
        self.inline_enabled = tk.BooleanVar(value=True)
        self.inline_option = ttk.Checkbutton(frame, text="在支援的輸入框內即時顯示", variable=self.inline_enabled)
        self.inline_option.pack(anchor="w", pady=(6, 0))
        hint = ("F9 補入最近一次口述 · 可先選取要替換的字"
                if self.hotkey.recover else "F9 無法使用 · 可在小窗選取文字複製")
        ttk.Label(frame, text=hint).pack(anchor="w", pady=(4, 0))
        ttk.Button(bar, text="複製全文", command=self.copy).pack(side="right")
        ttk.Label(frame, textvariable=self.state, wraplength=580).pack(anchor="w", pady=(12, 4))
        ttk.Label(frame, textvariable=self.live, foreground="#085e64",
                  wraplength=580).pack(anchor="w", pady=(0, 8))
        self.text = scrolledtext.ScrolledText(frame, wrap="word", undo=True, font=("Microsoft JhengHei UI", 13))
        self.text.pack(fill="both", expand=True)
        self.text.edit_modified(False)
        if self.hotkey.active:
            self.state.set("就緒 · 在其他程式的輸入框按 F8 開始，再按一次完成輸入")
        else:
            self.state.set("全域 F8 已被占用，可在小窗按 F8 或點「開始說話」")
            root.bind("<F8>", lambda event: self.toggle())
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(50, self.poll)

    def edit_languages(self):
        if self.editor_window:
            self.editor_window.lift()
            return
        win = tk.Toplevel(self.root)
        self.editor_window = win
        win.title("辨識語言")
        win.transient(self.root)
        win.grab_set()
        panel = ttk.Frame(win, padding=14)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="勾選你會說的語言，可複選。").pack(anchor="w")
        choices = {}
        for code, label in NAMES.items():
            choices[code] = tk.BooleanVar(value=code in self.selected)
            ttk.Checkbutton(panel, text=label, variable=choices[code]).pack(anchor="w", pady=2)
        ttk.Label(panel, text="華語、英語可即時預覽。其他語言在停頓後顯示。").pack(pady=8)
        def close():
            self.editor_window = None
            win.destroy()
        def save():
            selected = frozenset(code for code, flag in choices.items() if flag.get())
            try:
                save_selection(LANGUAGES, selected)
            except (ValueError, OSError) as exc:
                messagebox.showerror("無法儲存辨識語言", str(exc), parent=win)
                return
            self.selected = selected
            self.state.set("辨識語言 · " + "、".join(NAMES[key] for key in NAMES if key in selected))
            close()
        win.protocol("WM_DELETE_WINDOW", close)
        ttk.Button(panel, text="儲存", command=save).pack(anchor="e")

    def edit_words(self):
        if self.editor_window:
            self.editor_window.lift()
            return
        win = tk.Toplevel(self.root)
        self.editor_window = win
        win.title("常用詞")
        win.transient(self.root)
        win.grab_set()
        def close():
            self.editor_window = None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", close)
        ttk.Label(win, text="每行一個常用詞。要指定寫法，可填「念法 → 顯示文字」。",
                  padding=12).pack(anchor="w")
        box = scrolledtext.ScrolledText(win, width=45, height=12, font=("Microsoft JhengHei UI", 12))
        box.pack(fill="both", expand=True, padx=12)
        if WORDS.exists():
            box.insert("1.0", WORDS.read_text("utf-8-sig"))
        def save():
            try:
                self.words = save_words(box.get("1.0", "end-1c"))
            except (ValueError, OSError) as error:
                messagebox.showerror("無法儲存常用詞", str(error), parent=win)
                return
            self.state.set(f"已儲存 {len(self.words.forms)} 個常用詞")
            close()
        ttk.Button(win, text="儲存", command=save).pack(anchor="e", padx=12, pady=10)

    def copy(self):
        value = self.text.get("1.0", "end-1c")
        if value:
            self.root.clipboard_clear()
            self.root.clipboard_append(value)
            if self.stop is None:
                self.state.set("已複製全文")

    def toggle(self, target=None):
        if self.editor_window or self.closing:
            return
        if self.stop is not None:
            self.stop.set()
            self.button.configure(state="disabled")
            self.state.set("正在收尾…")
            self.caption.phase = "正在收尾…"
            self.caption.display(self.target)
            return
        if self.caption_timer:
            self.root.after_cancel(self.caption_timer)
            self.caption_timer = None
        self.caption.hide()
        self.target = target if target and target.external else None
        self.inline = InlineInput.open(self.target, self.paste) if self.inline_enabled.get() else None
        self.draft = LiveDraft(self.inline) if self.inline else None
        self.interrupted = ""
        self.parts = []
        self.notice = ""
        self.live.set("")
        self.caption.phase = "準備麥克風…"
        self.caption.display(self.target)
        self.stop = threading.Event()
        self.dictionary.configure(state="disabled")
        self.language_button.configure(state="disabled")
        self.review.configure(state="disabled")
        self.inline_option.configure(state="disabled")
        self.text.configure(state="disabled")
        self.button.configure(text="停止並修改  F8")
        self.state.set("正在準備麥克風與模型…")
        threading.Thread(target=self.worker, args=(self.stop, self.words, self.selected, self.refine.get()),
                         daemon=True).start()

    def worker(self, stop, words, selected, use_refined):
        def emit(kind, value):
            self.events.put((kind, value))
        error = ""
        try:
            if self.engine is None:
                self.engine = load_engine()
            if not stop.is_set():
                session = Session(self.engine, words, emit, self.final_pass, selected, use_refined)
                record(session, stop, lambda name: emit("ready", name))
        except Exception as exc:
            error = str(exc)
        finally:
            emit("done", error)

    def poll(self):
        self.paste.restore()
        batch = []
        while not self.events.empty():
            event = self.events.get_nowait()
            if batch and batch[-1][0] == "partial" and event[0] in ("partial", "commit"):
                batch.pop()
            batch.append(event)
        for kind, value in batch:
            if kind == "shortcut":
                self.toggle(value)
            elif kind == "recover":
                self.recover(value)
            elif kind == "notice":
                self.notice = value
            elif kind == "ready" and not self.stop.is_set():
                self.state.set("錄音中 · " + value)
                self.caption.phase = "錄音中 · F8 停止"
                self.caption.display(self.target)
            elif kind == "partial":
                self.live.set(value)
                if self.inline:
                    self.update_inline(join_segments(self.parts + [value]))
                elif self.target and not self.stop.is_set():
                    self.caption.display(self.target, value or "錄音中…")
            elif kind == "commit":
                self.live.set("")
                if value:
                    self.parts.append(value)
                    if not self.inline and self.target and not self.stop.is_set():
                        self.caption.display(self.target, value)
                    self.text.configure(state="normal")
                    prefix = self.text.get("end-2c", "end-1c")
                    self.text.insert("end", ("\n" if prefix and prefix != "\n" else "") + value)
                    self.text.edit_separator()
                    self.text.see("end")
                    self.text.configure(state="disabled")
                if self.inline:
                    self.update_inline(join_segments(self.parts))
            elif kind == "done":
                self.cancel_retry()
                self.stop = None
                self.text.configure(state="normal")
                self.button.configure(text="開始說話  F8", state="normal")
                self.dictionary.configure(state="normal")
                self.language_button.configure(state="normal")
                self.review.configure(state="normal")
                self.inline_option.configure(state="normal")
                status = "錄音中斷 · " + value if value else "已停止，可直接修改文字"
                text = join_segments(self.parts)
                if text:
                    self.last_text = text
                    self.last_tail = text
                    self.last_editor = self.inline
                self.caption.phase = "錄音中斷" if value else "已停止錄音"
                self.caption.hide()
                if self.target:
                    if self.inline:
                        if not value:
                            self.update_inline(text)
                            if self.interrupted and text and not self.closing:
                                try:
                                    if resume(self.inline, self.draft.remaining(text)):
                                        self.interrupted = ""
                                        self.caption.hide()
                                except (ValueError, COMError, OSError, AttributeError):
                                    pass
                            status = self.interrupted or ("已完成欄內輸入" if text else "沒有辨識到語音")
                        if text:
                            self.last_tail = self.draft.remaining(text)
                    elif not value and not self.closing:
                        if text:
                            try:
                                self.insert_last(self.target)
                                status = "已送出文字"
                            except (ValueError, COMError, OSError, AttributeError):
                                status = "未確認輸入 · 選取殘留文字後按 F9 補入"
                        else:
                            status = "沒有辨識到語音"
                    if not self.inline or self.interrupted or value:
                        self.caption.display(self.target, " · ".join(filter(None, [status, self.notice])))
                        self.caption_timer = self.root.after(2400, self.caption.hide)
                    self.inline = None
                    self.draft = None
                    self.target = None
                elif value:
                    self.caption.display(None, value)
                    self.caption_timer = self.root.after(2400, self.caption.hide)
                if not self.caption_timer:
                    self.caption.display(None)
                    self.caption_timer = self.root.after(1000, self.caption.hide)
                self.state.set(" · ".join(filter(None, [status, self.notice])))
                if self.closing:
                    self.close()
                    if self.closing:
                        return
        self.root.after(50, self.poll)

    def cancel_retry(self):
        if self.retry_timer:
            self.root.after_cancel(self.retry_timer)
            self.retry_timer = None

    def update_inline(self, text):
        self.cancel_retry()
        if not self.interrupted:
            try:
                if not self.draft.update(text, final=self.stop is None):
                    if self.stop is None:
                        raise ValueError("欄位仍在編輯")
                    if not self.stop.is_set():
                        if self.caption.phase != "錄音中 · 等待編輯":
                            self.caption.phase = "錄音中 · 等待編輯"
                            self.caption.display(self.target)
                        self.retry_timer = self.root.after(120, self.update_inline, text)
                elif self.caption.phase == "錄音中 · 等待編輯":
                    self.caption.phase = "錄音中 · F8 停止"
                    self.caption.display(self.target)
                return
            except (ValueError, COMError, OSError, AttributeError):
                self.interrupted = "已停止欄內更新 · 選取殘留文字後按 F9 補入"
                if self.stop and not self.stop.is_set():
                    self.caption.phase = "錄音中 · F8 停止"
                    self.state.set("錄音中 · 已切換至浮動字幕")
        self.caption.display(self.target, text or self.interrupted)

    def insert_last(self, target):
        if not target.external or target != Target.current():
            raise ValueError("輸入焦點已變動")
        editor = InlineInput.open(target, self.paste)
        self.last_tail = self.last_text
        if editor:
            self.last_editor = editor
            editor.update(self.last_text)
        else:
            target.insert(self.last_text, self.paste)
            self.last_editor = None

    def recover(self, target):
        if self.closing or self.editor_window:
            return
        if self.stop is not None:
            self.state.set("請先按 F8 完成口述，再按 F9 補入")
            return
        if not self.last_text:
            status = "尚無可補入的口述"
        elif not target.external or target != Target.current():
            status = "請先點選目標輸入框，再按 F9"
        else:
            try:
                if not self.last_editor or not resume(self.last_editor, self.last_tail):
                    self.insert_last(target)
                status = "已補入最近一次口述"
            except (ValueError, COMError, OSError, AttributeError):
                status = "請檢查欄位 · 可選取殘留文字後按 F9 重試"
        self.state.set(status)
        if self.caption_timer:
            self.root.after_cancel(self.caption_timer)
        self.caption.phase = "補入口述 · F9"
        self.caption.display(target, status)
        self.caption_timer = self.root.after(2200, self.caption.hide)

    def close(self):
        if self.stop is not None:
            self.closing = True
            self.stop.set()
            return
        if self.text.get("1.0", "end-1c").strip():
            if not messagebox.askokcancel("關閉語音小窗", "文字仍在視窗內。確定關閉並清除本次文字？",
                                          parent=self.root):
                self.closing = False
                return
        self.closing = True
        self.paste.restore(force=True)
        self.hotkey.close()
        self.caption.close()
        self.root.destroy()


def join_segments(parts):
    text = ""
    for part in parts:
        if text and text[-1].isascii() and text[-1].isalnum() and part[:1].isascii() and part[:1].isalnum():
            text += " "
        text += part
    return text


if __name__ == "__main__":
    root = tk.Tk()
    root.withdraw()
    try:
        prepare(HOME_DIR)
        example = HOME_DIR / "examples" / "常用詞.txt"
        if not WORDS.exists() and example.exists():
            shutil.copyfile(example, WORDS)
    except (OSError, ValueError) as exc:
        messagebox.showerror("無法啟動語音小窗", f"{exc}\n請把完整下載包解壓到可寫入的資料夾，或依 README 修復模型。", parent=root)
        root.destroy()
        sys.exit(1)
    Window(root)
    root.deiconify()
    root.mainloop()
