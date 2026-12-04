"""Present / Checking / Away presence state machine (README "How it works").

Pure logic: the caller passes each frame's timestamp, so the machine can be
unit-tested with fake time and run on recordings faster than real time. It
never reads the clock and never locks anything itself; a transition into Away
carries lock=True exactly once, and the caller acts on it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum

from autolock.config import Thresholds, TimingConfig
from autolock.processing import Features


class State(str, Enum):
    PRESENT = "Present"
    CHECKING = "Checking"
    AWAY = "Away"


@dataclass(frozen=True)
class Transition:
    t: float
    old: State
    new: State
    reason: str
    lock: bool = False  # True only on entering Away: send the lock command once


def classify(f: Features, th: Thresholds) -> tuple[bool, bool]:
    """Return (presence_evidence, burst) for one frame of features.

    Evidence is clear micro-motion, or breathing while the seat zone is still
    above its empty noise floor (so stale breathing history cannot keep a
    departed user "present").
    """
    burst = f.macro_db >= th.macro_db
    breathing = not math.isnan(f.breathing_db) and f.breathing_db >= th.breathing_db
    evidence = f.micro_db >= th.micro_db or (f.micro_db >= th.micro_floor_db and breathing)
    return evidence, burst


class PresenceStateMachine:
    """Feed update(t, evidence, burst) once per frame, in time order."""

    def __init__(self, timing: TimingConfig, start_time: float, initial: State = State.PRESENT):
        self.timing = timing
        self.state = initial
        self._last_evidence_t = start_time
        self._last_burst_t: float | None = None
        self._checking_since = start_time
        self._checking_after_burst = False
        self._evidence_since: float | None = None

    def _burst_counts(self) -> bool:
        """A burst shortens the wait only if evidence vanished soon after it."""
        return (self._last_burst_t is not None
                and self._last_evidence_t - self._last_burst_t <= self.timing.burst_hold_s)

    def update(self, t: float, evidence: bool, burst: bool) -> Transition | None:
        """Advance to time t; return the transition taken, if any."""
        if burst:
            self._last_burst_t = t
        if self.state is State.AWAY:
            return self._update_away(t, evidence)
        if evidence:
            self._last_evidence_t = t

        tm = self.timing
        if self.state is State.PRESENT:
            if evidence:
                return None
            quiet = t - self._last_evidence_t
            if self._burst_counts() and quiet >= tm.quiet_after_burst_s:
                return self._go(t, State.CHECKING, f"burst, then no evidence for {quiet:.1f} s",
                                after_burst=True)
            if quiet >= tm.quiet_s:
                return self._go(t, State.CHECKING, f"no evidence for {quiet:.1f} s", after_burst=False)
            return None

        # CHECKING
        if evidence:
            return self._go(t, State.PRESENT, "presence evidence returned")
        grace = tm.grace_after_burst_s if self._checking_after_burst else tm.grace_no_burst_s
        waited = t - self._checking_since
        if waited >= grace:
            path = "after burst" if self._checking_after_burst else "no burst"
            return self._go(t, State.AWAY, f"no evidence after {waited:.1f} s grace ({path})", lock=True)
        return None

    def _update_away(self, t: float, evidence: bool) -> Transition | None:
        if not evidence:
            self._evidence_since = None
            return None
        if self._evidence_since is None:
            self._evidence_since = t
        if t - self._evidence_since >= self.timing.rearm_s:
            self._last_evidence_t = t
            return self._go(t, State.PRESENT, f"presence for {t - self._evidence_since:.1f} s (re-armed)")
        return None

    def _go(self, t: float, new: State, reason: str, *, after_burst: bool = False,
            lock: bool = False) -> Transition:
        old, self.state = self.state, new
        if new is State.CHECKING:
            self._checking_since = t
            self._checking_after_burst = after_burst
        if new is State.AWAY:
            self._evidence_since = None
        return Transition(t, old, new, reason, lock)
