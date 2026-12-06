"""Lock the screen, and optionally turn the display off. Dry-run unless asked.

The caller sends this once per Away transition; nothing here retries.
Turning the display off is not sleep: the computer keeps running, so the radar
keeps watching and can re-arm. Mouse or keyboard input turns the display back on.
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


def lock_screen(dry_run: bool = True, platform: str | None = None,
                screen_off: bool = False) -> LockResult:
    """Lock the computer (and turn the display off if screen_off), or report what would happen."""
    if dry_run:
        what = "WOULD LOCK and turn the screen off" if screen_off else "WOULD LOCK"
        return LockResult(True, "dry-run", f"{what} (dry run; pass --lock to really lock)")
    platform = platform or sys.platform
    if platform == "win32":
        result = _lock_windows()
    elif platform == "darwin":
        result = _run(["pmset", "displaysleepnow"])  # locks by turning the display off
    elif platform.startswith("linux"):
        result = _run(["loginctl", "lock-session"])
    else:
        return LockResult(False, "none", f"no lock command for platform {platform!r}")
    if not (screen_off and result.ok) or platform == "darwin":
        return result
    off = _screen_off_windows() if platform == "win32" else _run(["xset", "dpms", "force", "off"])
    if off.ok:
        return LockResult(True, f"{result.method}+screen-off", f"{result.message}, screen off")
    # The lock is what matters; a display that stays on is reported, not treated as failure.
    return LockResult(True, result.method, f"{result.message} (screen off failed: {off.message})")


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


def _screen_off_windows() -> LockResult:
    """Ask Windows to power the display down (SC_MONITORPOWER = off)."""
    HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, MONITOR_OFF = 0xFFFF, 0x0112, 0xF170, 2
    try:
        import ctypes

        # PostMessage, not SendMessage: a broadcast SendMessage can hang on a busy window.
        ok = ctypes.windll.user32.PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND,  # type: ignore[attr-defined]
                                               SC_MONITORPOWER, MONITOR_OFF)
    except (AttributeError, OSError) as exc:
        return LockResult(False, "SC_MONITORPOWER", str(exc))
    return LockResult(bool(ok), "SC_MONITORPOWER", "screen off" if ok else "PostMessageW returned 0")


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
