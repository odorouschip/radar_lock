"""Entry point: python -m autolock.run

    python -m autolock.run --simulate walkaway   # synthetic data, dry-run
    python -m autolock.run --simulate walkaway --realtime
    python -m autolock.run --lock ...            # really lock the computer

Dry-run is the default: on Away it prints WOULD LOCK and logs it. Only --lock
calls the OS lock command.
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from autolock.config import DEFAULT_CONFIG_PATH, Config, load_config
from autolock.lock import lock_screen
from autolock.logger import CsvLogger, default_log_path
from autolock.processing import Processor
from autolock.radar import FrameSource
from autolock.simulate import SCENARIOS, SimulatedSource, ground_truth
from autolock.state_machine import PresenceStateMachine, State, Transition, classify

DEFAULT_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"


@dataclass
class RunSummary:
    frames: int = 0
    duration_s: float = 0.0
    transitions: list[Transition] = field(default_factory=list)
    lock_times: list[float] = field(default_factory=list)


def run(source: FrameSource, cfg: Config, logger: CsvLogger, *, dry_run: bool = True,
        ground_truth_events: list[tuple[float, str]] | None = None, realtime: bool = False,
        verbose: bool = False, out: Callable[[str], None] = print) -> RunSummary:
    """Run the full pipeline over a frame source until it ends (or Ctrl+C)."""
    processor = Processor(cfg)
    machine: PresenceStateMachine | None = None
    pending_truth = sorted(ground_truth_events or [])
    summary = RunSummary()
    t0 = wall0 = None
    next_status = 0.0

    try:
        for frame in source.frames():
            if t0 is None:
                t0, wall0 = frame.timestamp, time.monotonic()
                machine = PresenceStateMachine(cfg.timing, start_time=frame.timestamp)
                out(f"  t={0.0:7.2f} s  start in {machine.state.value}")
            if realtime:
                delay = (frame.timestamp - t0) - (time.monotonic() - wall0)
                if delay > 0:
                    time.sleep(delay)

            t = frame.timestamp - t0
            while pending_truth and pending_truth[0][0] <= frame.timestamp:
                truth_t, kind = pending_truth.pop(0)
                where = "left" if kind == "left" else "returned to"
                out(f"  t={truth_t - t0:7.2f} s  [ground truth] user {where} the seat zone")
                logger.log_event(truth_t, machine.state.value, f"ground_truth:{kind}")

            features = processor.process(frame)
            evidence, burst = classify(features, cfg.thresholds)
            transition = machine.update(frame.timestamp, evidence, burst)
            event = ""
            if transition:
                summary.transitions.append(transition)
                event = f"{transition.old.value}->{transition.new.value}"
                out(f"  t={t:7.2f} s  {transition.old.value} -> {transition.new.value}  ({transition.reason})")
                if transition.lock:
                    result = lock_screen(dry_run=dry_run)
                    summary.lock_times.append(frame.timestamp)
                    event += f";lock:{result.method}:{'ok' if result.ok else 'FAILED'}"
                    out(f"  t={t:7.2f} s  {result.message}" if result.ok
                        else f"  t={t:7.2f} s  LOCK FAILED via {result.method}: {result.message}")
            logger.log_frame(features, evidence, burst, machine.state.value, event)

            if verbose and t >= next_status:
                next_status += 1.0
                out(f"  t={t:7.2f} s    macro {features.macro_db:6.1f}  micro {features.micro_db:6.1f}  "
                    f"breathing {features.breathing_db:6.1f} dB  evidence={int(evidence)} "
                    f"burst={int(burst)}  {machine.state.value}")
            summary.frames += 1
            summary.duration_s = t
    except KeyboardInterrupt:
        out("  stopped (Ctrl+C)")
    finally:
        source.close()
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m autolock.run",
                                     description="Lock the computer when the user walks away (radar).")
    parser.add_argument("--simulate", choices=sorted(SCENARIOS), metavar="SCENARIO",
                        help=f"run on synthetic data: {', '.join(sorted(SCENARIOS))}")
    parser.add_argument("--lock", action="store_true",
                        help="really lock the computer (default: dry-run, prints WOULD LOCK)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="config file")
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR, help="where CSV logs go")
    parser.add_argument("--realtime", action="store_true",
                        help="pace simulated frames at the radar frame rate instead of max speed")
    parser.add_argument("--seed", type=int, default=0, help="simulator random seed")
    parser.add_argument("-v", "--verbose", action="store_true", help="print features once per second")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)

    if args.simulate is None:
        print("Live radar input is not implemented yet (build step 3).\n"
              "Run on synthetic data instead, e.g.:  python -m autolock.run --simulate walkaway",
              file=sys.stderr)
        return 2

    scenario = SCENARIOS[args.simulate]
    source = SimulatedSource(scenario, cfg.radar, seed=args.seed)
    truth = ground_truth(scenario, cfg.processing.seat_max_m)

    log_path = default_log_path(args.log_dir)
    print(f"Radar auto-lock: simulated scenario '{scenario.name}'. {scenario.description}")
    print("Mode: REAL LOCK (--lock)" if args.lock
          else "Mode: dry run (prints WOULD LOCK; pass --lock to really lock)")
    print(f"Log:  {log_path}\n")

    with CsvLogger(log_path) as logger:
        summary = run(source, cfg, logger, dry_run=not args.lock, ground_truth_events=truth,
                      realtime=args.realtime, verbose=args.verbose)

    print(f"\nSummary: {summary.frames} frames ({summary.duration_s:.1f} s), "
          f"{len(summary.lock_times)} lock(s).")
    left = [t for t, kind in truth if kind == "left"]
    for lock_t in summary.lock_times:
        before = [t for t in left if t <= lock_t]
        if before:
            print(f"  Lock latency: {lock_t - before[-1]:.1f} s after the user left the seat zone.")
        else:
            print(f"  Lock at t={lock_t:.1f} s with no departure before it (runs start in Present).")
    final = summary.transitions[-1].new if summary.transitions else State.PRESENT
    print(f"  Final state: {final.value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
