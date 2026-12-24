# Radar-Based Auto-Lock

Automatically locks a laptop within seconds of its user walking away, using a desk-mounted radar to tell an occupied seat from an empty one.

<p align="center">
  <img src="docs/setup.jpg" width="520" alt="The setup: radar beside the laptop facing the chair, two ESP32 boards on the floor for the room monitor">
</p>

The [user guide](docs/USER_GUIDE.md) explains how the system works, how to set it up and calibrate it, how to use it day to day, and what to do when it misbehaves.

Unattended, unlocked laptops in libraries and offices let anyone nearby read or copy sensitive information. OS inactivity timeouts take minutes to kick in, and a simple motion sensor can't tell a user sitting perfectly still from an empty chair. However, a radar can because a seated person always produces small motion (breathing, posture shifts) that shows up in the radar phase signal.

## How it works

The radar sits on the desk beside the laptop, aimed at the user's chest (about 0.55–0.8 m away in our setup), and streams frames over USB to a Python program. Each frame is reduced to two features, computed only inside the **seat zone** (30–80 cm from the radar):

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
2. **Seat gate**: keep only range bins from 30 to 80 cm (plus an angle gate if the radar has 2+ receive antennas). Passers-by at 1 m or more are ignored. (The first real recordings showed that a 90 cm edge picks up people standing just behind the chair.)
3. **Static clutter removal**: subtract each range bin's mean over the sliding 2 s micro-motion window, so the chair, desk and walls cancel out and only motion remains. (A longer, separate clutter window would keep a user who just left inside the mean and delay the lock by about as long as that window.)
4. **Macro-motion**: Doppler FFT across chirps; energy at speeds above ~0.3 m/s in the seat bins.
5. **Micro-motion**: variance of the clutter-removed seat-zone signal over the last 2 s. Breathing only counts as presence while this is still above the empty-seat noise floor, and a motion burst clears the breathing history, so an old 15 s window cannot keep a departed user "present".
6. **Breathing check**: unwrap the phase of the strongest seat bin, band-pass to 0.1–0.5 Hz (6–30 breaths/min), and measure in-band power over a 15 s window. Used to confirm a very still user.
7. **Startup calibration**: 10 s of empty seat (noise floor) and 10 s with the user seated (presence threshold).

Chest displacement is recovered from the phase change Δφ at radar wavelength λ:

```math
\Delta d = \frac{\lambda \, \Delta\phi}{4\pi}
```

### Room watch while locked (optional)

With `--room <port>`, two ESP-WROOM-32U boards watch the room while the computer is locked, using Wi-Fi channel state information (CSI). One board sends 100 small Wi-Fi packets per second; the other, plugged into the computer by USB, reports how each packet arrived on every subcarrier. A person moving in the room changes the multipath, so the subcarrier amplitudes fluctuate; in a still room they stay steady. The program scores that fluctuation once per second (variance of the gain-normalised amplitudes, in dB). While the computer is locked it records movement above the threshold that lasts at least 2 s, ignoring the first 10 s after the lock and the last 10 s before the user is back (their own exit and return). Once the user is back and has unlocked Windows, a notification says when movement was detected. If the sensor stopped sending, the warning says the room could not be checked for that time.

## Hardware

| Item | Notes |
| --- | --- |
| Radar | Infineon XENSIV BGT60TR13C (60 GHz FMCW, 1 Tx / 3 Rx). Chirps 58–62 GHz (4 GHz), 128 samples at 1 MHz, 32 chirps per frame, 20 frames/s, all 3 Rx: 3.75 cm range bins, 2.4 m max range, ±2.5 m/s |
| Connection | USB to the laptop |
| Room sensor (optional) | Two ESP-WROOM-32U boards with external antennas, at least 1 m apart: a sender (power only) and a receiver on USB, 921600 baud. Firmware in [firmware/](firmware/README.md) (Espressif esp-csi examples, ESP-IDF 5.5) |
| Placement | On the desk beside the laptop, aimed at chest height. The design assumed about 50 cm to the chest; in our setup the seated user is 0.55–0.8 m away, which is why the seat zone ends at 0.8 m. Keep the radar in the same spot after calibrating. |

Radar requirements:

| Parameter | Requirement |
| --- | --- |
| Range resolution | 10 cm or finer (ΔR = c / 2B, so bandwidth B ≥ 1.5 GHz) |
| Frame rate | At least 10 frames/s; 20 recommended |
| Maximum range | At least 2 m, so passers-by can be logged and rejected |

## Installation

Requires Python 3.11 or newer. Use a virtual environment so nothing is installed system-wide.

macOS / Linux:

```bash
git clone https://github.com/odorouschip/radar_lock.git
cd radar_lock
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Windows (PowerShell):

```powershell
git clone https://github.com/odorouschip/radar_lock.git
cd radar_lock
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

If PowerShell blocks the activate script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

The radar is read with the Python wrapper of Infineon's Radar SDK (`ifxradarsdk`, tested with SDK 3.6.4 from RDK 3.6.5). It is not on PyPI: install the `.whl` for your OS from `radar_files/Tools/Radar-Development-Kit/3.6.5/assets/software/radar_sdk/radar_sdk/python_wheels/` in this repo (`...-win_amd64.whl` on Windows, `...-macosx_10_14_universal2.whl` on macOS), with `pip install <path to .whl>`. Only `autolock/radar.py` uses it; everything else, including the tests, runs without it.

How to place the radar, calibrate, run it day to day and fix common problems: [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

Run the tests (no radar needed):

```bash
python -m pytest
```

## Usage

```bash
python -m autolock.run                      # live radar, dry-run (reuses calibration.toml)
python -m autolock.run --calibrate          # calibrate again first (new chair, user or radar position)
python -m autolock.run --lock               # live radar, really locks the computer
python -m autolock.run --sleep              # live radar, locks and turns the screen off
python -m autolock.run --lock --room COM5   # also watch the room while locked (ESP32 boards)
python -m autolock.run --replay FILE.npz    # a recording made by scripts/record.py
python -m autolock.run --simulate walkaway  # synthetic radar data, no hardware needed

python scripts/check_radar.py               # is the radar connected and aimed right?
python scripts/record.py walkaway           # record raw frames to recordings/
python scripts/plot_recording.py FILE.npz   # range-time motion map, features and state as a PNG
python scripts/plot_breathing.py FILE.npz   # is breathing visible? chest movement per phase as a PNG
python -m autolock.calibrate                # calibrate only, save calibration.toml
python scripts/analyze_log.py logs          # lock latency and false-lock stats (see Evaluation)
python scripts/check_room.py COM5           # is the room sensor sending? (about 100 packets/s)
python scripts/record_room.py COM5 walking  # record raw CSI with m / s marks (moving / still)
python scripts/plot_room.py FILE.npz        # CSI amplitudes and motion score over time as a PNG
```

During a live run or a recording, press `l` when the user leaves, `r` when they return (ground truth for the evaluation) and `q` to quit. If no radar frame arrives for 5 s, the watchdog stops the program, and with `--lock` it locks the computer first.

**Dry-run is the default**: when the user leaves, the program prints `WOULD LOCK` and logs it. Only `--lock` calls the operating system's lock command.

Simulated scenarios (`--simulate`): `empty`, `seated`, `walkaway`, `slow_leave`, `walkby`, `walkby_empty`, `return`. Add `--realtime` to play them at the radar frame rate and `-v` to print the features once per second. A simulated walk-away looks like this:

```text
  t=  20.68 s  [ground truth] user left
  t=  23.10 s  Present -> Checking  (burst, then no evidence for 1.0 s)
  t=  25.10 s  Checking -> Away  (no evidence after 2.0 s grace (after burst))
  t=  25.10 s  WOULD LOCK (dry run; pass --lock to really lock)
```

The first live run calibrates itself in about 35 s and saves the result to `calibration.toml`. Later runs reuse that file and start straight away; add `--calibrate` to calibrate again (a different user or chair, or the radar was moved). Nothing needs to be pressed; follow the prompts:

1. **0–5 s:** leave the seat and move at least 2 m away.
2. **5–15 s:** the empty seat is measured. Stay away; nobody else should be near the desk.
3. **15–25 s:** come back, sit down normally and settle in.
4. **25–35 s:** you are measured sitting normally. Then the normal run starts with you seated.

The thresholds are set from what the radar measured: micro-motion about two-thirds of the way from empty to seated, a noise floor just above the empty seat, a burst level above typical movement while sitting (so a stand-up always counts), and breathing halfway between empty and seated when both were measured. If seated and empty can't be told apart, calibration stops and asks you to check the aim. The result is saved to `calibration.toml` and reused by every later live run until `--calibrate` replaces it. Use `--calibration FILE` to run with another saved calibration, or `--no-calibrate` to use the `config.toml` thresholds. To calibrate from recordings instead, run `python -m autolock.calibrate --empty <empty_seat.npz> --seated <seated_still.npz>`.

After that it runs continuously and locks the screen when you walk away. Every frame's timestamp, features and state are logged to a CSV file for later analysis.

### Lock commands

| OS | Lock | Screen off |
| --- | --- | --- |
| Windows | `LockWorkStation()` (fallback: `rundll32.exe user32.dll,LockWorkStation`) | `SC_MONITORPOWER` message to all windows |
| Linux (systemd) | `loginctl lock-session` | `xset dpms force off` (X11) |
| macOS | `pmset displaysleepnow` (requires "require password immediately" to be on) | already part of the lock |

`--lock` only locks. `--sleep` locks and then turns the display off, so the screen goes black. This is display sleep, not system sleep: the computer keeps running, so the radar keeps watching and can re-arm when the user returns. Moving the mouse or pressing a key turns the display back on at the lock screen. If turning the display off fails, the lock still counts.

### Tunable parameters

| Parameter | Default | Effect |
| --- | --- | --- |
| Seat zone | 30–80 cm | Range bins treated as "the user" |
| Quiet time before Checking | 3 s | How long presence evidence must be missing |
| Quiet time after a burst | 1 s | Faster path after a stand-up |
| Grace time after a burst | 2 s | Lock delay after a normal walk-away |
| Grace time, no burst | 8 s | Lock delay for a slow or quiet exit |
| Re-arm time | 3 s | Presence needed to return to Present |
| Burst hold | 5 s | A burst only shortens the wait if presence evidence disappears within this time |
| Watchdog | 5 s | Locks the laptop if no radar frames arrive (fail safe) |

All parameters, including the radar settings, the feature thresholds and the calibration margins (`[calibration]`), are set in `config.toml` at the repository root. Use `--config <file>` to run with a different one. A calibration only replaces the four `[thresholds]` values.

## Evaluation

Targets:

- **Lock latency**: median 5 s or less, maximum 15 s after the user leaves.
- **False locks**: at most 1 per hour while the user is seated.
- **Passers-by**: no locks caused by, and no delayed locks from, people walking 1 m or more away.

The full evaluation planned for these targets (at least three people, with the trial counts below) has not been run yet. What has been run is a first round with one person, on 4 and 5 December 2026, at one desk with the radar beside the laptop:

- **11 recorded clips** (`recordings/`) on two chairs: one without wheels and a spinning, wheeled office chair. While recording, an observer pressed `l` when the user left and `r` when they came back. The clips were replayed through the program with the calibration from the first live run (16:58 on 4 December; seated and empty seat 46 dB apart) and scored with `python scripts/analyze_log.py`.
- **Live runs** on the Windows PC (`logs/`), including 3.5 minutes of normal sitting and work right after that calibration, real locks with `--lock` and `--sleep`, and a first run with the room sensor.

Most tests have one trial, so the results show that each behaviour works, not that the targets are met.

| Test | What happens | Planned trials | Target | Run so far | Result |
| --- | --- | --- | --- | --- | --- |
| Normal walk-away | User stands up and walks off | 20 | Median ≤ 5 s, max ≤ 15 s | 5 clips: out a closed door, out an open door, to the side, while someone walks by, leave and come back | Locked 3.9–4.8 s after leaving, median 4.6 s |
| Slow leave | User slides out slowly, no sharp stand-up | 10 | 0 missed, max ≤ 15 s | 1 clip | Locked after 6.1 s. The radar still saw a stand-up, so the slow path (up to about 11 s) has not been exercised on real data |
| Still user | Reading or watching a video | 5 × 10 min | ≤ 1 false lock/hour | 1 clip (1 min) | No lock |
| Active user | Typing, phone, leaning back, stretching | 5 × 10 min | ≤ 1 false lock/hour | 1 clip (1 min), 3.5 min live | No lock. Leaning in closer than 0.3 m left the seat zone for 1.4 s, without a lock |
| Sitting far back | User sits about 0.9 m from the radar | – | No lock | 1 clip | **Failed**: locked while the user was seated (outside the 0.3–0.8 m zone). The same exit, re-recorded at a normal distance, passed |
| Walk-by, seat occupied | Someone passes behind the seated user | 20 passes | 0 locks | 1 clip | No lock |
| Walk-by, seat empty | Someone passes just after the user leaves | 20 passes | 0 locks delayed past 15 s | 1 clip | Not delayed: locked 4.4 s after the user left |
| Empty chair | Seat empty, nobody near the desk | 30 min | Never counted as present | 2 clips (30 s each, both chairs) | Never counted as present |
| Return and re-arm | User leaves, system locks, user returns | 10 | 10 of 10 back to Present | 1 clip | Re-armed 2.7 s after the user sat back down |

The live runs were not marked with `l` / `r`, so they cannot be scored automatically. In later live runs, we noticed that a big stretch sometimes locked the computer while the user was still seated, because it moved them out of the seat zone for long enough. How often this happens has not been measured.

The room sensor has been tested on simulated Wi-Fi data and in one live run on the Windows PC with both boards streaming CSI. That run found a bug that stopped the sensor after a damaged serial line, which is now fixed. Its movement threshold has not been tuned on real recordings yet.

## Known limitations

- The system tells the user apart from other people by distance only (no angle gate yet). A person standing directly behind the chair, inside the seat zone, can be mistaken for the user. Someone standing about 1 m behind the chair just after the user leaves can delay the lock; with a 0.9 m seat zone this delayed one test lock to 16 s, which is why the zone ends at 0.8 m.
- The user must stay roughly where they sat during calibration. Sitting back further than about 0.8 m from the radar (for example with the chair rolled back), or leaning in closer than 0.3 m, moves them out of the seat zone; if that lasts about 11 s, the computer locks while they are still seated. This happened once in testing, with the user sitting back at about 0.9 m.
- On our setup the breathing check never reaches its threshold, because the strongest reflection in the seat zone is not the chest's breathing motion. Presence therefore relies on seat-zone micro-motion alone. That was enough in every test, including sitting still for a minute.
- The chair is assumed to be still once the user has left. A chair that keeps rocking shows up as seat-zone micro-motion, which counts as presence, so the lock waits until the rocking stops. A spinning, wheeled office chair was tested and did not delay the lock.
- Thresholds are calibrated per user and chair at startup, and the seat zone may need re-tuning for a different desk layout.
- The room sensor's movement threshold (`[room] motion_db`) is set on simulated data until it is tuned on real recordings, and Wi-Fi sensing can also react to movement just outside the room (for example in a hallway next to a board). The warning only appears after unlocking on Windows; elsewhere it is shown when the user is back.

## Future work

- **Angle gate:** use the radar's three receive antennas to measure the direction of a reflection, so a person standing right behind the chair is no longer taken for the user.
- **Bluetooth tag:** the user's phone or a small Bluetooth Low Energy beacon, read by an ESP32 board, would show when the user has left the room. The radar would still decide when to lock; the tag would tell the room watch when the owner is really gone.
- **Room sensor tuning:** record a quiet room, someone walking, someone at the desk and someone outside the door, and set `[room] motion_db` from those recordings (`scripts/record_room.py`, `scripts/plot_room.py`).
- **Full evaluation:** run the tests above with at least three people and the planned number of trials.
