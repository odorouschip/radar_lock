"""Synthetic FMCW radar frames for developing and testing without hardware.

Each scenario places point reflectors in front of the radar: the user's chest
(with breathing and small fidgets), a chair back, a wall, and optional
passers-by. For each chirp the beat signal of every reflector is synthesised as

    A * cos(2*pi * f_beat * n / fs + 4*pi * f0 * R / c + rx_phase)

with f_beat = 2 * slope * R / c, so range, Doppler and breathing phase all come
out of the same physics the real radar sees.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator

import numpy as np

from autolock.config import SPEED_OF_LIGHT, RadarConfig
from autolock.radar import Frame

# Scene constants for the synthetic room (simulation only, not tunables).
SEATED_RANGE_M = 0.50
PERSON_AMPLITUDE = 0.05  # reflection amplitude at SEATED_RANGE_M, falls off as 1/R^2
CHAIR_RANGE_M = 0.80
CHAIR_AMPLITUDE = 0.005
WALL_RANGE_M = 2.0
WALL_AMPLITUDE = 0.03
NOISE_STD = 0.001
BREATHING_AMPLITUDE_M = 0.0025
FIDGET_RMS_M = 0.002
WALK_SPEED_MPS = 1.2

Keyframes = list[tuple[float, float]]  # (time s, range m)


@dataclass(frozen=True)
class Passer:
    """Someone walking past the desk, closest to the radar at t_closest_s."""

    t_closest_s: float
    distance_m: float
    speed_mps: float = WALK_SPEED_MPS

    def position(self, t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Range (m) and angle (rad) at times t."""
        along = self.speed_mps * (t - self.t_closest_s)
        return np.hypot(self.distance_m, along), np.arctan2(along, self.distance_m)


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    duration_s: float
    user_path: Keyframes | None  # None = seat empty throughout
    passers: tuple[Passer, ...] = field(default_factory=tuple)


def _min_jerk(u: np.ndarray) -> np.ndarray:
    u = np.clip(u, 0.0, 1.0)
    return u**3 * (10 - 15 * u + 6 * u**2)


def path_range(t: np.ndarray, keys: Keyframes) -> np.ndarray:
    """Smoothly interpolate range between keyframes (min-jerk per segment)."""
    t = np.asarray(t, dtype=float)
    r = np.full(t.shape, keys[0][1])
    for (t0, r0), (t1, r1) in zip(keys, keys[1:]):
        seg = r0 + (r1 - r0) * _min_jerk((t - t0) / (t1 - t0))
        r = np.where(t >= t0, seg, r)
    return r


def _stand_up_and_leave(t: float) -> Keyframes:
    """Stand up (0.5 -> 1.0 m in 1 s, peak ~0.9 m/s), then walk out of range."""
    return [(t, SEATED_RANGE_M), (t + 1.0, 1.0), (t + 3.0, 3.0)]


SCENARIOS: dict[str, Scenario] = {
    s.name: s
    for s in [
        Scenario("empty", "Empty seat for 30 s: chair and wall only.", 30.0, None),
        Scenario(
            "seated",
            "User seated for 60 s, leans back quickly at 30 s (a burst) and stays.",
            60.0,
            [(0.0, SEATED_RANGE_M), (30.0, SEATED_RANGE_M), (30.4, 0.65), (31.5, 0.65),
             (32.5, SEATED_RANGE_M)],
        ),
        Scenario(
            "walkaway",
            "User seated, stands up at 20 s and walks away.",
            40.0,
            [(0.0, SEATED_RANGE_M), *_stand_up_and_leave(20.0)],
        ),
        Scenario(
            "slow_leave",
            "User slides out slowly from 20 s (no sharp stand-up), then walks off.",
            50.0,
            [(0.0, SEATED_RANGE_M), (20.0, SEATED_RANGE_M), (27.0, 1.2), (29.0, 3.0)],
        ),
        Scenario(
            "walkby",
            "User seated for 60 s while people pass at 1.0, 1.5 and 2.0 m.",
            60.0,
            [(0.0, SEATED_RANGE_M)],
            (Passer(12.0, 1.0), Passer(27.0, 1.5), Passer(42.0, 2.0)),
        ),
        Scenario(
            "walkby_empty",
            "User leaves at 10 s; people pass at 1.0 m and 1.5 m just after.",
            35.0,
            [(0.0, SEATED_RANGE_M), *_stand_up_and_leave(10.0)],
            (Passer(13.0, 1.0), Passer(16.0, 1.5)),
        ),
        Scenario(
            "arrive",
            "Seat empty for 15 s, then the user walks in and sits down (startup calibration).",
            40.0,
            [(0.0, 3.0), (15.0, 3.0), (17.0, 1.0), (18.5, SEATED_RANGE_M)],
        ),
        Scenario(
            "return",
            "User leaves at 15 s, comes back and sits down at about 33 s.",
            50.0,
            [(0.0, SEATED_RANGE_M), *_stand_up_and_leave(15.0), (30.0, 3.0), (32.0, 1.0),
             (33.5, SEATED_RANGE_M)],
        ),
    ]
}


def ground_truth(scenario: Scenario, seat_max_m: float, step_s: float = 0.01) -> list[tuple[float, str]]:
    """Times the user's body crosses out of ("left") or into ("returned") the seat zone."""
    if scenario.user_path is None:
        return []
    t = np.arange(0.0, scenario.duration_s, step_s)
    inside = path_range(t, scenario.user_path) <= seat_max_m
    events = []
    for i in np.flatnonzero(inside[1:] != inside[:-1]) + 1:
        events.append((float(t[i]), "returned" if inside[i] else "left"))
    return events


class SimulatedSource:
    """FrameSource that synthesises raw ADC frames for a scenario."""

    def __init__(self, scenario: Scenario | str, radar: RadarConfig, seed: int = 0):
        self.scenario = SCENARIOS[scenario] if isinstance(scenario, str) else scenario
        self.radar = radar
        self.rng = np.random.default_rng(seed)
        r = radar
        self._n = np.arange(r.samples_per_chirp) / r.sample_rate_hz  # fast time (s)
        self._chirp_t = np.arange(r.chirps_per_frame) * r.chirp_repetition_time_s
        self._rx = np.arange(r.num_rx)
        self._max_range = 0.95 * r.max_range_m  # beyond this the IF filter removes it
        # Per-run breathing rate and a smooth random fidget track, sampled at 100 Hz.
        self._breath_hz = self.rng.uniform(0.2, 0.3)
        self._breath_phase = self.rng.uniform(0, 2 * np.pi)
        steps = int(self.scenario.duration_s * 100) + 200
        walk = np.cumsum(self.rng.normal(size=steps))
        kernel = np.hanning(201)
        smooth = np.convolve(walk - walk.mean(), kernel / kernel.sum(), mode="same")
        smooth -= np.convolve(smooth, np.ones(1001) / 1001, mode="same")  # remove slow drift
        self._fidget = FIDGET_RMS_M * smooth / (smooth.std() + 1e-12)

    def frames(self) -> Iterator[Frame]:
        n_frames = int(round(self.scenario.duration_s * self.radar.frame_rate_hz))
        for i in range(n_frames):
            t = i * self.radar.frame_period_s
            yield Frame(timestamp=t, data=self.frame_at(t))

    def close(self) -> None:
        pass

    def frame_at(self, t: float) -> np.ndarray:
        """Raw ADC frame (num_rx, chirps, samples) starting at time t."""
        r = self.radar
        tc = t + self._chirp_t
        data = self.rng.normal(scale=NOISE_STD, size=(r.num_rx, r.chirps_per_frame, r.samples_per_chirp))
        ones = np.ones_like(tc)
        self._add(data, CHAIR_RANGE_M * ones, CHAIR_AMPLITUDE * ones, 0.0)
        self._add(data, WALL_RANGE_M * ones, WALL_AMPLITUDE * ones, 0.0)
        if self.scenario.user_path is not None:
            rng_m = path_range(tc, self.scenario.user_path) + self._micro_motion(tc)
            self._add(data, rng_m, self._person_amplitude(rng_m), 0.0)
        for p in self.scenario.passers:
            rng_m, angle = p.position(tc)
            self._add(data, rng_m, self._person_amplitude(rng_m), float(angle.mean()))
        return data

    def _micro_motion(self, tc: np.ndarray) -> np.ndarray:
        breathing = BREATHING_AMPLITUDE_M * np.sin(2 * np.pi * self._breath_hz * tc + self._breath_phase)
        idx = np.clip((tc * 100).astype(int), 0, len(self._fidget) - 1)
        return breathing + self._fidget[idx]

    def _person_amplitude(self, rng_m: np.ndarray) -> np.ndarray:
        amp = PERSON_AMPLITUDE * (SEATED_RANGE_M / rng_m) ** 2
        return np.where(rng_m < self._max_range, amp, 0.0)

    def _add(self, data: np.ndarray, rng_m: np.ndarray, amp: np.ndarray, angle: float) -> None:
        """Add one reflector; rng_m and amp are per chirp."""
        r = self.radar
        if not np.any(amp):
            return
        f_beat = 2 * r.slope_hz_per_s * rng_m / SPEED_OF_LIGHT  # (chirps,)
        carrier = 4 * np.pi * r.start_frequency_hz * rng_m / SPEED_OF_LIGHT  # (chirps,)
        rx_phase = np.pi * self._rx * np.sin(angle)  # half-wavelength spaced receivers
        arg = (2 * np.pi * f_beat[None, :, None] * self._n[None, None, :]
               + carrier[None, :, None] + rx_phase[:, None, None])
        data += amp[None, :, None] * np.cos(arg)
