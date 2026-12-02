"""Dark obsidian/slate design tokens, fonts, and vector-drawn icons for 3D Printer Timelapse Studio."""

from __future__ import annotations

from pathlib import Path
import customtkinter as ctk
from PIL import Image, ImageDraw

# ------------------------------------------------------------------ Color Tokens
BG_BASE = "#0d1117"
BG_SURFACE = "#161b22"
BG_ELEVATED = "#1c222b"
BG_WELL = "#090d12"

BORDER_SUBTLE = "#262e3d"
BORDER_STRONG = "#344054"

ACCENT = "#3b82f6"
ACCENT_HOVER = "#2563eb"
ACCENT_SOFT = "#172554"

SUCCESS = "#10b981"
SUCCESS_HOVER = "#059669"
SUCCESS_TEXT = "#34d399"

WARN = "#d97706"
WARN_TEXT = "#fbbf24"

DANGER = "#dc2626"
DANGER_HOVER = "#b91c1c"
DANGER_TEXT = "#f87171"

INFO_TEXT = "#60a5fa"

BTN_SECONDARY = "#212834"
BTN_SECONDARY_HOVER = "#2c3647"

TEXT_PRIMARY = "#f1f5f9"
TEXT_SECONDARY = "#94a3b8"
TEXT_MUTED = "#64748b"

FONT_UI = "Segoe UI"
FONT_MONO = "Consolas"


def ui_font(size: int = 12, weight: str = "normal") -> ctk.CTkFont:
    """Create a crisp Segoe UI font for interface elements."""
    return ctk.CTkFont(family=FONT_UI, size=size, weight=weight)


def mono_font(size: int = 11, weight: str = "normal") -> ctk.CTkFont:
    """Create a monospace Consolas font for telemetry, EXIF, and logs."""
    return ctk.CTkFont(family=FONT_MONO, size=size, weight=weight)


def create_app_icon_image(size: int = 64) -> Image.Image:
    """Render an anti-aliased dark studio camera emblem via 4x supersampling."""
    scale = 4
    s = max(16, int(size)) * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(s * 0.06)
    radius = int(s * 0.22)
    # Dark obsidian rounded square with subtle slate rim
    draw.rounded_rectangle(
        [pad, pad, s - pad, s - pad],
        radius=radius,
        fill=(22, 27, 34, 255),
        outline=(52, 64, 84, 255),
        width=max(2, scale * 2),
    )

    cx = s / 2
    cy = s / 2

    # Outer blue lens ring
    r_outer = s * 0.30
    draw.ellipse(
        [cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer],
        fill=(13, 17, 23, 255),
        outline=(59, 130, 246, 255),
        width=max(2, int(s * 0.055)),
    )

    # Inner aperture disc
    r_inner = s * 0.145
    draw.ellipse(
        [cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner],
        fill=(37, 99, 235, 255),
    )

    # Subtle specular highlight on lens
    r_glint = s * 0.045
    gx = cx - s * 0.055
    gy = cy - s * 0.055
    draw.ellipse(
        [gx - r_glint, gy - r_glint, gx + r_glint, gy + r_glint],
        fill=(191, 219, 254, 220),
    )

    # Top-right emerald recording indicator dot
    dot_r = s * 0.072
    dx = s * 0.77
    dy = s * 0.23
    draw.ellipse(
        [dx - dot_r, dy - dot_r, dx + dot_r, dy + dot_r],
        fill=(16, 185, 129, 255),
        outline=(22, 27, 34, 255),
        width=max(1, scale),
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def save_window_ico(path: Path) -> Path:
    """Write a multi-resolution Windows .ico file for the titlebar and taskbar."""
    path.parent.mkdir(parents=True, exist_ok=True)
    base = create_app_icon_image(256)
    base.save(path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    return path


def create_empty_camera_icon(size: int = 56) -> Image.Image:
    """Render a subtle muted camera/viewfinder icon for the empty preview stage."""
    scale = 4
    s = max(24, int(size)) * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    stroke = max(2, int(s * 0.055))
    fg = (100, 116, 139, 230)
    accent = (59, 130, 246, 190)

    # Camera body outline
    left, top = int(s * 0.12), int(s * 0.26)
    right, bottom = int(s * 0.88), int(s * 0.82)
    draw.rounded_rectangle(
        [left, top, right, bottom],
        radius=int(s * 0.12),
        outline=fg,
        width=stroke,
    )

    # Top prism bump
    draw.rounded_rectangle(
        [int(s * 0.34), int(s * 0.15), int(s * 0.66), int(s * 0.30)],
        radius=int(s * 0.06),
        fill=(9, 13, 18, 255),
        outline=fg,
        width=stroke,
    )

    # Center lens circle
    cx, cy = s * 0.50, s * 0.54
    r = s * 0.15
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=accent, width=stroke)

    # Viewfinder dot
    dr = s * 0.032
    vx, vy = s * 0.76, s * 0.38
    draw.ellipse([vx - dr, vy - dr, vx + dr, vy + dr], fill=fg)

    return img.resize((size, size), Image.Resampling.LANCZOS)
