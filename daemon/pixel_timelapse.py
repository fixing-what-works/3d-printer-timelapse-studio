"""Async Moonraker + ADB timelapse daemon for Pixel 7 Pro & Voron 2.4."""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import logging
import os
import posixpath
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import aiohttp
import websockets
import yaml

LOG = logging.getLogger("pixel_timelapse")

STILL_EXTENSIONS = {".jpg", ".jpeg", ".png"}
IMAGE_EXTENSIONS = STILL_EXTENSIONS | {".dng"}

CAMERA_BACKENDS: dict[str, dict[str, Any]] = {
    "gcam_mod": {
        "label": "GCam Mod (HDR+ Pro)",
        "package": "com.google.android.GoogleCameraEng",
        "activity": "",
        "fallback_intent": "",
        "default_camera_dir": "/sdcard/DCIM/Camera",
        "default_shutter_keyevent": 24,
        "has_idle_timeout": True,
        "supports_xml_presets": False,
    },
    "pixel_camera": {
        "label": "Pixel Camera",
        "package": "com.google.android.GoogleCamera",
        "activity": "com.google.android.GoogleCamera/com.android.camera.CameraActivity",
        "fallback_intent": "android.media.action.STILL_IMAGE_CAMERA",
        "default_camera_dir": "/sdcard/DCIM/Camera",
        "default_shutter_keyevent": 24,
        "has_idle_timeout": True,
        "supports_xml_presets": False,
    },
    "open_camera": {
        "label": "Open Camera",
        "package": "net.sourceforge.opencamera",
        "activity": "net.sourceforge.opencamera/.MainActivity",
        "fallback_intent": "",
        "default_camera_dir": "/sdcard/DCIM/OpenCamera",
        "default_shutter_keyevent": 24,
        "has_idle_timeout": False,
        "supports_xml_presets": True,
    },
}

GCAM_PACKAGE_PATTERNS = (
    re.compile(r"^com\.google\.android\.GoogleCameraEng$", re.IGNORECASE),
    re.compile(r"^com\.android\.MGC", re.IGNORECASE),
    re.compile(r"^com\.agc\.", re.IGNORECASE),
    re.compile(r"^com\.samsung\.agc\.", re.IGNORECASE),
    re.compile(r"^com\.shamim\.", re.IGNORECASE),
    re.compile(r"^com\.sgcam\.", re.IGNORECASE),
    re.compile(r"^com\.hasli\.", re.IGNORECASE),
    re.compile(r"gcam", re.IGNORECASE),
)

DEFAULT_CONFIG: dict[str, Any] = {
    "moonraker": {
        "host": "printer.local",
        "port": 7125,
        "auto_toggle_klipper_enabled": True,
        "reconnect_min_sec": 2,
        "reconnect_max_sec": 15,
    },
    "adb": {
        "executable": "adb",
        "serial": "",
        "last_wifi_address": "",
        "camera_app": "gcam_mod",
        "gcam_package": "com.google.android.GoogleCameraEng",
        "gcam_activity": "",
        "custom_package": "",
        "custom_activity": "",
        "camera_dir": "/sdcard/DCIM/Camera",
        "shutter_mode": "keyevent",
        "shutter_keyevent": 24,
        "shutter_tap_xy": "",
        "keepalive_enabled": True,
        "preprint_keepalive": True,
        "keepalive_interval_sec": 45.0,
        "keepalive_keyevent": 59,
        "relaunch_warmup_sec": 1.5,
        "pending_flush_timeout_sec": 30.0,
        "test_snap_timeout_sec": 18.0,
        "delete_after_pull": True,
        "post_end_grace_sec": 5.0,
        "auto_off_oled": False,
    },
    "output": {
        "base_dir": "%USERPROFILE%/Videos/Voron",
        "preserve_sensor_aspect": False,
        "fps": 30,
        "crf": 15,
        "deflicker": False,
        "deflicker_size": 5,
        "ffmpeg_executable": "ffmpeg",
        "encode_video": True,
    },
    "slider": {
        "enabled": False,
        "webhook_url": "",
        "timeout_sec": 5.0,
        "fail_open": True,
    },
    "runtime": {
        "pid_file": "%TEMP%/voron-pixel-timelapse.pid",
        "stop_file": "%TEMP%/voron-pixel-timelapse.stop",
    },
}


def expand_path(raw: str) -> Path:
    """Expand Windows %VAR% variables and user ~ into a Path."""
    expanded = os.path.expanduser(os.path.expandvars(str(raw)))
    return Path(expanded)


def refresh_windows_path() -> None:
    """Merge Machine and User Windows PATH entries into os.environ['PATH']."""
    if sys.platform != "win32":
        return
    try:
        import winreg
    except ImportError:
        return

    raw_parts: list[str] = []
    locations = (
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, r"Environment"),
    )
    for hive, subkey in locations:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                val, _ = winreg.QueryValueEx(key, "Path")
                if isinstance(val, str):
                    raw_parts.extend(p.strip() for p in val.split(";") if p.strip())
        except OSError:
            continue

    current_parts = [p for p in os.environ.get("PATH", "").split(";") if p]
    seen = {os.path.normcase(p) for p in current_parts}
    for part in raw_parts:
        expanded = os.path.expandvars(part)
        norm = os.path.normcase(expanded)
        if expanded and norm not in seen:
            current_parts.append(expanded)
            seen.add(norm)
    os.environ["PATH"] = ";".join(current_parts)


def parse_dumpsys_battery(output: str) -> dict[str, Any]:
    """Parse Android `dumpsys battery` text into level, temp, power, and warning state."""
    level: int | None = None
    temperature_c: float | None = None
    powered = False

    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("level:"):
            try:
                level = int(stripped.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif stripped.startswith("temperature:"):
            try:
                temperature_c = round(int(stripped.split(":", 1)[1].strip()) / 10.0, 1)
            except ValueError:
                pass
        elif any(
            stripped.startswith(prefix) and stripped.endswith("true")
            for prefix in ("AC powered:", "USB powered:", "Wireless powered:")
        ):
            powered = True

    temp_warning = temperature_c is not None and temperature_c >= 42.0
    return {
        "level": level,
        "temperature_c": temperature_c,
        "powered": powered,
        "temp_warning": temp_warning,
    }


def parse_focused_window(output: str, package_prefix: str = "net.sourceforge.opencamera") -> tuple[bool, str]:
    """Inspect `dumpsys window` output and report whether the target camera package is focused."""
    for key in ("mCurrentFocus", "mFocusedApp"):
        match = re.search(rf"{key}=[^\r\n]*?([A-Za-z0-9_.$]+/[A-Za-z0-9_.$]+)", output)
        if match:
            window_name = match.group(1)
            pkg = window_name.split("/", 1)[0]
            matched = bool(package_prefix) and (
                pkg == package_prefix or package_prefix in window_name
            )
            return (matched, window_name)
    return (False, "")


def parse_pm_packages(output: str) -> list[str]:
    """Parse `adb shell pm list packages` output into package IDs."""
    packages: list[str] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("package:"):
            line = line[len("package:") :].strip()
        if line:
            packages.append(line)
    return packages


def detect_gcam_packages_from_list(packages: list[str]) -> list[str]:
    """Return installed modded GCam package names ordered by preference."""
    matches: list[str] = []
    for pkg in packages:
        if pkg == "com.google.android.GoogleCamera":
            continue
        if any(pat.search(pkg) for pat in GCAM_PACKAGE_PATTERNS):
            matches.append(pkg)

    def _priority(pkg: str) -> tuple[int, str]:
        low = pkg.lower()
        if pkg == "com.google.android.GoogleCameraEng":
            return (0, low)
        if "mgc" in low:
            return (1, low)
        if "agc" in low:
            return (2, low)
        if "sgcam" in low or "shamim" in low:
            return (3, low)
        return (4, low)

    return sorted(dict.fromkeys(matches), key=_priority)


def parse_resolved_activity(output: str) -> str:
    """Extract `package/activity` from `cmd package resolve-activity --brief` output."""
    for raw in reversed(output.splitlines()):
        line = raw.strip()
        if "/" in line and " " not in line and not line.startswith("priority"):
            return line
    return ""


def resolve_camera_backend(adb_cfg: dict[str, Any]) -> dict[str, Any]:
    """Resolve effective camera backend settings (package, activity, camera_dir, timeout)."""
    app_key = str(adb_cfg.get("camera_app", "gcam_mod")).strip().lower()
    if app_key not in CAMERA_BACKENDS:
        app_key = "gcam_mod"
    base = copy.deepcopy(CAMERA_BACKENDS[app_key])

    package = base["package"]
    activity = base["activity"]
    if app_key == "gcam_mod":
        gcam_pkg = str(adb_cfg.get("gcam_package", "")).strip()
        gcam_act = str(adb_cfg.get("gcam_activity", "")).strip()
        if gcam_pkg:
            package = gcam_pkg
        if gcam_act:
            activity = gcam_act

    custom_pkg = str(adb_cfg.get("custom_package", "")).strip()
    custom_act = str(adb_cfg.get("custom_activity", "")).strip()
    if custom_pkg:
        package = custom_pkg
        activity = custom_act

    configured_dir = str(adb_cfg.get("camera_dir", "")).strip()
    camera_dir = (configured_dir or base["default_camera_dir"]).rstrip("/")

    return {
        "camera_app": app_key,
        "label": base["label"],
        "package": package,
        "activity": activity,
        "fallback_intent": base["fallback_intent"],
        "camera_dir": camera_dir,
        "default_camera_dir": base["default_camera_dir"],
        "has_idle_timeout": bool(base["has_idle_timeout"]),
        "supports_xml_presets": bool(base["supports_xml_presets"]),
    }


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(path: Path) -> dict[str, Any]:
    """Load YAML configuration merged with defaults."""
    if not path.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
    raw_data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw_data, dict):
        raise ValueError(f"Config file {path} must contain a YAML mapping.")
    return _deep_merge(DEFAULT_CONFIG, raw_data)


def sanitize_print_name(filename: str) -> str:
    """Create a Windows-safe directory component from a G-code filename."""
    base = posixpath.basename((filename or "").replace("\\", "/")).strip()
    if not base:
        return "print"
    for suffix in (".gcode", ".bgcode", ".gco"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
            break
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", base)
    cleaned = cleaned.strip("._ ")
    return cleaned[:80] if cleaned else "print"


def parse_pixel_cam_message(line: str) -> tuple[str, dict[str, str]] | None:
    """Parse `PIXEL_CAM <CMD> k=v ...` or `PIXEL_CAM: <CMD> k=v ...` Klipper messages."""
    if not line:
        return None
    match = re.match(r"^\s*(?://\s*)?PIXEL_CAM(?::\s*|\s+)([A-Za-z0-9_]+)(.*)$", line.strip())
    if not match:
        return None
    cmd = match.group(1).upper()
    rest = match.group(2).strip()
    params: dict[str, str] = {}
    if rest:
        for token in rest.split():
            if "=" in token:
                key, value = token.split("=", 1)
                params[key.strip().lower()] = value.strip()
    return cmd, params


def is_hidden_or_pending_file(name: str) -> bool:
    """Return True for Android MediaStore staging (.pending-*), trashed, or hidden files."""
    base = posixpath.basename(name.strip())
    if not base:
        return True
    low = base.lower()
    return base.startswith(".") or ".pending" in low


def has_pending_files(files: set[str]) -> bool:
    """Return True when any MediaStore `.pending-*` staging file exists in a camera directory."""
    return any(posixpath.basename(name.strip()).lower().startswith(".pending") for name in files)


def compute_new_files(
    baseline: set[str],
    current: set[str],
    *,
    include_dng: bool = False,
) -> list[str]:
    """Return sorted newly created non-pending image filenames from a camera directory diff."""
    allowed_exts = IMAGE_EXTENSIONS if include_dng else STILL_EXTENSIONS
    new_items = [
        name
        for name in (current - baseline)
        if not is_hidden_or_pending_file(name) and Path(name).suffix.lower() in allowed_exts
    ]
    return sorted(new_items)


_PORTRAIT_ORIGINAL_RE = re.compile(r"^(.+?)\.PORTRAIT(?:-\d+)?\.ORIGINAL(\.[^.]+)$", re.IGNORECASE)
_PORTRAIT_PROCESSED_RE = re.compile(r"^(.+?)\.PORTRAIT(?:-\d+)?(?:\.COVER)?(\.[^.]+)$", re.IGNORECASE)


def deduplicate_portrait_pairs(filenames: list[str]) -> list[str]:
    """Collapse GCam Portrait pairs (.ORIGINAL + processed/COVER) to one primary still per shot."""
    processed_stems = {
        m.group(1).lower()
        for name in filenames
        if not _PORTRAIT_ORIGINAL_RE.match(name) and (m := _PORTRAIT_PROCESSED_RE.match(name))
    }
    return sorted(
        name
        for name in filenames
        if not ((m := _PORTRAIT_ORIGINAL_RE.match(name)) and m.group(1).lower() in processed_stems)
    )


def verify_pulled_files(expected_names: list[str], frames_dir: Path) -> bool:
    """Confirm every expected file exists locally with non-zero byte size."""
    if not expected_names:
        return False
    for name in expected_names:
        target = frames_dir / name
        if not target.is_file() or target.stat().st_size <= 0:
            return False
    return True


def write_concat_file(frame_paths: list[Path], concat_list_path: Path, fps: int) -> None:
    """Write an FFmpeg concat demuxer file for constant-FPS image assembly."""
    duration = 1.0 / max(fps, 1)
    lines: list[str] = []
    for frame in frame_paths:
        escaped = str(frame.resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
        lines.append(f"duration {duration:.6f}")
    if frame_paths:
        last_escaped = str(frame_paths[-1].resolve()).replace("'", "'\\''")
        lines.append(f"file '{last_escaped}'")
    concat_list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def extract_primary_jpeg(raw: bytes) -> bytes:
    """Losslessly extract the primary JPEG image, stripping MPF APP2 and appended container images."""
    if not raw.startswith(b"\xff\xd8"):
        return raw

    out = bytearray(b"\xff\xd8")
    i = 2
    n = len(raw)

    while i < n:
        if raw[i] != 0xFF:
            return raw
        while i < n and raw[i] == 0xFF:
            i += 1
        if i >= n:
            return raw

        marker = raw[i]
        i += 1

        if marker == 0xD9:  # EOI: end of primary image
            out.extend(b"\xff\xd9")
            return bytes(out)

        if marker in {0x01, 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7}:
            out.extend((0xFF, marker))
            continue

        if i + 2 > n:
            return raw
        seg_len = int.from_bytes(raw[i : i + 2], "big")
        if seg_len < 2 or i + seg_len > n:
            return raw

        seg_data = raw[i + 2 : i + seg_len]

        if marker == 0xDA:  # SOS: copy header + entropy-coded scan until next real marker
            out.extend((0xFF, marker))
            out.extend(raw[i : i + seg_len])
            i += seg_len
            scan_start = i
            while i < n:
                ff = raw.find(b"\xff", i)
                if ff == -1 or ff + 1 >= n:
                    out.extend(raw[scan_start:])
                    out.extend(b"\xff\xd9")
                    return bytes(out)
                nxt = raw[ff + 1]
                if nxt == 0x00 or (0xD0 <= nxt <= 0xD7):
                    i = ff + 2
                    continue
                if nxt == 0xFF:
                    i = ff + 1
                    continue
                out.extend(raw[scan_start:ff])
                i = ff
                break
            continue

        # Strip APP2 MPF directory header (references trailing images we strip)
        if not (marker == 0xE2 and seg_data.startswith(b"MPF\x00")):
            out.extend((0xFF, marker))
            out.extend(raw[i : i + seg_len])

        i += seg_len

    return raw


def prepare_ffmpeg_frames(frame_paths: list[Path], staging_dir: Path) -> tuple[list[Path], bool]:
    """Stage MPF/multi-image JPEGs as clean single-image JPEGs without modifying originals."""
    encode_paths: list[Path] = []
    used_staging = False
    for path in frame_paths:
        if path.suffix.lower() in {".jpg", ".jpeg"}:
            raw = path.read_bytes()
            clean = extract_primary_jpeg(raw)
            if len(clean) < len(raw):
                staging_dir.mkdir(parents=True, exist_ok=True)
                staged_path = staging_dir / path.name
                staged_path.write_bytes(clean)
                encode_paths.append(staged_path)
                used_staging = True
                continue
        encode_paths.append(path)
    return encode_paths, used_staging


def read_jpeg_exif_orientation(image_path: Path) -> int:
    """Read JPEG EXIF Orientation tag (0x0112); returns 1 if absent or unreadable."""
    try:
        from PIL import Image

        with Image.open(image_path) as img:
            exif = img.getexif()
            val = exif.get(0x0112, 1) if exif else 1
            return int(val) if int(val) in range(1, 9) else 1
    except Exception:
        return 1


def exif_orientation_to_ffmpeg_filter(orientation: int) -> str:
    """Map JPEG EXIF Orientation (1..8) to an FFmpeg transpose/flip filter."""
    return {
        1: "",
        2: "hflip",
        3: "hflip,vflip",
        4: "vflip",
        5: "transpose=0",
        6: "transpose=1",
        7: "transpose=3",
        8: "transpose=2",
    }.get(orientation, "")


def build_ffmpeg_command(
    concat_list_path: Path,
    output_mp4: Path,
    *,
    fps: int,
    crf: int,
    preserve_sensor_aspect: bool,
    exif_orientation: int = 1,
    ffmpeg_exe: str = "ffmpeg",
    deflicker: bool = False,
    deflicker_size: int = 5,
) -> list[str]:
    """Build the FFmpeg command to assemble pulled stills into master_4K.mp4."""
    filters: list[str] = []
    orient_filter = exif_orientation_to_ffmpeg_filter(exif_orientation)
    if orient_filter:
        filters.append(orient_filter)

    scale_flags = "flags=lanczos:in_range=full:out_range=tv:out_color_matrix=bt709"
    if preserve_sensor_aspect:
        filters.append(f"scale=trunc(iw/2)*2:trunc(ih/2)*2:{scale_flags}")
    elif exif_orientation in {5, 6, 7, 8}:
        filters.append(f"scale=2160:3840:force_original_aspect_ratio=increase:{scale_flags},crop=2160:3840")
    else:
        filters.append(f"scale=3840:2160:force_original_aspect_ratio=increase:{scale_flags},crop=3840:2160")

    filters.extend(
        [
            "setsar=1",
            "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
            "format=yuv420p",
        ]
    )

    if deflicker:
        window = max(2, int(deflicker_size))
        filters.append(f"deflicker=mode=pm:size={window}")

    vf_filter = ",".join(filters)

    return [
        ffmpeg_exe,
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list_path),
        "-vf",
        vf_filter,
        "-c:v",
        "libx264",
        "-profile:v",
        "high",
        "-level",
        "5.1",
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-color_range",
        "tv",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-r",
        str(fps),
        "-movflags",
        "+faststart",
        str(output_mp4),
    ]


async def run_pre_capture_hook(
    slider_cfg: dict[str, Any],
    payload: dict[str, Any],
    http_session: aiohttp.ClientSession | None = None,
) -> bool:
    """Invoke the optional motorized slider webhook before firing the camera shutter."""
    if not slider_cfg.get("enabled"):
        return True
    webhook_url = str(slider_cfg.get("webhook_url", "")).strip()
    if not webhook_url:
        return True

    timeout_sec = float(slider_cfg.get("timeout_sec", 5.0))
    fail_open = bool(slider_cfg.get("fail_open", True))
    owns_session = http_session is None
    session = http_session or aiohttp.ClientSession()
    try:
        async with session.post(
            webhook_url,
            json=payload,
            timeout=aiohttp.ClientTimeout(total=timeout_sec),
        ) as resp:
            if resp.status >= 400:
                body = await resp.text()
                raise RuntimeError(f"Slider webhook returned HTTP {resp.status}: {body}")
            return True
    except Exception as exc:
        if fail_open:
            LOG.warning("PreCaptureHook failed (fail_open=true, continuing): %s", exc)
            return False
        raise
    finally:
        if owns_session:
            await session.close()


OPENCAMERA_BACKUP_DIRS = (
    "/sdcard/Android/data/net.sourceforge.opencamera/files/backups",
    "/sdcard/Android/data/net.sourceforge.opencamera/files",
)


def _subprocess_creationflags() -> int:
    if sys.platform == "win32":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


def is_wifi_serial(serial: str) -> bool:
    """Return True when an ADB serial targets a TCP/IP host:port endpoint."""
    return bool(serial and ":" in serial)


def parse_adb_devices(output: str) -> list[tuple[str, str]]:
    """Parse `adb devices` stdout into a list of (serial, state) tuples."""
    devices: list[tuple[str, str]] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1]))
    return devices


def parse_android_wifi_ip(output: str) -> str | None:
    """Extract an Android Wi-Fi IPv4 address from `ip route` or `ip addr` output."""
    for pattern in (
        r"\bsrc\s+(\d{1,3}(?:\.\d{1,3}){3})\b",
        r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})(?:/\d+)?\b",
    ):
        for match in re.finditer(pattern, output):
            ip = match.group(1)
            if ip != "127.0.0.1" and not ip.startswith("127."):
                return ip
    return None


def build_headless_oled_off_cmd(serial: str = "", scrcpy_exe: str = "scrcpy") -> list[str]:
    """Build headless scrcpy command that turns the Pixel OLED off while keeping it awake."""
    cmd = [scrcpy_exe]
    if serial.strip():
        cmd.extend(["--serial", serial.strip()])
    cmd.extend(["--no-video", "--no-audio", "--no-window", "--turn-screen-off", "--stay-awake"])
    return cmd


class OledOffController:
    """Manages headless scrcpy --turn-screen-off --stay-awake across daemon & GUI."""

    def __init__(self, scrcpy_exe: str = "scrcpy") -> None:
        self.scrcpy_exe = scrcpy_exe
        self.process: subprocess.Popen[str] | None = None
        self.active = False

    @property
    def is_active(self) -> bool:
        return self.active and self.process is not None and self.process.poll() is None

    def turn_off(self, serial: str = "") -> tuple[bool, str]:
        if self.is_active:
            return (True, "already active")
        exe = shutil.which(self.scrcpy_exe) or (self.scrcpy_exe if Path(self.scrcpy_exe).is_file() else "")
        if not exe:
            return (False, "'scrcpy' not found on PATH")
        cmd = build_headless_oled_off_cmd(serial=serial, scrcpy_exe=exe)
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=_subprocess_creationflags(),
            )
        except Exception as exc:
            return (False, str(exc))
        self.process = proc
        self.active = True
        return (True, "ok")

    def turn_on(self) -> None:
        self.active = False
        proc = self.process
        self.process = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()

    def reassert_off(self, serial: str = "") -> bool:
        """Restart headless scrcpy screen-off if an activity launch woke the panel."""
        if not self.active:
            return False
        self.turn_on()
        ok, _msg = self.turn_off(serial=serial)
        return ok


class AdbController:
    """Async ADB wrapper for camera backends, shutter control, Wi-Fi ADB, health, and DCIM."""

    def __init__(self, adb_cfg: dict[str, Any]) -> None:
        self.executable = str(adb_cfg.get("executable", "adb"))
        self.serial = str(adb_cfg.get("serial", "")).strip()
        self.shutter_mode = str(adb_cfg.get("shutter_mode", "keyevent")).strip().lower()
        self.shutter_keyevent = int(adb_cfg.get("shutter_keyevent", 24))
        self.shutter_tap_xy = str(adb_cfg.get("shutter_tap_xy", "")).strip()
        self.keepalive_keyevent = int(adb_cfg.get("keepalive_keyevent", 59))
        self._apply_backend_cfg(adb_cfg)

    def _apply_backend_cfg(self, adb_cfg: dict[str, Any]) -> None:
        resolved = resolve_camera_backend(adb_cfg)
        self.camera_app: str = resolved["camera_app"]
        self.camera_label: str = resolved["label"]
        self.package_name: str = resolved["package"]
        self.launch_activity: str = resolved["activity"]
        self.fallback_intent: str = resolved["fallback_intent"]
        self.camera_dir: str = resolved["camera_dir"]
        self.has_idle_timeout: bool = resolved["has_idle_timeout"]
        self.supports_xml_presets: bool = resolved["supports_xml_presets"]

    def configure_backend(self, adb_cfg: dict[str, Any]) -> None:
        """Reload camera backend and shutter settings from an updated adb config mapping."""
        self.shutter_mode = str(adb_cfg.get("shutter_mode", "keyevent")).strip().lower()
        self.shutter_keyevent = int(adb_cfg.get("shutter_keyevent", 24))
        self.shutter_tap_xy = str(adb_cfg.get("shutter_tap_xy", "")).strip()
        self.keepalive_keyevent = int(adb_cfg.get("keepalive_keyevent", 59))
        self._apply_backend_cfg(adb_cfg)

    def _base_cmd(self, serial: str | None = None) -> list[str]:
        cmd = [self.executable]
        target = self.serial if serial is None else serial
        if target:
            cmd.extend(["-s", target])
        return cmd

    async def _exec_adb(self, full_args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            *full_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=_subprocess_creationflags(),
        )
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return (
            proc.returncode or 0,
            stdout_b.decode("utf-8", errors="replace"),
            stderr_b.decode("utf-8", errors="replace"),
        )

    async def _run(self, args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
        return await self._exec_adb([*self._base_cmd(), *args], timeout=timeout)

    async def _run_global(self, args: list[str], timeout: float = 15.0) -> tuple[int, str, str]:
        return await self._exec_adb([self.executable, *args], timeout=timeout)

    async def _run_for_serial(self, serial: str, args: list[str], timeout: float = 15.0) -> tuple[int, str, str]:
        return await self._exec_adb([*self._base_cmd(serial), *args], timeout=timeout)

    async def check_device(self, auto_reconnect: bool = True, quiet: bool = False) -> bool:
        """Return True if target ADB device is reachable (auto-reconnecting Wi-Fi serial once)."""
        rc, out, err = await self._run(["get-state"], timeout=8.0)
        if rc == 0 and out.strip() == "device":
            return True

        if auto_reconnect and is_wifi_serial(self.serial):
            if not quiet:
                LOG.info("Attempting Wi-Fi ADB reconnect to %s ...", self.serial)
            await self._run_global(["connect", self.serial], timeout=10.0)
            rc2, out2, err2 = await self._run(["get-state"], timeout=8.0)
            if rc2 == 0 and out2.strip() == "device":
                return True
            err = err2 or err

        log_fn = LOG.debug if quiet else LOG.warning
        log_fn("ADB device check failed (%s): %s", rc, err.strip())
        return False

    async def list_devices(self) -> list[tuple[str, str]]:
        """List attached ADB devices as (serial, state) pairs."""
        rc, out, _err = await self._run_global(["devices"], timeout=10.0)
        if rc != 0:
            return []
        return parse_adb_devices(out)

    async def detect_usb_wifi_ip(self, usb_serial: str) -> str | None:
        """Detect the Pixel's Wi-Fi IPv4 address via an attached USB ADB connection."""
        rc, out, _err = await self._run_for_serial(usb_serial, ["shell", "ip", "route"], timeout=10.0)
        if rc == 0:
            ip = parse_android_wifi_ip(out)
            if ip:
                return ip
        rc2, out2, _err2 = await self._run_for_serial(
            usb_serial, ["shell", "ip", "-f", "inet", "addr", "show", "wlan0"], timeout=10.0
        )
        if rc2 == 0:
            return parse_android_wifi_ip(out2)
        return None

    async def enable_and_connect_wifi(self, port: int = 5555) -> tuple[bool, str]:
        """Switch a USB-connected Pixel to Wi-Fi ADB (`tcpip <port>` + `adb connect`)."""
        devices = await self.list_devices()
        usb_serial = next(
            (serial for serial, state in devices if state == "device" and not is_wifi_serial(serial)),
            None,
        )
        if not usb_serial:
            return (False, "Connect Pixel 7 Pro via USB first (or use Pair Without USB).")

        ip = await self.detect_usb_wifi_ip(usb_serial)
        if not ip:
            return (False, "Could not detect Pixel Wi-Fi IP — verify Wi-Fi is connected.")

        rc_tcp, out_tcp, err_tcp = await self._run_for_serial(usb_serial, ["tcpip", str(port)], timeout=10.0)
        if rc_tcp != 0:
            return (False, (err_tcp or out_tcp).strip() or f"adb tcpip {port} failed")

        await asyncio.sleep(1.5)
        target = f"{ip}:{port}"
        rc_conn, out_conn, err_conn = await self._run_global(["connect", target], timeout=12.0)
        rc_st, out_st, _err_st = await self._run_for_serial(target, ["get-state"], timeout=8.0)
        if rc_st == 0 and out_st.strip() == "device":
            self.serial = target
            return (True, target)

        msg = (err_conn or out_conn).strip() or f"Could not connect to {target} (rc={rc_conn})"
        return (False, msg)

    async def connect_wifi(self, address: str) -> tuple[bool, str]:
        """Connect to a Pixel over Wi-Fi ADB (`ip` or `ip:port`)."""
        target = address.strip()
        if not target:
            return (False, "Enter a Wi-Fi IP:Port address first.")
        if ":" not in target:
            target = f"{target}:5555"

        rc_conn, out_conn, err_conn = await self._run_global(["connect", target], timeout=12.0)
        rc_st, out_st, _err_st = await self._run_for_serial(target, ["get-state"], timeout=8.0)
        if rc_st == 0 and out_st.strip() == "device":
            self.serial = target
            return (True, target)

        msg = (err_conn or out_conn).strip() or f"Failed to connect to {target} (rc={rc_conn})"
        return (False, msg)

    async def disconnect_wifi(self, address: str = "") -> tuple[bool, str]:
        """Disconnect Wi-Fi ADB and return controller serial to USB auto-detect."""
        args = ["disconnect", address.strip()] if address.strip() else ["disconnect"]
        rc, out, err = await self._run_global(args, timeout=10.0)
        self.serial = ""
        msg = (out or err).strip() or "Disconnected Wi-Fi ADB; using USB."
        return (rc == 0, msg)

    async def pair_wireless(
        self,
        pair_address: str,
        pairing_code: str,
        connect_address: str,
    ) -> tuple[bool, str]:
        """Pair with Android 11+ Wireless Debugging without USB, then connect."""
        pair_target = pair_address.strip()
        code = pairing_code.strip()
        conn_target = connect_address.strip()
        if not pair_target or not code or not conn_target:
            return (False, "Pairing IP:Port, 6-digit Pairing Code, and Connect IP:Port are all required.")

        rc_pair, out_pair, err_pair = await self._run_global(["pair", pair_target, code], timeout=20.0)
        combined = f"{out_pair}\n{err_pair}".strip()
        if rc_pair != 0 or ("failed" in combined.lower() and "successfully paired" not in combined.lower()):
            return (False, combined or f"adb pair failed (rc={rc_pair})")

        return await self.connect_wifi(conn_target)

    async def resolve_launcher_activity(self, package: str) -> str:
        """Resolve a package's `pkg/activity` component via Android PackageManager."""
        pkg = package.strip()
        if not pkg:
            return ""
        rc, out, _err = await self._run(
            ["shell", "cmd", "package", "resolve-activity", "--brief", pkg],
            timeout=8.0,
        )
        if rc != 0:
            return ""
        return parse_resolved_activity(out)

    async def detect_installed_gcam(self) -> list[str]:
        """Return installed modded GCam packages found on the connected device."""
        rc, out, _err = await self._run(["shell", "pm", "list", "packages"], timeout=12.0)
        if rc != 0:
            return []
        return detect_gcam_packages_from_list(parse_pm_packages(out))

    async def install_apk(self, apk_path: Path) -> tuple[bool, str, str]:
        """Install a GCam APK via `adb install -r` and detect its package & activity."""
        if not apk_path.is_file():
            return (False, f"APK file not found: {apk_path}", "")
        rc_before, out_before, _ = await self._run(["shell", "pm", "list", "packages"], timeout=12.0)
        before_set = set(parse_pm_packages(out_before)) if rc_before == 0 else set()

        rc, out, err = await self._run(["install", "-r", str(apk_path)], timeout=120.0)
        combined = f"{out}\n{err}".strip()
        if rc != 0 or "Failure" in combined:
            return (False, combined or f"adb install failed (rc={rc})", "")

        rc_after, out_after, _ = await self._run(["shell", "pm", "list", "packages"], timeout=12.0)
        after_list = parse_pm_packages(out_after) if rc_after == 0 else []
        new_pkgs = [p for p in after_list if p not in before_set]

        detected_pkg = ""
        if new_pkgs:
            gcam_new = detect_gcam_packages_from_list(new_pkgs)
            detected_pkg = gcam_new[0] if gcam_new else new_pkgs[0]
        else:
            gcam_all = detect_gcam_packages_from_list(after_list)
            if gcam_all:
                detected_pkg = gcam_all[0]

        activity = await self.resolve_launcher_activity(detected_pkg) if detected_pkg else ""
        return (True, detected_pkg, activity)

    async def launch_camera(self, *, wake_screen: bool = True) -> bool:
        """Bring the configured camera app to the foreground without waking if OLED is off."""
        if wake_screen:
            await self._run(["shell", "input", "keyevent", "KEYCODE_WAKEUP"], timeout=8.0)

        activity = self.launch_activity
        if not activity and self.package_name:
            activity = await self.resolve_launcher_activity(self.package_name)
            if activity:
                self.launch_activity = activity

        if activity:
            rc, out, err = await self._run(["shell", "am", "start", "-n", activity], timeout=10.0)
            combined = f"{out}\n{err}"
            if rc == 0 and "Error:" not in combined and "Exception" not in combined:
                return True

        if self.package_name:
            rc_m, out_m, err_m = await self._run(
                ["shell", "monkey", "-p", self.package_name, "-c", "android.intent.category.LAUNCHER", "1"],
                timeout=10.0,
            )
            if rc_m == 0 and "No activities found" not in f"{out_m}\n{err_m}":
                return True

        if self.fallback_intent:
            rc_f, _out_f, err_f = await self._run(
                ["shell", "am", "start", "-a", self.fallback_intent],
                timeout=10.0,
            )
            if rc_f == 0:
                return True
            LOG.warning("Failed to launch %s via fallback intent: %s", self.camera_label, err_f.strip())
            return False

        LOG.warning("Failed to launch %s (%s).", self.camera_label, self.package_name or "unknown package")
        return False

    async def launch_open_camera(self) -> bool:
        """Compatibility wrapper that wakes the Pixel screen and launches the active camera."""
        return await self.launch_camera(wake_screen=True)

    async def is_camera_focused(self) -> tuple[bool, str]:
        """Check `dumpsys window` without waking the display."""
        rc_win, out_win, _ = await self._run(["shell", "dumpsys", "window"], timeout=8.0)
        if rc_win != 0:
            return (False, "")
        return parse_focused_window(out_win, self.package_name)

    async def send_keepalive_key(self) -> bool:
        """Send a non-destructive modifier keyevent to reset Pixel/GCam inactivity timers."""
        if self.keepalive_keyevent <= 0:
            return True
        rc, _out, _err = await self._run(
            ["shell", "input", "keyevent", str(self.keepalive_keyevent)],
            timeout=8.0,
        )
        return rc == 0

    async def get_device_health(self) -> dict[str, Any]:
        """Collect ADB connectivity, transport, battery level/temp, and active camera focus."""
        health: dict[str, Any] = {
            "connected": False,
            "transport": "Wi-Fi" if is_wifi_serial(self.serial) else "USB",
            "serial": self.serial,
            "camera_app": self.camera_app,
            "camera_label": self.camera_label,
            "camera_package": self.package_name,
            "level": None,
            "temperature_c": None,
            "powered": False,
            "temp_warning": False,
            "camera_focused": False,
            "open_camera_focused": False,
            "focused_window": "",
        }
        try:
            if not await self.check_device(quiet=True):
                return health
            health["connected"] = True
            rc_bat, out_bat, _ = await self._run(["shell", "dumpsys", "battery"], timeout=8.0)
            if rc_bat == 0:
                health.update(parse_dumpsys_battery(out_bat))
            focused, window_name = await self.is_camera_focused()
            health["camera_focused"] = focused
            health["open_camera_focused"] = focused
            health["focused_window"] = window_name
        except FileNotFoundError:
            LOG.debug("ADB executable '%s' not found during health check.", self.executable)
        except Exception as exc:
            LOG.debug("ADB health check error: %s", exc)
        return health

    async def trigger_shutter(self) -> bool:
        """Trigger camera shutter via Android volume keyevent or screen tap fallback."""
        if self.shutter_mode == "tap" and self.shutter_tap_xy:
            parts = [p.strip() for p in self.shutter_tap_xy.replace("x", ",").split(",") if p.strip()]
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                rc, _out, err = await self._run(
                    ["shell", "input", "tap", parts[0], parts[1]],
                    timeout=8.0,
                )
                if rc != 0:
                    LOG.warning("ADB tap shutter failed: %s", err.strip())
                    return False
                return True

        rc, _out, err = await self._run(
            ["shell", "input", "keyevent", str(self.shutter_keyevent)],
            timeout=8.0,
        )
        if rc != 0:
            LOG.warning("ADB shutter failed: %s", err.strip())
            return False
        return True

    async def wait_for_new_frames(
        self,
        baseline: set[str],
        *,
        expected_new: int = 1,
        timeout_sec: float = 18.0,
        pending_grace_sec: float = 15.0,
        poll_sec: float = 0.4,
        deduplicate_portrait: bool = True,
    ) -> list[str]:
        """Poll camera_dir until expected non-pending stills finish committing."""
        start = time.monotonic()
        base_deadline = start + max(0.0, timeout_sec)
        max_deadline = base_deadline + max(0.0, pending_grace_sec)
        logged_pending = False
        latest: list[str] = []
        while True:
            files = await self.list_camera_files()
            latest = compute_new_files(baseline, files)
            logical = deduplicate_portrait_pairs(latest) if deduplicate_portrait else latest
            pending = has_pending_files(files)
            if pending and not logged_pending and (time.monotonic() - start) >= 3.0:
                LOG.info("Photo is still processing on phone (HDR+/Portrait)... waiting to finish.")
                logged_pending = True
            if len(logical) >= expected_new and not pending:
                return latest
            now = time.monotonic()
            if now >= max_deadline or (now >= base_deadline and not pending):
                return latest
            await asyncio.sleep(poll_sec)

    async def capture_sequential_frames(
        self,
        count: int = 2,
        *,
        timeout_sec: float = 18.0,
        pending_grace_sec: float = 15.0,
        inter_shot_delay_sec: float = 1.0,
        poll_sec: float = 0.4,
        on_frame_captured: Callable[[int, int, str], None] | None = None,
    ) -> tuple[list[str], list[str]]:
        """Trigger and wait for `count` shots sequentially so slow Portrait/HDR+ modes never drop shutter 2.

        Returns `(primary_frames, all_raw_new_files)`.
        """
        primary_frames: list[str] = []
        all_raw_new: list[str] = []
        for idx in range(1, max(1, count) + 1):
            baseline = await self.list_camera_files()
            if not await self.trigger_shutter():
                break
            raw_new = await self.wait_for_new_frames(
                baseline,
                expected_new=1,
                timeout_sec=timeout_sec,
                pending_grace_sec=pending_grace_sec,
                poll_sec=poll_sec,
            )
            all_raw_new.extend(raw_new)
            primary = deduplicate_portrait_pairs(raw_new)
            if not primary:
                break
            primary_frames.append(primary[-1])
            if on_frame_captured is not None:
                on_frame_captured(idx, count, primary[-1])
            if idx < count and inter_shot_delay_sec > 0:
                await asyncio.sleep(inter_shot_delay_sec)
        return (primary_frames, list(dict.fromkeys(all_raw_new)))

    async def wait_for_pending_flush(
        self,
        *,
        timeout_sec: float = 15.0,
        poll_sec: float = 0.5,
    ) -> set[str]:
        """Wait for Android MediaStore `.pending-*` HDR+ staging files to finish writing."""
        deadline = time.monotonic() + max(0.0, timeout_sec)
        while True:
            files = await self.list_camera_files()
            if not has_pending_files(files):
                return files
            if time.monotonic() >= deadline:
                LOG.warning("Timed out waiting for pending HDR+ camera files to flush.")
                return files
            await asyncio.sleep(poll_sec)

    async def rescan_media_dir(self) -> None:
        """Best-effort MediaStore refresh so deleted stills leave no ghost gallery entries."""
        rc, _out, _err = await self._run(
            [
                "shell",
                "content",
                "call",
                "--uri",
                "content://media/external",
                "--method",
                "scan_volume",
                "--arg",
                "external_primary",
            ],
            timeout=10.0,
        )
        if rc != 0:
            await self._run(
                [
                    "shell",
                    "am",
                    "broadcast",
                    "-a",
                    "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                    "-d",
                    f"file://{self.camera_dir}",
                ],
                timeout=8.0,
            )

    async def list_camera_files(self) -> set[str]:
        """List filenames (including hidden `.pending-*` staging files) in camera_dir."""
        rc, out, err = await self._run(
            ["shell", "ls", "-1a", self.camera_dir],
            timeout=15.0,
        )
        if rc != 0:
            if "No such file or directory" in err or "No such file or directory" in out:
                return set()
            LOG.warning("Failed to list %s: %s", self.camera_dir, err.strip())
            return set()
        return {line.strip() for line in out.splitlines() if line.strip() not in {"", ".", ".."}}

    async def pull_single_file(self, remote_name: str, local_path: Path) -> bool:
        """Pull a single file from camera_dir to local_path."""
        local_path.parent.mkdir(parents=True, exist_ok=True)
        remote = posixpath.join(self.camera_dir, remote_name)
        rc, _out, err = await self._run(["pull", remote, str(local_path)], timeout=30.0)
        if rc != 0:
            LOG.warning("ADB single pull failed for %s: %s", remote, err.strip())
            return False
        return local_path.is_file() and local_path.stat().st_size > 0

    async def pull_files(self, filenames: list[str], dest_dir: Path) -> None:
        """Pull each specified filename from camera_dir into dest_dir."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in filenames:
            await self.pull_single_file(name, dest_dir / name)

    async def delete_remote_files(self, filenames: list[str]) -> None:
        """Delete verified files from camera_dir on the phone."""
        for name in filenames:
            remote = posixpath.join(self.camera_dir, name)
            rc, _out, err = await self._run(["shell", "rm", "-f", remote], timeout=15.0)
            if rc != 0:
                LOG.warning("ADB delete failed for %s: %s", remote, err.strip())

    async def list_opencamera_presets(self) -> list[tuple[str, str]]:
        """List Open Camera XML settings files stored on the Pixel."""
        found: list[tuple[str, str]] = []
        seen_names: set[str] = set()
        for remote_dir in OPENCAMERA_BACKUP_DIRS:
            rc, out, _err = await self._run(["shell", "ls", "-1", remote_dir], timeout=10.0)
            if rc != 0:
                continue
            for line in out.splitlines():
                name = line.strip()
                if name.lower().endswith(".xml") and name not in seen_names:
                    seen_names.add(name)
                    found.append((posixpath.join(remote_dir, name), name))
        return sorted(found, key=lambda item: item[1].lower())

    async def pull_opencamera_preset(self, remote_full_path: str, local_dest: Path) -> bool:
        """Pull an Open Camera settings XML file from the Pixel."""
        local_dest.parent.mkdir(parents=True, exist_ok=True)
        rc, _out, err = await self._run(["pull", remote_full_path, str(local_dest)], timeout=20.0)
        if rc != 0:
            LOG.warning("Failed to pull XML preset %s: %s", remote_full_path, err.strip())
            return False
        return local_dest.is_file()

    async def push_opencamera_preset(
        self,
        local_src: Path,
        remote_filename: str | None = None,
    ) -> tuple[bool, str]:
        """Push a local Open Camera XML preset onto the Pixel's backups folder."""
        target_dir = OPENCAMERA_BACKUP_DIRS[0]
        target_name = remote_filename or local_src.name
        remote_path = posixpath.join(target_dir, target_name)
        await self._run(["shell", "mkdir", "-p", target_dir], timeout=10.0)
        rc, out, err = await self._run(["push", str(local_src), remote_path], timeout=20.0)
        if rc != 0:
            msg = (err or out).strip()
            LOG.warning("Failed to push XML preset to %s: %s", remote_path, msg)
            return False, msg
        return True, remote_path


class TimelapseDaemon:
    """Orchestrates Moonraker WebSocket events, ADB capture, offload, and FFmpeg."""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        adb: AdbController | None = None,
        http_session: aiohttp.ClientSession | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        oled_controller: OledOffController | None = None,
    ) -> None:
        self.config = config
        self.adb = adb or AdbController(config["adb"])
        self._external_session = http_session
        self.http_session: aiohttp.ClientSession | None = http_session
        self.on_event = on_event
        self._external_oled = oled_controller
        self.oled = oled_controller

        self.stop_event = asyncio.Event()
        self._rpc_id = 1
        self._snap_lock = asyncio.Lock()

        # Session state
        self.session_active = False
        self._saw_printing_in_session = False
        self.session_baseline: set[str] = set()
        self.print_filename = "print"
        self.mode = "layer"
        self.interval_sec = 15
        self.snap_count = 0
        self._last_camera_activity_ts = time.monotonic()
        self._interval_task: asyncio.Task[None] | None = None
        self._finish_task: asyncio.Task[None] | None = None
        self._keepalive_task: asyncio.Task[None] | None = None

    def _emit(self, event_type: str, data: dict[str, Any]) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event_type, data)
        except Exception as exc:
            LOG.debug("Event callback error (%s): %s", event_type, exc)

    @property
    def moonraker_http_base(self) -> str:
        mr = self.config["moonraker"]
        return f"http://{mr['host']}:{mr['port']}"

    @property
    def moonraker_ws_url(self) -> str:
        mr = self.config["moonraker"]
        return f"ws://{mr['host']}:{mr['port']}/websocket"

    @property
    def pid_file(self) -> Path:
        return expand_path(self.config["runtime"]["pid_file"])

    @property
    def stop_file(self) -> Path:
        return expand_path(self.config["runtime"]["stop_file"])

    async def _send_gcode_script(self, gcode_script: str, timeout: float = 4.0) -> bool:
        """Best-effort G-code script execution via Moonraker HTTP."""
        url = f"{self.moonraker_http_base}/printer/gcode/script"
        owns_session = self.http_session is None
        session = self.http_session or aiohttp.ClientSession()
        try:
            async with session.post(
                url,
                json={"script": gcode_script},
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status >= 400:
                    LOG.warning("Moonraker script '%s' returned HTTP %s", gcode_script, resp.status)
                    return False
                return True
        except Exception as exc:
            LOG.warning("Could not send Klipper script '%s' (non-fatal): %s", gcode_script, exc)
            return False
        finally:
            if owns_session:
                await session.close()

    async def apply_klipper_config(self, gcode_script: str, timeout: float = 4.0) -> bool:
        """Apply a PIXEL_TIMELAPSE_CONFIG G-code script via Moonraker HTTP."""
        ok = await self._send_gcode_script(gcode_script, timeout=timeout)
        if ok:
            LOG.info("Applied Klipper config: %s", gcode_script)
        return ok

    async def send_klipper_enabled(self, enabled: int, timeout: float = 4.0) -> None:
        """Best-effort toggle of PIXEL_TIMELAPSE_CONFIG ENABLED=1/0 via Moonraker HTTP."""
        if not self.config["moonraker"].get("auto_toggle_klipper_enabled", True):
            return
        if self.http_session is None:
            return
        ok = await self._send_gcode_script(f"PIXEL_TIMELAPSE_CONFIG ENABLED={enabled}", timeout=timeout)
        if ok:
            LOG.info("Klipper PIXEL_TIMELAPSE_CONFIG ENABLED=%s applied.", enabled)
            self._emit("klipper_enabled", {"enabled": enabled})

    async def start_session(self, mode: str | None = None, interval_sec: int | None = None) -> None:
        """Initialize a new timelapse capture session."""
        if self.session_active:
            return
        self.session_active = True
        self._saw_printing_in_session = False
        self.snap_count = 0
        if mode:
            self.mode = mode.lower()
        if interval_sec is not None:
            self.interval_sec = max(1, int(interval_sec))

        try:
            self.session_baseline = await self.adb.list_camera_files()
        except Exception as exc:
            LOG.warning("Could not snapshot baseline camera files: %s", exc)
            self.session_baseline = set()

        LOG.info(
            "Session started (print=%s, mode=%s, baseline_files=%d).",
            self.print_filename,
            self.mode,
            len(self.session_baseline),
        )
        self._emit(
            "session_started",
            {
                "print_name": self.print_filename,
                "mode": self.mode,
                "baseline_count": len(self.session_baseline),
            },
        )
        if self.mode == "interval":
            self._start_interval_loop()

    def _start_interval_loop(self) -> None:
        self._cancel_interval_loop()

        async def _loop() -> None:
            while self.session_active and not self.stop_event.is_set() and self.mode == "interval":
                await asyncio.sleep(self.interval_sec)
                if self.session_active and self.mode == "interval":
                    await self.handle_snap({"source": "interval"})

        self._interval_task = asyncio.create_task(_loop())

    def _cancel_interval_loop(self) -> None:
        if self._interval_task and not self._interval_task.done():
            self._interval_task.cancel()
        self._interval_task = None

    async def _ensure_camera_active(self, *, allow_relaunch: bool = True) -> bool:
        """Verify target camera is focused; relaunch screen-off-safely if it closed."""
        focused, window_name = await self.adb.is_camera_focused()
        if focused:
            self._last_camera_activity_ts = time.monotonic()
            return True
        if not allow_relaunch:
            return False

        oled_active = self.oled is not None and self.oled.is_active
        launched = await self.adb.launch_camera(wake_screen=not oled_active)
        if launched:
            if oled_active and self.oled is not None:
                self.oled.reassert_off(serial=self.adb.serial)
            warmup = float(self.config["adb"].get("relaunch_warmup_sec", 1.5))
            if warmup > 0:
                await asyncio.sleep(warmup)
            self._last_camera_activity_ts = time.monotonic()
            LOG.warning(
                "Camera app was not active (was: %s); relaunched %s.",
                window_name or "unknown",
                getattr(self.adb, "camera_label", "camera"),
            )
            self._emit(
                "camera_relaunched",
                {
                    "previous_window": window_name,
                    "camera_app": getattr(self.adb, "camera_app", ""),
                },
            )
            return True
        return False

    async def _camera_keepalive_loop(self) -> None:
        """Keep Pixel/GCam active during idle waits and slow layers without waking OLED."""
        interval = max(10.0, float(self.config["adb"].get("keepalive_interval_sec", 45.0)))
        while not self.stop_event.is_set():
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass
            if self.stop_event.is_set():
                break
            try:
                focused, _win = await self.adb.is_camera_focused()
                if focused:
                    if int(self.config["adb"].get("keepalive_keyevent", 59)) > 0:
                        await self.adb.send_keepalive_key()
                    self._last_camera_activity_ts = time.monotonic()
                else:
                    await self._ensure_camera_active(allow_relaunch=True)
            except Exception as exc:
                LOG.debug("Camera keep-alive iteration error: %s", exc)

    async def handle_snap(self, params: dict[str, str]) -> None:
        """Run PreCaptureHook strictly before firing ADB shutter."""
        if not self.session_active:
            await self.start_session()

        async with self._snap_lock:
            self.snap_count += 1
            payload = {
                "snap_index": self.snap_count,
                "print_name": sanitize_print_name(self.print_filename),
                **params,
            }
            await run_pre_capture_hook(
                self.config["slider"],
                payload,
                http_session=self.http_session,
            )
            if getattr(self.adb, "has_idle_timeout", False) and (time.monotonic() - self._last_camera_activity_ts) > 90.0:
                await self._ensure_camera_active(allow_relaunch=True)
            await self.adb.trigger_shutter()
            self._last_camera_activity_ts = time.monotonic()
            LOG.info("Captured frame #%d (%s).", self.snap_count, params)
            self._emit(
                "snap",
                {
                    "snap_count": self.snap_count,
                    "layer": params.get("layer", ""),
                    "timestamp": time.time(),
                },
            )

    async def finish_session(self, reason: str = "end") -> Path | None:
        """Pull new session frames, verify integrity, optionally clean phone, and encode 4K."""
        if not self.session_active:
            return None

        self.session_active = False
        self._saw_printing_in_session = False
        self._cancel_interval_loop()
        LOG.info("Finishing session (reason=%s, snaps=%d)...", reason, self.snap_count)
        self._emit("session_finishing", {"reason": reason, "snap_count": self.snap_count})

        grace = float(self.config["adb"].get("post_end_grace_sec", 5.0))
        if grace > 0:
            await asyncio.sleep(grace)

        flush_timeout = float(self.config["adb"].get("pending_flush_timeout_sec", 15.0))
        current_files: set[str] | None = None
        if isinstance(self.adb, AdbController) or "wait_for_pending_flush" in getattr(self.adb, "__dict__", {}):
            maybe_files = await self.adb.wait_for_pending_flush(timeout_sec=flush_timeout)
            if isinstance(maybe_files, set):
                current_files = maybe_files
        if current_files is None:
            current_files = await self.adb.list_camera_files()
        raw_new_files = compute_new_files(self.session_baseline, current_files)
        new_files = deduplicate_portrait_pairs(raw_new_files)
        if not new_files:
            LOG.warning("No new camera stills found in %s.", self.adb.camera_dir)
            return None

        stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
        safe_name = sanitize_print_name(self.print_filename)
        base_dir = expand_path(self.config["output"]["base_dir"])
        session_dir = base_dir / f"{stamp}_{safe_name}"
        frames_dir = session_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)

        LOG.info("Pulling %d frame(s) to %s ...", len(new_files), frames_dir)
        await self.adb.pull_files(new_files, frames_dir)

        verified = verify_pulled_files(new_files, frames_dir)
        if verified and self.config["adb"].get("delete_after_pull", True):
            LOG.info("Verified %d pulled frame(s); cleaning up phone DCIM...", len(new_files))
            await self.adb.delete_remote_files(raw_new_files)
            if hasattr(self.adb, "rescan_media_dir"):
                await self.adb.rescan_media_dir()
        elif not verified:
            LOG.error(
                "Pull verification failed for %s; skipping remote delete to preserve originals.",
                frames_dir,
            )
            return None

        if not self.config["output"].get("encode_video", True):
            self._emit(
                "session_finished",
                {
                    "output_mp4": None,
                    "frames_count": len(new_files),
                    "session_dir": str(session_dir),
                },
            )
            return session_dir

        frame_paths = [frames_dir / name for name in new_files]
        concat_path = session_dir / "frames.txt"
        fps = int(self.config["output"].get("fps", 30))
        crf = int(self.config["output"].get("crf", 15))
        preserve_aspect = bool(self.config["output"].get("preserve_sensor_aspect", False))
        deflicker = bool(self.config["output"].get("deflicker", False))
        deflicker_size = int(self.config["output"].get("deflicker_size", 5))
        ffmpeg_exe = str(self.config["output"].get("ffmpeg_executable", "ffmpeg"))
        output_mp4 = session_dir / "master_4K.mp4"

        orientation = read_jpeg_exif_orientation(frame_paths[0])
        staging_dir = session_dir / "_ffmpeg_clean"
        encode_paths, used_staging = prepare_ffmpeg_frames(frame_paths, staging_dir)
        if used_staging:
            LOG.info("Stripped embedded MPF/container metadata for FFmpeg encode.")
        write_concat_file(encode_paths, concat_path, fps=fps)
        cmd = build_ffmpeg_command(
            concat_path,
            output_mp4,
            fps=fps,
            crf=crf,
            preserve_sensor_aspect=preserve_aspect,
            exif_orientation=orientation,
            ffmpeg_exe=ffmpeg_exe,
            deflicker=deflicker,
            deflicker_size=deflicker_size,
        )
        LOG.info("Encoding %s ...", output_mp4)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=_subprocess_creationflags(),
            )
            _out_b, err_b = await proc.communicate()
            if proc.returncode != 0:
                LOG.error("FFmpeg failed (%s): %s", proc.returncode, err_b.decode("utf-8", errors="replace"))
                return None
            LOG.info("Timelapse ready: %s", output_mp4)
            self._emit(
                "session_finished",
                {
                    "output_mp4": str(output_mp4),
                    "frames_count": len(new_files),
                    "session_dir": str(session_dir),
                },
            )
            return output_mp4
        except FileNotFoundError:
            LOG.error("FFmpeg executable '%s' not found; frames saved in %s.", ffmpeg_exe, frames_dir)
            return None
        finally:
            if used_staging:
                shutil.rmtree(staging_dir, ignore_errors=True)

    def _schedule_finish(self, reason: str) -> None:
        """Run finish_session in a dedicated task so ws_task cancellation cannot abort it."""
        if not self.session_active:
            return
        if self._finish_task is None or self._finish_task.done():
            self._finish_task = asyncio.create_task(self.finish_session(reason=reason))

    async def await_pending_finish(self) -> None:
        """Wait for any active frame pull / FFmpeg encode task to complete."""
        if self._finish_task and not self._finish_task.done():
            LOG.info("Waiting for in-progress frame pull and 4K encode to finish before exiting...")
            await self._finish_task

    async def handle_pixel_cam_line(self, line: str) -> None:
        """Dispatch a parsed PIXEL_CAM G-code response line."""
        parsed = parse_pixel_cam_message(line)
        if not parsed:
            return
        cmd, params = parsed
        if cmd == "CONFIG":
            if "mode" in params:
                self.mode = params["mode"].lower()
            if "interval_sec" in params:
                self.interval_sec = max(1, int(float(params["interval_sec"])))
            if self.session_active and self.mode == "interval":
                self._start_interval_loop()
            elif self.mode != "interval":
                self._cancel_interval_loop()
        elif cmd == "START":
            interval = int(float(params["interval_sec"])) if "interval_sec" in params else None
            await self.start_session(mode=params.get("mode"), interval_sec=interval)
        elif cmd == "SNAP":
            await self.handle_snap(params)
        elif cmd == "END":
            self._schedule_finish(reason="macro_end")

    async def handle_print_stats(self, print_stats: dict[str, Any]) -> None:
        """Track filename and handle print cancellation/error fallbacks."""
        filename = print_stats.get("filename")
        if isinstance(filename, str) and filename.strip():
            self.print_filename = filename.strip()

        state = str(print_stats.get("state", "")).lower()
        if state or filename:
            self._emit("print_stats", {"state": state, "filename": self.print_filename})
        if self.session_active:
            if state == "printing":
                self._saw_printing_in_session = True
            elif state in {"cancelled", "error"}:
                self._schedule_finish(reason=f"print_{state}")
            elif state in {"standby", "complete"} and (self._saw_printing_in_session or self.snap_count > 0):
                self._schedule_finish(reason=f"print_{state}")

    async def _handle_ws_payload(self, raw_message: str) -> None:
        try:
            data = json.loads(raw_message)
        except json.JSONDecodeError:
            return

        method = data.get("method")
        params = data.get("params") or []

        if method == "notify_gcode_response" and params:
            await self.handle_pixel_cam_line(str(params[0]))
        elif method == "notify_status_update" and params and isinstance(params[0], dict):
            print_stats = params[0].get("print_stats")
            if isinstance(print_stats, dict):
                await self.handle_print_stats(print_stats)
        elif "result" in data and isinstance(data["result"], dict):
            status = data["result"].get("status")
            if isinstance(status, dict) and isinstance(status.get("print_stats"), dict):
                await self.handle_print_stats(status["print_stats"])

    async def _moonraker_loop(self) -> None:
        mr = self.config["moonraker"]
        backoff = float(mr.get("reconnect_min_sec", 2))
        max_backoff = float(mr.get("reconnect_max_sec", 15))

        while not self.stop_event.is_set():
            try:
                LOG.info("Connecting to Moonraker WebSocket at %s ...", self.moonraker_ws_url)
                async with websockets.connect(self.moonraker_ws_url, ping_interval=20, ping_timeout=20) as ws:
                    backoff = float(mr.get("reconnect_min_sec", 2))
                    LOG.info("Connected to Moonraker. Ready for prints.")
                    self._emit("moonraker_status", {"connected": True})
                    await self.send_klipper_enabled(1)

                    sub_req = {
                        "jsonrpc": "2.0",
                        "method": "printer.objects.subscribe",
                        "params": {"objects": {"print_stats": ["state", "filename"]}},
                        "id": self._rpc_id,
                    }
                    self._rpc_id += 1
                    await ws.send(json.dumps(sub_req))

                    while not self.stop_event.is_set():
                        try:
                            msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        await self._handle_ws_payload(str(msg))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._emit("moonraker_status", {"connected": False})
                if self.stop_event.is_set():
                    break
                LOG.warning("Moonraker WebSocket disconnected: %s (retrying in %.0fs)", exc, backoff)
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 1.5, max_backoff)

    async def watch_stop_file(self, poll_sec: float = 0.5) -> None:
        """Poll for the stop sentinel file written by Stop-Timelapse.bat."""
        while not self.stop_event.is_set():
            if self.stop_file.exists():
                LOG.info("Stop signal detected (%s). Shutting down...", self.stop_file)
                self.stop_event.set()
                break
            await asyncio.sleep(poll_sec)

    def _write_runtime_files(self) -> None:
        self.pid_file.parent.mkdir(parents=True, exist_ok=True)
        if self.stop_file.exists():
            self.stop_file.unlink(missing_ok=True)
        self.pid_file.write_text(str(os.getpid()), encoding="utf-8")

    def _cleanup_runtime_files(self) -> None:
        self.pid_file.unlink(missing_ok=True)
        self.stop_file.unlink(missing_ok=True)

    async def run(self) -> None:
        """Run the daemon until stopped via Ctrl+C, signal, or stop sentinel."""
        owns_session = self._external_session is None
        if owns_session:
            self.http_session = aiohttp.ClientSession()

        owns_oled = False
        if self._external_oled is None and self.config["adb"].get("auto_off_oled", False):
            self.oled = OledOffController()
            ok_oled, msg_oled = self.oled.turn_off(serial=self.adb.serial)
            if ok_oled:
                owns_oled = True
                LOG.info("Pixel OLED turned OFF (headless scrcpy stay-awake mode).")
            else:
                LOG.warning("Could not turn Pixel OLED off automatically: %s", msg_oled)

        self._write_runtime_files()
        adb_ok = await self.adb.check_device()
        if not adb_ok:
            LOG.warning("No authorized ADB device detected yet. Waiting anyway (plug in Pixel 7 Pro).")

        ws_task = asyncio.create_task(self._moonraker_loop())
        stop_watch_task = asyncio.create_task(self.watch_stop_file())
        if getattr(self.adb, "has_idle_timeout", False) and self.config["adb"].get("keepalive_enabled", True):
            self._keepalive_task = asyncio.create_task(self._camera_keepalive_loop())

        try:
            await self.stop_event.wait()
        finally:
            self._cancel_interval_loop()
            if self._keepalive_task and not self._keepalive_task.done():
                self._keepalive_task.cancel()
            tasks_to_wait: list[asyncio.Task[Any]] = [ws_task, stop_watch_task]
            if self._keepalive_task is not None:
                tasks_to_wait.append(self._keepalive_task)
            ws_task.cancel()
            stop_watch_task.cancel()
            await asyncio.gather(*tasks_to_wait, return_exceptions=True)
            self._keepalive_task = None
            await self.send_klipper_enabled(0, timeout=3.0)
            if self.session_active and self.snap_count > 0:
                self._schedule_finish(reason="manual_stop")
            await self.await_pending_finish()
            if owns_oled and self.oled is not None:
                self.oled.turn_on()
            self._cleanup_runtime_files()
            if owns_session and self.http_session is not None:
                await self.http_session.close()


def _install_signal_handlers(daemon: TimelapseDaemon) -> None:
    def _handle_signal(_signum: int, _frame: Any) -> None:
        daemon.stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_signal)
            except (ValueError, OSError):
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Voron 2.4 Pixel 7 Pro Timelapse Daemon")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).with_name("config.yaml"),
        help="Path to YAML config file (defaults to config.yaml alongside script).",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    config = load_config(args.config)
    daemon = TimelapseDaemon(config)
    _install_signal_handlers(daemon)

    try:
        asyncio.run(daemon.run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
