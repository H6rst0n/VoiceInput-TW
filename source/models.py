"""Fetch or verify the exact model files used by this release (stdlib only)."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from urllib.request import urlopen


def matches(path, entry):
    if not path.is_file() or path.stat().st_size != entry["bytes"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == entry["sha256"]


def prepare(root, download=False):
    entries = json.loads((root / "models.lock.json").read_text("utf-8-sig"))
    for entry in entries:
        target = root / "model" / entry["path"]
        if matches(target, entry):
            continue
        if not download:
            raise ValueError(f"模型檔案缺少或版本不符：{entry['path']}")
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=target.parent, suffix=".part")
        temp = Path(name)
        try:
            print(f"下載 {entry['path']}", flush=True)
            with os.fdopen(fd, "wb") as out, urlopen(entry["url"], timeout=90) as response:
                shutil.copyfileobj(response, out, 1024 * 1024)
            if not matches(temp, entry):
                raise ValueError(f"下載內容未通過 SHA-256 驗證：{entry['path']}")
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="只檢查，完全離線")
    args = parser.parse_args()
    try:
        prepare(Path(__file__).resolve().parents[1], download=not args.verify)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print("模型驗證完成")
