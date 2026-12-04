import functools

import numpy as np
import pytest

from autolock.config import load_config
from autolock.processing import Processor
from autolock.radar import Frame
from autolock.simulate import SCENARIOS, Passer, Scenario, SimulatedSource, ground_truth

CFG = load_config()
TH = CFG.thresholds


@functools.cache
def features(scenario_name: str) -> dict[str, np.ndarray]:
    scenario = SCENARIOS.get(scenario_name) or EXTRA[scenario_name]
    proc = Processor(CFG)
    rows = [proc.process(f) for f in SimulatedSource(scenario, CFG.radar, seed=7).frames()]
    return {
        "t": np.array([r.t for r in rows]),
        "macro": np.array([r.macro_db for r in rows]),
        "micro": np.array([r.micro_db for r in rows]),
        "breathing": np.array([r.breathing_db for r in rows]),
    }


EXTRA = {
    "passers_only": Scenario(
        "passers_only", "Empty seat, people walking past at 1.0 and 1.5 m.", 20.0, None,
        (Passer(6.0, 1.0), Passer(14.0, 1.5)),
    ),
}


def test_seat_gate_bins():
    proc = Processor(CFG)
    seat_ranges = proc.ranges_m[proc.seat_bins]
    assert seat_ranges.min() >= CFG.processing.seat_min_m
    assert seat_ranges.max() <= CFG.processing.seat_max_m
    assert seat_ranges.min() - CFG.processing.seat_min_m < CFG.radar.range_resolution_m


def test_rejects_wrong_frame_shape():
    with pytest.raises(ValueError, match="frame shape"):
        Processor(CFG).process(Frame(0.0, np.zeros((1, 2, 3))))


def test_empty_seat_shows_no_presence():
    f = features("empty")
    settled = f["t"] > 0.5
    assert np.all(f["micro"][settled] < TH.micro_floor_db)
    assert np.all(f["macro"] < TH.macro_db)


def test_seated_user_shows_presence_and_breathing():
    f = features("seated")
    settled = f["t"] > 0.5
    assert np.all(f["micro"][settled] >= TH.micro_db)
    breathing = f["breathing"][~np.isnan(f["breathing"])]
    assert breathing.size > 0 and np.all(breathing >= TH.breathing_db)


def test_breathing_absent_on_empty_seat():
    breathing = features("empty")["breathing"]
    breathing = breathing[~np.isnan(breathing)]
    assert breathing.size > 0 and np.all(breathing < TH.breathing_db)


def test_burst_only_on_fast_movement():
    f = features("seated")
    burst_t = f["t"][f["macro"] >= TH.macro_db]
    assert burst_t.size > 0
    assert burst_t.min() >= 30.0 and burst_t.max() <= 33.0  # the quick lean-back only


def test_walkaway_burst_then_micro_drops_to_floor():
    f = features("walkaway")
    (t_left, _), = ground_truth(SCENARIOS["walkaway"], CFG.processing.seat_max_m)
    burst_t = f["t"][f["macro"] >= TH.macro_db]
    assert burst_t.size > 0 and 20.0 <= burst_t.min() <= t_left
    after = f["t"] > t_left + CFG.processing.micro_window_s + 1.0
    assert np.all(f["micro"][after] < TH.micro_floor_db)


def test_burst_clears_breathing_history():
    f = features("walkaway")
    burst_t = f["t"][f["macro"] >= TH.macro_db].max()
    no_breathing_until = burst_t + CFG.processing.breathing_min_window_s - 0.1
    window = (f["t"] > burst_t) & (f["t"] < no_breathing_until)
    assert np.all(np.isnan(f["breathing"][window]))


def test_passers_outside_seat_zone_are_ignored():
    f = features("passers_only")
    settled = f["t"] > 0.5
    assert np.all(f["micro"][settled] < TH.micro_floor_db)
    assert np.all(f["macro"] < TH.macro_db)
