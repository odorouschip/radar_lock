"""Frame sources: the only place that will touch the radar SDK.

Build step 1-2 defines the interface only. LiveRadar (Infineon Radar SDK) and
ReplaySource (recorded .npz files) are added in build step 3. Nothing outside
this module may import the SDK, so the rest of the code runs without it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Protocol

import numpy as np


@dataclass(frozen=True)
class Frame:
    """One radar frame.

    timestamp: seconds; monotonic clock for live data, scenario time for
        simulated or replayed data.
    data: raw ADC samples, shape (num_rx, chirps_per_frame, samples_per_chirp).
        The layout will be checked against the SDK examples in build step 3.
    """

    timestamp: float
    data: np.ndarray


class FrameSource(Protocol):
    """Anything that yields frames: live radar, a recording, or the simulator."""

    def frames(self) -> Iterator[Frame]:
        """Yield frames in time order until the source ends."""
        ...

    def close(self) -> None:
        """Release the device or file."""
        ...
