"""autolock/room.py: CSI parsing, motion score, watch reports, serial reader."""

import time

import numpy as np
import pytest

from autolock.config import load_config
from autolock.room import (RoomError, RoomMonitor, SerialCsiReader, format_csi_line,
                           motion_score_db, parse_csi_line, simulate_csi)

CFG = load_config()
RC = CFG.room

# The classic-ESP32 example line from Espressif's esp-csi get-started README.
ESPRESSIF_LINE = ('CSI_DATA,0,94:d9:b3:80:8c:81,-30,11,1,6,1,0,1,0,1,0,0,-93,0,13,2,2751923,0,67,0,128,1,'
                  '"[67,48,4,0,0,0,0,0,0,0,5,0,20,1,20,1,19,0,17,1,16,2,15,2,14,1,12,0,12,-1,12,-3,12,-4,'
                  '13,-6,15,-7,16,-8,16,-8,16,-8,16,-6,15,-5,15,-4,14,-4,13,-4,12,-4,11,-4,10,-4,9,-5,8,-6,'
                  '4,-4,8,-9,9,-10,9,-10,10,-11,11,-10,11,-10,12,-9,11,-8,11,-7,10,-6,9,-6,7,-6,6,-7,5,-7,'
                  '5,-8,5,-9,5,-10,5,-11,5,-11,6,-11,7,-11,8,-11,9,-10,9,-9,8,-8,8,-7,1,-2,0,0,0,0,0,0,0,0]"')


def test_parses_espressif_example_line():
    pkt = parse_csi_line(ESPRESSIF_LINE, t=1.5, wall=100.0)
    assert pkt is not None
    assert (pkt.seq, pkt.rssi, pkt.t) == (0, -30, 1.5)
    assert pkt.csi.shape == (64,)
    assert pkt.csi[6] == 1 + 20j  # pair (20, 1): imaginary first, then real


@pytest.mark.parametrize("line", [
    "I (1234) csi_recv: ================ CSI RECV ================",
    "type,id,mac,rssi,rate,sig_mode,mcs,bandwidth,smoothing,not_sounding,aggregation,stbc,fec_coding,"
    "sgi,noise_floor,ampdu_cnt,channel,secondary_channel,local_timestamp,ant,sig_len,rx_state,len,first_word,data",
    ESPRESSIF_LINE[:200],  # cut off mid-line
    ESPRESSIF_LINE.replace(",128,1,", ",130,1,"),  # length field does not match the data
    ESPRESSIF_LINE[:300] + "\r" + ESPRESSIF_LINE[300:],  # stray carriage return (csv.Error before the fix)
    "",
])
def test_rejects_non_csi_or_damaged_lines(line):
    assert parse_csi_line(line) is None


def test_last_record_of_a_run_together_line_is_used():
    pkt = parse_csi_line(ESPRESSIF_LINE[:150] + "\r" + ESPRESSIF_LINE)
    assert pkt is not None and pkt.csi.shape == (64,)


def test_format_round_trip():
    csi = np.array([3 + 4j, -2 + 1j, 0 + 0j, 7 - 5j], dtype=np.complex64)
    pkt = parse_csi_line(format_csi_line(9, -41, csi))
    assert pkt.seq == 9 and pkt.rssi == -41
    np.testing.assert_array_equal(pkt.csi, csi)


def scores(moving, seconds=60, seed=1):
    m = RoomMonitor(RC)
    return [(s.t, s.motion_db) for p in simulate_csi(seconds, moving, seed=seed) if (s := m.add(p))]


def test_motion_score_separates_still_from_moving():
    out = scores([(20, 40)])
    still = [d for t, d in out if t < 19 or t > 42]
    moving = [d for t, d in out if 21 <= t <= 40]
    assert max(still) < RC.motion_db < min(moving)


def test_motion_score_ignores_gain_steps():
    rng = np.random.default_rng(0)
    base = rng.uniform(10, 20, 32) * np.exp(1j * rng.uniform(0, 6, 32))
    window = np.array([base * (1.0 if i < 50 else 1.3) for i in range(100)])  # one gain step, no motion
    assert motion_score_db(window) < -60


def watch(moving, lock_at, back_at, seconds=120, seed=2, drop=None):
    m = RoomMonitor(RC)
    report = None
    for p in simulate_csi(seconds, moving, seed=seed):
        if drop and drop[0] <= p.t < drop[1]:
            continue  # sensor silent
        if p.t >= lock_at and not m.watching and report is None:
            m.start_watch(p.t)
        if p.t >= back_at and m.watching:
            report = m.stop_watch(p.t, wall=p.t)
        m.add(p)
    return report


def test_quiet_room_reports_nothing():
    report = watch([], lock_at=10, back_at=100)
    assert not report.motion and report.gaps == [] and report.message() is None
    expected = (100 - RC.ignore_before_return_s) - (10 + RC.ignore_after_lock_s)
    assert report.watched_s == pytest.approx(expected, abs=0.1)


def test_someone_moving_while_locked_is_reported():
    report = watch([(50, 60)], lock_at=10, back_at=100)
    (ep,) = report.episodes
    assert 48 <= ep.start_wall <= 52 and 58 <= ep.end_wall <= 61
    assert "Movement was detected" in report.message() and "1 time:" in report.message()


def test_user_leaving_and_returning_is_ignored():
    # Movement right after the lock (user walking out) and right before re-arming (walking in).
    report = watch([(10, 10 + RC.ignore_after_lock_s - 1), (100 - RC.ignore_before_return_s + 1, 100)],
                   lock_at=10, back_at=100)
    assert not report.motion


def test_short_blips_are_ignored():
    report = watch([(50, 50 + RC.min_motion_s / 2)], lock_at=10, back_at=100)
    assert not report.motion


def test_sensor_gap_is_reported_not_hidden():
    report = watch([], lock_at=10, back_at=100, drop=(40, 60))
    assert not report.motion
    (gap,) = report.gaps
    assert gap[1] - gap[0] == pytest.approx(20, abs=1.5)
    assert "no data for" in report.message()


def test_dead_sensor_is_reported_even_for_a_short_check():
    m = RoomMonitor(RC)
    m.start_watch(10.0)  # the reader died at the lock: no packets at all
    report = m.stop_watch(10.0 + RC.ignore_after_lock_s + RC.ignore_before_return_s + 3, wall=1000.0)
    assert report.watched_s == pytest.approx(3) and len(report.gaps) == 1
    assert "no data for 3 s" in report.message()


def test_return_soon_after_lock_watches_nothing():
    report = watch([(15, 25)], lock_at=10, back_at=20)
    assert report.watched_s == 0 and not report.motion


class FakeSerial:
    def __init__(self, lines, fail_after=None):
        self.lines = [ln.encode() + b"\n" for ln in lines]
        self.fail_after = fail_after
        self.reads = 0
        self.closed = False

    def readline(self):
        self.reads += 1
        if self.fail_after is not None and self.reads > self.fail_after:
            raise OSError("device disconnected")
        if self.lines:
            return self.lines.pop(0)
        time.sleep(0.01)
        return b""

    def close(self):
        self.closed = True


def wait_for(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end and not cond():
        time.sleep(0.01)
    return cond()


def test_serial_reader_delivers_packets():
    lines = ["I (1) csi_recv: start"] + [format_csi_line(p.seq, p.rssi, p.csi)
                                         for p in simulate_csi(0.5, [], seed=3)]
    fake = FakeSerial(lines)
    reader = SerialCsiReader("COM9", 921600, serial_factory=lambda port, baud, timeout: fake)
    reader.start()
    got = []

    def all_arrived():
        got.extend(reader.packets())
        return len(got) == 50

    assert wait_for(all_arrived)
    reader.close()
    assert fake.closed and [p.seq for p in got] == list(range(50))


def test_serial_reader_survives_garbled_lines():
    good = [format_csi_line(p.seq, p.rssi, p.csi) for p in simulate_csi(0.2, [], seed=4)]
    lines = [good[0][:80] + "\r" + good[0][80:], ESPRESSIF_LINE[:300] + "\r" + ESPRESSIF_LINE[300:]] + good[1:]
    reader = SerialCsiReader("COM9", 921600, serial_factory=lambda port, baud, timeout: FakeSerial(lines))
    reader.start()
    got = []

    def rest_arrived():
        got.extend(reader.packets())
        return len(got) == len(good) - 1

    assert wait_for(rest_arrived)
    assert reader.error is None
    reader.close()


def test_serial_reader_reports_disconnect():
    fake = FakeSerial([], fail_after=3)
    reader = SerialCsiReader("COM9", 921600, serial_factory=lambda port, baud, timeout: fake)
    reader.start()
    assert wait_for(lambda: reader.error is not None)
    assert "disconnected" in reader.error
    reader.close()


def test_open_failure_explains():
    def refuse(port, baud, timeout):
        raise OSError("could not open port 'COM9'")

    with pytest.raises(RoomError, match="Device Manager"):
        SerialCsiReader("COM9", 921600, serial_factory=refuse).start()



def test_room_recording_round_trip(tmp_path):
    from autolock.room import load_room_recording, save_room_recording

    pkts = [p for p in simulate_csi(2.0, [], seed=5, t0=100.0)]
    pkts[3] = pkts[3].__class__(pkts[3].t, pkts[3].wall, pkts[3].seq, pkts[3].rssi, pkts[3].csi[:32])  # short one
    path = save_room_recording(tmp_path / "r.npz", pkts, {"label": "quiet"}, [(100.5, "moving")])
    rec = load_room_recording(path)
    assert len(rec.packets) == 200 and rec.packets[0].t == 0.0
    assert rec.events == [(pytest.approx(0.5), "moving")] and rec.info == {"label": "quiet"}
    assert len(rec.packets[3].csi) == 32
    np.testing.assert_array_equal(rec.packets[7].csi, pkts[7].csi)
