import numpy as np
import pytest

from autolock.config import load_config
from autolock.simulate import SCENARIOS, WALL_RANGE_M, SimulatedSource, ground_truth

CFG = load_config()


def test_frame_shape_and_timestamps():
    src = SimulatedSource("seated", CFG.radar)
    frames = list(src.frames())
    r = CFG.radar
    assert len(frames) == round(SCENARIOS["seated"].duration_s * r.frame_rate_hz)
    assert frames[0].data.shape == (r.num_rx, r.chirps_per_frame, r.samples_per_chirp)
    assert frames[1].timestamp == pytest.approx(r.frame_period_s)


def test_static_reflector_lands_in_correct_range_bin():
    data = SimulatedSource("empty", CFG.radar).frame_at(0.0)
    spectrum = np.abs(np.fft.rfft(data * np.hanning(data.shape[-1]), axis=-1)).mean(axis=(0, 1))
    far = np.arange(spectrum.size) * CFG.radar.range_resolution_m > 1.2
    peak_range = np.flatnonzero(far)[spectrum[far].argmax()] * CFG.radar.range_resolution_m
    assert peak_range == pytest.approx(WALL_RANGE_M, abs=CFG.radar.range_resolution_m)


def test_same_seed_is_reproducible():
    a = SimulatedSource("walkaway", CFG.radar, seed=3).frame_at(5.0)
    b = SimulatedSource("walkaway", CFG.radar, seed=3).frame_at(5.0)
    np.testing.assert_array_equal(a, b)


def test_ground_truth_events():
    seat_max = CFG.processing.seat_max_m
    assert ground_truth(SCENARIOS["seated"], seat_max) == []
    (t_left, kind), = ground_truth(SCENARIOS["walkaway"], seat_max)
    assert kind == "left" and 20.0 < t_left < 21.0
    kinds = [k for _, k in ground_truth(SCENARIOS["return"], seat_max)]
    assert kinds == ["left", "returned"]
