"""Build the self-contained Windows zip with Python 3.11 x64 and PyInstaller 6.22.3."""
from importlib.metadata import distribution
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]


def copy(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def build():
    from comtypes.client import GetModule
    GetModule("UIAutomationCore.dll")
    subprocess.run([sys.executable, str(ROOT / "source/models.py"), "--verify"], check=True)
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dist) as temp:
        staging = Path(temp)
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--noupx",
            "--name", "VoiceInput-TW", "--specpath", str(staging), "--distpath", str(staging),
            "--workpath", str(staging / "build"), "--collect-all", "sherpa_onnx",
            "--collect-data", "opencc", "--hidden-import", "comtypes.gen.UIAutomationClient",
            str(ROOT / "source/voice.py"),
        ], check=True)
        app = staging / "VoiceInput-TW"
        for name in ("README.md", "LICENSE", "models.lock.json", "examples/常用詞.txt"):
            copy(ROOT / name, app / name)
        for entry in json.loads((ROOT / "models.lock.json").read_text("utf-8-sig")):
            name = Path("model") / entry["path"]
            copy(ROOT / name, app / name)
        notices = app / "licenses"
        shutil.copytree(ROOT / "licenses", notices)
        python_root = Path(sys.base_prefix)
        copy(python_root / "LICENSE.txt", notices / "Python.txt")
        for path in (python_root / "tcl").glob("tk*/license.terms"):
            copy(path, notices / "Tk.txt")
        for package in ("numpy", "sherpa-onnx", "sherpa-onnx-core", "sounddevice", "cffi",
                        "pycparser", "opencc-python-reimplemented", "comtypes", "pyinstaller"):
            wheel = distribution(package)
            for file in wheel.files or ():
                if file.name.lower().startswith(("license", "copying", "notice")):
                    copy(wheel.locate_file(file), notices / package / file)
        archive = staging / "VoiceInput-TW-Windows-x64.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED, compresslevel=5) as z:
            for file in sorted(app.rglob("*")):
                if file.is_file():
                    z.write(file, file.relative_to(staging))
        archive.replace(dist / archive.name)
        print(dist / archive.name)


if __name__ == "__main__":
    build()
