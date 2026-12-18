# AGENTS.md — Developer & AI Agent Adaptation Guide

> **Maintained by**: FixingWhatWorks  
> **Reference Baseline**: **Voron 2.4 (250mm CoreXY)** running Klipper/Moonraker + **Google Pixel 7 Pro** on Windows 10/11.

This repository is intentionally structured as a clean, working starter kit so future developers and AI coding agents can adapt it to **other Klipper printers** (different bed sizes, kinematics, park spots, retract settings), **other Android phones/cameras**, or **different video outputs** without starting from a blank page.

---

## 1. Architecture & End-to-End Data Flow

```text
Slicer ("Before layer change": PIXEL_TIMELAPSE_SNAP)
  │
  ▼
Klipper (`klipper/pixel_timelapse.cfg`)
  ├─ PIXEL_PRINT_START    ──▶ RESPOND PREFIX="PIXEL_CAM" MSG="START ..."
  ├─ PIXEL_TIMELAPSE_SNAP ──▶ optional retract/Z-hop/park ─▶ settle ─▶ RESPOND PREFIX="PIXEL_CAM" MSG="SNAP layer=N" ─▶ dwell ─▶ unpark
  └─ PIXEL_PRINT_END      ──▶ settle ─▶ RESPOND PREFIX="PIXEL_CAM" MSG="SNAP final=1" ─▶ dwell ─▶ RESPOND PREFIX="PIXEL_CAM" MSG="END"
  │
  ▼  Moonraker WebSocket (`notify_gcode_response` + `notify_status_update`)
Async Daemon (`daemon/pixel_timelapse.py` — `TimelapseDaemon`)
  ├─ Optional motorized slider webhook (`run_pre_capture_hook`)
  ├─ `AdbController.trigger_shutter()` via USB or Wi-Fi ADB (`keyevent` or `tap`)
  ├─ Background keep-alive loop (`_camera_keepalive_loop`) to prevent idle camera close
  └─ On `END` or `print_stats` finish/cancel:
       ├─ Flush Android MediaStore `.pending-*` files (`wait_for_pending_flush`)
       ├─ Pull new stills (`pull_files`) + verify local files (`verify_pulled_files`)
       ├─ Optionally delete stills from phone (`delete_after_pull`)
       └─ Assemble 4K MP4 via FFmpeg (`build_ffmpeg_command`)
  │
  ▼  In-process event callback + Tk `ui_queue`
Desktop Studio GUI (`app/timelapse_app.py` — `TimelapseStudioApp`)
  ├─ Live preview stage + EXIF readout + 2-frame exposure/WB flicker drift check
  ├─ Profile switcher, Klipper `PIXEL_TIMELAPSE_CONFIG` push, Moonraker connectivity test
  ├─ Camera backend switcher (`gcam_mod`, `pixel_camera`, `open_camera`), GCam APK installer, Open Camera XML preset pull/push
  └─ USB ↔ Wi-Fi ADB switching, wireless pairing, scrcpy framing, headless OLED-off control (`OledOffController`)
```

---

## 2. File-by-File Map

| File | Responsibility |
| :--- | :--- |
| `3D-Printer-Timelapse-Studio.bat` | Main Windows desktop launcher: creates `daemon/config.yaml` from `config.example.yaml`, bootstraps `daemon/.venv`, installs `requirements.txt`, starts `app/timelapse_app.py` via `pythonw.exe`. |
| `Update-Studio.bat` | Fast-forward `git pull` updater for `git clone` installs (preserves gitignored `daemon/config.yaml` and `presets/profiles.json`). |
| `Start-Timelapse.bat` / `Stop-Timelapse.bat` | Optional headless daemon launchers using PID & stop files in `%TEMP%`. |
| `app/timelapse_app.py` | `CustomTkinter` desktop UI (`TimelapseStudioApp`), status cards, live preview, EXIF/drift diagnostics, profile/capture controls, ADB/Moonraker device tab, log console. |
| `app/app_helpers.py` | Pure helper functions & unit-tested logic: `DEFAULT_PROFILES`, `extract_exif_summary()`, `format_exif_strip()`, `compare_exif_drift()`, `build_klipper_config_gcode()`, `validate_capture_settings()`, `load_profiles()` / `save_profiles()`. |
| `app/ui_theme.py` | Dark obsidian/slate color tokens, fonts, and Pillow-rendered `.ico` / viewfinder icons. |
| `daemon/pixel_timelapse.py` | Core async daemon (`TimelapseDaemon`), `AdbController`, `OledOffController`, `CAMERA_BACKENDS`, `GCAM_PACKAGE_PATTERNS`, `DEFAULT_CONFIG`, FFmpeg command builder, and CLI entrypoint. |
| `daemon/config.example.yaml` | Clean template copied to `daemon/config.yaml` (gitignored) on first launch. |
| `daemon/requirements.txt` | Python dependencies (`websockets`, `PyYAML`, `aiohttp`, `customtkinter`, `Pillow`, `pytest`). |
| `klipper/pixel_timelapse.cfg` | Klipper macros (`[respond]`, `PIXEL_TIMELAPSE_CONFIG`, `PIXEL_PRINT_START`, `PIXEL_TIMELAPSE_SNAP`, `PIXEL_PRINT_END`). |
| `klipper/slicer_snippet.gcode` | Slicer hook and `macros.cfg` integration reference. |
| `presets/opencamera/voron_white_led.xml` | Example Open Camera XML settings backup (`4080x3072`, Camera2 API, volume shutter). |
| `scripts/windows/setup-pixel-adb.ps1` | Installs `adb`, `scrcpy`, and `ffmpeg` via `winget`, enables `stay_on_while_plugged_in = 7`, optional Wi-Fi ADB (`tcpip 5555`). |
| `scripts/windows/frame-camera.ps1` | Launches `scrcpy --turn-screen-off --stay-awake` without relaunching an already-focused camera (preserves manual Pro Controls). |
| `scripts/windows/install-gcam-apk.ps1` | Installs or auto-detects modded GCam APKs via ADB and writes package/activity into `daemon/config.yaml`. |
| `deploy/pixel-timelapse.service` | Optional systemd unit for running `pixel_timelapse.py` 24/7 on a Linux/Raspberry Pi host. |
| `tests/test_app_helpers.py` & `tests/test_daemon.py` | Unit test suite (47 tests) covering EXIF/drift math, validation, FFmpeg commands, Moonraker parsing, ADB USB/Wi-Fi switching, and session lifecycle. |

---

## 3. Adaptation Checklists (How to Customize This Repo)

### A. Adapting to Another Klipper Printer / Bed Size
Examples: Voron 2.4 300mm / 350mm, Voron Trident, Voron 0.2, RatRig V-Core, Creality K1, generic CoreXY/Cartesian Klipper.

1. **Klipper macros (`klipper/pixel_timelapse.cfg`)**:
   - Update `variable_park_x` and `variable_park_y` to a safe corner inside your `stepper_x` / `stepper_y` `position_max` (for example `290.0` on a 300mm bed, `340.0` on a 350mm bed, `115.0` on a V0.2 120mm bed, or `10.0, 200.0` depending on camera placement).
   - Tune `variable_retract` and `variable_retract_speed`: keep mid-print retractions short (`0.6–1.0 mm`) on direct-drive all-metal hotends to prevent heatbreak clogs; Bowden extruders may need `3.0–5.0 mm`.
   - Adjust `variable_travel_speed`, `variable_settle_ms` (pre-`SNAP` vibration settle), and `variable_dwell_ms` (post-`SNAP` shutter dwell) for your printer's acceleration and camera pipeline.
2. **UI capture profiles & validation (`app/app_helpers.py`)**:
   - Update `DEFAULT_PROFILES` (`park_x`, `park_y`, `retract`, `z_hop`, `dwell_ms`).
   - Check `validate_capture_settings()` — currently `park_x` and `park_y` allow `0.0..500.0` mm; adjust if adapting to a >500mm printer or clamp to the target bed size.
3. **UI defaults (`app/timelapse_app.py`)**:
   - Update fallback values for `var_park_x`, `var_park_y` (`240.0`), and `base_dir` (`%USERPROFILE%/Videos/Voron` → your printer folder name).
   - Update `daemon/config.example.yaml` (`output.base_dir`).

### B. Adapting to Another Android Phone or Camera App
Examples: Google Pixel 6/8/9, Samsung Galaxy, Xiaomi, Sony Xperia, OnePlus, or a custom OEM camera app.

1. **Camera backend registry (`daemon/pixel_timelapse.py` → `CAMERA_BACKENDS`)**:
   - Add a new backend dict or modify an existing entry with:
     - `package` & `activity` (discover via `adb shell dumpsys window` while the camera is open)
     - `default_camera_dir` (e.g., `/sdcard/DCIM/Camera` or `/sdcard/DCIM/OpenCamera`)
     - `default_shutter_keyevent` (`24` = Volume Up, `25` = Volume Down, `27` = Camera hardware key)
     - `has_idle_timeout`: `True` if the stock/mod camera auto-closes after ~2 minutes of inactivity
     - `supports_xml_presets`: `True` only for Open Camera
   - If supporting additional GCam mod package names, extend `GCAM_PACKAGE_PATTERNS` in `daemon/pixel_timelapse.py` (and the matching regexes in `scripts/windows/install-gcam-apk.ps1`).
2. **Shutter trigger fallback (`tap` vs `keyevent`)**:
   - Some OEM cameras hijack Volume Up to zoom instead of taking a photo. Set `adb.shutter_mode: "tap"` and `adb.shutter_tap_xy: "X,Y"` in `config.yaml` (or expose it in the GUI).
3. **GUI camera selector (`app/timelapse_app.py` → `CAMERA_CHOICE_MAP`)**:
   - Add the new backend label/key to `CAMERA_CHOICE_MAP`, update `_sync_camera_mode_ui()`, and update `scripts/windows/frame-camera.ps1` package mapping.
4. **EXIF lock heuristics (`app/app_helpers.py` → `extract_exif_summary`)**:
   - Currently `is_pixel_hdr` suppresses false "Exposure/WB is Auto" warnings when Google/Pixel/HDR+ HAL omits manual lock flags in EXIF. Check how your phone writes `ExposureMode` / `WhiteBalance` EXIF tags and update that flag or rely on `compare_exif_drift()`.

### C. Adapting Video Output & Hardware Hooks
- **Vertical 9:16 / custom resolution / HEVC**: Edit `build_ffmpeg_command()` in `daemon/pixel_timelapse.py`. Currently `preserve_sensor_aspect: false` center-crops to `3840x2160` (or `2160x3840` if portrait EXIF orientation `5..8`).
- **Motorized camera slider / external lighting trigger**: Use `slider.enabled: true` + `slider.webhook_url` in `config.yaml`; `run_pre_capture_hook()` sends a JSON `POST` before every shutter trigger (`fail_open: true` prevents print/capture stalls if the slider is offline).

---

## 4. Hard-Won Constraints & Gotchas

1. **Never run network calls inside Klipper layer loops**: This repo uses Klipper `[respond]` (`PIXEL_CAM` lines over Moonraker WebSocket) instead of `gcode_shell_command` so ADB/network hiccups can never hang Klipper or block layer transitions beyond the fixed `dwell_ms`. Keep Klipper macros lightweight and non-blocking.
2. **`[respond]` must be enabled in Klipper**: `klipper/pixel_timelapse.cfg` declares `[respond]`. Without it, `RESPOND PREFIX="PIXEL_CAM"` fails or emits nothing.
3. **Android MediaStore `.pending-*` staging files**: Modern Android (`Android 11+`) writes temporary `.pending-*` files while HDR+ processing finishes. `AdbController.wait_for_pending_flush()` and `post_end_grace_sec` wait for those to finalize before pulling—do not remove this logic or final frames will be missed or corrupted.
4. **Pixel / GCam idle auto-close**: Stock Pixel Camera and GCam mods close after ~2 minutes of inactivity even when `stay_on_while_plugged_in` is set. `_camera_keepalive_loop` (and GUI pre-print keep-alive) sends `KEYCODE_SHIFT_LEFT` (`59`) every 45s while the camera is focused, which keeps the viewfinder alive without taking a picture or turning on an OLED-off screen.
5. **Re-launching GCam resets Pro Controls**: `frame-camera.ps1` and `AdbController.launch_camera()` check `is_camera_focused()` first so they do **not** relaunch an already-open camera and wipe locked manual ISO/shutter/focus/WB. Preserve that check.
6. **Pixel/GCam EXIF lock tags**: Google's HDR+ pipeline often writes `ExposureMode=0` and `WhiteBalance=0` even when Pro Controls are manually locked. Always verify locks empirically using the GUI's **2-frame Drift Test** (`compare_exif_drift()`).
7. **Safety with live printers**: Never send live Klipper motion (`G28`, `G1`, `QUAD_GANTRY_LEVEL`), heater (`M104`, `M140`), print-state (`CANCEL_PRINT`, `PAUSE`), or restart commands automatically without explicit user action/confirmation.

---

## 5. Verification Commands

Run all unit tests (no printer or phone required):
```powershell
pytest -v
```

Smoke-test the desktop GUI without modifying `daemon/config.example.yaml`:
```powershell
Copy-Item daemon\config.example.yaml "$env:TEMP\timelapse-smoke.yaml" -Force
python app\timelapse_app.py --config "$env:TEMP\timelapse-smoke.yaml" --auto-close-ms 2000
Remove-Item "$env:TEMP\timelapse-smoke.yaml" -Force
```

Before committing or pushing any fork:
- Never commit `daemon/config.yaml`, `presets/profiles.json`, `.env`, tokens, or captured media.
