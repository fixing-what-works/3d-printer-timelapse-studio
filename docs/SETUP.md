# Setup Guide — 3D Printer Timelapse Studio

This walkthrough gets **3D Printer Timelapse Studio** running on Windows with any Klipper printer (Moonraker) and an Android phone over USB or Wi-Fi ADB—from a freshly powered-on printer through your first 4K timelapse.

---

## 1. Windows Prerequisites

You need **Python 3.10+** (from [python.org](https://www.python.org/downloads/) or Microsoft Store, with the `py` launcher enabled) plus `adb`, `scrcpy`, and `ffmpeg`.

Run the included setup helper in PowerShell to install `adb`, `scrcpy`, and `ffmpeg` via `winget`, create `%USERPROFILE%\Videos\Voron` (default output folder), and configure Android **Stay Awake while plugged in**:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\windows\setup-pixel-adb.ps1 -InstallDeps
```

> **Tip:** If you prefer manual installs, ensure `adb.exe`, `scrcpy.exe`, and `ffmpeg.exe` are on your Windows `PATH`, or set `adb.executable` / `output.ffmpeg_executable` in `daemon/config.yaml`.

---

## 2. Klipper Configuration (Any Klipper Printer)

1. **Upload the macro file**: Copy [`klipper/pixel_timelapse.cfg`](../klipper/pixel_timelapse.cfg) into your Klipper config directory (typically `~/printer_data/config/` via Fluidd/Mainsail file manager or SCP).
2. **Tune defaults for your printer** (optional—you can also override most of these live from the Studio UI **Capture** tab):
   | Variable | Default | How to Choose for Your Printer |
   | :--- | :--- | :--- |
   | `variable_park_x`, `variable_park_y` | `240.0`, `240.0` | Pick a safe corner inside your `stepper_x` / `stepper_y` `position_max` where the toolhead clears the print and camera view (e.g. `290, 290` for a 300mm bed, `340, 340` for 350mm, `115, 115` for V0.2, or `10, 210` on a bed-slinger). |
   | `variable_retract` | `0.8` mm | Keep short (`0.6–1.0 mm`) on direct-drive all-metal hotends to avoid heatbreak jams; Bowden extruders typically use `3.0–5.0 mm`. |
   | `variable_z_hop` | `0.4` mm | Vertical lift before parking (automatically clamped to `axis_maximum.z`). |
   | `variable_travel_speed` | `300.0` mm/s | Toolhead park/return travel speed (`200–350 mm/s` depending on printer limits). |
   | `variable_settle_ms` | `450` ms | Pre-snap settle pause after parking (before `SNAP` fires) so gantry vibration dies down and HDR+ ZSL buffers fill with stationary frames. |
   | `variable_dwell_ms` | `800` ms | Post-`SNAP` dwell time to allow the phone shutter to fire before unparking. |
3. **Include it in `printer.cfg`**:
   ```ini
   [include pixel_timelapse.cfg]
   ```
   *(Note: `pixel_timelapse.cfg` already declares `[respond]`, which Moonraker needs to forward `PIXEL_CAM` events.)*
4. **Hook into your `PRINT_START` and `PRINT_END` macros** (whether they live in `printer.cfg`, `macros.cfg`, or another included file):
   ```ini
   [gcode_macro PRINT_START]
   gcode:
       # ... homing, bed heating, QGL/mesh, nozzle heat & prime ...
       # (If your printer has enclosure LEDs, turn them on before this line)
       PIXEL_PRINT_START

   [gcode_macro PRINT_END]
   gcode:
       # ... retract, wipe, park toolhead clear of the part, heaters/fans off ...
       PIXEL_PRINT_END
       # (If you dim or turn off enclosure LEDs, do it after PIXEL_PRINT_END so the final frame is lit)
   ```
   - **Using slicer-only Start/End G-code instead of Klipper `PRINT_START`/`PRINT_END` macros?** Add `PIXEL_PRINT_START` at the very end of your slicer's Start G-code, and `PIXEL_PRINT_END` right after your final park move in your slicer's End G-code.
   - **`CANCEL_PRINT` needs no macro edit**: The daemon automatically finishes and encodes captured frames when Moonraker `print_stats` transitions to `cancelled` or `error`.
5. **Save & Restart Klipper** in Fluidd or Mainsail.

---

## 3. Slicer Configuration

Add a single line (`PIXEL_TIMELAPSE_SNAP`) to your slicer's layer-change G-code hook so Klipper captures one frame per layer (or every N layers via `LAYER_SKIP`):

### OrcaSlicer / Bambu Studio
- Open **Printer Settings → Machine G-code → Before layer change G-code** (enable **Advanced** toggle if hidden).
- Add:
  ```gcode
  PIXEL_TIMELAPSE_SNAP
  ```

### PrusaSlicer / SuperSlicer
- Open **Printer Settings → Custom G-code → Before layer change G-code**.
- Add:
  ```gcode
  PIXEL_TIMELAPSE_SNAP
  ```

### UltiMaker Cura
- Open **Extensions → Post Processing → Modify G-Code → Add a script → Insert at layer change**.
- Set **When** to `Before`, and **G-code to insert** to:
  ```gcode
  PIXEL_TIMELAPSE_SNAP
  ```

### Important Slicer Notes
- **Safe when not recording**: `PIXEL_TIMELAPSE_CONFIG` defaults to `ENABLED=0`. The desktop Studio (or `Start-Timelapse.bat`) sets `ENABLED=1` when connected and resets `ENABLED=0` on stop/close, so normal prints ignore `PIXEL_TIMELAPSE_SNAP` with zero parking overhead.
- **Disable other timelapse plugins**: If your profile previously had `TIMELAPSE_TAKE_FRAME` (from `moonraker-timelapse`), remove it so the toolhead doesn't park twice per layer.
- **Extrusion mode compatible**: `PIXEL_TIMELAPSE_SNAP` uses `SAVE_GCODE_STATE` / `RESTORE_GCODE_STATE` and relative `M83` for its park retraction, so it works safely whether your slicer uses absolute (`M82`) or relative (`M83`) extrusion.
- **Time Interval mode**: If you choose **Time Interval** mode in the Studio **Capture** tab (`MODE=interval`), frames are captured on a timer without needing `PIXEL_TIMELAPSE_SNAP`.
- **Stringy filaments (PETG / TPU)**: Use the **No Park (PETG / TPU)** profile (`PARK=0`) to snap in place without pausing to travel to the corner.

---

## 4. Android Phone Setup

1. On the phone, open **Settings → About phone** and tap **Build number** 7 times to enable **Developer options**.
2. In **Developer options**, enable **USB debugging** (and **Disable adb authorization timeout** if available).
3. Plug the phone into your Windows PC via USB and accept the **Allow USB debugging** prompt (*Always allow from this computer*).
4. Verify with:
   ```powershell
   adb devices
   ```
   You should see `<serial>    device`.

### Choosing a Camera App

| Backend | Best For | Key Setup Notes |
| :--- | :--- | :--- |
| **GCam Mod** (`gcam_mod`, default) | Pixel phones needing HDR+ **plus** locked ISO / Shutter / Focus / WB | Install a BSG MGC or BigKaka AGC build (via the **Install GCam APK** button in the Studio **Camera** tab or `scripts\windows\install-gcam-apk.ps1`). Enable **Pro Controls**, use the **native 1.0× lens** (avoid digital zoom for lowest noise), lock **MF / ISO / Shutter / WB**, set **Volume Key → Shutter**, and disable **Top Shot / Macro Focus / Auto Night Sight / Ultra HDR**. |
| **Pixel Camera** (`pixel_camera`) | Quick stock setup | Set Volume Key → Shutter, disable Top Shot / Motion / Auto Night Sight, and long-press the build plate in the viewfinder to lock AE/AF. |
| **Open Camera** (`open_camera`) | Any Android phone, full manual Camera2 control | Enable **Camera2 API**, lock Focus (`MF`), ISO, Shutter, and White Balance, and set **Volume keys → Take photo**. You can back up/restore XML presets in `presets\opencamera\` from the Studio UI. |

---

## 5. Launching & Configuring the Studio

1. Double-click **`3D-Printer-Timelapse-Studio.bat`**.
   - First launch automatically copies `daemon/config.example.yaml` → `daemon/config.yaml` and installs Python packages into `daemon/.venv/`.
2. Open the **Device** tab:
   - Enter your printer's Moonraker IP/hostname (e.g. `printer.local` or `192.168.1.50`) and port (`7125`), then click **Save & Test**.
   - Optionally switch from USB to **Wi-Fi ADB** once USB debugging is authorized.
3. Open the **Camera** tab:
   - Click **Frame & Lock Camera** (`scrcpy` opens with the phone's OLED screen turned off so you can frame and lock camera settings from your PC).
   - Click **Run 2-Frame Drift Test** to confirm brightness and color balance stay consistent between snaps.
4. Open the **Capture** tab:
   - Pick or customize a capture profile (e.g., `GCam HDR+ Pro (Layer Park)`, `No Park (PETG / TPU)`, or `Fast Draft (Interval 15s)`), verify **Park X / Park Y** are safely inside your printer's bed limits, and click **Save & Apply**.

---

## 6. First Test Print Checklist

Before running a multi-hour print, validate the whole chain on a quick ~10-minute calibration cube:

1. Home the printer and confirm in Fluidd/Mainsail console that sending `PIXEL_TIMELAPSE_CONFIG` returns a `PIXEL_CAM` status line without errors.
2. Click **Start Recording** in the Studio header and confirm the **KLIPPER TRIGGER** status card turns active (`Enabled`).
3. Slice a small test cube with `PIXEL_TIMELAPSE_SNAP` in your slicer's layer-change G-code and start the print.
4. Watch the first 2–3 layer transitions to confirm the park corner clears any bed clips/endstops/purge lines, the phone shutter fires cleanly, and **FRAMES** increments in the Studio Live Monitor.
5. Let the print finish and verify your stills + assembled `master_4K.mp4` appear under `%USERPROFILE%\Videos\Voron` (or your configured `output.base_dir`).

---

## 7. Updating

- **If you installed via `git clone`** (recommended): double-click **`Update-Studio.bat`** (or run `git pull --ff-only`). Your gitignored `daemon/config.yaml` and `presets/profiles.json` are preserved, and `3D-Printer-Timelapse-Studio.bat` installs any new Python requirements on next launch.
- **Release notifications**: When a newer tagged release is published on GitHub, a subtle **`Update vX.Y.Z ↗`** badge appears in the Studio header linking directly to the release notes.

---

## Troubleshooting

- **Phone shows `unauthorized` in ADB**: Unlock the phone screen, unplug/replug USB, and accept the RSA debugging dialog.
- **No frames captured / wrong folder**: Check `adb.camera_dir` in `daemon/config.yaml` (`/sdcard/DCIM/Camera` for Pixel/GCam vs `/sdcard/DCIM/OpenCamera` for Open Camera).
- **`Unknown command: PIXEL_TIMELAPSE_SNAP` in Klipper**: Verify `[include pixel_timelapse.cfg]` is in `printer.cfg` and Klipper has been restarted.
- **Camera closes after ~2 minutes idle**: Ensure `adb.keepalive_enabled: true` and `adb.keepalive_keyevent: 59` are enabled in `daemon/config.yaml`.
- **FFmpeg missing**: Run `setup-pixel-adb.ps1 -InstallDeps` or set `output.encode_video: false` if you only want raw JPEGs.
