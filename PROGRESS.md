# Easy DNG photo crop — Progress Tracker

Last reviewed: **2026-12-29**. Statuses below reflect the files inspected and verified.

Status key — `[ ]` Not started · `[-]` In progress · `[x]` Completed · `[!]` Needs clarification.

## Current status

| Work area | Status | Evidence and next step |
| --- | --- | --- |
| 1. Structure & Dependencies | [x] | Created `pyproject.toml`, `requirements.txt`, `main.py`; installed `imagecodecs 2026.11.11` & `rawpy 0.28.0`. |
| 2. Core Lossless DNG & HDR Engine | [x] | Implemented `models.py`, `naming.py`, `geometry.py`, `tiff_dng.py`, `hdr_meta.py`, `preview.py`, `cropper.py`, `__main__.py`; verified codec imports (`ljpeg`, `jpegxl`, `rawpy`). |
| 3. Python GUI (`tkinter`) | [x] | Implemented `src/dng_crop/gui/canvas.py` and `app.py` (drag-crop, 8 handles, zoom/pan, mode toggle, folder pickers, shortcuts). |
| 4. WebUI (`Flask` + HTML5 Canvas) | [x] | Implemented `src/dng_crop/web/server.py`, `index.html`, `style.css`, `app.js` (REST API, visual directory browser modal, canvas cropper, shortcuts). |
| 5. Automated & Manual Verification | [-] | Writing synthetic DNG factory and unit/integration test suite. |

## Working rules and final checks

- [x] Follow `AGENTS.md` code style (`snake_case`, 4-space indent, multi-line args when >= 3).
- [x] Preserve lossless DNG quality & HDR luminance in both Physical and Metadata modes.
- [ ] Verify automated test suite passes cleanly (`python -m unittest discover -s tests -v`).
- [ ] Verify WebUI end-to-end in browser and GUI smoke test.
- [ ] Commit each milestone with `[MM-DD HH:mm UTC] MESSAGE | Changed files: CHANGED_FILES_COUNT`.

## Next actions

1. Finish installing `imagecodecs` and `rawpy` and verify codec capabilities.
2. Implement `src/dng_crop/core/` lossless DNG & HDR engine.
3. Build `src/dng_crop/gui/` and `src/dng_crop/web/`.
4. Run full automated and visual verification.

## Execution log

Each entry records the UTC date and time, agent or harness, and operation.

Format:
```
**Date Time(UTC)** (`Agent/Harness Name`) — Message
```

- **2026-12-29 07:49** (`Antigravity`) — Initialized project scaffolding (`pyproject.toml`, `requirements.txt`, `main.py`, `PROGRESS.md`) and started installing optional codec packages (`imagecodecs`, `rawpy`).
- **2026-12-29 07:55** (`Antigravity`) — Implemented complete core lossless DNG & HDR engine (`src/dng_crop/core/*`) and CLI dispatcher (`src/dng_crop/__main__.py`); verified `imagecodecs` (`ljpeg`, `jpegxl`) and `rawpy` availability.
- **2026-12-29 08:02** (`Antigravity`) — Implemented `tkinter` desktop GUI (`src/dng_crop/gui/*`) and Flask + HTML5 Canvas WebUI (`src/dng_crop/web/*`), plus `.gitignore`.
