"""Unit tests for 3D Printer Timelapse Studio helpers, theme assets, and daemon event hooks."""

from __future__ import annotations

import asyncio
import copy
import sys
from pathlib import Path
from unittest.mock import AsyncMock

from PIL import Image

APP_DIR = Path(__file__).resolve().parents[1] / "app"
DAEMON_DIR = Path(__file__).resolve().parents[1] / "daemon"
for _p in (str(APP_DIR), str(DAEMON_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app_helpers as ah  # noqa: E402
import pixel_timelapse as pt  # noqa: E402


def _write_jpeg_with_exif(
    path: Path,
    *,
    size: tuple[int, int] = (4080, 3072),
    color: tuple[int, int, int] = (32, 64, 96),
    orientation: int = 1,
    make: str = "",
    model: str = "",
    software: str = "",
    iso: int = 100,
    exposure: tuple[int, int] = (1, 60),
    f_number: tuple[int, int] = (185, 100),
    exposure_mode: int | None = 1,
    exposure_program: int | None = None,
    white_balance: int = 1,
    subject_distance: tuple[int, int] | None = None,
) -> None:
    img = Image.new("RGB", size, color=color)
    exif = Image.Exif()
    exif[0x0112] = orientation
    if make:
        exif[ah.TAG_MAKE] = make
    if model:
        exif[ah.TAG_MODEL] = model
    if software:
        exif[ah.TAG_SOFTWARE] = software
    exif_ifd = exif.get_ifd(ah.EXIF_IFD_TAG)
    exif_ifd[ah.TAG_ISO] = iso
    exif_ifd[ah.TAG_EXPOSURE_TIME] = exposure
    exif_ifd[ah.TAG_F_NUMBER] = f_number
    if exposure_mode is not None:
        exif_ifd[ah.TAG_EXPOSURE_MODE] = exposure_mode
    if exposure_program is not None:
        exif_ifd[ah.TAG_EXPOSURE_PROGRAM] = exposure_program
    if subject_distance is not None:
        exif_ifd[ah.TAG_SUBJECT_DISTANCE] = subject_distance
    exif_ifd[ah.TAG_WHITE_BALANCE] = white_balance
    img.save(path, format="JPEG", exif=exif)


def test_parse_dumpsys_battery() -> None:
    normal = """
    Current Battery Service state:
      AC powered: false
      USB powered: true
      level: 80
      temperature: 313
    """
    res = ah.parse_dumpsys_battery(normal)
    assert res == {"level": 80, "temperature_c": 31.3, "powered": True, "temp_warning": False}

    hot_bypass = """
      AC powered: false
      USB powered: false
      Wireless powered: false
      level: 80
      temperature: 425
    """
    res_hot = ah.parse_dumpsys_battery(hot_bypass)
    assert res_hot == {"level": 80, "temperature_c": 42.5, "powered": False, "temp_warning": True}


def test_parse_focused_window() -> None:
    oc = "  mCurrentFocus=Window{a9e4e62 u0 net.sourceforge.opencamera/net.sourceforge.opencamera.MainActivity}\n"
    assert ah.parse_focused_window(oc) == (
        True,
        "net.sourceforge.opencamera/net.sourceforge.opencamera.MainActivity",
    )

    launcher = "  mCurrentFocus=Window{331c788 u0 com.google.android.apps.nexuslauncher/.NexusLauncherActivity}\n"
    assert ah.parse_focused_window(launcher) == (
        False,
        "com.google.android.apps.nexuslauncher/.NexusLauncherActivity",
    )

    perm = "  mFocusedApp=ActivityRecord{123 u0 com.google.android.permissioncontroller/.GrantPermissionsActivity t15}\n"
    assert ah.parse_focused_window(perm) == (
        False,
        "com.google.android.permissioncontroller/.GrantPermissionsActivity",
    )

    pixel_cam = "  mCurrentFocus=Window{9911 u0 com.google.android.GoogleCamera/com.android.camera.CameraActivity}\n"
    assert ah.parse_focused_window(pixel_cam, "com.google.android.GoogleCamera") == (
        True,
        "com.google.android.GoogleCamera/com.android.camera.CameraActivity",
    )
    assert ah.parse_focused_window(pixel_cam, "com.google.android.GoogleCameraEng") == (
        False,
        "com.google.android.GoogleCamera/com.android.camera.CameraActivity",
    )
    gcam_eng = "  mCurrentFocus=Window{7722 u0 com.google.android.GoogleCameraEng/com.android.camera.CameraActivity}\n"
    assert ah.parse_focused_window(gcam_eng, "com.google.android.GoogleCameraEng") == (
        True,
        "com.google.android.GoogleCameraEng/com.android.camera.CameraActivity",
    )


def test_extract_exif_summary_and_drift(tmp_path: Path) -> None:
    locked_1 = tmp_path / "locked_1.jpg"
    locked_2 = tmp_path / "locked_2.jpg"
    auto_frame = tmp_path / "auto.jpg"

    _write_jpeg_with_exif(locked_1, size=(320, 240), iso=100, exposure=(1, 60), exposure_mode=1, white_balance=1)
    _write_jpeg_with_exif(locked_2, size=(320, 240), iso=100, exposure=(1, 60), exposure_mode=1, white_balance=1)
    _write_jpeg_with_exif(auto_frame, size=(320, 240), iso=400, exposure=(1, 30), exposure_mode=0, white_balance=0)

    s1 = ah.extract_exif_summary(locked_1)
    assert s1["width"] == 320 and s1["height"] == 240
    assert s1["iso"] == 100
    assert s1["exposure_str"] == "1/60s"
    assert s1["exposure_mode"] == "Manual"
    assert s1["white_balance"] == "Manual"
    assert s1["warnings"] == []

    s2 = ah.extract_exif_summary(locked_2)
    assert ah.compare_exif_drift(s1, s2) == []

    s_auto = ah.extract_exif_summary(auto_frame)
    assert len(s_auto["warnings"]) == 2
    drift = ah.compare_exif_drift(s1, s_auto)
    assert any("ISO drifted" in d for d in drift)
    assert any("Shutter drifted" in d for d in drift)
    assert any("White Balance" in d for d in drift)

    # Identical Auto-WB frames should not duplicate static Auto warnings inside compare_exif_drift
    auto_2 = tmp_path / "auto_2.jpg"
    _write_jpeg_with_exif(auto_2, size=(320, 240), iso=400, exposure=(1, 30), exposure_mode=0, white_balance=0)
    assert ah.compare_exif_drift(s_auto, ah.extract_exif_summary(auto_2)) == []


def test_extract_exif_summary_portrait_orientation(tmp_path: Path) -> None:
    portrait_img = tmp_path / "portrait.jpg"
    _write_jpeg_with_exif(portrait_img, size=(400, 300), orientation=6)
    summary = ah.extract_exif_summary(portrait_img)
    assert summary["width"] == 300
    assert summary["height"] == 400
    assert summary["orientation"] == 6
    assert summary["orientation_label"] == "Portrait 90°"
    assert "300×400 (Portrait 90°)" in ah.format_exif_strip(summary)


def test_pixel_hal_exif_and_empirical_color_drift(tmp_path: Path) -> None:
    p1 = tmp_path / "pixel_1.jpg"
    p2 = tmp_path / "pixel_2.jpg"
    p_warm = tmp_path / "pixel_warm.jpg"

    _write_jpeg_with_exif(
        p1,
        size=(400, 300),
        color=(60, 100, 140),
        orientation=6,
        make="Google",
        iso=509,
        exposure=(1, 33),
        exposure_mode=None,
        white_balance=0,
    )
    _write_jpeg_with_exif(
        p2,
        size=(400, 300),
        color=(60, 100, 140),
        orientation=6,
        make="Google",
        iso=509,
        exposure=(1, 33),
        exposure_mode=None,
        white_balance=0,
    )
    _write_jpeg_with_exif(
        p_warm,
        size=(400, 300),
        color=(160, 80, 40),
        orientation=6,
        make="Google",
        iso=509,
        exposure=(1, 33),
        exposure_mode=None,
        white_balance=0,
    )

    s1 = ah.extract_exif_summary(p1)
    s2 = ah.extract_exif_summary(p2)
    s_warm = ah.extract_exif_summary(p_warm)

    assert s1["exif_lock_unverified"] is True
    assert s1["warnings"] == []
    strip = ah.format_exif_strip(s1)
    assert "WB: Auto" not in strip
    assert "AE: Unknown" not in strip
    assert "300×400 (Portrait 90°)" in strip

    assert ah.compare_exif_drift(s1, s2) == []
    drift_warm = ah.compare_exif_drift(s1, s_warm)
    assert any("Color balance shifted" in d for d in drift_warm)

    p_bright = tmp_path / "pixel_bright.jpg"
    _write_jpeg_with_exif(
        p_bright,
        size=(400, 300),
        color=(120, 200, 240),
        orientation=6,
        make="Google",
        iso=509,
        exposure=(1, 33),
        exposure_mode=None,
        white_balance=0,
    )
    drift_bright = ah.compare_exif_drift(s1, ah.extract_exif_summary(p_bright))
    assert any("Brightness shifted" in d for d in drift_bright)


def test_build_klipper_config_gcode() -> None:
    gcode = ah.build_klipper_config_gcode(
        {
            "mode": "layer",
            "park": 1,
            "park_x": 240,
            "park_y": 240,
            "retract": 0.8,
            "z_hop": 0.4,
            "dwell_ms": 800,
            "interval_sec": 15,
            "layer_skip": 2,
        }
    )
    assert gcode == (
        "PIXEL_TIMELAPSE_CONFIG MODE=layer PARK=1 "
        "PARK_X=240.0 PARK_Y=240.0 RETRACT=0.80 Z_HOP=0.40 "
        "DWELL_MS=800 INTERVAL_SEC=15 LAYER_SKIP=2"
    )


def test_profiles_round_trip(tmp_path: Path) -> None:
    profiles_file = tmp_path / "profiles.json"
    loaded = ah.load_profiles(profiles_file)
    assert "GCam HDR+ Pro (Layer Park)" in loaded
    assert loaded["GCam HDR+ Pro (Layer Park)"]["dwell_ms"] == 1000
    assert "Layer Park (Clean — Default)" in loaded

    loaded["ABS Custom"] = {"mode": "layer", "park": 1, "layer_skip": 3}
    ah.save_profiles(profiles_file, loaded)

    reloaded = ah.load_profiles(profiles_file)
    assert reloaded["ABS Custom"]["layer_skip"] == 3


def test_daemon_on_event_callbacks(tmp_path: Path) -> None:
    cfg = copy.deepcopy(pt.DEFAULT_CONFIG)
    cfg["output"]["base_dir"] = str(tmp_path / "Videos" / "Voron")
    fake_adb = AsyncMock()
    fake_adb.list_camera_files = AsyncMock(return_value=set())
    fake_adb.trigger_shutter = AsyncMock(return_value=True)

    events: list[tuple[str, dict]] = []
    daemon = pt.TimelapseDaemon(
        cfg,
        adb=fake_adb,
        on_event=lambda ev, data: events.append((ev, data)),
    )

    async def _run() -> None:
        await daemon.handle_pixel_cam_line("PIXEL_CAM: START mode=layer")
        await daemon.handle_pixel_cam_line("PIXEL_CAM: SNAP layer=5")

    asyncio.run(_run())
    names = [e[0] for e in events]
    assert names == ["session_started", "snap"]
    assert events[1][1]["snap_count"] == 1
    assert events[1][1]["layer"] == "5"


def test_build_headless_oled_off_cmd() -> None:
    assert ah.build_headless_oled_off_cmd() == [
        "scrcpy",
        "--no-video",
        "--no-audio",
        "--no-window",
        "--turn-screen-off",
        "--stay-awake",
    ]
    assert ah.build_headless_oled_off_cmd("192.168.1.50:5555", scrcpy_exe="C:/tools/scrcpy.exe") == [
        "C:/tools/scrcpy.exe",
        "--serial",
        "192.168.1.50:5555",
        "--no-video",
        "--no-audio",
        "--no-window",
        "--turn-screen-off",
        "--stay-awake",
    ]


def test_is_dcim_count_lagging() -> None:
    # Matching count or inactive session -> never lagging
    assert ah.is_dcim_count_lagging(10, 10, session_active=True, seconds_since_last_snap=0.2) is False
    assert ah.is_dcim_count_lagging(10, 8, session_active=False, seconds_since_last_snap=10.0) is False
    assert ah.is_dcim_count_lagging(10, None, session_active=True, seconds_since_last_snap=10.0) is False

    # 1-frame grace within 3s while Open Camera finishes writing JPEG
    assert ah.is_dcim_count_lagging(10, 9, session_active=True, seconds_since_last_snap=1.2) is False

    # Real lag after 3s or 2+ missing frames
    assert ah.is_dcim_count_lagging(10, 9, session_active=True, seconds_since_last_snap=3.5) is True
    assert ah.is_dcim_count_lagging(10, 8, session_active=True, seconds_since_last_snap=0.5) is True


def test_should_send_preprint_keepalive() -> None:
    base_kwargs = {
        "daemon_running": False,
        "has_idle_timeout": True,
        "keepalive_enabled": True,
        "preprint_keepalive": True,
        "camera_focused": True,
        "keepalive_keyevent": 59,
        "now_monotonic": 100.0,
        "last_sent_monotonic": 50.0,
        "interval_sec": 45.0,
    }
    assert ah.should_send_preprint_keepalive(**base_kwargs) is True
    assert ah.should_send_preprint_keepalive(**{**base_kwargs, "daemon_running": True}) is False
    assert ah.should_send_preprint_keepalive(**{**base_kwargs, "has_idle_timeout": False}) is False
    assert ah.should_send_preprint_keepalive(**{**base_kwargs, "keepalive_enabled": False}) is False
    assert ah.should_send_preprint_keepalive(**{**base_kwargs, "preprint_keepalive": False}) is False
    assert ah.should_send_preprint_keepalive(**{**base_kwargs, "camera_focused": False}) is False
    assert ah.should_send_preprint_keepalive(**{**base_kwargs, "keepalive_keyevent": 0}) is False
    assert ah.should_send_preprint_keepalive(**{**base_kwargs, "now_monotonic": 80.0}) is False


def test_gcam_mod_hdr_plus_swapped_make_model_and_focus_drift(tmp_path: Path) -> None:
    g1 = tmp_path / "gcam_1.jpg"
    g2 = tmp_path / "gcam_2.jpg"
    g_focus_shift = tmp_path / "gcam_shift.jpg"

    common = {
        "size": (400, 300),
        "color": (80, 90, 100),
        "make": "Pixel 7 Pro (cheetah)",
        "model": "Google",
        "software": "HDR+ 1.0.650360397nd",
        "iso": 1209,
        "exposure": (1, 25),
        "exposure_mode": 0,
        "exposure_program": 1,
        "white_balance": 0,
    }
    _write_jpeg_with_exif(g1, subject_distance=(752, 1000), **common)
    _write_jpeg_with_exif(g2, subject_distance=(752, 1000), **common)
    _write_jpeg_with_exif(g_focus_shift, subject_distance=(950, 1000), **common)

    s1 = ah.extract_exif_summary(g1)
    s2 = ah.extract_exif_summary(g2)
    s_shift = ah.extract_exif_summary(g_focus_shift)

    assert s1["exif_lock_unverified"] is True
    assert s1["warnings"] == []
    assert s1["exposure_mode"] == "Manual"
    assert s1["is_hdr_plus"] is True
    assert s1["subject_distance_m"] == 0.752

    strip = ah.format_exif_strip(s1)
    assert "AE: Manual" in strip
    assert "HDR+" in strip
    assert "Focus 0.75m" in strip
    assert "WB: Auto" not in strip
    assert "AE: Auto" not in strip

    assert ah.compare_exif_drift(s1, s2) == []
    drift = ah.compare_exif_drift(s1, s_shift)
    assert any("Focus distance drifted" in d for d in drift)


def test_format_elapsed_ago() -> None:
    assert ah.format_elapsed_ago(-5.0) == "Just now"
    assert ah.format_elapsed_ago(1.5) == "Just now"
    assert ah.format_elapsed_ago(42.0) == "42s ago"
    assert ah.format_elapsed_ago(192.0) == "3m 12s ago"
    assert ah.format_elapsed_ago(3900.0) == "1h 05m ago"


def test_validate_capture_settings_and_dirty_diff() -> None:
    raw = {
        "mode": "layer",
        "park": True,
        "park_x": "240.0",
        "park_y": "240",
        "retract": "0.8",
        "z_hop": "0.4",
        "dwell_ms": "800",
        "layer_skip": "1",
        "interval_sec": "15",
        "preserve_sensor_aspect": False,
        "fps": "30",
        "crf": "15",
        "delete_after_pull": True,
        "auto_off_oled": False,
        "deflicker": False,
        "base_dir": "%USERPROFILE%/Videos/Voron",
        "auto_preview_every": "10",
    }
    parsed, err = ah.validate_capture_settings(raw)
    assert err is None
    assert parsed is not None
    assert parsed["fps"] == 30
    assert parsed["park"] == 1

    # Equivalent int/float representation should not report dirty
    same = {**parsed, "park_x": 240, "park": True}
    assert ah.settings_differ(parsed, same) is False

    changed = {**parsed, "fps": 60}
    assert ah.settings_differ(parsed, changed) is True

    # Invalid ranges and types return descriptive error messages
    bad_fps, err_fps = ah.validate_capture_settings({**raw, "fps": "0"})
    assert bad_fps is None and err_fps and "FPS" in err_fps

    bad_crf, err_crf = ah.validate_capture_settings({**raw, "crf": "99"})
    assert bad_crf is None and err_crf and "CRF" in err_crf

    bad_num, err_num = ah.validate_capture_settings({**raw, "park_x": "abc"})
    assert bad_num is None and err_num and "Park X" in err_num


def test_ui_theme_icon_generation(tmp_path: Path) -> None:
    import json
    import ui_theme as ui

    assert ui.BG_BASE == "#0e0d0c"
    assert ui.ACCENT == "#f0741f"
    assert ui.ACCENT_TEXT == "#141311"
    assert ui.BRAND_URL == "https://fixingwhatworks.com"

    img = ui.create_app_icon_image(64)
    assert img.size == (64, 64)
    assert img.mode == "RGBA"

    tile_128 = ui.create_app_icon_image(128)
    # Canonical Signal Orange dot sits in the top-right quadrant (~x=840/1024, y=180/1024)
    dot_px = tile_128.getpixel((round(128 * 840 / 1024), round(128 * 180 / 1024)))
    assert dot_px[0] > 210 and 90 < dot_px[1] < 145 and dot_px[2] < 60 and dot_px[3] > 240

    mark = ui.create_fww_mark_image(48)
    assert mark.mode == "RGBA"
    assert mark.height == 48
    assert mark.width > mark.height

    theme = ui.build_fww_ctk_theme()
    assert "CTkButton" in theme and "DropdownMenu" in theme
    serialized = json.dumps(theme)
    assert "#f0741f" in serialized and "#0e0d0c" in serialized
    assert "#3A7EBF" not in serialized and "#1F538D" not in serialized

    empty_img = ui.create_empty_camera_icon(56)
    assert empty_img.size == (56, 56)

    ico = ui.save_window_ico(tmp_path / "studio.ico")
    assert ico.is_file() and ico.stat().st_size > 100


def test_version_parsing_and_update_check(monkeypatch) -> None:
    import io
    import json
    import urllib.error
    import urllib.request

    assert ah.parse_semver("1.0.0") == (1, 0, 0)
    assert ah.parse_semver("v1.2.10") == (1, 2, 10)
    assert ah.parse_semver("V2.0.0-beta.1") == (2, 0, 0)
    assert ah.parse_semver("bad") == ()

    assert ah.is_newer_version("v1.0.10", "1.0.2") is True
    assert ah.is_newer_version("v1.0.0", "1.0.0") is False
    assert ah.is_newer_version("v0.9.9", "1.0.0") is False
    assert ah.is_newer_version("invalid", "1.0.0") is False

    class _FakeResp:
        def __init__(self, payload: dict) -> None:
            self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

        def read(self) -> bytes:
            return self._buf.read()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda _req, timeout=4.0: _FakeResp(
            {
                "tag_name": "v1.1.0",
                "html_url": "https://github.com/fixing-what-works/3d-printer-timelapse-studio/releases/tag/v1.1.0",
                "draft": False,
                "prerelease": False,
            }
        ),
    )
    info = ah.check_latest_github_release("1.0.0")
    assert info == {
        "tag": "v1.1.0",
        "version": "1.1.0",
        "url": "https://github.com/fixing-what-works/3d-printer-timelapse-studio/releases/tag/v1.1.0",
    }

    # Same version or prerelease -> None
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda _req, timeout=4.0: _FakeResp({"tag_name": "v1.0.0", "draft": False, "prerelease": False}),
    )
    assert ah.check_latest_github_release("1.0.0") is None

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda _req, timeout=4.0: _FakeResp({"tag_name": "v2.0.0", "draft": False, "prerelease": True}),
    )
    assert ah.check_latest_github_release("1.0.0") is None

    # Network error -> silent None
    def _boom(_req, timeout=4.0):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", _boom)
    assert ah.check_latest_github_release("1.0.0") is None
