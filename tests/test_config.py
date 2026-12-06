from pathlib import Path

import pytest

from autolock.config import DEFAULT_CONFIG_PATH, load_config


def test_defaults_match_readme():
    cfg = load_config()
    p, t = cfg.processing, cfg.timing
    assert (p.seat_min_m, p.seat_max_m) == (0.30, 0.80)
    assert t.quiet_s == 3.0
    assert t.quiet_after_burst_s == 1.0
    assert t.grace_after_burst_s == 2.0
    assert t.grace_no_burst_s == 8.0
    assert t.rearm_s == 3.0
    assert t.watchdog_s == 5.0
    assert p.micro_window_s == 2.0
    assert p.breathing_window_s == 15.0
    assert (p.breathing_band_low_hz, p.breathing_band_high_hz) == (0.1, 0.5)


def test_radar_meets_readme_requirements():
    r = load_config().radar
    assert r.range_resolution_m <= 0.10
    assert r.frame_rate_hz >= 10
    assert r.max_range_m >= 2.0
    assert r.max_velocity_mps > load_config().processing.macro_min_speed_mps


def test_rejects_unknown_key(tmp_path: Path):
    text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    bad = tmp_path / "bad.toml"
    bad.write_text(text.replace("[timing]", "[timing]\nbogus = 1.0"))
    with pytest.raises(ValueError, match="unknown keys"):
        load_config(bad)


def test_rejects_bad_seat_zone(tmp_path: Path):
    text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    bad = tmp_path / "bad.toml"
    bad.write_text(text.replace("seat_max_m = 0.80", "seat_max_m = 0.20"))
    with pytest.raises(ValueError, match="seat zone"):
        load_config(bad)


def test_rejects_chirps_longer_than_frame(tmp_path: Path):
    text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    bad = tmp_path / "bad.toml"
    bad.write_text(text.replace("chirps_per_frame = 32", "chirps_per_frame = 128"))
    with pytest.raises(ValueError, match="chirps do not fit"):
        load_config(bad)


def test_lock_screen_off_setting(tmp_path: Path):
    assert load_config().lock.screen_off is True
    text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    bad = tmp_path / "bad.toml"
    bad.write_text(text.replace("screen_off = true", "screen_off = 1"))
    with pytest.raises(ValueError, match="true or false"):
        load_config(bad)
