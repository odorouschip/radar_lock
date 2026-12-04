"""radar.py: LiveRadar against a fake SDK, the real SDK's dummy device, and recordings."""

from types import SimpleNamespace

import numpy as np
import pytest

from autolock.config import load_config
from autolock.radar import (FrameTimeout, LiveRadar, RadarError, ReplaySource, load_recording,
                            save_recording)
from autolock.simulate import SimulatedSource

CFG = load_config()
R = CFG.radar
SHAPE = (R.num_rx, R.chirps_per_frame, R.samples_per_chirp)


# ------------------------------------------------------------------ fake SDK

class GeneralError(Exception):
    pass


class ErrorNoDevice(GeneralError):
    pass


class ErrorTimeout(GeneralError):
    pass


class ErrorFifoOverflow(GeneralError):
    pass


class Struct:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeDevice:
    def __init__(self, script, num_rx=3):
        self.script = list(script)  # arrays to return, or exception classes to raise
        self.num_rx = num_rx
        self.config = None
        self.closed = False

    def get_sensor_information(self):
        return {"num_rx_antennas": self.num_rx, "description": "fake BGT60TR13C"}

    def create_simple_sequence(self, config):
        self.config = config
        chirp_loop = Struct(loop=Struct(sub_sequence=Struct(contents=Struct(chirp=config.chirp))))
        return Struct(loop=Struct(sub_sequence=Struct(contents=chirp_loop)))

    def set_acquisition_sequence(self, sequence):
        self.sequence = sequence

    def metrics_from_sequence(self, chirp_loop):
        return Struct(range_resolution_m=0.0375, max_range_m=2.4, max_speed_m_s=2.5,
                      speed_resolution_m_s=0.156)

    def get_chirp_sampling_bandwidth(self, chirp):
        return 3.9e9

    def get_board_uuid(self):
        return "fake-uuid"

    def get_next_frame(self, timeout_ms=None):
        self.timeout_ms = timeout_ms
        item = self.script.pop(0)
        if isinstance(item, type):
            raise item("scripted")
        return [item]

    def __exit__(self, *exc):
        self.closed = True


def fake_sdk(device=None, no_device=False):
    def DeviceFmcw(**kwargs):
        if no_device:
            raise ErrorNoDevice("none")
        return device

    return SimpleNamespace(
        DeviceFmcw=DeviceFmcw, FmcwSimpleSequenceConfig=Struct, FmcwSequenceChirp=Struct,
        RadarSensor=SimpleNamespace(BGT60TR13C=0), get_version_full=lambda: "fake 1.0",
        GeneralError=GeneralError, ErrorNoDevice=ErrorNoDevice, ErrorTimeout=ErrorTimeout,
        ErrorFifoOverflow=ErrorFifoOverflow,
    )


def frame():
    return np.zeros(SHAPE, dtype=np.float32)


def test_configures_device_from_config():
    device = FakeDevice([])
    info = LiveRadar(R, timeout_s=5, sdk=fake_sdk(device)).open()
    cfg = device.config
    assert cfg.num_chirps == R.chirps_per_frame
    assert cfg.frame_repetition_time_s == pytest.approx(1 / R.frame_rate_hz)
    assert cfg.chirp.num_samples == R.samples_per_chirp
    assert cfg.chirp.rx_mask == 0b111 and cfg.chirp.tx_mask == 1
    assert cfg.chirp.start_frequency_Hz == R.start_frequency_hz
    assert cfg.chirp.if_gain_dB == R.if_gain_db
    assert info["sampling_bandwidth_hz"] == 3.9e9 and info["board_uuid"] == "fake-uuid"


def test_streams_frames_then_times_out():
    device = FakeDevice([frame(), ErrorFifoOverflow, frame(), ErrorTimeout])
    radar = LiveRadar(R, timeout_s=5, sdk=fake_sdk(device))
    got = []
    with pytest.raises(FrameTimeout, match="5.0 s"):
        for f in radar.frames():
            got.append(f)
    assert len(got) == 2 and got[0].data.shape == SHAPE
    assert got[1].timestamp >= got[0].timestamp
    assert radar.fifo_overflows == 1
    assert device.timeout_ms == 5000


def test_other_sdk_error_while_streaming_is_radar_error():
    device = FakeDevice([GeneralError])
    with pytest.raises(RadarError, match="stopped delivering"):
        next(LiveRadar(R, timeout_s=5, sdk=fake_sdk(device)).frames())


def test_wrong_frame_shape_is_reported():
    device = FakeDevice([np.zeros((1, 2, 3))])
    with pytest.raises(RadarError, match="shape"):
        next(LiveRadar(R, timeout_s=5, sdk=fake_sdk(device)).frames())


def test_no_device_gives_clear_message():
    with pytest.raises(RadarError, match="No radar found"):
        LiveRadar(R, timeout_s=5, sdk=fake_sdk(no_device=True)).open()


def test_too_few_antennas():
    with pytest.raises(RadarError, match="receive antennas"):
        LiveRadar(R, timeout_s=5, sdk=fake_sdk(FakeDevice([], num_rx=1))).open()


def test_close_releases_device():
    device = FakeDevice([])
    with LiveRadar(R, timeout_s=5, sdk=fake_sdk(device)):
        pass
    assert device.closed


def test_config_accepted_by_real_sdk_dummy_device():
    pytest.importorskip("ifxradarsdk")
    with LiveRadar(R, timeout_s=5, dummy=True) as radar:
        info = radar.info
    assert info["range_resolution_m"] == pytest.approx(R.range_resolution_m, rel=1e-3)
    assert info["max_range_m"] >= 2.0
    assert info["max_speed_m_s"] == pytest.approx(R.max_velocity_mps, rel=1e-2)


# ----------------------------------------------------------------- recordings

def test_recording_round_trip(tmp_path):
    src = SimulatedSource("walkaway", R, seed=1)
    frames = [f for _, f in zip(range(10), src.frames())]
    data = np.stack([f.data for f in frames])
    ts = np.array([100.0 + f.timestamp for f in frames])  # e.g. monotonic clock
    path = save_recording(tmp_path / "rec.npz", data, ts, R, {"sensor": "sim"}, [(100.2, "left")])

    rec = load_recording(path)
    assert rec.radar == R
    assert rec.info == {"sensor": "sim"}
    assert rec.events == [(pytest.approx(0.2), "left")]
    assert rec.timestamps[0] == 0.0
    np.testing.assert_allclose(rec.frames, data.astype(np.float32))

    replayed = list(ReplaySource(path).frames())
    assert len(replayed) == 10
    assert replayed[3].timestamp == pytest.approx(frames[3].timestamp)


def test_recording_without_events(tmp_path):
    path = save_recording(tmp_path / "rec.npz", np.zeros((2, *SHAPE)), np.array([0.0, 0.05]), R)
    assert load_recording(path).events == []
