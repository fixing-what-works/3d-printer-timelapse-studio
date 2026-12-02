# Open Camera XML Presets

This folder stores exported **Open Camera** settings backups (`*.xml`) synced with your Pixel 7 Pro via **Voron Pixel Timelapse Studio** (`Camera Setup & XML Presets` tab).

## How to Save & Reuse a Camera Preset

1. Open **Open Camera** on your Pixel 7 Pro (or click **Frame & Lock Camera** in the app).
2. Tune and lock **Focus (`MF`)**, **ISO (`M`)**, **Shutter Speed (`M`)**, **White Balance**, **Resolution (`4080×3072` or `3840×2160`)**, and **Volume keys → Take photo**.
3. In Open Camera go to **Settings → Settings manager → Save settings**, and give it a clear name (for example `voron_white_led.xml`).
4. In **Voron Pixel Timelapse Studio**, open **Camera Setup & XML Presets** and click **Pull XML from Pixel** to back it up into this folder.
5. Later (or after resetting Open Camera), select any XML here and click **Push Selected XML to Pixel**, then load it in Open Camera via **Settings → Settings manager → Load settings**.

> **Note:** On Android 11–15, Open Camera stores its XML backups under `/sdcard/Android/data/net.sourceforge.opencamera/files/backups/`. Uninstalling Open Camera deletes that app folder, so keeping a copy here protects your tuned settings.
