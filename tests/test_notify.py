"""autolock/notify.py with every OS call mocked."""

import ctypes
import subprocess
from types import SimpleNamespace

from autolock import notify


def capture(monkeypatch, returncode=0, raises=None):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if raises:
            raise raises
        return SimpleNamespace(returncode=returncode, stdout="", stderr="toast error")

    monkeypatch.setattr(notify.subprocess, "run", fake_run)
    return calls


def test_windows_toast_passes_text_by_environment(monkeypatch):
    calls = capture(monkeypatch)
    title, message = "Radar auto-lock", 'Movement at 14:02 "quoted" $(not run)'
    assert notify.notify(title, message, platform="win32").ok
    (cmd, kwargs), = calls
    assert cmd[0] == "powershell.exe" and "-NoProfile" in cmd
    assert kwargs["env"]["AUTOLOCK_TITLE"] == title and kwargs["env"]["AUTOLOCK_MESSAGE"] == message
    assert message not in cmd[-1]  # the text never becomes part of the script


def test_failure_is_reported_not_raised(monkeypatch):
    capture(monkeypatch, returncode=1)
    result = notify.notify("t", "m", platform="win32")
    assert not result.ok and "toast error" in result.detail
    capture(monkeypatch, raises=subprocess.TimeoutExpired("powershell.exe", 15))
    assert not notify.notify("t", "m", platform="win32").ok


def test_macos_and_linux_commands(monkeypatch):
    calls = capture(monkeypatch)
    notify.notify("T", "M", platform="darwin")
    notify.notify("T", "M", platform="linux")
    assert calls[0][0][0] == "osascript" and calls[0][0][-2:] == ["T", "M"]
    assert calls[1][0] == ["notify-send", "T", "M"]


def _fake_user32(monkeypatch, handle, switch_ok):
    closed = []

    class Func:
        def __init__(self, f):
            self.f, self.restype, self.argtypes = f, None, None

        def __call__(self, *a):
            return self.f(*a)

    user32 = SimpleNamespace(OpenInputDesktop=Func(lambda *a: handle),
                             SwitchDesktop=Func(lambda h: switch_ok),
                             CloseDesktop=Func(lambda h: closed.append(h)))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    return closed


def test_locked_when_input_desktop_unavailable(monkeypatch):
    _fake_user32(monkeypatch, handle=None, switch_ok=1)
    assert notify.is_session_locked("win32") is True


def test_unlocked_when_desktop_can_be_switched(monkeypatch):
    closed = _fake_user32(monkeypatch, handle=0x1234_5678_9ABC, switch_ok=1)
    assert notify.is_session_locked("win32") is False
    assert closed == [0x1234_5678_9ABC]  # handle released, all 64 bits kept


def test_locked_when_switch_fails(monkeypatch):
    _fake_user32(monkeypatch, handle=0x10, switch_ok=0)
    assert notify.is_session_locked("win32") is True


def test_unknown_elsewhere():
    assert notify.is_session_locked("darwin") is None
