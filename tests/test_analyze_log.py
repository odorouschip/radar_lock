"""scripts/analyze_log.py on simulated runs and hand-written logs."""

import csv
import importlib.util
import sys
from pathlib import Path

import pytest

from autolock import run as run_mod
from autolock.config import load_config
from autolock.logger import COLUMNS, CsvLogger
from autolock.simulate import SCENARIOS, SimulatedSource, ground_truth

CFG = load_config()
spec = importlib.util.spec_from_file_location(
    "analyze_log", Path(__file__).resolve().parent.parent / "scripts" / "analyze_log.py")
analyze_log = importlib.util.module_from_spec(spec)
sys.modules["analyze_log"] = analyze_log  # needed by its dataclasses
spec.loader.exec_module(analyze_log)


def simulated_log(tmp_path, name):
    path = tmp_path / f"{name}.csv"
    scenario = SCENARIOS[name]
    with CsvLogger(path) as logger:
        run_mod.run(SimulatedSource(scenario, CFG.radar), CFG, logger,
                    ground_truth_events=ground_truth(scenario, CFG.processing.seat_max_m),
                    out=lambda _: None)
    return path


def write_log(path, duration_s, events):
    """Frame rows every 0.5 s; events: {t: "event"}."""
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        t = 0.0
        while t <= duration_s:
            w.writerow([f"{t:.3f}", "-80", "-40", "nan", 1, 0, "Present", events.get(t, "")])
            t += 0.5
    return path


def stats(path):
    return analyze_log.analyze(analyze_log.parse_log(path), max_latency_s=15.0)


def test_walkaway_latency_from_simulated_run(tmp_path):
    s = stats(simulated_log(tmp_path, "walkaway"))
    assert len(s.latencies) == 1 and 2.0 <= s.latencies[0] <= 5.0
    assert s.false_locks == [] and s.missed == []
    (t_left, _), = ground_truth(SCENARIOS["walkaway"], CFG.processing.seat_max_m)
    assert s.seated_s == pytest.approx(t_left, abs=0.1)


def test_return_rearms(tmp_path):
    s = stats(simulated_log(tmp_path, "return"))
    assert s.returns_while_away == 1 and s.rearms == 1


def test_lock_while_seated_is_false_lock(tmp_path):
    log = write_log(tmp_path / "a.csv", 100, {40.0: "Checking->Away;lock:dry-run:ok"})
    s = stats(log)
    assert s.false_locks == [40.0] and s.latencies == []


def test_missed_and_too_short_departures(tmp_path):
    missed = write_log(tmp_path / "missed.csv", 60, {10.0: "ground_truth:left"})
    short = write_log(tmp_path / "short.csv", 60, {55.0: "ground_truth:left"})
    assert stats(missed).missed == [10.0]
    s = stats(short)
    assert s.missed == [] and s.too_short == 1


def test_watchdog_lock_is_not_a_walkaway_lock(tmp_path):
    log = write_log(tmp_path / "w.csv", 20, {20.0: "watchdog:no radar frame for 5.0 s;lock:dry-run:ok"})
    s = stats(log)
    assert s.watchdog_locks == 1 and s.false_locks == []


def test_report_pass_and_fail(tmp_path):
    good = stats(simulated_log(tmp_path, "walkaway"))
    text, ok = analyze_log.report([good], 5.0, 15.0, 1.0)
    assert ok and "PASS" in text
    bad = stats(write_log(tmp_path / "bad.csv", 100, {40.0: "Checking->Away;lock:dry-run:ok"}))
    text, ok = analyze_log.report([good, bad], 5.0, 15.0, 1.0)
    assert not ok and "FAIL" in text


def test_main_on_folder(tmp_path, capsys):
    simulated_log(tmp_path, "walkaway")
    simulated_log(tmp_path, "seated")
    assert analyze_log.main([str(tmp_path)]) == 0
    assert "Overall: 1 departures" in capsys.readouterr().out
    assert analyze_log.main([str(tmp_path / "empty_dir_does_not_exist")]) == 2
