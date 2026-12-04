"""Non-blocking key presses for marking ground truth during live runs and recordings.

    l = the user just left the seat     r = the user just returned     q = quit

Uses msvcrt on Windows and cbreak mode on macOS/Linux. When stdin is not an
interactive terminal, no keys are read (poll() returns nothing).
"""

from __future__ import annotations

import os
import sys

KEY_EVENTS = {"l": "left", "r": "returned"}
QUIT_KEY = "q"
HELP = "Keys: l = user left, r = user returned, q = quit"


class KeyReader:
    """Context manager; call poll() once per frame to get keys pressed since the last call."""

    def __init__(self) -> None:
        self._windows = sys.platform == "win32"
        self._fd: int | None = None
        self._saved = None

    def __enter__(self) -> KeyReader:
        if not self._windows and sys.stdin.isatty():
            import termios
            import tty

            self._fd = sys.stdin.fileno()
            self._saved = termios.tcgetattr(self._fd)
            tty.setcbreak(self._fd)  # keys arrive immediately; Ctrl+C still works
        return self

    def __exit__(self, *exc) -> None:
        if self._fd is not None and self._saved is not None:
            import termios

            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._saved)
            self._fd = None

    def poll(self) -> list[str]:
        """Lower-case keys pressed since the last poll."""
        keys: list[str] = []
        if self._windows:
            import msvcrt

            while msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):  # function/arrow key: discard its second code
                    msvcrt.getwch()
                    continue
                keys.append(ch.lower())
        elif self._fd is not None:
            import select

            while select.select([self._fd], [], [], 0)[0]:
                ch = os.read(self._fd, 1).decode(errors="ignore")
                if not ch:
                    break
                keys.append(ch.lower())
        return keys
