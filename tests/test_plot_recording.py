"""scripts/plot_recording.py writes a PNG for recordings and simulated scenarios."""

import importlib.util
import sys
from pathlib import Path

import matplotlib
import numpy as np

matplotlib.use("Agg")

from autolock.config import load_config  # noqa: E402
from autolock.radar import save_recording  # noqa: E402
from autolock.simulate import SimulatedSource  # noqa: E402

CFG = load_config()
spec = importlib.util.spec_from_file_location(
    "plot_recording", Path(__file__).resolve().parent.parent / "scripts" / "plot_recording.py")
plot_recording = importlib.util.module_from_spec(spec)
sys.modules["plot_recording"] = plot_recording
spec.loader.exec_module(plot_recording)


def test_trace_matches_pipeline():
    trace = plot_recording.trace_frames(SimulatedSource("walkaway", CFG.radar).frames(), CFG)
    assert trace.motion_db.shape == (trace.t.size, trace.ranges_m.size)
    assert len(trace.locks) == 1 and trace.state[-1] == 2


def test_plot_simulated(tmp_path, capsys):
    out = tmp_path / "sim.png"
    assert plot_recording.main(["--simulate", "walkby", "--out", str(out)]) == 0
    assert out.stat().st_size > 10_000 and "0 lock(s)" in capsys.readouterr().out


def test_plot_recording_next_to_file(tmp_path):
    frames = [f for f in SimulatedSource("walkaway", CFG.radar).frames() if f.timestamp < 30]
    rec = save_recording(tmp_path / "walkaway_x.npz", np.stack([f.data for f in frames]),
                         np.array([f.timestamp for f in frames]), CFG.radar, {"sensor": "sim"},
                         [(20.0, "left")])
    assert plot_recording.main([str(rec)]) == 0
    assert (tmp_path / "walkaway_x.png").exists()


def test_missing_recording(tmp_path):
    assert plot_recording.main([str(tmp_path / "nope.npz")]) == 2
