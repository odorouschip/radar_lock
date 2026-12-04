"""Plot a recording: motion vs range over time, the three features, and the state.

    python scripts/plot_recording.py recordings/walkaway_20261203-141500.npz
    python scripts/plot_recording.py recordings/walkaway_X.npz --calibration calibration.toml --show
    python scripts/plot_recording.py --simulate walkaway

Writes a PNG next to the recording (or --out). Panels share the time axis:
1. Motion map: each range bin's power after removing its mean over the micro
   window (dB), with the seat zone marked. Use it to tune seat_min_m/seat_max_m.
2-4. Macro-motion, micro-motion and breathing, each with its threshold(s).
5. State (Present / Checking / Away) with lock markers.
Ground-truth l / r marks are drawn on every panel.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import numpy as np  # noqa: E402

from autolock.calibrate import load_calibration  # noqa: E402
from autolock.config import DEFAULT_CONFIG_PATH, Config, load_config  # noqa: E402
from autolock.processing import Processor  # noqa: E402
from autolock.radar import Frame, ReplaySource  # noqa: E402
from autolock.simulate import SCENARIOS, SimulatedSource, ground_truth  # noqa: E402
from autolock.state_machine import PresenceStateMachine, State, classify  # noqa: E402

# Chart colors (light surface): one series hue, gray text inks, one-hue blue ramp for the map.
SURFACE = "#ffffff"
TEXT = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#e5e5e5"
SERIES = "#257de0"
BLUE_RAMP = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]
STATE_LEVEL = {State.PRESENT: 0, State.CHECKING: 1, State.AWAY: 2}


@dataclass
class Trace:
    t: np.ndarray
    macro: np.ndarray
    micro: np.ndarray
    breathing: np.ndarray
    state: np.ndarray  # 0 Present, 1 Checking, 2 Away
    motion_db: np.ndarray  # (frames, range bins)
    ranges_m: np.ndarray
    locks: list[float]


def trace_frames(frames: Iterable[Frame], cfg: Config) -> Trace:
    """Run the full pipeline and keep everything the plot needs."""
    proc = Processor(cfg)
    window = deque(maxlen=max(2, round(cfg.processing.micro_window_s * cfg.radar.frame_rate_hz)))
    rows, motion, locks = [], [], []
    machine = None
    t0 = None
    for frame in frames:
        if t0 is None:
            t0 = frame.timestamp
            machine = PresenceStateMachine(cfg.timing, start_time=frame.timestamp)
        f = proc.process(frame)
        tr = machine.update(frame.timestamp, *classify(f, cfg.thresholds))
        if tr and tr.lock:
            locks.append(frame.timestamp - t0)
        window.append(proc.range_profile(frame.data).mean(axis=1))  # (rx, bins)
        hist = np.asarray(window)
        power = (np.abs(hist[-1] - hist.mean(axis=0)) ** 2).mean(axis=0)
        motion.append(10 * np.log10(np.maximum(power, 1e-30)))
        rows.append((frame.timestamp - t0, f.macro_db, f.micro_db, f.breathing_db,
                     STATE_LEVEL[machine.state]))
    if not rows:
        raise ValueError("no frames")
    t, macro, micro, breathing, state = map(np.array, zip(*rows))
    return Trace(t, macro, micro, breathing, state, np.array(motion), proc.ranges_m, locks)


def plot(trace: Trace, cfg: Config, title: str, truth: list[tuple[float, str]],
         thresholds_from: str):
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap

    th, p = cfg.thresholds, cfg.processing
    plt.rcParams.update({"font.size": 9, "axes.edgecolor": GRID, "axes.labelcolor": TEXT_SECONDARY,
                         "xtick.color": TEXT_SECONDARY, "ytick.color": TEXT_SECONDARY,
                         "text.color": TEXT, "axes.titlecolor": TEXT, "figure.facecolor": SURFACE,
                         "axes.facecolor": SURFACE})
    fig, axes = plt.subplots(5, 1, sharex=True, figsize=(12, 11),
                             gridspec_kw={"height_ratios": [3, 1.3, 1.3, 1.3, 0.9]})
    fig.suptitle(title, x=0.01, ha="left", fontsize=11)
    fig.text(0.01, 0.955, f"Thresholds: {thresholds_from}", fontsize=8, color=TEXT_SECONDARY)
    x_end = float(trace.t[-1]) if trace.t.size else 1.0

    # 1. Motion map.
    ax = axes[0]
    motion = trace.motion_db[:, 1:]  # bin 0 is DC, not a reflector
    lo, hi = np.percentile(motion, [5, 99.5])
    cmap = LinearSegmentedColormap.from_list("blue_ramp", BLUE_RAMP)
    half_bin = 0.5 * (trace.ranges_m[1] - trace.ranges_m[0])
    image = ax.imshow(motion.T, origin="lower", aspect="auto", cmap=cmap, vmin=lo, vmax=hi,
                      extent=(0, x_end, trace.ranges_m[1] - half_bin, trace.ranges_m[-1] + half_bin),
                      interpolation="nearest")
    for y in (p.seat_min_m, p.seat_max_m):
        ax.axhline(y, color=TEXT, lw=1, ls="--")
    ax.text(0, p.seat_max_m, f" seat zone {p.seat_min_m:g}-{p.seat_max_m:g} m ", ha="left", va="bottom",
            fontsize=8, color=TEXT, bbox={"facecolor": SURFACE, "edgecolor": "none", "pad": 1, "alpha": 0.85})
    ax.set_ylabel("range (m)")
    ax.set_title("Motion by range (power after removing each bin's 2 s mean)", loc="left", fontsize=9)

    # 2-4. Features with thresholds (direct labels, no legend: one series per panel).
    feature_panels = [
        (axes[1], trace.macro, "Macro-motion: Doppler energy above "
                               f"{p.macro_min_speed_mps:g} m/s (dB)", [(th.macro_db, "burst")]),
        (axes[2], trace.micro, "Micro-motion: seat-zone variance (dB)",
         [(th.micro_db, "presence"), (th.micro_floor_db, "noise floor")]),
        (axes[3], trace.breathing, "Breathing: in-band chest displacement power (dB re 1 mm²)",
         [(th.breathing_db, "breathing")]),
    ]
    for ax, values, name, lines in feature_panels:
        ax.plot(trace.t, values, color=SERIES, lw=1.2)
        for i, (level, label) in enumerate(lines):
            ax.axhline(level, color=TEXT_SECONDARY, lw=1, ls="--")
            ax.text(x_end, level, f" {label} {level:g} dB ", ha="right", va="bottom" if i == 0 else "top",
                    fontsize=8, color=TEXT_SECONDARY)
        ax.set_title(name, loc="left", fontsize=9)
        finite = values[np.isfinite(values)]
        if finite.size:
            levels = [lv for lv, _ in lines]
            low = np.percentile(finite, 0.5)  # ignore start-up frames before the windows fill
            ax.set_ylim(min(low, *levels) - 8, max(np.percentile(finite, 99.9), *levels) + 8)

    # 5. State.
    ax = axes[4]
    ax.step(trace.t, trace.state, where="post", color=SERIES, lw=1.5)
    ax.set_yticks([0, 1, 2], ["Present", "Checking", "Away"])
    ax.set_ylim(-0.5, 2.6)
    ax.set_title("State", loc="left", fontsize=9)
    for t_lock in trace.locks:
        ax.plot([t_lock], [2], marker="v", ms=9, color=TEXT, zorder=3)
        ax.text(t_lock, 2.15, " lock", fontsize=8, color=TEXT, va="bottom")
    ax.set_xlabel("time (s)")
    ax.set_xlim(0, x_end)

    for ax in axes:
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        if ax is not axes[0]:
            ax.grid(True, color=GRID, lw=0.6)
            ax.set_axisbelow(True)
        for t_mark, kind in truth:
            ax.axvline(t_mark, color=TEXT, lw=1, ls=":")
    for t_mark, kind in truth:
        axes[0].text(t_mark, trace.ranges_m[-1], f" {kind}", fontsize=8, color=TEXT, va="top",
                     bbox={"facecolor": SURFACE, "edgecolor": "none", "pad": 1, "alpha": 0.8})
    fig.subplots_adjust(left=0.07, right=0.9, top=0.92, bottom=0.05, hspace=0.45)
    box = axes[0].get_position()
    cax = fig.add_axes((box.x1 + 0.01, box.y0, 0.012, box.height))
    bar = fig.colorbar(image, cax=cax)
    bar.set_label("motion power (dB)", color=TEXT_SECONDARY)
    bar.outline.set_visible(False)
    return fig


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("recording", nargs="?", type=Path, help="a .npz from scripts/record.py")
    source.add_argument("--simulate", choices=sorted(SCENARIOS), metavar="SCENARIO",
                        help="plot a simulated scenario instead")
    parser.add_argument("--out", type=Path, help="PNG to write (default: next to the recording)")
    parser.add_argument("--calibration", type=Path, help="use thresholds from a calibration file")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--show", action="store_true", help="also open an interactive window")
    args = parser.parse_args(argv)
    cfg = load_config(args.config)

    try:
        if args.simulate:
            scenario = SCENARIOS[args.simulate]
            frames = SimulatedSource(scenario, cfg.radar).frames()
            truth = ground_truth(scenario, cfg.processing.seat_max_m)
            title = f"Simulated scenario '{scenario.name}': {scenario.description}"
            out = args.out or REPO_ROOT / "recordings" / f"sim_{scenario.name}.png"
        else:
            replay = ReplaySource(args.recording)
            cfg = dataclasses.replace(cfg, radar=replay.radar)
            frames = replay.frames()
            truth = replay.recording.events
            title = f"{args.recording.name}  ({replay.recording.info.get('sensor', 'unknown sensor')})"
            out = args.out or args.recording.with_suffix(".png")
        thresholds_from = "config.toml"
        if args.calibration:
            cfg = dataclasses.replace(cfg, thresholds=load_calibration(args.calibration))
            thresholds_from = str(args.calibration)
        trace = trace_frames(frames, cfg)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Cannot plot: {exc}", file=sys.stderr)
        return 2

    if not args.show:
        import matplotlib

        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig = plot(trace, cfg, title, truth, thresholds_from)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=120)
    print(f"Saved {out}  ({trace.t[-1]:.1f} s, {len(trace.locks)} lock(s))")
    if args.show:
        plt.show()
    plt.close(fig)
    return 0


if __name__ == "__main__":
    sys.exit(main())
