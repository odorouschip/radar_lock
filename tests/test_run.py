"""End-to-end: simulator -> processing -> state machine -> dry-run lock -> CSV log."""

import csv
import functools
import tempfile
from pathlib import Path

import numpy as np
import pytest

from autolock import lock, run as run_mod
from autolock.config import load_config
from autolock.logger import COLUMNS, CsvLogger
from autolock.radar import FrameTimeout, RadarError, save_recording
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
    assert "WOULD LOCK (dry run" in out and "screen off" not in out
    assert len(list(tmp_path.glob("*.csv"))) == 1




# ------------------------------------------------------- replay, live, watchdog


def _record_walkaway(path):
    src = SimulatedSource("walkaway", CFG.radar, seed=0)
    frames = list(src.frames())
    truth = ground_truth(SCENARIOS["walkaway"], CFG.processing.seat_max_m)
    return save_recording(path, np.stack([f.data for f in frames]),
                          np.array([f.timestamp for f in frames]), CFG.radar, {"sensor": "sim"}, truth)


def test_replay_runs_full_pipeline(tmp_path, capsys):
    rec = _record_walkaway(tmp_path / "walkaway.npz")
    assert run_mod.main(["--replay", str(rec), "--log-dir", str(tmp_path / "logs")]) == 0
    out = capsys.readouterr().out
    assert "WOULD LOCK" in out and "Lock latency" in out


def test_replay_of_missing_file_fails_cleanly(tmp_path, capsys):
    assert run_mod.main(["--replay", str(tmp_path / "nope.npz")]) == run_mod.EXIT_USAGE
    assert "Cannot read recording" in capsys.readouterr().err


class DyingSource:
    """Yields some seated frames, then the radar goes silent."""

    def __init__(self, n_frames=60, error=FrameTimeout("no radar frame for 5.0 s")):
        self.inner = SimulatedSource("seated", CFG.radar)
        self.n_frames, self.error = n_frames, error
        self.closed = False
        self._stream = None

    def frames(self):
        # Like the real radar, a second frames() call continues the same stream.
        if self._stream is None:
            self._stream = enumerate(self.inner.frames())
        for i, f in self._stream:
            if i == self.n_frames:
                raise self.error
            yield f

    def close(self):
        self.closed = True


def test_watchdog_locks_once_and_stops(tmp_path):
    lines = []
    with CsvLogger(tmp_path / "log.csv") as logger:
        summary = run_mod.run(DyingSource(), CFG, logger, fail_safe=True, out=lines.append)
    assert summary.radar_error and summary.frames == 60
    assert any("WATCHDOG" in line for line in lines)
    assert sum("WOULD LOCK" in line for line in lines) == 1
    rows = list(csv.DictReader((tmp_path / "log.csv").open(newline="", encoding="utf-8")))
    assert "watchdog:" in rows[-1]["event"] and "lock:dry-run:ok" in rows[-1]["event"]


def test_radar_error_propagates_without_fail_safe(tmp_path):
    with CsvLogger(tmp_path / "log.csv") as logger, pytest.raises(RadarError):
        run_mod.run(DyingSource(), CFG, logger, out=lambda _: None)


class FakeKeys:
    def __init__(self, script):
        self.script = script  # frame index -> keys pressed
        self.i = 0

    def poll(self):
        self.i += 1
        return self.script.get(self.i, [])


def test_keys_log_ground_truth_and_quit(tmp_path):
    keys = FakeKeys({10: ["l"], 20: ["r"], 30: ["q"]})
    with CsvLogger(tmp_path / "log.csv") as logger:
        summary = run_mod.run(SimulatedSource("seated", CFG.radar), CFG, logger, keys=keys,
                              out=lambda _: None)
    assert [k for _, k in summary.truth] == ["left", "returned"]
    assert summary.frames == 29
    events = [r["event"] for r in csv.DictReader((tmp_path / "log.csv").open(newline="", encoding="utf-8"))]
    assert "ground_truth:left" in events and "ground_truth:returned" in events


class FakeLiveRadar(DyingSource):
    """Stands in for LiveRadar in main(): streams seated frames, then times out."""

    def __init__(self, radar, timeout_s, uuid=None):
        super().__init__(n_frames=40)

    def open(self):
        return {"sensor": "fake", "board_uuid": "x", "sdk_version": "0", "range_resolution_m": 0.0375}


def test_live_main_watchdog_exit_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run_mod, "LiveRadar", FakeLiveRadar)
    assert run_mod.main(["--log-dir", str(tmp_path), "--no-calibrate"]) == run_mod.EXIT_RADAR
    captured = capsys.readouterr()
    assert "live radar (fake" in captured.out and "WOULD LOCK" in captured.out
    assert "radar failed" in captured.err


def test_live_main_without_radar_explains(tmp_path, monkeypatch, capsys):
    class NoRadar(FakeLiveRadar):
        def open(self):
            raise RadarError("No radar found. Check that the BGT60TR13C board is plugged in")

    monkeypatch.setattr(run_mod, "LiveRadar", NoRadar)
    assert run_mod.main(["--log-dir", str(tmp_path)]) == run_mod.EXIT_RADAR
    assert "No radar found" in capsys.readouterr().err


class ArrivingLiveRadar(FakeLiveRadar):
    """Empty seat, the user walks in and sits (calibration), stays, then the radar dies."""

    def __init__(self, radar, timeout_s, uuid=None):
        super().__init__(radar, timeout_s, uuid)
        self.inner = SimulatedSource("arrive", CFG.radar)
        self.n_frames = 750  # 37.5 s: 30 s of calibration, then 7.5 s of normal running


def test_live_main_calibrates_at_startup(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run_mod, "LiveRadar", ArrivingLiveRadar)
    cal_path = tmp_path / "calibration.toml"
    code = run_mod.main(["--log-dir", str(tmp_path), "--save-calibration", str(cal_path)])
    out = capsys.readouterr().out
    assert code == run_mod.EXIT_RADAR  # the fake radar dies at the end
    assert "Measuring the empty seat" in out and "startup calibration" in out
    assert cal_path.exists()
    (log,) = tmp_path.glob("*.csv")
    rows = list(csv.DictReader(log.open(newline="", encoding="utf-8")))
    assert rows[1]["event"].startswith("thresholds:")
    assert not any("->Away" in r["event"] for r in rows)  # seated after calibration: no walk-away lock


def test_saved_calibration_is_reused(tmp_path, capsys):
    from autolock.calibrate import load_calibration

    cal_path = tmp_path / "cal.toml"
    cal_path.write_text("[thresholds]\nmacro_db = -41.0\nmicro_db = -60.0\n"
                        "micro_floor_db = -86.0\nbreathing_db = -21.0\n", encoding="utf-8")
    assert run_mod.main(["--simulate", "walkaway", "--calibration", str(cal_path),
                         "--log-dir", str(tmp_path)]) == 0
    assert f"Thresholds: {cal_path}" in capsys.readouterr().out
    assert load_calibration(cal_path).micro_db == -60.0


def test_bad_calibration_file(tmp_path, capsys):
    bad = tmp_path / "bad.toml"
    bad.write_text("[thresholds]\nmacro_db = 1\n", encoding="utf-8")
    assert run_mod.main(["--simulate", "walkaway", "--calibration", str(bad)]) == run_mod.EXIT_USAGE
    assert "missing keys" in capsys.readouterr().err


@pytest.mark.parametrize("flag, screen_off", [("--lock", False), ("--sleep", True)])
def test_lock_and_sleep_modes(tmp_path, monkeypatch, capsys, flag, screen_off):
    calls = []

    def fake_lock_screen(dry_run=True, screen_off=False):
        calls.append((dry_run, screen_off))
        return lock.LockResult(True, "fake", "locked" + (", screen off" if screen_off else ""))

    monkeypatch.setattr(run_mod, "lock_screen", fake_lock_screen)
    assert run_mod.main(["--simulate", "walkaway", flag, "--log-dir", str(tmp_path)]) == 0
    assert calls == [(False, screen_off)]  # real lock, once; screen off only with --sleep
    assert ("SCREEN OFF (--sleep)" in capsys.readouterr().out) == screen_off


def test_lock_and_sleep_are_exclusive(capsys):
    with pytest.raises(SystemExit):
        run_mod.main(["--simulate", "walkaway", "--lock", "--sleep"])
