"""Plot how well a recording shows breathing, to compare radar placements quickly.

    python scripts/plot_breathing.py recordings/breathing_test_20261205-194351.npz
    python scripts/plot_breathing.py recordings/seated_still_X.npz --phases "still:5-60"
    python scripts/plot_breathing.py recordings/X.npz --range 0.2 1.0 --bins 6 --show

Record a test first (sit still in the normal spot, 20 s each: normal breathing,
big slow deep breaths, hold your breath):

    python scripts/record.py breathing_test --seconds 60

A clip labelled breathing_test is split into those three phases automatically.

For the range bins with the most motion, it draws the chest displacement derived
from the radar phase (displacement = wavelength * phase / 4 pi): raw in gray, the
breathing band (0.1-0.6 Hz) in blue. For each phase it prints and draws:
- size: RMS of the breathing-band displacement, mm
- regularity: autocorrelation peak for periods of 2-9 s of the displacement
  with slow drift (< 0.08 Hz) removed; 1 = perfectly periodic, about 0 = no
  rhythm. Reference values: simulated breathing with fidgeting 0.51-0.60;
  real empty chairs at most 0.34.
- rate: the strongest frequency in the breathing band, breaths per minute
"Breathing visible" is a rough rule: regularity >= 0.5. If breathing is really
seen, it should hold during normal and deep breathing and drop while holding.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import numpy as np  # noqa: E402
from scipy import signal  # noqa: E402

from autolock.config import DEFAULT_CONFIG_PATH, Config, load_config  # noqa: E402
from autolock.processing import Processor  # noqa: E402
from autolock.radar import ReplaySource  # noqa: E402

BAND_HZ = (0.1, 0.6)  # 6-36 breaths per minute
PERIOD_S = (2.0, 9.0)  # periods searched by the regularity score
DRIFT_HZ = 0.08  # slower movement (posture drift) is removed before scoring regularity
MIN_CYCLES = 1.5  # a phase must hold this many of the longest period to be scored
VISIBLE_REGULARITY = 0.5
BREATHING_TEST_PHASES = [("normal", 0.0, 20.0), ("deep", 20.0, 40.0), ("hold", 40.0, 60.0)]
PHASE_EDGE_S = 1.0  # ignore this much at the start of each phase (switching over)

# Chart colors (light surface), as in plot_recording.py.
SURFACE, TEXT, TEXT_SECONDARY, GRID = "#ffffff", "#191919", "#666666", "#e5e5e5"
SERIES, RAW = "#257de0", "#b3b3b3"
BLUE_RAMP = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]


@dataclass(frozen=True)
class PhaseScore:
    name: str
    size_mm: float
    regularity: float
    rate_per_min: float

    @property
    def visible(self) -> bool:
        return self.regularity >= VISIBLE_REGULARITY


@dataclass
class BinTrace:
    rx: int
    range_m: float
    displacement_mm: np.ndarray  # detrended, raw
    breathing_mm: np.ndarray  # band-passed
    scores: list[PhaseScore]


def displacement_mm(z: np.ndarray, wavelength_m: float) -> np.ndarray:
    """Displacement from the phase of one bin's slow-time signal, static part removed."""
    phase = np.unwrap(np.angle(z - z.mean()))
    return signal.detrend(phase) * wavelength_m / (4 * np.pi) * 1000.0


def bandpass(d: np.ndarray, fs: float) -> np.ndarray:
    sos = signal.butter(2, BAND_HZ, btype="bandpass", fs=fs, output="sos")
    return signal.sosfiltfilt(sos, d)


def score(d: np.ndarray, fs: float, name: str) -> PhaseScore:
    """Size, regularity and rate of one phase of a displacement trace."""
    seg = signal.detrend(d)
    breathing = bandpass(seg, fs)
    no_drift = signal.sosfiltfilt(signal.butter(2, DRIFT_HZ, btype="highpass", fs=fs, output="sos"), seg)
    a = np.correlate(no_drift, no_drift, "full")[len(seg) - 1:]
    a = a / (a[0] + 1e-12)
    lo, hi = int(PERIOD_S[0] * fs), min(int(PERIOD_S[1] * fs), len(a) - 1)
    peaks = signal.find_peaks(a[lo:hi])[0] if hi > lo else np.array([], dtype=int)
    regularity = float(a[lo:hi][peaks].max()) if peaks.size else 0.0
    f, p = signal.welch(seg, fs=fs, nperseg=len(seg))
    band = (f >= BAND_HZ[0]) & (f <= BAND_HZ[1])
    rate = float(f[band][p[band].argmax()] * 60) if band.any() else float("nan")
    return PhaseScore(name, float(breathing.std()), regularity, rate)


def parse_phases(text: str) -> list[tuple[str, float, float]]:
    """'normal:0-20,deep:20-40' -> [('normal', 0, 20), ('deep', 20, 40)]."""
    phases = []
    for part in text.split(","):
        name, span = part.split(":")
        t0, t1 = span.split("-")
        phases.append((name.strip(), float(t0), float(t1)))
    return phases


def analyse(source: ReplaySource, cfg: Config, phases: list[tuple[str, float, float]],
            range_m: tuple[float, float], n_bins: int) -> tuple[list[BinTrace], np.ndarray, np.ndarray, np.ndarray]:
    """Breathing traces and per-phase scores for the n_bins most-moving bins in range_m."""
    proc = Processor(cfg)
    x = np.array([proc.range_profile(f.data).mean(axis=1) for f in source.frames()])  # (n, rx, bins)
    ts = source.recording.timestamps
    fs = 1.0 / float(np.median(np.diff(ts)))
    ranges = proc.ranges_m
    candidates = np.flatnonzero((ranges >= range_m[0]) & (ranges <= range_m[1]))
    if candidates.size == 0:
        raise ValueError(f"no range bins between {range_m[0]} and {range_m[1]} m")
    motion = np.abs(x[:, :, candidates] - x[:, :, candidates].mean(axis=0)) ** 2  # (n, rx, cand)
    strength = motion.mean(axis=0)  # (rx, cand)
    order = np.dstack(np.unravel_index(np.argsort(-strength, axis=None), strength.shape))[0][:n_bins]

    traces = []
    for rx, ci in order:
        b = candidates[ci]
        d = displacement_mm(x[:, rx, b], cfg.radar.wavelength_m)
        scores = []
        for name, t0, t1 in phases:
            m = (ts >= t0 + PHASE_EDGE_S) & (ts < t1)
            if m.sum() >= MIN_CYCLES * PERIOD_S[1] * fs:
                scores.append(score(d[m], fs, name))
        traces.append(BinTrace(int(rx), float(ranges[b]), d, bandpass(d, fs), scores))

    # Motion map for the top panel: power after removing a sliding ~2 s mean.
    win = max(2, round(cfg.processing.micro_window_s * fs))
    csum = np.cumsum(np.concatenate([np.zeros((1,) + x.shape[1:], x.dtype), x]), axis=0)
    idx = np.arange(len(x))
    start = np.maximum(0, idx - win + 1)
    mean = (csum[idx + 1] - csum[start]) / (idx + 1 - start)[:, None, None]
    motion_db = 10 * np.log10((np.abs(x - mean) ** 2).mean(axis=1) + 1e-30)
    return traces, ts, ranges, motion_db


def plot(traces: list[BinTrace], ts: np.ndarray, ranges: np.ndarray, motion_db: np.ndarray,
         phases: list[tuple[str, float, float]], range_m: tuple[float, float], title: str):
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap

    plt.rcParams.update({"font.size": 9, "axes.edgecolor": GRID, "axes.labelcolor": TEXT_SECONDARY,
                         "xtick.color": TEXT_SECONDARY, "ytick.color": TEXT_SECONDARY,
                         "text.color": TEXT, "axes.titlecolor": TEXT, "figure.facecolor": SURFACE,
                         "axes.facecolor": SURFACE})
    n = len(traces)
    fig, axes = plt.subplots(n + 1, 1, sharex=True, figsize=(12, 2.4 * n + 3.2),
                             gridspec_kw={"height_ratios": [2.2] + [1.6] * n})
    fig.suptitle(title, x=0.01, ha="left", fontsize=11)
    t_end = float(ts[-1])

    ax = axes[0]
    m = motion_db[:, 1:]
    lo, hi = np.percentile(m, [5, 99.5])
    half = 0.5 * (ranges[1] - ranges[0])
    ax.imshow(m.T, origin="lower", aspect="auto", interpolation="nearest",
              cmap=LinearSegmentedColormap.from_list("blue_ramp", BLUE_RAMP), vmin=lo, vmax=hi,
              extent=(0, t_end, ranges[1] - half, ranges[-1] + half))
    for y in range_m:
        ax.axhline(y, color=TEXT, lw=1, ls="--")
    ax.text(0, range_m[1], f" bins searched {range_m[0]:g}-{range_m[1]:g} m ", va="bottom", fontsize=8,
            bbox={"facecolor": SURFACE, "edgecolor": "none", "pad": 1, "alpha": 0.85})
    for tr in traces:
        ax.plot([t_end], [tr.range_m], marker="<", ms=7, color=TEXT, clip_on=False)
    ax.set_ylabel("range (m)")
    ax.set_title("Motion by range (arrows: bins plotted below)", loc="left", fontsize=9)

    for ax, tr in zip(axes[1:], traces):
        ax.plot(ts, tr.displacement_mm, color=RAW, lw=0.9, label="raw displacement")
        ax.plot(ts, tr.breathing_mm, color=SERIES, lw=1.4, label="breathing band 0.1-0.6 Hz")
        ax.set_title(f"rx{tr.rx}, {tr.range_m:.2f} m: displacement (mm)", loc="left", fontsize=9)
        ax.grid(True, color=GRID, lw=0.6)
        ax.set_axisbelow(True)
        top = ax.get_ylim()[1]
        by_name = {s.name: s for s in tr.scores}
        for name, t0, t1 in phases:
            s = by_name.get(name)
            if s is None:
                continue
            verdict = "breathing visible" if s.visible else "no rhythm"
            ax.text(t0 + 0.3, top, f"{name}: {s.size_mm:.1f} mm, regularity {s.regularity:.2f}, "
                                   f"{s.rate_per_min:.0f}/min, {verdict}",
                    va="top", fontsize=7.5, color=TEXT if s.visible else TEXT_SECONDARY,
                    bbox={"facecolor": SURFACE, "edgecolor": "none", "pad": 1, "alpha": 0.85})
    axes[1].legend(loc="lower right", bbox_to_anchor=(1.0, 1.0), ncol=2, fontsize=8, frameon=False)

    for ax in axes:
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for _, t0, _ in phases[1:]:
            ax.axvline(t0, color=TEXT, lw=1, ls=":")
    for name, t0, t1 in phases:
        axes[0].text((t0 + t1) / 2, ranges[-1], name, ha="center", va="top", fontsize=9,
                     bbox={"facecolor": SURFACE, "edgecolor": "none", "pad": 1, "alpha": 0.85})
    axes[-1].set_xlabel("time (s)")
    axes[-1].set_xlim(0, t_end)
    fig.subplots_adjust(left=0.07, right=0.97, top=0.94, bottom=0.05, hspace=0.45)
    return fig


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("recording", type=Path, help="a .npz from scripts/record.py")
    parser.add_argument("--phases", help="e.g. 'normal:0-20,deep:20-40,hold:40-60' "
                                         "(default: these three for breathing_test clips, else the whole clip)")
    parser.add_argument("--range", type=float, nargs=2, metavar=("MIN_M", "MAX_M"),
                        help="range of bins to search (default: the seat zone in config.toml)")
    parser.add_argument("--bins", type=int, default=4, help="how many of the most-moving bins to plot")
    parser.add_argument("--out", type=Path, help="PNG to write (default: next to the recording)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--show", action="store_true", help="also open an interactive window")
    args = parser.parse_args(argv)
    cfg = load_config(args.config)

    try:
        source = ReplaySource(args.recording)
        cfg = dataclasses.replace(cfg, radar=source.radar)
        duration = float(source.recording.timestamps[-1])
        if args.phases:
            phases = parse_phases(args.phases)
        elif source.recording.info.get("label") == "breathing_test":
            phases = BREATHING_TEST_PHASES
        else:
            phases = [("whole clip", 0.0, duration)]
        range_m = tuple(args.range) if args.range else (cfg.processing.seat_min_m, cfg.processing.seat_max_m)
        traces, ts, ranges, motion_db = analyse(source, cfg, phases, range_m, args.bins)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Cannot analyse: {exc}", file=sys.stderr)
        return 2

    print(f"{args.recording.name}: {duration:.0f} s, bins {range_m[0]:g}-{range_m[1]:g} m")
    for tr in traces:
        cells = [f"{s.name} {s.size_mm:4.1f} mm reg {s.regularity:5.2f} {s.rate_per_min:3.0f}/min"
                 f"{' VISIBLE' if s.visible else ''}" for s in tr.scores]
        print(f"  rx{tr.rx} {tr.range_m:.2f} m | " + " | ".join(cells))

    if not args.show:
        import matplotlib

        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    title = f"Breathing check: {args.recording.name}"
    fig = plot(traces, ts, ranges, motion_db, phases, range_m, title)
    out = args.out or args.recording.with_name(args.recording.stem + "_breathing.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=110)
    print(f"Saved {out}")
    if args.show:
        plt.show()
    plt.close(fig)
    return 0


if __name__ == "__main__":
    sys.exit(main())
