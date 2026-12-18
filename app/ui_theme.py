"""FixingWhatWorks warm-obsidian & Signal Orange design tokens, fonts, CTk theme, and canonical FWW logo assets."""

from __future__ import annotations

import json
import tkinter.font as tkfont
from pathlib import Path
from typing import Any

import customtkinter as ctk
from PIL import Image, ImageDraw

# ------------------------------------------------------------------ Brand Identity & Palette
BRAND_NAME = "FixingWhatWorks"
BRAND_LABEL = "fixingwhatworks.com"
BRAND_URL = "https://fixingwhatworks.com"

BG_BASE = "#0e0d0c"
BG_SURFACE = "#141311"
BG_ELEVATED = "#1b1917"
BG_WELL = "#0b0a09"

BORDER_SUBTLE = "#2a2826"
BORDER_STRONG = "#3d3a36"
BORDER_TILE = "#2e2b28"

ACCENT = "#f0741f"
ACCENT_HOVER = "#f38a42"
ACCENT_SOFT = "#2a1a10"
ACCENT_TEXT = "#141311"

SUCCESS = "#10b981"
SUCCESS_HOVER = "#059669"
SUCCESS_TEXT = "#34d399"

WARN = "#d97706"
WARN_TEXT = "#fbbf24"

DANGER = "#dc2626"
DANGER_HOVER = "#b91c1c"
DANGER_TEXT = "#f87171"

INFO_TEXT = "#f0741f"

BTN_SECONDARY = "#1f1d1b"
BTN_SECONDARY_HOVER = "#2a2724"

TEXT_PRIMARY = "#f4f3ef"
TEXT_SECONDARY = "#b9b4a9"
TEXT_MUTED = "#8f8a81"

FONT_UI = "Segoe UI"
FONT_MONO = "Consolas"

_RESOLVED_UI_FONT: str | None = None
_RESOLVED_MONO_FONT: str | None = None

# Canonical `fww` CAD letterform polygon in local 192.486 x 100.000 coordinate frame
# (from fixingwhatworks/public/assets/img/fww-mark.svg & logo.svg).
FWW_MARK_POLYGON: tuple[tuple[float, float], ...] = (
    (54.291, 0.101), (54.383, 7.246), (54.025, 7.450), (35.286, 7.498),
    (33.205, 7.764), (30.872, 8.376), (27.555, 10.090), (26.108, 11.329),
    (24.677, 13.160), (23.684, 15.162), (22.986, 17.391), (22.341, 21.534),
    (22.290, 31.060), (22.472, 31.274), (43.309, 31.263), (47.171, 31.545),
    (49.775, 32.201), (52.459, 33.373), (54.601, 34.790), (56.696, 36.883),
    (58.805, 40.415), (60.379, 45.068), (70.905, 90.563), (71.772, 92.333),
    (72.252, 92.762), (73.091, 93.034), (73.973, 92.837), (74.645, 92.315),
    (75.214, 91.405), (75.807, 89.635), (85.496, 47.461), (86.677, 42.701),
    (88.191, 37.984), (89.762, 35.102), (91.986, 32.847), (94.526, 31.526),
    (97.188, 31.092), (98.677, 31.203), (100.094, 31.587), (102.380, 32.850),
    (104.294, 34.830), (106.189, 38.277), (108.277, 45.397), (118.569, 90.522),
    (119.563, 92.480), (120.715, 93.065), (121.458, 92.971), (122.318, 92.349),
    (123.056, 91.003), (123.460, 89.668), (133.743, 44.519), (135.195, 39.438),
    (136.130, 37.102), (137.230, 35.240), (138.771, 33.492), (140.689, 32.130),
    (142.805, 31.300), (144.816, 31.095), (146.588, 31.248), (148.558, 31.931),
    (150.196, 32.974), (151.817, 34.629), (152.998, 36.438), (154.100, 38.882),
    (155.006, 41.838), (166.433, 90.877), (167.004, 92.058), (167.774, 92.801),
    (168.629, 93.043), (169.474, 92.785), (170.538, 91.465), (171.338, 89.019),
    (185.002, 31.453), (185.608, 31.295), (192.236, 31.357), (192.486, 31.655),
    (177.971, 91.460), (176.331, 95.159), (174.417, 97.723), (172.128, 99.300),
    (169.226, 99.988), (167.440, 99.944), (165.993, 99.619), (164.388, 98.868),
    (163.184, 97.984), (161.382, 95.900), (159.614, 92.323), (156.954, 81.906),
    (147.838, 42.442), (146.852, 39.601), (146.234, 38.717), (145.535, 38.237),
    (144.259, 38.130), (143.345, 38.667), (142.433, 40.127), (141.774, 42.124),
    (131.198, 88.173), (129.740, 92.934), (128.124, 96.070), (126.316, 98.155),
    (125.093, 99.001), (123.647, 99.628), (121.002, 100.000), (118.344, 99.637),
    (115.822, 98.317), (114.463, 96.979), (113.585, 95.773), (112.026, 92.590),
    (110.187, 85.816), (100.810, 44.819), (99.570, 40.427), (98.992, 39.222),
    (98.292, 38.457), (97.706, 38.158), (96.896, 38.087), (95.878, 38.527),
    (95.016, 39.745), (94.180, 42.161), (84.485, 84.029), (82.962, 90.230),
    (82.096, 92.916), (80.489, 96.063), (78.681, 98.149), (77.466, 99.002),
    (76.019, 99.626), (73.374, 100.000), (71.890, 99.933), (70.470, 99.589),
    (68.158, 98.343), (66.157, 96.178), (64.353, 92.625), (62.604, 86.357),
    (53.218, 46.561), (52.327, 43.914), (51.036, 41.640), (49.684, 40.306),
    (48.607, 39.607), (47.179, 39.009), (45.690, 38.686), (22.472, 38.630),
    (22.281, 39.097), (22.254, 99.525), (15.030, 99.647), (14.872, 99.227),
    (14.883, 38.799), (14.732, 38.621), (0.146, 38.612), (0.000, 38.204),
    (0.085, 31.357), (14.732, 31.291), (14.890, 31.060), (14.944, 20.941),
    (15.542, 17.087), (16.185, 14.479), (17.291, 11.441), (18.751, 8.786),
    (20.876, 6.103), (22.919, 4.264), (24.890, 2.958), (27.270, 1.779),
    (29.671, 0.922), (32.593, 0.277), (36.760, 0.000),
)


def _resolve_fonts() -> tuple[str, str]:
    """Resolve preferred FixingWhatWorks UI/monospace fonts once a Tk root exists."""
    global _RESOLVED_UI_FONT, _RESOLVED_MONO_FONT
    if _RESOLVED_UI_FONT is not None and _RESOLVED_MONO_FONT is not None:
        return _RESOLVED_UI_FONT, _RESOLVED_MONO_FONT

    ui_fam = FONT_UI
    mono_fam = FONT_MONO
    try:
        available = {name.lower(): name for name in tkfont.families()}
        for candidate in ("IBM Plex Sans", "Segoe UI"):
            if candidate.lower() in available:
                ui_fam = available[candidate.lower()]
                break
        for candidate in ("IBM Plex Mono", "Cascadia Mono", "Consolas"):
            if candidate.lower() in available:
                mono_fam = available[candidate.lower()]
                break
    except Exception:
        pass

    _RESOLVED_UI_FONT = ui_fam
    _RESOLVED_MONO_FONT = mono_fam
    return ui_fam, mono_fam


def ui_font(size: int = 12, weight: str = "normal") -> ctk.CTkFont:
    """Create a crisp UI font (IBM Plex Sans if installed, else Segoe UI)."""
    family, _mono = _resolve_fonts()
    return ctk.CTkFont(family=family, size=size, weight=weight)


def mono_font(size: int = 11, weight: str = "normal") -> ctk.CTkFont:
    """Create a technical monospace font (IBM Plex Mono / Cascadia Mono / Consolas)."""
    _ui, family = _resolve_fonts()
    return ctk.CTkFont(family=family, size=size, weight=weight)


def build_fww_ctk_theme() -> dict[str, Any]:
    """Return a complete CustomTkinter JSON theme matching fixingwhatworks.com."""
    return {
        "CTk": {
            "fg_color": [BG_BASE, BG_BASE],
        },
        "CTkToplevel": {
            "fg_color": [BG_BASE, BG_BASE],
        },
        "CTkFrame": {
            "corner_radius": 6,
            "border_width": 0,
            "fg_color": [BG_SURFACE, BG_SURFACE],
            "top_fg_color": [BG_ELEVATED, BG_ELEVATED],
            "border_color": [BORDER_SUBTLE, BORDER_SUBTLE],
        },
        "CTkButton": {
            "corner_radius": 6,
            "border_width": 0,
            "fg_color": [ACCENT, ACCENT],
            "hover_color": [ACCENT_HOVER, ACCENT_HOVER],
            "border_color": [BORDER_STRONG, BORDER_STRONG],
            "text_color": [TEXT_PRIMARY, TEXT_PRIMARY],
            "text_color_disabled": [TEXT_MUTED, TEXT_MUTED],
        },
        "CTkLabel": {
            "corner_radius": 0,
            "border_width": 0,
            "fg_color": "transparent",
            "border_color": [BORDER_SUBTLE, BORDER_SUBTLE],
            "text_color": [TEXT_PRIMARY, TEXT_PRIMARY],
        },
        "CTkEntry": {
            "corner_radius": 6,
            "border_width": 1,
            "fg_color": [BG_WELL, BG_WELL],
            "border_color": [BORDER_STRONG, BORDER_STRONG],
            "text_color": [TEXT_PRIMARY, TEXT_PRIMARY],
            "placeholder_text_color": [TEXT_MUTED, TEXT_MUTED],
        },
        "CTkCheckBox": {
            "corner_radius": 4,
            "border_width": 2,
            "fg_color": [ACCENT, ACCENT],
            "border_color": [BORDER_STRONG, BORDER_STRONG],
            "hover_color": [ACCENT_HOVER, ACCENT_HOVER],
            "checkmark_color": [ACCENT_TEXT, ACCENT_TEXT],
            "text_color": [TEXT_PRIMARY, TEXT_PRIMARY],
            "text_color_disabled": [TEXT_MUTED, TEXT_MUTED],
        },
        "CTkSwitch": {
            "corner_radius": 1000,
            "border_width": 2,
            "button_length": 0,
            "fg_color": [BORDER_STRONG, BORDER_STRONG],
            "progress_color": [ACCENT, ACCENT],
            "button_color": [TEXT_SECONDARY, TEXT_PRIMARY],
            "button_hover_color": [TEXT_PRIMARY, TEXT_PRIMARY],
            "text_color": [TEXT_PRIMARY, TEXT_PRIMARY],
            "text_color_disabled": [TEXT_MUTED, TEXT_MUTED],
        },
        "CTkRadioButton": {
            "corner_radius": 1000,
            "border_width_checked": 6,
            "border_width_unchecked": 2,
            "fg_color": [ACCENT, ACCENT],
            "border_color": [BORDER_STRONG, BORDER_STRONG],
            "hover_color": [ACCENT_HOVER, ACCENT_HOVER],
            "text_color": [TEXT_PRIMARY, TEXT_PRIMARY],
            "text_color_disabled": [TEXT_MUTED, TEXT_MUTED],
        },
        "CTkProgressBar": {
            "corner_radius": 1000,
            "border_width": 0,
            "fg_color": [BG_WELL, BG_WELL],
            "progress_color": [ACCENT, ACCENT],
            "border_color": [BORDER_SUBTLE, BORDER_SUBTLE],
        },
        "CTkSlider": {
            "corner_radius": 1000,
            "button_corner_radius": 1000,
            "border_width": 6,
            "button_length": 0,
            "fg_color": [BORDER_SUBTLE, BORDER_SUBTLE],
            "progress_color": [ACCENT, ACCENT],
            "button_color": [ACCENT, ACCENT],
            "button_hover_color": [ACCENT_HOVER, ACCENT_HOVER],
        },
        "CTkOptionMenu": {
            "corner_radius": 6,
            "fg_color": [BG_SURFACE, BG_SURFACE],
            "button_color": [BTN_SECONDARY, BTN_SECONDARY],
            "button_hover_color": [BTN_SECONDARY_HOVER, BTN_SECONDARY_HOVER],
            "text_color": [TEXT_PRIMARY, TEXT_PRIMARY],
            "text_color_disabled": [TEXT_MUTED, TEXT_MUTED],
        },
        "CTkComboBox": {
            "corner_radius": 6,
            "border_width": 1,
            "fg_color": [BG_WELL, BG_WELL],
            "border_color": [BORDER_STRONG, BORDER_STRONG],
            "button_color": [BTN_SECONDARY, BTN_SECONDARY],
            "button_hover_color": [BTN_SECONDARY_HOVER, BTN_SECONDARY_HOVER],
            "text_color": [TEXT_PRIMARY, TEXT_PRIMARY],
            "text_color_disabled": [TEXT_MUTED, TEXT_MUTED],
        },
        "CTkScrollbar": {
            "corner_radius": 1000,
            "border_spacing": 4,
            "fg_color": "transparent",
            "button_color": [BORDER_STRONG, BORDER_STRONG],
            "button_hover_color": [TEXT_MUTED, TEXT_MUTED],
        },
        "CTkSegmentedButton": {
            "corner_radius": 6,
            "border_width": 2,
            "fg_color": [BG_WELL, BG_WELL],
            "selected_color": [ACCENT, ACCENT],
            "selected_hover_color": [ACCENT_HOVER, ACCENT_HOVER],
            "unselected_color": [BG_WELL, BG_WELL],
            "unselected_hover_color": [BG_ELEVATED, BG_ELEVATED],
            "text_color": [TEXT_PRIMARY, TEXT_PRIMARY],
            "text_color_disabled": [TEXT_MUTED, TEXT_MUTED],
        },
        "CTkTextbox": {
            "corner_radius": 6,
            "border_width": 1,
            "fg_color": [BG_WELL, BG_WELL],
            "border_color": [BORDER_SUBTLE, BORDER_SUBTLE],
            "text_color": [TEXT_SECONDARY, TEXT_SECONDARY],
            "scrollbar_button_color": [BORDER_STRONG, BORDER_STRONG],
            "scrollbar_button_hover_color": [TEXT_MUTED, TEXT_MUTED],
        },
        "CTkScrollableFrame": {
            "label_fg_color": [BG_ELEVATED, BG_ELEVATED],
        },
        "DropdownMenu": {
            "fg_color": [BG_ELEVATED, BG_ELEVATED],
            "hover_color": [BTN_SECONDARY_HOVER, BTN_SECONDARY_HOVER],
            "text_color": [TEXT_PRIMARY, TEXT_PRIMARY],
        },
        "CTkFont": {
            "macOS": {
                "family": "SF Display",
                "size": 13,
                "weight": "normal",
            },
            "Windows": {
                "family": FONT_UI,
                "size": 13,
                "weight": "normal",
            },
            "Linux": {
                "family": "Roboto",
                "size": 13,
                "weight": "normal",
            },
        },
    }


def apply_fww_theme(theme_path: Path) -> Path:
    """Write the FixingWhatWorks CustomTkinter theme JSON and activate it."""
    theme_path.parent.mkdir(parents=True, exist_ok=True)
    theme_path.write_text(json.dumps(build_fww_ctk_theme(), indent=2), encoding="utf-8")
    ctk.set_default_color_theme(str(theme_path))
    return theme_path


def sync_segmented_text_colors(seg: ctk.CTkSegmentedButton) -> None:
    """Apply dark-ink text on the Signal Orange active segment and warm stone on inactive ones."""
    try:
        current = seg.get()
        buttons = getattr(seg, "_buttons_dict", {})
        for value, btn in buttons.items():
            btn.configure(text_color=ACCENT_TEXT if value == current else TEXT_SECONDARY)
    except Exception:
        pass


def _hex_to_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    cleaned = color.lstrip("#")
    if len(cleaned) != 6:
        return (244, 243, 239, alpha)
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16), alpha)


def _diagonal_gradient_tile(size: int, start_rgb: tuple[int, int, int], end_rgb: tuple[int, int, int]) -> Image.Image:
    """Build a fast 1D-interpolated diagonal gradient image matching logo.svg (#191715 -> #0b0a09)."""
    denom = max(1, 2 * (size - 1))
    lut: list[tuple[int, int, int, int]] = []
    for s in range(denom + 1):
        t = s / denom
        lut.append(
            (
                round(start_rgb[0] + (end_rgb[0] - start_rgb[0]) * t),
                round(start_rgb[1] + (end_rgb[1] - start_rgb[1]) * t),
                round(start_rgb[2] + (end_rgb[2] - start_rgb[2]) * t),
                255,
            )
        )
    grad = Image.new("RGBA", (size, size))
    grad.putdata([lut[x + y] for y in range(size) for x in range(size)])
    return grad


def create_fww_mark_image(height: int = 24, ink: str = TEXT_PRIMARY) -> Image.Image:
    """Render the transparent canonical `fww` CAD mark + #f0741f dot (viewBox 0 -56 206 158)."""
    vb_x, vb_y, vb_w, vb_h = 0.0, -56.0, 206.0, 158.0
    out_h = max(12, int(height))
    out_w = max(16, round(out_h * (vb_w / vb_h)))
    scale = 4
    w, h = out_w * scale, out_h * scale
    px_per_unit = h / vb_h

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    poly = [((x - vb_x) * px_per_unit, (y - vb_y) * px_per_unit) for x, y in FWW_MARK_POLYGON]
    draw.polygon(poly, fill=_hex_to_rgba(ink))

    dx0 = (187.9 - vb_x) * px_per_unit
    dy0 = (-54.8 - vb_y) * px_per_unit
    dx1 = (187.9 + 11.9 - vb_x) * px_per_unit
    dy1 = (-54.8 + 11.9 - vb_y) * px_per_unit
    dot_rx = max(1, round(2.1 * px_per_unit))
    draw.rounded_rectangle([dx0, dy0, dx1, dy1], radius=dot_rx, fill=(240, 116, 31, 255))

    return img.resize((out_w, out_h), Image.Resampling.LANCZOS)


def create_app_icon_image(size: int = 64) -> Image.Image:
    """Render the canonical FixingWhatWorks obsidian tile (`logo.svg`) via 4x supersampling."""
    out_size = max(16, int(size))
    scale = 4
    s = out_size * scale
    k = s / 1024.0

    # Tile rounded rectangle matching logo.svg: rect (16, 16) -> (1008, 1008), rx=196
    pad = 16.0 * k
    tile_box = [pad, pad, s - pad, s - pad]
    radius = max(2, round(196.0 * k))

    mask = Image.new("L", (s, s), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle(tile_box, radius=radius, fill=255)

    grad = _diagonal_gradient_tile(s, (25, 23, 21), (11, 10, 9))
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)

    draw = ImageDraw.Draw(img)
    border_w = max(1, round(14.0 * k))
    draw.rounded_rectangle(tile_box, radius=radius, outline=(46, 43, 40, 255), width=border_w)

    # Canonical `fww` letterform: translate(188.6, 344) scale(3.36) in 1024x1024 tile space
    poly = [((188.6 + 3.36 * x) * k, (344.0 + 3.36 * y) * k) for x, y in FWW_MARK_POLYGON]
    draw.polygon(poly, fill=(244, 243, 239, 255))

    # Canonical Signal Orange dot: x=820, y=160, 40x40, rx=7
    dot_x0, dot_y0 = 820.0 * k, 160.0 * k
    dot_x1, dot_y1 = 860.0 * k, 200.0 * k
    dot_rx = max(1, round(7.0 * k))
    draw.rounded_rectangle([dot_x0, dot_y0, dot_x1, dot_y1], radius=dot_rx, fill=(240, 116, 31, 255))

    return img.resize((out_size, out_size), Image.Resampling.LANCZOS)


def save_window_ico(path: Path) -> Path:
    """Write a multi-resolution Windows .ico file for the titlebar and taskbar."""
    path.parent.mkdir(parents=True, exist_ok=True)
    base = create_app_icon_image(256)
    base.save(path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)])
    return path


def create_empty_camera_icon(size: int = 56) -> Image.Image:
    """Render a subtle warm-stone & Signal Orange camera/viewfinder icon for the empty preview stage."""
    out_size = max(24, int(size))
    scale = 4
    s = out_size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    stroke = max(2, int(s * 0.055))
    fg = (143, 138, 129, 230)
    accent = (240, 116, 31, 220)

    # Camera body outline
    left, top = int(s * 0.12), int(s * 0.26)
    right, bottom = int(s * 0.88), int(s * 0.82)
    draw.rounded_rectangle(
        [left, top, right, bottom],
        radius=int(s * 0.10),
        outline=fg,
        width=stroke,
    )

    # Top prism bump
    draw.rounded_rectangle(
        [int(s * 0.34), int(s * 0.15), int(s * 0.66), int(s * 0.30)],
        radius=int(s * 0.05),
        fill=(11, 10, 9, 255),
        outline=fg,
        width=stroke,
    )

    # Center lens circle
    cx, cy = s * 0.50, s * 0.54
    r = s * 0.15
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=accent, width=stroke)

    # Signal Orange viewfinder dot
    dr = s * 0.036
    vx, vy = s * 0.76, s * 0.38
    draw.ellipse([vx - dr, vy - dr, vx + dr, vy + dr], fill=accent)

    return img.resize((out_size, out_size), Image.Resampling.LANCZOS)
