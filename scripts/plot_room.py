"""Plot a room-sensor recording: CSI amplitudes, motion score and packet rate over time.

    python scripts/plot_room.py recordings/room_walking_20261206-120000.npz
    python scripts/plot_room.py --simulate          # synthetic data, no boards

Shades the spans marked "moving" (m ... s) and prints the motion score while
moving vs still: set [room] motion_db in config.toml between the two.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import numpy as np  # noqa: E402

from autolock.config import DEFAULT_CONFIG_PATH, load_config  # noqa: E402
from autolock.room import RoomMonitor, load_room_recording, simulate_csi  # noqa: E402

SURFACE, TEXT, TEXT_SECONDARY, GRID = "#ffffff", "#191919", "#666666", "#e5e5e5"
SERIES, SHADE = "#257de0", "#efefef"
BLUE_RAMP = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]


def moving_spans(events: list[tuple[float, str]], end: float) -> list[tuple[float, float]]:
    """Turn moving/still marks into (start, end) spans of movement."""
    spans, start = [], None
    for t, kind in sorted(events):
        if kind == "moving" and start is None:
            start = t
        elif kind == "still" and start is not None:
            spans.append((start, t))
            start = None
    if start is not None:
        spans.append((start, end))
    return spans


def analyse(packets, cfg):
    monitor = RoomMonitor(cfg.room)
    samples = [s for p in packets if (s := monitor.add(p)) is not None]
    t = np.array([p.t for p in packets])
    lengths = [len(p.csi) for p in packets]
    common = max(set(lengths), key=lengths.count)
    amp = np.abs(np.stack([p.csi for p in packets if len(p.csi) == common]))
    t_amp = np.array([p.t for p in packets if len(p.csi) == common])
    keep = amp.mean(axis=0) > 0.5
    amp = amp[:, keep] / np.maximum(amp[:, keep].mean(axis=1, keepdims=True), 1e-9)
    return samples, t, amp, t_amp


def summarize(samples, spans):
    def inside(x):
        return any(a <= x <= b for a, b in spans)

    moving = [s.motion_db for s in samples if inside(s.t) and not np.isnan(s.motion_db)]
    still = [s.motion_db for s in samples if not inside(s.t) and not np.isnan(s.motion_db)]
    return moving, still


def plot(samples, t, amp, t_amp, spans, cfg, title):
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap

    plt.rcParams.update({"font.size": 9, "axes.edgecolor": GRID, "axes.labelcolor": TEXT_SECONDARY,
                         "xtick.color": TEXT_SECONDARY, "ytick.color": TEXT_SECONDARY, "text.color": TEXT,
                         "axes.titlecolor": TEXT, "figure.facecolor": SURFACE, "axes.facecolor": SURFACE})
    fig, axes = plt.subplots(3, 1, sharex=True, figsize=(12, 8), gridspec_kw={"height_ratios": [2, 1.4, 0.8]})
    fig.suptitle(title, x=0.01, ha="left", fontsize=11)
    end = float(t[-1])

    ax = axes[0]
    lo, hi = np.percentile(amp, [2, 98])
    ax.imshow(amp.T, origin="lower", aspect="auto", interpolation="nearest",
              cmap=LinearSegmentedColormap.from_list("blue_ramp", BLUE_RAMP), vmin=lo, vmax=hi,
              extent=(float(t_amp[0]), float(t_amp[-1]), 0, amp.shape[1]))
    ax.set_ylabel("subcarrier")
    ax.set_title("CSI amplitude per subcarrier (each packet scaled to its mean)", loc="left", fontsize=9)

    ax = axes[1]
    ax.plot([s.t for s in samples], [s.motion_db for s in samples], color=SERIES, lw=1.4)
    ax.axhline(cfg.room.motion_db, color=TEXT_SECONDARY, lw=1, ls="--")
    ax.text(end, cfg.room.motion_db, f" movement threshold {cfg.room.motion_db:g} dB ", ha="right", va="bottom",
            fontsize=8, color=TEXT_SECONDARY)
    ax.set_title("Room motion score (dB)", loc="left", fontsize=9)

    ax = axes[2]
    edges = np.arange(0.0, end + 1.0, 1.0)
    counts, _ = np.histogram(t, bins=edges)
    ax.step(edges[:-1], counts, where="post", color=SERIES, lw=1.2)
    ax.set_ylim(0, max(120, counts.max() * 1.1))
    ax.set_title("Packets per second (sender sends 100)", loc="left", fontsize=9)
    ax.set_xlabel("time (s)")
    ax.set_xlim(0, end)

    for i, ax in enumerate(axes):
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        if i:
            ax.grid(True, color=GRID, lw=0.6)
            ax.set_axisbelow(True)
        for a, b in spans:
            ax.axvspan(a, b, color=SHADE if i else "none", ec=TEXT, lw=0.8, ls=":", zorder=0 if i else 3)
    for a, b in spans:
        axes[1].text((a + b) / 2, axes[1].get_ylim()[1], "marked moving", ha="center", va="top", fontsize=8)
    fig.subplots_adjust(left=0.07, right=0.97, top=0.92, bottom=0.07, hspace=0.4)
    return fig


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("recording", nargs="?", type=Path, help="a .npz from scripts/record_room.py")
    source.add_argument("--simulate", action="store_true", help="60 s synthetic: moving from 20 to 35 s")
    parser.add_argument("--out", type=Path, help="PNG to write (default: next to the recording)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--show", action="store_true", help="also open an interactive window")
    args = parser.parse_args(argv)
    cfg = load_config(args.config)

    try:
        if args.simulate:
            packets = list(simulate_csi(60.0, [(20.0, 35.0)], seed=1))
            events = [(20.0, "moving"), (35.0, "still")]
            title, out = "Room sensor: simulated (moving 20-35 s)", args.out or REPO_ROOT / "recordings" / "room_sim.png"
        else:
            rec = load_room_recording(args.recording)
            packets, events = rec.packets, rec.events
            title, out = f"Room sensor: {args.recording.name}", args.out or args.recording.with_suffix(".png")
        samples, t, amp, t_amp = analyse(packets, cfg)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Cannot plot: {exc}", file=sys.stderr)
        return 2

    spans = moving_spans(events, float(t[-1]))
    moving, still = summarize(samples, spans)
    print(f"{len(packets)} packets, {t[-1]:.0f} s, {len(packets) / max(t[-1], 1e-9):.0f} packets/s")
    if still:
        print(f"  still / empty: motion score median {np.median(still):6.1f} dB, max {max(still):6.1f} dB")
    if moving:
        print(f"  marked moving: motion score median {np.median(moving):6.1f} dB, min {min(moving):6.1f} dB")
    if still and moving:
        print(f"  a threshold between {max(still):.1f} and {np.median(moving):.1f} dB separates them "
              f"(now {cfg.room.motion_db:g} dB in config.toml)")

    if not args.show:
        import matplotlib

        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig = plot(samples, t, amp, t_amp, spans, cfg, title)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=110)
    print(f"Saved {out}")
    if args.show:
        plt.show()
    plt.close(fig)
    return 0


if __name__ == "__main__":
    sys.exit(main())
