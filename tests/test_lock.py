"""lock.py tests. Nothing here ever locks the machine: every OS call is mocked."""

import ctypes
from types import SimpleNamespace

import pytest

from autolock import lock


@pytest.fixture
def calls(monkeypatch):
    """Record subprocess.run calls instead of running them."""

    class Recorded(list):
        fake = None

    recorded = Recorded()

    def fake_run(cmd, **kwargs):
        recorded.append(cmd)
        return SimpleNamespace(returncode=fake_run.returncode, stdout="", stderr="boom")

    fake_run.returncode = 0
    monkeypatch.setattr(lock.subprocess, "run", fake_run)
    recorded.fake = fake_run
    return recorded


def test_dry_run_is_default_and_touches_nothing(calls):
    result = lock.lock_screen()
    assert result.ok and result.method == "dry-run" and "WOULD LOCK" in result.message
    assert calls == []


@pytest.mark.parametrize("platform, cmd", [
    ("darwin", ["pmset", "displaysleepnow"]),
    ("linux", ["loginctl", "lock-session"]),
])
def test_unix_lock_commands(calls, platform, cmd):
    assert lock.lock_screen(dry_run=False, platform=platform).ok
    assert calls == [cmd]


def test_failed_command_is_reported_not_retried(calls):
    calls.fake.returncode = 1
    result = lock.lock_screen(dry_run=False, platform="linux")
    assert not result.ok and "exit code 1" in result.message
    assert len(calls) == 1


def test_missing_command_is_reported(monkeypatch):
    def raise_missing(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(lock.subprocess, "run", raise_missing)
    assert not lock.lock_screen(dry_run=False, platform="linux").ok


def _fake_windll(monkeypatch, returns, post_returns=1):
    posted = []

    def post_message(*args):
        posted.append(args)
        return post_returns

    user32 = SimpleNamespace(LockWorkStation=lambda: returns, PostMessageW=post_message)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    monkeypatch.setattr(ctypes, "GetLastError", lambda: 5, raising=False)
    return posted


def test_windows_uses_lockworkstation(monkeypatch, calls):
    _fake_windll(monkeypatch, returns=1)
    result = lock.lock_screen(dry_run=False, platform="win32")
    assert result.ok and result.method == "LockWorkStation"
    assert calls == []


def test_windows_falls_back_to_rundll32(monkeypatch, calls):
    _fake_windll(monkeypatch, returns=0)
    result = lock.lock_screen(dry_run=False, platform="win32")
    assert result.ok and "error 5" in result.message
    assert calls == [["rundll32.exe", "user32.dll,LockWorkStation"]]


def test_unknown_platform():
    assert not lock.lock_screen(dry_run=False, platform="plan9").ok


# ------------------------------------------------------------- screen off

def test_dry_run_mentions_screen_off(calls):
    result = lock.lock_screen(screen_off=True)
    assert "WOULD LOCK and turn the screen off" in result.message and calls == []


def test_windows_locks_then_turns_screen_off(monkeypatch, calls):
    posted = _fake_windll(monkeypatch, returns=1)
    result = lock.lock_screen(dry_run=False, platform="win32", screen_off=True)
    assert result.ok and result.method == "LockWorkStation+screen-off"
    assert posted == [(0xFFFF, 0x0112, 0xF170, 2)]  # HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, off


def test_windows_screen_off_failure_still_counts_as_locked(monkeypatch, calls):
    _fake_windll(monkeypatch, returns=1, post_returns=0)
    result = lock.lock_screen(dry_run=False, platform="win32", screen_off=True)
    assert result.ok and "screen off failed" in result.message


def test_no_screen_off_when_lock_failed(monkeypatch, calls):
    posted = _fake_windll(monkeypatch, returns=0)
    calls.fake.returncode = 1  # rundll32 fallback fails too
    result = lock.lock_screen(dry_run=False, platform="win32", screen_off=True)
    assert not result.ok and posted == []


def test_windows_screen_off_can_be_disabled(monkeypatch, calls):
    posted = _fake_windll(monkeypatch, returns=1)
    assert lock.lock_screen(dry_run=False, platform="win32", screen_off=False).method == "LockWorkStation"
    assert posted == []


def test_linux_screen_off_uses_xset(calls):
    assert lock.lock_screen(dry_run=False, platform="linux", screen_off=True).ok
    assert calls == [["loginctl", "lock-session"], ["xset", "dpms", "force", "off"]]


def test_macos_lock_already_turns_display_off(calls):
    assert lock.lock_screen(dry_run=False, platform="darwin", screen_off=True).ok
    assert calls == [["pmset", "displaysleepnow"]]
