"""3D Printer Timelapse Studio — Dark Modern Desktop Control & Monitor App."""

from __future__ import annotations

import argparse
import asyncio
import copy
import logging
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from tkinter import filedialog
from typing import Any, Callable

import aiohttp
import customtkinter as ctk
from PIL import Image, ImageOps

APP_DIR = Path(__file__).resolve().parent
TIMELAPSE_DIR = APP_DIR.parent
DAEMON_DIR = TIMELAPSE_DIR / "daemon"
SCRIPTS_DIR = TIMELAPSE_DIR / "scripts" / "windows"
PRESETS_DIR = TIMELAPSE_DIR / "presets"
OPENCAMERA_PRESETS_DIR = PRESETS_DIR / "opencamera"
PROFILES_PATH = PRESETS_DIR / "profiles.json"

for _p in (str(APP_DIR), str(DAEMON_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app_helpers as ah  # noqa: E402
import pixel_timelapse as pt  # noqa: E402
import ui_theme as ui  # noqa: E402

LOG = logging.getLogger("timelapse_app")

APP_TITLE = "3D Printer Timelapse Studio"

CAMERA_CHOICE_MAP: dict[str, str] = {
    "GCam Mod (HDR+ + Pro Controls)": "gcam_mod",
    "Pixel Camera (Stock HDR+)": "pixel_camera",
    "Open Camera (Manual Camera2)": "open_camera",
}
CAMERA_KEY_TO_CHOICE: dict[str, str] = {v: k for k, v in CAMERA_CHOICE_MAP.items()}

MODE_LABEL_TO_KEY: dict[str, str] = {
    "Layer-by-Layer": "layer",
    "Time Interval": "interval",
}
MODE_KEY_TO_LABEL: dict[str, str] = {v: k for k, v in MODE_LABEL_TO_KEY.items()}

ASPECT_LABELS = ("16:9 4K Crop", "4:3 Native")

BSG_GCAM_URL = "https://www.celsoazevedo.com/files/android/google-camera/dev-bsg/"
AGC_GCAM_URL = "https://www.celsoazevedo.com/files/android/google-camera/dev-BigKaka/"

_LOG_LINE_RE = re.compile(r"^(\d{2}:\d{2}:\d{2}\s+\[[A-Z]+\]\s*)(.*)$")


class QueueLogHandler(logging.Handler):
    """Forwards log records safely from worker threads to the Tk UI queue."""

    def __init__(self, target_queue: queue.Queue[tuple[str, Any]]) -> None:
        super().__init__()
        self.target_queue = target_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.target_queue.put(("log", (record.levelno, msg)))
        except Exception:
            pass


class TimelapseStudioApp(ctk.CTk):
    """On-demand Windows desktop studio for 3D printer camera timelapses."""

    def __init__(self, config_path: Path, *, auto_close_ms: int | None = None) -> None:
        super().__init__()
        pt.refresh_windows_path()

        self._temp_dir = Path(tempfile.gettempdir()) / "3d_printer_timelapse_studio"
        self._temp_dir.mkdir(parents=True, exist_ok=True)
        ctk.set_appearance_mode("dark")
        ui.apply_fww_theme(self._temp_dir / "fww_theme.json")

        self.config_path = config_path
        self._ensure_config_exists()
        self.config_data = pt.load_config(self.config_path)
        self.profiles = ah.load_profiles(PROFILES_PATH)

        self.title(f"{APP_TITLE} — {ui.BRAND_NAME}")
        self.geometry("1360x840")
        self.minsize(1080, 680)
        self.configure(fg_color=ui.BG_BASE)

        self.ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._daemon_thread: threading.Thread | None = None
        self._daemon_loop: asyncio.AbstractEventLoop | None = None
        self._daemon: pt.TimelapseDaemon | None = None

        self._session_active = False
        self._session_baseline: set[str] = set()
        self._snaps_taken = 0
        self._dcim_verified_count: int | None = None
        self._dcim_has_pending = False
        self._current_layer = "—"
        self._last_snap_ts: float | None = None
        self._last_preview_snap = 0
        self._preview_busy = False
        self._health_busy = False
        self._finishing = False
        self._closing = False
        self._stopping = False
        self._log_collapsed = False
        self._suppress_dirty_trace = False
        self._saved_capture_snapshot: dict[str, Any] = {}
        self._capture_dirty = False

        self._apply_window_icon()

        self._header_icon_ref: ctk.CTkImage | None = None
        self._empty_icon_ref: ctk.CTkImage | None = None
        self._preview_image_ref: ctk.CTkImage | None = None
        self._preview_pil_orig: Image.Image | None = None
        self._last_preview_path: Path | None = None
        self._resize_after_id: str | None = None

        self._oled_ctrl = pt.OledOffController()
        self._oled_off_proc: subprocess.Popen[str] | None = None
        self._oled_is_off = False
        self._camera_focused = False
        self._last_preprint_keepalive_ts = 0.0
        self._update_info: dict[str, str] | None = None

        self._setup_logging()
        self._build_ui()
        self._load_form_from_config()
        self._refresh_preset_lists_local()
        self._select_tab("Camera")

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(150, self._drain_ui_queue)
        self.after(1000, self._tick_clock_labels)
        self.after(400, self._poll_health_async)

        if auto_close_ms and auto_close_ms > 0:
            self.after(auto_close_ms, self.on_close)
        else:
            self.after(2000, self._check_for_updates_async)

    def _ensure_config_exists(self) -> None:
        if not self.config_path.exists():
            example = DAEMON_DIR / "config.example.yaml"
            if example.exists():
                self.config_path.parent.mkdir(parents=True, exist_ok=True)
                self.config_path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")

    def _apply_window_icon(self) -> None:
        try:
            ico_path = ui.save_window_ico(self._temp_dir / "studio_icon.ico")
            self.iconbitmap(default=str(ico_path))
        except Exception:
            pass

    def _setup_logging(self) -> None:
        handler = QueueLogHandler(self.ui_queue)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))
        for logger_name in ("pixel_timelapse", "timelapse_app"):
            lg = logging.getLogger(logger_name)
            lg.setLevel(logging.INFO)
            if not any(isinstance(h, QueueLogHandler) for h in lg.handlers):
                lg.addHandler(handler)

    # ------------------------------------------------------------------ UI Layout

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        self._build_header()
        self._build_status_bar()
        self._build_main_columns()

    def _open_brand_website(self) -> None:
        webbrowser.open(ui.BRAND_URL)

    def _open_update_release(self) -> None:
        url = (self._update_info or {}).get("url") or ah.GITHUB_RELEASES_URL
        webbrowser.open(url)
        LOG.info("Opening GitHub release page (%s). If you cloned with Git, run Update-Studio.bat (git pull) to update.", url)

    def _check_for_updates_async(self) -> None:
        if self._closing:
            return

        def _worker() -> None:
            info = ah.check_latest_github_release()
            if info and not self._closing:
                self.ui_queue.put(("update_available", info))

        threading.Thread(target=_worker, daemon=True).start()

    def _build_header(self) -> None:
        hdr = ctk.CTkFrame(
            self,
            fg_color=ui.BG_SURFACE,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=8,
        )
        hdr.grid(row=0, column=0, padx=14, pady=(10, 6), sticky="ew")
        hdr.grid_columnconfigure(0, weight=1)

        left_box = ctk.CTkFrame(hdr, fg_color="transparent")
        left_box.grid(row=0, column=0, padx=14, pady=10, sticky="w")

        icon_pil = ui.create_app_icon_image(96)
        self._header_icon_ref = ctk.CTkImage(light_image=icon_pil, dark_image=icon_pil, size=(38, 38))
        brand_logo_lbl = ctk.CTkLabel(left_box, image=self._header_icon_ref, text="", cursor="hand2")
        brand_logo_lbl.pack(side="left", padx=(0, 12))
        brand_logo_lbl.bind("<Button-1>", lambda _e: self._open_brand_website())

        title_col = ctk.CTkFrame(left_box, fg_color="transparent")
        title_col.pack(side="left")
        title_top = ctk.CTkFrame(title_col, fg_color="transparent")
        title_top.pack(anchor="w")
        ctk.CTkLabel(
            title_top,
            text=APP_TITLE,
            font=ui.ui_font(18, "bold"),
            text_color=ui.TEXT_PRIMARY,
        ).pack(side="left")

        brand_link = ctk.CTkButton(
            title_top,
            text=f"{ui.BRAND_LABEL} ↗",
            width=142,
            height=22,
            fg_color=ui.BG_ELEVATED,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            text_color=ui.ACCENT,
            font=ui.mono_font(10, "bold"),
            corner_radius=4,
            command=self._open_brand_website,
        )
        brand_link.pack(side="left", padx=(10, 0))
        brand_link.bind("<Enter>", lambda _e: brand_link.configure(border_color=ui.ACCENT, text_color=ui.ACCENT_HOVER))
        brand_link.bind("<Leave>", lambda _e: brand_link.configure(border_color=ui.BORDER_STRONG, text_color=ui.ACCENT))

        ctk.CTkLabel(
            title_top,
            text=f"v{ah.APP_VERSION}",
            font=ui.mono_font(10),
            text_color=ui.TEXT_MUTED,
        ).pack(side="left", padx=(8, 0))

        self.btn_update_badge = ctk.CTkButton(
            title_top,
            text="",
            width=120,
            height=22,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.mono_font(10, "bold"),
            corner_radius=4,
            command=self._open_update_release,
        )

        self.lbl_output_path = ctk.CTkLabel(
            title_col,
            text=f"Output: {pt.expand_path(self.config_data['output']['base_dir'])}",
            font=ui.mono_font(10),
            text_color=ui.TEXT_MUTED,
            cursor="hand2",
        )
        self.lbl_output_path.pack(anchor="w", pady=(1, 0))
        self.lbl_output_path.bind("<Button-1>", lambda _e: self._open_output_folder())
        self.lbl_output_path.bind("<Enter>", lambda _e: self.lbl_output_path.configure(text_color=ui.TEXT_PRIMARY))
        self.lbl_output_path.bind("<Leave>", lambda _e: self.lbl_output_path.configure(text_color=ui.TEXT_MUTED))

        right_box = ctk.CTkFrame(hdr, fg_color="transparent")
        right_box.grid(row=0, column=1, padx=14, pady=10, sticky="e")

        self.lbl_session_badge = ctk.CTkLabel(
            right_box,
            text="  ● STANDBY  ",
            height=28,
            fg_color=ui.BG_ELEVATED,
            corner_radius=14,
            font=ui.ui_font(11, "bold"),
            text_color=ui.TEXT_SECONDARY,
        )
        self.lbl_session_badge.pack(side="left", padx=(0, 10))

        self.btn_oled_toggle = ctk.CTkButton(
            right_box,
            text="OLED Screen: ON",
            width=142,
            height=36,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            text_color=ui.TEXT_PRIMARY,
            font=ui.ui_font(12, "bold"),
            corner_radius=8,
            command=self.toggle_pixel_oled,
        )
        self.btn_oled_toggle.pack(side="left", padx=(0, 10))

        self.btn_record = ctk.CTkButton(
            right_box,
            text="▶ Start Recording",
            width=168,
            height=36,
            fg_color=ui.SUCCESS,
            hover_color=ui.SUCCESS_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(13, "bold"),
            corner_radius=6,
            command=self.toggle_recording,
        )
        self.btn_record.pack(side="left")

    def _set_session_badge(self, text: str, fg: str, text_color: str) -> None:
        self.lbl_session_badge.configure(text=f"  ● {text}  ", fg_color=fg, text_color=text_color)

    def _sync_record_button(self) -> None:
        running = bool(self._daemon_thread and self._daemon_thread.is_alive())
        if self._stopping:
            self.btn_record.configure(
                text="Stopping…",
                state="disabled",
                fg_color=ui.BTN_SECONDARY,
                hover_color=ui.BTN_SECONDARY,
                text_color=ui.TEXT_SECONDARY,
            )
        elif running:
            self.btn_record.configure(
                text="■ Stop Recording",
                state="normal",
                fg_color=ui.DANGER,
                hover_color=ui.DANGER_HOVER,
                text_color=ui.TEXT_PRIMARY,
            )
        else:
            self.btn_record.configure(
                text="▶ Start Recording",
                state="normal",
                fg_color=ui.SUCCESS,
                hover_color=ui.SUCCESS_HOVER,
                text_color=ui.ACCENT_TEXT,
            )

    def _make_status_card(
        self,
        parent: ctk.CTkFrame,
        col: int,
        title: str,
        initial: str,
        on_click: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        card = ctk.CTkFrame(
            parent,
            fg_color=ui.BG_SURFACE,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=6,
        )
        card.grid(row=0, column=col, padx=(0 if col == 0 else 6, 0), pady=0, sticky="ew")
        card.grid_columnconfigure(1, weight=1)

        accent_bar = ctk.CTkFrame(card, width=4, height=28, fg_color=ui.TEXT_MUTED, corner_radius=2)
        accent_bar.grid(row=0, column=0, rowspan=2, padx=(8, 8), pady=7, sticky="ns")

        title_lbl = ctk.CTkLabel(
            card,
            text=title,
            height=14,
            font=ui.mono_font(10, "bold"),
            text_color=ui.TEXT_MUTED,
        )
        title_lbl.grid(row=0, column=1, padx=(0, 10), pady=(6, 0), sticky="w")

        val_lbl = ctk.CTkLabel(
            card,
            text=initial,
            height=18,
            font=ui.ui_font(12, "bold"),
            text_color=ui.TEXT_PRIMARY,
        )
        val_lbl.grid(row=1, column=1, padx=(0, 10), pady=(1, 6), sticky="w")

        if on_click is not None:
            for widget in (card, accent_bar, title_lbl, val_lbl):
                widget.configure(cursor="hand2")
                widget.bind("<Button-1>", lambda _e, cb=on_click: cb())
                widget.bind("<Enter>", lambda _e, c=card: c.configure(border_color=ui.BORDER_STRONG))
                widget.bind("<Leave>", lambda _e, c=card: c.configure(border_color=ui.BORDER_SUBTLE))

        return {"card": card, "bar": accent_bar, "title": title_lbl, "value": val_lbl}

    def _set_status_card(self, card: dict[str, Any], text: str, bar_color: str, text_color: str) -> None:
        card["value"].configure(text=text, text_color=text_color)
        card["bar"].configure(fg_color=bar_color)

    def _build_status_bar(self) -> None:
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=1, column=0, padx=14, pady=(0, 8), sticky="ew")
        for c in range(4):
            bar.grid_columnconfigure(c, weight=1, uniform="status")

        self.card_voron = self._make_status_card(
            bar, 0, "PRINTER · MOONRAKER", "Standby (daemon stopped)", lambda: self._select_tab("Device")
        )
        self.card_pixel = self._make_status_card(
            bar, 1, "CAMERA DEVICE · ADB", "Checking…", lambda: self._select_tab("Device")
        )
        self.card_cam_app = self._make_status_card(
            bar, 2, "GCAM MOD", "Checking…", self._on_camera_card_clicked
        )
        self.card_klipper = self._make_status_card(
            bar, 3, "KLIPPER TRIGGER", "Disabled", lambda: self._select_tab("Capture")
        )

    def _on_camera_card_clicked(self) -> None:
        if not self._camera_focused:
            self._focus_open_camera()
        else:
            self._select_tab("Camera")

    def _build_main_columns(self) -> None:
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=2, column=0, padx=14, pady=(0, 12), sticky="nsew")
        main.grid_columnconfigure(0, weight=1)
        main.grid_columnconfigure(1, weight=0, minsize=480)
        main.grid_rowconfigure(0, weight=1)

        self._build_left_monitor(main)
        self._build_right_sidebar(main)

    # ------------------------------------------------------------------ Left Monitor

    def _build_left_monitor(self, parent: ctk.CTkFrame) -> None:
        left = ctk.CTkFrame(
            parent,
            fg_color=ui.BG_SURFACE,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=8,
        )
        left.grid(row=0, column=0, padx=(0, 10), sticky="nsew")
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(1, weight=1)

        # Row 0: Monitor Toolbar
        hdr = ctk.CTkFrame(left, fg_color="transparent")
        hdr.grid(row=0, column=0, padx=14, pady=(12, 8), sticky="ew")
        hdr.grid_columnconfigure(0, weight=1)

        title_wrap = ctk.CTkFrame(hdr, fg_color="transparent")
        title_wrap.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_wrap,
            text="Live Monitor",
            font=ui.ui_font(15, "bold"),
            text_color=ui.TEXT_PRIMARY,
        ).pack(side="left", padx=(0, 10))
        self.lbl_preview_source = ctk.CTkLabel(
            title_wrap,
            text="  Standby  ",
            height=22,
            fg_color=ui.BG_ELEVATED,
            corner_radius=6,
            font=ui.ui_font(11, "bold"),
            text_color=ui.TEXT_SECONDARY,
        )
        self.lbl_preview_source.pack(side="left")

        ctrl_box = ctk.CTkFrame(hdr, fg_color="transparent")
        ctrl_box.grid(row=0, column=1, sticky="e")

        ctk.CTkLabel(ctrl_box, text="Auto every", font=ui.ui_font(11), text_color=ui.TEXT_SECONDARY).pack(side="left")
        self.var_preview_every = ctk.StringVar(value="10")
        ctk.CTkEntry(
            ctrl_box,
            textvariable=self.var_preview_every,
            width=42,
            height=28,
            fg_color=ui.BG_ELEVATED,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(11, "bold"),
            justify="center",
        ).pack(side="left", padx=5)
        ctk.CTkLabel(ctrl_box, text="layers", font=ui.ui_font(11), text_color=ui.TEXT_SECONDARY).pack(
            side="left", padx=(0, 10)
        )

        self.btn_quick_snap = ctk.CTkButton(
            ctrl_box,
            text="Test Snap",
            width=88,
            height=28,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=self._run_test_snap_exif,
        )
        self.btn_quick_snap.pack(side="left", padx=(0, 6))

        self.btn_refresh_preview = ctk.CTkButton(
            ctrl_box,
            text="Refresh",
            width=78,
            height=28,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(11, "bold"),
            command=self.refresh_preview_now,
        )
        self.btn_refresh_preview.pack(side="left", padx=(0, 6))

        self.btn_open_full = ctk.CTkButton(
            ctrl_box,
            text="Full Size ↗",
            width=88,
            height=28,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            state="disabled",
            font=ui.ui_font(11, "bold"),
            command=self._open_preview_full_size,
        )
        self.btn_open_full.pack(side="left")

        # Row 1: Preview Stage
        self.preview_box = ctk.CTkFrame(
            left,
            fg_color=ui.BG_WELL,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=6,
        )
        self.preview_box.grid(row=1, column=0, padx=14, pady=0, sticky="nsew")
        self.preview_box.grid_propagate(False)
        self.preview_box.grid_columnconfigure(0, weight=1)
        self.preview_box.grid_rowconfigure(0, weight=1)
        self.preview_box.bind("<Configure>", self._on_preview_resize)

        self.lbl_preview = ctk.CTkLabel(self.preview_box, text="", cursor="hand2")
        self.lbl_preview.bind("<Button-1>", lambda _e: self._open_preview_full_size())

        self.empty_state_frame = ctk.CTkFrame(self.preview_box, fg_color="transparent")
        self.empty_state_frame.grid(row=0, column=0)

        empty_pil = ui.create_empty_camera_icon(56)
        self._empty_icon_ref = ctk.CTkImage(light_image=empty_pil, dark_image=empty_pil, size=(56, 56))
        ctk.CTkLabel(self.empty_state_frame, image=self._empty_icon_ref, text="").pack(pady=(0, 8))
        ctk.CTkLabel(
            self.empty_state_frame,
            text="No Frame Captured Yet",
            font=ui.ui_font(15, "bold"),
            text_color=ui.TEXT_PRIMARY,
        ).pack(pady=(0, 4))
        ctk.CTkLabel(
            self.empty_state_frame,
            text="Frame your build plate or take a test snap to inspect EXIF & exposure lock.\nDuring a print, live stills auto-refresh here.",
            font=ui.ui_font(12),
            text_color=ui.TEXT_MUTED,
            justify="center",
        ).pack(pady=(0, 14))

        empty_btns = ctk.CTkFrame(self.empty_state_frame, fg_color="transparent")
        empty_btns.pack()
        ctk.CTkButton(
            empty_btns,
            text="Frame Camera (scrcpy)",
            width=172,
            height=32,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(12, "bold"),
            command=self._launch_framing_scrcpy,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            empty_btns,
            text="Take Test Snap",
            width=142,
            height=32,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(12, "bold"),
            command=self._run_test_snap_exif,
        ).pack(side="left")

        # Row 2: 4-Tile Telemetry KPI Strip
        stats = ctk.CTkFrame(left, fg_color="transparent")
        stats.grid(row=2, column=0, padx=14, pady=(10, 6), sticky="ew")
        for c in range(4):
            stats.grid_columnconfigure(c, weight=1, uniform="kpi")

        self.lbl_frames = self._make_kpi_tile(stats, 0, "FRAMES", "0 (0.0s)")
        self.lbl_dcim = self._make_kpi_tile(stats, 1, "PHONE DCIM", "—")
        self.lbl_layer = self._make_kpi_tile(stats, 2, "LAYER", "—")
        self.lbl_last_snap = self._make_kpi_tile(stats, 3, "LAST CAPTURE", "—")

        # Row 3: EXIF & Lock Diagnostics Bar
        exif_box = ctk.CTkFrame(
            left,
            fg_color=ui.BG_ELEVATED,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=6,
        )
        exif_box.grid(row=3, column=0, padx=14, pady=(0, 12), sticky="ew")
        exif_box.grid_columnconfigure(0, weight=1)

        self.lbl_exif = ctk.CTkLabel(
            exif_box,
            text="EXIF: Run 'Test Snap + EXIF Check' before printing",
            height=16,
            font=ui.mono_font(11),
            text_color=ui.TEXT_SECONDARY,
            anchor="w",
            justify="left",
            wraplength=700,
        )
        self.lbl_exif.grid(row=0, column=0, padx=12, pady=(6, 1), sticky="ew")

        self.lbl_exif_warn = ctk.CTkLabel(
            exif_box,
            text="",
            height=16,
            font=ui.ui_font(11, "bold"),
            text_color=ui.WARN_TEXT,
            anchor="w",
            justify="left",
            wraplength=700,
        )
        self.lbl_exif_warn.grid(row=1, column=0, padx=12, pady=(0, 6), sticky="ew")

        self.btn_quick_flicker = ctk.CTkButton(
            exif_box,
            text="Run Flicker Test",
            width=126,
            height=28,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=self._run_flicker_drift_test,
        )

        def _sync_exif_wrap(event: Any) -> None:
            wrap = max(int(event.width) - 160, 280)
            self.lbl_exif.configure(wraplength=wrap)
            self.lbl_exif_warn.configure(wraplength=wrap)

        exif_box.bind("<Configure>", _sync_exif_wrap)

    def _make_kpi_tile(self, parent: ctk.CTkFrame, col: int, label: str, initial: str) -> ctk.CTkLabel:
        tile = ctk.CTkFrame(
            parent,
            fg_color=ui.BG_ELEVATED,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=6,
        )
        tile.grid(row=0, column=col, padx=(0 if col == 0 else 6, 0), sticky="ew")
        ctk.CTkLabel(
            tile,
            text=label,
            height=14,
            font=ui.mono_font(10, "bold"),
            text_color=ui.TEXT_MUTED,
        ).pack(anchor="w", padx=10, pady=(5, 0))
        val = ctk.CTkLabel(
            tile,
            text=initial,
            height=18,
            font=ui.mono_font(12, "bold"),
            text_color=ui.TEXT_PRIMARY,
        )
        val.pack(anchor="w", padx=10, pady=(1, 5))
        return val

    # ------------------------------------------------------------------ Right Inspector & Log

    def _build_right_sidebar(self, parent: ctk.CTkFrame) -> None:
        sidebar = ctk.CTkFrame(parent, fg_color="transparent", width=480)
        sidebar.grid(row=0, column=1, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.grid_columnconfigure(0, weight=1)
        sidebar.grid_rowconfigure(0, weight=1)
        sidebar.grid_rowconfigure(1, weight=0)

        inspector = ctk.CTkFrame(
            sidebar,
            fg_color=ui.BG_SURFACE,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=8,
        )
        inspector.grid(row=0, column=0, pady=(0, 8), sticky="nsew")
        inspector.grid_columnconfigure(0, weight=1)
        inspector.grid_rowconfigure(1, weight=1)

        nav_wrap = ctk.CTkFrame(inspector, fg_color="transparent")
        nav_wrap.grid(row=0, column=0, padx=12, pady=(10, 6), sticky="ew")
        nav_wrap.grid_columnconfigure(0, weight=1)

        self.seg_tabs = ctk.CTkSegmentedButton(
            nav_wrap,
            values=["Camera", "Capture", "Device"],
            height=32,
            fg_color=ui.BG_WELL,
            selected_color=ui.ACCENT,
            selected_hover_color=ui.ACCENT_HOVER,
            unselected_color=ui.BG_WELL,
            unselected_hover_color=ui.BG_ELEVATED,
            text_color=ui.TEXT_PRIMARY,
            font=ui.ui_font(12, "bold"),
            command=self._select_tab,
        )
        self.seg_tabs.grid(row=0, column=0, sticky="ew")

        self.tab_container = ctk.CTkFrame(inspector, fg_color="transparent")
        self.tab_container.grid(row=1, column=0, padx=6, pady=(0, 6), sticky="nsew")
        self.tab_container.grid_columnconfigure(0, weight=1)
        self.tab_container.grid_rowconfigure(0, weight=1)

        self.tab_frames: dict[str, ctk.CTkFrame] = {}
        for name in ("Camera", "Capture", "Device"):
            f = ctk.CTkFrame(self.tab_container, fg_color="transparent")
            f.grid(row=0, column=0, sticky="nsew")
            self.tab_frames[name] = f

        self._build_camera_tab(self.tab_frames["Camera"])
        self._build_capture_tab(self.tab_frames["Capture"])
        self._build_device_tab(self.tab_frames["Device"])
        self._build_log_panel(sidebar)

    def _select_tab(self, name: str) -> None:
        if name not in self.tab_frames:
            return
        self.seg_tabs.set(name)
        ui.sync_segmented_text_colors(self.seg_tabs)
        for key, frame in self.tab_frames.items():
            if key == name:
                frame.tkraise()

    def _section_card(self, parent: ctk.CTkFrame, title: str, row: int, pady: tuple[int, int] = (0, 8)) -> ctk.CTkFrame:
        card = ctk.CTkFrame(
            parent,
            fg_color=ui.BG_ELEVATED,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=6,
        )
        card.grid(row=row, column=0, padx=6, pady=pady, sticky="ew")
        card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            card,
            text=title.upper(),
            font=ui.mono_font(10, "bold"),
            text_color=ui.TEXT_MUTED,
        ).grid(row=0, column=0, columnspan=4, padx=12, pady=(9, 4), sticky="w")
        return card

    # ------------------------------------------------------------------ Camera Tab

    def _build_camera_tab(self, tab: ctk.CTkFrame) -> None:
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=1)

        scroll = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        scroll.grid(row=0, column=0, sticky="nsew")
        scroll.grid_columnconfigure(0, weight=1)

        # Card 1: Camera Backend
        app_card = self._section_card(scroll, "Camera Backend", row=0, pady=(4, 8))
        app_card.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(app_card, text="Active App", font=ui.ui_font(12)).grid(
            row=1, column=0, padx=(12, 8), pady=(2, 10), sticky="w"
        )
        self.var_camera_choice = ctk.StringVar(value="GCam Mod (HDR+ + Pro Controls)")
        self.opt_camera_app = ctk.CTkOptionMenu(
            app_card,
            variable=self.var_camera_choice,
            values=list(CAMERA_CHOICE_MAP.keys()),
            fg_color=ui.BG_SURFACE,
            button_color=ui.BTN_SECONDARY,
            button_hover_color=ui.BTN_SECONDARY_HOVER,
            height=30,
            command=self._on_camera_app_changed,
        )
        self.opt_camera_app.grid(row=1, column=1, padx=(0, 12), pady=(2, 10), sticky="ew")

        # Card 2: Guided Pre-Print Setup
        prep_card = self._section_card(scroll, "Pre-Print Verification Flow", row=1, pady=(0, 8))
        prep_card.grid_columnconfigure(0, weight=1)

        ctk.CTkButton(
            prep_card,
            text="1. Frame & Lock Camera (scrcpy — Screen Off)",
            height=34,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(12, "bold"),
            command=self._launch_framing_scrcpy,
        ).grid(row=1, column=0, padx=12, pady=(2, 6), sticky="ew")

        row_tests = ctk.CTkFrame(prep_card, fg_color="transparent")
        row_tests.grid(row=2, column=0, padx=12, pady=(0, 10), sticky="ew")
        row_tests.grid_columnconfigure((0, 1), weight=1)

        self.btn_test_snap = ctk.CTkButton(
            row_tests,
            text="2. Test Snap + EXIF",
            height=34,
            fg_color=ui.SUCCESS,
            hover_color=ui.SUCCESS_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(12, "bold"),
            command=self._run_test_snap_exif,
        )
        self.btn_test_snap.grid(row=0, column=0, padx=(0, 5), sticky="ew")

        self.btn_flicker_test = ctk.CTkButton(
            row_tests,
            text="3. 2-Frame Drift Test",
            height=34,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(12, "bold"),
            command=self._run_flicker_drift_test,
        )
        self.btn_flicker_test.grid(row=0, column=1, padx=(5, 0), sticky="ew")

        # Dynamic Backend Cards (row 2)
        self.var_keepalive = ctk.BooleanVar(value=True)
        self.var_preprint_keepalive = ctk.BooleanVar(value=True)

        # --- Card A: Modded GCam ---
        self.gcam_card = self._section_card(scroll, "Modded GCam (HDR+ & Pro Controls)", row=2, pady=(0, 6))
        self.gcam_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(self.gcam_card, text="Package", font=ui.ui_font(12)).grid(
            row=1, column=0, padx=(12, 8), pady=4, sticky="w"
        )
        self.var_gcam_pkg = ctk.StringVar(value="com.google.android.GoogleCameraEng")
        ctk.CTkEntry(
            self.gcam_card,
            textvariable=self.var_gcam_pkg,
            height=28,
            fg_color=ui.BG_SURFACE,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(11),
        ).grid(row=1, column=1, padx=(0, 12), pady=4, sticky="ew")

        gcam_btns = ctk.CTkFrame(self.gcam_card, fg_color="transparent")
        gcam_btns.grid(row=2, column=0, columnspan=2, padx=12, pady=(4, 6), sticky="ew")
        gcam_btns.grid_columnconfigure((0, 1, 2), weight=1)
        ctk.CTkButton(
            gcam_btns,
            text="Install APK…",
            height=28,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(11, "bold"),
            command=self._install_gcam_apk_dialog,
        ).grid(row=0, column=0, padx=(0, 4), sticky="ew")
        ctk.CTkButton(
            gcam_btns,
            text="Auto-Detect",
            height=28,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=self._detect_gcam_package,
        ).grid(row=0, column=1, padx=4, sticky="ew")
        ctk.CTkButton(
            gcam_btns,
            text="Guide",
            height=28,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=self._open_gcam_download_guide,
        ).grid(row=0, column=2, padx=(4, 0), sticky="ew")

        ctk.CTkSwitch(
            self.gcam_card,
            text="Keep-alive watchdog (prevents idle close while OLED off)",
            variable=self.var_keepalive,
            progress_color=ui.ACCENT,
            font=ui.ui_font(11),
            command=self._save_camera_backend_config,
        ).grid(row=3, column=0, columnspan=2, padx=12, pady=(4, 2), sticky="w")

        ctk.CTkSwitch(
            self.gcam_card,
            text="Pre-print keep-alive before recording starts (45s)",
            variable=self.var_preprint_keepalive,
            progress_color=ui.ACCENT,
            font=ui.ui_font(11),
            command=self._save_camera_backend_config,
        ).grid(row=4, column=0, columnspan=2, padx=12, pady=(2, 6), sticky="w")

        ctk.CTkLabel(
            self.gcam_card,
            text=(
                "Checklist (DCIM/Camera):\n"
                "• Pro Controls: lock Manual Focus, ISO, Shutter & White Balance\n"
                "• Volume key -> Shutter · Top Shot, Macro Focus, Auto Night Sight OFF\n"
                "• Ultra HDR OFF · RAW/JPEG OFF · Aspect Ratio 4:3 (4080×3072)"
            ),
            font=ui.ui_font(11),
            text_color=ui.TEXT_SECONDARY,
            justify="left",
        ).grid(row=5, column=0, columnspan=2, padx=12, pady=(2, 10), sticky="w")

        # --- Card B: Stock Pixel Camera ---
        self.pixel_cam_card = self._section_card(scroll, "Stock Pixel Camera (Google HDR+)", row=2, pady=(0, 6))
        self.pixel_cam_card.grid_columnconfigure(0, weight=1)
        ctk.CTkSwitch(
            self.pixel_cam_card,
            text="Pre-print keep-alive before recording starts (45s)",
            variable=self.var_preprint_keepalive,
            progress_color=ui.ACCENT,
            font=ui.ui_font(11),
            command=self._save_camera_backend_config,
        ).grid(row=1, column=0, padx=12, pady=(2, 6), sticky="w")
        ctk.CTkLabel(
            self.pixel_cam_card,
            text=(
                "Checklist (/sdcard/DCIM/Camera):\n"
                "• Gestures -> Volume key action: Shutter\n"
                "• Turn OFF: Top Shot, Macro Focus, Auto Night Sight, Ultra HDR, RAW\n"
                "• Long-press build plate center in viewfinder to lock AE/AF"
            ),
            font=ui.ui_font(11),
            text_color=ui.TEXT_SECONDARY,
            justify="left",
        ).grid(row=2, column=0, padx=12, pady=(2, 10), sticky="w")

        # --- Card C: Open Camera XML Presets ---
        self.xml_card = self._section_card(scroll, "Open Camera XML Presets", row=2, pady=(0, 6))
        self.xml_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(self.xml_card, text="On Phone", font=ui.ui_font(12)).grid(
            row=1, column=0, padx=(12, 8), pady=4, sticky="w"
        )
        self.var_pixel_xml = ctk.StringVar(value="(click Refresh)")
        self.opt_pixel_xml = ctk.CTkOptionMenu(
            self.xml_card,
            variable=self.var_pixel_xml,
            values=["(click Refresh)"],
            fg_color=ui.BG_SURFACE,
            button_color=ui.BTN_SECONDARY,
            height=28,
        )
        self.opt_pixel_xml.grid(row=1, column=1, padx=(0, 12), pady=4, sticky="ew")

        ctk.CTkLabel(self.xml_card, text="Local PC", font=ui.ui_font(12)).grid(
            row=2, column=0, padx=(12, 8), pady=4, sticky="w"
        )
        self.var_local_xml = ctk.StringVar(value="(none saved)")
        self.opt_local_xml = ctk.CTkOptionMenu(
            self.xml_card,
            variable=self.var_local_xml,
            values=["(none saved)"],
            fg_color=ui.BG_SURFACE,
            button_color=ui.BTN_SECONDARY,
            height=28,
        )
        self.opt_local_xml.grid(row=2, column=1, padx=(0, 12), pady=4, sticky="ew")

        xml_btns = ctk.CTkFrame(self.xml_card, fg_color="transparent")
        xml_btns.grid(row=3, column=0, columnspan=2, padx=12, pady=(6, 10), sticky="ew")
        xml_btns.grid_columnconfigure((0, 1, 2), weight=1)
        ctk.CTkButton(
            xml_btns,
            text="Pull XML",
            height=28,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            command=self._pull_xml_preset,
        ).grid(row=0, column=0, padx=(0, 4), sticky="ew")
        ctk.CTkButton(
            xml_btns,
            text="Push XML",
            height=28,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(11, "bold"),
            command=self._push_xml_preset,
        ).grid(row=0, column=1, padx=4, sticky="ew")
        ctk.CTkButton(
            xml_btns,
            text="Refresh",
            height=28,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            command=self._refresh_xml_lists,
        ).grid(row=0, column=2, padx=(4, 0), sticky="ew")

    # ------------------------------------------------------------------ Capture Tab

    def _build_capture_tab(self, tab: ctk.CTkFrame) -> None:
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=0)

        scroll = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        scroll.grid(row=0, column=0, sticky="nsew")
        scroll.grid_columnconfigure(0, weight=1)

        # Initialize form variables
        self.var_mode = ctk.StringVar(value="layer")
        self.var_park = ctk.BooleanVar(value=True)
        self.var_park_x = ctk.StringVar(value="240.0")
        self.var_park_y = ctk.StringVar(value="240.0")
        self.var_retract = ctk.StringVar(value="0.8")
        self.var_zhop = ctk.StringVar(value="0.4")
        self.var_dwell = ctk.StringVar(value="800")
        self.var_skip = ctk.StringVar(value="1")
        self.var_interval = ctk.StringVar(value="15")
        self.var_aspect = ctk.StringVar(value=ASPECT_LABELS[0])
        self.var_fps = ctk.StringVar(value="30")
        self.var_crf = ctk.StringVar(value="15")
        self.var_delete_pull = ctk.BooleanVar(value=True)
        self.var_auto_off_oled = ctk.BooleanVar(value=False)
        self.var_deflicker = ctk.BooleanVar(value=False)
        self.var_base_dir = ctk.StringVar(value=str(self.config_data["output"]["base_dir"]))

        # Card 1: Profile Templates (loads immediately on select)
        prof_card = self._section_card(scroll, "Preset Template", row=0, pady=(4, 8))
        prof_card.grid_columnconfigure(0, weight=1)

        prof_row = ctk.CTkFrame(prof_card, fg_color="transparent")
        prof_row.grid(row=1, column=0, padx=12, pady=(0, 10), sticky="ew")
        prof_row.grid_columnconfigure(0, weight=1)

        self.var_profile = ctk.StringVar(value=next(iter(self.profiles.keys())))
        self.opt_profile = ctk.CTkOptionMenu(
            prof_row,
            variable=self.var_profile,
            values=list(self.profiles.keys()),
            fg_color=ui.BG_SURFACE,
            button_color=ui.BTN_SECONDARY,
            height=30,
            command=self._on_profile_selected,
        )
        self.opt_profile.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        ctk.CTkButton(
            prof_row,
            text="Save As…",
            width=74,
            height=30,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=self._save_profile_as,
        ).grid(row=0, column=1, padx=(0, 5))

        self.btn_del_profile = ctk.CTkButton(
            prof_row,
            text="Delete",
            width=60,
            height=30,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.DANGER_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=self._delete_selected_profile,
        )
        self.btn_del_profile.grid(row=0, column=2)

        # Card 2: Trigger & Toolhead Motion
        motion_card = self._section_card(scroll, "Trigger & Toolhead Motion", row=1, pady=(0, 8))
        motion_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(motion_card, text="Capture Mode", font=ui.ui_font(11), text_color=ui.TEXT_SECONDARY).grid(
            row=1, column=0, padx=12, pady=(0, 4), sticky="w"
        )
        self.seg_mode = ctk.CTkSegmentedButton(
            motion_card,
            values=list(MODE_LABEL_TO_KEY.keys()),
            height=30,
            fg_color=ui.BG_WELL,
            selected_color=ui.ACCENT,
            selected_hover_color=ui.ACCENT_HOVER,
            unselected_color=ui.BG_WELL,
            font=ui.ui_font(12, "bold"),
            command=self._on_mode_segment_changed,
        )
        self.seg_mode.grid(row=2, column=0, padx=12, pady=(0, 8), sticky="ew")

        # Conditional Mode Parameter Frame (shows Layer Skip OR Interval)
        self.mode_param_row = ctk.CTkFrame(motion_card, fg_color="transparent")
        self.mode_param_row.grid(row=3, column=0, padx=12, pady=(0, 8), sticky="ew")
        self.mode_param_row.grid_columnconfigure(1, weight=1)

        self.lbl_skip = ctk.CTkLabel(self.mode_param_row, text="Capture Every N Layers", font=ui.ui_font(12))
        self.ent_skip = ctk.CTkEntry(
            self.mode_param_row,
            textvariable=self.var_skip,
            height=28,
            width=90,
            fg_color=ui.BG_SURFACE,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(12),
        )
        self.lbl_interval = ctk.CTkLabel(self.mode_param_row, text="Interval (seconds)", font=ui.ui_font(12))
        self.ent_interval = ctk.CTkEntry(
            self.mode_param_row,
            textvariable=self.var_interval,
            height=28,
            width=90,
            fg_color=ui.BG_SURFACE,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(12),
        )

        self.sw_park = ctk.CTkSwitch(
            motion_card,
            text="Park toolhead before each capture",
            variable=self.var_park,
            progress_color=ui.ACCENT,
            font=ui.ui_font(12, "bold"),
            command=self._on_park_toggled,
        )
        self.sw_park.grid(row=4, column=0, padx=12, pady=(0, 6), sticky="w")

        self.park_fields_frame = ctk.CTkFrame(
            motion_card,
            fg_color=ui.BG_SURFACE,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=6,
        )
        self.park_fields_frame.grid(row=5, column=0, padx=12, pady=(0, 8), sticky="ew")
        self.park_fields_frame.grid_columnconfigure((1, 3), weight=1)

        self._labeled_entry(self.park_fields_frame, 0, 0, "Park X (mm)", self.var_park_x)
        self._labeled_entry(self.park_fields_frame, 0, 2, "Park Y (mm)", self.var_park_y)
        self._labeled_entry(self.park_fields_frame, 1, 0, "Retract (mm)", self.var_retract)
        self._labeled_entry(self.park_fields_frame, 1, 2, "Z-Hop (mm)", self.var_zhop)

        dwell_row = ctk.CTkFrame(motion_card, fg_color="transparent")
        dwell_row.grid(row=6, column=0, padx=12, pady=(0, 10), sticky="ew")
        dwell_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(dwell_row, text="Shutter Dwell (ms)", font=ui.ui_font(12)).grid(
            row=0, column=0, padx=(0, 10), sticky="w"
        )
        ctk.CTkEntry(
            dwell_row,
            textvariable=self.var_dwell,
            height=28,
            fg_color=ui.BG_SURFACE,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(12),
        ).grid(row=0, column=1, sticky="ew")

        # Card 3: Video & Output
        out_card = self._section_card(scroll, "Video & Output", row=2, pady=(0, 6))
        out_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(out_card, text="Aspect Ratio", font=ui.ui_font(11), text_color=ui.TEXT_SECONDARY).grid(
            row=1, column=0, padx=12, pady=(0, 4), sticky="w"
        )
        self.seg_aspect = ctk.CTkSegmentedButton(
            out_card,
            values=list(ASPECT_LABELS),
            height=30,
            fg_color=ui.BG_WELL,
            selected_color=ui.ACCENT,
            selected_hover_color=ui.ACCENT_HOVER,
            unselected_color=ui.BG_WELL,
            font=ui.ui_font(12, "bold"),
            command=self._on_aspect_segment_changed,
        )
        self.seg_aspect.grid(row=2, column=0, padx=12, pady=(0, 8), sticky="ew")

        fps_crf_row = ctk.CTkFrame(out_card, fg_color="transparent")
        fps_crf_row.grid(row=3, column=0, padx=12, pady=(0, 8), sticky="ew")
        fps_crf_row.grid_columnconfigure((1, 3), weight=1)
        ctk.CTkLabel(fps_crf_row, text="FPS", font=ui.ui_font(12)).grid(row=0, column=0, padx=(0, 6), sticky="w")
        ctk.CTkEntry(
            fps_crf_row,
            textvariable=self.var_fps,
            height=28,
            fg_color=ui.BG_SURFACE,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(12),
        ).grid(row=0, column=1, padx=(0, 12), sticky="ew")
        ctk.CTkLabel(fps_crf_row, text="Quality (CRF)", font=ui.ui_font(12)).grid(row=0, column=2, padx=(0, 6), sticky="w")
        ctk.CTkEntry(
            fps_crf_row,
            textvariable=self.var_crf,
            height=28,
            fg_color=ui.BG_SURFACE,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(12),
        ).grid(row=0, column=3, sticky="ew")

        dir_row = ctk.CTkFrame(out_card, fg_color="transparent")
        dir_row.grid(row=4, column=0, padx=12, pady=(0, 8), sticky="ew")
        dir_row.grid_columnconfigure(0, weight=1)
        ctk.CTkEntry(
            dir_row,
            textvariable=self.var_base_dir,
            height=28,
            fg_color=ui.BG_SURFACE,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(11),
        ).grid(row=0, column=0, padx=(0, 6), sticky="ew")
        ctk.CTkButton(
            dir_row,
            text="Browse…",
            width=80,
            height=28,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=self._browse_output_dir,
        ).grid(row=0, column=1)

        ctk.CTkSwitch(
            out_card,
            text="Delete verified stills from phone after pull",
            variable=self.var_delete_pull,
            progress_color=ui.ACCENT,
            font=ui.ui_font(11),
        ).grid(row=5, column=0, padx=12, pady=(2, 4), sticky="w")

        ctk.CTkSwitch(
            out_card,
            text="Auto-off phone OLED when recording starts",
            variable=self.var_auto_off_oled,
            progress_color=ui.ACCENT,
            font=ui.ui_font(11),
        ).grid(row=6, column=0, padx=12, pady=(2, 4), sticky="w")

        ctk.CTkSwitch(
            out_card,
            text="Apply FFmpeg Deflicker (smooth HDR+ brightness)",
            variable=self.var_deflicker,
            progress_color=ui.ACCENT,
            font=ui.ui_font(11),
        ).grid(row=7, column=0, padx=12, pady=(2, 10), sticky="w")

        # Sticky Footer inside Capture Tab
        footer = ctk.CTkFrame(
            tab,
            fg_color=ui.BG_ELEVATED,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=6,
        )
        footer.grid(row=1, column=0, padx=6, pady=(6, 4), sticky="ew")
        footer.grid_columnconfigure(0, weight=1)

        self.lbl_capture_status = ctk.CTkLabel(
            footer,
            text="✓ Settings synced",
            font=ui.ui_font(11, "bold"),
            text_color=ui.SUCCESS_TEXT,
            anchor="w",
        )
        self.lbl_capture_status.grid(row=0, column=0, padx=12, pady=(7, 2), sticky="ew")

        self.btn_save_apply = ctk.CTkButton(
            footer,
            text="Save & Apply to Printer",
            height=36,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(13, "bold"),
            corner_radius=6,
            command=self._save_and_apply_settings,
        )
        self.btn_save_apply.grid(row=1, column=0, padx=12, pady=(2, 10), sticky="ew")

        # Register dirty-tracking traces
        for var in (
            self.var_mode,
            self.var_park,
            self.var_park_x,
            self.var_park_y,
            self.var_retract,
            self.var_zhop,
            self.var_dwell,
            self.var_skip,
            self.var_interval,
            self.var_aspect,
            self.var_fps,
            self.var_crf,
            self.var_delete_pull,
            self.var_auto_off_oled,
            self.var_deflicker,
            self.var_base_dir,
            self.var_preview_every,
        ):
            var.trace_add("write", self._on_capture_var_changed)

    def _labeled_entry(
        self, parent: ctk.CTkFrame, row: int, col: int, label: str, var: ctk.StringVar
    ) -> ctk.CTkEntry:
        ctk.CTkLabel(parent, text=label, font=ui.ui_font(11), text_color=ui.TEXT_SECONDARY).grid(
            row=row, column=col, padx=(10, 6), pady=6, sticky="w"
        )
        ent = ctk.CTkEntry(
            parent,
            textvariable=var,
            height=28,
            fg_color=ui.BG_ELEVATED,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(12),
        )
        ent.grid(row=row, column=col + 1, padx=(0, 10), pady=6, sticky="ew")
        return ent

    def _sync_conditional_capture_fields(self) -> None:
        mode = self.var_mode.get().strip().lower()
        self.lbl_skip.grid_forget()
        self.ent_skip.grid_forget()
        self.lbl_interval.grid_forget()
        self.ent_interval.grid_forget()

        if mode == "interval":
            self.lbl_interval.grid(row=0, column=0, padx=(0, 10), sticky="w")
            self.ent_interval.grid(row=0, column=1, sticky="ew")
        else:
            self.lbl_skip.grid(row=0, column=0, padx=(0, 10), sticky="w")
            self.ent_skip.grid(row=0, column=1, sticky="ew")

        if self.var_park.get():
            self.park_fields_frame.grid(row=5, column=0, padx=12, pady=(0, 8), sticky="ew")
        else:
            self.park_fields_frame.grid_forget()

        self._sync_profile_delete_button()

    def _sync_profile_delete_button(self) -> None:
        name = self.var_profile.get()
        is_builtin = name in ah.DEFAULT_PROFILES
        self.btn_del_profile.configure(
            state="disabled" if is_builtin else "normal",
            fg_color=ui.BG_SURFACE if is_builtin else ui.BTN_SECONDARY,
        )

    def _on_mode_segment_changed(self, label: str) -> None:
        self.var_mode.set(MODE_LABEL_TO_KEY.get(label, "layer"))
        ui.sync_segmented_text_colors(self.seg_mode)
        self._sync_conditional_capture_fields()

    def _on_aspect_segment_changed(self, label: str) -> None:
        self.var_aspect.set(label)
        ui.sync_segmented_text_colors(self.seg_aspect)

    def _on_park_toggled(self) -> None:
        self._sync_conditional_capture_fields()

    def _on_capture_var_changed(self, *_args: Any) -> None:
        if self._suppress_dirty_trace:
            return
        self._refresh_dirty_indicator()

    def _refresh_dirty_indicator(self) -> None:
        raw = self._collect_raw_capture_fields()
        parsed, err = ah.validate_capture_settings(raw)
        if err:
            self._capture_dirty = True
            self.lbl_capture_status.configure(text=f"⚠ {err}", text_color=ui.DANGER_TEXT)
            return
        assert parsed is not None
        if self._saved_capture_snapshot and ah.settings_differ(parsed, self._saved_capture_snapshot):
            self._capture_dirty = True
            self.lbl_capture_status.configure(
                text="● Unsaved changes — click Save & Apply to sync", text_color=ui.WARN_TEXT
            )
        else:
            self._capture_dirty = False
            self.lbl_capture_status.configure(text="✓ Settings synced", text_color=ui.SUCCESS_TEXT)

    # ------------------------------------------------------------------ Device Tab

    def _build_device_tab(self, tab: ctk.CTkFrame) -> None:
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=1)

        scroll = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        scroll.grid(row=0, column=0, sticky="nsew")
        scroll.grid_columnconfigure(0, weight=1)

        # Card 1: Phone ADB Connection
        wifi_card = self._section_card(scroll, "Camera Phone (ADB USB ↔ Wi-Fi)", row=0, pady=(4, 8))
        wifi_card.grid_columnconfigure(1, weight=1)

        self.lbl_wifi_status = ctk.CTkLabel(
            wifi_card,
            text="Current: USB (auto-detect)",
            font=ui.ui_font(11, "bold"),
            text_color=ui.TEXT_SECONDARY,
        )
        self.lbl_wifi_status.grid(row=1, column=0, columnspan=3, padx=12, pady=(0, 8), sticky="w")

        self.btn_switch_wifi = ctk.CTkButton(
            wifi_card,
            text="Switch to Wi-Fi ADB (1-Click)",
            height=34,
            fg_color=ui.SUCCESS,
            hover_color=ui.SUCCESS_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(12, "bold"),
            command=self._switch_to_wifi_adb,
        )
        self.btn_switch_wifi.grid(row=2, column=0, columnspan=3, padx=12, pady=(0, 8), sticky="ew")

        ctk.CTkLabel(wifi_card, text="Wi-Fi IP:Port", font=ui.ui_font(12)).grid(
            row=3, column=0, padx=(12, 8), pady=4, sticky="w"
        )
        self.var_wifi_addr = ctk.StringVar(value="")
        ctk.CTkEntry(
            wifi_card,
            textvariable=self.var_wifi_addr,
            placeholder_text="e.g. 192.168.1.50:5555",
            height=28,
            fg_color=ui.BG_SURFACE,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(11),
        ).grid(row=3, column=1, columnspan=2, padx=(0, 12), pady=4, sticky="ew")

        wifi_row = ctk.CTkFrame(wifi_card, fg_color="transparent")
        wifi_row.grid(row=4, column=0, columnspan=3, padx=12, pady=(6, 10), sticky="ew")
        wifi_row.grid_columnconfigure((0, 1, 2), weight=1)
        ctk.CTkButton(
            wifi_row,
            text="Reconnect",
            height=28,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            command=self._reconnect_wifi_adb,
        ).grid(row=0, column=0, padx=(0, 4), sticky="ew")
        ctk.CTkButton(
            wifi_row,
            text="Switch to USB",
            height=28,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            command=self._switch_to_usb_adb,
        ).grid(row=0, column=1, padx=4, sticky="ew")
        ctk.CTkButton(
            wifi_row,
            text="Pair No-USB…",
            height=28,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(11, "bold"),
            command=self._open_wireless_pair_dialog,
        ).grid(row=0, column=2, padx=(4, 0), sticky="ew")

        # Card 2: Printer / Moonraker Connection
        mr_card = self._section_card(scroll, "Printer Connection (Moonraker)", row=1, pady=(0, 8))
        mr_card.grid_columnconfigure(1, weight=1)

        mr_inputs = ctk.CTkFrame(mr_card, fg_color="transparent")
        mr_inputs.grid(row=1, column=0, columnspan=2, padx=12, pady=(0, 6), sticky="ew")
        mr_inputs.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(mr_inputs, text="Host / IP", font=ui.ui_font(12)).grid(row=0, column=0, padx=(0, 8), sticky="w")
        self.var_mr_host = ctk.StringVar(value=str(self.config_data.get("moonraker", {}).get("host", "printer.local")))
        ctk.CTkEntry(
            mr_inputs,
            textvariable=self.var_mr_host,
            height=28,
            fg_color=ui.BG_SURFACE,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(11),
        ).grid(row=0, column=1, padx=(0, 10), sticky="ew")

        ctk.CTkLabel(mr_inputs, text="Port", font=ui.ui_font(12)).grid(row=0, column=2, padx=(0, 6), sticky="w")
        self.var_mr_port = ctk.StringVar(value=str(self.config_data.get("moonraker", {}).get("port", 7125)))
        ctk.CTkEntry(
            mr_inputs,
            textvariable=self.var_mr_port,
            width=72,
            height=28,
            fg_color=ui.BG_SURFACE,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(11),
        ).grid(row=0, column=3)

        self.lbl_mr_test_status = ctk.CTkLabel(
            mr_card,
            text="Test connection to verify Moonraker API reachability.",
            font=ui.ui_font(11),
            text_color=ui.TEXT_SECONDARY,
        )
        self.lbl_mr_test_status.grid(row=2, column=0, columnspan=2, padx=12, pady=(0, 6), sticky="w")

        self.btn_test_mr = ctk.CTkButton(
            mr_card,
            text="Save & Test Moonraker Connection",
            height=32,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(12, "bold"),
            command=self._save_and_test_moonraker,
        )
        self.btn_test_mr.grid(row=3, column=0, columnspan=2, padx=12, pady=(0, 10), sticky="ew")

        # Card 3: Quick Utilities
        util_card = self._section_card(scroll, "Quick Utilities", row=2, pady=(0, 6))
        util_card.grid_columnconfigure((0, 1), weight=1)

        ctk.CTkButton(
            util_card,
            text="Open Output Folder",
            height=32,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=self._open_output_folder,
        ).grid(row=1, column=0, padx=(12, 5), pady=(2, 6), sticky="ew")

        ctk.CTkButton(
            util_card,
            text="Pull 4K Bench B-Roll",
            height=32,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=lambda: self._run_ps_script("pull-bench-video.ps1", pass_serial=True),
        ).grid(row=1, column=1, padx=(5, 12), pady=(2, 6), sticky="ew")

        self.btn_focus_cam = ctk.CTkButton(
            util_card,
            text="Focus GCam Mod on Phone",
            height=32,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=self._focus_open_camera,
        )
        self.btn_focus_cam.grid(row=2, column=0, padx=(12, 5), pady=(0, 10), sticky="ew")

        ctk.CTkButton(
            util_card,
            text="ADB Stay-Awake Setup",
            height=32,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=lambda: self._run_ps_script("setup-pixel-adb.ps1"),
        ).grid(row=2, column=1, padx=(5, 12), pady=(0, 10), sticky="ew")

    # ------------------------------------------------------------------ Activity Log

    def _build_log_panel(self, parent: ctk.CTkFrame) -> None:
        log_frame = ctk.CTkFrame(
            parent,
            fg_color=ui.BG_SURFACE,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            corner_radius=8,
        )
        log_frame.grid(row=1, column=0, sticky="ew")
        log_frame.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(log_frame, fg_color="transparent")
        top.grid(row=0, column=0, padx=12, pady=(8, 6), sticky="ew")
        ctk.CTkLabel(
            top,
            text="Activity Log",
            font=ui.ui_font(12, "bold"),
            text_color=ui.TEXT_PRIMARY,
        ).pack(side="left")

        self.btn_toggle_log = ctk.CTkButton(
            top,
            text="▾ Hide",
            width=60,
            height=22,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            font=ui.ui_font(11),
            command=self.toggle_log_panel,
        )
        self.btn_toggle_log.pack(side="right")

        ctk.CTkButton(
            top,
            text="Clear",
            width=54,
            height=22,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            font=ui.ui_font(11),
            command=self._clear_log,
        ).pack(side="right", padx=(0, 6))

        ctk.CTkButton(
            top,
            text="Copy",
            width=54,
            height=22,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            font=ui.ui_font(11),
            command=self._copy_log_to_clipboard,
        ).pack(side="right", padx=(0, 6))

        self.txt_log = ctk.CTkTextbox(
            log_frame,
            height=150,
            fg_color=ui.BG_WELL,
            border_width=1,
            border_color=ui.BORDER_SUBTLE,
            text_color=ui.TEXT_SECONDARY,
            font=ui.mono_font(11),
            state="disabled",
            corner_radius=6,
        )
        self.txt_log.grid(row=1, column=0, padx=12, pady=(0, 10), sticky="ew")
        self._configure_log_tags()

    def _configure_log_tags(self) -> None:
        try:
            tb = self.txt_log._textbox
            tb.tag_configure("log_ts", foreground=ui.TEXT_MUTED)
            tb.tag_configure("log_info", foreground=ui.TEXT_SECONDARY)
            tb.tag_configure("log_ok", foreground=ui.SUCCESS_TEXT)
            tb.tag_configure("log_warn", foreground=ui.WARN_TEXT)
            tb.tag_configure("log_err", foreground=ui.DANGER_TEXT)
        except Exception:
            pass

    def toggle_log_panel(self) -> None:
        self._log_collapsed = not self._log_collapsed
        if self._log_collapsed:
            self.txt_log.grid_forget()
            self.btn_toggle_log.configure(text="▴ Show")
        else:
            self.txt_log.grid(row=1, column=0, padx=12, pady=(0, 10), sticky="ew")
            self.btn_toggle_log.configure(text="▾ Hide")

    def _append_log_entry(self, level: int, line: str) -> None:
        self.txt_log.configure(state="normal")
        tag = "log_info"
        if level >= logging.ERROR:
            tag = "log_err"
        elif level >= logging.WARNING:
            tag = "log_warn"
        elif any(k in line for k in ("PASSED", "ready", "Applied to", "Saved configuration", "installed", "Connected")):
            tag = "log_ok"

        m = _LOG_LINE_RE.match(line)
        try:
            tb = self.txt_log._textbox
            if m:
                tb.insert("end", m.group(1), "log_ts")
                tb.insert("end", m.group(2) + "\n", tag)
            else:
                tb.insert("end", line + "\n", tag)
        except Exception:
            self.txt_log.insert("end", line + "\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _copy_log_to_clipboard(self) -> None:
        content = self.txt_log.get("1.0", "end").strip()
        if not content:
            return
        self.clipboard_clear()
        self.clipboard_append(content)
        LOG.info("Copied activity log to clipboard.")

    def _clear_log(self) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    # ------------------------------------------------------------------ Config & Profiles

    def _collect_raw_capture_fields(self) -> dict[str, Any]:
        return {
            "mode": self.var_mode.get(),
            "park": bool(self.var_park.get()),
            "park_x": self.var_park_x.get(),
            "park_y": self.var_park_y.get(),
            "retract": self.var_retract.get(),
            "z_hop": self.var_zhop.get(),
            "dwell_ms": self.var_dwell.get(),
            "layer_skip": self.var_skip.get(),
            "interval_sec": self.var_interval.get(),
            "preserve_sensor_aspect": self.var_aspect.get().startswith("4:3"),
            "fps": self.var_fps.get(),
            "crf": self.var_crf.get(),
            "delete_after_pull": bool(self.var_delete_pull.get()),
            "auto_off_oled": bool(self.var_auto_off_oled.get()),
            "deflicker": bool(self.var_deflicker.get()),
            "base_dir": self.var_base_dir.get(),
            "auto_preview_every": self.var_preview_every.get(),
        }

    def _collect_form_settings(self) -> dict[str, Any]:
        parsed, err = ah.validate_capture_settings(self._collect_raw_capture_fields())
        if err or parsed is None:
            raise ValueError(err or "Invalid settings")
        return parsed

    def _load_form_from_config(self) -> None:
        out = self.config_data.get("output", {})
        adb = self.config_data.get("adb", {})
        ui_cfg = self.config_data.get("ui", {})
        mr = self.config_data.get("moonraker", {})

        self._suppress_dirty_trace = True
        try:
            mode = str(ui_cfg.get("mode", "layer")).strip().lower()
            if mode not in {"layer", "interval"}:
                mode = "layer"
            self.var_mode.set(mode)
            self.seg_mode.set(MODE_KEY_TO_LABEL[mode])

            self.var_park.set(bool(ui_cfg.get("park", True)))
            self.var_park_x.set(str(ui_cfg.get("park_x", 240.0)))
            self.var_park_y.set(str(ui_cfg.get("park_y", 240.0)))
            self.var_retract.set(str(ui_cfg.get("retract", 0.8)))
            self.var_zhop.set(str(ui_cfg.get("z_hop", 0.4)))
            self.var_dwell.set(str(ui_cfg.get("dwell_ms", 800)))
            self.var_skip.set(str(ui_cfg.get("layer_skip", 1)))
            self.var_interval.set(str(ui_cfg.get("interval_sec", 15)))

            preserve = bool(out.get("preserve_sensor_aspect", False))
            aspect_lbl = ASPECT_LABELS[1] if preserve else ASPECT_LABELS[0]
            self.var_aspect.set(aspect_lbl)
            self.seg_aspect.set(aspect_lbl)

            self.var_fps.set(str(out.get("fps", 30)))
            self.var_crf.set(str(out.get("crf", 15)))
            self.var_base_dir.set(str(out.get("base_dir", "%USERPROFILE%/Videos/Voron")))
            self.var_delete_pull.set(bool(adb.get("delete_after_pull", True)))
            self.var_auto_off_oled.set(bool(ui_cfg.get("auto_off_oled", False)))
            self.var_deflicker.set(bool(out.get("deflicker", False)))
            self.var_preview_every.set(str(ui_cfg.get("auto_preview_every", 10)))

            app_key = str(adb.get("camera_app", "gcam_mod")).strip().lower()
            if app_key not in CAMERA_KEY_TO_CHOICE:
                app_key = "gcam_mod"
            self.var_camera_choice.set(CAMERA_KEY_TO_CHOICE[app_key])
            self.var_gcam_pkg.set(str(adb.get("gcam_package", "com.google.android.GoogleCameraEng")))
            self.var_keepalive.set(bool(adb.get("keepalive_enabled", True)))
            self.var_preprint_keepalive.set(bool(adb.get("preprint_keepalive", True)))
            self._sync_camera_mode_ui(app_key)

            serial = str(adb.get("serial", "")).strip()
            last_wifi = str(adb.get("last_wifi_address", "")).strip()
            self.var_wifi_addr.set(serial if pt.is_wifi_serial(serial) else last_wifi)
            self._update_wifi_status_label()

            self.var_mr_host.set(str(mr.get("host", "printer.local")))
            self.var_mr_port.set(str(mr.get("port", 7125)))
        finally:
            self._suppress_dirty_trace = False

        self._sync_conditional_capture_fields()
        ui.sync_segmented_text_colors(self.seg_mode)
        ui.sync_segmented_text_colors(self.seg_aspect)
        parsed, err = ah.validate_capture_settings(self._collect_raw_capture_fields())
        if not err and parsed is not None:
            self._saved_capture_snapshot = copy.deepcopy(parsed)
        self._refresh_dirty_indicator()

    def _apply_profile_dict(self, profile: dict[str, Any]) -> None:
        self._suppress_dirty_trace = True
        try:
            mode = str(profile.get("mode", "layer")).strip().lower()
            if mode not in {"layer", "interval"}:
                mode = "layer"
            self.var_mode.set(mode)
            self.seg_mode.set(MODE_KEY_TO_LABEL[mode])

            self.var_park.set(bool(int(profile.get("park", 1))))
            self.var_park_x.set(str(profile.get("park_x", 240.0)))
            self.var_park_y.set(str(profile.get("park_y", 240.0)))
            self.var_retract.set(str(profile.get("retract", 0.8)))
            self.var_zhop.set(str(profile.get("z_hop", 0.4)))
            self.var_dwell.set(str(profile.get("dwell_ms", 800)))
            self.var_skip.set(str(profile.get("layer_skip", 1)))
            self.var_interval.set(str(profile.get("interval_sec", 15)))

            preserve = bool(profile.get("preserve_sensor_aspect", False))
            aspect_lbl = ASPECT_LABELS[1] if preserve else ASPECT_LABELS[0]
            self.var_aspect.set(aspect_lbl)
            self.seg_aspect.set(aspect_lbl)

            self.var_fps.set(str(profile.get("fps", 30)))
            self.var_crf.set(str(profile.get("crf", 15)))
            self.var_delete_pull.set(bool(profile.get("delete_after_pull", True)))
            if "deflicker" in profile:
                self.var_deflicker.set(bool(profile.get("deflicker", False)))
        finally:
            self._suppress_dirty_trace = False

        self._sync_conditional_capture_fields()
        ui.sync_segmented_text_colors(self.seg_mode)
        ui.sync_segmented_text_colors(self.seg_aspect)
        self._refresh_dirty_indicator()

    def _on_profile_selected(self, name: str) -> None:
        profile = self.profiles.get(name)
        if profile:
            self._apply_profile_dict(profile)
            LOG.info("Loaded preset template '%s' (click Save & Apply to sync).", name)

    def _load_selected_profile(self) -> None:
        self._on_profile_selected(self.var_profile.get())

    def _center_modal(self, dlg: ctk.CTkToplevel, width: int, height: int) -> None:
        self.update_idletasks()
        x = self.winfo_rootx() + max(0, (self.winfo_width() - width) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - height) // 2)
        dlg.geometry(f"{width}x{height}+{x}+{y}")

    def _prompt_text_dialog(self, title: str, label: str, placeholder: str = "") -> str | None:
        dlg = ctk.CTkToplevel(self)
        dlg.title(title)
        dlg.resizable(False, False)
        dlg.configure(fg_color=ui.BG_BASE)
        dlg.transient(self)
        dlg.grab_set()
        self._center_modal(dlg, 400, 175)

        card = ctk.CTkFrame(
            dlg, fg_color=ui.BG_SURFACE, border_width=1, border_color=ui.BORDER_SUBTLE, corner_radius=8
        )
        card.pack(fill="both", expand=True, padx=14, pady=14)

        ctk.CTkLabel(card, text=label, font=ui.ui_font(13, "bold"), text_color=ui.TEXT_PRIMARY).pack(
            anchor="w", padx=14, pady=(12, 6)
        )
        var = ctk.StringVar(value="")
        ent = ctk.CTkEntry(
            card,
            textvariable=var,
            placeholder_text=placeholder,
            height=32,
            fg_color=ui.BG_ELEVATED,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(12),
        )
        ent.pack(fill="x", padx=14, pady=(0, 12))

        result: dict[str, str | None] = {"value": None}

        def _ok(_event: Any = None) -> None:
            result["value"] = var.get().strip() or None
            dlg.destroy()

        def _cancel(_event: Any = None) -> None:
            dlg.destroy()

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=14, pady=(0, 12))
        btn_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            btn_row,
            text="Save",
            height=32,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(12, "bold"),
            command=_ok,
        ).grid(row=0, column=0, padx=(0, 6), sticky="ew")
        ctk.CTkButton(
            btn_row,
            text="Cancel",
            height=32,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            command=_cancel,
        ).grid(row=0, column=1, padx=(6, 0), sticky="ew")

        ent.bind("<Return>", _ok)
        dlg.bind("<Escape>", _cancel)
        ent.focus_set()
        dlg.wait_window()
        return result["value"]

    def _save_profile_as(self) -> None:
        try:
            settings = self._collect_form_settings()
        except ValueError as exc:
            LOG.error("Cannot save template — invalid setting: %s", exc)
            return
        clean_name = self._prompt_text_dialog("Save Preset Template", "Template name:", "e.g. ABS Fast Layer Park")
        if not clean_name:
            return
        settings.pop("base_dir", None)
        settings.pop("auto_preview_every", None)
        self.profiles[clean_name] = settings
        ah.save_profiles(PROFILES_PATH, self.profiles)
        self.opt_profile.configure(values=list(self.profiles.keys()))
        self.var_profile.set(clean_name)
        self._sync_profile_delete_button()
        LOG.info("Saved preset template '%s'.", clean_name)

    def _delete_selected_profile(self) -> None:
        name = self.var_profile.get()
        if name in ah.DEFAULT_PROFILES:
            LOG.warning("Built-in template '%s' cannot be deleted.", name)
            return
        if name in self.profiles:
            del self.profiles[name]
            ah.save_profiles(PROFILES_PATH, self.profiles)
            names = list(self.profiles.keys())
            self.opt_profile.configure(values=names)
            self.var_profile.set(names[0])
            self._sync_profile_delete_button()
            LOG.info("Deleted template '%s'.", name)

    def _browse_output_dir(self) -> None:
        initial = str(pt.expand_path(self.var_base_dir.get() or "%USERPROFILE%/Videos/Voron"))
        chosen = filedialog.askdirectory(initialdir=initial, title="Select Timelapse Output Folder")
        if chosen:
            self.var_base_dir.set(chosen)

    def _save_and_apply_settings(self) -> bool:
        try:
            s = self._collect_form_settings()
        except ValueError as exc:
            self.lbl_capture_status.configure(text=f"⚠ {exc}", text_color=ui.DANGER_TEXT)
            LOG.error("Invalid setting value: %s", exc)
            return False

        self.config_data["output"]["base_dir"] = s["base_dir"]
        self.config_data["output"]["preserve_sensor_aspect"] = s["preserve_sensor_aspect"]
        self.config_data["output"]["fps"] = s["fps"]
        self.config_data["output"]["crf"] = s["crf"]
        self.config_data["output"]["deflicker"] = s["deflicker"]
        self.config_data["adb"]["delete_after_pull"] = s["delete_after_pull"]
        self.config_data["adb"]["auto_off_oled"] = s["auto_off_oled"]
        self.config_data["adb"]["gcam_package"] = self.var_gcam_pkg.get().strip() or "com.google.android.GoogleCameraEng"
        self.config_data["adb"]["keepalive_enabled"] = bool(self.var_keepalive.get())
        self.config_data["adb"]["preprint_keepalive"] = bool(self.var_preprint_keepalive.get())
        self.config_data["ui"] = {
            "mode": s["mode"],
            "park": bool(s["park"]),
            "park_x": s["park_x"],
            "park_y": s["park_y"],
            "retract": s["retract"],
            "z_hop": s["z_hop"],
            "dwell_ms": s["dwell_ms"],
            "layer_skip": s["layer_skip"],
            "interval_sec": s["interval_sec"],
            "auto_preview_every": s["auto_preview_every"],
            "auto_off_oled": s["auto_off_oled"],
        }
        ah.save_config_yaml(self.config_path, self.config_data)
        self._saved_capture_snapshot = copy.deepcopy(s)
        self._capture_dirty = False
        self.lbl_capture_status.configure(text="✓ Saved locally & syncing to printer…", text_color=ui.INFO_TEXT)
        self.lbl_output_path.configure(text=f"Output: {pt.expand_path(s['base_dir'])}")
        LOG.info("Saved configuration to %s.", self.config_path)

        gcode = ah.build_klipper_config_gcode(s)

        def _worker() -> None:
            async def _send() -> None:
                mr = self.config_data["moonraker"]
                url = f"http://{mr['host']}:{mr['port']}/printer/gcode/script"
                async with aiohttp.ClientSession() as session:
                    try:
                        async with session.post(
                            url,
                            json={"script": gcode},
                            timeout=aiohttp.ClientTimeout(total=4.0),
                        ) as resp:
                            if resp.status < 400:
                                LOG.info("Applied to printer: %s", gcode)
                                self.ui_queue.put(("capture_sync_status", (True, "✓ Saved & synced to printer")))
                            else:
                                LOG.warning("Printer returned HTTP %s applying config.", resp.status)
                                self.ui_queue.put(("capture_sync_status", (False, f"Saved locally (HTTP {resp.status})")))
                    except Exception as exc:
                        LOG.warning("Saved locally; could not reach printer (%s).", exc)
                        self.ui_queue.put(("capture_sync_status", (False, "Saved locally (printer offline)")))

            asyncio.run(_send())

        threading.Thread(target=_worker, daemon=True).start()
        return True

    def _save_and_test_moonraker(self) -> None:
        host = self.var_mr_host.get().strip()
        port_raw = self.var_mr_port.get().strip()
        if not host:
            self.lbl_mr_test_status.configure(text="⚠ Host / IP cannot be empty.", text_color=ui.DANGER_TEXT)
            return
        try:
            port = int(port_raw)
            if not (1 <= port <= 65535):
                raise ValueError
        except ValueError:
            self.lbl_mr_test_status.configure(text="⚠ Port must be between 1 and 65535.", text_color=ui.DANGER_TEXT)
            return

        self.config_data.setdefault("moonraker", {})["host"] = host
        self.config_data["moonraker"]["port"] = port
        ah.save_config_yaml(self.config_path, self.config_data)
        self.btn_test_mr.configure(state="disabled", text="Testing Connection…")
        self.lbl_mr_test_status.configure(text=f"Connecting to http://{host}:{port}…", text_color=ui.TEXT_SECONDARY)

        def _worker() -> None:
            async def _ping() -> tuple[bool, str]:
                url = f"http://{host}:{port}/server/info"
                async with aiohttp.ClientSession() as session:
                    try:
                        async with session.get(url, timeout=aiohttp.ClientTimeout(total=4.0)) as resp:
                            if resp.status >= 400:
                                return False, f"HTTP {resp.status} from {host}:{port}"
                            data = await resp.json()
                            ver = data.get("result", {}).get("moonraker_version", "unknown")
                            return True, f"Connected — Moonraker {ver}"
                    except Exception as exc:
                        return False, f"Unreachable ({exc})"

            ok, detail = asyncio.run(_ping())
            self.ui_queue.put(("moonraker_test_result", (ok, detail)))

        threading.Thread(target=_worker, daemon=True).start()

    # ------------------------------------------------------------------ Daemon Lifecycle

    def _prompt_unsaved_start_dialog(self) -> str:
        dlg = ctk.CTkToplevel(self)
        dlg.title("Unsaved Capture Settings")
        dlg.resizable(False, False)
        dlg.configure(fg_color=ui.BG_BASE)
        dlg.transient(self)
        dlg.grab_set()
        self._center_modal(dlg, 440, 190)

        card = ctk.CTkFrame(
            dlg, fg_color=ui.BG_SURFACE, border_width=1, border_color=ui.BORDER_SUBTLE, corner_radius=8
        )
        card.pack(fill="both", expand=True, padx=14, pady=14)

        ctk.CTkLabel(
            card,
            text="You have unsaved capture settings",
            font=ui.ui_font(14, "bold"),
            text_color=ui.TEXT_PRIMARY,
        ).pack(anchor="w", padx=14, pady=(14, 4))
        ctk.CTkLabel(
            card,
            text="Save & apply your changes to the printer before starting the recording daemon?",
            font=ui.ui_font(12),
            text_color=ui.TEXT_SECONDARY,
            wraplength=390,
            justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 14))

        choice = {"action": "cancel"}

        def _pick(val: str) -> None:
            choice["action"] = val
            dlg.destroy()

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=14, pady=(0, 12))
        btn_row.grid_columnconfigure((0, 1, 2), weight=1)

        ctk.CTkButton(
            btn_row,
            text="Save & Start",
            height=32,
            fg_color=ui.SUCCESS,
            hover_color=ui.SUCCESS_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(12, "bold"),
            command=lambda: _pick("save"),
        ).grid(row=0, column=0, padx=(0, 5), sticky="ew")
        ctk.CTkButton(
            btn_row,
            text="Start As-Is",
            height=32,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            font=ui.ui_font(12, "bold"),
            command=lambda: _pick("skip"),
        ).grid(row=0, column=1, padx=5, sticky="ew")
        ctk.CTkButton(
            btn_row,
            text="Cancel",
            height=32,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.DANGER_HOVER,
            font=ui.ui_font(12),
            command=lambda: _pick("cancel"),
        ).grid(row=0, column=2, padx=(5, 0), sticky="ew")

        dlg.bind("<Escape>", lambda _e: _pick("cancel"))
        dlg.wait_window()
        return choice["action"]

    def toggle_recording(self) -> None:
        if self._daemon_thread and self._daemon_thread.is_alive():
            self.stop_daemon()
            return

        if self._capture_dirty:
            action = self._prompt_unsaved_start_dialog()
            if action == "cancel":
                return
            if action == "save" and not self._save_and_apply_settings():
                self._select_tab("Capture")
                return

        self.start_daemon()

    def start_daemon(self) -> None:
        if self._daemon_thread and self._daemon_thread.is_alive():
            LOG.info("Recording daemon is already running.")
            return

        self.config_data = pt.load_config(self.config_path)
        self._snaps_taken = 0
        self._dcim_verified_count = None
        self._current_layer = "—"
        self._last_snap_ts = None
        self._last_preview_snap = 0
        self._stopping = False

        self._set_session_badge("CONNECTING", ui.BG_ELEVATED, ui.WARN_TEXT)
        self._set_status_card(self.card_voron, "Connecting…", ui.WARN, ui.WARN_TEXT)

        def _on_event(event_type: str, data: dict[str, Any]) -> None:
            self.ui_queue.put(("daemon_event", (event_type, data)))

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._daemon_loop = loop
            daemon = pt.TimelapseDaemon(
                copy.deepcopy(self.config_data),
                on_event=_on_event,
                oled_controller=self._oled_ctrl,
            )
            self._daemon = daemon
            try:
                loop.run_until_complete(daemon.run())
            except Exception as exc:
                LOG.error("Daemon error: %s", exc)
            finally:
                loop.close()
                self.ui_queue.put(("daemon_stopped", None))

        self._daemon_thread = threading.Thread(target=_runner, daemon=True)
        self._daemon_thread.start()
        self._sync_record_button()
        LOG.info("Timelapse daemon started.")
        if self.var_auto_off_oled.get():
            self.set_pixel_oled_off()

    def stop_daemon(self) -> None:
        if self._daemon and self._daemon_loop and not self._daemon_loop.is_closed():
            LOG.info("Stopping timelapse daemon...")
            self._stopping = True
            self._daemon_loop.call_soon_threadsafe(self._daemon.stop_event.set)
            self._sync_record_button()
        if self._oled_is_off:
            self.set_pixel_oled_on(wake=True)

    # ------------------------------------------------------------------ Phone OLED Control

    def toggle_pixel_oled(self) -> None:
        if self._oled_is_off:
            self.set_pixel_oled_on(wake=True)
        else:
            self.set_pixel_oled_off()

    def _sync_oled_button(self) -> None:
        if self._oled_is_off:
            self.btn_oled_toggle.configure(
                text="OLED Screen: OFF",
                fg_color=ui.ACCENT_SOFT,
                hover_color="#3a2314",
                border_color=ui.ACCENT,
                text_color=ui.INFO_TEXT,
            )
        else:
            self.btn_oled_toggle.configure(
                text="OLED Screen: ON",
                fg_color=ui.BTN_SECONDARY,
                hover_color=ui.BTN_SECONDARY_HOVER,
                border_color=ui.BORDER_STRONG,
                text_color=ui.TEXT_PRIMARY,
            )

    def set_pixel_oled_off(self) -> None:
        if self._oled_ctrl.is_active:
            return
        serial = str(self.config_data.get("adb", {}).get("serial", "")).strip()
        ok, msg = self._oled_ctrl.turn_off(serial=serial)
        if not ok:
            LOG.warning("Cannot turn phone OLED off: %s", msg)
            return

        proc = self._oled_ctrl.process
        self._oled_off_proc = proc
        self._oled_is_off = True
        self._sync_oled_button()
        LOG.info("Phone OLED turned OFF (screen-off stay-awake mode active).")

        if proc is not None:

            def _watch() -> None:
                _out, err = proc.communicate()
                if self._oled_is_off and not self._closing and self._oled_ctrl.process is proc:
                    detail = (err or "").strip().splitlines()[-1] if err and err.strip() else f"exit code {proc.returncode}"
                    self.ui_queue.put(("oled_unexpected_exit", detail))

            threading.Thread(target=_watch, daemon=True).start()

    def set_pixel_oled_on(self, *, wake: bool = True) -> None:
        self._oled_is_off = False
        self._oled_ctrl.turn_on()
        self._oled_off_proc = None
        if not self._closing:
            self._sync_oled_button()
        if wake:
            threading.Thread(
                target=lambda: asyncio.run(
                    self._get_adb()._run(["shell", "input", "keyevent", "KEYCODE_WAKEUP"], timeout=6.0)
                ),
                daemon=True,
            ).start()
            LOG.info("Phone OLED restored ON.")

    # ------------------------------------------------------------------ Preview, EXIF & Health

    def _get_adb(self) -> pt.AdbController:
        return pt.AdbController(self.config_data["adb"])

    def _dispatch_health_check(self) -> None:
        if self._health_busy or self._closing:
            return
        self._health_busy = True

        def _worker() -> None:
            async def _gather() -> dict[str, Any]:
                adb = self._get_adb()
                health = await adb.get_device_health()
                if health.get("connected") and self._session_active:
                    files = await adb.list_camera_files()
                    health["session_dcim_count"] = len(
                        pt.deduplicate_portrait_pairs(pt.compute_new_files(self._session_baseline, files))
                    )
                    health["has_pending_files"] = pt.has_pending_files(files)
                daemon_running = bool(self._daemon_thread and self._daemon_thread.is_alive())
                adb_cfg = self.config_data.get("adb", {})
                now_mono = time.monotonic()
                if health.get("connected") and ah.should_send_preprint_keepalive(
                    daemon_running=daemon_running,
                    has_idle_timeout=adb.has_idle_timeout,
                    keepalive_enabled=bool(adb_cfg.get("keepalive_enabled", True)),
                    preprint_keepalive=bool(adb_cfg.get("preprint_keepalive", True)),
                    camera_focused=bool(health.get("camera_focused")),
                    keepalive_keyevent=adb.keepalive_keyevent,
                    now_monotonic=now_mono,
                    last_sent_monotonic=self._last_preprint_keepalive_ts,
                    interval_sec=float(adb_cfg.get("keepalive_interval_sec", 45.0)),
                ):
                    if await adb.send_keepalive_key():
                        self._last_preprint_keepalive_ts = now_mono
                        LOG.debug(
                            "Sent pre-print keep-alive keyevent (%s) to %s.",
                            adb.keepalive_keyevent,
                            adb.camera_label,
                        )
                return health

            try:
                health = asyncio.run(_gather())
                self.ui_queue.put(("health", health))
            finally:
                self._health_busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _poll_health_async(self) -> None:
        if self._closing:
            return
        self._dispatch_health_check()
        self.after(5000, self._poll_health_async)

    def refresh_preview_now(self) -> None:
        if self._preview_busy:
            return
        self._preview_busy = True
        self.btn_refresh_preview.configure(state="disabled", text="Loading…")

        def _worker() -> None:
            try:
                adb = self._get_adb()
                raw_files = asyncio.run(adb.list_camera_files())
                files = pt.deduplicate_portrait_pairs(
                    sorted(
                        f
                        for f in raw_files
                        if not pt.is_hidden_or_pending_file(f) and Path(f).suffix.lower() in pt.STILL_EXTENSIONS
                    )
                )
                if self._session_active:
                    new_files = pt.deduplicate_portrait_pairs(pt.compute_new_files(self._session_baseline, raw_files))
                    if not new_files:
                        LOG.info("Waiting for first frame of this print session...")
                        return
                    latest = new_files[-1]
                    new_count = len(new_files)
                    src_label = f"Layer {self._current_layer}" if self._current_layer != "—" else f"Frame #{new_count}"
                else:
                    if not files:
                        LOG.info("No images found in %s for preview.", adb.camera_dir)
                        return
                    latest = files[-1]
                    new_count = len(files)
                    src_label = "Latest Still"
                dest = self._temp_dir / "latest_preview.jpg"
                if asyncio.run(adb.pull_single_file(latest, dest)):
                    summary = ah.extract_exif_summary(dest)
                    self.ui_queue.put(("preview", (dest, summary, new_count, src_label)))
            except Exception as exc:
                LOG.warning("Preview refresh failed: %s", exc)
            finally:
                self._preview_busy = False
                self.ui_queue.put(("preview_btn_reset", None))

        threading.Thread(target=_worker, daemon=True).start()

    def _run_test_snap_exif(self) -> None:
        oled_off = self._oled_is_off
        self.btn_test_snap.configure(state="disabled", text="Snapping…")
        self.btn_quick_snap.configure(state="disabled", text="Snapping…")

        def _worker() -> None:
            try:
                async def _exec() -> None:
                    adb = self._get_adb()
                    before = await adb.list_camera_files()
                    focused, _win = await adb.is_camera_focused()
                    if not focused:
                        await adb.launch_camera(wake_screen=not oled_off)
                        if oled_off:
                            self._oled_ctrl.reassert_off(serial=adb.serial)
                        await asyncio.sleep(1.2)
                    await adb.trigger_shutter()
                    adb_cfg = self.config_data.get("adb", {})
                    timeout_sec = max(15.0, float(adb_cfg.get("test_snap_timeout_sec", 18.0)))
                    pending_grace = max(15.0, float(adb_cfg.get("pending_flush_timeout_sec", 30.0)) / 2.0)
                    raw_new = await adb.wait_for_new_frames(
                        before,
                        expected_new=1,
                        timeout_sec=timeout_sec,
                        pending_grace_sec=pending_grace,
                    )
                    primary_files = pt.deduplicate_portrait_pairs(raw_new)
                    if not primary_files:
                        if pt.has_pending_files(await adb.list_camera_files()):
                            LOG.warning(
                                "Test Snap timed out while %s was still processing (.pending file in %s). "
                                "Increase adb.test_snap_timeout_sec if Portrait/HDR+ takes longer.",
                                adb.camera_label,
                                adb.camera_dir,
                            )
                        else:
                            LOG.warning(
                                "Test Snap produced no new photo in %s. Check %s permissions & Volume key -> Shutter.",
                                adb.camera_dir,
                                adb.camera_label,
                            )
                        return
                    dest = self._temp_dir / "test_snap.jpg"
                    if await adb.pull_single_file(primary_files[-1], dest):
                        summary = ah.extract_exif_summary(dest)
                        self.ui_queue.put(("preview", (dest, summary, None, "Test Snap")))
                        LOG.info("Test Snap EXIF: %s", ah.format_exif_strip(summary))
                    await adb.delete_remote_files(raw_new)
                    await adb.rescan_media_dir()

                asyncio.run(_exec())
            except Exception as exc:
                LOG.warning("Test Snap failed: %s", exc)
            finally:
                self.ui_queue.put(("snap_btn_reset", None))

        threading.Thread(target=_worker, daemon=True).start()

    def _run_flicker_drift_test(self) -> None:
        oled_off = self._oled_is_off
        self.btn_flicker_test.configure(state="disabled", text="Testing 2 frames…")
        self.btn_quick_flicker.configure(state="disabled")

        def _worker() -> None:
            try:
                async def _exec() -> None:
                    adb = self._get_adb()
                    focused, _win = await adb.is_camera_focused()
                    if not focused:
                        await adb.launch_camera(wake_screen=not oled_off)
                        if oled_off:
                            self._oled_ctrl.reassert_off(serial=adb.serial)
                        await asyncio.sleep(1.2)
                    adb_cfg = self.config_data.get("adb", {})
                    base_timeout = max(15.0, float(adb_cfg.get("test_snap_timeout_sec", 18.0)))
                    pending_grace = max(15.0, float(adb_cfg.get("pending_flush_timeout_sec", 30.0)) / 2.0)
                    primary_files, raw_new = await adb.capture_sequential_frames(
                        2,
                        timeout_sec=base_timeout,
                        pending_grace_sec=pending_grace,
                        inter_shot_delay_sec=1.0,
                        on_frame_captured=lambda i, n, name: LOG.info(
                            "Flicker test: frame %d/%d captured (%s)%s",
                            i,
                            n,
                            name,
                            " — capturing next..." if i < n else ".",
                        ),
                    )
                    if len(primary_files) < 2:
                        still_pending = pt.has_pending_files(await adb.list_camera_files())
                        if still_pending:
                            LOG.warning(
                                "Flicker test captured %d frame(s) while %s is still processing (.pending file present); need 2.",
                                len(primary_files),
                                adb.camera_label,
                            )
                        else:
                            LOG.warning(
                                "Flicker test captured %d frame(s); need 2. Check %s focus/permissions.",
                                len(primary_files),
                                adb.camera_label,
                            )
                        if raw_new:
                            await adb.delete_remote_files(raw_new)
                            await adb.rescan_media_dir()
                        return
                    f1 = self._temp_dir / "drift_1.jpg"
                    f2 = self._temp_dir / "drift_2.jpg"
                    ok1 = await adb.pull_single_file(primary_files[-2], f1)
                    ok2 = await adb.pull_single_file(primary_files[-1], f2)
                    if ok1 and ok2:
                        s1 = ah.extract_exif_summary(f1)
                        s2 = ah.extract_exif_summary(f2)
                        issues = ah.compare_exif_drift(s1, s2)
                        if issues:
                            for issue in issues:
                                LOG.warning("Flicker check: %s", issue)
                        else:
                            LOG.info("Flicker check PASSED: exposure, brightness & color held steady across 2 frames.")
                        self.ui_queue.put(("preview_drift", (f2, s2, issues)))
                    await adb.delete_remote_files(raw_new)
                    await adb.rescan_media_dir()

                asyncio.run(_exec())
            except Exception as exc:
                LOG.warning("Flicker drift test failed: %s", exc)
            finally:
                self.ui_queue.put(("flicker_btn_reset", None))

        threading.Thread(target=_worker, daemon=True).start()

    # ------------------------------------------------------------------ Camera Backend & GCam Setup

    def _sync_camera_mode_ui(self, app_key: str) -> None:
        self.gcam_card.grid_forget()
        self.pixel_cam_card.grid_forget()
        self.xml_card.grid_forget()
        if app_key == "gcam_mod":
            self.card_cam_app["title"].configure(text="GCAM MOD")
            self.btn_focus_cam.configure(text="Focus GCam Mod on Phone")
            self.gcam_card.grid(row=2, column=0, padx=6, pady=(0, 6), sticky="ew")
        elif app_key == "pixel_camera":
            self.card_cam_app["title"].configure(text="PIXEL CAMERA")
            self.btn_focus_cam.configure(text="Focus Pixel Camera on Phone")
            self.pixel_cam_card.grid(row=2, column=0, padx=6, pady=(0, 6), sticky="ew")
        else:
            self.card_cam_app["title"].configure(text="OPEN CAMERA")
            self.btn_focus_cam.configure(text="Focus Open Camera on Phone")
            self.xml_card.grid(row=2, column=0, padx=6, pady=(0, 6), sticky="ew")

    def _save_camera_backend_config(self) -> None:
        app_key = CAMERA_CHOICE_MAP.get(self.var_camera_choice.get(), "gcam_mod")
        adb_cfg = self.config_data.setdefault("adb", {})
        adb_cfg["camera_app"] = app_key
        adb_cfg["gcam_package"] = self.var_gcam_pkg.get().strip() or "com.google.android.GoogleCameraEng"
        adb_cfg["keepalive_enabled"] = bool(self.var_keepalive.get())
        adb_cfg["preprint_keepalive"] = bool(self.var_preprint_keepalive.get())
        adb_cfg["camera_dir"] = pt.CAMERA_BACKENDS[app_key]["default_camera_dir"]
        if self._daemon is not None:
            self._daemon.adb.configure_backend(adb_cfg)
        ah.save_config_yaml(self.config_path, self.config_data)

    def _on_camera_app_changed(self, choice: str) -> None:
        app_key = CAMERA_CHOICE_MAP.get(choice, "gcam_mod")
        self._sync_camera_mode_ui(app_key)
        self._save_camera_backend_config()
        LOG.info(
            "Switched camera backend to %s (%s).",
            pt.CAMERA_BACKENDS[app_key]["label"],
            self.config_data["adb"]["camera_dir"],
        )
        self._trigger_immediate_health_refresh()

    def _launch_framing_scrcpy(self) -> None:
        adb = self._get_adb()
        extra = ["-CameraApp", adb.camera_app]
        if adb.package_name:
            extra.extend(["-Package", adb.package_name])
        if self._camera_focused:
            extra.append("-SkipStartApp")
        self._run_ps_script("frame-camera.ps1", extra_args=extra, pass_serial=True)

    def _install_gcam_apk_dialog(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Select Downloaded Modded GCam APK",
            filetypes=[("Android APK", "*.apk"), ("All files", "*.*")],
        )
        if not chosen:
            return
        apk_path = Path(chosen)
        LOG.info("Installing GCam APK: %s ...", apk_path.name)

        def _worker() -> None:
            ok, pkg_or_err, activity = asyncio.run(self._get_adb().install_apk(apk_path))
            self.ui_queue.put(("gcam_install_result", (ok, pkg_or_err, activity)))

        threading.Thread(target=_worker, daemon=True).start()

    def _detect_gcam_package(self) -> None:
        LOG.info("Scanning phone for installed modded GCam packages...")

        def _worker() -> None:
            async def _scan() -> tuple[list[str], str]:
                adb = self._get_adb()
                pkgs = await adb.detect_installed_gcam()
                act = await adb.resolve_launcher_activity(pkgs[0]) if pkgs else ""
                return (pkgs, act)

            pkgs, act = asyncio.run(_scan())
            self.ui_queue.put(("gcam_detect_result", (pkgs, act)))

        threading.Thread(target=_worker, daemon=True).start()

    def _open_gcam_download_guide(self) -> None:
        dlg = ctk.CTkToplevel(self)
        dlg.title("Install Modded GCam APK (Pro Controls)")
        dlg.resizable(False, False)
        dlg.configure(fg_color=ui.BG_BASE)
        dlg.transient(self)
        dlg.grab_set()
        self._center_modal(dlg, 540, 320)

        card = ctk.CTkFrame(
            dlg, fg_color=ui.BG_SURFACE, border_width=1, border_color=ui.BORDER_SUBTLE, corner_radius=8
        )
        card.pack(fill="both", expand=True, padx=14, pady=14)

        ctk.CTkLabel(
            card,
            text="Google HDR+ with Unlocked Pro Controls",
            font=ui.ui_font(15, "bold"),
            text_color=ui.TEXT_PRIMARY,
        ).pack(anchor="w", padx=16, pady=(14, 2))
        ctk.CTkLabel(
            card,
            text="Manual Focus · ISO · Shutter Speed · White Balance Lock",
            font=ui.ui_font(11),
            text_color=ui.INFO_TEXT,
        ).pack(anchor="w", padx=16, pady=(0, 10))

        ctk.CTkLabel(
            card,
            text=(
                "1. Download BSG MGC 9.2 / 9.3 ('ENG' variant: com.google.android.GoogleCameraEng)\n"
                "   or BigKaka AGC 9.2 (installs side-by-side without replacing Stock Pixel Camera).\n\n"
                "2. Click 'Install APK…' in Camera Setup and pick the downloaded .apk file.\n\n"
                "3. Enable Pro Controls in GCam settings, set Volume Key -> Shutter, and turn OFF\n"
                "   Top Shot, Macro Focus, Auto Night Sight, and Ultra HDR."
            ),
            font=ui.ui_font(12),
            text_color=ui.TEXT_SECONDARY,
            justify="left",
        ).pack(anchor="w", padx=16, pady=(0, 14))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 10))
        btn_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            btn_row,
            text="Open BSG MGC Page (Recommended ENG)",
            height=32,
            fg_color=ui.ACCENT,
            hover_color=ui.ACCENT_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(11, "bold"),
            command=lambda: webbrowser.open(BSG_GCAM_URL),
        ).grid(row=0, column=0, padx=(0, 6), sticky="ew")
        ctk.CTkButton(
            btn_row,
            text="Open BigKaka AGC Page",
            height=32,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            border_width=1,
            border_color=ui.BORDER_STRONG,
            font=ui.ui_font(11, "bold"),
            command=lambda: webbrowser.open(AGC_GCAM_URL),
        ).grid(row=0, column=1, padx=(6, 0), sticky="ew")

        ctk.CTkButton(
            card,
            text="Close",
            width=100,
            height=30,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            command=dlg.destroy,
        ).pack(pady=(2, 12))

    # ------------------------------------------------------------------ XML Presets & Tools

    def _refresh_preset_lists_local(self) -> None:
        OPENCAMERA_PRESETS_DIR.mkdir(parents=True, exist_ok=True)
        local_xmls = sorted(p.name for p in OPENCAMERA_PRESETS_DIR.glob("*.xml"))
        vals = local_xmls if local_xmls else ["(none saved)"]
        self.opt_local_xml.configure(values=vals)
        self.var_local_xml.set(vals[0])

    def _refresh_xml_lists(self) -> None:
        self._refresh_preset_lists_local()

        def _worker() -> None:
            presets = asyncio.run(self._get_adb().list_opencamera_presets())
            self.ui_queue.put(("pixel_xmls", presets))

        threading.Thread(target=_worker, daemon=True).start()

    def _pull_xml_preset(self) -> None:
        def _worker() -> None:
            adb = self._get_adb()
            presets = asyncio.run(adb.list_opencamera_presets())
            if not presets:
                LOG.warning("No XML backups found on phone. Save one in Open Camera -> Settings -> Settings manager.")
                return
            self.ui_queue.put(("pixel_xmls", presets))
            selected = self.var_pixel_xml.get()
            match = next((p for p in presets if p[1] == selected), presets[0])
            dest = OPENCAMERA_PRESETS_DIR / match[1]
            if asyncio.run(adb.pull_opencamera_preset(match[0], dest)):
                LOG.info("Pulled Open Camera preset to %s", dest)
                self.ui_queue.put(("refresh_local_xml", None))

        threading.Thread(target=_worker, daemon=True).start()

    def _push_xml_preset(self) -> None:
        name = self.var_local_xml.get()
        src = OPENCAMERA_PRESETS_DIR / name
        if not src.is_file():
            LOG.warning("Select a valid local XML preset first.")
            return

        def _worker() -> None:
            ok, info = asyncio.run(self._get_adb().push_opencamera_preset(src))
            if ok:
                LOG.info("Pushed %s -> %s. Load it in Open Camera -> Settings manager.", src.name, info)
            else:
                LOG.warning("Push failed: %s", info)

        threading.Thread(target=_worker, daemon=True).start()

    def _update_wifi_status_label(self) -> None:
        serial = str(self.config_data.get("adb", {}).get("serial", "")).strip()
        if pt.is_wifi_serial(serial):
            self.lbl_wifi_status.configure(
                text=f"● Wi-Fi connected ({serial}) — safe to unplug USB cable",
                text_color=ui.SUCCESS_TEXT,
            )
        else:
            self.lbl_wifi_status.configure(
                text="● Current: USB (auto-detect)",
                text_color=ui.TEXT_SECONDARY,
            )

    def _set_active_adb_serial(self, new_serial: str, *, save_wifi_history: bool = True) -> None:
        clean = new_serial.strip()
        self.config_data["adb"]["serial"] = clean
        if save_wifi_history and pt.is_wifi_serial(clean):
            self.config_data["adb"]["last_wifi_address"] = clean
            self.var_wifi_addr.set(clean)
        if self._daemon is not None:
            self._daemon.adb.serial = clean
        ah.save_config_yaml(self.config_path, self.config_data)
        self._update_wifi_status_label()

    def _trigger_immediate_health_refresh(self) -> None:
        self._dispatch_health_check()

    def _switch_to_wifi_adb(self) -> None:
        LOG.info("Switching phone to Wi-Fi ADB...")
        self.btn_switch_wifi.configure(state="disabled", text="Switching to Wi-Fi…")

        def _worker() -> None:
            ok, result = asyncio.run(self._get_adb().enable_and_connect_wifi(5555))
            self.ui_queue.put(("wifi_switch_result", (ok, result)))

        threading.Thread(target=_worker, daemon=True).start()

    def _reconnect_wifi_adb(self) -> None:
        addr = self.var_wifi_addr.get().strip()
        if not addr:
            LOG.warning("Enter a Wi-Fi IP:Port address first, or plug in USB and click 'Switch to Wi-Fi ADB'.")
            return
        LOG.info("Connecting to phone over Wi-Fi ADB (%s)...", addr)

        def _worker() -> None:
            ok, result = asyncio.run(self._get_adb().connect_wifi(addr))
            self.ui_queue.put(("wifi_switch_result", (ok, result)))

        threading.Thread(target=_worker, daemon=True).start()

    def _switch_to_usb_adb(self) -> None:
        prev_wifi = self.var_wifi_addr.get().strip()

        def _worker() -> None:
            _ok, msg = asyncio.run(self._get_adb().disconnect_wifi(prev_wifi))
            self.ui_queue.put(("wifi_usb_result", msg))

        threading.Thread(target=_worker, daemon=True).start()

    def _open_wireless_pair_dialog(self) -> None:
        dlg = ctk.CTkToplevel(self)
        dlg.title("Pair Phone Without USB (Wireless Debugging)")
        dlg.resizable(False, False)
        dlg.configure(fg_color=ui.BG_BASE)
        dlg.transient(self)
        dlg.grab_set()
        self._center_modal(dlg, 460, 290)

        card = ctk.CTkFrame(
            dlg, fg_color=ui.BG_SURFACE, border_width=1, border_color=ui.BORDER_SUBTLE, corner_radius=8
        )
        card.pack(fill="both", expand=True, padx=14, pady=14)
        card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            card,
            text="On Phone: Developer options -> Wireless debugging -> Pair with code",
            font=ui.ui_font(11),
            text_color=ui.TEXT_SECONDARY,
            wraplength=405,
            justify="left",
        ).grid(row=0, column=0, columnspan=2, padx=14, pady=(14, 10), sticky="w")

        ctk.CTkLabel(card, text="Pairing IP:Port", font=ui.ui_font(12)).grid(row=1, column=0, padx=14, pady=5, sticky="w")
        var_pair_addr = ctk.StringVar(value="")
        ctk.CTkEntry(
            card,
            textvariable=var_pair_addr,
            placeholder_text="192.168.1.50:37123",
            fg_color=ui.BG_ELEVATED,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(11),
        ).grid(row=1, column=1, padx=14, pady=5, sticky="ew")

        ctk.CTkLabel(card, text="6-Digit Code", font=ui.ui_font(12)).grid(row=2, column=0, padx=14, pady=5, sticky="w")
        var_code = ctk.StringVar(value="")
        ctk.CTkEntry(
            card,
            textvariable=var_code,
            placeholder_text="123456",
            fg_color=ui.BG_ELEVATED,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(11),
        ).grid(row=2, column=1, padx=14, pady=5, sticky="ew")

        ctk.CTkLabel(card, text="Connect IP:Port", font=ui.ui_font(12)).grid(row=3, column=0, padx=14, pady=5, sticky="w")
        var_conn_addr = ctk.StringVar(value=self.var_wifi_addr.get().strip())
        ctk.CTkEntry(
            card,
            textvariable=var_conn_addr,
            placeholder_text="Shown on Wireless debugging screen",
            fg_color=ui.BG_ELEVATED,
            border_color=ui.BORDER_STRONG,
            font=ui.mono_font(11),
        ).grid(row=3, column=1, padx=14, pady=5, sticky="ew")

        def _submit() -> None:
            p_addr = var_pair_addr.get().strip()
            p_code = var_code.get().strip()
            c_addr = var_conn_addr.get().strip()
            dlg.destroy()
            LOG.info("Pairing phone wirelessly at %s ...", p_addr)

            def _worker() -> None:
                ok, result = asyncio.run(self._get_adb().pair_wireless(p_addr, p_code, c_addr))
                self.ui_queue.put(("wifi_switch_result", (ok, result)))

            threading.Thread(target=_worker, daemon=True).start()

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.grid(row=4, column=0, columnspan=2, padx=14, pady=(14, 12), sticky="ew")
        btn_row.grid_columnconfigure((0, 1), weight=1)
        ctk.CTkButton(
            btn_row,
            text="Pair & Connect",
            height=32,
            fg_color=ui.SUCCESS,
            hover_color=ui.SUCCESS_HOVER,
            text_color=ui.ACCENT_TEXT,
            font=ui.ui_font(12, "bold"),
            command=_submit,
        ).grid(row=0, column=0, padx=(0, 6), sticky="ew")
        ctk.CTkButton(
            btn_row,
            text="Cancel",
            height=32,
            fg_color=ui.BTN_SECONDARY,
            hover_color=ui.BTN_SECONDARY_HOVER,
            command=dlg.destroy,
        ).grid(row=0, column=1, padx=(6, 0), sticky="ew")

    def _focus_open_camera(self) -> None:
        oled_off = self._oled_is_off

        def _worker() -> None:
            adb = self._get_adb()
            asyncio.run(adb.launch_camera(wake_screen=not oled_off))
            if oled_off:
                self._oled_ctrl.reassert_off(serial=adb.serial)

        threading.Thread(target=_worker, daemon=True).start()

    def _open_output_folder(self) -> None:
        out_dir = pt.expand_path(self.var_base_dir.get() or "%USERPROFILE%/Videos/Voron")
        out_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(out_dir))

    def _run_ps_script(
        self,
        script_name: str,
        extra_args: list[str] | None = None,
        *,
        pass_serial: bool = False,
    ) -> None:
        script_path = SCRIPTS_DIR / script_name
        if not script_path.is_file():
            LOG.error("Script not found: %s", script_path)
            return

        if script_name == "frame-camera.ps1" and self._oled_is_off:
            self.set_pixel_oled_on(wake=False)

        args_to_pass = list(extra_args or [])
        if pass_serial:
            serial = str(self.config_data.get("adb", {}).get("serial", "")).strip()
            if serial and "-Serial" not in args_to_pass:
                args_to_pass.extend(["-Serial", serial])

        def _worker() -> None:
            cmd = ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script_path), *args_to_pass]
            LOG.info("Running %s ...", script_name)
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                creationflags=pt._subprocess_creationflags(),
            )
            if proc.stdout.strip():
                for line in proc.stdout.strip().splitlines()[-6:]:
                    LOG.info("[%s] %s", script_name, line)
            if proc.returncode != 0 and proc.stderr.strip():
                LOG.warning("[%s] %s", script_name, proc.stderr.strip())

        threading.Thread(target=_worker, daemon=True).start()

    # ------------------------------------------------------------------ UI Event Loop

    def _on_preview_resize(self, _event: Any) -> None:
        if self._preview_pil_orig is None or self._closing:
            return
        if self._resize_after_id is not None:
            self.after_cancel(self._resize_after_id)
        self._resize_after_id = self.after(80, self._render_preview_image)

    def _render_preview_image(self) -> None:
        self._resize_after_id = None
        if self._preview_pil_orig is None:
            return
        avail_w = max(self.preview_box.winfo_width() - 16, 320)
        avail_h = max(self.preview_box.winfo_height() - 16, 200)
        fitted = ImageOps.contain(self._preview_pil_orig, (avail_w, avail_h), Image.Resampling.LANCZOS)
        self._preview_image_ref = ctk.CTkImage(
            light_image=fitted,
            dark_image=fitted,
            size=fitted.size,
        )
        self.empty_state_frame.grid_forget()
        self.lbl_preview.grid(row=0, column=0, sticky="nsew")
        self.lbl_preview.configure(image=self._preview_image_ref, text="", cursor="hand2")

    def _open_preview_full_size(self) -> None:
        if self._last_preview_path and self._last_preview_path.is_file() and sys.platform == "win32":
            os.startfile(str(self._last_preview_path))

    def _update_preview_widget(
        self,
        image_path: Path,
        summary: dict[str, Any],
        dcim_count: int | None,
        extra_warnings: list[str] | None = None,
        *,
        drift_verified: bool = False,
        source_label: str = "Preview",
    ) -> None:
        try:
            with Image.open(image_path) as img:
                transposed = ImageOps.exif_transpose(img).copy()
            transposed.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            self._preview_pil_orig = transposed
            self._last_preview_path = image_path
            self.btn_open_full.configure(state="normal")
            self.lbl_preview_source.configure(text=f"  {source_label}  ", text_color=ui.INFO_TEXT)
            self._render_preview_image()
        except Exception as exc:
            LOG.warning("Could not render preview image: %s", exc)

        self.lbl_exif.configure(text=f"EXIF: {ah.format_exif_strip(summary)}")
        warnings = list(dict.fromkeys(list(summary.get("warnings", [])) + list(extra_warnings or [])))
        show_quick_flicker = False
        if warnings:
            self.lbl_exif_warn.configure(text="⚠ " + " | ".join(warnings), text_color=ui.WARN_TEXT)
            show_quick_flicker = True
        elif drift_verified:
            self.lbl_exif_warn.configure(
                text="✓ Exposure, focus & color verified steady across 2 frames",
                text_color=ui.SUCCESS_TEXT,
            )
        elif summary.get("exif_lock_unverified"):
            self.lbl_exif_warn.configure(
                text="ℹ Pixel/GCam EXIF omits WB lock flag — run 2-frame drift test to verify lock",
                text_color=ui.INFO_TEXT,
            )
            show_quick_flicker = True
        else:
            self.lbl_exif_warn.configure(text="✓ Manual exposure & WB locked", text_color=ui.SUCCESS_TEXT)

        if show_quick_flicker:
            self.btn_quick_flicker.grid(row=0, column=1, rowspan=2, padx=(0, 12), pady=8, sticky="e")
        else:
            self.btn_quick_flicker.grid_forget()

        if dcim_count is not None:
            self._dcim_verified_count = dcim_count
            self._update_counters_ui()

    def _update_counters_ui(self) -> None:
        try:
            fps = max(1, int(float(self.var_fps.get() or 30)))
        except ValueError:
            fps = 30
        secs = self._snaps_taken / fps
        self.lbl_frames.configure(text=f"{self._snaps_taken} ({secs:.1f}s)")
        self.lbl_layer.configure(text=str(self._current_layer))

        since_last = (time.time() - self._last_snap_ts) if self._last_snap_ts is not None else None
        grace_sec = 15.0 if self.config_data.get("adb", {}).get("camera_app") in {"gcam_mod", "pixel_camera"} else 3.0
        if self._dcim_verified_count is None:
            self.lbl_dcim.configure(text="—", text_color=ui.TEXT_PRIMARY)
        else:
            lagging = ah.is_dcim_count_lagging(
                self._snaps_taken,
                self._dcim_verified_count,
                session_active=self._session_active,
                seconds_since_last_snap=since_last,
                grace_sec=grace_sec,
            )
            if self._dcim_has_pending and self._dcim_verified_count >= max(0, self._snaps_taken - 2):
                lagging = False
            if lagging:
                self.lbl_dcim.configure(
                    text=f"{self._dcim_verified_count}/{self._snaps_taken} ⚠",
                    text_color=ui.WARN_TEXT,
                )
            else:
                self.lbl_dcim.configure(
                    text=f"{self._dcim_verified_count}/{self._snaps_taken} ✓",
                    text_color=ui.SUCCESS_TEXT,
                )

    def _tick_clock_labels(self) -> None:
        if self._closing:
            return
        if self._last_snap_ts is not None:
            elapsed = time.time() - self._last_snap_ts
            self.lbl_last_snap.configure(text=ah.format_elapsed_ago(elapsed))
        self.after(1000, self._tick_clock_labels)

    def _handle_daemon_event(self, event_type: str, data: dict[str, Any]) -> None:
        if event_type == "moonraker_status":
            if data.get("connected"):
                self._set_status_card(self.card_voron, "Connected · Idle", ui.SUCCESS, ui.SUCCESS_TEXT)
                self._set_session_badge("READY", ui.BG_ELEVATED, ui.SUCCESS_TEXT)
            else:
                self._set_status_card(self.card_voron, "Reconnecting…", ui.WARN, ui.WARN_TEXT)
                self._set_session_badge("RECONNECTING", ui.BG_ELEVATED, ui.WARN_TEXT)
        elif event_type == "print_stats":
            state = data.get("state", "idle")
            fname = pt.sanitize_print_name(data.get("filename", ""))
            if state == "printing":
                self._set_status_card(self.card_voron, f"Printing · {fname}", ui.SUCCESS, ui.SUCCESS_TEXT)
                self._set_session_badge("RECORDING", ui.ACCENT_SOFT, ui.INFO_TEXT)
            else:
                self._set_status_card(self.card_voron, f"{state.title()} ({fname})", ui.ACCENT, ui.TEXT_PRIMARY)
        elif event_type == "klipper_enabled":
            en = int(data.get("enabled", 0))
            if en:
                self._set_status_card(self.card_klipper, "Armed ✓", ui.SUCCESS, ui.SUCCESS_TEXT)
            else:
                self._set_status_card(self.card_klipper, "Disabled", ui.TEXT_MUTED, ui.TEXT_SECONDARY)
        elif event_type == "session_started":
            self._session_active = True
            self._session_baseline = set(self._daemon.session_baseline) if self._daemon else set()
            self._snaps_taken = 0
            self._dcim_verified_count = 0
            self._last_preview_snap = 0
            self._set_session_badge("RECORDING", ui.ACCENT_SOFT, ui.INFO_TEXT)
            self._update_counters_ui()
        elif event_type == "snap":
            self._snaps_taken = int(data.get("snap_count", self._snaps_taken + 1))
            self._current_layer = str(data.get("layer") or "—")
            self._last_snap_ts = float(data.get("timestamp", time.time()))
            self._update_counters_ui()
            try:
                every = max(1, int(float(self.var_preview_every.get() or 10)))
            except ValueError:
                every = 10
            if self._snaps_taken == 1 or (self._snaps_taken - self._last_preview_snap) >= every:
                self._last_preview_snap = self._snaps_taken
                self.refresh_preview_now()
        elif event_type == "session_finishing":
            self._finishing = True
            self._set_status_card(self.card_voron, "Pulling & encoding 4K…", ui.ACCENT, ui.INFO_TEXT)
            self._set_session_badge("ENCODING 4K", ui.ACCENT_SOFT, ui.INFO_TEXT)
        elif event_type == "session_finished":
            self._finishing = False
            self._session_active = False
            self._update_counters_ui()
            self._set_status_card(self.card_voron, "Timelapse ready ✓", ui.SUCCESS, ui.SUCCESS_TEXT)
            self._set_session_badge("COMPLETE ✓", ui.BG_ELEVATED, ui.SUCCESS_TEXT)

    def _drain_ui_queue(self) -> None:
        if self._closing:
            return
        while True:
            try:
                kind, payload = self.ui_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "log":
                levelno, msg = payload
                self._append_log_entry(levelno, str(msg))
            elif kind == "daemon_event":
                ev_type, ev_data = payload
                self._handle_daemon_event(ev_type, ev_data)
            elif kind == "daemon_stopped":
                self._session_active = False
                self._stopping = False
                self._sync_record_button()
                self._set_session_badge("STANDBY", ui.BG_ELEVATED, ui.TEXT_SECONDARY)
                self._set_status_card(self.card_voron, "Standby (daemon stopped)", ui.TEXT_MUTED, ui.TEXT_SECONDARY)
                self._set_status_card(self.card_klipper, "Disabled", ui.TEXT_MUTED, ui.TEXT_SECONDARY)
            elif kind == "health":
                transport = payload.get("transport", "USB")
                serial = payload.get("serial", "")
                transport_tag = f"Wi-Fi ({serial})" if transport == "Wi-Fi" and serial else transport
                if payload.get("connected"):
                    lvl = payload.get("level")
                    temp = payload.get("temperature_c")
                    lvl_s = f"{lvl}%" if lvl is not None else "?%"
                    temp_s = f"{temp:.1f}°C" if temp is not None else "?°C"
                    hot = bool(payload.get("temp_warning"))
                    bar_c = ui.WARN if hot else ui.SUCCESS
                    txt_c = ui.WARN_TEXT if hot else ui.SUCCESS_TEXT
                    warn_sfx = " ⚠ HOT" if hot else ""
                    self._set_status_card(self.card_pixel, f"{transport_tag} · {lvl_s} · {temp_s}{warn_sfx}", bar_c, txt_c)

                    focused_now = bool(payload.get("camera_focused", payload.get("open_camera_focused")))
                    self._camera_focused = focused_now
                    if focused_now:
                        self._set_status_card(self.card_cam_app, "Focused ✓", ui.SUCCESS, ui.SUCCESS_TEXT)
                    else:
                        self._set_status_card(self.card_cam_app, "Not Focused ⚠ (click)", ui.WARN, ui.WARN_TEXT)
                    if self._session_active and "session_dcim_count" in payload:
                        self._dcim_verified_count = int(payload["session_dcim_count"])
                        self._dcim_has_pending = bool(payload.get("has_pending_files", False))
                        self._update_counters_ui()
                else:
                    self._camera_focused = False
                    self._set_status_card(
                        self.card_pixel, f"{transport_tag} Offline / Unauth", ui.DANGER, ui.DANGER_TEXT
                    )
                    self._set_status_card(self.card_cam_app, "Unknown", ui.TEXT_MUTED, ui.TEXT_SECONDARY)
            elif kind == "gcam_install_result":
                ok, pkg_or_err, activity = payload
                if ok:
                    if pkg_or_err:
                        self.var_gcam_pkg.set(pkg_or_err)
                        self.config_data["adb"]["gcam_package"] = pkg_or_err
                    if activity:
                        self.config_data["adb"]["gcam_activity"] = activity
                    self.config_data["adb"]["camera_app"] = "gcam_mod"
                    self.config_data["adb"]["camera_dir"] = "/sdcard/DCIM/Camera"
                    self.var_camera_choice.set(CAMERA_KEY_TO_CHOICE["gcam_mod"])
                    self._sync_camera_mode_ui("gcam_mod")
                    ah.save_config_yaml(self.config_path, self.config_data)
                    LOG.info("GCam APK installed (%s). Launching once to grant permissions...", pkg_or_err or "detected")
                    self._focus_open_camera()
                    self._trigger_immediate_health_refresh()
                else:
                    LOG.error("GCam APK install failed: %s", pkg_or_err)
            elif kind == "gcam_detect_result":
                pkgs, act = payload
                if pkgs:
                    chosen = pkgs[0]
                    self.var_gcam_pkg.set(chosen)
                    self.config_data["adb"]["gcam_package"] = chosen
                    if act:
                        self.config_data["adb"]["gcam_activity"] = act
                    ah.save_config_yaml(self.config_path, self.config_data)
                    LOG.info("Detected GCam package: %s (all: %s)", chosen, ", ".join(pkgs))
                    self._trigger_immediate_health_refresh()
                else:
                    LOG.warning("No modded GCam APK found on phone. Click 'Guide' or 'Install APK…'.")
            elif kind == "oled_unexpected_exit":
                self._oled_is_off = False
                self._oled_ctrl.turn_on()
                self._oled_off_proc = None
                self._sync_oled_button()
                LOG.warning("Phone OLED-off helper stopped (%s).", payload)
            elif kind == "wifi_switch_result":
                self.btn_switch_wifi.configure(state="normal", text="Switch to Wi-Fi ADB (1-Click)")
                ok, result = payload
                if ok:
                    self._set_active_adb_serial(result)
                    LOG.info("Wi-Fi ADB ready at %s — safe to unplug USB cable.", result)
                    self._trigger_immediate_health_refresh()
                else:
                    LOG.warning("Wi-Fi ADB failed: %s", result)
            elif kind == "wifi_usb_result":
                self._set_active_adb_serial("", save_wifi_history=False)
                LOG.info("Switched back to USB ADB (%s).", payload)
                self._trigger_immediate_health_refresh()
            elif kind == "preview":
                dest, summary, dcim_cnt, src_label = payload
                self._update_preview_widget(dest, summary, dcim_cnt, source_label=src_label)
            elif kind == "preview_drift":
                dest, summary, issues = payload
                self._update_preview_widget(
                    dest,
                    summary,
                    None,
                    extra_warnings=issues,
                    drift_verified=(len(issues) == 0),
                    source_label="Flicker Drift Test",
                )
            elif kind == "preview_btn_reset":
                self.btn_refresh_preview.configure(state="normal", text="Refresh")
            elif kind == "snap_btn_reset":
                self.btn_test_snap.configure(state="normal", text="2. Test Snap + EXIF")
                self.btn_quick_snap.configure(state="normal", text="Test Snap")
            elif kind == "flicker_btn_reset":
                self.btn_flicker_test.configure(state="normal", text="3. 2-Frame Drift Test")
                self.btn_quick_flicker.configure(state="normal")
            elif kind == "capture_sync_status":
                ok, text = payload
                if not self._capture_dirty:
                    self.lbl_capture_status.configure(
                        text=text, text_color=ui.SUCCESS_TEXT if ok else ui.WARN_TEXT
                    )
            elif kind == "moonraker_test_result":
                ok, detail = payload
                self.btn_test_mr.configure(state="normal", text="Save & Test Moonraker Connection")
                self.lbl_mr_test_status.configure(
                    text=("✓ " if ok else "⚠ ") + detail,
                    text_color=ui.SUCCESS_TEXT if ok else ui.DANGER_TEXT,
                )
                LOG.info("Moonraker test: %s", detail) if ok else LOG.warning("Moonraker test: %s", detail)
            elif kind == "pixel_xmls":
                names = [p[1] for p in payload] if payload else ["(none found on phone)"]
                self.opt_pixel_xml.configure(values=names)
                self.var_pixel_xml.set(names[0])
            elif kind == "refresh_local_xml":
                self._refresh_preset_lists_local()
            elif kind == "update_available":
                self._update_info = payload
                tag = str(payload.get("tag", "")).strip()
                self.btn_update_badge.configure(
                    text=f"Update {tag} ↗",
                    width=max(108, len(tag) * 7 + 62),
                )
                self.btn_update_badge.pack(side="left", padx=(8, 0))
                LOG.info("Update available: %s (%s)", tag, payload.get("url", ""))

        self.after(150, self._drain_ui_queue)

    def on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._oled_is_off:
            self.set_pixel_oled_on(wake=True)
        self.stop_daemon()
        if self._daemon_thread and self._daemon_thread.is_alive():
            self._daemon_thread.join(timeout=60.0 if self._finishing else 5.0)
        for p in self._temp_dir.glob("*"):
            p.unlink(missing_ok=True)
        self.destroy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=APP_TITLE)
    parser.add_argument(
        "--config",
        type=Path,
        default=DAEMON_DIR / "config.yaml",
        help="Path to daemon config.yaml.",
    )
    parser.add_argument(
        "--auto-close-ms",
        type=int,
        default=0,
        help="Optional auto-close delay in milliseconds (for smoke testing).",
    )
    args = parser.parse_args(argv)
    app = TimelapseStudioApp(
        args.config,
        auto_close_ms=args.auto_close_ms if args.auto_close_ms > 0 else None,
    )
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
