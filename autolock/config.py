"""Load config.toml into typed, immutable dataclasses."""

from __future__ import annotations

import dataclasses
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SPEED_OF_LIGHT = 299_792_458.0  # m/s

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"


@dataclass(frozen=True)
class RadarConfig:
    """FMCW chirp and frame settings."""

    start_frequency_hz: float
    end_frequency_hz: float
    sample_rate_hz: float
    samples_per_chirp: int
    chirps_per_frame: int
    chirp_repetition_time_s: float
    frame_rate_hz: float
    num_rx: int
    tx_power_level: int  # SDK-only settings below; the simulator ignores them
    if_gain_db: int
    lp_cutoff_hz: int
    hp_cutoff_hz: int

    @property
    def bandwidth_hz(self) -> float:
        return self.end_frequency_hz - self.start_frequency_hz

    @property
    def center_frequency_hz(self) -> float:
        return 0.5 * (self.start_frequency_hz + self.end_frequency_hz)

    @property
    def wavelength_m(self) -> float:
        return SPEED_OF_LIGHT / self.center_frequency_hz

    @property
    def chirp_duration_s(self) -> float:
        """Time spent sampling one chirp."""
        return self.samples_per_chirp / self.sample_rate_hz

    @property
    def slope_hz_per_s(self) -> float:
        return self.bandwidth_hz / self.chirp_duration_s

    @property
    def range_resolution_m(self) -> float:
        """Range-FFT bin spacing, c / 2B."""
        return SPEED_OF_LIGHT / (2.0 * self.bandwidth_hz)

    @property
    def max_range_m(self) -> float:
        """Largest range in the real-valued range FFT (Nyquist bin)."""
        return self.range_resolution_m * (self.samples_per_chirp // 2)

    @property
    def velocity_resolution_mps(self) -> float:
        return self.wavelength_m / (2.0 * self.chirps_per_frame * self.chirp_repetition_time_s)

    @property
    def max_velocity_mps(self) -> float:
        return self.wavelength_m / (4.0 * self.chirp_repetition_time_s)

    @property
    def frame_period_s(self) -> float:
        return 1.0 / self.frame_rate_hz


@dataclass(frozen=True)
class ProcessingConfig:
    """Seat gate and signal-processing windows."""

    seat_min_m: float
    seat_max_m: float
    macro_min_speed_mps: float
    micro_window_s: float
    breathing_window_s: float
    breathing_min_window_s: float
    breathing_band_low_hz: float
    breathing_band_high_hz: float
    breathing_rx: int


@dataclass(frozen=True)
class Thresholds:
    """Feature thresholds in dB."""

    macro_db: float
    micro_db: float
    micro_floor_db: float
    breathing_db: float


@dataclass(frozen=True)
class TimingConfig:
    """State-machine timers, in seconds."""

    quiet_s: float
    quiet_after_burst_s: float
    grace_after_burst_s: float
    grace_no_burst_s: float
    rearm_s: float
    burst_hold_s: float
    watchdog_s: float


@dataclass(frozen=True)
class CalibrationConfig:
    """Startup calibration: empty-seat and seated segments -> thresholds."""

    prepare_s: float
    seated_prepare_s: float
    empty_s: float
    seated_s: float
    floor_margin_db: float
    micro_fraction: float
    macro_percentile: float
    macro_margin_db: float
    min_separation_db: float


@dataclass(frozen=True)
class RoomConfig:
    """Room-motion watch with the ESP32 Wi-Fi CSI boards (autolock/room.py)."""

    baud: int
    window_s: float
    motion_db: float
    ignore_after_lock_s: float
    ignore_before_return_s: float
    min_motion_s: float
    silent_s: float


@dataclass(frozen=True)
class Config:
    radar: RadarConfig
    processing: ProcessingConfig
    thresholds: Thresholds
    timing: TimingConfig
    calibration: CalibrationConfig
    room: RoomConfig


_SECTIONS: dict[str, type] = {
    "radar": RadarConfig,
    "processing": ProcessingConfig,
    "thresholds": Thresholds,
    "timing": TimingConfig,
    "calibration": CalibrationConfig,
    "room": RoomConfig,
}


def build_section(cls: type, section: str, values: dict[str, Any]) -> Any:
    """Build one config dataclass from a TOML table, rejecting unknown or missing keys."""
    fields = {f.name: f for f in dataclasses.fields(cls)}
    unknown = set(values) - set(fields)
    missing = set(fields) - set(values)
    if unknown:
        raise ValueError(f"[{section}] unknown keys: {sorted(unknown)}")
    if missing:
        raise ValueError(f"[{section}] missing keys: {sorted(missing)}")
    kwargs = {}
    for name, field in fields.items():
        value = values[name]
        kwargs[name] = int(value) if field.type == "int" else float(value)
    return cls(**kwargs)


def load_config(path: Path | str | None = None) -> Config:
    """Load and validate a config file (default: config.toml at the repo root)."""
    path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    with path.open("rb") as f:
        data = tomllib.load(f)
    unknown = set(data) - set(_SECTIONS)
    if unknown:
        raise ValueError(f"unknown config sections: {sorted(unknown)}")
    parts = {name: build_section(cls, name, data.get(name, {})) for name, cls in _SECTIONS.items()}
    cfg = Config(**parts)
    _validate(cfg)
    return cfg


def _validate(cfg: Config) -> None:
    p, r, t = cfg.processing, cfg.radar, cfg.timing
    if not 0 <= p.seat_min_m < p.seat_max_m <= r.max_range_m:
        raise ValueError("seat zone must satisfy 0 <= seat_min_m < seat_max_m <= radar max range")
    if not 0 < p.breathing_band_low_hz < p.breathing_band_high_hz < r.frame_rate_hz / 2:
        raise ValueError("breathing band must lie between 0 and the frame Nyquist rate")
    if not 0 <= p.breathing_rx < r.num_rx:
        raise ValueError("breathing_rx must index an existing receive antenna")
    if r.chirps_per_frame * r.chirp_repetition_time_s >= r.frame_period_s:
        raise ValueError("chirps do not fit in one frame period: lower chirps or frame rate")
    if p.breathing_min_window_s > p.breathing_window_s:
        raise ValueError("breathing_min_window_s must not exceed breathing_window_s")
    if any(v <= 0 for v in dataclasses.asdict(t).values()):
        raise ValueError("all [timing] values must be positive")
    c = cfg.calibration
    if min(c.empty_s, c.seated_s) <= 0 or min(c.prepare_s, c.seated_prepare_s) < p.micro_window_s:
        raise ValueError("calibration segments must be positive and countdowns >= micro_window_s")
    rm = cfg.room
    if min(rm.window_s, rm.min_motion_s, rm.silent_s) <= 0 or rm.baud <= 0:
        raise ValueError("[room] window_s, min_motion_s, silent_s and baud must be positive")
    if not 0 < c.micro_fraction < 1 or not 50 <= c.macro_percentile <= 100:
        raise ValueError("micro_fraction must be in (0, 1) and macro_percentile in [50, 100]")
