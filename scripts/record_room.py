"""Record raw CSI from the ESP32 room sensor to recordings/room_<label>_<YYYYmmdd-HHMMSS>.npz.

    python scripts/record_room.py COM5 quiet --seconds 60
    python scripts/record_room.py COM5 walking --seconds 60

While recording, press m when someone starts moving in the room, s when
everyone is still again (or the room is empty), q to stop early. These marks
are what the motion threshold is tuned against.
Plot a recording with:  python scripts/plot_room.py <file>
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from autolock.config import DEFAULT_CONFIG_PATH, load_config  # noqa: E402
from autolock.keys import QUIT_KEY, KeyReader  # noqa: E402
from autolock.room import RoomError, SerialCsiReader, save_room_recording  # noqa: E402

LABEL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ROOM_KEYS = {"m": "moving", "s": "still"}
HELP = "Keys: m = someone starts moving, s = everyone still / room empty, q = quit"


def main(argv: list[str] | None = None, reader_factory=SerialCsiReader, keys=None,
         clock=time.monotonic) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("port", help="serial port of the receiver board, e.g. COM5")
    parser.add_argument("label", help="what is recorded, e.g. quiet, walking, door")
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "recordings")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    args = parser.parse_args(argv)
    if not LABEL_RE.match(args.label):
        parser.error("label may only contain letters, digits, _ and -")
    cfg = load_config(args.config)

    reader = reader_factory(args.port, cfg.room.baud)
    try:
        reader.start()
    except RoomError as exc:
        print(f"Room sensor error: {exc}", file=sys.stderr)
        return 1
    started = datetime.now()
    packets, events = [], []
    print(f"Recording room sensor '{args.label}' for {args.seconds:.0f} s. {HELP}")
    t_start = clock()
    next_print = 0.0
    try:
        with keys if keys is not None else KeyReader() as reader_keys:
            while reader.error is None:
                packets.extend(reader.packets())
                now = clock()
                elapsed = now - t_start
                pressed = reader_keys.poll()
                for key in pressed:
                    if key in ROOM_KEYS:
                        events.append((now, ROOM_KEYS[key]))
                        print(f"  {elapsed:6.1f} s  marked: {ROOM_KEYS[key]}")
                if QUIT_KEY in pressed or elapsed >= args.seconds:
                    break
                if elapsed >= next_print:
                    print(f"  {elapsed:4.0f} s / {args.seconds:.0f} s  ({len(packets)} packets)")
                    next_print += 10.0
                time.sleep(0.02)
    except KeyboardInterrupt:
        print("  stopped (Ctrl+C)")
    finally:
        packets.extend(reader.packets())
        reader.close()
    if reader.error:
        print(f"Room sensor error: {reader.error}", file=sys.stderr)
    if not packets:
        print("No CSI packets received; nothing saved. Run scripts/check_room.py first.", file=sys.stderr)
        return 1
    path = args.out_dir / f"room_{args.label}_{started:%Y%m%d-%H%M%S}.npz"
    info = {"label": args.label, "port": args.port, "started": started.isoformat(timespec="seconds")}
    save_room_recording(path, packets, info, events)
    print(f"Saved {len(packets)} packets ({packets[-1].t - packets[0].t:.1f} s, {len(events)} marks) to {path}")
    print(f"Plot it:  python scripts/plot_room.py {path}")
    return 1 if reader.error else 0


if __name__ == "__main__":
    sys.exit(main())
