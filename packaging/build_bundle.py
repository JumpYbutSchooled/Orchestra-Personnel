"""Builds the self-contained program folder the installer ships: build/bundle/Orchestra Personnel

    runtime/   a private copy of the official Python (python.org build, signed by the PSF)
               with only the packages the app needs. Nothing is installed system-wide, and it
               ignores any Python that may already be on the PC.
    app/       desktop.py, the orchestra package, the zip table and the icon.

The shortcut runs  runtime\\pythonw.exe app\\desktop.py.  Run this with the project's venv:
    .venv\\Scripts\\python packaging\\build_bundle.py
"""
from __future__ import annotations

import importlib.metadata as md
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "build" / "bundle" / "Orchestra Personnel"
BASE = Path(sys.base_prefix)                  # the Python the venv was made from
TAG = f"python{sys.version_info.major}{sys.version_info.minor}"

DEV_ONLY = {"pytest", "pyinstaller", "pillow"}
LIB_SKIP = {"site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip",
            "__pycache__", "lib2to3", "pydoc_data"}
DLL_SKIP = re.compile(r"^(_tkinter|tcl\d+t?|tk\d+t?|_test\w*|_ctypes_test|xxlimited\w*)\.(pyd|dll)$", re.I)


def log(msg: str) -> None:
    print(msg, flush=True)


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def runtime_packages() -> list[md.Distribution]:
    """requirements.txt minus dev tools, plus everything they depend on."""
    wanted = []
    env = default_environment()
    for line in (ROOT / "requirements.txt").read_text().splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        req = Requirement(line)
        if norm(req.name) not in DEV_ONLY and (req.marker is None or req.marker.evaluate(env)):
            wanted.append(req)     # (keyring is Mac-only)
    seen: dict[str, md.Distribution] = {}
    while wanted:
        req = wanted.pop()
        key = norm(req.name)
        if key in seen:
            continue
        dist = md.distribution(req.name)
        seen[key] = dist
        for dep in dist.requires or []:
            r = Requirement(dep)
            if r.marker is None or r.marker.evaluate({**env, "extra": ""}):
                wanted.append(r)
    return sorted(seen.values(), key=lambda d: norm(d.metadata["Name"]))


def copy_tree(src: Path, dst: Path, skip_dirs=(), skip_file=None) -> None:
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs and d != "__pycache__"]
        rel = Path(dirpath).relative_to(src)
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for f in filenames:
            if f.endswith((".pyc", ".pyo")) or (skip_file and skip_file(f)):
                continue
            shutil.copy2(Path(dirpath) / f, dst / rel / f)


def build_runtime(rt: Path) -> None:
    log(f"Python {sys.version.split()[0]} from {BASE}")
    rt.mkdir(parents=True)
    for f in ("python.exe", "pythonw.exe", "python3.dll", f"{TAG}.dll",
              "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        if (BASE / f).exists():
            shutil.copy2(BASE / f, rt / f)
    if not (rt / "pythonw.exe").exists():
        sys.exit(f"pythonw.exe not found in {BASE}. Use a python.org install of Python.")
    copy_tree(BASE / "DLLs", rt / "DLLs", skip_file=lambda f: bool(DLL_SKIP.match(f)))
    copy_tree(BASE / "Lib", rt / "Lib", skip_dirs=LIB_SKIP)

    site = rt / "Lib" / "site-packages"
    site.mkdir()
    for dist in runtime_packages():
        base = Path(dist.locate_file(""))
        n = 0
        for f in dist.files or []:
            src = Path(dist.locate_file(f))
            try:
                rel = src.resolve().relative_to(base.resolve())
            except ValueError:
                continue                      # console scripts etc. outside site-packages
            if "__pycache__" in rel.parts or src.suffix in (".pyc", ".pyo") or not src.is_file():
                continue
            (site / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, site / rel)
            n += 1
        log(f"  {dist.metadata['Name']} {dist.version} ({n} files)")

    # A ._pth file makes this Python use exactly these paths and ignore PYTHONPATH,
    # PYTHONHOME, the registry and user site-packages: another Python on the PC can't interfere.
    (rt / f"{TAG}._pth").write_text("..\\app\nLib\nDLLs\nLib\\site-packages\n", encoding="utf-8")


def build_app(app: Path) -> None:
    app.mkdir(parents=True)
    shutil.copy2(ROOT / "desktop.py", app / "desktop.py")
    shutil.copy2(ROOT / "packaging" / "app.ico", app / "app.ico")
    copy_tree(ROOT / "orchestra", app / "orchestra")
    (app / "data").mkdir()
    shutil.copy2(ROOT / "data" / "us_zips.csv", app / "data" / "us_zips.csv")


def main() -> None:
    sys.path.insert(0, str(ROOT))
    from orchestra import __version__
    if OUT.exists():
        shutil.rmtree(OUT)
    rt, app = OUT / "runtime", OUT / "app"
    build_runtime(rt)
    build_app(app)
    (rt / "orchestra-runtime.txt").write_text(f"Orchestra Personnel {__version__}\n", encoding="utf-8")

    log("Precompiling...")
    py = str(rt / "python.exe")
    # unchecked-hash: the .pyc files stay valid whatever timestamps the installer gives files.
    subprocess.run([py, "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash",
                    str(rt / "Lib"), str(app)], check=True)

    log("Checking the bundle on its own (clean environment, no other Python visible)...")
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in ("PATH", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
    env["PATH"] = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    scratch = ROOT / "build" / "bundle-smoke-data"
    shutil.rmtree(scratch, ignore_errors=True)
    env["ORCHESTRA_DATA_DIR"] = str(scratch)
    probe = subprocess.run([py, "-c", "import sys; print('\\n'.join(sys.path))"],
                           env=env, capture_output=True, text=True, check=True).stdout
    stray = [p for p in probe.splitlines() if p and not Path(p).resolve().is_relative_to(OUT.resolve())]
    if stray:
        sys.exit(f"bundle can see paths outside itself: {stray}")
    r = subprocess.run([py, str(app / "desktop.py"), "--smoke-test"], env=env,
                       capture_output=True, text=True, timeout=120)
    shutil.rmtree(scratch, ignore_errors=True)
    if r.returncode != 0 or "SMOKE OK" not in r.stdout:
        sys.exit(f"smoke test failed:\n{r.stdout}\n{r.stderr}")
    size = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    log(f"OK: {OUT} ({size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
