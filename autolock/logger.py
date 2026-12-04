"""Per-frame CSV log: the evaluation in the README is computed from these files."""

from __future__ import annotations

import csv
import math
from datetime import datetime
from pathlib import Path

from autolock.processing import Features

COLUMNS = ["t", "macro_db", "micro_db", "breathing_db", "evidence", "burst", "state", "event"]


def default_log_path(log_dir: Path) -> Path:
    """logs/<YYYYmmdd-HHMMSS>.csv, with a numeric suffix if that name is taken."""
    stem = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = log_dir / f"{stem}.csv"
    n = 1
    while path.exists():
        path = log_dir / f"{stem}-{n}.csv"
        n += 1
    return path


def _num(x: float) -> str:
    return "nan" if math.isnan(x) else f"{x:.2f}"


class CsvLogger:
    """Writes one row per frame plus rows for events (transitions, locks, ground truth)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._file)
        self._writer.writerow(COLUMNS)

    def log_frame(self, f: Features, evidence: bool, burst: bool, state: str, event: str = "") -> None:
        self._writer.writerow([f"{f.t:.3f}", _num(f.macro_db), _num(f.micro_db), _num(f.breathing_db),
                               int(evidence), int(burst), state, event])
        self._file.flush()

    def log_event(self, t: float, state: str, event: str) -> None:
        """An event row without features, e.g. a ground-truth key press."""
        self._writer.writerow([f"{t:.3f}", "", "", "", "", "", state, event])
        self._file.flush()

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> CsvLogger:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
