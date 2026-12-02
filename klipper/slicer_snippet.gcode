; =============================================================================
; Klipper & Slicer Integration Reference — 3D Printer Timelapse Studio
; =============================================================================
;
; 1) KLIPPER (printer.cfg):
;    Upload klipper/pixel_timelapse.cfg to your Klipper config directory
;    (e.g. ~/printer_data/config/) and include it in printer.cfg:
;
;      [include pixel_timelapse.cfg]
;
;    (pixel_timelapse.cfg already enables [respond], which Moonraker needs.)
;
; 2) KLIPPER START / END HOOKS (in your PRINT_START / PRINT_END macros, or in
;    your slicer's Start / End G-code if you do not use Klipper start/end macros):
;
;    - At the end of PRINT_START (after homing, mesh, heating, priming, and
;      turning on enclosure lights if you have them):
;        PIXEL_PRINT_START
;
;    - Inside PRINT_END (after finishing moves and parking the toolhead clear
;      of the printed part, while enclosure lights are still on if applicable):
;        PIXEL_PRINT_END
;
;    - CANCEL_PRINT needs no macro edit: the daemon automatically finishes and
;      assembles frames when Moonraker print_stats transitions to cancelled/error.
;
; 3) SLICER LAYER HOOK (add this single line so each layer triggers a capture):
;    - OrcaSlicer / Bambu Studio:
;        Printer Settings -> Machine G-code -> Before layer change G-code
;    - PrusaSlicer / SuperSlicer:
;        Printer Settings -> Custom G-code -> Before layer change G-code
;    - Cura:
;        Extensions -> Post Processing -> Modify G-Code -> Insert at layer change (Before)
;
PIXEL_TIMELAPSE_SNAP
;
; Notes:
; - PIXEL_TIMELAPSE_CONFIG defaults to ENABLED=0. Regular prints never park or
;   wait when 3D-Printer-Timelapse-Studio.bat (or Start-Timelapse.bat) is not running.
; - In Time Interval mode (MODE=interval), the daemon captures on a timer and
;   does not rely on PIXEL_TIMELAPSE_SNAP.
; - If you previously used moonraker-timelapse (TIMELAPSE_TAKE_FRAME), disable
;   or remove it from the slicer profile so the toolhead does not park twice.
