"""Frame sources: the only module that touches the Infineon Radar SDK.

- LiveRadar: the BGT60TR13C over USB, via the SDK's Python wrapper (ifxradarsdk).
  The SDK is imported only when a LiveRadar is opened, so everything else runs
  without it installed.
- ReplaySource: plays back a recording saved by scripts/record.py.
- save_recording / load_recording: the .npz recording format.

The device pattern follows the SDK examples (examples/py/FMCW/raw_data.py and
presence_detection.py in RDK 3.6.5 / SDK 3.6.4): DeviceFmcw() ->
create_simple_sequence(FmcwSimpleSequenceConfig) -> set_acquisition_sequence ->
get_next_frame()[0], an array of shape (num_rx, num_chirps, num_samples).
"""

from __future__ import annotations

import dataclasses
import json
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, Protocol

import numpy as np

from autolock.config import RadarConfig

RECORDING_VERSION = 1


@dataclass(frozen=True)
class Frame:
    """One radar frame.

    timestamp: seconds since the source started (radar opened, recording
        started, or scenario start).
    data: raw ADC samples, shape (num_rx, chirps_per_frame, samples_per_chirp).
    """

    timestamp: float
    data: np.ndarray


class FrameSource(Protocol):
    """Anything that yields frames: live radar, a recording, or the simulator."""

    def frames(self) -> Iterator[Frame]:
        """Yield frames in time order until the source ends."""
        ...

    def close(self) -> None:
        """Release the device or file."""
        ...


class RadarError(RuntimeError):
    """The radar could not be opened, or stopped delivering frames."""


class FrameTimeout(RadarError):
    """No frame arrived within the timeout (the watchdog's trigger)."""


# --------------------------------------------------------------------------- live


def _import_sdk() -> SimpleNamespace:
    try:
        from ifxradarsdk import get_version_full
        from ifxradarsdk.common import exceptions
        from ifxradarsdk.common.common_types import RadarSensor
        from ifxradarsdk.fmcw import DeviceFmcw
        from ifxradarsdk.fmcw.types import FmcwSequenceChirp, FmcwSimpleSequenceConfig
    except ImportError as exc:
        raise RadarError(
            "The Infineon Radar SDK (ifxradarsdk) is not installed in this environment. "
            "Install its .whl from the Radar Development Kit: see docs/WINDOWS_RADAR_GUIDE.md."
        ) from exc
    return SimpleNamespace(
        DeviceFmcw=DeviceFmcw, FmcwSimpleSequenceConfig=FmcwSimpleSequenceConfig,
        FmcwSequenceChirp=FmcwSequenceChirp, RadarSensor=RadarSensor,
        get_version_full=get_version_full, GeneralError=exceptions.GeneralError,
        ErrorNoDevice=exceptions.ErrorNoDevice, ErrorTimeout=exceptions.ErrorTimeout,
        ErrorFifoOverflow=exceptions.ErrorFifoOverflow,
    )


class LiveRadar:
    """BGT60TR13C frames over USB. Use as a context manager or call close()."""

    def __init__(self, radar: RadarConfig, timeout_s: float, uuid: str | None = None,
                 dummy: bool = False, sdk: Any = None):
        """
        timeout_s: raise FrameTimeout if no frame arrives within this time.
        uuid: open a specific board (default: the first one found).
        dummy: configure an SDK dummy BGT60TR13C instead of hardware. It checks
            the settings but cannot deliver frames.
        sdk: injected SDK namespace, for tests.
        """
        self.radar = radar
        self.timeout_ms = max(1, int(round(timeout_s * 1000)))
        self.uuid = uuid
        self.dummy = dummy
        self.sdk = sdk
        self.device: Any = None
        self.info: dict[str, Any] = {}
        self.fifo_overflows = 0
        self._t_open = time.monotonic()

    def open(self) -> dict[str, Any]:
        """Connect and configure the radar; return what the SDK reports about it."""
        sdk = self.sdk = self.sdk or _import_sdk()
        r = self.radar
        try:
            if self.dummy:
                device = sdk.DeviceFmcw(sensor_type=sdk.RadarSensor.BGT60TR13C)
            else:
                device = sdk.DeviceFmcw(uuid=self.uuid) if self.uuid else sdk.DeviceFmcw()
        except sdk.ErrorNoDevice as exc:
            raise RadarError("No radar found. Check that the BGT60TR13C board is plugged in over USB "
                             "and that no other program (e.g. Radar Fusion GUI) is using it.") from exc
        except sdk.GeneralError as exc:
            raise RadarError(f"Could not open the radar: {exc}") from exc
        self.device = device

        try:
            sensor = device.get_sensor_information()
            if sensor["num_rx_antennas"] < r.num_rx:
                raise RadarError(f"config asks for {r.num_rx} receive antennas, "
                                 f"sensor has {sensor['num_rx_antennas']}")
            config = sdk.FmcwSimpleSequenceConfig(
                frame_repetition_time_s=r.frame_period_s,
                chirp_repetition_time_s=r.chirp_repetition_time_s,
                num_chirps=r.chirps_per_frame,
                tdm_mimo=False,
                chirp=sdk.FmcwSequenceChirp(
                    start_frequency_Hz=r.start_frequency_hz,
                    end_frequency_Hz=r.end_frequency_hz,
                    sample_rate_Hz=r.sample_rate_hz,
                    num_samples=r.samples_per_chirp,
                    rx_mask=(1 << r.num_rx) - 1,
                    tx_mask=1,
                    tx_power_level=r.tx_power_level,
                    lp_cutoff_Hz=r.lp_cutoff_hz,
                    hp_cutoff_Hz=r.hp_cutoff_hz,
                    if_gain_dB=r.if_gain_db,
                ),
            )
            sequence = device.create_simple_sequence(config)
            device.set_acquisition_sequence(sequence)
            chirp_loop = sequence.loop.sub_sequence.contents
            metrics = device.metrics_from_sequence(chirp_loop)
            chirp = chirp_loop.loop.sub_sequence.contents.chirp
            self.info = {
                "sdk_version": sdk.get_version_full(),
                "sensor": sensor.get("description", ""),
                "board_uuid": "dummy" if self.dummy else device.get_board_uuid(),
                "range_resolution_m": float(metrics.range_resolution_m),
                "max_range_m": float(metrics.max_range_m),
                "max_speed_m_s": float(metrics.max_speed_m_s),
                "speed_resolution_m_s": float(metrics.speed_resolution_m_s),
                "sampling_bandwidth_hz": float(device.get_chirp_sampling_bandwidth(chirp)),
            }
        except sdk.GeneralError as exc:
            self.close()
            raise RadarError(f"The radar rejected the [radar] settings in config.toml: {exc}") from exc
        self._t_open = time.monotonic()
        return self.info

    def frames(self) -> Iterator[Frame]:
        if self.device is None:
            self.open()
        sdk, r = self.sdk, self.radar
        expected = (r.num_rx, r.chirps_per_frame, r.samples_per_chirp)
        while True:
            try:
                contents = self.device.get_next_frame(timeout_ms=self.timeout_ms)
            except sdk.ErrorTimeout as exc:
                raise FrameTimeout(f"no radar frame for {self.timeout_ms / 1000:.1f} s") from exc
            except sdk.ErrorFifoOverflow:
                self.fifo_overflows += 1  # frames were dropped because we fell behind
                continue
            except sdk.GeneralError as exc:
                raise RadarError(f"the radar stopped delivering frames: {exc}") from exc
            data = np.asarray(contents[0])
            if data.shape != expected:
                raise RadarError(f"radar frame shape {data.shape}, expected {expected}")
            yield Frame(time.monotonic() - self._t_open, data)

    def close(self) -> None:
        if self.device is not None:
            device, self.device = self.device, None
            device.__exit__(None, None, None)  # same as leaving the SDK's `with` block

    def __enter__(self) -> LiveRadar:
        self.open()
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ----------------------------------------------------------------- recordings


@dataclass(frozen=True)
class Recording:
    frames: np.ndarray  # (n, num_rx, chirps, samples), float32
    timestamps: np.ndarray  # (n,) seconds since the first frame
    radar: RadarConfig
    info: dict[str, Any]
    events: list[tuple[float, str]]  # ground truth, e.g. (12.3, "left")


def save_recording(path: Path, frames: np.ndarray, timestamps: np.ndarray, radar: RadarConfig,
                   info: dict[str, Any] | None = None,
                   events: list[tuple[float, str]] | None = None) -> Path:
    """Save raw frames to a compressed .npz (see Recording for the fields).

    Event times use the same clock as timestamps; both are stored relative to
    the first frame.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    timestamps = np.asarray(timestamps, dtype=np.float64)
    start = float(timestamps[0]) if timestamps.size else 0.0
    events = [(t - start, kind) for t, kind in (events or [])]
    np.savez_compressed(
        path,
        version=np.int32(RECORDING_VERSION),
        frames=np.asarray(frames, dtype=np.float32),
        timestamps=timestamps - start,
        radar_config=np.array(json.dumps(dataclasses.asdict(radar))),
        info=np.array(json.dumps(info or {})),
        events_t=np.array([t for t, _ in events], dtype=np.float64),
        events_kind=np.array([k for _, k in events], dtype="U16"),
    )
    return path


def load_recording(path: Path) -> Recording:
    with np.load(Path(path), allow_pickle=False) as z:
        version = int(z["version"])
        if version != RECORDING_VERSION:
            raise ValueError(f"{path}: recording version {version}, expected {RECORDING_VERSION}")
        return Recording(
            frames=z["frames"],
            timestamps=z["timestamps"],
            radar=RadarConfig(**json.loads(str(z["radar_config"]))),
            info=json.loads(str(z["info"])),
            events=[(float(t), str(k)) for t, k in zip(z["events_t"], z["events_kind"])],
        )


class ReplaySource:
    """FrameSource that plays a recording (as fast as the caller reads it)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.recording = load_recording(self.path)

    @property
    def radar(self) -> RadarConfig:
        """The radar settings the recording was made with."""
        return self.recording.radar

    def frames(self) -> Iterator[Frame]:
        for t, data in zip(self.recording.timestamps, self.recording.frames):
            yield Frame(float(t), data)

    def close(self) -> None:
        pass
