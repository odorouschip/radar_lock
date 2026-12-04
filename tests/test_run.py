"""End-to-end: simulator -> processing -> state machine -> dry-run lock -> CSV log."""

import csv
import functools
import tempfile
from pathlib import Path

import pytest

from autolock import lock, run as run_mod
from autolock.config import load_config
from autolock.logger import COLUMNS, CsvLogger
from autolock.simulate import SCENARIOS, SimulatedSource, ground_truth
from autolock.state_machine import State

CFG = load_config()


@pytest.fixture(autouse=True)
def never_really_lock(monkeypatch):
    """Fail loudly if any test reaches an OS lock command."""
    def forbidden(*args, **kwargs):
        raise AssertionError("tests must never call the OS lock command")

    monkeypatch.setattr(lock.subprocess, "run", forbidden)
    monkeypatch.setattr(lock, "_lock_windows", forbidden)


@functools.cache
def simulate(name: str, seed: int = 0):
    log_path = Path(tempfile.mkdtemp()) / "run.csv"
    scenario = SCENARIOS[name]
    truth = ground_truth(scenario, CFG.processing.seat_max_m)
    with CsvLogger(log_path) as logger:
        summary = run_mod.run(SimulatedSource(scenario, CFG.radar, seed=seed), CFG, logger,
                              ground_truth_events=truth, out=lambda _: None)
    with log_path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return summary, truth, rows


def latencies(summary, truth):
    left = [t for t, kind in truth if kind == "left"]
    return [lock_t - max(t for t in left if t <= lock_t) for lock_t in summary.lock_times]


@pytest.mark.parametrize("seed", range(5))
def test_walkaway_locks_about_5_s_after_leaving(seed):
    summary, truth, _ = simulate("walkaway", seed)
    (latency,) = latencies(summary, truth)
    assert 2.0 <= latency <= 5.0


def test_slow_leave_locks_within_15_s():
    summary, truth, _ = simulate("slow_leave")
    (latency,) = latencies(summary, truth)
    assert latency <= 15.0


@pytest.mark.parametrize("name", ["seated", "walkby"])
def test_seated_user_is_never_locked(name):
    summary, _, _ = simulate(name)
    assert summary.lock_times == [] and summary.transitions == []


def test_walkby_after_leaving_does_not_delay_lock():
    summary, truth, _ = simulate("walkby_empty")
    (latency,) = latencies(summary, truth)
    assert latency <= 5.0


def test_return_rearms():
    summary, _, _ = simulate("return")
    assert [tr.new for tr in summary.transitions] == [State.CHECKING, State.AWAY, State.PRESENT]
    assert len(summary.lock_times) == 1


def test_empty_seat_never_counted_as_present():
    _, _, rows = simulate("empty")
    frames = [r for r in rows if r["micro_db"]]
    assert frames and all(r["evidence"] == "0" for r in frames)


def test_log_has_every_frame_and_the_lock():
    summary, _, rows = simulate("walkaway")
    assert list(rows[0].keys()) == COLUMNS
    frames = [r for r in rows if r["micro_db"]]
    assert len(frames) == summary.frames
    locks = [r for r in rows if "lock:dry-run:ok" in r["event"]]
    assert len(locks) == 1 and locks[0]["state"] == "Away"
    assert any(r["event"] == "ground_truth:left" for r in rows)


def test_main_simulate_prints_would_lock(tmp_path, capsys):
    assert run_mod.main(["--simulate", "walkaway", "--log-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "WOULD LOCK" in out and "dry run" in out
    assert len(list(tmp_path.glob("*.csv"))) == 1


def test_main_without_source_explains_and_fails(capsys):
    assert run_mod.main([]) == 2
    assert "--simulate" in capsys.readouterr().err
