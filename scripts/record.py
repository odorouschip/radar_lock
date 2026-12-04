"""Record raw radar frames to recordings/<label>_<YYYYmmdd-HHMMSS>.npz.

    python scripts/record.py walkaway --seconds 30

While recording, press l the moment the user leaves the seat, r when they sit
back down, and q to stop early (Ctrl+C also stops; what was recorded is kept).
Play a recording back with:  python -m autolock.run --replay <file> -v
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import numpy as np  # noqa: E402

from autolock.config import DEFAULT_CONFIG_PATH, load_config  # noqa: E402
from autolock.keys import HELP as KEYS_HELP  # noqa: E402
from autolock.keys import KEY_EVENTS, QUIT_KEY, KeyReader  # noqa: E402
from autolock.radar import LiveRadar, RadarError, save_recording  # noqa: E402

LABEL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def main(argv: list[str] | None = None, radar_cls=LiveRadar, keys=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("label", help="what is being recorded, e.g. walkaway, empty_seat, seated_still")
    parser.add_argument("--seconds", type=float, default=30.0, help="length (default 30 s)")
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "recordings")
    parser.add_argument("--uuid", help="open the board with this UUID")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    args = parser.parse_args(argv)
    if not LABEL_RE.match(args.label):
        parser.error("label may only contain letters, digits, _ and -")
    cfg = load_config(args.config)
    r = cfg.radar

    frame_mb = r.num_rx * r.chirps_per_frame * r.samples_per_chirp * 4 / 1e6
    print(f"Recording '{args.label}' for {args.seconds:.0f} s "
          f"(about {frame_mb * r.frame_rate_hz * args.seconds:.0f} MB in memory).")
    radar = radar_cls(r, timeout_s=cfg.timing.watchdog_s, uuid=args.uuid)
    try:
        info = radar.open()
    except RadarError as exc:
        print(f"Radar error: {exc}", file=sys.stderr)
        return 1

    started = datetime.now()
    frames, times, events = [], [], []
    error = None
    print(KEYS_HELP)
    try:
        with keys if keys is not None else KeyReader() as reader:
            next_print = 0.0
            for frame in radar.frames():
                frames.append(frame.data)
                times.append(frame.timestamp)
                t = frame.timestamp - times[0]
                pressed = reader.poll()
                for key in pressed:
                    if key in KEY_EVENTS:
                        events.append((frame.timestamp, KEY_EVENTS[key]))
                        print(f"  {t:6.1f} s  marked: user {KEY_EVENTS[key]}")
                if QUIT_KEY in pressed or t >= args.seconds:
                    break
                if t >= next_print:
                    print(f"  {t:4.0f} s / {args.seconds:.0f} s")
                    next_print += 5.0
    except KeyboardInterrupt:
        print("  stopped (Ctrl+C)")
    except RadarError as exc:
        error = exc
        print(f"Radar error: {exc}", file=sys.stderr)
    finally:
        radar.close()

    if not frames:
        print("No frames recorded; nothing saved.", file=sys.stderr)
        return 1
    path = args.out_dir / f"{args.label}_{started:%Y%m%d-%H%M%S}.npz"
    info = dict(info, label=args.label, started=started.isoformat(timespec="seconds"),
                fifo_overflows=getattr(radar, "fifo_overflows", 0))
    save_recording(path, np.stack(frames), np.array(times), r, info, events)
    duration = times[-1] - times[0]
    print(f"Saved {len(frames)} frames ({duration:.1f} s, {len(events)} marks) to {path} "
          f"({path.stat().st_size / 1e6:.1f} MB)")
    print(f"Play it back:  python -m autolock.run --replay {path} -v")
    return 1 if error else 0


if __name__ == "__main__":
    sys.exit(main())
