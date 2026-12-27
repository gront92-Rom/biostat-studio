"""Runtime discovery and path configuration (strictly read-only)."""

from __future__ import annotations

import glob
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


APP_NAME = "BioStat Studio"
DEFAULT_DATA_DIR = Path.home() / ".biostat_studio"


@dataclass(frozen=True)
class RuntimeEnvironment:
    python_exe: str
    python_version: str
    rscript_exe: str | None
    prism_exe: str | None
    prism_version: str | None


def find_rscript() -> str | None:
    """Locate Rscript without modifying the environment."""
    env_override = os.environ.get("BIOSTAT_RSCRIPT")
    if env_override and Path(env_override).is_file():
        return str(Path(env_override).resolve())

    which = shutil.which("Rscript")
    if which:
        return str(Path(which).resolve())

    patterns = [
        r"C:\Program Files\R\R-*\bin\x64\Rscript.exe",
        r"C:\Program Files\R\R-*\bin\Rscript.exe",
        str(Path.home() / "AppData" / "Local" / "Programs" / "R" / "R-*" / "bin" / "x64" / "Rscript.exe"),
        str(Path.home() / "AppData" / "Local" / "Programs" / "R" / "R-*" / "bin" / "Rscript.exe"),
        str(Path(__file__).resolve().parents[3] / "runtime" / "R-*" / "bin" / "x64" / "Rscript.exe"),
        str(Path(__file__).resolve().parents[3] / "runtime" / "R" / "bin" / "x64" / "Rscript.exe"),
    ]
    candidates: list[Path] = []
    for pat in patterns:
        candidates.extend(Path(p) for p in glob.glob(pat) if Path(p).is_file())

    if not candidates:
        return None
    candidates.sort(key=lambda p: p.as_posix(), reverse=True)
    return str(candidates[0].resolve())


def find_prism() -> tuple[str | None, str | None]:
    """Read-only detection of local GraphPad Prism installations for future S6 validation."""
    patterns = [
        (r"C:\Program Files\GraphPad\Prism *\prism.exe", "64-bit"),
        (r"C:\Program Files (x86)\GraphPad\Prism *\prism.exe", "32-bit"),
    ]
    found: list[tuple[str, str]] = []
    for pat, _arch in patterns:
        for hit in sorted(glob.glob(pat), reverse=True):
            p = Path(hit)
            if p.is_file():
                found.append((str(p.resolve()), p.parent.name))
    if not found:
        return None, None
    return found[0]


def detect_runtime() -> RuntimeEnvironment:
    prism_exe, prism_ver = find_prism()
    return RuntimeEnvironment(
        python_exe=sys.executable,
        python_version=".".join(map(str, sys.version_info[:3])),
        rscript_exe=find_rscript(),
        prism_exe=prism_exe,
        prism_version=prism_ver,
    )


def get_workers_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass_workers = Path(getattr(sys, "_MEIPASS")) / "biostat_studio" / "workers"
        if meipass_workers.is_dir():
            return meipass_workers
    return Path(__file__).resolve().parents[1] / "workers"


def get_r_scripts_dir() -> Path:
    return get_workers_dir() / "r_scripts"
