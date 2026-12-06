"""Room-motion watch with two ESP32 boards (Wi-Fi CSI), used while the computer is locked.

The receiver board (firmware/csi_recv) prints one line per Wi-Fi packet from the
sender board (firmware/csi_send), about 100 per second, over USB serial:

    CSI_DATA,id,mac,rssi,...,len,first_word,"[imag0,real0,imag1,real1,...]"

(25 comma-separated fields on the classic ESP32; the format is Espressif's
esp-csi get-started example). Each line gives the complex channel on every
subcarrier. A person moving in the room changes the multipath, so subcarrier
amplitudes fluctuate; in a still room they stay steady.

Motion score, per window of packets (default 1 s):
1. amplitude |H| per subcarrier; null subcarriers (always 0) are dropped,
2. each packet is divided by its mean amplitude (cancels automatic gain steps),
3. variance over time of each subcarrier, averaged over subcarriers, in dB.

RoomMonitor collects scores while the computer is locked and builds a report:
motion episodes (at least min_motion_s long), ignoring the first seconds after
the lock (the user walking out) and the last seconds before the user is back
(walking in). Gaps with no data are reported, never treated as "no motion".

pyserial is imported only when a serial port is opened, so the rest of the code
and the tests run without the boards.
"""

from __future__ import annotations

import csv
import json
import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Any, Callable, Iterator

import numpy as np

from autolock.config import RoomConfig

ROOM_RECORDING_VERSION = 1
CSI_FIELDS_ESP32 = 25  # classic ESP32 line (ESP-WROOM-32U)
CSI_FIELDS_C5C6 = 15  # ESP32-C5/C6 line, accepted too
_NULL_AMPLITUDE = 0.5  # subcarriers with a mean amplitude below this are unused (always 0)


class RoomError(RuntimeError):
    """The room sensor could not be opened or stopped working."""


@dataclass(frozen=True)
class CsiPacket:
    t: float  # monotonic seconds when the line was read
    wall: float  # wall-clock time.time() for messages
    seq: int
    rssi: int
    csi: np.ndarray  # complex64, one value per subcarrier


def parse_csi_line(line: str, t: float = 0.0, wall: float = 0.0) -> CsiPacket | None:
    """One CSI_DATA line -> packet; None for log lines, headers or damaged lines.

    Serial lines are sometimes garbled (a stray carriage return, two lines run
    together): only the last CSI_DATA record on the line is used, a record with
    a line break inside is dropped, and anything that does not parse is skipped,
    never raised.
    """
    start = line.rfind("CSI_DATA")
    if start < 0:
        return None
    try:
        record = line[start:].strip()
        if "\r" in record or "\n" in record:  # a broken record: part of it is missing
            return None
        fields = next(csv.reader(StringIO(record)))
        if len(fields) not in (CSI_FIELDS_ESP32, CSI_FIELDS_C5C6):
            return None
        raw = [int(v) for v in fields[-1].strip().strip("[]").split(",") if v.strip()]
        if len(raw) != int(fields[-3]) or len(raw) < 4 or len(raw) % 2:
            return None
        values = np.asarray(raw, dtype=np.float32)
        csi = (values[1::2] + 1j * values[0::2]).astype(np.complex64)  # stored as imag, real pairs
        return CsiPacket(t, wall, int(fields[1]), int(fields[3]), csi)
    except (ValueError, IndexError, StopIteration, csv.Error):
        return None


def format_csi_line(seq: int, rssi: int, csi: np.ndarray) -> str:
    """A classic-ESP32 CSI_DATA line, as the receiver firmware prints it (for tests and simulation)."""
    pairs = np.empty(2 * len(csi), dtype=int)
    pairs[0::2] = np.round(csi.imag).astype(int)
    pairs[1::2] = np.round(csi.real).astype(int)
    meta = [str(seq), "1a:00:00:00:00:00", str(rssi)] + ["0"] * 18 + [str(len(pairs)), "0"]  # rate..rx_state
    return "CSI_DATA," + ",".join(meta) + ',"[' + ",".join(map(str, pairs)) + ']"'


def motion_score_db(csi_window: np.ndarray) -> float:
    """Room motion score of a (packets, subcarriers) complex window, in dB."""
    amp = np.abs(np.asarray(csi_window))
    if amp.shape[0] < 2:
        return float("nan")
    amp = amp[:, amp.mean(axis=0) > _NULL_AMPLITUDE]
    if amp.shape[1] == 0:
        return float("nan")
    norm = amp / np.maximum(amp.mean(axis=1, keepdims=True), 1e-9)
    return float(10 * np.log10(max(float(norm.var(axis=0).mean()), 1e-12)))


@dataclass(frozen=True)
class RoomSample:
    t: float
    wall: float
    motion_db: float
    packets: int


@dataclass(frozen=True)
class MotionEpisode:
    start_wall: float
    end_wall: float
    peak_db: float

    @property
    def duration_s(self) -> float:
        return self.end_wall - self.start_wall


@dataclass(frozen=True)
class RoomReport:
    watched_s: float  # time checked (after the ignore windows)
    episodes: list[MotionEpisode]
    gaps: list[tuple[float, float]]  # (start_wall, end_wall) with no data from the sensor

    @property
    def motion(self) -> bool:
        return bool(self.episodes)

    def message(self) -> str | None:
        """Text for the user, or None when there is nothing to report."""
        def hms(w: float) -> str:
            return datetime.fromtimestamp(w).strftime("%H:%M:%S")

        parts = []
        if self.episodes:
            spans = ", ".join(f"{hms(e.start_wall)}-{hms(e.end_wall)}" for e in self.episodes)
            n = len(self.episodes)
            parts.append(f"Movement was detected in the room while you were away "
                         f"({n} time{'s' if n > 1 else ''}: {spans}).")
        if self.gaps:
            total = sum(b - a for a, b in self.gaps)
            parts.append(f"The room sensor sent no data for {total:.0f} s while you were away, "
                         "so movement could not be checked for that time.")
        return " ".join(parts) or None


class RoomMonitor:
    """Turns CSI packets into motion scores and watches for motion while locked."""

    def __init__(self, cfg: RoomConfig):
        self.cfg = cfg
        self._window: list[CsiPacket] = []
        self._watch_start: float | None = None
        self._watch_samples: list[RoomSample] = []
        self.latest: RoomSample | None = None

    def add(self, pkt: CsiPacket) -> RoomSample | None:
        """Feed one packet; returns a sample each time a window completes."""
        if self._window and pkt.t - self._window[0].t >= self.cfg.window_s:
            sample = self._close_window()
            self._window = [pkt]
            return sample
        self._window.append(pkt)
        return None

    def _close_window(self) -> RoomSample | None:
        lengths = [len(p.csi) for p in self._window]
        common = max(set(lengths), key=lengths.count)  # packets of the usual size only
        pkts = [p for p in self._window if len(p.csi) == common]
        if len(pkts) < 2:
            return None
        sample = RoomSample(pkts[-1].t, pkts[-1].wall, motion_score_db(np.stack([p.csi for p in pkts])),
                            len(pkts))
        self.latest = sample
        if self._watch_start is not None:
            self._watch_samples.append(sample)
        return sample

    @property
    def watching(self) -> bool:
        return self._watch_start is not None

    def start_watch(self, t: float) -> None:
        """The computer just locked (monotonic time t)."""
        self._watch_start = t
        self._watch_samples = []

    def stop_watch(self, t: float, wall: float) -> RoomReport:
        """The user is back (monotonic time t, wall-clock time wall): report what happened."""
        c = self.cfg
        start = self._watch_start if self._watch_start is not None else t
        self._watch_start = None
        lo, hi = start + c.ignore_after_lock_s, t - c.ignore_before_return_s
        samples = [s for s in self._watch_samples if lo <= s.t <= hi and not np.isnan(s.motion_db)]
        self._watch_samples = []
        offset = wall - t  # monotonic -> wall clock
        if hi <= lo:
            return RoomReport(0.0, [], [])

        episodes, run = [], []
        for s in samples + [None]:
            if s is not None and s.motion_db >= c.motion_db:
                run.append(s)
                continue
            if run and (run[-1].t - run[0].t + c.window_s) >= c.min_motion_s:
                episodes.append(MotionEpisode(run[0].t - c.window_s + offset, run[-1].t + offset,
                                              max(r.motion_db for r in run)))
            run = []

        gaps, prev = [], lo
        for s in samples + [None]:
            now = s.t if s is not None else hi
            if now - prev > c.silent_s or not samples:  # no data at all: the whole time is a gap
                gaps.append((prev + offset, now + offset))
            prev = now
        return RoomReport(hi - lo, episodes, gaps)


class SerialCsiReader:
    """Reads CSI lines from the receiver board in a background thread."""

    def __init__(self, port: str, baud: int, clock: Callable[[], float] = time.monotonic,
                 serial_factory: Callable | None = None):
        self.port, self.baud, self.clock = port, baud, clock
        self._factory = serial_factory
        self._queue: queue.Queue[CsiPacket] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._serial = None
        self.error: str | None = None
        self.lines = 0

    def start(self) -> None:
        factory = self._factory
        if factory is None:
            try:
                import serial  # pyserial
            except ImportError as exc:
                raise RoomError("pyserial is not installed: pip install -r requirements.txt") from exc
            factory = serial.Serial
        try:
            self._serial = factory(self.port, self.baud, timeout=0.5)
        except Exception as exc:  # pyserial raises SerialException (an OSError) or ValueError
            raise RoomError(f"cannot open the room sensor on {self.port}: {exc}. Check the COM port in "
                            "Device Manager and close idf.py monitor or anything else using it.") from exc
        self._thread = threading.Thread(target=self._run, name="csi-reader", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                raw = self._serial.readline()
                if not raw:
                    continue
                self.lines += 1
                try:
                    pkt = parse_csi_line(raw.decode("ascii", errors="ignore"), self.clock(), time.time())
                except Exception:  # a bad line must never stop the reader
                    pkt = None
                if pkt is not None:
                    self._queue.put(pkt)
        except Exception as exc:  # the serial port itself failed, e.g. USB unplugged
            self.error = f"room sensor stopped: {exc}"

    def packets(self) -> list[CsiPacket]:
        """All packets received since the last call (non-blocking)."""
        out = []
        while True:
            try:
                out.append(self._queue.get_nowait())
            except queue.Empty:
                return out

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        if self._serial is not None:
            self._serial.close()


@dataclass
class RoomWatcher:
    """Reader + monitor, driven from the main loop with poll()."""

    reader: SerialCsiReader
    monitor: RoomMonitor
    clock: Callable[[], float] = time.monotonic

    def poll(self) -> list[RoomSample]:
        return [s for p in self.reader.packets() if (s := self.monitor.add(p)) is not None]

    def start_watch(self) -> None:
        self.poll()
        self.monitor.start_watch(self.clock())

    def stop_watch(self) -> RoomReport:
        self.poll()
        return self.monitor.stop_watch(self.clock(), time.time())

    def close(self) -> None:
        self.reader.close()


def simulate_csi(duration_s: float, moving: list[tuple[float, float]], rate_hz: float = 100.0,
                 n_sub: int = 64, seed: int = 0, t0: float = 0.0) -> Iterator[CsiPacket]:
    """Synthetic CSI packets: a static channel plus, during `moving` spans, a moving reflector.

    Values are rounded to integers like the firmware's int8 output; there are a few
    null subcarriers and occasional receiver gain steps, as on real boards.
    """
    rng = np.random.default_rng(seed)
    static = (rng.uniform(8, 25, n_sub) * np.exp(1j * rng.uniform(0, 2 * np.pi, n_sub)))
    null = np.zeros(n_sub, dtype=bool)
    null[[0, 1, n_sub // 2, n_sub - 1]] = True
    delays = rng.uniform(0, 2 * np.pi, n_sub)
    phase = 0.0
    gain = 1.0
    for i in range(int(duration_s * rate_hz)):
        t = i / rate_hz
        h = static.copy()
        if any(a <= t < b for a, b in moving):
            phase += rng.normal(0, 0.25)  # a person moving: path length keeps changing
            h += 6.0 * np.exp(1j * (phase + delays * (1 + 0.3 * np.sin(phase))))
        if rng.random() < 0.002:
            gain = rng.choice([0.8, 1.0, 1.25])  # automatic gain steps
        h = gain * h + rng.normal(0, 0.6, n_sub) + 1j * rng.normal(0, 0.6, n_sub)
        h[null] = 0
        h = np.round(h.real) + 1j * np.round(h.imag)
        yield CsiPacket(t0 + t, t0 + t, i, -40, h.astype(np.complex64))


# ------------------------------------------------------------- recordings


@dataclass(frozen=True)
class RoomRecording:
    packets: list[CsiPacket]  # t relative to the first packet
    info: dict[str, Any]
    events: list[tuple[float, str]]  # key marks, e.g. (12.0, "moving"), same clock as packet t


def save_room_recording(path: Path, packets: list[CsiPacket], info: dict[str, Any] | None = None,
                        events: list[tuple[float, str]] | None = None) -> Path:
    """Save CSI packets (and key marks, in the packets' clock) to a compressed .npz."""
    if not packets:
        raise ValueError("no packets to save")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    t0 = packets[0].t
    lengths = np.array([len(p.csi) for p in packets], dtype=np.int32)
    csi = np.zeros((len(packets), int(lengths.max())), dtype=np.complex64)
    for i, p in enumerate(packets):
        csi[i, :len(p.csi)] = p.csi
    events = events or []
    np.savez_compressed(
        path,
        version=np.int32(ROOM_RECORDING_VERSION),
        t=np.array([p.t - t0 for p in packets]),
        wall=np.array([p.wall for p in packets]),
        seq=np.array([p.seq for p in packets], dtype=np.int64),
        rssi=np.array([p.rssi for p in packets], dtype=np.int32),
        lengths=lengths,
        csi=csi,
        info=np.array(json.dumps(info or {})),
        events_t=np.array([t - t0 for t, _ in events], dtype=np.float64),
        events_kind=np.array([k for _, k in events], dtype="U16"),
    )
    return path


def load_room_recording(path: Path) -> RoomRecording:
    with np.load(Path(path), allow_pickle=False) as z:
        if int(z["version"]) != ROOM_RECORDING_VERSION:
            raise ValueError(f"{path}: room recording version {int(z['version'])}, expected {ROOM_RECORDING_VERSION}")
        packets = [CsiPacket(float(t), float(w), int(q), int(r), c[:n].copy())
                   for t, w, q, r, n, c in zip(z["t"], z["wall"], z["seq"], z["rssi"], z["lengths"], z["csi"])]
        return RoomRecording(packets, json.loads(str(z["info"])),
                             [(float(t), str(k)) for t, k in zip(z["events_t"], z["events_kind"])])
