"""scripts/check_room.py, record_room.py and plot_room.py with a fake receiver."""

import importlib.util
import sys
from pathlib import Path

import matplotlib
import pytest

matplotlib.use("Agg")

from autolock.room import load_room_recording, save_room_recording, simulate_csi  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class FakeReader:
    def __init__(self, packets, error=None):
        self._packets, self.error, self.lines, self.closed = list(packets), error, len(packets), False

    def start(self):
        pass

    def packets(self):
        out, self._packets = self._packets, []
        return out

    def close(self):
        self.closed = True


def factory(packets, error=None):
    return lambda port, baud: FakeReader(packets, error)


def test_check_room_ok(capsys):
    pkts = list(simulate_csi(1.0, [], seed=1))
    assert load_script("check_room").main(["COM5", "--seconds", "1"], reader_factory=factory(pkts)) == 0
    out = capsys.readouterr().out
    assert "OK    Room sensor is working." in out and "100 /s" in out


def test_check_room_no_data_explains(capsys):
    assert load_script("check_room").main(["COM5", "--seconds", "0.2"], reader_factory=factory([])) == 1
    assert "sender board is powered" in capsys.readouterr().out


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 0.1
        return self.t


class ScriptedKeys:
    def __init__(self, script):
        self.script, self.i = script, 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def poll(self):
        self.i += 1
        return self.script.get(self.i, [])


def test_record_room_saves_packets_and_marks(tmp_path):
    pkts = list(simulate_csi(3.0, [(1.0, 2.0)], seed=2))
    code = load_script("record_room").main(["COM5", "walking", "--seconds", "2", "--out-dir", str(tmp_path)],
                                           reader_factory=factory(pkts), keys=ScriptedKeys({5: ["m"], 9: ["s"]}),
                                           clock=FakeClock())
    assert code == 0
    (path,) = tmp_path.glob("room_walking_*.npz")
    rec = load_room_recording(path)
    assert len(rec.packets) == 300 and [k for _, k in rec.events] == ["moving", "still"]
    assert rec.info["label"] == "walking"


def test_record_room_rejects_bad_label(tmp_path):
    with pytest.raises(SystemExit):
        load_script("record_room").main(["COM5", "../x"], reader_factory=factory([]))


def test_plot_room_recording_and_summary(tmp_path, capsys):
    pkts = list(simulate_csi(40.0, [(15.0, 25.0)], seed=3))
    rec = save_room_recording(tmp_path / "room_walk.npz", pkts, {}, [(15.0, "moving"), (25.0, "still")])
    assert load_script("plot_room").main([str(rec)]) == 0
    out = capsys.readouterr().out
    assert "marked moving" in out and "separates them" in out
    assert (tmp_path / "room_walk.png").exists()


def test_plot_room_simulate(tmp_path):
    out = tmp_path / "sim.png"
    assert load_script("plot_room").main(["--simulate", "--out", str(out)]) == 0
    assert out.stat().st_size > 10_000


def test_moving_spans():
    spans = load_script("plot_room").moving_spans([(1.0, "moving"), (3.0, "still"), (5.0, "moving")], 9.0)
    assert spans == [(1.0, 3.0), (5.0, 9.0)]
