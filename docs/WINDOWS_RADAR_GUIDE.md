# Radar setup and recordings on the Windows PC

This guide is for the teammate with the Windows PC and the radar. All the code that doesn't need the radar is already written and tested on a Mac. Here is what's left for you:

1. Set up Python on the Windows PC and test the real screen lock (once, about 10 minutes).
2. Check that the radar works (1 minute).
3. Record a set of short clips (about 30 minutes in total).
4. Send the clips back so the seat zone and thresholds can be tuned on real data.

Apart from the one lock test in step 1, please don't use `--lock` yet. The thresholds are still placeholders until they've been tuned on your recordings, so a real lock would just keep locking the PC.

## What the code does, in short

The radar sits on the desk beside the laptop, about 50 cm from the user's chest. Python reads its frames over USB and measures motion and breathing between 30 and 80 cm from the radar (the "seat zone"). When that evidence goes away (the user left), the program locks the computer. Right now it only prints `WOULD LOCK`; real locking needs `--lock`. The full spec is in [README.md](../README.md).

| File | What it is |
| --- | --- |
| `config.toml` | All settings: radar chirp settings, seat zone, thresholds, timers |
| `autolock/radar.py` | The only code that talks to the Infineon SDK |
| `scripts/check_radar.py` | "Is the radar working?" check |
| `scripts/record.py` | Records raw radar frames to `recordings\` |
| `scripts/plot_recording.py` | Draws a recording as a PNG: motion vs range, features, state |
| `python -m autolock.run` | The main program (live, `--replay <file>`, or `--simulate <scenario>`); `--room COM5` adds the room sensor |
| `scripts/check_room.py`, `record_room.py`, `plot_room.py` | Room sensor (ESP32): check, record, plot |

## 1. One-time setup

You need **64-bit Python 3.11, 3.12 or 3.13**. Check in PowerShell:

```powershell
py --version
```

If that fails or shows an older version, install Python from python.org: the "Windows installer (64-bit)". Tick "Add python.exe to PATH" during the install.

Then, in PowerShell, from the repo folder:

```powershell
git pull
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

If PowerShell says running scripts is disabled, run this once and then activate again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
.venv\Scripts\Activate.ps1
```

Your prompt now starts with `(.venv)`. **Every time you open a new PowerShell window, `cd` to the repo and run `.venv\Scripts\Activate.ps1` again.** Everything gets installed into the `.venv` folder, not system-wide.

### Install the Infineon Radar SDK (Python wrapper)

The SDK isn't on PyPI, but its `.whl` file is in the repo under `radar_files\`. From the repo folder, with the venv active:

```powershell
pip install "radar_files\Tools\Radar-Development-Kit\3.6.5\assets\software\radar_sdk\radar_sdk\python_wheels\ifxradarsdk-3.6.4+4b4a6245-py3-none-win_amd64.whl"
```

Make sure you pick the `win_amd64` file. The other `.whl` files in that folder are for Linux and macOS.

### Check the setup (no radar needed)

```powershell
python -m pytest
python -m autolock.run --simulate walkaway
python scripts\check_radar.py --dummy
```

What to expect:

- **`pytest`:** all tests pass (a few may say "skipped"; that's fine).
- **The simulation:** prints `WOULD LOCK` about 4–5 s after the simulated user leaves.
- **`--dummy`:** ends with `OK    The SDK accepts the [radar] settings`.

If any of these fail, stop and send the full output.

### Test the real screen lock (no radar needed)

This checks that the program can lock Windows, using the simulated walk-away instead of the radar. **Save your work first: the PC will really lock.**

```powershell
python -m autolock.run --simulate walkaway --lock --realtime
```

`--realtime` plays the simulation at normal speed, so nothing happens for about 20 s. Then the simulated user leaves, and at about 25 s:

- The screen locks **once**. Unlock it with your normal password or PIN. The program never unlocks anything itself.
- Back in PowerShell, the line after `Checking -> Away` ends in `locked`, and the summary says `1 lock(s)`.

If the screen didn't lock, or PowerShell shows `LOCK FAILED`, send the full output.

To test the "lock and black screen" mode, run the same thing with `--sleep` instead of `--lock`:

```powershell
python -m autolock.run --simulate walkaway --sleep --realtime
```

At about 25 s the PC locks and the screen goes black (the display is turned off; the PC keeps running). Move the mouse or press a key to bring up the lock screen. In PowerShell the line ends in `locked, screen off`. If it says `screen off failed`, the lock still worked; send the output.

## 2. Check the radar

1. Plug the BGT60TR13C board into USB.
2. **Close Radar Fusion GUI** and anything else that might be using the radar. Only one program can talk to it at a time.
3. Put the radar on the desk beside the laptop, aimed at chest height, about 50 cm from where you sit.
4. Sit normally in front of the laptop, then run:

```powershell
python scripts\check_radar.py
```

It reads 5 s of frames and should end with `OK    Radar is working.` Check two lines in particular:

- `measured frame rate`: should be about 20 /s.
- `strongest moving`: should be inside the seat zone (0.3–0.8 m), which is your chest while you breathe. If it shows something further away, re-aim the radar at your chest, keeping it in the same spot on the desk, and run the check again.

**Copy the whole output and send it.** It shows how the real radar scales its samples, which we need for the tuning.

## 3. Record the clips

Each recording saves the raw radar data to `recordings\<label>_<date-time>.npz`. While a recording runs, the PowerShell window must have keyboard focus:

| Key | When to press it |
| --- | --- |
| `l` | the moment the user gets up out of the chair (user **l**eft) |
| `r` | the moment the user is sitting again (user **r**eturned) |
| `q` | stop early (the clip is still saved) |

These key presses are the "ground truth" used to measure how fast the system locks. It's easiest with two people, one sitting and one pressing keys. If you're alone, press `l` right as you stand up and `r` right after you sit down.

For every clip: keep the radar and chair in the same place, keep the area 1–2 m behind the chair clear unless the clip says otherwise, and say in your notes if anything unusual happened.

| # | Command | What to do |
| --- | --- | --- |
| 1 | `python scripts\record.py empty_seat --seconds 30` | Nobody in the chair, nobody within about 2 m. Start it and step away. |
| 2 | `python scripts\record.py seated_still --seconds 60` | Sit normally and stay still: read or watch something. |
| 3 | `python scripts\record.py seated_active --seconds 60` | Sit and act normally: type, pick up your phone, lean back, stretch once. Don't get up. |
| 4–6 | `python scripts\record.py walkaway --seconds 40` (3 times) | Sit for about 15 s, then stand up and walk away normally (press `l`). Stay at least 3 m away until it ends. |
| 7–8 | `python scripts\record.py slow_leave --seconds 45` (2 times) | Sit for about 15 s, then slide out of the chair slowly over about 5 s, no sharp stand-up (press `l` when you're out of the chair). Walk away. |
| 9 | `python scripts\record.py walkby_seated --seconds 60` | User stays seated the whole time. A second person walks past behind or beside the chair at about 1 m, then 1.5 m, then 2 m from the radar. |
| 10 | `python scripts\record.py walkby_empty --seconds 40` | User sits for about 10 s, then leaves (press `l`). A few seconds later a second person walks past at about 1 m. |
| 11 | `python scripts\record.py return --seconds 60` | Sit for about 15 s, leave (`l`), stay away about 20 s, come back and sit down (`r`), stay seated until it ends. |

Each clip is about 1 MB per second. After each one, the script prints the file name and a command to play it back.

### Optional: look at a clip

```powershell
python -m autolock.run --replay recordings\walkaway_<date-time>.npz -v
```

This prints the measured features once per second, plus the state changes. Don't worry if it doesn't lock at the right moment yet: the thresholds haven't been tuned for the real radar. Making it lock correctly is the next step, and these recordings are what it's tuned on.

To see a clip as a picture:

```powershell
python scripts\plot_recording.py recordings\walkaway_<date-time>.npz
```

This writes a `.png` next to the recording. The top panel shows motion by distance from the radar over time, with the seat zone between the dashed lines. While seated, you should show up as a dark band at about 0.5 m, and passers-by should appear above the zone.

### Optional: live dry run

```powershell
python -m autolock.run -v
```

This runs live on the radar, without locking. If there is no `calibration.toml` yet, it starts with a guided 35-second calibration: leave the seat empty when it says so, then sit down when it says so (you get 10 s to sit and settle). It saves the result to `calibration.toml`, and later runs reuse it and start straight away. To calibrate again (different person or chair, or the radar was moved), add `--calibrate`: `python -m autolock.run --calibrate -v`. Then press `l` / `r` as above, and `q` or Ctrl+C to stop. If calibration says empty and seated look the same, re-aim the radar at your chest and try again. Every run also writes a log to `logs\<date-time>.csv`; send those too if you do this. If the radar stops sending frames for 5 s, the program prints `WATCHDOG` and stops. With `--lock` it would also lock the PC as a fail-safe.

### Optional: test whether breathing is visible (for example after moving the radar)

Sit as still as possible where you normally sit and record 60 s, switching every 20 s (the script prints the time every 5 s): breathe normally, then take big slow deep breaths, then hold your breath. Don't press `l` / `r`.

```powershell
python scripts\record.py breathing_test --seconds 60
python scripts\plot_breathing.py recordings\breathing_test_<date-time>.npz
```

The second command prints a score per phase and writes a `.png` next to the recording. If breathing is really seen, the blue breathing-band line shows a regular wave during the normal and deep phases (marked "breathing visible", regularity 0.5 or more) and goes flat while you hold your breath. With the radar beside the laptop (2026-12-05), no phase showed any rhythm.

## Room sensor (ESP32 boards)

Two ESP-WROOM-32U boards watch the room while the PC is locked. If someone moves in the room while you're away, you get a Windows notification after you unlock. One board (the **sender**) only needs power; the other (the **receiver**) is plugged into the PC by USB.

1. **Flash the boards once**, following [firmware/README.md](../firmware/README.md) (ESP-IDF 5.5; attach the antennas first). Note the receiver's COM port in Device Manager, for example `COM5`.
2. **Update the Python packages** (the room sensor needs `pyserial`), in the repo folder with the venv active:

   ```powershell
   git pull
   pip install -r requirements.txt
   ```

3. **Check the sensor** with the sender powered and the receiver plugged in:

   ```powershell
   python scripts\check_room.py COM5
   ```

   It should end with `OK    Room sensor is working.` and show about 100 packets/s.
4. **Record clips for tuning.** The movement threshold in `config.toml` is a placeholder until it is set from real recordings. Put the boards where they will stay, then record (press `m` when someone starts moving, `s` when everyone is still or out of the room):

   | Command | What to do |
   | --- | --- |
   | `python scripts\record_room.py COM5 quiet --seconds 60` | Room empty (or nobody moving) the whole time |
   | `python scripts\record_room.py COM5 walking --seconds 60` | Empty for about 15 s, then someone walks around the room for about 20 s (`m`, then `s` when they stop or leave), then empty again |
   | `python scripts\record_room.py COM5 desk --seconds 60` | Someone walks up to the desk and touches the laptop for about 10 s (`m` ... `s`), as a snooper would |
   | `python scripts\record_room.py COM5 outside --seconds 60` | Someone walks past outside the room or the door (`m` ... `s`); this should ideally not count |

   Look at one with `python scripts\plot_room.py recordings\room_walking_<date-time>.npz`; it prints the motion score while still vs moving. Commit and push the clips.
5. **Try it live** with the radar:

   ```powershell
   python -m autolock.run --lock --room COM5
   ```

   Sit down, then leave. After the PC locks, have someone else walk around the room for about 15 s (starting at least 10 s after the lock), then come back and sit down. Once you've unlocked, a notification should say when movement was detected. The PowerShell window shows `room: watching ...` at the lock and `ROOM WARNING: ...` after unlocking; send the log from `logs\`.

The first 10 s after the lock (you walking out) and the last 10 s before you're back (walking in) are ignored, and movement shorter than 2 s doesn't count. If the receiver stops sending while you're away, the warning says so instead of claiming the room was quiet.

## 4. Send everything back

Recordings, logs and `calibration.toml` are shared through git:

1. Commit the new clips in `recordings\`, any live-run logs in `logs\`, and `calibration.toml`, then push.
2. Send the `check_radar.py` output from step 2.
3. Add short notes: who sat in the chair, how far the radar was from the chest, and anything odd (for example "clip 5: tripped over the bag" or "fan running").

A run with `--calibrate` (or the first run without a `calibration.toml`) rewrites `calibration.toml`, so `git pull` before a session to avoid conflicts.

## Rules for this repo

- Commit messages are one line, in the imperative, under 60 characters (e.g. `Fix seat gate range`). No `Co-Authored-By` or other trailers.
- Don't commit `.venv\`. The Infineon SDK files stay in `radar_files\`; don't move them.
- Don't push changes to `config.toml` thresholds without telling the team; tuning happens on the recordings.

## Troubleshooting

| Problem | What to try |
| --- | --- |
| `No radar found` | Close Radar Fusion GUI. Unplug and replug the board, or try another USB port or cable. If Radar Fusion GUI itself can see the board when Python is closed, the driver is fine. |
| `ifxradarsdk ... is not a supported wheel on this platform` | Your Python is 32-bit or too old, or you picked a non-`win_amd64` file. Install 64-bit Python 3.11+ and recreate the venv (delete `.venv`, run the setup again). |
| `The Infineon Radar SDK (ifxradarsdk) is not installed` | The venv isn't active (no `(.venv)` in the prompt), or the SDK step was skipped. |
| `The radar rejected the [radar] settings` | Send the full output; don't edit `config.toml` by hand. |
| Frame rate well below 20 /s, or `FIFO overflow` warnings | Close other programs, plug the board directly into the PC (no USB hub), and run again. Send the output if it persists. |
| Keys `l` / `r` / `q` do nothing | Click on the PowerShell window so it has keyboard focus. |
| `python` runs the wrong Python | Activate the venv first: `.venv\Scripts\Activate.ps1`. |
