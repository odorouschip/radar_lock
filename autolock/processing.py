"""Turn raw radar frames into presence features (README "Signal processing pipeline").

Per frame:
1. Range FFT of every chirp (Hann window, DC removed).
2. Seat gate: keep range bins inside [seat_min_m, seat_max_m].
3. Static clutter removal: each seat bin's mean over the micro window is
   subtracted, so the chair, desk and walls cancel and only motion remains.
   (A separate, longer clutter window would keep a departed user in the mean
   and delay the lock by its length; see README.)
4. Macro-motion: Doppler FFT across chirps; energy above macro_min_speed_mps.
5. Micro-motion: power of the clutter-removed seat signal over micro_window_s,
   i.e. its variance.
6. Breathing: unwrap the phase of the strongest seat bin, convert to chest
   displacement (lambda * dphi / 4pi), band-pass, in-band power over
   breathing_window_s. The history is cleared after a macro-motion burst, so a
   departed user's breathing cannot linger.

All features are reported in dB: macro and micro relative to ADC full scale,
breathing relative to 1 mm^2.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import numpy as np
from scipy import signal

from autolock.config import Config
from autolock.radar import Frame

_POWER_FLOOR = 1e-30


def to_db(power: float) -> float:
    return 10.0 * math.log10(max(power, _POWER_FLOOR))


@dataclass(frozen=True)
class Features:
    t: float
    macro_db: float
    micro_db: float
    breathing_db: float  # NaN until enough breathing history exists
    breathing_range_m: float  # range of the bin used for breathing (NaN if none)


class Processor:
    """Stateful per-frame feature extractor. Feed frames in time order."""

    def __init__(self, cfg: Config):
        r, p = cfg.radar, cfg.processing
        self.cfg = cfg
        n_bins = r.samples_per_chirp // 2 + 1
        self.ranges_m = np.arange(n_bins) * r.range_resolution_m
        self.seat_bins = np.flatnonzero((self.ranges_m >= p.seat_min_m) & (self.ranges_m <= p.seat_max_m))
        if self.seat_bins.size == 0:
            raise ValueError("seat zone contains no range bins")

        range_win = np.hanning(r.samples_per_chirp + 1)[:-1]  # periodic Hann
        self._range_win = range_win / range_win.sum()
        dop_win = np.hanning(r.chirps_per_frame + 1)[:-1]
        self._dop_win = dop_win / dop_win.sum()
        velocity = np.fft.fftfreq(r.chirps_per_frame, d=r.chirp_repetition_time_s) * r.wavelength_m / 2
        self._fast = np.abs(velocity) >= p.macro_min_speed_mps
        if not self._fast.any():
            raise ValueError("macro_min_speed_mps is above the radar's maximum speed")

        fps = r.frame_rate_hz
        self._micro = deque(maxlen=max(2, round(p.micro_window_s * fps)))
        self._breath = deque(maxlen=round(p.breathing_window_s * fps))
        self._breath_min = round(p.breathing_min_window_s * fps)
        self._sos = signal.butter(2, [p.breathing_band_low_hz, p.breathing_band_high_hz],
                                  btype="bandpass", fs=fps, output="sos")
        self._disp_per_rad_mm = r.wavelength_m / (4 * math.pi) * 1000.0

    def range_profile(self, data: np.ndarray) -> np.ndarray:
        """Complex range FFT, shape (num_rx, chirps, range_bins)."""
        x = data - data.mean(axis=-1, keepdims=True)
        return np.fft.rfft(x * self._range_win, axis=-1)

    def process(self, frame: Frame) -> Features:
        r = self.cfg.radar
        expected = (r.num_rx, r.chirps_per_frame, r.samples_per_chirp)
        if frame.data.shape != expected:
            raise ValueError(f"frame shape {frame.data.shape} != expected {expected}")

        seat = self.range_profile(frame.data)[..., self.seat_bins]  # (rx, chirps, seat)

        # Macro-motion: Doppler energy at high speed, strongest seat bin.
        moving = seat - seat.mean(axis=1, keepdims=True)
        doppler = np.fft.fft(moving * self._dop_win[None, :, None], axis=1)
        fast_energy = (np.abs(doppler[:, self._fast, :]) ** 2).sum(axis=1).mean(axis=0)
        macro_db = to_db(float(fast_energy.max()))
        burst = macro_db >= self.cfg.thresholds.macro_db

        # Micro-motion: remove each bin's static mean over the window, then
        # average power over the window and receivers; strongest seat bin.
        slow = seat.mean(axis=1)  # slow-time sample per (rx, seat bin)
        self._micro.append(slow)
        hist = np.asarray(self._micro)
        clutter_removed = hist - hist.mean(axis=0)
        power = (np.abs(clutter_removed) ** 2).mean(axis=0).mean(axis=0)
        micro_db = to_db(float(power.max())) if len(hist) > 1 else to_db(0.0)

        # Breathing: restart the history after a burst.
        if burst:
            self._breath.clear()
        self._breath.append(slow[self.cfg.processing.breathing_rx])
        breathing_db, breathing_range = self._breathing()

        return Features(frame.timestamp, macro_db, micro_db, breathing_db, breathing_range)

    def _breathing(self) -> tuple[float, float]:
        if len(self._breath) < self._breath_min:
            return math.nan, math.nan
        hist = np.asarray(self._breath)  # (frames, seat bins)
        b = int(np.abs(hist).mean(axis=0).argmax())
        displacement = np.unwrap(np.angle(hist[:, b])) * self._disp_per_rad_mm
        filtered = signal.sosfiltfilt(self._sos, signal.detrend(displacement))
        return to_db(float(np.mean(filtered**2))), float(self.ranges_m[self.seat_bins[b]])
