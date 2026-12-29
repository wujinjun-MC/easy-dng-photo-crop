from __future__ import annotations

import io
import os
import string
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, render_template, request

from ..core.cropper import crop_dng, get_codec_capabilities, inspect_dng
from ..core.models import CropMode, CropRect
from ..core.naming import DEFAULT_CROP_SUBDIR, get_next_output_path, scan_dng_files
from ..core.preview import PreviewCache


@dataclass
class WebState:
    """Mutable server-side workspace state guarded by a lock."""

    work_dir: Path
    output_dir: Path
    custom_output_dir: bool
    mode: CropMode
    saved_counts: dict[str, int] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


def _list_windows_drives() -> list[str]:
    if sys.platform != "win32":
        return ["/"]
    drives: list[str] = []
    for letter in string.ascii_uppercase:
        drive_path = f"{letter}:\\"
        if os.path.exists(drive_path):
            drives.append(drive_path)
    return drives


def _resolve_file_in_work_dir(work_dir: Path, filename: str) -> Path | None:
    if not filename or Path(filename).name != filename:
        return None
    candidate = (work_dir / filename).resolve()
    try:
        candidate.relative_to(work_dir.resolve())
    except ValueError:
        return None
    if not candidate.is_file() or candidate.suffix.lower() != ".dng":
        return None
    return candidate


def _serialize_state(state: WebState) -> dict[str, Any]:
    with state.lock:
        work_dir = state.work_dir
        output_dir = state.output_dir
        custom_out = state.custom_output_dir
        mode = state.mode
        counts = dict(state.saved_counts)

    files = scan_dng_files(work_dir, exclude_dir=output_dir)
    file_entries = []
    for fpath in files:
        try:
            fsize = fpath.stat().st_size
        except OSError:
            fsize = 0
        file_entries.append(
            {
                "name": fpath.name,
                "size": fsize,
                "saved_count": counts.get(str(fpath.resolve()), 0),
            }
        )

    return {
        "work_dir": str(work_dir),
        "output_dir": str(output_dir),
        "custom_output_dir": custom_out,
        "mode": mode.value,
        "capabilities": get_codec_capabilities(),
        "files": file_entries,
    }


def create_app(
    work_dir: Path | None = None,
    output_dir: Path | None = None,
    default_mode: CropMode = CropMode.PHYSICAL,
) -> Flask:
    """Create and configure the Flask WebUI application."""
    resolved_work = (work_dir or Path.cwd()).resolve()
    custom_out = output_dir is not None
    resolved_out = (
        output_dir.resolve()
        if output_dir is not None
        else (resolved_work / DEFAULT_CROP_SUBDIR)
    )

    state = WebState(
        work_dir=resolved_work,
        output_dir=resolved_out,
        custom_output_dir=custom_out,
        mode=default_mode,
    )
    preview_cache = PreviewCache(max_items=16)

    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config["JSON_SORT_KEYS"] = False
    app.config["DNG_STATE"] = state

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/api/state")
    def api_get_state() -> Response:
        return jsonify(_serialize_state(state))

    @app.post("/api/config")
    def api_update_config() -> tuple[Response, int] | Response:
        payload = request.get_json(silent=True) or {}

        new_work_str = payload.get("work_dir")
        new_out_str = payload.get("output_dir")
        new_mode_str = payload.get("mode")

        with state.lock:
            if new_work_str is not None:
                candidate = Path(str(new_work_str).strip()).expanduser().resolve()
                if not candidate.is_dir():
                    return (
                        jsonify({"error": f"Working directory does not exist: {candidate}"}),
                        400,
                    )
                state.work_dir = candidate
                if not state.custom_output_dir and new_out_str is None:
                    state.output_dir = state.work_dir / DEFAULT_CROP_SUBDIR

            if new_out_str is not None:
                cleaned = str(new_out_str).strip()
                if cleaned:
                    out_candidate = Path(cleaned).expanduser().resolve()
                    state.output_dir = out_candidate
                    state.custom_output_dir = (
                        out_candidate != (state.work_dir / DEFAULT_CROP_SUBDIR).resolve()
                    )

            if new_mode_str is not None:
                try:
                    state.mode = CropMode(str(new_mode_str))
                except ValueError:
                    return (jsonify({"error": f"Invalid crop mode: {new_mode_str}"}), 400)

        return jsonify(_serialize_state(state))

    @app.get("/api/fs/list")
    def api_fs_list() -> tuple[Response, int] | Response:
        raw_path = request.args.get("path", "").strip()
        if not raw_path:
            with state.lock:
                target = state.work_dir
        else:
            target = Path(raw_path).expanduser().resolve()

        if not target.is_dir():
            # Walk up until an existing parent is found
            fallback = target
            while not fallback.is_dir() and fallback != fallback.parent:
                fallback = fallback.parent
            if not fallback.is_dir():
                return (jsonify({"error": f"Directory not found: {target}"}), 404)
            target = fallback

        parent = str(target.parent) if target.parent != target else None
        subdirs: list[dict[str, Any]] = []
        dng_count_here = 0
        try:
            for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
                try:
                    if entry.is_dir():
                        subdirs.append(
                            {
                                "name": entry.name,
                                "path": str(entry),
                            }
                        )
                    elif entry.is_file() and entry.suffix.lower() == ".dng":
                        dng_count_here += 1
                except OSError:
                    continue
        except PermissionError:
            return (jsonify({"error": f"Permission denied: {target}"}), 403)

        return jsonify(
            {
                "path": str(target),
                "parent": parent,
                "drives": _list_windows_drives(),
                "dng_count": dng_count_here,
                "subdirs": subdirs,
            }
        )

    @app.get("/api/files/<path:filename>/info")
    def api_file_info(filename: str) -> tuple[Response, int] | Response:
        with state.lock:
            work_dir = state.work_dir
            output_dir = state.output_dir
        file_path = _resolve_file_in_work_dir(work_dir, filename)
        if file_path is None:
            return (jsonify({"error": f"DNG file not found: {filename}"}), 404)

        try:
            info = inspect_dng(file_path)
            next_out = get_next_output_path(file_path, output_dir)
        except Exception as exc:
            return (jsonify({"error": str(exc)}), 500)

        return jsonify(
            {
                "info": info.to_dict(),
                "next_output_name": next_out.name,
                "next_output_path": str(next_out),
            }
        )

    @app.get("/api/files/<path:filename>/preview")
    def api_file_preview(filename: str) -> tuple[Response, int] | Response:
        with state.lock:
            work_dir = state.work_dir
        file_path = _resolve_file_in_work_dir(work_dir, filename)
        if file_path is None:
            return (jsonify({"error": f"DNG file not found: {filename}"}), 404)

        max_dim = request.args.get("max_dim", default=2048, type=int)
        max_dim = max(256, min(4096, max_dim))

        stat = file_path.stat()
        etag = f'"{stat.st_mtime_ns}-{stat.st_size}-{max_dim}"'
        if request.headers.get("If-None-Match") == etag:
            return Response(status=304)

        try:
            img, _ = preview_cache.get_preview(file_path, max_dim=max_dim)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
        except Exception as exc:
            return (jsonify({"error": str(exc)}), 500)

        resp = Response(buf.getvalue(), mimetype="image/jpeg")
        resp.headers["ETag"] = etag
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.post("/api/crop")
    def api_crop() -> tuple[Response, int] | Response:
        payload = request.get_json(silent=True) or {}
        filename = str(payload.get("filename", ""))
        rect_data = payload.get("rect")
        mode_str = payload.get("mode")

        if not isinstance(rect_data, dict):
            return (jsonify({"error": "Missing or invalid 'rect' payload."}), 400)

        with state.lock:
            work_dir = state.work_dir
            output_dir = state.output_dir
            default_mode_val = state.mode

        file_path = _resolve_file_in_work_dir(work_dir, filename)
        if file_path is None:
            return (jsonify({"error": f"DNG file not found: {filename}"}), 404)

        try:
            mode = CropMode(mode_str) if mode_str else default_mode_val
            rect = CropRect.from_dict(rect_data)
        except Exception as exc:
            return (jsonify({"error": f"Invalid crop parameters: {exc}"}), 400)

        try:
            result = crop_dng(
                input_path=file_path,
                crop_rect=rect,
                output_dir=output_dir,
                mode=mode,
            )
        except RuntimeError as exc:
            return (jsonify({"error": str(exc), "suggest_metadata": True}), 422)
        except Exception as exc:
            return (jsonify({"error": str(exc)}), 500)

        key = str(file_path.resolve())
        with state.lock:
            state.saved_counts[key] = state.saved_counts.get(key, 0) + 1
            saved_cnt = state.saved_counts[key]

        next_out = get_next_output_path(file_path, output_dir)
        return jsonify(
            {
                "result": result.to_dict(),
                "saved_count": saved_cnt,
                "next_output_name": next_out.name,
                "next_output_path": str(next_out),
            }
        )

    return app
