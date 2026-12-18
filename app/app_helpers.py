"""Shared EXIF, profile template, Klipper G-code, and ADB health helpers for the GUI."""

from __future__ import annotations

import copy
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

APP_VERSION = "1.0.0"
GITHUB_REPO = "fixing-what-works/3d-printer-timelapse-studio"
GITHUB_LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases"

import yaml
from PIL import Image, ImageStat

DAEMON_DIR = Path(__file__).resolve().parents[1] / "daemon"
if str(DAEMON_DIR) not in sys.path:
    sys.path.insert(0, str(DAEMON_DIR))

from pixel_timelapse import (  # noqa: E402, F401
    CAMERA_BACKENDS,
    build_headless_oled_off_cmd,
    parse_dumpsys_battery,
    parse_focused_window,
)

EXIF_IFD_TAG = 0x8769
TAG_MAKE = 0x010F
TAG_MODEL = 0x0110
TAG_SOFTWARE = 0x0131
TAG_EXPOSURE_TIME = 0x829A
TAG_F_NUMBER = 0x829D
TAG_EXPOSURE_PROGRAM = 0x8822
TAG_ISO = 0x8827
TAG_SUBJECT_DISTANCE = 0x9206
TAG_FOCAL_LENGTH = 0x920A
TAG_EXPOSURE_MODE = 0xA402
TAG_WHITE_BALANCE = 0xA403

DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "GCam HDR+ Pro (Layer Park)": {
        "mode": "layer",
        "park": 1,
        "park_x": 240.0,
        "park_y": 240.0,
        "retract": 0.8,
        "z_hop": 0.4,
        "dwell_ms": 1000,
        "layer_skip": 1,
        "interval_sec": 15,
        "preserve_sensor_aspect": False,
        "fps": 30,
        "crf": 15,
        "delete_after_pull": True,
        "deflicker": False,
    },
    "Layer Park (Clean — Default)": {
        "mode": "layer",
        "park": 1,
        "park_x": 240.0,
        "park_y": 240.0,
        "retract": 0.8,
        "z_hop": 0.4,
        "dwell_ms": 800,
        "layer_skip": 1,
        "interval_sec": 15,
        "preserve_sensor_aspect": False,
        "fps": 30,
        "crf": 15,
        "delete_after_pull": True,
    },
    "No Park (PETG / TPU)": {
        "mode": "layer",
        "park": 0,
        "park_x": 240.0,
        "park_y": 240.0,
        "retract": 0.8,
        "z_hop": 0.4,
        "dwell_ms": 800,
        "layer_skip": 1,
        "interval_sec": 15,
        "preserve_sensor_aspect": False,
        "fps": 30,
        "crf": 15,
        "delete_after_pull": True,
    },
    "Tall Print (Every 2nd Layer)": {
        "mode": "layer",
        "park": 1,
        "park_x": 240.0,
        "park_y": 240.0,
        "retract": 0.8,
        "z_hop": 0.4,
        "dwell_ms": 800,
        "layer_skip": 2,
        "interval_sec": 15,
        "preserve_sensor_aspect": False,
        "fps": 30,
        "crf": 15,
        "delete_after_pull": True,
    },
    "Fast Draft (Interval 15s)": {
        "mode": "interval",
        "park": 0,
        "park_x": 240.0,
        "park_y": 240.0,
        "retract": 0.8,
        "z_hop": 0.4,
        "dwell_ms": 800,
        "layer_skip": 1,
        "interval_sec": 15,
        "preserve_sensor_aspect": False,
        "fps": 30,
        "crf": 15,
        "delete_after_pull": True,
    },
}


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, tuple) and len(value) == 2 and value[1]:
        return float(value[0]) / float(value[1])
    try:
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _format_exposure(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return "—"
    if seconds < 1.0:
        denom = round(1.0 / seconds)
        if denom >= 2:
            return f"1/{denom}s"
    return f"{seconds:.2f}s"


def extract_exif_summary(image_path: Path) -> dict[str, Any]:
    """Read resolution, orientation, camera exposure/WB EXIF fields, and RGB stats."""
    with Image.open(image_path) as img:
        width, height = img.size
        exif = img.getexif()
        exif_ifd = exif.get_ifd(EXIF_IFD_TAG) if exif else {}
        sample = img.convert("RGB")
        sample.thumbnail((160, 120))
        r_mean, g_mean, b_mean = ImageStat.Stat(sample).mean

    make = str(exif.get(TAG_MAKE, "") if exif else "").rstrip("\x00 ").strip()
    model = str(exif.get(TAG_MODEL, "") if exif else "").rstrip("\x00 ").strip()
    software = str(exif.get(TAG_SOFTWARE, "") if exif else "").rstrip("\x00 ").strip()
    r_g_ratio = round(r_mean / max(g_mean, 1.0), 4)
    b_g_ratio = round(b_mean / max(g_mean, 1.0), 4)
    mean_luma = round(0.299 * r_mean + 0.587 * g_mean + 0.114 * b_mean, 1)

    orientation = int(exif.get(0x0112, 1)) if exif else 1
    if orientation in {5, 6, 7, 8}:
        width, height = height, width
    orientation_label = {
        1: "Landscape",
        3: "Landscape 180°",
        6: "Portrait 90°",
        8: "Portrait 270°",
    }.get(orientation, f"EXIF {orientation}")

    iso_raw = exif_ifd.get(TAG_ISO) or (exif.get(TAG_ISO) if exif else None)
    if isinstance(iso_raw, (list, tuple)) and iso_raw:
        iso_raw = iso_raw[0]
    iso: int | None = None
    if iso_raw is not None:
        try:
            iso = int(iso_raw)
        except (TypeError, ValueError):
            iso = None

    exposure_sec = _to_float(exif_ifd.get(TAG_EXPOSURE_TIME) or (exif.get(TAG_EXPOSURE_TIME) if exif else None))
    f_number = _to_float(exif_ifd.get(TAG_F_NUMBER) or (exif.get(TAG_F_NUMBER) if exif else None))
    focal_length_mm = _to_float(exif_ifd.get(TAG_FOCAL_LENGTH) or (exif.get(TAG_FOCAL_LENGTH) if exif else None))
    subj_dist_raw = _to_float(exif_ifd.get(TAG_SUBJECT_DISTANCE) or (exif.get(TAG_SUBJECT_DISTANCE) if exif else None))
    subject_distance_m = round(subj_dist_raw, 3) if subj_dist_raw is not None and subj_dist_raw > 0 else None

    exp_prog_raw = exif_ifd.get(TAG_EXPOSURE_PROGRAM)
    if exp_prog_raw is None and exif:
        exp_prog_raw = exif.get(TAG_EXPOSURE_PROGRAM)

    exp_mode_raw = exif_ifd.get(TAG_EXPOSURE_MODE)
    if exp_mode_raw is None and exif:
        exp_mode_raw = exif.get(TAG_EXPOSURE_MODE)
    if exp_mode_raw == 1 or exp_prog_raw == 1:
        exposure_mode = "Manual"
    else:
        exposure_mode = {0: "Auto", 1: "Manual", 2: "Auto Bracket"}.get(exp_mode_raw, "Unknown")

    wb_raw = exif_ifd.get(TAG_WHITE_BALANCE)
    if wb_raw is None and exif:
        wb_raw = exif.get(TAG_WHITE_BALANCE)
    white_balance = {0: "Auto", 1: "Manual"}.get(wb_raw, "Unknown")

    # Google Pixel / GCam HDR+ HAL swaps Make/Model on some builds and hardcodes ExposureMode=0 / WhiteBalance=0 even when locked.
    is_pixel_hdr = (
        "google" in make.lower()
        or "google" in model.lower()
        or "pixel" in make.lower()
        or "pixel" in model.lower()
        or "hdr+" in software.lower()
    )
    exif_lock_unverified = is_pixel_hdr or (exp_mode_raw is None)

    warnings: list[str] = []
    if not exif_lock_unverified:
        if exposure_mode == "Auto":
            warnings.append("Exposure is Auto (lock ISO/Shutter in the camera app to prevent flicker)")
        if white_balance == "Auto":
            warnings.append("White Balance is Auto (lock WB in the camera app to prevent color shift)")

    return {
        "width": width,
        "height": height,
        "make": make,
        "model": model,
        "software": software,
        "is_hdr_plus": "hdr+" in software.lower(),
        "orientation": orientation,
        "orientation_label": orientation_label,
        "iso": iso,
        "exposure_sec": exposure_sec,
        "exposure_str": _format_exposure(exposure_sec),
        "f_number": round(f_number, 2) if f_number is not None else None,
        "focal_length_mm": round(focal_length_mm, 2) if focal_length_mm is not None else None,
        "subject_distance_m": subject_distance_m,
        "exposure_program": exp_prog_raw,
        "exposure_mode": exposure_mode,
        "white_balance": white_balance,
        "exif_lock_unverified": exif_lock_unverified,
        "r_g_ratio": r_g_ratio,
        "b_g_ratio": b_g_ratio,
        "mean_luma": mean_luma,
        "warnings": warnings,
    }


def format_exif_strip(summary: dict[str, Any]) -> str:
    """Format an EXIF summary dictionary into a concise status string."""
    res = f"{summary.get('width', '?')}×{summary.get('height', '?')}"
    orient = summary.get("orientation", 1)
    if orient != 1 and summary.get("orientation_label"):
        res = f"{res} ({summary['orientation_label']})"
    iso = f"ISO {summary['iso']}" if summary.get("iso") is not None else "ISO —"
    shutter = summary.get("exposure_str", "—")
    f_num = f"f/{summary['f_number']}" if summary.get("f_number") is not None else ""
    parts = [res, iso, shutter]
    if f_num:
        parts.append(f_num)
    if summary.get("subject_distance_m"):
        parts.append(f"Focus {summary['subject_distance_m']:.2f}m")
    if summary.get("is_hdr_plus"):
        parts.append("HDR+")
    if not summary.get("exif_lock_unverified"):
        parts.append(f"AE: {summary.get('exposure_mode', 'Unknown')}")
        parts.append(f"WB: {summary.get('white_balance', 'Unknown')}")
    elif summary.get("exposure_mode") == "Manual":
        parts.append("AE: Manual")
    return " · ".join(parts)


def compare_exif_drift(first: dict[str, Any], second: dict[str, Any]) -> list[str]:
    """Compare two consecutive test frames and report actual exposure/WB/focus/color drift."""
    issues: list[str] = []
    if first.get("iso") is not None and second.get("iso") is not None and first["iso"] != second["iso"]:
        issues.append(f"ISO drifted ({first['iso']} -> {second['iso']})")

    e1 = first.get("exposure_sec")
    e2 = second.get("exposure_sec")
    if e1 and e2 and abs(e1 - e2) / max(e1, e2) > 0.02:
        issues.append(f"Shutter drifted ({first.get('exposure_str')} -> {second.get('exposure_str')})")

    d1 = first.get("subject_distance_m")
    d2 = second.get("subject_distance_m")
    if d1 and d2 and d1 > 0 and d2 > 0 and abs(d1 - d2) > 0.02:
        issues.append(f"Focus distance drifted ({d1:.2f}m -> {d2:.2f}m)")

    if not first.get("exif_lock_unverified") and not second.get("exif_lock_unverified"):
        wb1 = first.get("white_balance")
        wb2 = second.get("white_balance")
        if wb1 != wb2:
            issues.append(f"White Balance mode changed ({wb1} -> {wb2})")

    for ratio_key in ("r_g_ratio", "b_g_ratio"):
        r1 = first.get(ratio_key)
        r2 = second.get(ratio_key)
        if r1 and r2 and abs(r1 - r2) / max(r1, r2) > 0.035:
            issues.append("Color balance shifted between frames (WB may not be locked)")
            break

    l1 = first.get("mean_luma")
    l2 = second.get("mean_luma")
    if l1 and l2 and l1 > 10.0 and l2 > 10.0 and abs(l1 - l2) / max(l1, l2) > 0.06:
        issues.append("Brightness shifted between frames (exposure/HDR+ may be fluctuating)")

    return issues


def build_klipper_config_gcode(settings: dict[str, Any]) -> str:
    """Build a PIXEL_TIMELAPSE_CONFIG G-code command from UI settings."""
    mode = str(settings.get("mode", "layer")).strip().lower()
    if mode not in {"layer", "interval"}:
        mode = "layer"
    park = 1 if int(settings.get("park", 1)) else 0
    park_x = float(settings.get("park_x", 240.0))
    park_y = float(settings.get("park_y", 240.0))
    retract = float(settings.get("retract", 0.8))
    z_hop = float(settings.get("z_hop", 0.4))
    dwell_ms = int(settings.get("dwell_ms", 800))
    interval_sec = max(1, int(settings.get("interval_sec", 15)))
    layer_skip = max(1, int(settings.get("layer_skip", 1)))

    return (
        f"PIXEL_TIMELAPSE_CONFIG MODE={mode} PARK={park} "
        f"PARK_X={park_x:.1f} PARK_Y={park_y:.1f} "
        f"RETRACT={retract:.2f} Z_HOP={z_hop:.2f} "
        f"DWELL_MS={dwell_ms} INTERVAL_SEC={interval_sec} LAYER_SKIP={layer_skip}"
    )


def load_profiles(path: Path) -> dict[str, dict[str, Any]]:
    """Load default profiles merged with user-saved profiles from JSON."""
    profiles = copy.deepcopy(DEFAULT_PROFILES)
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for name, vals in data.items():
                if isinstance(vals, dict):
                    profiles[str(name)] = vals
    return profiles


def save_profiles(path: Path, profiles: dict[str, dict[str, Any]]) -> None:
    """Persist custom and edited profiles to JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(profiles, indent=2) + "\n", encoding="utf-8")


def save_config_yaml(path: Path, cfg: dict[str, Any]) -> None:
    """Write daemon configuration YAML cleanly."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")


def should_send_preprint_keepalive(
    *,
    daemon_running: bool,
    has_idle_timeout: bool,
    keepalive_enabled: bool,
    preprint_keepalive: bool,
    camera_focused: bool,
    keepalive_keyevent: int,
    now_monotonic: float,
    last_sent_monotonic: float,
    interval_sec: float,
) -> bool:
    """Return True when Studio GUI should send a non-destructive pre-print keep-alive keyevent."""
    if daemon_running or not has_idle_timeout:
        return False
    if not (keepalive_enabled and preprint_keepalive and camera_focused):
        return False
    if keepalive_keyevent <= 0:
        return False
    effective_interval = max(10.0, float(interval_sec))
    return (now_monotonic - last_sent_monotonic) >= effective_interval


def is_dcim_count_lagging(
    snaps_taken: int,
    dcim_count: int | None,
    *,
    session_active: bool,
    seconds_since_last_snap: float | None,
    grace_sec: float = 3.0,
) -> bool:
    """Return True when verified DCIM stills trail triggers beyond JPEG save grace."""
    if not session_active or dcim_count is None or dcim_count >= snaps_taken:
        return False
    if dcim_count == snaps_taken - 1 and seconds_since_last_snap is not None and seconds_since_last_snap < grace_sec:
        return False
    return True


def format_elapsed_ago(seconds: float) -> str:
    """Format an elapsed duration in seconds into a concise relative label."""
    sec = max(0, int(seconds))
    if sec < 2:
        return "Just now"
    if sec < 60:
        return f"{sec}s ago"
    mins, rem_sec = divmod(sec, 60)
    if mins < 60:
        return f"{mins}m {rem_sec:02d}s ago"
    hours, rem_min = divmod(mins, 60)
    return f"{hours}h {rem_min:02d}m ago"


def _parse_num(raw: Any, field: str, cast: type[int] | type[float]) -> tuple[Any, str | None]:
    text = str(raw).strip() if raw is not None else ""
    if not text:
        return None, f"{field} cannot be empty."
    try:
        val = float(text)
    except ValueError:
        return None, f"{field} must be a valid number."
    if cast is int:
        if not val.is_integer():
            return None, f"{field} must be a whole number."
        return int(val), None
    return float(val), None


def validate_capture_settings(raw: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Validate and coerce raw capture form fields into typed daemon/Klipper settings."""
    mode = str(raw.get("mode", "layer")).strip().lower()
    if mode not in {"layer", "interval"}:
        return None, "Mode must be 'layer' or 'interval'."

    park = 1 if bool(raw.get("park", True)) else 0
    park_x, err = _parse_num(raw.get("park_x"), "Park X", float)
    if err:
        return None, err
    if not (0.0 <= park_x <= 500.0):
        return None, "Park X must be between 0 and 500 mm."

    park_y, err = _parse_num(raw.get("park_y"), "Park Y", float)
    if err:
        return None, err
    if not (0.0 <= park_y <= 500.0):
        return None, "Park Y must be between 0 and 500 mm."

    retract, err = _parse_num(raw.get("retract"), "Retract", float)
    if err:
        return None, err
    if not (0.0 <= retract <= 15.0):
        return None, "Retract must be between 0 and 15 mm."

    z_hop, err = _parse_num(raw.get("z_hop"), "Z-Hop", float)
    if err:
        return None, err
    if not (0.0 <= z_hop <= 10.0):
        return None, "Z-Hop must be between 0 and 10 mm."

    dwell_ms, err = _parse_num(raw.get("dwell_ms"), "Shutter Dwell", int)
    if err:
        return None, err
    if not (0 <= dwell_ms <= 10000):
        return None, "Shutter Dwell must be between 0 and 10000 ms."

    layer_skip, err = _parse_num(raw.get("layer_skip"), "Layer Skip", int)
    if err:
        return None, err
    if layer_skip < 1:
        return None, "Layer Skip must be at least 1."

    interval_sec, err = _parse_num(raw.get("interval_sec"), "Interval", int)
    if err:
        return None, err
    if interval_sec < 1:
        return None, "Interval must be at least 1 second."

    fps, err = _parse_num(raw.get("fps"), "FPS", int)
    if err:
        return None, err
    if not (1 <= fps <= 120):
        return None, "FPS must be between 1 and 120."

    crf, err = _parse_num(raw.get("crf"), "Quality (CRF)", int)
    if err:
        return None, err
    if not (0 <= crf <= 51):
        return None, "Quality (CRF) must be between 0 and 51."

    preview_every_raw = raw.get("auto_preview_every", 10)
    if str(preview_every_raw).strip() == "":
        preview_every = 10
    else:
        preview_every, err = _parse_num(preview_every_raw, "Preview Interval", int)
        if err:
            return None, err
        if preview_every < 1:
            return None, "Preview Interval must be at least 1 layer."

    base_dir = str(raw.get("base_dir", "")).strip() or "%USERPROFILE%/Videos/Voron"

    return (
        {
            "mode": mode,
            "park": park,
            "park_x": round(float(park_x), 2),
            "park_y": round(float(park_y), 2),
            "retract": round(float(retract), 2),
            "z_hop": round(float(z_hop), 2),
            "dwell_ms": int(dwell_ms),
            "layer_skip": int(layer_skip),
            "interval_sec": int(interval_sec),
            "preserve_sensor_aspect": bool(raw.get("preserve_sensor_aspect", False)),
            "fps": int(fps),
            "crf": int(crf),
            "delete_after_pull": bool(raw.get("delete_after_pull", True)),
            "auto_off_oled": bool(raw.get("auto_off_oled", False)),
            "deflicker": bool(raw.get("deflicker", False)),
            "base_dir": base_dir,
            "auto_preview_every": int(preview_every),
        },
        None,
    )


_COMPARE_FLOAT_KEYS = ("park_x", "park_y", "retract", "z_hop")
_COMPARE_INT_KEYS = ("park", "dwell_ms", "layer_skip", "interval_sec", "fps", "crf", "auto_preview_every")
_COMPARE_BOOL_KEYS = ("preserve_sensor_aspect", "delete_after_pull", "auto_off_oled", "deflicker")


def settings_differ(current: dict[str, Any], saved: dict[str, Any]) -> bool:
    """Return True when normalized capture settings differ from the last saved snapshot."""
    if str(current.get("mode", "layer")).strip().lower() != str(saved.get("mode", "layer")).strip().lower():
        return True
    if str(current.get("base_dir", "")).strip() != str(saved.get("base_dir", "")).strip():
        return True
    for k in _COMPARE_FLOAT_KEYS:
        if abs(float(current.get(k, 0.0)) - float(saved.get(k, 0.0))) > 1e-4:
            return True
    for k in _COMPARE_INT_KEYS:
        if int(current.get(k, 0)) != int(saved.get(k, 0)):
            return True
    for k in _COMPARE_BOOL_KEYS:
        if bool(current.get(k, False)) != bool(saved.get(k, False)):
            return True
    return False


def parse_semver(version: str) -> tuple[int, ...]:
    """Parse a semantic version string like 'v1.2.3' or '1.0.0-beta' into an int tuple."""
    cleaned = str(version or "").strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    cleaned = re.split(r"[-+]", cleaned, maxsplit=1)[0].strip()
    if not cleaned:
        return ()
    parts = cleaned.split(".")
    if any(not p.isdigit() for p in parts):
        return ()
    return tuple(int(p) for p in parts)


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    """Return True when `latest` represents a strictly newer version than `current`."""
    latest_t = parse_semver(latest)
    current_t = parse_semver(current)
    if not latest_t or not current_t:
        return False
    width = max(len(latest_t), len(current_t))
    latest_pad = latest_t + (0,) * (width - len(latest_t))
    current_pad = current_t + (0,) * (width - len(current_t))
    return latest_pad > current_pad


def check_latest_github_release(
    current_version: str = APP_VERSION,
    *,
    api_url: str = GITHUB_LATEST_RELEASE_API,
    timeout_sec: float = 4.0,
) -> dict[str, str] | None:
    """Check GitHub Releases API once; returns {'tag', 'version', 'url'} if newer, else None."""
    try:
        req = urllib.request.Request(
            api_url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"3D-Printer-Timelapse-Studio/{current_version}",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
            return None
        tag = str(data.get("tag_name", "")).strip()
        if not is_newer_version(tag, current_version):
            return None
        url = str(data.get("html_url", "")).strip() or GITHUB_RELEASES_URL
        return {"tag": tag, "version": tag.lstrip("vV"), "url": url}
    except Exception:
        return None
