"""Check that the radar is connected and delivering sensible frames (about 5 s).

    python scripts/check_radar.py            # radar plugged in
    python scripts/check_radar.py --dummy    # no hardware: only checks the SDK accepts config.toml

Prints what the SDK reports, the measured frame rate, the raw sample range, and
where the strongest static and moving reflectors are (to check the aim: sit
normally and breathe; the moving one should be at your chest, about 0.5 m).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from autolock.config import DEFAULT_CONFIG_PATH, load_config  # noqa: E402
from autolock.processing import Processor  # noqa: E402
from autolock.radar import LiveRadar, RadarError  # noqa: E402


def main(argv: list[str] | None = None, radar_cls=LiveRadar) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--frames", type=int, default=100, help="frames to read (default 100 = 5 s)")
    parser.add_argument("--dummy", action="store_true", help="SDK dummy device: settings check only")
    parser.add_argument("--uuid", help="open the board with this UUID")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    r = cfg.radar

    radar = radar_cls(r, timeout_s=cfg.timing.watchdog_s, uuid=args.uuid, dummy=args.dummy)
    try:
        info = radar.open()
    except RadarError as exc:
        print(f"FAIL  {exc}")
        return 1
    try:
        print("Radar opened:")
        for key, value in info.items():
            print(f"  {key:22s} {value}")
        print(f"  expected from config   range bins {r.range_resolution_m * 100:.2f} cm, "
              f"max range {r.max_range_m:.2f} m, {r.frame_rate_hz:.0f} frames/s")
        if args.dummy:
            print("OK    The SDK accepts the [radar] settings. A dummy device cannot stream frames;"
                  " plug in the radar for the full check.")
            return 0

        print(f"\nReading {args.frames} frames...")
        frames, times = [], []
        for frame in radar.frames():
            frames.append(frame.data)
            times.append(frame.timestamp)
            if len(frames) >= args.frames:
                break
    except RadarError as exc:
        print(f"FAIL  {exc}")
        return 1
    finally:
        radar.close()

    data = np.stack(frames)  # (n, rx, chirps, samples)
    ok = True
    rate = (len(times) - 1) / (times[-1] - times[0]) if len(times) > 1 and times[-1] > times[0] else 0.0
    print(f"  frame shape            {data.shape[1:]}  dtype {data.dtype}")
    print(f"  measured frame rate    {rate:.1f} /s (config {r.frame_rate_hz:.0f})")
    if rate < 0.9 * r.frame_rate_hz:
        ok = False
        print("WARN  Frame rate is low: the PC may be too slow or the USB link is busy.")
    print(f"  raw samples            min {data.min():.4f}  max {data.max():.4f}  mean {data.mean():.4f}")
    for rx in range(data.shape[1]):
        std = float(data[:, rx].std())
        print(f"  antenna {rx} noise/signal std {std:.5f}")
        if std == 0.0:
            ok = False
            print(f"WARN  Antenna {rx} is flat (all samples equal).")
    overflows = getattr(radar, "fifo_overflows", 0)
    if overflows:
        ok = False
        print(f"WARN  {overflows} FIFO overflow(s): frames were dropped because reading fell behind.")

    proc = Processor(cfg)
    profiles = np.stack([proc.range_profile(d).mean(axis=1) for d in data])  # (n, rx, bins)
    ranges = proc.ranges_m
    usable = ranges >= 0.15
    static = np.abs(profiles.mean(axis=0)).mean(axis=0)
    moving = (np.abs(profiles - profiles.mean(axis=0)) ** 2).mean(axis=(0, 1))
    top_static = np.argsort(np.where(usable, static, 0))[::-1][:3]
    print("  strongest static       " + ", ".join(f"{ranges[i]:.2f} m" for i in sorted(top_static)))
    print(f"  strongest moving       {ranges[np.argmax(np.where(usable, moving, 0))]:.2f} m "
          f"(seat zone {cfg.processing.seat_min_m:.2f}-{cfg.processing.seat_max_m:.2f} m)")

    print("\nOK    Radar is working." if ok else "\nCheck the warnings above.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
