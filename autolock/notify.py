"""Desktop notifications and "is the session locked?" checks, for the room-motion warning.

The warning is shown after the user has unlocked the computer. Windows uses a
toast notification through the built-in Windows PowerShell 5.1 (no extra
package), under PowerShell's own app ID, because Windows only shows toasts from
registered apps. Title and text are passed as environment variables, never
pasted into the script. A notification that fails is reported to the caller;
the warning is always printed and logged as well.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass

_TIMEOUT_S = 15.0
_POWERSHELL_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
_TOAST_SCRIPT = f"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(
    [Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$texts = $template.GetElementsByTagName('text')
$null = $texts.Item(0).AppendChild($template.CreateTextNode($env:AUTOLOCK_TITLE))
$null = $texts.Item(1).AppendChild($template.CreateTextNode($env:AUTOLOCK_MESSAGE))
$toast = [Windows.UI.Notifications.ToastNotification]::new($template)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{_POWERSHELL_APP_ID}').Show($toast)
"""


@dataclass(frozen=True)
class NotifyResult:
    ok: bool
    method: str
    detail: str = ""


def notify(title: str, message: str, platform: str | None = None) -> NotifyResult:
    """Show a desktop notification. Never raises."""
    platform = platform or sys.platform
    if platform == "win32":
        env = dict(os.environ, AUTOLOCK_TITLE=title, AUTOLOCK_MESSAGE=message)
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-Command", _TOAST_SCRIPT]
        return _run(cmd, "windows-toast", env)
    if platform == "darwin":
        script = ["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
                  "-e", "end run"]
        return _run(["osascript", *script, title, message], "osascript")
    if platform.startswith("linux"):
        return _run(["notify-send", title, message], "notify-send")
    return NotifyResult(False, "none", f"no notifications on platform {platform!r}")


def _run(cmd: list[str], method: str, env: dict[str, str] | None = None) -> NotifyResult:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=_TIMEOUT_S, check=False, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return NotifyResult(False, method, str(exc))
    if proc.returncode != 0:
        return NotifyResult(False, method, (proc.stderr or proc.stdout).strip()[:300])
    return NotifyResult(True, method)


def is_session_locked(platform: str | None = None) -> bool | None:
    """True while the Windows lock screen is up, False when unlocked, None if unknown here.

    Windows only: the input desktop cannot be switched to while the lock screen
    (or another secure desktop) is active.
    """
    platform = platform or sys.platform
    if platform != "win32":
        return None
    try:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.OpenInputDesktop.restype = ctypes.c_void_p  # HDESK: keep all 64 bits
        user32.SwitchDesktop.argtypes = [ctypes.c_void_p]
        user32.CloseDesktop.argtypes = [ctypes.c_void_p]
        desktop_switchdesktop = 0x0100
        handle = user32.OpenInputDesktop(0, False, desktop_switchdesktop)
        if not handle:
            return True
        try:
            return not user32.SwitchDesktop(handle)
        finally:
            user32.CloseDesktop(handle)
    except (AttributeError, OSError):
        return None
