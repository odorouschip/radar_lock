# ESP32 room-motion firmware (Wi-Fi CSI)

Two ESP-WROOM-32U boards watch for movement in the room while the computer is locked:

| Board | Firmware | Connection |
| --- | --- | --- |
| Sender | `csi_send`: broadcasts a small ESP-NOW packet 100 times per second on Wi-Fi channel 11 | Power only (any USB port or charger) |
| Receiver | `csi_recv`: for every packet from the sender, prints one `CSI_DATA,...` line with the channel state information (CSI) | USB to the PC running `autolock` (921600 baud) |

A person moving near or between the boards changes how the Wi-Fi signal reaches the receiver on each subcarrier; `autolock/room.py` turns that into a room motion score.

Both projects are copied unchanged from Espressif's `esp-csi` repository, `examples/get-started/csi_send` and `csi_recv`, at commit `8633d67` (2026-04-22): <https://github.com/espressif/esp-csi>. The source headers carry Espressif's copyright; the example code is public domain (CC0), the repository is Apache-2.0. They support the classic ESP32 used on the ESP-WROOM-32U and were made with ESP-IDF 5.5.

## Hardware notes

- **Attach the external antennas before powering the boards.** The ESP-WROOM-32U has a U.FL antenna connector and no antenna on the board.
- Put the boards at least 1 m apart, so the part of the room you want to watch is between or around them.

## Build and flash on Windows

1. Install ESP-IDF **v5.5** with Espressif's Windows installer (see "Get Started" for ESP32 at <https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32/get-started/>). It creates an "ESP-IDF" PowerShell or Command Prompt shortcut; use that terminal for the commands below. ESP-IDF has its own Python; this does not touch the project's `.venv`.
2. Plug in one board and find its port in Device Manager under "Ports (COM & LPT)", for example `COM3`.
3. Flash the sender (from the repo folder, in the ESP-IDF terminal):

   ```powershell
   cd firmware\csi_send
   idf.py set-target esp32
   idf.py -p COM3 flash
   ```

4. Plug in the other board (for example `COM4`) and flash the receiver:

   ```powershell
   cd ..\csi_recv
   idf.py set-target esp32
   idf.py -p COM4 flash
   ```

   The first build downloads the `esp_csi_gain_ctrl` component automatically.

5. Optional: `idf.py -p COM4 monitor` shows `CSI_DATA,...` lines scrolling about 100 times per second while the sender is powered (exit with Ctrl+]). Close the monitor before running `autolock`, because only one program can use the port.

`set-target` only needs to be run once per project. Build output (`build/`, `sdkconfig`, `managed_components/`, `dependencies.lock`) is git-ignored.

## If the receiver prints nothing

- The sender must be powered and both must use the same channel: `CONFIG_LESS_INTERFERENCE_CHANNEL` (11) at the top of both `main/app_main.c` files. If channel 11 is busy, change it in **both** files and flash both boards again.
- The receiver only reports packets from the sender's fixed MAC address `1a:00:00:00:00:00` (set in both files).
