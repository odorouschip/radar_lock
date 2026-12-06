# CLAUDE.md

Context for Claude Code working in this repo, on either team member's machine. Read README.md first: it is the spec for what this project does (signal pipeline, state machine, default parameters, evaluation tests). This file adds how the work is organised, the decisions made beyond the README, and the rules for changing the code.

## Project in one paragraph

A Python program reads frames from a desk-mounted radar over USB, decides whether the user is still in their seat, and locks the computer when they walk away. Presence is a **state**, not an event: the system locks when presence evidence (micro-motion or breathing in the 30–80 cm seat zone) disappears. A macro-motion burst (standing up) only shortens the grace timer. The system only ever locks; it never unlocks.

## Team, machines and where things run

- **Mac laptop (development).** Most code is written and tested here, without the radar, using the simulator. The Infineon SDK's macOS wheel can be installed in the venv, which allows checking the radar settings on the SDK's dummy device (it cannot stream frames).
- **Windows 11 PC (radar and demo).** The radar is plugged in here, and this is where recordings, live runs and the real `--lock` happen. Step-by-step instructions for this machine are in [docs/WINDOWS_RADAR_GUIDE.md](docs/WINDOWS_RADAR_GUIDE.md). Keep that guide in sync when commands or steps change.
- Code and data move between the two through GitHub: the Windows PC commits its recordings (`recordings/`), live-run logs (`logs/`) and `calibration.toml`, so they can be analysed on the Mac.
- **Install Python packages only into the project's `.venv`**, never system-wide, on either machine.
- **No GitHub Actions.** Windows is tested by hand: `python -m pytest` and the guide's steps on the Windows PC.

Everything must run on Windows without changes:
- Use `pathlib` for paths, never hard-coded `/` or `\\` separators.
- No bash-only scripts. Any helper script must be Python. Document commands for both PowerShell and macOS/Linux.
- Pin dependencies in `requirements.txt`, using only packages with Windows wheels for Python 3.11+ (the newest numpy/scipy need 3.12+, so pins are checked with `pip install --dry-run --python-version 3.11 --platform win_amd64 --only-binary :all:`).
- `.gitattributes` has `* text=auto` so line endings don't cause diffs.
- Target Python 3.11+ (`tomllib` for config).

## The radar

- **Infineon XENSIV BGT60TR13C**: 60 GHz FMCW radar (wavelength about 5 mm), 1 transmit and 3 receive antennas, over USB.
- **The Infineon RDK 3.6.5 / Radar SDK 3.6.4 is committed in `radar_files/`.** Leave it there and don't edit it. Useful paths inside `radar_files/Tools/Radar-Development-Kit/3.6.5/assets/software/radar_sdk/radar_sdk/`:
  - `python_wheels/`: the SDK's Python wrapper `ifxradarsdk` (`...-win_amd64.whl`, `...-macosx_10_14_universal2.whl`, Linux). Installed into the venv with pip; it is **not** in `requirements.txt`.
  - `examples/py/FMCW/`: the official examples (`raw_data.py`, `presence_detection.py`, `range_doppler_map.py`). `autolock/radar.py` follows their pattern.
  - `doc/`: the SDK documentation.
- What the SDK does (read from its source; don't guess other API names): `DeviceFmcw()` opens the first board (`ErrorNoDevice` if none); `create_simple_sequence(FmcwSimpleSequenceConfig(...))` then `set_acquisition_sequence`; `get_next_frame(timeout_ms)` returns a list whose `[0]` is a float array of shape `(num_rx, num_chirps, num_samples)` and raises `ErrorTimeout` on timeout. `DeviceFmcw(sensor_type=RadarSensor.BGT60TR13C)` is a dummy device: it accepts and checks a configuration but cannot fetch frames.
- The chirp settings in `config.toml` start from the SDK examples and were checked on the dummy device: 58–62 GHz, 128 samples at 1 MHz, 32 chirps, 20 frames/s, all 3 Rx → 3.75 cm range bins, 2.4 m max range, ±2.5 m/s.
- How the raw samples are scaled (units) is not documented. Thresholds don't depend on it, because they are calibrated per user. `scripts/check_radar.py` prints the real sample range.
- All SDK code stays in `autolock/radar.py`, which imports the SDK only when a `LiveRadar` is opened. Nothing else imports it, so the rest runs and tests without it.
- The angle gate (using the 3 Rx antennas to reject someone standing behind the chair) is optional. Build it only after the basic pipeline has been tuned on real recordings.

## Architecture

Processing is separate from hardware, so almost everything is developed and tested without the radar.

```
autolock/
  config.py          # loads config.toml into frozen dataclasses; every tunable lives there
  radar.py           # Frame / FrameSource, LiveRadar (SDK), ReplaySource, .npz recording format
  simulate.py        # synthetic FMCW frames: empty, seated, walkaway, slow_leave, walkby, walkby_empty, return, arrive
  processing.py      # range FFT, seat gate, macro-motion, micro-motion, breathing -> Features (dB)
  state_machine.py   # classify() features -> evidence/burst; Present / Checking / Away, time passed in
  calibrate.py       # empty seat + seated -> thresholds; python -m autolock.calibrate; calibration.toml
  lock.py            # lock_screen(): Windows / Linux / macOS, dry-run by default
  logger.py          # per-frame CSV in logs/
  keys.py            # l / r / q ground-truth keys (msvcrt on Windows, cbreak elsewhere)
  room.py            # ESP32 Wi-Fi CSI: parse receiver lines, motion score, RoomMonitor, serial reader, recordings
  notify.py          # desktop notification (Windows toast via PowerShell 5.1) and is_session_locked()
  run.py             # entry point: python -m autolock.run (live, --replay, --simulate)
scripts/
  check_radar.py     # is the radar connected and aimed right? (--dummy: settings check only)
  record.py          # raw frames to recordings/<label>_<timestamp>.npz, with l / r marks
  plot_recording.py  # PNG: range-time motion map, features with thresholds, state
  plot_breathing.py  # PNG + scores: is breathing visible? (breathing_test clips: normal / deep / hold)
  analyze_log.py     # README evaluation numbers from CSV logs (latency, false locks, re-arm)
  check_room.py      # is the ESP32 receiver sending CSI? (packets/s, RSSI, motion score)
  record_room.py     # raw CSI to recordings/room_<label>_<timestamp>.npz, m / s marks (moving / still)
  plot_room.py       # PNG: CSI amplitudes, motion score with threshold, packets/s; prints still vs moving
firmware/           # ESP-IDF projects csi_send / csi_recv, copied unchanged from espressif/esp-csi @8633d67
docs/WINDOWS_RADAR_GUIDE.md   # setup, radar check, recording protocol for the Windows PC
tests/               # pytest; simulator-based, plus a fake SDK and the real SDK's dummy device
config.toml          # all parameters
radar_files/         # Infineon RDK/SDK (vendor files, don't edit)
```

Data flow per frame: `FrameSource -> Processor -> Features -> classify -> PresenceStateMachine -> (lock_screen, CsvLogger)`.

## Decisions beyond the README

These are settled. Don't undo them without asking.

- **Micro-motion** is the variance of the seat-zone signal over the 2 s micro window; subtracting each bin's 2 s mean *is* the static clutter removal. A separate 3 s clutter window was dropped because it kept a departed user in the mean and delayed the lock by about 2 s.
- **Breathing only counts as presence while micro-motion is above the empty-seat noise floor** (`micro_floor_db`), and a macro burst clears the breathing history. Otherwise the 15 s breathing window would keep a departed user "present".
- **`burst_hold_s` (5 s):** a burst only shortens the wait if presence evidence disappears within 5 s of it, so an old posture shift doesn't speed up a later slow exit.
- **No "breathing required after a burst" rule.** The chair is assumed to be still once the user leaves; a rocking chair would delay the lock (documented in the README's limitations).
- **Features are in dB**: macro and micro relative to raw sample scale, breathing relative to 1 mm².
- **Seat zone 0.3–0.8 m** (not the README's original 0.9 m): in the first real recordings (2026-12-04) the user sat about 0.55–1.1 m from the radar, and a 0.9 m edge picked up someone standing just behind the chair, so the lock never came. The radar stays where it is for the demo. 0.9 m was tested as the fallback: it handles a user sitting back at about 0.9 m, but lets someone standing about 1 m behind the chair delay the lock to 16–18 s. 0.8 m was kept because only one of eleven clips (the user sitting back on the no-wheel chair, `walkaway-tosideOLD`) needed more. Switch to 0.9 m if users keep sitting past 0.8 m.
- **Calibration** (in `[calibration]`): micro threshold 65% of the way from empty to seated (above halfway, so a person just outside the zone doesn't count), noise floor = empty + 6 dB, burst threshold = seated 90th-percentile macro + 15 dB (typical, not peak, movement, so a stand-up clears it), breathing halfway when both were measured. 10 s countdown before the seated segment so sitting down isn't measured. It fails if seated and empty are less than 12 dB apart. On the real clips this gives burst about -53 dB (stand-ups peak about -43) and presence about -70 dB.
- The simulator's walk-away locks about 4.5 s after the user leaves the seat zone; a slow leave about 13 s. The real clips lock 3.9–6.1 s after the `l` mark (median 4.6 s) with these rules.
- On the real radar, breathing never crosses its threshold while seated (about -45 to -60 dB in most clips), so presence rests on micro-motion alone. That has been enough in every clip so far.
- **Breathing is not visible with the radar beside the laptop** (2026-12-05, `breathing_test` clip, `scripts/plot_breathing.py`): regularity at most 0.31 in the normal, deep and hold phases, and holding the breath is no quieter than breathing; body sway (5–10 mm over several seconds) dominates. For reference, simulated breathing scores 0.55–0.60 and real empty chairs at most 0.34. A breathing check would need a different placement (in front of the chest, closer, at chest height); test any new placement with a breathing_test clip first.

- **Room watch (ESP32 boards, `--room PORT`):** Wi-Fi CSI from Espressif's esp-csi get-started examples (sender broadcasts ESP-NOW at 100 Hz on channel 11; receiver prints `CSI_DATA` lines, 25 fields on the classic ESP32, data as imaginary/real pairs, 921600 baud). Motion score = mean over subcarriers of the variance of per-packet-normalised amplitude over 1 s windows, in dB. Watching starts on Away; on Away->Present the report ignores the first `ignore_after_lock_s` and last `ignore_before_return_s`, needs `min_motion_s` of motion, and reports data gaps instead of hiding them. The warning is delivered once Windows reports unlocked (`is_session_locked`), immediately in dry-run or where the lock state is unknown. The user's choices (2026-12-05): two boards, ESP-IDF, Windows notification. The radar's own range map could also show room movement, but the ESP32 boards are the chosen sensor.

## Key rules

- **Real locking is opt-in.** `python -m autolock.run` is a dry run (prints and logs WOULD LOCK). Only `--lock` calls the OS. Never run `--lock` on the Mac: it would lock it.
- **Windows lock:** `ctypes.windll.user32.LockWorkStation()`, checking its return value; `rundll32.exe user32.dll,LockWorkStation` only as a fallback. Linux: `loginctl lock-session`. macOS: `pmset displaysleepnow`.
- **`--sleep`** = lock, then turn the display off (`--lock` only locks; the two are exclusive): after a successful lock, turn the display off (Windows: `PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)`; Linux: `xset dpms force off`; macOS: already part of the lock). Never system sleep: the program and the USB radar must keep running to re-arm. A failed screen-off is reported but still counts as locked.
- Send the lock command **once** per Away transition. Never retry in a loop.
- **Watchdog:** `LiveRadar` waits at most `watchdog_s` (5 s) for a frame. If none arrives or the radar fails mid-run, `run.py` locks (or prints WOULD LOCK in dry-run) once and exits with code 3.
- **Live runs reuse `calibration.toml`** and only calibrate (5 s countdown, 10 s empty, 10 s countdown, 10 s seated, then save `calibration.toml`) with `--calibrate` or when no saved calibration exists. `--calibration FILE` uses another file; `--no-calibrate` uses the `config.toml` thresholds. `--calibrate` is refused with `--simulate` / `--replay`.
- All thresholds and timers come from `config.toml`. No magic numbers in processing or the state machine.
- The state machine takes timestamps as input, so it is tested with fake time and runs on recordings faster than real time.
- `--replay <file>` and `--simulate <scenario>` must work with no radar attached. Replays use the radar settings stored in the recording.
- Every frame is logged to `logs/<timestamp>.csv`, plus event rows (start, thresholds, transitions, `lock:...`, `ground_truth:left/returned`, `watchdog:...`). `scripts/analyze_log.py` depends on this format.
- Recordings (`.npz`, version 1): `frames` float32 `(n, rx, chirps, samples)`, `timestamps` relative to the first frame, `radar_config` and `info` as JSON, `events_t` / `events_kind` for the l / r marks.

## Build order and status

Work in this order, and get each step working end to end before the next. Update this list when a step changes.

1. Config, simulator, processing, state machine, with tests. **Done.**
2. `lock.py` with dry-run, `run.py --simulate`. **Done.**
3. `radar.py` LiveRadar, `scripts/record.py`, `scripts/check_radar.py`, `--replay`, watchdog, ground-truth keys. **Done on the Mac** (fake SDK and dummy device). First real run is on the Windows PC per the guide.
4. `scripts/plot_recording.py` **built**, and the first tuning pass is **done** (2026-12-04). Settings: seat zone 0.3–0.8 m, calibration from the 16:58 live run in `calibration.toml` (burst -54.2, presence -63.3, floor -87.3 dB). Clips in `recordings/`:
   - Chair without wheels (17:04–17:16): `empty_seat`, `seated_still`, `seated_active`, `walkaway-outcloseddoor`, `walkaway-outopendoor`, `walkaway-tosideOLD`.
   - Spinny wheeled chair (17:35–17:55): `walkaway-toside`, `slow_leave`, `walkby_seated`, `walkby_empty`, `return`.
   - Results: empty seat never counted as present; every seated clip stays Present (seated micro at least about 10 dB above the presence threshold); walk-aways lock 3.9–6.1 s after `l`, median 4.6 s; walk-bys neither lock nor delay the lock; return re-arms 2.7 s after `r`. The door (with a curtain) has no visible effect. Only failure: `walkaway-tosideOLD` (user sat back at about 0.9 m, so a false lock while seated); the re-done `walkaway-toside` passes.
   - Not yet exercised on real data: the slow-exit path (3 s quiet + 8 s grace). The `slow_leave` clip still triggered a burst.
   - Close call: in `seated_active`, leaning in closer than 0.3 m to the radar left the zone briefly (Checking for 1.4 s at 10.6 s).
   - To re-check all clips after a change (on the Mac; empty_seat is left out because runs start in Present, so its expected 11 s lock would count as false):
     ```bash
     for f in recordings/*.npz; do case $(basename $f) in empty_seat*) continue;; esac
       python -m autolock.run --replay $f --calibration calibration.toml --log-dir /tmp/eval > /dev/null; done
     python scripts/analyze_log.py /tmp/eval
     ```
5. `calibrate.py` and live `run.py` **built**. Calibration with the new rules **confirmed** on the real radar (16:58 run: seated and empty 46 dB apart; 3.5 min of active sitting afterwards with no false lock). The real `--lock` on Windows is **confirmed** too (guide step 1: the simulated walk-away locked the PC). Remaining: the demo chair has wheels but doesn't spin; calibrate on it before filming.
6. `scripts/analyze_log.py` **built**. Remaining: run the README evaluation with at least three people and fill in its Results column.
7. Room watch with the ESP32 boards **built and tested on simulated CSI** (firmware copied, `room.py`, `notify.py`, `--room`, check/record/plot scripts). Remaining: flash the boards, `check_room.py`, record quiet / walking / desk / outside clips, tune `[room] motion_db` (placeholder -25 dB from simulation: still about -30, moving -22 to -15), then a live `--lock --room` test of the notification after unlock.

## Git commits

- **No attribution of any kind.** No `Co-Authored-By` line, no "Generated with Claude Code" line, no other trailer. (`.claude/settings.json` turns these off on the Mac; it is local and not committed, so follow this rule regardless.)
- **One line only.** A short subject in the imperative, under 60 characters (e.g. `Add state machine`, `Fix seat gate range`). No body, no bullet list, no second paragraph.
- **One commit per piece of work.** Commit each module or feature separately as soon as it works. Files that belong together go in the same commit: a module and its tests, or a config change and the code that reads it.
- Stage files by explicit path, not `git add -A`, so recordings, logs or `radar_files/` changes never slip in.
- Do not mix unrelated changes in one commit, and do not push unless asked.
- Don't push changes to the `[thresholds]` in `config.toml` without telling the team: tuning happens on the shared recordings.

## Conventions

- numpy and scipy for signal processing, matplotlib for plots. Avoid heavy frameworks.
- Type hints and short docstrings on public functions.
- Committed and shared: `recordings/` (about 15 MB per 40 s clip), `logs/` and `calibration.toml` from the Windows PC. A live run with `--calibrate` (or with no `calibration.toml`) rewrites it, so pull before running and commit it when it should be shared. Logs from simulator runs and experiments on the Mac are not committed (write them elsewhere with `--log-dir`). Git-ignored: `.venv/`, `.claude/`.
- Scripts in `scripts/` are run as `python scripts/<name>.py` and add the repo root to `sys.path` themselves. Tests load them with `importlib` (register the module in `sys.modules` if it uses dataclasses).
- Charts follow one style (see `scripts/plot_recording.py`): stacked panels on one time axis, never two y-scales; one series color; thresholds and marks labelled directly in gray.
- Keep README.md in sync with the code (commands, parameters, limitations), and the Windows guide in sync with what the partner has to run.

## Running on the Windows PC

Full instructions: [docs/WINDOWS_RADAR_GUIDE.md](docs/WINDOWS_RADAR_GUIDE.md). In short, in PowerShell from the repo folder:

```powershell
git pull
py -m venv .venv                                  # first time only
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install "radar_files\Tools\Radar-Development-Kit\3.6.5\assets\software\radar_sdk\radar_sdk\python_wheels\ifxradarsdk-3.6.4+4b4a6245-py3-none-win_amd64.whl"
python -m pytest                                  # manual Windows test run
python scripts\check_radar.py                     # radar connected and aimed?
python scripts\record.py walkaway --seconds 40    # record a clip (l / r / q keys)
python -m autolock.run                            # live, dry-run (reuses calibration.toml)
python -m autolock.run --calibrate                # live, calibrate again first
python -m autolock.run --lock                     # live, really locks
python -m autolock.run --sleep                    # live, locks and turns the screen off
```

If PowerShell blocks the activate script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.
