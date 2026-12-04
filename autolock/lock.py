"""Lock the screen. Dry-run unless the caller explicitly asks for a real lock.

The caller sends this once per Away transition; nothing here retries.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass

_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class LockResult:
    ok: bool
    method: str
    message: str


def lock_screen(dry_run: bool = True, platform: str | None = None) -> LockResult:
    """Lock the computer, or report what would happen when dry_run is True."""
    if dry_run:
        return LockResult(True, "dry-run", "WOULD LOCK (dry run; pass --lock to really lock)")
    platform = platform or sys.platform
    if platform == "win32":
        return _lock_windows()
    if platform == "darwin":
        return _run(["pmset", "displaysleepnow"])
    if platform.startswith("linux"):
        return _run(["loginctl", "lock-session"])
    return LockResult(False, "none", f"no lock command for platform {platform!r}")


def _lock_windows() -> LockResult:
    """LockWorkStation via ctypes; rundll32 only if that call fails."""
    try:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        if user32.LockWorkStation():
            return LockResult(True, "LockWorkStation", "locked")
        error = f"LockWorkStation returned 0 (error {ctypes.GetLastError()})"  # type: ignore[attr-defined]
    except (AttributeError, OSError) as exc:
        error = f"LockWorkStation unavailable: {exc}"
    fallback = _run(["rundll32.exe", "user32.dll,LockWorkStation"])
    return LockResult(fallback.ok, fallback.method, f"{error}; fallback: {fallback.message}")


def _run(cmd: list[str]) -> LockResult:
    method = " ".join(cmd)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return LockResult(False, method, f"failed: {exc}")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        return LockResult(False, method, f"exit code {proc.returncode}: {detail}")
    return LockResult(True, method, "locked")
