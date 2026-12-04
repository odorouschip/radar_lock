"""calibrate.py: thresholds from empty + seated segments, on simulated data."""

import dataclasses
import functools
import math

import numpy as np
import pytest

from autolock import calibrate as cal_mod
from autolock.calibrate import (Calibration, CalibrationError, calibrate, calibrate_stream,
                                features_of_recording, load_calibration, save_calibration)
from autolock.config import load_config
from autolock.processing import Features
from autolock.radar import save_recording
from autolock.simulate import SCENARIOS, SimulatedSource, ground_truth

CFG = load_config()


@functools.cache
def arrive_calibration() -> Calibration:
    return calibrate_stream(SimulatedSource("arrive", CFG.radar, seed=3).frames(), CFG, out=lambda _: None)


def feats(micro, macro=-80.0, breathing=math.nan, n=50):
    return [Features(i * 0.05, macro, micro, breathing, math.nan) for i in range(n)]


def test_thresholds_sit_between_empty_and_seated():
    cal = arrive_calibration()
    th, m = cal.thresholds, cal.measured
    assert m["empty_micro_db"] < th.micro_floor_db < th.micro_db < m["seated_micro_db"]
    assert th.macro_db > max(m["empty_macro_db"], m["seated_macro_db"])
    assert m["empty_breathing_db"] < th.breathing_db < m["seated_breathing_db"]


def test_fails_when_seat_states_overlap():
    with pytest.raises(CalibrationError, match="only"):
        calibrate(feats(-90.0), feats(-85.0), CFG)


def test_micro_threshold_never_below_floor():
    sep = CFG.calibration.min_separation_db
    cal = calibrate(feats(-90.0), feats(-90.0 + sep), CFG)
    assert cal.thresholds.micro_db >= cal.thresholds.micro_floor_db


def test_breathing_kept_from_config_without_data():
    cal = calibrate(feats(-90.0), feats(-40.0), CFG)
    assert cal.thresholds.breathing_db == CFG.thresholds.breathing_db
    assert cal.notes and "breathing_db kept" in cal.notes[0]


def test_stream_that_ends_early_fails():
    short = SimulatedSource("empty", CFG.radar).frames()
    frames = (f for f in short if f.timestamp < 12.0)
    with pytest.raises(CalibrationError, match="ended"):
        calibrate_stream(frames, CFG, out=lambda _: None)


def test_save_and_load_round_trip(tmp_path):
    cal = arrive_calibration()
    path = save_calibration(tmp_path / "calibration.toml", cal, "test")
    assert load_calibration(path) == cal.thresholds


@pytest.mark.parametrize("name, locks", [("walkaway", 1), ("slow_leave", 1), ("seated", 0),
                                          ("walkby", 0), ("walkby_empty", 1), ("return", 1)])
def test_calibrated_thresholds_handle_every_scenario(name, locks):
    from autolock.processing import Processor
    from autolock.state_machine import PresenceStateMachine, classify

    cfg = dataclasses.replace(CFG, thresholds=arrive_calibration().thresholds)
    proc = Processor(cfg)
    machine = PresenceStateMachine(cfg.timing, start_time=0.0)
    lock_times = []
    for frame in SimulatedSource(name, cfg.radar, seed=5).frames():
        tr = machine.update(frame.timestamp, *classify(proc.process(frame), cfg.thresholds))
        if tr and tr.lock:
            lock_times.append(frame.timestamp)
    assert len(lock_times) == locks
    left = [t for t, k in ground_truth(SCENARIOS[name], cfg.processing.seat_max_m) if k == "left"]
    for lock_t in lock_times:
        assert 0 < lock_t - max(t for t in left if t <= lock_t) <= 15.0


def test_calibrate_from_recordings(tmp_path):
    def record(name, seconds):
        frames = [f for f in SimulatedSource(name, CFG.radar).frames() if f.timestamp < seconds]
        return save_recording(tmp_path / f"{name}.npz", np.stack([f.data for f in frames]),
                              np.array([f.timestamp for f in frames]), CFG.radar)

    empty, rec_cfg = features_of_recording(record("empty", 15.0), CFG)
    seated, _ = features_of_recording(record("seated", 15.0), CFG)
    assert min(f.t for f in empty) >= CFG.calibration.prepare_s
    cal = calibrate(empty, seated, rec_cfg)
    assert cal.measured["seated_micro_db"] - cal.measured["empty_micro_db"] > 40


def test_cli_simulate_writes_file(tmp_path, capsys):
    out = tmp_path / "cal.toml"
    assert cal_mod.main(["--simulate", "--out", str(out)]) == 0
    assert out.exists() and "calibrated" in capsys.readouterr().out


def test_micro_threshold_follows_fraction():
    cal = calibrate(feats(-90.0), feats(-50.0), CFG)
    assert cal.thresholds.micro_db == pytest.approx(-90.0 + CFG.calibration.micro_fraction * 40.0, abs=0.1)


def test_burst_threshold_ignores_rare_big_movements():
    # Sitting down still in progress for 5% of the seated segment must not lift the
    # burst threshold above a real stand-up (about -43 dB on the real radar).
    seated = feats(-55.0, macro=-68.0, n=190) + feats(-55.0, macro=-35.0, n=10)
    cal = calibrate(feats(-90.0, macro=-76.0), seated, CFG)
    assert cal.thresholds.macro_db == pytest.approx(-68.0 + CFG.calibration.macro_margin_db, abs=0.1)
    assert cal.thresholds.macro_db < -43.0
