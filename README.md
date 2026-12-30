# Easy DNG Photo Crop

[English](README.md) | [简体中文](README-zh.md)

An easy-to-use, genuinely lossless `.dng` photo cropping tool with **HDR luminance & metadata preservation**, **Python Desktop GUI (`tkinter`)**, **Browser WebUI (`Flask` + HTML5 Canvas)**, **CLI**, and **YAML configuration**.

---

## Features

- **Interactive Crop & Fine-Tuning**: Click and drag to define a crop region, drag any of the 8 corner/edge handles or interior to adjust, enter exact `(X, Y, W, H)` pixel coordinates, lock aspect ratios (`Free`, `Original`, `1:1`, `3:2`, `4:3`, `16:9` + swap), undo (`Ctrl+Z`), or clear (`Esc` / `C` / `Delete`).
- **True Lossless Quality & HDR Preservation**:
  - **Physical Pixels Mode (default)**: Directly slices raw Bayer CFA / Linear / 16-bit & 32-bit Float HDR pixel matrices without demosaicing or quantization, preserves CFA phase with exact 1 px accuracy via `DefaultCropOrigin`, removes stale raw MD5 digests (`NewRawImageDigest` / `RawImageDigest`) for Adobe Camera Raw compatibility, and mathematically remaps `ProfileGainTableMap` (tag `52525`), `OpcodeList1/2/3` (including 4-channel Bayer pitch-aligned `GainMap` & `FixVignetteRadial`), auxiliary GainMap SubIFDs, and MPF JPEG GainMaps.
  - **DNG Metadata Mode**: Keeps the raw bitstream and MakerNotes 100% byte-for-byte untouched while updating `DefaultCropOrigin` / `DefaultCropSize` and proportionally cropping embedded previews.
- **Configurable DNG Save Options (YAML-backed)**:
  - **Lossless Compression** (default: enabled — official 2-comp Lossless JPEG via Adobe DNG Converter if installed, or built-in tiled Lossless JPEG / Deflate fallback)
  - **Embed Fast Load Data** (default: enabled)
  - **JPEG Preview** (`full` default / `medium` / `none`)
  - **HDR Output** (default: enabled, `full` with Adobe Camera Raw `crs:HDREditMode="1"` & `crs:HDRMaxValue="+8.00"` / `preserve` / `off`)
- **Dual UI + CLI**:
  - Zero-extra-GUI-dependency `tkinter` desktop app (`python main.py`)
  - Zero-build-step `Flask` + HTML5 Canvas WebUI (`python main.py web --open`) with built-in local folder browser modal
  - Headless CLI (`python main.py crop ...`)
- **Fast Non-Blocking Workflow**:
  - Background FIFO async save queue (`Save & Next` advances immediately without waiting, and never jumps unexpectedly if you manually switch images)
  - Window close (`WM_DELETE_WINDOW`) and browser tab (`beforeunload`) warning when save tasks are still pending
  - Per-photo remembered crop regions (switching photos and returning restores each photo's crop)
  - Sequential conflict-free output naming (`<name>-01.dng`, `<name>-02.dng`, ...) defaulting to `<work_dir>/crop`

---

## Requirements & Installation

- Python `3.11` – `3.14`
- Optional: **Adobe DNG Converter** (auto-detected on Windows/macOS when installed for official Adobe Lossless JPEG & Fast Load Data; automatically falls back to the built-in Python lossless encoder when absent)

```bash
pip install -r requirements.txt
```

Core dependencies: `tifffile`, `pillow`, `numpy`, `opencv-python`, `flask`, `pyyaml`.  
Optional codec dependencies (included in `requirements.txt`): `imagecodecs`, `rawpy`.

---

## Quick Start

```bash
# 1. Launch Python Desktop GUI (defaults to current working directory -> ./crop)
python main.py
python main.py gui --dir "D:\Photos\RAW" --output "D:\Photos\RAW\crop"

# 2. Launch Browser WebUI
python main.py web --open
python main.py web --dir "D:\Photos\RAW" --port 5000 --open

# 3. Headless CLI crop
python main.py crop input.dng --box 100 100 1200 800 --mode physical
```

Use `--config path/to/config.yaml` with any subcommand to load a custom YAML configuration file.

---

## Configuration (`config.yaml` / `config.example.yaml`)

[`config.example.yaml`](config.example.yaml) is the tracked configuration template. On startup, if `config.yaml` does not exist yet, `dng-crop` automatically copies `config.example.yaml` to `config.yaml` (which is git-ignored for your local settings). Search order: `--config`, `./config.yaml`, `<repo>/config.yaml`, `~/.dng-crop/config.yaml`. You can edit `config.yaml` directly or click **Save YAML Config** in the GUI or WebUI.

```yaml
paths:
  work_dir: null          # null = current working directory
  output_dir: crop        # relative to work_dir, or an absolute path

crop:
  mode: physical          # physical | metadata
  aspect_ratio: free      # free | original | 1:1 | 3:2 | 4:3 | 16:9

dng_save:
  lossless_compression: true
  embed_fast_load_data: true
  jpeg_preview: full      # full | medium | none
  hdr:
    enabled: true
    mode: full            # full | preserve | off
    max_value: "+8.00"
  backend: auto           # auto | adobe_dng_converter | builtin
  adobe_dng_converter_path: null

ui:
  preview_max_dim: 2048
  web_host: 127.0.0.1
  web_port: 5000
```

---

## Keyboard & Mouse Shortcuts

| Shortcut | Action |
| --- | --- |
| `Enter` / `Ctrl+S` | Enqueue lossless crop save (`-01`, `-02`...) |
| `Ctrl+Alt+S` | Save crop and immediately jump to next photo |
| `Esc` / `C` / `Delete` | Clear current crop selection |
| `A` | Select full image |
| `↑` `↓` `←` `→` | Move crop by `1 px` (`Shift` = `10 px`); or prev/next photo if no crop |
| `Ctrl + ↑ ↓ ← →` | Resize crop edge by `1 px` (`Ctrl+Shift` = `10 px`) |
| `[` / `]` / `PgUp` / `PgDn` | Previous / Next `.dng` photo |
| `Ctrl + Alt + Mouse Wheel` | Previous / Next `.dng` photo |
| `Mouse Wheel` / `+` / `-` | Zoom in / Zoom out |
| `Shift + Mouse Wheel` | Pan canvas left / right |
| `Alt + Mouse Wheel` | Pan canvas up / down |
| `Space + Drag` / Middle or Right Drag | Pan canvas freely |
| `0` / `F` | Fit image to viewport |
| `1` | Zoom to 100% (1:1 pixels) |
| `M` | Toggle Physical Pixels / DNG Metadata mode |
| `Ctrl+Z` | Undo last crop box change |
| `R` / `F5` | Refresh working directory |
| `Ctrl+O` / `Ctrl+Shift+O` | Change working directory / Change save folder |
| `?` / `F1` | Toggle shortcuts help dialog |

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

---

## Project Structure

```text
dng-crop/
├── config.example.yaml          # YAML configuration template (auto-copied to config.yaml)
├── main.py                      # Root CLI launcher
├── pyproject.toml               # Package metadata & dependencies
├── requirements.txt             # Python dependencies
├── src/dng_crop/
│   ├── __main__.py              # CLI dispatcher (gui / web / crop)
│   ├── core/                    # Shared lossless DNG, HDR, YAML & async queue engine
│   │   ├── config.py
│   │   ├── cropper.py
│   │   ├── geometry.py
│   │   ├── hdr_meta.py
│   │   ├── models.py
│   │   ├── naming.py
│   │   ├── preview.py
│   │   ├── save_queue.py
│   │   └── tiff_dng.py
│   ├── gui/                     # Python tkinter desktop GUI
│   │   ├── app.py
│   │   └── canvas.py
│   └── web/                     # Flask REST API + HTML5 Canvas WebUI
│       ├── server.py
│       ├── templates/index.html
│       └── static/{app.js,style.css}
└── tests/                       # Automated unit, HDR, GUI & Web API tests
```
