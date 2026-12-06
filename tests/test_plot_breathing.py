"""scripts/plot_breathing.py on simulated recordings with known breathing."""

import importlib.util
import sys
from pathlib import Path

import matplotlib
import numpy as np
import pytest

matplotlib.use("Agg")

from autolock.config import load_config  # noqa: E402
from autolock.radar import ReplaySource, save_recording  # noqa: E402
from autolock.simulate import SimulatedSource  # noqa: E402

CFG = load_config()
spec = importlib.util.spec_from_file_location(
    "plot_breathing", Path(__file__).resolve().parent.parent / "scripts" / "plot_breathing.py")
plot_breathing = importlib.util.module_from_spec(spec)
sys.modules["plot_breathing"] = plot_breathing
spec.loader.exec_module(plot_breathing)


def record(tmp_path, scenario, label, seconds=40.0, seed=2):
    src = SimulatedSource(scenario, CFG.radar, seed=seed)
    frames = [f for f in src.frames() if f.timestamp < seconds]
    path = save_recording(tmp_path / f"{label}.npz", np.stack([f.data for f in frames]),
                          np.array([f.timestamp for f in frames]), CFG.radar, {"label": label})
    return path, src


def test_simulated_breathing_is_visible_at_the_right_rate(tmp_path):
    path, src = record(tmp_path, "seated", "seated")
    traces, *_ = plot_breathing.analyse(ReplaySource(path), CFG, [("all", 0.0, 40.0)], (0.3, 0.8), 2)
    for tr in traces:
        (s,) = tr.scores
        assert s.visible
        assert s.rate_per_min == pytest.approx(src._breath_hz * 60, abs=3.0)
        assert abs(tr.range_m - 0.5) <= 2 * CFG.radar.range_resolution_m


def test_empty_scene_shows_no_breathing(tmp_path):
    path, _ = record(tmp_path, "empty", "empty", seconds=30.0)
    traces, *_ = plot_breathing.analyse(ReplaySource(path), CFG, [("all", 0.0, 30.0)], (0.3, 0.8), 4)
    assert not any(s.visible for tr in traces for s in tr.scores)


def test_phases():
    assert plot_breathing.parse_phases("normal:0-20, deep:20-40") == [("normal", 0.0, 20.0), ("deep", 20.0, 40.0)]


def test_breathing_test_label_uses_three_phases(tmp_path, capsys):
    path, _ = record(tmp_path, "seated", "breathing_test", seconds=60.0)
    assert plot_breathing.main([str(path), "--bins", "2"]) == 0
    out = capsys.readouterr().out
    assert "normal" in out and "deep" in out and "hold" in out
    assert (tmp_path / "breathing_test_breathing.png").exists()


def test_missing_recording(tmp_path):
    assert plot_breathing.main([str(tmp_path / "nope.npz")]) == 2
