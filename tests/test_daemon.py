"""Unit tests for the Voron 2.4 Pixel 7 Pro timelapse daemon."""

from __future__ import annotations

import asyncio
import copy
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

DAEMON_DIR = Path(__file__).resolve().parents[1] / "daemon"
if str(DAEMON_DIR) not in sys.path:
    sys.path.insert(0, str(DAEMON_DIR))

import pixel_timelapse as pt  # noqa: E402


def _make_config(tmp_path: Path, **overrides: object) -> dict:
    cfg = copy.deepcopy(pt.DEFAULT_CONFIG)
    cfg["output"]["base_dir"] = str(tmp_path / "Videos" / "Voron")
    cfg["output"]["encode_video"] = False
    cfg["adb"]["post_end_grace_sec"] = 0.0
    cfg["runtime"]["pid_file"] = str(tmp_path / "run" / "daemon.pid")
    cfg["runtime"]["stop_file"] = str(tmp_path / "run" / "daemon.stop")
    for section, vals in overrides.items():
        if isinstance(vals, dict) and section in cfg:
            cfg[section].update(vals)
    return cfg


def test_parse_pixel_cam_message() -> None:
    assert pt.parse_pixel_cam_message("PIXEL_CAM: START mode=layer interval_sec=15") == (
        "START",
        {"mode": "layer", "interval_sec": "15"},
    )
    assert pt.parse_pixel_cam_message("PIXEL_CAM START mode=layer interval_sec=15") == (
        "START",
        {"mode": "layer", "interval_sec": "15"},
    )
    assert pt.parse_pixel_cam_message("PIXEL_CAM SNAP layer=1") == (
        "SNAP",
        {"layer": "1"},
    )
    assert pt.parse_pixel_cam_message("PIXEL_CAM END") == ("END", {})
    assert pt.parse_pixel_cam_message("PIXEL_CAM CONFIG enabled=1 mode=layer") == (
        "CONFIG",
        {"enabled": "1", "mode": "layer"},
    )
    assert pt.parse_pixel_cam_message("// PIXEL_CAM: SNAP layer=12") == (
        "SNAP",
        {"layer": "12"},
    )
    assert pt.parse_pixel_cam_message("  PIXEL_CAM: END  ") == ("END", {})
    assert pt.parse_pixel_cam_message("echo: Z-Offset: -0.25") is None


def test_expand_path_windows_vars(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_profile = str(tmp_path / "UserHome")
    monkeypatch.setenv("USERPROFILE", fake_profile)
    resolved = pt.expand_path("%USERPROFILE%/Videos/Voron")
    assert resolved == Path(fake_profile) / "Videos" / "Voron"


def test_sanitize_print_name() -> None:
    assert pt.sanitize_print_name("Voron/Cube:v2?.gcode") == "Cube_v2"
    assert pt.sanitize_print_name("My:Print?.gcode") == "My_Print"
    assert pt.sanitize_print_name("stealthburner_body.bgcode") == "stealthburner_body"
    assert pt.sanitize_print_name("") == "print"


def test_compute_new_files_filters_and_sorts() -> None:
    baseline = {"IMG_0001.jpg", "notes.txt"}
    current = {"IMG_0001.jpg", "IMG_0003.JPG", "IMG_0002.jpg", "VID_0001.mp4", ".trashed"}
    assert pt.compute_new_files(baseline, current) == ["IMG_0002.jpg", "IMG_0003.JPG"]


def test_verify_pulled_files(tmp_path: Path) -> None:
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    assert pt.verify_pulled_files([], frames_dir) is False

    (frames_dir / "IMG_0001.jpg").write_bytes(b"jpeg-bytes")
    assert pt.verify_pulled_files(["IMG_0001.jpg"], frames_dir) is True

    # Missing file fails
    assert pt.verify_pulled_files(["IMG_0001.jpg", "IMG_0002.jpg"], frames_dir) is False

    # Zero-byte file fails
    (frames_dir / "IMG_0002.jpg").write_bytes(b"")
    assert pt.verify_pulled_files(["IMG_0001.jpg", "IMG_0002.jpg"], frames_dir) is False


def test_build_ffmpeg_command_aspects(tmp_path: Path) -> None:
    concat_file = tmp_path / "frames.txt"
    out_mp4 = tmp_path / "master_4K.mp4"
    scale_flags = "flags=lanczos:in_range=full:out_range=tv:out_color_matrix=bt709"
    color_tail = (
        "setsar=1,"
        "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709,"
        "format=yuv420p"
    )

    cmd_16_9 = pt.build_ffmpeg_command(
        concat_file,
        out_mp4,
        fps=30,
        crf=15,
        preserve_sensor_aspect=False,
    )
    vf_16_9 = cmd_16_9[cmd_16_9.index("-vf") + 1]
    assert vf_16_9 == (
        f"scale=3840:2160:force_original_aspect_ratio=increase:{scale_flags},"
        f"crop=3840:2160,{color_tail}"
    )
    assert "-crf" in cmd_16_9 and "15" in cmd_16_9
    assert "+faststart" in cmd_16_9
    for flag, val in (
        ("-color_range", "tv"),
        ("-colorspace", "bt709"),
        ("-color_primaries", "bt709"),
        ("-color_trc", "bt709"),
    ):
        idx = cmd_16_9.index(flag)
        assert cmd_16_9[idx + 1] == val

    cmd_4_3 = pt.build_ffmpeg_command(
        concat_file,
        out_mp4,
        fps=30,
        crf=15,
        preserve_sensor_aspect=True,
    )
    vf_4_3 = cmd_4_3[cmd_4_3.index("-vf") + 1]
    assert vf_4_3 == f"scale=trunc(iw/2)*2:trunc(ih/2)*2:{scale_flags},{color_tail}"


def test_exif_orientation_ffmpeg_filters(tmp_path: Path) -> None:
    assert pt.exif_orientation_to_ffmpeg_filter(1) == ""
    assert pt.exif_orientation_to_ffmpeg_filter(3) == "hflip,vflip"
    assert pt.exif_orientation_to_ffmpeg_filter(6) == "transpose=1"
    assert pt.exif_orientation_to_ffmpeg_filter(8) == "transpose=2"

    concat_file = tmp_path / "frames.txt"
    out_mp4 = tmp_path / "master_4K.mp4"
    scale_flags = "flags=lanczos:in_range=full:out_range=tv:out_color_matrix=bt709"
    color_tail = (
        "setsar=1,"
        "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709,"
        "format=yuv420p"
    )

    cmd_portrait_crop = pt.build_ffmpeg_command(
        concat_file,
        out_mp4,
        fps=30,
        crf=15,
        preserve_sensor_aspect=False,
        exif_orientation=6,
    )
    assert cmd_portrait_crop[cmd_portrait_crop.index("-vf") + 1] == (
        f"transpose=1,scale=2160:3840:force_original_aspect_ratio=increase:{scale_flags},"
        f"crop=2160:3840,{color_tail}"
    )

    cmd_portrait_native = pt.build_ffmpeg_command(
        concat_file,
        out_mp4,
        fps=30,
        crf=15,
        preserve_sensor_aspect=True,
        exif_orientation=6,
    )
    assert cmd_portrait_native[cmd_portrait_native.index("-vf") + 1] == (
        f"transpose=1,scale=trunc(iw/2)*2:trunc(ih/2)*2:{scale_flags},{color_tail}"
    )

    cmd_upside_down = pt.build_ffmpeg_command(
        concat_file,
        out_mp4,
        fps=30,
        crf=15,
        preserve_sensor_aspect=False,
        exif_orientation=3,
    )
    assert cmd_upside_down[cmd_upside_down.index("-vf") + 1] == (
        f"hflip,vflip,scale=3840:2160:force_original_aspect_ratio=increase:{scale_flags},"
        f"crop=3840:2160,{color_tail}"
    )


def test_delete_guard_blocks_delete_when_verification_fails(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, adb={"delete_after_pull": True})
    fake_adb = AsyncMock()
    fake_adb.camera_dir = "/sdcard/DCIM/OpenCamera"
    fake_adb.list_camera_files = AsyncMock(
        side_effect=[{"OLD.jpg"}, {"OLD.jpg", "NEW_1.jpg"}]
    )

    # Simulate pull that produces an empty (0-byte) file
    async def broken_pull(filenames: list[str], dest_dir: Path) -> None:
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in filenames:
            (dest_dir / name).write_bytes(b"")

    fake_adb.pull_files = AsyncMock(side_effect=broken_pull)
    fake_adb.delete_remote_files = AsyncMock()

    daemon = pt.TimelapseDaemon(cfg, adb=fake_adb)

    async def _run() -> None:
        await daemon.start_session()
        result = await daemon.finish_session("test")
        assert result is None

    asyncio.run(_run())
    fake_adb.delete_remote_files.assert_not_awaited()


def test_delete_guard_allows_delete_when_verified_and_respects_flag(tmp_path: Path) -> None:
    async def good_pull(filenames: list[str], dest_dir: Path) -> None:
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in filenames:
            (dest_dir / name).write_bytes(b"valid-image-data")

    # 1) delete_after_pull = True -> deletes verified files
    cfg_del = _make_config(tmp_path / "del", adb={"delete_after_pull": True})
    adb_del = AsyncMock()
    adb_del.camera_dir = "/sdcard/DCIM/OpenCamera"
    adb_del.list_camera_files = AsyncMock(side_effect=[set(), {"NEW_1.jpg"}])
    adb_del.pull_files = AsyncMock(side_effect=good_pull)
    adb_del.delete_remote_files = AsyncMock()

    daemon_del = pt.TimelapseDaemon(cfg_del, adb=adb_del)
    asyncio.run(daemon_del.start_session())
    out_dir = asyncio.run(daemon_del.finish_session("test"))
    assert out_dir is not None and out_dir.exists()
    adb_del.delete_remote_files.assert_awaited_once_with(["NEW_1.jpg"])

    # 2) delete_after_pull = False -> never deletes even when verified
    cfg_keep = _make_config(tmp_path / "keep", adb={"delete_after_pull": False})
    adb_keep = AsyncMock()
    adb_keep.camera_dir = "/sdcard/DCIM/OpenCamera"
    adb_keep.list_camera_files = AsyncMock(side_effect=[set(), {"NEW_1.jpg"}])
    adb_keep.pull_files = AsyncMock(side_effect=good_pull)
    adb_keep.delete_remote_files = AsyncMock()

    daemon_keep = pt.TimelapseDaemon(cfg_keep, adb=adb_keep)
    asyncio.run(daemon_keep.start_session())
    asyncio.run(daemon_keep.finish_session("test"))
    adb_keep.delete_remote_files.assert_not_awaited()


def test_pre_capture_hook_runs_strictly_before_shutter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg = _make_config(
        tmp_path,
        slider={"enabled": True, "webhook_url": "http://127.0.0.1:9999/step"},
    )
    events: list[str] = []

    async def fake_hook(slider_cfg: dict, payload: dict, http_session=None) -> bool:
        events.append(f"hook:{payload['snap_index']}")
        return True

    fake_adb = AsyncMock()
    fake_adb.list_camera_files = AsyncMock(return_value=set())

    async def fake_shutter() -> bool:
        events.append("shutter")
        return True

    fake_adb.trigger_shutter = AsyncMock(side_effect=fake_shutter)
    monkeypatch.setattr(pt, "run_pre_capture_hook", fake_hook)

    daemon = pt.TimelapseDaemon(cfg, adb=fake_adb)

    async def _run() -> None:
        await daemon.handle_pixel_cam_line("PIXEL_CAM: START mode=layer")
        await daemon.handle_pixel_cam_line("PIXEL_CAM: SNAP layer=1")

    asyncio.run(_run())
    assert events == ["hook:1", "shutter"]


def test_stop_sentinel_file_triggers_clean_stop(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    fake_adb = AsyncMock()
    daemon = pt.TimelapseDaemon(cfg, adb=fake_adb)

    async def _run() -> None:
        daemon.stop_file.parent.mkdir(parents=True, exist_ok=True)
        watch_task = asyncio.create_task(daemon.watch_stop_file(poll_sec=0.05))
        await asyncio.sleep(0.05)
        daemon.stop_file.write_text("", encoding="utf-8")
        await asyncio.wait_for(watch_task, timeout=2.0)
        assert daemon.stop_event.is_set()

    asyncio.run(_run())


def test_wifi_adb_parsers() -> None:
    assert pt.is_wifi_serial("") is False
    assert pt.is_wifi_serial("29291FDH30037Z") is False
    assert pt.is_wifi_serial("192.168.1.50:5555") is True

    devices_out = """
    * daemon started successfully
    List of devices attached
    29291FDH30037Z\tdevice
    192.168.1.50:5555\tdevice
    ABC123\tunauthorized
    """
    assert pt.parse_adb_devices(devices_out) == [
        ("29291FDH30037Z", "device"),
        ("192.168.1.50:5555", "device"),
        ("ABC123", "unauthorized"),
    ]

    ip_route = "192.168.1.0/24 dev wlan0 proto kernel scope link src 192.168.1.77"
    assert pt.parse_android_wifi_ip(ip_route) == "192.168.1.77"

    ip_addr = "    inet 127.0.0.1/8 scope host lo\n    inet 192.168.1.88/24 brd 192.168.1.255 scope global wlan0"
    assert pt.parse_android_wifi_ip(ip_addr) == "192.168.1.88"
    assert pt.parse_android_wifi_ip("inet 127.0.0.1/8") is None


def test_adb_check_device_auto_reconnects_wifi() -> None:
    ctrl = pt.AdbController({"serial": "192.168.1.77:5555"})
    calls: list[tuple[str, list[str]]] = []

    async def fake_run(args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
        calls.append(("run", args))
        if len(calls) == 1:
            return (1, "", "error: device '192.168.1.77:5555' not found")
        return (0, "device\n", "")

    async def fake_global(args: list[str], timeout: float = 15.0) -> tuple[int, str, str]:
        calls.append(("global", args))
        return (0, "connected to 192.168.1.77:5555", "")

    ctrl._run = fake_run  # type: ignore[method-assign]
    ctrl._run_global = fake_global  # type: ignore[method-assign]

    assert asyncio.run(ctrl.check_device(auto_reconnect=True)) is True
    assert calls == [
        ("run", ["get-state"]),
        ("global", ["connect", "192.168.1.77:5555"]),
        ("run", ["get-state"]),
    ]


def test_enable_and_connect_wifi_sequence(monkeypatch: pytest.MonkeyPatch) -> None:
    ctrl = pt.AdbController({"serial": ""})
    steps: list[tuple[str, str | None, list[str]]] = []

    async def fake_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(pt.asyncio, "sleep", fake_sleep)

    async def fake_global(args: list[str], timeout: float = 15.0) -> tuple[int, str, str]:
        steps.append(("global", None, args))
        if args == ["devices"]:
            return (0, "List of devices attached\n29291FDH30037Z\tdevice\n", "")
        if args == ["connect", "192.168.1.77:5555"]:
            return (0, "connected to 192.168.1.77:5555", "")
        return (1, "", "unexpected")

    async def fake_for_serial(serial: str, args: list[str], timeout: float = 15.0) -> tuple[int, str, str]:
        steps.append(("serial", serial, args))
        if args == ["shell", "ip", "route"]:
            return (0, "192.168.1.0/24 dev wlan0 src 192.168.1.77", "")
        if args == ["tcpip", "5555"]:
            return (0, "restarting in TCP mode port: 5555", "")
        if args == ["get-state"] and serial == "192.168.1.77:5555":
            return (0, "device\n", "")
        return (1, "", "unexpected")

    ctrl._run_global = fake_global  # type: ignore[method-assign]
    ctrl._run_for_serial = fake_for_serial  # type: ignore[method-assign]

    ok, target = asyncio.run(ctrl.enable_and_connect_wifi(5555))
    assert ok is True
    assert target == "192.168.1.77:5555"
    assert ctrl.serial == "192.168.1.77:5555"
    assert steps == [
        ("global", None, ["devices"]),
        ("serial", "29291FDH30037Z", ["shell", "ip", "route"]),
        ("serial", "29291FDH30037Z", ["tcpip", "5555"]),
        ("global", None, ["connect", "192.168.1.77:5555"]),
        ("serial", "192.168.1.77:5555", ["get-state"]),
    ]


def test_stop_waits_for_in_progress_finish_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg = _make_config(tmp_path)
    cfg["moonraker"]["auto_toggle_klipper_enabled"] = False
    fake_adb = AsyncMock()
    fake_adb.check_device = AsyncMock(return_value=True)
    fake_adb.list_camera_files = AsyncMock(return_value=set())
    daemon = pt.TimelapseDaemon(cfg, adb=fake_adb)

    completed = False

    async def slow_finish(reason: str = "end") -> Path | None:
        nonlocal completed
        daemon.session_active = False
        await asyncio.sleep(0.15)
        completed = True
        return tmp_path / "master_4K.mp4"

    async def fake_ws_loop() -> None:
        await daemon.start_session()
        await daemon.handle_pixel_cam_line("PIXEL_CAM END")
        await asyncio.sleep(0.02)
        daemon.stop_event.set()
        await asyncio.sleep(5.0)

    monkeypatch.setattr(daemon, "finish_session", slow_finish)
    monkeypatch.setattr(daemon, "_moonraker_loop", fake_ws_loop)

    asyncio.run(daemon.run())
    assert completed is True


def test_cancel_to_standby_triggers_finish(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg = _make_config(tmp_path)
    fake_adb = AsyncMock()
    fake_adb.list_camera_files = AsyncMock(return_value=set())
    fake_adb.trigger_shutter = AsyncMock(return_value=True)
    daemon = pt.TimelapseDaemon(cfg, adb=fake_adb)

    reasons: list[str] = []

    async def fake_finish(reason: str = "end") -> Path | None:
        daemon.session_active = False
        reasons.append(reason)
        return tmp_path / "master_4K.mp4"

    monkeypatch.setattr(daemon, "finish_session", fake_finish)

    async def _run() -> None:
        await daemon.start_session()
        # Standby before any printing or snaps should NOT prematurely end the session
        await daemon.handle_print_stats({"state": "standby", "filename": ""})
        await asyncio.sleep(0.01)
        assert daemon.session_active is True
        assert reasons == []

        # Printing -> standby (SDCARD_RESET_FILE during CANCEL_PRINT) SHOULD finish
        await daemon.handle_print_stats({"state": "printing", "filename": "part.gcode"})
        await daemon.handle_print_stats({"state": "standby", "filename": ""})
        await daemon.await_pending_finish()
        assert reasons == ["print_standby"]

    asyncio.run(_run())


def test_manual_stop_mid_session_finishes_captured_frames(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg = _make_config(tmp_path)
    cfg["moonraker"]["auto_toggle_klipper_enabled"] = False
    fake_adb = AsyncMock()
    fake_adb.check_device = AsyncMock(return_value=True)
    fake_adb.list_camera_files = AsyncMock(return_value=set())
    fake_adb.trigger_shutter = AsyncMock(return_value=True)
    daemon = pt.TimelapseDaemon(cfg, adb=fake_adb)

    reasons: list[str] = []

    async def fake_finish(reason: str = "end") -> Path | None:
        daemon.session_active = False
        await asyncio.sleep(0.05)
        reasons.append(reason)
        return tmp_path / "master_4K.mp4"

    async def fake_ws_loop() -> None:
        await daemon.start_session()
        await daemon.handle_pixel_cam_line("PIXEL_CAM SNAP layer=1")
        daemon.stop_event.set()
        await asyncio.sleep(5.0)

    monkeypatch.setattr(daemon, "finish_session", fake_finish)
    monkeypatch.setattr(daemon, "_moonraker_loop", fake_ws_loop)

    asyncio.run(daemon.run())
    assert reasons == ["manual_stop"]


def test_camera_backend_resolution_and_gcam_detection() -> None:
    gcam_cfg = resolve_cfg = pt.resolve_camera_backend({"camera_app": "gcam_mod"})
    assert gcam_cfg["package"] == "com.google.android.GoogleCameraEng"
    assert gcam_cfg["camera_dir"] == "/sdcard/DCIM/Camera"
    assert gcam_cfg["has_idle_timeout"] is True

    stock_cfg = pt.resolve_camera_backend({"camera_app": "pixel_camera", "camera_dir": ""})
    assert stock_cfg["package"] == "com.google.android.GoogleCamera"
    assert stock_cfg["camera_dir"] == "/sdcard/DCIM/Camera"

    oc_cfg = pt.resolve_camera_backend({"camera_app": "open_camera", "camera_dir": "/sdcard/DCIM/OpenCamera"})
    assert oc_cfg["package"] == "net.sourceforge.opencamera"
    assert oc_cfg["has_idle_timeout"] is False

    custom_cfg = pt.resolve_camera_backend(
        {
            "camera_app": "gcam_mod",
            "custom_package": "com.agc.gcam9",
            "custom_activity": "com.agc.gcam9/.CameraActivity",
        }
    )
    assert custom_cfg["package"] == "com.agc.gcam9"
    assert custom_cfg["activity"] == "com.agc.gcam9/.CameraActivity"
    assert resolve_cfg["camera_app"] == "gcam_mod"

    pm_out = """
    package:com.google.android.GoogleCamera
    package:com.agc.gcam92
    package:com.google.android.GoogleCameraEng
    package:com.whatsapp
    """
    pkgs = pt.parse_pm_packages(pm_out)
    assert pt.detect_gcam_packages_from_list(pkgs) == [
        "com.google.android.GoogleCameraEng",
        "com.agc.gcam92",
    ]
    assert pt.parse_resolved_activity("priority=0 preferredOrder=0\ncom.google.android.GoogleCameraEng/com.android.camera.CameraActivity\n") == (
        "com.google.android.GoogleCameraEng/com.android.camera.CameraActivity"
    )


def test_compute_new_files_skips_pending_hidden_and_dng() -> None:
    baseline = {"PXL_20261201_100000000.jpg"}
    current = {
        "PXL_20261201_100000000.jpg",
        ".pending-1733047200-PXL_20261201_100005000.jpg",
        ".trashed-1733047200-PXL_20261201_100006000.jpg",
        "PXL_20261201_100010000.RAW-02.ORIGINAL.dng",
        "PXL_20261201_100010000.jpg",
    }
    assert pt.compute_new_files(baseline, current) == ["PXL_20261201_100010000.jpg"]
    assert pt.has_pending_files(current) is True
    assert pt.has_pending_files({"PXL_20261201_100010000.jpg"}) is False


def test_finish_session_waits_for_pending_flush_and_rescans(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(pt.asyncio, "sleep", fast_sleep)

    cfg = _make_config(tmp_path, adb={"camera_app": "gcam_mod", "delete_after_pull": True})
    fake_adb = AsyncMock()
    fake_adb.camera_dir = "/sdcard/DCIM/Camera"
    fake_adb.list_camera_files = AsyncMock(return_value=set())
    fake_adb.wait_for_pending_flush = AsyncMock(return_value={"PXL_20261201_100010000.jpg"})

    async def good_pull(filenames: list[str], dest_dir: Path) -> None:
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in filenames:
            (dest_dir / name).write_bytes(b"hdr-plus-jpeg")

    fake_adb.pull_files = AsyncMock(side_effect=good_pull)
    fake_adb.delete_remote_files = AsyncMock()
    fake_adb.rescan_media_dir = AsyncMock()

    daemon = pt.TimelapseDaemon(cfg, adb=fake_adb)
    asyncio.run(daemon.start_session())
    out_dir = asyncio.run(daemon.finish_session("end"))
    assert out_dir is not None
    fake_adb.wait_for_pending_flush.assert_awaited_once()
    fake_adb.delete_remote_files.assert_awaited_once_with(["PXL_20261201_100010000.jpg"])
    fake_adb.rescan_media_dir.assert_awaited_once()


def test_launch_camera_screen_off_and_tap_shutter() -> None:
    ctrl = pt.AdbController(
        {
            "camera_app": "gcam_mod",
            "gcam_package": "com.google.android.GoogleCameraEng",
            "shutter_mode": "tap",
            "shutter_tap_xy": "540,2200",
        }
    )
    calls: list[list[str]] = []

    async def fake_run(args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
        calls.append(args)
        if args[:3] == ["shell", "cmd", "package"]:
            return (0, "com.google.android.GoogleCameraEng/com.android.camera.CameraActivity\n", "")
        return (0, "", "")

    ctrl._run = fake_run  # type: ignore[method-assign]

    assert asyncio.run(ctrl.launch_camera(wake_screen=False)) is True
    assert not any("KEYCODE_WAKEUP" in c for c in calls)
    assert ["shell", "am", "start", "-n", "com.google.android.GoogleCameraEng/com.android.camera.CameraActivity"] in calls

    assert asyncio.run(ctrl.trigger_shutter()) is True
    assert ["shell", "input", "tap", "540", "2200"] in calls


def test_ensure_camera_active_relaunches_without_waking_oled(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, adb={"camera_app": "gcam_mod", "relaunch_warmup_sec": 0.0})
    fake_adb = AsyncMock()
    fake_adb.serial = ""
    fake_adb.camera_app = "gcam_mod"
    fake_adb.camera_label = "GCam Mod (HDR+ Pro)"
    fake_adb.is_camera_focused = AsyncMock(return_value=(False, "com.google.android.apps.nexuslauncher/.Launcher"))
    fake_adb.launch_camera = AsyncMock(return_value=True)

    class FakeOled:
        is_active = True
        reasserted = False

        def reassert_off(self, serial: str = "") -> bool:
            self.reasserted = True
            return True

    fake_oled = FakeOled()
    daemon = pt.TimelapseDaemon(cfg, adb=fake_adb, oled_controller=fake_oled)  # type: ignore[arg-type]
    ok = asyncio.run(daemon._ensure_camera_active(allow_relaunch=True))
    assert ok is True
    fake_adb.launch_camera.assert_awaited_once_with(wake_screen=False)
    assert fake_oled.reasserted is True


def test_build_ffmpeg_command_with_deflicker(tmp_path: Path) -> None:
    cmd = pt.build_ffmpeg_command(
        tmp_path / "frames.txt",
        tmp_path / "master_4K.mp4",
        fps=30,
        crf=15,
        preserve_sensor_aspect=False,
        deflicker=True,
        deflicker_size=7,
    )
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.endswith(",deflicker=mode=pm:size=7")


def test_list_camera_files_includes_pending_dotfiles_and_strips_dot_entries() -> None:
    ctrl = pt.AdbController({"camera_app": "gcam_mod", "camera_dir": "/sdcard/DCIM/Camera"})
    calls: list[list[str]] = []

    async def fake_run(args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
        calls.append(args)
        return (
            0,
            ".\n..\n.pending-1733047200-PXL_20261202_141834009.PORTRAIT.ORIGINAL.jpg\nPXL_20261201_184232543.jpg\n",
            "",
        )

    ctrl._run = fake_run  # type: ignore[method-assign]
    files = asyncio.run(ctrl.list_camera_files())

    assert calls == [["shell", "ls", "-1a", "/sdcard/DCIM/Camera"]]
    assert "." not in files
    assert ".." not in files
    assert ".pending-1733047200-PXL_20261202_141834009.PORTRAIT.ORIGINAL.jpg" in files
    assert "PXL_20261201_184232543.jpg" in files
    assert pt.has_pending_files(files) is True


def test_deduplicate_portrait_pairs() -> None:
    # Single .PORTRAIT.ORIGINAL.jpg without companion processed file is preserved
    assert pt.deduplicate_portrait_pairs(["PXL_20261202_141834009.PORTRAIT.ORIGINAL.jpg"]) == [
        "PXL_20261202_141834009.PORTRAIT.ORIGINAL.jpg"
    ]

    # Pair with .PORTRAIT.jpg collapses to processed .PORTRAIT.jpg
    assert pt.deduplicate_portrait_pairs(
        [
            "PXL_20261202_141834009.PORTRAIT.ORIGINAL.jpg",
            "PXL_20261202_141834009.PORTRAIT.jpg",
        ]
    ) == ["PXL_20261202_141834009.PORTRAIT.jpg"]

    # Numbered Portrait / COVER pair collapses to processed COVER file
    assert pt.deduplicate_portrait_pairs(
        [
            "PXL_20261202_141834009.PORTRAIT-02.ORIGINAL.jpg",
            "PXL_20261202_141834009.PORTRAIT-01.COVER.jpg",
        ]
    ) == ["PXL_20261202_141834009.PORTRAIT-01.COVER.jpg"]

    # Normal non-Portrait files stay untouched
    assert pt.deduplicate_portrait_pairs(["PXL_002.jpg", "PXL_001.jpg"]) == ["PXL_001.jpg", "PXL_002.jpg"]


def test_wait_for_new_frames_extends_while_pending_and_deduplicates_portrait() -> None:
    # Subcase A: while .pending-* is present beyond timeout_sec, polling continues up to pending_grace_sec
    ctrl_a = pt.AdbController({"camera_app": "gcam_mod"})
    snapshots_a = [
        {".pending-1-PXL_A.jpg"},
        {".pending-1-PXL_A.jpg"},
        {".pending-1-PXL_A.jpg"},
        {".pending-1-PXL_A.jpg"},
        {".pending-1-PXL_A.jpg"},
        {"PXL_A.PORTRAIT.ORIGINAL.jpg", "PXL_A.PORTRAIT.jpg"},
    ]
    idx_a = 0

    async def fake_list_a() -> set[str]:
        nonlocal idx_a
        res = snapshots_a[min(idx_a, len(snapshots_a) - 1)]
        idx_a += 1
        return res

    ctrl_a.list_camera_files = fake_list_a  # type: ignore[method-assign]
    found_a = asyncio.run(
        ctrl_a.wait_for_new_frames(
            set(),
            expected_new=1,
            timeout_sec=0.03,
            pending_grace_sec=0.4,
            poll_sec=0.01,
        )
    )
    assert found_a == ["PXL_A.PORTRAIT.ORIGINAL.jpg", "PXL_A.PORTRAIT.jpg"]

    # Subcase B: when no .pending-* ever appears, it stops at timeout_sec
    ctrl_b = pt.AdbController({"camera_app": "gcam_mod"})
    calls_b = 0

    async def fake_list_b() -> set[str]:
        nonlocal calls_b
        calls_b += 1
        return set()

    ctrl_b.list_camera_files = fake_list_b  # type: ignore[method-assign]
    found_b = asyncio.run(
        ctrl_b.wait_for_new_frames(
            set(),
            expected_new=1,
            timeout_sec=0.03,
            pending_grace_sec=0.5,
            poll_sec=0.01,
        )
    )
    assert found_b == []
    assert calls_b <= 6

    # Subcase C: with expected_new=2, a single Portrait pair counts as 1 logical frame
    ctrl_c = pt.AdbController({"camera_app": "gcam_mod"})
    snapshots_c = [
        {"PXL_1.PORTRAIT.ORIGINAL.jpg", "PXL_1.PORTRAIT.jpg"},
        {"PXL_1.PORTRAIT.ORIGINAL.jpg", "PXL_1.PORTRAIT.jpg", ".pending-2-PXL_2.jpg"},
        {
            "PXL_1.PORTRAIT.ORIGINAL.jpg",
            "PXL_1.PORTRAIT.jpg",
            "PXL_2.PORTRAIT.ORIGINAL.jpg",
            "PXL_2.PORTRAIT.jpg",
        },
    ]
    idx_c = 0

    async def fake_list_c() -> set[str]:
        nonlocal idx_c
        res = snapshots_c[min(idx_c, len(snapshots_c) - 1)]
        idx_c += 1
        return res

    ctrl_c.list_camera_files = fake_list_c  # type: ignore[method-assign]
    found_c = asyncio.run(
        ctrl_c.wait_for_new_frames(
            set(),
            expected_new=2,
            timeout_sec=0.05,
            pending_grace_sec=0.4,
            poll_sec=0.01,
        )
    )
    assert pt.deduplicate_portrait_pairs(found_c) == ["PXL_1.PORTRAIT.jpg", "PXL_2.PORTRAIT.jpg"]


def test_finish_session_deduplicates_portrait_pairs_and_cleans_companions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(pt.asyncio, "sleep", fast_sleep)

    cfg = _make_config(tmp_path, adb={"camera_app": "gcam_mod", "delete_after_pull": True})
    fake_adb = AsyncMock()
    fake_adb.camera_dir = "/sdcard/DCIM/Camera"
    fake_adb.list_camera_files = AsyncMock(return_value=set())
    fake_adb.wait_for_pending_flush = AsyncMock(
        return_value={
            "PXL_20261202_141834009.PORTRAIT.ORIGINAL.jpg",
            "PXL_20261202_141834009.PORTRAIT.jpg",
        }
    )

    pulled_lists: list[list[str]] = []

    async def good_pull(filenames: list[str], dest_dir: Path) -> None:
        pulled_lists.append(list(filenames))
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in filenames:
            (dest_dir / name).write_bytes(b"portrait-jpeg")

    fake_adb.pull_files = AsyncMock(side_effect=good_pull)
    fake_adb.delete_remote_files = AsyncMock()
    fake_adb.rescan_media_dir = AsyncMock()

    daemon = pt.TimelapseDaemon(cfg, adb=fake_adb)
    asyncio.run(daemon.start_session())
    out_dir = asyncio.run(daemon.finish_session("end"))
    assert out_dir is not None
    assert pulled_lists == [["PXL_20261202_141834009.PORTRAIT.jpg"]]
    fake_adb.delete_remote_files.assert_awaited_once_with(
        [
            "PXL_20261202_141834009.PORTRAIT.ORIGINAL.jpg",
            "PXL_20261202_141834009.PORTRAIT.jpg",
        ]
    )
    fake_adb.rescan_media_dir.assert_awaited_once()


def _make_mpf_jpeg(base_jpeg: bytes, secondary_jpeg: bytes) -> bytes:
    """Inject an APP2 MPF segment and append a trailing JPEG after primary EOI."""
    mpf_payload = b"MPF\x00" + b"\x00" * 12
    mpf_seg = b"\xff\xe2" + (len(mpf_payload) + 2).to_bytes(2, "big") + mpf_payload
    assert base_jpeg.startswith(b"\xff\xd8")
    return base_jpeg[:2] + mpf_seg + base_jpeg[2:] + secondary_jpeg


def test_extract_primary_jpeg_strips_mpf_and_trailing_images() -> None:
    import io
    from PIL import Image

    buf1 = io.BytesIO()
    Image.new("RGB", (64, 48), (120, 40, 200)).save(buf1, format="JPEG", quality=92)
    plain_jpeg = buf1.getvalue()

    # Plain single-image JPEG should pass through untouched
    assert pt.extract_primary_jpeg(plain_jpeg) == plain_jpeg

    buf2 = io.BytesIO()
    Image.new("RGB", (16, 12), (10, 220, 30)).save(buf2, format="JPEG", quality=80)
    mpf_jpeg = _make_mpf_jpeg(plain_jpeg, buf2.getvalue())

    cleaned = pt.extract_primary_jpeg(mpf_jpeg)
    assert cleaned == plain_jpeg
    assert cleaned.count(b"\xff\xd9") == 1
    with Image.open(io.BytesIO(cleaned)) as img:
        assert img.size == (64, 48)


def test_prepare_ffmpeg_frames_stages_only_mpf_jpegs(tmp_path: Path) -> None:
    import io
    from PIL import Image

    buf1 = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 150, 80)).save(buf1, format="JPEG")
    plain_bytes = buf1.getvalue()

    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    plain_path = frames_dir / "IMG_0001.jpg"
    plain_path.write_bytes(plain_bytes)

    staging_dir = tmp_path / "_ffmpeg_clean"
    out_plain, used_plain = pt.prepare_ffmpeg_frames([plain_path], staging_dir)
    assert used_plain is False
    assert out_plain == [plain_path]
    assert not staging_dir.exists()

    mpf_path = frames_dir / "PXL_0002.PORTRAIT.jpg"
    mpf_bytes = _make_mpf_jpeg(plain_bytes, plain_bytes)
    mpf_path.write_bytes(mpf_bytes)

    out_mixed, used_mixed = pt.prepare_ffmpeg_frames([plain_path, mpf_path], staging_dir)
    assert used_mixed is True
    assert out_mixed[0] == plain_path
    assert out_mixed[1] == staging_dir / "PXL_0002.PORTRAIT.jpg"
    assert out_mixed[1].read_bytes() == plain_bytes
    # Original file on disk must remain untouched
    assert mpf_path.read_bytes() == mpf_bytes


def test_capture_sequential_frames_waits_for_each_shot_before_next_shutter() -> None:
    ctrl = pt.AdbController({"camera_app": "gcam_mod"})
    events: list[str] = []
    shot_idx = 0

    async def fake_list() -> set[str]:
        events.append(f"list:{shot_idx}")
        if shot_idx == 0:
            return {"OLD.jpg"}
        return {"OLD.jpg", "PXL_1.PORTRAIT.ORIGINAL.jpg", "PXL_1.PORTRAIT.jpg"}

    async def fake_shutter() -> bool:
        nonlocal shot_idx
        shot_idx += 1
        events.append(f"shutter:{shot_idx}")
        return True

    async def fake_wait(
        baseline: set[str],
        *,
        expected_new: int = 1,
        timeout_sec: float = 18.0,
        pending_grace_sec: float = 15.0,
        poll_sec: float = 0.4,
        deduplicate_portrait: bool = True,
    ) -> list[str]:
        events.append(f"wait:{shot_idx}")
        if shot_idx == 1:
            return ["PXL_1.PORTRAIT.ORIGINAL.jpg", "PXL_1.PORTRAIT.jpg"]
        return ["PXL_2.PORTRAIT.ORIGINAL.jpg", "PXL_2.PORTRAIT.jpg"]

    ctrl.list_camera_files = fake_list  # type: ignore[method-assign]
    ctrl.trigger_shutter = fake_shutter  # type: ignore[method-assign]
    ctrl.wait_for_new_frames = fake_wait  # type: ignore[method-assign]

    primary, raw_all = asyncio.run(ctrl.capture_sequential_frames(2, inter_shot_delay_sec=0.0))
    assert events == ["list:0", "shutter:1", "wait:1", "list:1", "shutter:2", "wait:2"]
    assert primary == ["PXL_1.PORTRAIT.jpg", "PXL_2.PORTRAIT.jpg"]
    assert raw_all == [
        "PXL_1.PORTRAIT.ORIGINAL.jpg",
        "PXL_1.PORTRAIT.jpg",
        "PXL_2.PORTRAIT.ORIGINAL.jpg",
        "PXL_2.PORTRAIT.jpg",
    ]

    # Early stop when Shot 1 returns no frames (does not fire Shot 2)
    ctrl_fail = pt.AdbController({"camera_app": "gcam_mod"})
    fail_events: list[str] = []

    async def fake_list_empty() -> set[str]:
        fail_events.append("list")
        return set()

    async def fake_shutter_fail() -> bool:
        fail_events.append("shutter")
        return True

    async def fake_wait_empty(*_args: object, **_kwargs: object) -> list[str]:
        fail_events.append("wait")
        return []

    ctrl_fail.list_camera_files = fake_list_empty  # type: ignore[method-assign]
    ctrl_fail.trigger_shutter = fake_shutter_fail  # type: ignore[method-assign]
    ctrl_fail.wait_for_new_frames = fake_wait_empty  # type: ignore[method-assign]

    primary_fail, raw_fail = asyncio.run(ctrl_fail.capture_sequential_frames(2, inter_shot_delay_sec=0.0))
    assert fail_events == ["list", "shutter", "wait"]
    assert primary_fail == []
    assert raw_fail == []


def test_klipper_macro_pre_snap_settle_order() -> None:
    cfg_path = Path(__file__).resolve().parents[1] / "klipper" / "pixel_timelapse.cfg"
    text = cfg_path.read_text(encoding="utf-8")

    assert "variable_settle_ms:" in text
    assert '{% if "SETTLE_MS" in params %}' in text

    snap_block = text.split("[gcode_macro PIXEL_TIMELAPSE_SNAP]", 1)[1].split("[gcode_macro PIXEL_PRINT_END]", 1)[0]
    m400_idx = snap_block.index("M400")
    settle_idx = snap_block.index("G4 P{cfg.settle_ms|int}")
    snap_idx = snap_block.index('RESPOND PREFIX="PIXEL_CAM" MSG="SNAP layer={next_layer}"')
    dwell_idx = snap_block.index("G4 P{cfg.dwell_ms|int}")
    assert m400_idx < settle_idx < snap_idx < dwell_idx

    end_block = text.split("[gcode_macro PIXEL_PRINT_END]", 1)[1]
    end_m400 = end_block.index("M400")
    end_settle = end_block.index("G4 P{cfg.settle_ms|int}")
    end_snap = end_block.index('RESPOND PREFIX="PIXEL_CAM" MSG="SNAP final=1"')
    end_dwell = end_block.index("G4 P{cfg.dwell_ms|int}")
    assert end_m400 < end_settle < end_snap < end_dwell
