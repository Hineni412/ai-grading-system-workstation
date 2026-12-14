"""Prepare Python for a fresh source checkout; portable packaging never downloads."""
from __future__ import annotations
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request
import zipfile
PYTHON_VERSION = "3.12.10"
PYTHON_EMBED_ZIP = f"python-{PYTHON_VERSION}-embed-amd64.zip"
PYTHON_EMBED_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/{PYTHON_EMBED_ZIP}"
GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"

def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        print(f"Using cached download: {dest}")
        return
    print(f"Downloading {url}")
    urllib.request.urlretrieve(url, dest)


def _run(cmd: list[str], *, cwd: Path | None = None) -> None:
    printable = " ".join(f'"{part}"' if " " in part else part for part in cmd)
    print(f">> {printable}")
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=True)


def _configure_embed_pth(runtime_dir: Path) -> None:
    pth_files = list(runtime_dir.glob("python*._pth"))
    if not pth_files:
        return
    pth = pth_files[0]
    lines = pth.read_text(encoding="utf-8").splitlines()
    next_lines: list[str] = []
    has_app_root = False
    has_import_site = False
    for line in lines:
        stripped = line.strip()
        if stripped in {"..\\..", "../.."}:
            has_app_root = True
        if stripped in {"#import site", "import site"}:
            if not has_app_root:
                next_lines.append("..\\..")
                has_app_root = True
            next_lines.append("import site")
            has_import_site = True
            continue
        next_lines.append(line)
    if not has_app_root:
        next_lines.append("..\\..")
    if not has_import_site:
        next_lines.append("import site")
    pth.write_text("\n".join(next_lines) + "\n", encoding="utf-8")
    (runtime_dir / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)


def _copy_tkinter_runtime(runtime_dir: Path) -> None:
    host_root = Path(sys.base_prefix)
    src_tkinter = host_root / "Lib" / "tkinter"
    src_tcl = host_root / "tcl"
    required_files = ("_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "zlib1.dll")

    missing: list[str] = []
    if not src_tkinter.exists():
        missing.append(str(src_tkinter))
    if not src_tcl.exists():
        missing.append(str(src_tcl))
    for name in required_files:
        src = host_root / "DLLs" / name
        if not src.exists():
            missing.append(str(src))
    if missing:
        raise RuntimeError(
            "当前打包用 Python 缺少 Tkinter/Tcl 运行库，无法生成带本地文件选择窗口的工作机版：\n"
            + "\n".join(missing)
        )

    shutil.copytree(src_tkinter, runtime_dir / "tkinter", dirs_exist_ok=True)
    shutil.copytree(src_tcl, runtime_dir / "tcl", dirs_exist_ok=True)
    for name in required_files:
        shutil.copy2(host_root / "DLLs" / name, runtime_dir / name)


def build_runtime(src_dir: Path, cache_dir: Path, *, rebuild: bool = False) -> Path:
    runtime_dir = cache_dir / f"python-{PYTHON_VERSION}-embed-amd64-runtime"
    requirements = src_dir / "requirements.txt"
    if runtime_dir.exists() and not rebuild:
        print(f"Using cached portable Python runtime: {runtime_dir}")
        _configure_embed_pth(runtime_dir)
        _copy_tkinter_runtime(runtime_dir)
        python_exe = runtime_dir / "python.exe"
        _run(
            [
                str(python_exe),
                "-m",
                "pip",
                "install",
                "--no-warn-script-location",
                "-r",
                str(requirements),
            ]
        )
        _run(
            [
                str(python_exe),
                "-m",
                "pip",
                "install",
                "--no-warn-script-location",
                "pytest>=8.0.0",
            ]
        )
        return runtime_dir

    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    runtime_dir.mkdir(parents=True)

    downloads = cache_dir / "downloads"
    zip_path = downloads / PYTHON_EMBED_ZIP
    get_pip_path = downloads / "get-pip.py"

    _download(PYTHON_EMBED_URL, zip_path)
    print(f"Extracting portable Python runtime: {runtime_dir}")
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(runtime_dir)

    _configure_embed_pth(runtime_dir)
    _copy_tkinter_runtime(runtime_dir)
    _download(GET_PIP_URL, get_pip_path)

    python_exe = runtime_dir / "python.exe"

    _run([str(python_exe), str(get_pip_path), "--no-warn-script-location"])
    _run(
        [
            str(python_exe),
            "-m",
            "pip",
            "install",
            "--no-warn-script-location",
            "-r",
            str(requirements),
        ]
    )
    _run(
        [
            str(python_exe),
            "-m",
            "pip",
            "install",
            "--no-warn-script-location",
            "pytest>=8.0.0",
        ]
    )
    _run(
        [
            str(python_exe),
            "-c",
            "import cv2, fitz, tkinter; print('runtime ok', cv2.__version__, tkinter.__file__)",
        ]
    )
    return runtime_dir
