"""Entry point: python -m autolock.run

    python -m autolock.run                       # live radar, dry-run (reuses calibration.toml)
    python -m autolock.run --calibrate           # calibrate again first (new chair, user or aim)
    python -m autolock.run --lock                # live radar, really locks
    python -m autolock.run --sleep               # live radar, locks and turns the screen off
    python -m autolock.run --lock --room COM5    # also watch the room while locked (ESP32 CSI)
    python -m autolock.run --replay recordings/walkaway_20261203-120000.npz
    python -m autolock.run --simulate walkaway   # synthetic data, no hardware

Dry-run is the default: on Away it prints WOULD LOCK and logs it. Only --lock
(lock) or --sleep (lock, then screen off) call the OS. During a live run, press l / r to log that the user
left / returned (ground truth for the evaluation) and q to quit.

Live runs reuse the saved calibration.toml. They calibrate (about 35 s) only
with --calibrate, or when no calibration has been saved yet.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from autolock.calibrate import (DEFAULT_CALIBRATION_PATH, CalibrationError, calibrate_stream,
                                format_calibration, load_calibration, save_calibration)
from autolock.config import DEFAULT_CONFIG_PATH, Config, load_config
from autolock.keys import HELP as KEYS_HELP
from autolock.keys import KEY_EVENTS, QUIT_KEY, KeyReader
from autolock.lock import lock_screen
from autolock.notify import NotifyResult, is_session_locked, notify
from autolock.logger import CsvLogger, default_log_path
from autolock.processing import Processor
from autolock.radar import FrameSource, LiveRadar, RadarError, ReplaySource
from autolock.room import RoomError, RoomMonitor, RoomWatcher, SerialCsiReader
from autolock.simulate import SCENARIOS, SimulatedSource, ground_truth
from autolock.state_machine import PresenceStateMachine, State, Transition, classify

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_DIR = REPO_ROOT / "logs"

EXIT_OK, EXIT_USAGE, EXIT_RADAR, EXIT_CALIBRATION, EXIT_ROOM = 0, 2, 3, 4, 5
ROOM_TITLE = "Radar auto-lock: movement while you were away"


@dataclass
class RunSummary:
    frames: int = 0
    duration_s: float = 0.0
    transitions: list[Transition] = field(default_factory=list)
    lock_times: list[float] = field(default_factory=list)
    truth: list[tuple[float, str]] = field(default_factory=list)
    radar_error: str | None = None  # set when the watchdog fired
    room_warnings: list[str] = field(default_factory=list)


class _RoomGuard:
    """Watches the room while locked and warns the user once they have unlocked."""

    def __init__(self, watcher: RoomWatcher, logger: CsvLogger, out: Callable[[str], None], dry_run: bool,
                 notifier: Callable[[str, str], NotifyResult], session_locked: Callable[[], bool | None]):
        self.watcher, self.logger, self.out, self.dry_run = watcher, logger, out, dry_run
        self.notifier, self.session_locked = notifier, session_locked
        self.pending: list[str] = []
        self.error_reported = False

    def step(self, ts: float, t: float, state: str, summary: RunSummary) -> None:
        """Every frame: read the sensor; deliver a queued warning once the user has unlocked."""
        self.watcher.poll()
        error = self.watcher.reader.error
        if error and not self.error_reported:
            self.error_reported = True
            self.out(f"  t={t:7.2f} s  ROOM SENSOR: {error}")
            self.logger.log_event(ts, state, f"room_error:{error}")
        if self.pending and (self.dry_run or self.session_locked() is not True):
            message = " ".join(self.pending)
            self.pending = []
            result = self.notifier(ROOM_TITLE, message)
            shown = "notification shown" if result.ok else f"notification failed: {result.detail}"
            self.out(f"  t={t:7.2f} s  ROOM WARNING: {message} ({shown})")
            self.logger.log_event(ts, state, f"room_warning:{message} notify:{result.method}:"
                                             f"{'ok' if result.ok else 'FAILED'}")
            summary.room_warnings.append(message)

    def on_transition(self, transition: Transition, ts: float, t: float) -> str:
        """Start watching on lock; collect the report when the user is back. Returns a log entry."""
        if transition.new is State.AWAY:
            self.watcher.start_watch()
            self.out(f"  t={t:7.2f} s  room: watching for movement while locked")
            return "room:watching"
        if transition.old is State.AWAY and transition.new is State.PRESENT:
            report = self.watcher.stop_watch()
            message = report.message()
            if message:
                self.pending.append(message)
                self.out(f"  t={t:7.2f} s  room: {len(report.episodes)} movement episode(s), "
                         f"{len(report.gaps)} gap(s) while away; warning after unlock")
            elif report.watched_s <= 0:
                cfg = self.watcher.monitor.cfg
                self.out(f"  t={t:7.2f} s  room: away too briefly to check (the first "
                         f"{cfg.ignore_after_lock_s:g} s and last {cfg.ignore_before_return_s:g} s are ignored)")
            else:
                self.out(f"  t={t:7.2f} s  room: no movement while away ({report.watched_s:.0f} s checked)")
            return f"room:report episodes={len(report.episodes)} gaps={len(report.gaps)} " \
                   f"checked_s={report.watched_s:.0f}"
        return ""


def run(source: FrameSource, cfg: Config, logger: CsvLogger, *, dry_run: bool = True,
        ground_truth_events: list[tuple[float, str]] | None = None, realtime: bool = False,
        fail_safe: bool = False, keys: KeyReader | None = None, verbose: bool = False,
        screen_off: bool = False, room: RoomWatcher | None = None,
        notifier: Callable[[str, str], NotifyResult] = notify,
        session_locked: Callable[[], bool | None] = is_session_locked,
        out: Callable[[str], None] = print) -> RunSummary:
    """Run the full pipeline over a frame source until it ends, q, or Ctrl+C.

    fail_safe: if the source raises RadarError (no frames within the watchdog
        timeout, or the radar fails), lock (or WOULD LOCK in dry-run) and stop.
    keys: read l / r / q key presses and log ground truth.
    room: watch the room with the ESP32 boards while locked, and warn the user
        after they unlock if something moved (see autolock/room.py).
    """
    processor = Processor(cfg)
    machine: PresenceStateMachine | None = None
    pending_truth = sorted(ground_truth_events or [])
    summary = RunSummary()
    t0 = wall0 = None
    last_ts, last_wall = 0.0, time.monotonic()
    next_status = 0.0
    guard = _RoomGuard(room, logger, out, dry_run, notifier, session_locked) if room else None

    def state() -> str:
        return machine.state.value if machine else State.PRESENT.value

    def mark_truth(t_abs: float, kind: str) -> None:
        out(f"  t={t_abs - (t0 or 0.0):7.2f} s  [ground truth] user {kind}")
        logger.log_event(t_abs, state(), f"ground_truth:{kind}")
        summary.truth.append((t_abs, kind))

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
            last_ts, last_wall = frame.timestamp, time.monotonic()
            t = frame.timestamp - t0

            while pending_truth and pending_truth[0][0] <= frame.timestamp:
                mark_truth(*pending_truth.pop(0))
            if keys is not None:
                pressed = keys.poll()
                for key in pressed:
                    if key in KEY_EVENTS:
                        mark_truth(frame.timestamp, KEY_EVENTS[key])
                if QUIT_KEY in pressed:
                    out("  stopped (q)")
                    break

            features = processor.process(frame)
            evidence, burst = classify(features, cfg.thresholds)
            transition = machine.update(frame.timestamp, evidence, burst)
            event = ""
            if transition:
                summary.transitions.append(transition)
                event = f"{transition.old.value}->{transition.new.value}"
                out(f"  t={t:7.2f} s  {transition.old.value} -> {transition.new.value}  ({transition.reason})")
                if transition.lock:
                    summary.lock_times.append(frame.timestamp)
                    event += ";" + _lock(dry_run, screen_off, t, out)
                if guard:
                    room_event = guard.on_transition(transition, frame.timestamp, t)
                    event += f";{room_event}" if room_event else ""
            if guard:
                guard.step(frame.timestamp, t, machine.state.value, summary)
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
    except RadarError as exc:
        if not fail_safe:
            raise
        summary.radar_error = str(exc)
        t_fail = last_ts + (time.monotonic() - last_wall)
        rel = t_fail - (t0 or t_fail)
        out(f"  t={rel:7.2f} s  WATCHDOG: {exc}. Locking as a fail-safe.")
        logger.log_event(t_fail, state(), f"watchdog:{exc};" + _lock(dry_run, screen_off, rel, out))
    finally:
        source.close()
        if room:
            room.close()
    return summary


def _lock(dry_run: bool, screen_off: bool, t: float, out: Callable[[str], None]) -> str:
    """Send the lock once; return the log entry for it."""
    result = lock_screen(dry_run=dry_run, screen_off=screen_off)
    out(f"  t={t:7.2f} s  {result.message}" if result.ok
        else f"  t={t:7.2f} s  LOCK FAILED via {result.method}: {result.message}")
    return f"lock:{result.method}:{'ok' if result.ok else 'FAILED'}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m autolock.run",
                                     description="Lock the computer when the user walks away (radar).")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--simulate", choices=sorted(SCENARIOS), metavar="SCENARIO",
                        help=f"run on synthetic data: {', '.join(sorted(SCENARIOS))}")
    source.add_argument("--replay", type=Path, metavar="FILE",
                        help="run on a recording made by scripts/record.py")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--lock", action="store_true",
                      help="really lock the computer (default: dry-run, prints WOULD LOCK)")
    mode.add_argument("--sleep", action="store_true",
                      help="really lock, then turn the screen off (display sleep: the PC keeps "
                           "running, so the radar can re-arm; mouse or keys wake the screen)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="config file")
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR, help="where CSV logs go")
    parser.add_argument("--realtime", action="store_true",
                        help="play simulated/replayed frames at their real rate instead of max speed")
    parser.add_argument("--seed", type=int, default=0, help="simulator random seed")
    parser.add_argument("--uuid", help="open the radar board with this UUID (default: first found)")
    parser.add_argument("--room", metavar="PORT",
                        help="watch the room while locked with the ESP32 receiver on this serial port "
                             "(e.g. COM5); warns after unlock if something moved")
    calibration = parser.add_mutually_exclusive_group()
    calibration.add_argument("--calibrate", action="store_true",
                             help="live run: calibrate now (about 35 s) and save it, even if a saved "
                                  "calibration exists")
    calibration.add_argument("--calibration", type=Path, metavar="FILE",
                             help="use thresholds from this saved calibration file")
    calibration.add_argument("--no-calibrate", action="store_true",
                             help="live run: use the config.toml thresholds, not the saved calibration")
    parser.add_argument("--save-calibration", type=Path, default=DEFAULT_CALIBRATION_PATH, metavar="FILE",
                        help="the live run's calibration file: reused when it exists, written by "
                             "--calibrate or the first run (default: calibration.toml)")
    parser.add_argument("-v", "--verbose", action="store_true", help="print features once per second")
    return parser


def calibration_time(path: Path) -> str | None:
    """When a calibration file was made, from its first comment line (None if unknown)."""
    try:
        with Path(path).open(encoding="utf-8") as f:
            first = f.readline()
    except OSError:
        return None
    prefix = "# Radar auto-lock calibration, "
    return first[len(prefix):].strip().replace("T", " ") if first.startswith(prefix) else None


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    truth: list[tuple[float, str]] = []
    live = False
    if args.room and (args.simulate or args.replay) and not args.realtime:
        print("--room watches the real room in real time: with --simulate or --replay, add --realtime.",
              file=sys.stderr)
        return EXIT_USAGE
    if args.calibrate and (args.simulate or args.replay):
        print("--calibrate measures the real seat: it only works on a live run. With --simulate or --replay, "
              "use --calibration FILE.", file=sys.stderr)
        return EXIT_USAGE

    if args.simulate:
        scenario = SCENARIOS[args.simulate]
        source: FrameSource = SimulatedSource(scenario, cfg.radar, seed=args.seed)
        truth = ground_truth(scenario, cfg.processing.seat_max_m)
        title = f"simulated scenario '{scenario.name}'. {scenario.description}"
    elif args.replay:
        try:
            source = ReplaySource(args.replay)
        except (OSError, ValueError, KeyError) as exc:
            print(f"Cannot read recording {args.replay}: {exc}", file=sys.stderr)
            return EXIT_USAGE
        cfg = dataclasses.replace(cfg, radar=source.radar)  # process with the settings it was recorded with
        truth = source.recording.events
        title = f"replay of {args.replay}"
    else:
        source = LiveRadar(cfg.radar, timeout_s=cfg.timing.watchdog_s, uuid=args.uuid)
        try:
            info = source.open()
        except RadarError as exc:
            print(f"Radar error: {exc}", file=sys.stderr)
            return EXIT_RADAR
        live = True
        title = (f"live radar ({info['sensor']}, board {info['board_uuid']}, SDK {info['sdk_version']}, "
                 f"range bins {info['range_resolution_m'] * 100:.2f} cm)")

    print(f"Radar auto-lock: {title}")
    thresholds_from = "config.toml"
    cal_file = args.calibration
    if cal_file is None and live and not (args.calibrate or args.no_calibrate):
        if args.save_calibration.exists():
            cal_file = args.save_calibration  # reuse the last live calibration
        else:
            print(f"\nNo saved calibration ({args.save_calibration}): calibrating now.")
    if cal_file is not None:
        try:
            cfg = dataclasses.replace(cfg, thresholds=load_calibration(cal_file))
        except (OSError, ValueError) as exc:
            hint = " (run with --calibrate to make a new one)" if live else ""
            print(f"Cannot read calibration {cal_file}: {exc}{hint}", file=sys.stderr)
            source.close()
            return EXIT_USAGE
        thresholds_from = str(cal_file)
        if live:
            made = calibration_time(cal_file)
            thresholds_from += (f" (calibrated {made})" if made else "") + "; recalibrate with --calibrate"
    elif live and not args.no_calibrate:
        print("\nCalibration: the seat must be empty first, then you sit down.")
        try:
            cal = calibrate_stream(source.frames(), cfg)
        except (CalibrationError, RadarError) as exc:
            source.close()
            print(f"Calibration failed: {exc}", file=sys.stderr)
            return EXIT_RADAR if isinstance(exc, RadarError) else EXIT_CALIBRATION
        print(format_calibration(cal, cfg.thresholds))
        saved = save_calibration(args.save_calibration, cal, "live radar, startup of autolock.run")
        cfg = dataclasses.replace(cfg, thresholds=cal.thresholds)
        thresholds_from = f"new calibration (saved to {saved}; reused by later runs)"

    log_path = default_log_path(args.log_dir)
    real_lock = args.lock or args.sleep
    if args.sleep:
        print("Mode: REAL LOCK + SCREEN OFF (--sleep)")
    elif args.lock:
        print("Mode: REAL LOCK (--lock)")
    else:
        print("Mode: dry run (prints WOULD LOCK; pass --lock or --sleep to really lock)")
    if live:
        print(f"Watchdog: locks if no radar frame arrives for {cfg.timing.watchdog_s:.0f} s.")
        print(KEYS_HELP + "   (Ctrl+C also stops)")
    room = None
    if args.room:
        room = RoomWatcher(SerialCsiReader(args.room, cfg.room.baud), RoomMonitor(cfg.room))
        try:
            room.reader.start()
        except RoomError as exc:
            source.close()
            print(f"Room sensor error: {exc}", file=sys.stderr)
            return EXIT_ROOM
        print(f"Room sensor: {args.room}. While locked it watches for movement and warns after you unlock.")
    print(f"Thresholds: {thresholds_from}")
    print(f"Log:  {log_path}\n")

    with CsvLogger(log_path) as logger:
        logger.log_event(0.0, State.PRESENT.value, f"start:{datetime.now().isoformat(timespec='seconds')}")
        logger.log_event(0.0, State.PRESENT.value, "thresholds:" + ";".join(
            f"{k}={v}" for k, v in dataclasses.asdict(cfg.thresholds).items()))
        if live:
            with KeyReader() as keys:
                summary = run(source, cfg, logger, dry_run=not real_lock, fail_safe=True, keys=keys,
                              verbose=args.verbose, screen_off=args.sleep, room=room)
        else:
            summary = run(source, cfg, logger, dry_run=not real_lock, ground_truth_events=truth,
                          realtime=args.realtime, verbose=args.verbose, screen_off=args.sleep, room=room)

    _print_summary(summary)
    if summary.radar_error:
        print(f"\nStopped: the radar failed ({summary.radar_error}).", file=sys.stderr)
        return EXIT_RADAR
    return EXIT_OK


def _print_summary(summary: RunSummary) -> None:
    print(f"\nSummary: {summary.frames} frames ({summary.duration_s:.1f} s), "
          f"{len(summary.lock_times)} lock(s) from walk-aways.")
    left = [t for t, kind in summary.truth if kind == "left"]
    for lock_t in summary.lock_times:
        before = [t for t in left if t <= lock_t]
        if before:
            print(f"  Lock latency: {lock_t - before[-1]:.1f} s after the user left.")
        else:
            print("  Lock with no 'left' mark before it (runs start in Present).")
    if summary.room_warnings:
        print(f"  Room warnings: {len(summary.room_warnings)}")
    final = summary.transitions[-1].new if summary.transitions else State.PRESENT
    print(f"  Final state: {final.value}")


if __name__ == "__main__":
    sys.exit(main())
