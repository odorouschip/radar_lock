"""scripts/check_radar.py and scripts/record.py with a fake radar streaming simulated frames."""

import importlib.util
import re
from pathlib import Path

import pytest

from autolock.config import load_config
from autolock.radar import FrameTimeout, load_recording
from autolock.simulate import SEATED_RANGE_M, SimulatedSource

CFG = load_config()
SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SimRadar:
    """LiveRadar stand-in: a seated user, then (optionally) the radar goes silent."""

    def __init__(self, radar, timeout_s, uuid=None, dummy=False, stop_after=None):
        self.source = SimulatedSource("seated", radar)
        self.stop_after = stop_after
        self.fifo_overflows = 0
        self.closed = False

    def open(self):
        return {"sensor": "sim", "board_uuid": "sim", "sdk_version": "0", "range_resolution_m": 0.0375}

    def frames(self):
        for i, frame in enumerate(self.source.frames()):
            if i == self.stop_after:
                raise FrameTimeout("no radar frame for 5.0 s")
            yield frame

    def close(self):
        self.closed = True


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


def test_check_radar_reports_frame_rate_and_chest_range(capsys):
    assert load_script("check_radar").main(["--frames", "60"], radar_cls=SimRadar) == 0
    out = capsys.readouterr().out
    assert "OK    Radar is working." in out
    assert re.search(r"measured frame rate\s+20\.0", out)
    moving = float(re.search(r"strongest moving\s+([\d.]+) m", out).group(1))
    assert moving == pytest.approx(SEATED_RANGE_M, abs=2 * CFG.radar.range_resolution_m)


def test_check_radar_dummy_with_real_sdk(capsys):
    pytest.importorskip("ifxradarsdk")
    assert load_script("check_radar").main(["--dummy"]) == 0
    assert "SDK accepts" in capsys.readouterr().out


def test_record_saves_frames_and_marks(tmp_path):
    keys = ScriptedKeys({5: ["l"], 15: ["r"]})
    code = load_script("record").main(["walkaway", "--seconds", "1", "--out-dir", str(tmp_path)],
                                      radar_cls=SimRadar, keys=keys)
    assert code == 0
    (path,) = tmp_path.glob("walkaway_*.npz")
    rec = load_recording(path)
    assert rec.frames.shape[0] == 21  # 0.0 .. 1.0 s at 20 frames/s
    assert [k for _, k in rec.events] == ["left", "returned"]
    assert rec.events[0][0] == pytest.approx(0.2)
    assert rec.info["label"] == "walkaway" and rec.radar == CFG.radar


def test_record_keeps_frames_when_radar_dies(tmp_path):
    class DyingRadar(SimRadar):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, stop_after=10, **kwargs)

    code = load_script("record").main(["x", "--out-dir", str(tmp_path)], radar_cls=DyingRadar,
                                      keys=ScriptedKeys({}))
    assert code == 1
    (path,) = tmp_path.glob("x_*.npz")
    assert load_recording(path).frames.shape[0] == 10


def test_record_rejects_bad_label(tmp_path):
    with pytest.raises(SystemExit):
        load_script("record").main(["../evil", "--out-dir", str(tmp_path)], radar_cls=SimRadar)
