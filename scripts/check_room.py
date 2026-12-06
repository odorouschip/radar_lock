"""Check that the ESP32 room sensor (receiver board) is sending CSI data (about 5 s).

    python scripts/check_room.py COM5

Prints the packet rate (about 100/s when the sender board is powered), the
signal strength, the CSI size and the current motion score.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from autolock.config import DEFAULT_CONFIG_PATH, load_config  # noqa: E402
from autolock.room import RoomError, RoomMonitor, SerialCsiReader  # noqa: E402

MIN_RATE = 50.0  # packets per second; the sender sends 100


def main(argv: list[str] | None = None, reader_factory=SerialCsiReader) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("port", help="serial port of the receiver board, e.g. COM5")
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    args = parser.parse_args(argv)
    cfg = load_config(args.config)

    reader = reader_factory(args.port, cfg.room.baud)
    try:
        reader.start()
    except RoomError as exc:
        print(f"FAIL  {exc}")
        return 1
    packets = []
    try:
        end = time.monotonic() + args.seconds
        while time.monotonic() < end and reader.error is None:
            packets.extend(reader.packets())
            time.sleep(0.05)
        packets.extend(reader.packets())
    finally:
        reader.close()
    if reader.error:
        print(f"FAIL  {reader.error}")
        return 1

    print(f"Read {reader.lines} lines in {args.seconds:.0f} s, {len(packets)} CSI packets.")
    if not packets:
        print("FAIL  No CSI data. Check that the sender board is powered, that both boards use the same "
              "Wi-Fi channel, and that this is the receiver's port (see firmware/README.md).")
        return 1
    rate = len(packets) / args.seconds
    lengths = [len(p.csi) for p in packets]
    common = max(set(lengths), key=lengths.count)
    monitor = RoomMonitor(cfg.room)
    scores = [s.motion_db for p in packets if (s := monitor.add(p)) is not None and not np.isnan(s.motion_db)]
    print(f"  packet rate            {rate:.0f} /s (sender sends 100)")
    print(f"  signal strength (RSSI) {np.median([p.rssi for p in packets]):.0f} dBm")
    print(f"  subcarriers per packet {common} (in {100 * lengths.count(common) / len(lengths):.0f}% of packets)")
    if scores:
        print(f"  motion score           {np.median(scores):.1f} dB now (movement threshold {cfg.room.motion_db} dB)")
    if rate < MIN_RATE:
        print("WARN  Low packet rate: move the boards closer or try another Wi-Fi channel.")
        return 1
    print("OK    Room sensor is working.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
