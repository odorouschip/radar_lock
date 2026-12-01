# Radar-Based Auto-Lock

Automatically locks a laptop within seconds of its user walking away, using a desk-mounted radar to tell an occupied seat from an empty one.

Unattended, unlocked laptops in libraries and offices let anyone nearby read or copy sensitive information. OS inactivity timeouts take minutes to kick in, and a simple motion sensor can't tell a user sitting perfectly still from an empty chair. Radar can: a seated person always produces small motion (breathing, posture shifts) that shows up in the radar phase signal.

## How it works

The radar sits on the desk beside the laptop, aimed at the user's chest about 50 cm away, and streams frames over USB to a Python program. Each frame is reduced to two features, computed only inside the **seat zone** (30–90 cm from the radar):

- **Macro-motion**: large, fast movement (standing up, walking away) from the Doppler/velocity data.
- **Presence evidence**: small motion and breathing from the phase of the radar return.

The system **locks when presence evidence disappears**, not when it detects a "stand-up" event. A motion burst only shortens the wait. This way a missed stand-up (e.g. the user slides out slowly) still results in a lock, just a few seconds later.

```mermaid
stateDiagram-v2
    [*] --> Present
    Present --> Checking: no evidence for 3 s,\nor burst then 1 s quiet
    Checking --> Present: presence evidence returns
    Checking --> Away: no evidence after grace\n(2 s after burst, 8 s otherwise)
    Away --> Present: user back for 3 s (re-arm)
    note right of Away: OS lock command sent once
```

| State | Meaning |
| --- | --- |
| Present | Seat-zone micro-motion or breathing detected |
| Checking | No presence evidence; grace timer running |
| Away | Lock command sent; waiting for the user to return |

The system **never unlocks** the computer. Returning to Present only re-arms it; the user unlocks with their normal password.

### Signal processing pipeline

1. **Range FFT**: FFT each chirp to get a range profile.
2. **Seat gate**: keep only range bins from 30 to 90 cm (plus an angle gate if the radar has 2+ receive antennas). Passers-by at 1 m or more are ignored.
3. **Static clutter removal**: subtract each range bin's mean over a sliding 3 s window, so the chair, desk and walls cancel out and only motion remains.
4. **Macro-motion**: Doppler FFT across chirps; energy at speeds above ~0.3 m/s in the seat bins.
5. **Micro-motion**: variance of the clutter-removed seat-zone signal over the last 2 s.
6. **Breathing check**: unwrap the phase of the strongest seat bin, band-pass to 0.1–0.5 Hz (6–30 breaths/min), and measure in-band power over a 15 s window. Used to confirm a very still user.
7. **Startup calibration**: 10 s of empty seat (noise floor) and 10 s with the user seated (presence threshold).

Chest displacement is recovered from the phase change Δφ at radar wavelength λ:

```math
\Delta d = \frac{\lambda \, \Delta\phi}{4\pi}
```

## Hardware

| Item | Notes |
| --- | --- |
| Radar | TODO: model, start frequency, bandwidth, chirps per frame |
| Connection | USB to the laptop |
| Placement | On the desk beside the laptop, aimed at chest height, ~50 cm from the user |

Radar requirements:

| Parameter | Requirement |
| --- | --- |
| Range resolution | 10 cm or finer (ΔR = c / 2B, so bandwidth B ≥ 1.5 GHz) |
| Frame rate | At least 10 frames/s; 20 recommended |
| Maximum range | At least 2 m, so passers-by can be logged and rejected |

## Installation

```bash
git clone TODO: repo URL
cd TODO: repo folder
pip install -r requirements.txt
```

TODO: list any radar SDK or driver that must be installed separately.

## Usage

```bash
python TODO_main_script.py
```

On startup the program asks for two calibration recordings:

1. Leave the seat empty for 10 s.
2. Sit normally in front of the laptop for 10 s.

After that it runs continuously and locks the screen when you walk away. Every frame's timestamp, features and state are logged to a CSV file for later analysis.

### Lock commands

| OS | Command |
| --- | --- |
| Windows | `rundll32.exe user32.dll,LockWorkStation` |
| Linux (systemd) | `loginctl lock-session` |
| macOS | `pmset displaysleepnow` (requires "require password immediately" to be on) |

### Tunable parameters

| Parameter | Default | Effect |
| --- | --- | --- |
| Seat zone | 30–90 cm | Range bins treated as "the user" |
| Quiet time before Checking | 3 s | How long presence evidence must be missing |
| Quiet time after a burst | 1 s | Faster path after a stand-up |
| Grace time after a burst | 2 s | Lock delay after a normal walk-away |
| Grace time, no burst | 8 s | Lock delay for a slow or quiet exit |
| Re-arm time | 3 s | Presence needed to return to Present |
| Watchdog | 5 s | Locks the laptop if no radar frames arrive (fail safe) |

TODO: say where these are set (config file or constants in which script).

## Evaluation

Targets:

- **Lock latency**: median 5 s or less, maximum 15 s after the user leaves.
- **False locks**: at most 1 per hour while the user is seated.
- **Passers-by**: no locks caused by, and no delayed locks from, people walking 1 m or more away.

Tests were run with at least three different people. Ground truth came from an observer pressing a key at the moment the user left or returned.

| Test | What happens | Trials | Target | Result |
| --- | --- | --- | --- | --- |
| Normal walk-away | User stands up and walks off | 20 | Median ≤ 5 s, max ≤ 15 s | TBD |
| Slow leave | User slides out slowly, no sharp stand-up | 10 | 0 missed, max ≤ 15 s | TBD |
| Still user | Reading or watching a video | 5 × 10 min | ≤ 1 false lock/hour | TBD |
| Active user | Typing, phone, leaning back, stretching | 5 × 10 min | ≤ 1 false lock/hour | TBD |
| Walk-by, seat occupied | Someone passes at 1, 1.5 and 2 m | 20 passes | 0 locks | TBD |
| Walk-by, seat empty | Someone passes just after the user leaves | 20 passes | 0 locks delayed past 15 s | TBD |
| Empty chair | Seat empty 30 min, fan and monitor on | 30 min | Never counted as present | TBD |
| Return and re-arm | User leaves, system locks, user returns | 10 | 10 of 10 back to Present | TBD |

## Known limitations

- A person standing directly behind the chair, inside the seat zone, can be mistaken for the user unless the radar supports an angle gate.
- A chair that keeps rocking after the user leaves can briefly look like presence; the breathing check is required to stay in Present after a motion burst.
- Thresholds are calibrated per user at startup and may need re-tuning for a different desk layout.
