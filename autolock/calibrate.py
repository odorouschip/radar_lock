"""Startup calibration: empty seat, then seated user -> per-user thresholds.

    python -m autolock.calibrate                         # live radar, guided
    python -m autolock.calibrate --empty recordings/empty_seat_X.npz --seated recordings/seated_still_Y.npz
    python -m autolock.calibrate --simulate              # synthetic 'arrive' scenario

The result is written to calibration.toml (git-ignored) and can be reused with
python -m autolock.run --calibration calibration.toml.

How thresholds are set from the two segments (margins in [calibration]):
- micro_floor_db: empty-seat micro-motion (99th percentile) + floor_margin_db.
- micro_db: micro_fraction of the way (in dB) from empty (99th pct) to seated
  (5th pct) micro-motion, and never below the floor. Above halfway, so that a
  person standing just outside the seat zone does not count as the user. If
  seated is not at least min_separation_db above empty, calibration fails: the
  radar cannot tell the two apart (check the aim and the seat zone).
- macro_db: typical seated macro-motion (macro_percentile) or the empty seat's
  99th percentile, whichever is larger, + macro_margin_db. Based on typical, not
  peak, movement so a stand-up always clears it. A rare fidget may cross it;
  that is harmless, since a burst only shortens the wait once presence is gone.
- breathing_db: halfway between empty (99th pct) and seated (5th pct) breathing
  power when both were measured and are min_separation_db apart; otherwise the
  config.toml value is kept.
"""

from __future__ import annotations

import argparse
import dataclasses
import math
import sys
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Iterator

import numpy as np

from autolock.config import DEFAULT_CONFIG_PATH, Config, Thresholds, build_section, load_config
from autolock.processing import Features, Processor
from autolock.radar import Frame, LiveRadar, RadarError, ReplaySource

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CALIBRATION_PATH = REPO_ROOT / "calibration.toml"
MIN_BREATHING_VALUES = 10  # frames with a breathing value needed to calibrate breathing_db


class CalibrationError(RuntimeError):
    """The two segments could not be told apart."""


@dataclass(frozen=True)
class Calibration:
    thresholds: Thresholds
    measured: dict[str, float]  # levels seen during calibration, dB
    notes: list[str]


def _pct(values: Iterable[float], q: float) -> float:
    arr = np.array([v for v in values if not math.isnan(v)], dtype=float)
    return float(np.percentile(arr, q)) if arr.size else math.nan


def calibrate(empty: list[Features], seated: list[Features], cfg: Config) -> Calibration:
    """Thresholds from features measured with the seat empty and with the user seated."""
    if not empty or not seated:
        raise CalibrationError("calibration needs both an empty-seat and a seated segment")
    c, base = cfg.calibration, cfg.thresholds
    m = {
        "empty_micro_db": _pct((f.micro_db for f in empty), 99),
        "seated_micro_db": _pct((f.micro_db for f in seated), 5),
        "empty_macro_db": _pct((f.macro_db for f in empty), 99),
        "seated_macro_db": _pct((f.macro_db for f in seated), c.macro_percentile),
        "empty_breathing_db": _pct((f.breathing_db for f in empty), 99),
        "seated_breathing_db": _pct((f.breathing_db for f in seated), 5),
    }
    separation = m["seated_micro_db"] - m["empty_micro_db"]
    if not separation >= c.min_separation_db:
        raise CalibrationError(
            f"seated micro-motion ({m['seated_micro_db']:.1f} dB) is only {separation:.1f} dB above the "
            f"empty seat ({m['empty_micro_db']:.1f} dB); need {c.min_separation_db:.0f} dB. Check that the "
            "radar is aimed at the chest, that the seat was really empty, and the seat zone in config.toml.")

    notes = []
    micro_floor = m["empty_micro_db"] + c.floor_margin_db
    micro = max(m["empty_micro_db"] + c.micro_fraction * separation, micro_floor)
    macro = max(m["empty_macro_db"], m["seated_macro_db"]) + c.macro_margin_db

    n_empty = sum(not math.isnan(f.breathing_db) for f in empty)
    n_seated = sum(not math.isnan(f.breathing_db) for f in seated)
    breathing_gap = m["seated_breathing_db"] - m["empty_breathing_db"]
    if min(n_empty, n_seated) >= MIN_BREATHING_VALUES and breathing_gap >= c.min_separation_db:
        breathing = 0.5 * (m["empty_breathing_db"] + m["seated_breathing_db"])
    else:
        breathing = base.breathing_db
        notes.append(f"breathing_db kept at {base.breathing_db:.1f} dB from config.toml "
                     f"(not enough breathing data or separation: {breathing_gap:.1f} dB)")

    thresholds = Thresholds(macro_db=round(macro, 1), micro_db=round(micro, 1),
                            micro_floor_db=round(micro_floor, 1), breathing_db=round(breathing, 1))
    return Calibration(thresholds, {k: round(v, 1) for k, v in m.items()}, notes)


def calibrate_stream(frames: Iterator[Frame], cfg: Config,
                     out: Callable[[str], None] = print) -> Calibration:
    """Guided calibration on a live (or simulated) stream: empty seat, then seated."""
    c = cfg.calibration
    phases = [
        ("prepare", c.prepare_s, "Leave the seat EMPTY and step at least 2 m away."),
        ("empty", c.empty_s, f"Measuring the empty seat for {c.empty_s:.0f} s..."),
        ("prepare", c.seated_prepare_s, "Now SIT DOWN normally in front of the laptop and settle in."),
        ("seated", c.seated_s, f"Measuring you seated for {c.seated_s:.0f} s. Sit normally..."),
    ]
    ends = np.cumsum([d for _, d, _ in phases])
    processor = Processor(cfg)
    collected: dict[str, list[Features]] = {"empty": [], "seated": []}
    t0 = None
    phase_index = -1
    next_count = 0.0
    for frame in frames:
        if t0 is None:
            t0 = frame.timestamp
        t = frame.timestamp - t0
        features = processor.process(frame)
        i = int(np.searchsorted(ends, t, side="right"))
        if i >= len(phases):
            break
        name, duration, message = phases[i]
        if i != phase_index:
            phase_index = i
            out(f"  {message}")
            next_count = t + 1.0
        if name == "prepare" and t >= next_count:
            remaining = math.ceil(ends[i] - t)
            if remaining > 0:
                out(f"    {remaining}...")
            next_count += 1.0
        if name in collected:
            collected[name].append(features)
    else:
        raise CalibrationError("the frame source ended before calibration finished")
    out("  Calibration measurements done.")
    return calibrate(collected["empty"], collected["seated"], cfg)


def features_of_recording(path: Path, cfg: Config) -> tuple[list[Features], Config]:
    """Features of a recording, skipping the first prepare_s while windows fill."""
    source = ReplaySource(path)
    cfg = dataclasses.replace(cfg, radar=source.radar)
    processor = Processor(cfg)
    feats = [processor.process(f) for f in source.frames()]
    return [f for f in feats if f.t >= cfg.calibration.prepare_s], cfg


def save_calibration(path: Path, cal: Calibration, source: str) -> Path:
    path = Path(path)
    lines = [f"# Radar auto-lock calibration, {datetime.now().isoformat(timespec='seconds')}",
             f"# Source: {source}", "", "[thresholds]"]
    lines += [f"{k} = {v}" for k, v in dataclasses.asdict(cal.thresholds).items()]
    lines += ["", "[measured]"]
    lines += [f"{k} = {'nan' if math.isnan(v) else v}" for k, v in cal.measured.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def load_calibration(path: Path) -> Thresholds:
    """The [thresholds] table of a calibration file."""
    with Path(path).open("rb") as f:
        data = tomllib.load(f)
    return build_section(Thresholds, "thresholds", data.get("thresholds", {}))


def format_calibration(cal: Calibration, base: Thresholds) -> str:
    lines = ["Measured (dB):"]
    lines += [f"  {k:22s} {v:7.1f}" for k, v in cal.measured.items()]
    lines.append("Thresholds (dB):          calibrated   config.toml")
    for k, v in dataclasses.asdict(cal.thresholds).items():
        lines.append(f"  {k:22s} {v:10.1f}   {getattr(base, k):10.1f}")
    lines += [f"Note: {n}" for n in cal.notes]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m autolock.calibrate",
                                     description="Measure empty seat and seated user; write thresholds.")
    parser.add_argument("--empty", type=Path, help="empty-seat recording (with --seated)")
    parser.add_argument("--seated", type=Path, help="seated recording (with --empty)")
    parser.add_argument("--simulate", action="store_true", help="use the simulator's 'arrive' scenario")
    parser.add_argument("--out", type=Path, default=DEFAULT_CALIBRATION_PATH, help="calibration file to write")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--uuid", help="open the radar board with this UUID")
    args = parser.parse_args(argv)
    cfg = load_config(args.config)

    try:
        if args.empty or args.seated:
            if not (args.empty and args.seated):
                parser.error("--empty and --seated go together")
            empty, cfg_rec = features_of_recording(args.empty, cfg)
            seated, _ = features_of_recording(args.seated, cfg)
            cal = calibrate(empty, seated, cfg_rec)
            source = f"recordings {args.empty} + {args.seated}"
        elif args.simulate:
            from autolock.simulate import SimulatedSource

            cal = calibrate_stream(SimulatedSource("arrive", cfg.radar).frames(), cfg)
            source = "simulator scenario 'arrive'"
        else:
            with LiveRadar(cfg.radar, timeout_s=cfg.timing.watchdog_s, uuid=args.uuid) as radar:
                cal = calibrate_stream(radar.frames(), cfg)
            source = "live radar"
    except (CalibrationError, RadarError) as exc:
        print(f"Calibration failed: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError) as exc:
        print(f"Cannot read recording: {exc}", file=sys.stderr)
        return 2

    print(format_calibration(cal, cfg.thresholds))
    print(f"Saved to {save_calibration(args.out, cal, source)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
