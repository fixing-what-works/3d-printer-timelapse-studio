# 3D Printer Timelapse Studio

**4K Smartphone Timelapse Studio for Klipper 3D Printers** — created by **FixingWhatWorks**.

Built and battle-tested on a **Voron 2.4 (250mm) + Google Pixel 7 Pro**, and shared openly as an **agent-ready starter kit**: if you want high-resolution smartphone timelapses on your own Klipper printer and Android phone without starting from a blank page, clone this repo and let your AI coding assistant adapt the working backbone to your hardware.

![3D Printer Timelapse Studio UI](./docs/images/studio-screenshot.png)

---

## Why Use an Android Phone + This Backbone?

- **Real 4K / 12.5MP Stills** via **GCam Mod (HDR+ + Pro Controls)**, **Stock Pixel Camera**, or **Open Camera (Camera2)** — far sharper and cleaner in low/LED enclosure light than typical USB webcams.
- **Safe Layer-Park Triggering**: On each layer change, Klipper parks the toolhead out of frame, emits a lightweight `[respond]` event over **Moonraker WebSocket** (`PIXEL_CAM`), waits a short fixed dwell (`dwell_ms`), and resumes — no blocking `gcode_shell_command` network calls, so a PC or Wi-Fi hiccup can never hang Klipper. (Also supports **No Park** and **Time Interval** modes.)
- **Desktop Control & Diagnostics GUI** (`CustomTkinter` dark studio):
  - Live frame preview with **EXIF telemetry** (resolution, ISO, shutter, aperture, focus distance)
  - **2-frame Flicker & Drift Test** to verify manual exposure / white-balance / focus locks before starting a 10-hour print
  - **USB & Wi-Fi ADB** management (including Android 11+ wireless pairing)
  - **OLED-Off Framing** via `scrcpy --turn-screen-off --stay-awake` (prevents OLED burn-in and reduces heat)
  - **Open Camera XML Preset** pull/push + **GCam APK** ADB installer/detector
  - **4K H.264 MP4 Assembly** via `ffmpeg` (BT.709 TV-range color normalization, 16:9 4K center-crop or 4:3 native, EXIF auto-rotation, optional deflicker pass)
  - **Motorized Slider Webhook** hook (`slider.webhook_url`) before each shutter trigger

---

## Architecture

```mermaid
flowchart LR
    Slicer["Slicer<br/>(Before layer change:<br/>PIXEL_TIMELAPSE_SNAP)"] --> Klipper["Klipper<br/>(pixel_timelapse.cfg<br/>park + RESPOND PIXEL_CAM)"]
    Klipper -->|"Moonraker WebSocket"| Daemon["Python Daemon<br/>(daemon/pixel_timelapse.py)"]
    GUI["Windows Studio GUI<br/>(app/timelapse_app.py)"] <--> Daemon
    Daemon -->|"ADB shutter + pull<br/>(USB or Wi-Fi)"| Phone["Android Phone<br/>(GCam / Pixel / Open Camera)"]
    Daemon -->|"HTTP POST (optional)"| Slider["Motorized Slider<br/>Webhook"]
    Daemon -->|"FFmpeg 4K MP4"| Output["%USERPROFILE%\\Videos\\Voron"]
```

---

## Adapt It With Your AI Agent

This repo includes a detailed [`AGENTS.md`](./AGENTS.md) mapping every file, constant, Klipper macro, camera backend, and hardware gotcha. Point **Antigravity, Claude Code, Cursor, Codex, or Copilot** at this folder with a prompt like one of these:

### Example 1 — Different Voron Size + Samsung / Other Android Phone
> Read `AGENTS.md`. Adapt this timelapse studio for my **Voron 2.4 350mm** (park at `X=340, Y=340`, Moonraker host `voron350.local`) and a **Samsung Galaxy S23** using **Open Camera**. Update the Klipper macro defaults, UI presets, and `config.example.yaml`, then run `pytest -v`.

### Example 2 — Generic Klipper Printer + Tap-to-Shoot Camera
> Read `AGENTS.md`. Configure this repo for a **220×220 Klipper bed-slinger** (park at `X=10, Y=210`, `0.6mm` retract) and an older **Android phone** where the stock camera doesn't support volume-key shutter (switch `shutter_mode` to `"tap"`). Keep all unit tests passing.

### Example 3 — Vertical 9:16 Reels / Shorts Output
> Read `AGENTS.md` and `build_ffmpeg_command()` in `daemon/pixel_timelapse.py`. Add an option in `app/timelapse_app.py` and `config.example.yaml` to export **2160×3840 (9:16 vertical)** 60 FPS timelapses alongside the standard 16:9 4K output, and add unit test coverage in `tests/test_daemon.py`.

---

## Quick Start (Windows + Klipper + Pixel)

Full instructions are in [`docs/SETUP.md`](./docs/SETUP.md). In short:

0. **Clone the Repository** (recommended so `Update-Studio.bat` can pull future updates without touching your `daemon/config.yaml`):
   ```powershell
   git clone https://github.com/fixing-what-works/3d-printer-timelapse-studio.git
   cd 3d-printer-timelapse-studio
   ```
1. **Install Windows Prerequisites** (Python 3.10+, `adb`, `scrcpy`, `ffmpeg`):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\windows\setup-pixel-adb.ps1 -InstallDeps
   ```
2. **Add Klipper Macros** (`klipper/pixel_timelapse.cfg`):
   - Upload `klipper/pixel_timelapse.cfg` to your Klipper config directory, tune `park_x` / `park_y` if needed, and add `[include pixel_timelapse.cfg]` to `printer.cfg`.
   - Call `PIXEL_PRINT_START` at the end of `PRINT_START` and `PIXEL_PRINT_END` inside `PRINT_END` (or in your slicer Start/End G-code; see [`docs/SETUP.md`](./docs/SETUP.md)).
3. **Add Slicer Hook** (`klipper/slicer_snippet.gcode`):
   - In **OrcaSlicer / PrusaSlicer / SuperSlicer** (*Before layer change G-code*) or **Cura** (*Insert at layer change*), add:
     ```gcode
     PIXEL_TIMELAPSE_SNAP
     ```
4. **Launch the Studio**:
   - Double-click **`3D-Printer-Timelapse-Studio.bat`** (creates `daemon/config.yaml` and a local `.venv` automatically on first run).
   - Enter your Moonraker host/IP in the **Device** tab, connect your phone via USB (or Wi-Fi ADB), frame & lock exposure/focus, and click **Start Recording**.

*(Prefer headless CLI mode? Use `Start-Timelapse.bat` / `Stop-Timelapse.bat`, or `deploy/pixel-timelapse.service` on Linux/Raspberry Pi.)*

---

## Repository Layout

```text
├── AGENTS.md                        # AI-agent architecture & adaptation playbook
├── README.md
├── docs/SETUP.md                    # Step-by-step setup & troubleshooting guide
├── 3D-Printer-Timelapse-Studio.bat  # Desktop GUI launcher (auto-bootstraps venv)
├── Update-Studio.bat                # Pulls latest Git updates while keeping local config
├── Start-Timelapse.bat              # Headless daemon launcher
├── Stop-Timelapse.bat               # Clean headless stop
├── app/                             # CustomTkinter desktop UI, helpers & theme
├── daemon/                          # Async Moonraker + ADB + FFmpeg daemon
├── klipper/                         # Klipper macros & slicer G-code snippet
├── presets/opencamera/              # Example Open Camera XML preset
├── scripts/windows/                 # ADB/deps setup, scrcpy framing & GCam APK helper
├── deploy/                          # Optional Linux systemd service
└── tests/                           # Pytest unit test suite (47 tests)
```

---

## Running Tests

```powershell
# Using the bootstrapped daemon venv:
.\daemon\.venv\Scripts\python.exe -m pytest -v
```

---

## License

MIT License — © 2026 **FixingWhatWorks**. See [`LICENSE`](./LICENSE).
