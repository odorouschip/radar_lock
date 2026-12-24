# User guide

This guide explains how the radar auto-lock decides that you have left, how to set it up and run it, and what to do when it locks too early or too late. For the full technical description (signal processing, parameters, test results), see the [README](../README.md).

<p align="center">
  <img src="setup.jpg" width="520" alt="The setup: radar beside the laptop facing the chair, two ESP32 boards on the floor for the room monitor">
</p>

## What it does

A small 60 GHz radar on your desk watches the chair in front of your computer. While you sit there, even perfectly still, it sees the tiny movements every seated person makes. When those movements stop because you have walked away, the program locks the computer, usually within about 5 seconds.

It only ever **locks**. It never unlocks anything: when you come back, you log in with your own password as usual.

As an option, two ESP32 Wi-Fi boards can watch the room while the computer is locked. If someone moves around while you are away, you get a notification after you log back in.

## How it decides you have left

The radar measures how far away things are, so the program only looks at a **seat zone** between 30 and 80 cm from the radar. People walking past farther away, behind or beside the chair, are ignored. Inside the seat zone it looks for two things:

- **Small movements**: posture shifts, typing, breathing. As long as these are there, you count as present.
- **Large, fast movements**: standing up and walking off.

The program is always in one of three states:

| State | Meaning |
| --- | --- |
| **Present** | Someone is in the seat. |
| **Checking** | The seat has gone quiet. A short timer runs; if movement comes back, it returns to Present and nothing happens. |
| **Away** | The timer ran out. The lock command is sent once. |

How long it waits depends on how you left:

| How you left | When it locks |
| --- | --- |
| Stood up and walked away (the usual case) | About 1 s of quiet + 2 s grace: typically **4–5 s** after you get up |
| Slid out slowly, no clear stand-up | About 3 s of quiet + 8 s grace: within about **11 s** |

Because it waits for presence to disappear rather than trying to catch the moment you stand up, a missed stand-up only makes the lock a few seconds slower; it still locks.

When you come back and sit down, it returns to Present after about 3 s, ready for the next time you leave.

## What you need

- The **Infineon XENSIV BGT60TR13C** radar board (60 GHz), connected by USB.
- A computer with **Python 3.11 or newer**. Windows is the main target; macOS and Linux work too (see [Lock modes](#lock-modes)).
- Optional, for the room monitor: **two ESP-WROOM-32U boards** with external antennas.

Installation (Python environment and the Infineon SDK's Python package) is described in the README's [Installation](../README.md#installation) section. The commands below assume the virtual environment is active: your prompt starts with `(.venv)`.

## Placing the radar

- Put the radar on the desk **beside the laptop**, aimed at **chest height** where you sit.
- Your chest should be about **50–70 cm** from the radar when you sit normally. Anything between 30 and 80 cm counts as the seat.
- Keep the area right behind the chair clear if you can: someone standing within 80 cm of the radar looks like you.
- **Don't move the radar after calibrating.** If you do, calibrate again (see below).

Then check that the radar works and is aimed well. Close Radar Fusion GUI or any other program using the radar first, sit normally, and run:

```bash
python scripts/check_radar.py
```

It reads 5 s of frames and should end with `OK    Radar is working.` Check these two lines:

- `measured frame rate`: about 20 per second.
- `strongest moving`: should be inside 0.3–0.8 m, which is you. If it shows something farther away, re-aim the radar at your chest without moving it to a different spot on the desk, and run the check again.

## Try it without the radar first

The program can play a simulated walk-away, so you can see what it does before using the radar:

```bash
python -m autolock.run --simulate walkaway
```

It prints the simulated user leaving at about 20 s, then `Present -> Checking`, then `Checking -> Away` and `WOULD LOCK` about 4–5 s later.

To check that the program can really lock your computer, **save your work** and run:

```bash
python -m autolock.run --simulate walkaway --lock --realtime
```

`--realtime` plays the simulation at normal speed, so nothing happens for about 20 s. At about 25 s the computer locks once. Log back in as usual.

## First run: calibration

Everyone, and every chair, looks slightly different to the radar, so the first live run calibrates itself. Start it with:

```bash
python -m autolock.run
```

Then follow the prompts on screen. Nothing needs to be pressed, and it takes about 35 s:

1. **0–5 s:** leave the seat and move at least 2 m away.
2. **5–15 s:** the empty seat is measured. Stay away; nobody else should be near the desk.
3. **15–25 s:** come back, sit down normally and settle in.
4. **25–35 s:** you are measured sitting normally. Then the normal run starts with you seated.

The result is saved to `calibration.toml`, and every later run reuses it and starts straight away. **Calibrate again** with `--calibrate` when a different person uses it, the chair changes, or the radar has been moved:

```bash
python -m autolock.run --calibrate
```

If calibration stops with a message that seated and empty are too close together, the radar could not tell you from the empty chair. Check that it is aimed at your chest, that the seat really was empty during the first part, and try again.

## Everyday use

### Lock modes

**By default the program does not lock anything.** It runs as a "dry run" and prints `WOULD LOCK` when it would have locked, so you can test it safely. Choose a mode when you start it:

| Command | What happens when you leave |
| --- | --- |
| `python -m autolock.run` | Prints `WOULD LOCK` only (dry run) |
| `python -m autolock.run --lock` | Locks the computer |
| `python -m autolock.run --sleep` | Locks the computer and turns the screen off |

`--sleep` turns off only the display, not the computer: the program and the radar keep running, so it is ready again when you come back. Moving the mouse or pressing a key shows the lock screen.

How the lock works on each system:

- **Windows:** the standard Windows lock (the same as pressing Windows+L).
- **macOS:** the display goes to sleep. This only locks if "Require password immediately after sleep or screen saver begins" is turned on in System Settings.
- **Linux:** `loginctl lock-session`, and `xset dpms force off` for `--sleep`.

### What you see while it runs

Each state change is printed with the time since the start, for example:

```text
  t=  65.81 s  Present -> Checking  (burst, then no evidence for 1.0 s)
  t=  67.81 s  Checking -> Away  (no evidence after 2.0 s grace (after burst))
  t=  67.81 s  locked
  t=  90.48 s  Away -> Present  (presence for 3.0 s (re-armed))
```

Add `-v` to also print the measured values once per second.

### Keys

While the program runs, its window must have keyboard focus for these keys:

| Key | What it does |
| --- | --- |
| `l` | Marks the moment you **l**eft (for measuring how fast it locked) |
| `r` | Marks the moment you **r**eturned |
| `q` | Quits (Ctrl+C works too) |

`l` and `r` don't change what the program does. They are written to the log, so `scripts/analyze_log.py` can measure the lock time afterwards.

### If the radar stops

If no frame arrives from the radar for 5 s (for example, the USB cable comes out), the program prints `WATCHDOG`, locks the computer as a precaution (with `--lock` or `--sleep`) and stops.

### Logs

Every run writes a log to `logs/<date-time>.csv`: one row per radar frame with the measured values and the state, plus a row for every state change and lock. `python scripts/analyze_log.py logs` turns the logs into lock times and false-lock counts.

## Room monitor (optional)

The room monitor uses two ESP32 boards and Wi-Fi to notice movement in the room while the computer is locked:

- One board (the **sender**) only needs power. It sends 100 small Wi-Fi packets per second.
- The other board (the **receiver**) is plugged into the computer by USB. It measures how each packet arrived (Wi-Fi channel state information) and passes that on.
- When someone moves in the room, their body changes how the Wi-Fi signal travels, and the measurements start to fluctuate. In a still, empty room they stay steady.

### Setting it up

1. **Flash the boards once**, following [firmware/README.md](../firmware/README.md). Attach the antennas before powering them.
2. Place the boards at least 1 m apart, where they will stay. Find the receiver's serial port: on Windows it is shown in Device Manager under "Ports", for example `COM5`.
3. With the sender powered and the receiver plugged in, check the link:

   ```bash
   python scripts/check_room.py COM5
   ```

   It should show about 100 packets per second and end with `OK    Room sensor is working.`

### Using it

Add `--room` and the receiver's port to a live run:

```bash
python -m autolock.run --lock --room COM5
```

When the computer locks, the program prints `room: watching for movement while locked`. When you come back and log in, and something moved for 2 s or more while you were away, a notification tells you when. In the program's window you see `ROOM WARNING: ...`.

- **Your own leaving and returning are ignored:** the first 10 s after the lock and the last 10 s before you sit back down don't count. If you were away for less than about 20 s, nothing is checked, and the program says so.
- **If the receiver stopped sending** while you were away, the warning says the room could not be checked for that time, instead of reporting a quiet room.
- The notification appears after you unlock on Windows. On other systems it appears when you are back in your seat.

The movement threshold (`[room] motion_db` in `config.toml`) is a starting value from simulated data. To tune it for your room, record a quiet room and someone walking around (`scripts/record_room.py`), look at the motion score with `scripts/plot_room.py`, and set the threshold between the two. Wi-Fi sensing can also pick up movement just outside the room, for example in a hallway next to one of the boards.

## When it doesn't behave

### It locks while I'm still sitting there

| Likely cause | What to do |
| --- | --- |
| You sat back farther than about 80 cm from the radar, for example with the chair rolled back | Sit closer, or move the radar so your normal position is about 50–70 cm away, then calibrate again |
| You leaned in closer than 30 cm, or a big stretch took you out of the seat zone for several seconds | Usually harmless if brief. If it happens often, move the radar slightly back and calibrate again |
| The calibration was done with a different person, chair or radar position | Run with `--calibrate` |
| Someone was moving near the empty chair during calibration | Run with `--calibrate`, keeping the area clear in the first part |

### It doesn't lock, or locks late, after I leave

| Likely cause | What to do |
| --- | --- |
| Someone is standing right behind the chair, inside the seat zone | It counts them as you. Locks once they move away. |
| The chair keeps rocking or swinging after you get up | The movement counts as presence until the chair stops |
| You slid out slowly | Expected: the slow path waits up to about 11 s |
| The program runs in dry-run mode | Add `--lock` or `--sleep` |

### Error messages

| Message | What to try |
| --- | --- |
| `No radar found` | Close Radar Fusion GUI or any other program using the radar. Unplug and replug the board, or try another USB port or cable. |
| `The Infineon Radar SDK (ifxradarsdk) is not installed` | Activate the virtual environment, or install the SDK's Python package (see the README's Installation section). |
| `... is not a supported wheel on this platform` | The SDK package doesn't match your Python: you need 64-bit Python 3.11+ and the file for your operating system. |
| Frame rate well below 20 per second, or `FIFO overflow` warnings | Close other programs and plug the radar directly into the computer, not through a hub. |
| Keys `l` / `r` / `q` do nothing | Click on the program's window so it has keyboard focus. |
| `ROOM SENSOR: ...` | The receiver board stopped sending. Check its USB cable and run `scripts/check_room.py` again. |
| `cannot open the room sensor on COM5` | Check the port in Device Manager, and close any other program using it (such as `idf.py monitor`). |
| PowerShell won't run the activate script | Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once. |

## Looking at the data (optional)

These tools record and inspect what the radar sees, which helps when tuning the system for a new desk or chair:

| Command | What it does |
| --- | --- |
| `python scripts/record.py walkaway --seconds 40` | Records raw radar frames to `recordings/walkaway_<date-time>.npz`. Press `l` / `r` as you leave and return. |
| `python -m autolock.run --replay <file>.npz -v` | Runs the program on a recording instead of the live radar, faster than real time |
| `python scripts/plot_recording.py <file>.npz` | Draws a recording as a picture: movement by distance over time, the measured values with their thresholds, and the state |
| `python scripts/analyze_log.py logs` | Lock times, missed departures and false locks from the logs |
| `python scripts/record_room.py COM5 walking` | Records the room sensor. Press `m` when someone starts moving and `s` when everyone is still. |
| `python scripts/plot_room.py <file>.npz` | Draws a room recording and prints the motion score while still and while moving |

The `recordings/` folder holds the clips used to test the system: an empty seat, sitting still and active, walking away in several ways, people walking past, and leaving and returning.

## Settings

All settings are in `config.toml`: the radar settings, the seat zone, the timers, the thresholds and the room monitor. A calibration only replaces the four `[thresholds]` values, and saves them in `calibration.toml`. The most useful ones to change:

| Setting | Default | What it changes |
| --- | --- | --- |
| `[processing] seat_max_m` | 0.80 | Where the seat zone ends. Raise it to 0.9 if users sit farther back, at the cost of people standing behind the chair counting as the user. |
| `[timing] grace_after_burst_s` | 2 | Wait after a stand-up before locking |
| `[timing] grace_no_burst_s` | 8 | Wait after a slow, quiet exit before locking |
| `[room] motion_db` | -25 | How much Wi-Fi fluctuation counts as movement |

The README's [Tunable parameters](../README.md#tunable-parameters) table lists the timers.
