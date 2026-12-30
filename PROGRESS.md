# Easy DNG photo crop — Progress Tracker

Last reviewed: **2026-12-30**. Statuses below reflect the files inspected and verified.

Status key — `[ ]` Not started · `[-]` In progress · `[x]` Completed · `[!]` Needs clarification.

## Current status

| Work area | Status | Evidence and next step |
| --- | --- | --- |
| 1. Structure & Dependencies | [x] | Created `pyproject.toml`, `requirements.txt`, `main.py`; installed `imagecodecs 2026.11.11` & `rawpy 0.28.0`. |
| 2. Core Lossless DNG & HDR Engine | [x] | Implemented `models.py`, `naming.py`, `geometry.py`, `tiff_dng.py`, `hdr_meta.py`, `preview.py`, `cropper.py`, `__main__.py`; verified codec imports (`ljpeg`, `jpegxl`, `rawpy`). |
| 3. Python GUI (`tkinter`) | [x] | Implemented `src/dng_crop/gui/canvas.py` and `app.py` (drag-crop, 8 handles, zoom/pan, mode toggle, folder pickers, shortcuts). |
| 4. WebUI (`Flask` + HTML5 Canvas) | [x] | Implemented `src/dng_crop/web/server.py`, `index.html`, `style.css`, `app.js` (REST API, visual directory browser modal, canvas cropper, shortcuts). |
| 5. Automated & Manual Verification | [x] | All 24 automated tests passing (including `float32` HDR, Bayer CFA portrait, Big-Endian, JPEG-XL, `exiftool` validation, CLI, tkinter GUI smoke test, Flask API, lazy TIFF parsing, 300-file `os.scandir` benchmark, and `config.example.yaml` auto-copy); live browser WebUI E2E verified with 0 errors. |

## Working rules and final checks

- [x] Follow `AGENTS.md` code style (`snake_case`, 4-space indent, multi-line args when >= 3).
- [x] Preserve lossless DNG quality & HDR luminance in both Physical and Metadata modes.
- [x] Verify automated test suite passes cleanly (`python -m unittest discover -s tests -v`).
- [x] Verify WebUI end-to-end in browser and GUI smoke test.
- [x] Commit each milestone with `[MM-DD HH:mm UTC] MESSAGE | Changed files: CHANGED_FILES_COUNT`.

## Next actions

1. Optionally test with real camera/smartphone `.dng` samples (e.g., iPhone ProRAW, Android HDR DNG, Lightroom HDR Merge DNG).

## Execution log

Each entry records the UTC date and time, agent or harness, and operation.

Format:
```
**Date Time(UTC)** (`Agent/Harness Name`) — Message
```

- **2026-12-29 07:49** (`Antigravity`) — Initialized project scaffolding (`pyproject.toml`, `requirements.txt`, `main.py`, `PROGRESS.md`) and started installing optional codec packages (`imagecodecs`, `rawpy`).
- **2026-12-29 07:55** (`Antigravity`) — Implemented complete core lossless DNG & HDR engine (`src/dng_crop/core/*`) and CLI dispatcher (`src/dng_crop/__main__.py`); verified `imagecodecs` (`ljpeg`, `jpegxl`) and `rawpy` availability.
- **2026-12-29 08:02** (`Antigravity`) — Implemented `tkinter` desktop GUI (`src/dng_crop/gui/*`) and Flask + HTML5 Canvas WebUI (`src/dng_crop/web/*`), plus `.gitignore`.
- **2026-12-29 08:04** (`Antigravity`) — Added 16-test automated suite (`tests/*`), fixed `tifffile` SubIFD traversal (`page.pages`) and `tkinter` thread-safe UI queue, verified all 16 tests + `exiftool` + live browser WebUI E2E.
- **2026-12-29 08:27** (`Antigravity`) — Fixed Adobe Camera Raw "file may be damaged" & red-tint bug discovered on real MotionCam/OnePlus DNG (`sample/123.dng`): removed stale `NewRawImageDigest`/`RawImageDigest` in physical crop mode, preserved `RowPitch`/`ColPitch` phase on 4-channel Bayer `GainMap` opcodes, and resampled `GainMap`/`ProfileGainTableMap` cleanly onto `[0.0, 1.0]`. All 18 tests passing.
- **2026-12-29 08:59** (`Antigravity`) — Added YAML configuration system (`config.yaml`, `src/dng_crop/core/config.py`) and DNG save options (`lossless_compression`, `embed_fast_load_data`, `jpeg_preview`, `hdr.enabled/mode/max_value`) with hybrid Adobe DNG Converter + built-in Python lossless backend; exposed controls in tkinter GUI, Flask WebUI, and CLI. All 20 tests passing and verified structure parity against Adobe reference files in `sample/crop/`.
- **2026-12-29 09:30** (`Antigravity`) — Implemented background FIFO `AsyncSaveQueue` (`src/dng_crop/core/save_queue.py`) with non-blocking Save & Next, nav-token guard preventing unwanted auto-advance after manual switches, window/tab close guards (`WM_DELETE_WINDOW` & `beforeunload`), mouse-wheel shortcuts (`Ctrl+Alt+Wheel` switch photo, `Shift+Wheel` horizontal pan, `Alt+Wheel` vertical pan), and per-photo crop memory across GUI & WebUI. All 21 tests passing.
- **2026-12-29 09:35** (`Antigravity`) — Updated directory structure in `AGENTS.md` and created bilingual documentation (`README.md` and `README-zh.md`).
- **2026-12-29 09:57** (`Antigravity`) — Changed "Save & Next" keyboard shortcut from `Ctrl+Shift+S` to `Ctrl+Alt+S` across GUI, WebUI, and README docs.
- **2026-12-29 10:12** (`Antigravity`) — Optimized WebUI image loading: added backend JPEG-byte LRU cache and `tier=thumb`/`tier=full` previews with stable `mtime_ns` ETag caching, frontend prev-2 + next-5 prioritized preloading, and automatic remote (non-localhost) thumbnail-first progressive HD upgrade.
- **2026-12-29 10:56** (`Antigravity`) — Fixed aspect-ratio deformation & display resolution bug on Photoshop/ACR-cropped DNGs: parsed XMP `crs:HasCrop`/`crs:Crop*` and DNG `DefaultUserCrop` in `inspect_dng()`, applied effective crop in `_render_via_rawpy()` (capturing `raw.sizes` before `postprocess`), and added embedded preview aspect-ratio mismatch guard. All 22 tests passing.
- **2026-12-29 14:58** (`Antigravity`) — Added Save Dir sync checkbox (`sync_output_dir` auto-following `<work_dir>/crop`), global Exposure compensation slider (`-5.0` to `+5.0 EV`) with real-time sRGB→Linear LUT preview and XMP `crs:Exposure2012` saving, and auto-zoom-to-crop with conditional pre-create viewport restore on undo/clear across GUI, WebUI, CLI, and `config.yaml`.
- **2026-12-30 10:30** (`Antigravity`) — Optimized loading speed for large folders (hundreds of DNGs) and mechanical HDDs: rewrote `parse_dng(load_payloads=False)` to seek-based metadata-only parsing (0 MB payload RAM, ~1 ms per 24 MB DNG), replaced `iterdir()`+per-file `stat()`/`resolve()` with `os.scandir()` (`scan_dng_entries`), added `PreviewCache` `DngInfo` cache + singleflight deduplication + bounded I/O semaphore + libjpeg DCT draft scaling, moved GUI folder scanning & next-name lookup off the UI thread with a single latest-wins preview worker and O(1) listbox row updates, eliminated `/api/queue` disk rescans, and switched WebUI file list to `DocumentFragment` + event delegation + O(1) row updates + sequential HDD-friendly preloading. All 23 tests passing.
- **2026-12-30 15:05** (`Antigravity`) — Switched tracked configuration template to `config.example.yaml`, added `config.yaml` to `.gitignore`, and updated `load_config()` to automatically copy `config.example.yaml` to `config.yaml` on startup when absent; updated `AGENTS.md`, `README.md`, `README-zh.md`, and added unit test coverage (24 tests passing).
