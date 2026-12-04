"""Lock latency and false-lock statistics from autolock CSV logs.

    python scripts/analyze_log.py logs/20261203-141500.csv logs/20261203-150210.csv
    python scripts/analyze_log.py logs            # every .csv in the folder

Ground truth comes from the l / r key presses logged during the run
(ground_truth:left / ground_truth:returned rows). The user is assumed seated
when a log starts, as runs start in Present (press l right away if not).

- Departure: an l mark. Its lock latency is the time to the first walk-away
  lock before the next r mark. No lock = missed, unless the log ended (or the
  user came back) sooner than --max-latency after the mark: then it is "too
  short to tell" and left out.
- False lock: a walk-away lock while the user is marked as seated.
- Seated time: time between the start (or an r mark) and the next l mark.
- Re-arm: after an r mark while Away, the state returns to Present before the
  next l mark.
- Watchdog locks (radar stopped) are counted separately.
Targets default to the README's: median latency <= 5 s, max <= 15 s, at most
1 false lock per seated hour.
"""

from __future__ import annotations

import argparse
import csv
import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class LogData:
    path: Path
    t_start: float
    t_end: float
    truth: list[tuple[float, str]]  # (t, "left" | "returned")
    locks: list[float]  # walk-away locks
    watchdog_locks: list[float]
    transitions: list[tuple[float, str]]  # (t, "Away->Present"), ...


@dataclass
class LogStats:
    path: Path
    latencies: list[float] = field(default_factory=list)
    missed: list[float] = field(default_factory=list)  # times of l marks with no lock
    too_short: int = 0
    false_locks: list[float] = field(default_factory=list)
    seated_s: float = 0.0
    rearms: int = 0
    returns_while_away: int = 0
    watchdog_locks: int = 0


def parse_log(path: Path) -> LogData:
    truth, locks, watchdog, transitions = [], [], [], []
    frame_times = []
    with Path(path).open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            t = float(row["t"])
            if row["micro_db"]:
                frame_times.append(t)
            items = [e for e in row["event"].split(";") if e]
            is_watchdog = any(e.startswith("watchdog:") for e in items)
            for e in items:
                if e.startswith("ground_truth:"):
                    truth.append((t, e.split(":", 1)[1]))
                elif e.startswith("lock:"):
                    (watchdog if is_watchdog else locks).append(t)
                elif "->" in e and ":" not in e:
                    transitions.append((t, e))
    if not frame_times:
        raise ValueError(f"{path}: no frame rows")
    return LogData(Path(path), frame_times[0], frame_times[-1], sorted(truth), locks, watchdog,
                   transitions)


def analyze(log: LogData, max_latency_s: float) -> LogStats:
    stats = LogStats(log.path, watchdog_locks=len(log.watchdog_locks))
    marks = log.truth
    claimed: set[float] = set()

    # Departures: l mark -> first lock before the next r mark (or the end of the log).
    for i, (t_mark, kind) in enumerate(marks):
        if kind != "left":
            continue
        t_next = next((t for t, k in marks[i + 1:] if k == "returned"), log.t_end)
        lock = next((t for t in log.locks if t_mark <= t <= t_next and t not in claimed), None)
        if lock is not None:
            claimed.add(lock)
            stats.latencies.append(lock - t_mark)
        elif t_next - t_mark >= max_latency_s:
            stats.missed.append(t_mark)
        else:
            stats.too_short += 1

    # Seated intervals: start (or r) -> next l.
    seated_since: float | None = log.t_start
    seated: list[tuple[float, float]] = []
    for t, kind in marks:
        if kind == "left" and seated_since is not None:
            seated.append((seated_since, t))
            seated_since = None
        elif kind == "returned" and seated_since is None:
            seated_since = t
    if seated_since is not None:
        seated.append((seated_since, log.t_end))
    stats.seated_s = sum(b - a for a, b in seated)
    stats.false_locks = [t for t in log.locks if t not in claimed and any(a <= t <= b for a, b in seated)]

    # Re-arm after a return while Away.
    for i, (t_mark, kind) in enumerate(marks):
        if kind != "returned" or not _away_at(log, t_mark):
            continue
        stats.returns_while_away += 1
        t_next = next((t for t, k in marks[i + 1:] if k == "left"), log.t_end)
        if any(t_mark <= t <= t_next and e.endswith("->Present") for t, e in log.transitions):
            stats.rearms += 1
    return stats


def _away_at(log: LogData, t: float) -> bool:
    state_change = [e for tt, e in log.transitions if tt <= t]
    return bool(state_change) and state_change[-1].endswith("->Away")


def expand(paths: list[Path]) -> list[Path]:
    out = []
    for p in paths:
        out.extend(sorted(p.glob("*.csv")) if p.is_dir() else [p])
    return out


def report(all_stats: list[LogStats], target_median: float, target_max: float,
           target_false_per_hour: float) -> tuple[str, bool]:
    lines = [f"{'log':32s} {'departures':>10s} {'median':>7s} {'max':>6s} {'missed':>6s} "
             f"{'false':>5s} {'seated':>8s} {'re-arm':>7s} {'watchdog':>8s}"]
    for s in all_stats:
        lines.append(f"{s.path.name:32s} {len(s.latencies) + len(s.missed):10d} "
                     f"{_fmt(statistics.median(s.latencies) if s.latencies else None):>7s} "
                     f"{_fmt(max(s.latencies) if s.latencies else None):>6s} {len(s.missed):6d} "
                     f"{len(s.false_locks):5d} {s.seated_s / 60:7.1f}m "
                     f"{s.rearms:3d}/{s.returns_while_away:<3d} {s.watchdog_locks:8d}")

    latencies = [x for s in all_stats for x in s.latencies]
    missed = sum(len(s.missed) for s in all_stats)
    too_short = sum(s.too_short for s in all_stats)
    false_locks = sum(len(s.false_locks) for s in all_stats)
    seated_h = sum(s.seated_s for s in all_stats) / 3600
    rearms = sum(s.rearms for s in all_stats)
    returns = sum(s.returns_while_away for s in all_stats)
    median = statistics.median(latencies) if latencies else None
    worst = max(latencies) if latencies else None
    rate = false_locks / seated_h if seated_h > 0 else None

    checks = [
        ("Median lock latency", _fmt(median), f"<= {target_median:g} s",
         median is not None and median <= target_median),
        ("Max lock latency", _fmt(worst), f"<= {target_max:g} s", worst is not None and worst <= target_max),
        ("Missed departures", str(missed), "0", missed == 0),
        ("False locks per seated hour",
         "n/a" if rate is None else f"{rate:.2f} ({false_locks} in {seated_h * 60:.0f} min)",
         f"<= {target_false_per_hour:g}", rate is not None and rate <= target_false_per_hour),
        ("Re-armed after return", f"{rearms}/{returns}", "all", rearms == returns),
    ]
    lines += ["", f"Overall: {len(latencies) + missed} departures"
              + (f" ({too_short} more too short to tell)" if too_short else ""), ""]
    lines.append(f"{'':30s} {'result':>24s}  {'target':>8s}")
    for name, value, target, ok in checks:
        lines.append(f"{name:30s} {value:>24s}  {target:>8s}  {'PASS' if ok else 'FAIL'}")
    return "\n".join(lines), all(ok for *_, ok in checks)


def _fmt(x: float | None) -> str:
    return "-" if x is None else f"{x:.1f} s"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("logs", nargs="+", type=Path, help="CSV log files or folders of them")
    parser.add_argument("--max-latency", type=float, default=15.0,
                        help="a departure with no lock this long after the l mark is missed (default 15 s)")
    parser.add_argument("--target-median", type=float, default=5.0)
    parser.add_argument("--target-false-per-hour", type=float, default=1.0)
    args = parser.parse_args(argv)

    paths = expand(args.logs)
    if not paths:
        print("No .csv logs found.", file=sys.stderr)
        return 2
    try:
        stats = [analyze(parse_log(p), args.max_latency) for p in paths]
    except (OSError, ValueError, KeyError) as exc:
        print(f"Cannot read log: {exc}", file=sys.stderr)
        return 2
    text, ok = report(stats, args.target_median, args.max_latency, args.target_false_per_hour)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
