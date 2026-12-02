"""Spoken-language preferences and output checks for the bundled recognizers."""
import json
import re
import tempfile
from pathlib import Path


NAMES = {"zh": "華語", "en": "英語", "yue": "粵語", "ja": "日語", "ko": "韓語"}
STREAMING = frozenset(("zh", "en"))
HANGUL = re.compile(r"[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7ff\uffa0-\uffdc]")
KANA = re.compile(r"[\u3041-\u309f\u30a1-\u30ff\u31f0-\u31ff\uff66-\uff9f\U0001b000-\U0001b16f]")
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]")


def permits_text(text, selected):
    if "ko" not in selected and HANGUL.search(text):
        return False
    if "ja" not in selected and KANA.search(text):
        return False
    return selected != {"en"} or not HAN.search(text)


def preview_text(text, selected):
    active = selected & STREAMING
    if not active or not permits_text(text, active):
        return ""
    if active == {"zh"} and re.search("[a-zA-Z]", text) and not HAN.search(text):
        return ""
    return text


def decode_hints(selected, draft):
    """A bilingual draft gives a cheap first hint. Other mixed sets need language ID."""
    if len(selected) == 1:
        return tuple(selected)
    if selected == STREAMING:
        return ("zh", "en") if HAN.search(draft) or not re.search("[a-zA-Z]", draft) else ("en", "zh")
    return ("auto", *(code for code in NAMES if code in selected))


def load_selection(path):
    if not path.exists():
        return STREAMING
    values = json.loads(path.read_text("utf-8"))
    if not isinstance(values, list) or not values or not all(isinstance(v, str) and v in NAMES for v in values):
        raise ValueError("設定內容無效")
    return frozenset(values)


def save_selection(path, selected):
    if not selected or not selected <= NAMES.keys():
        raise ValueError("請至少選一種辨識語言。")
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
    try:
        tmp.write_text(json.dumps([key for key in NAMES if key in selected]) + "\n", "utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
