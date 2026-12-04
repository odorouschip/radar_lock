"""State machine tests with fake time: feed (evidence, burst) at 20 frames/s."""

import math

import pytest

from autolock.config import load_config
from autolock.processing import Features
from autolock.state_machine import PresenceStateMachine, State, classify

CFG = load_config()
TM = CFG.timing
TH = CFG.thresholds
DT = 0.05  # 20 frames/s


def run(segments, start=0.0):
    """segments: list of (duration_s, evidence, burst). Returns (machine, transitions)."""
    sm = PresenceStateMachine(TM, start_time=start)
    transitions = []
    t = start
    for duration, evidence, burst in segments:
        for _ in range(round(duration / DT)):
            t = round(t + DT, 6)
            tr = sm.update(t, evidence, burst)
            if tr:
                transitions.append(tr)
    return sm, transitions


def states(transitions):
    return [tr.new for tr in transitions]


def test_stays_present_with_continuous_evidence():
    sm, trs = run([(600.0, True, False)])
    assert sm.state is State.PRESENT and trs == []


def test_short_evidence_gaps_do_not_leave_present():
    sm, trs = run([(10, True, False), (TM.quiet_s - 0.5, False, False), (10, True, False)] * 5)
    assert trs == []


def test_walkaway_with_burst_locks_after_quiet_plus_grace():
    sm, trs = run([(10, True, False), (0.5, True, True), (20, False, False)])
    assert states(trs) == [State.CHECKING, State.AWAY]
    leave_t = 10.5
    assert trs[0].t == pytest.approx(leave_t + TM.quiet_after_burst_s, abs=2 * DT)
    assert trs[1].t == pytest.approx(leave_t + TM.quiet_after_burst_s + TM.grace_after_burst_s, abs=2 * DT)
    assert trs[1].lock and not trs[0].lock


def test_slow_leave_without_burst_uses_long_timers():
    sm, trs = run([(10, True, False), (30, False, False)])
    assert states(trs) == [State.CHECKING, State.AWAY]
    assert trs[0].t == pytest.approx(10 + TM.quiet_s, abs=2 * DT)
    assert trs[1].t == pytest.approx(10 + TM.quiet_s + TM.grace_no_burst_s, abs=2 * DT)


def test_old_burst_does_not_shorten_the_wait():
    # Burst, then the user keeps sitting well past burst_hold_s, then leaves slowly.
    sm, trs = run([(5, True, True), (TM.burst_hold_s + 5, True, False), (30, False, False)])
    checking = trs[0]
    assert checking.new is State.CHECKING
    assert checking.t - (5 + TM.burst_hold_s + 5) == pytest.approx(TM.quiet_s, abs=2 * DT)


def test_checking_returns_to_present_when_evidence_returns():
    sm, trs = run([(10, True, False), (TM.quiet_s + 2, False, False), (5, True, False)])
    assert states(trs) == [State.CHECKING, State.PRESENT]
    assert sm.state is State.PRESENT


def test_lock_sent_exactly_once_per_away():
    sm, trs = run([(10, True, False), (600, False, False)])
    assert sum(tr.lock for tr in trs) == 1
    assert sm.state is State.AWAY


def test_rearm_requires_continuous_presence():
    away = [(10, True, True), (15, False, False)]
    # Flickering evidence shorter than rearm_s never re-arms.
    flicker = [(TM.rearm_s - 0.5, True, False), (0.5, False, False)] * 10
    sm, trs = run(away + flicker)
    assert sm.state is State.AWAY
    # Continuous presence re-arms after rearm_s.
    sm, trs = run(away + [(TM.rearm_s + 1, True, False)])
    assert states(trs) == [State.CHECKING, State.AWAY, State.PRESENT]
    assert not trs[-1].lock


def test_second_walkaway_after_rearm_locks_again():
    cycle = [(10, True, True), (15, False, False), (TM.rearm_s + 10, True, False)]
    sm, trs = run(cycle + [(0.5, True, True), (15, False, False)])
    assert sum(tr.lock for tr in trs) == 2
    assert sm.state is State.AWAY


def _features(macro=-90.0, micro=-90.0, breathing=math.nan):
    return Features(0.0, macro, micro, breathing, math.nan)


def test_classify_micro_motion_is_evidence():
    assert classify(_features(micro=TH.micro_db), TH) == (True, False)


def test_classify_breathing_needs_seat_above_noise_floor():
    still_user = _features(micro=TH.micro_floor_db + 1, breathing=TH.breathing_db + 1)
    stale = _features(micro=TH.micro_floor_db - 1, breathing=TH.breathing_db + 1)
    assert classify(still_user, TH)[0] is True
    assert classify(stale, TH)[0] is False
    assert classify(_features(micro=TH.micro_floor_db + 1), TH)[0] is False  # NaN breathing


def test_classify_burst():
    assert classify(_features(macro=TH.macro_db, micro=TH.micro_db), TH) == (True, True)
