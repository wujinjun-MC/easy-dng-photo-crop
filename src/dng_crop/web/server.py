from __future__ import annotations

import io
import os
import string
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, render_template, request

from ..core.config import AppConfig, load_config, save_config
from ..core.cropper import crop_dng, get_codec_capabilities
from ..core.models import CropMode, CropRect, DngSaveOptions
from ..core.naming import (
    DEFAULT_CROP_SUBDIR,
    _existing_lower_names,
    get_next_output_path,
    scan_dng_entries,
)
from ..core.preview import PreviewCache
from ..core.save_queue import AsyncSaveQueue, SaveJob


@dataclass
class WebState:
    """Mutable server-side workspace state guarded by a lock."""

    work_dir: Path
    output_dir: Path
    sync_output_dir: bool
    mode: CropMode
    dng_save: DngSaveOptions
    app_config: AppConfig
    save_queue: AsyncSaveQueue
    saved_counts: dict[str, int] = field(default_factory=dict)
    out_names_cache_dir: Path | None = None
    out_names_cache_ts: float = 0.0
    out_names_cache: set[str] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)


def _get_cached_output_names(state: WebState, output_dir: Path, ttl: float = 2.0) -> set[str]:
    """Return cached lowercase filenames in output_dir to avoid repeated scandir during preloads."""
    now = time.monotonic()
    with state.lock:
        if (
            state.out_names_cache_dir == output_dir
            and (now - state.out_names_cache_ts) < ttl
        ):
            return set(state.out_names_cache)

    names = _existing_lower_names(output_dir)
    with state.lock:
        state.out_names_cache_dir = output_dir
        state.out_names_cache_ts = now
        state.out_names_cache = names
        return set(names)


def _invalidate_output_names_cache(state: WebState) -> None:
    with state.lock:
        state.out_names_cache_ts = 0.0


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
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or filename in (".", "..")
        or not filename.lower().endswith(".dng")
    ):
        return None
    candidate = work_dir / filename
    try:
        if not candidate.is_file():
            return None
        if candidate.is_symlink():
            resolved = candidate.resolve()
            resolved.relative_to(work_dir.resolve())
            return resolved
        return candidate
    except (OSError, ValueError):
        return None


_LOCALHOST_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _is_remote_request() -> bool:
    """Detect whether the current HTTP request comes from a non-localhost client."""
    # Allow explicit override (?remote=1 / ?remote=0) for testing or user preference
    override = request.args.get("remote")
    if override in ("1", "true", "yes"):
        return True
    if override in ("0", "false", "no"):
        return False

    remote_addr = (request.remote_addr or "").strip().lower()
    host_only = (request.host or "").split(":")[0].strip().lower()
    if remote_addr and remote_addr not in _LOCALHOST_HOSTS:
        return True
    if host_only and host_only not in _LOCALHOST_HOSTS:
        return True
    return False


def _serialize_state(state: WebState, is_remote: bool = False) -> dict[str, Any]:
    with state.lock:
        work_dir = state.work_dir
        output_dir = state.output_dir
        sync_out = state.sync_output_dir
        mode = state.mode
        dng_save = state.dng_save
        preview_max_dim = state.app_config.preview_max_dim
        config_path = str(state.app_config.config_path) if state.app_config.config_path else None
        counts = dict(state.saved_counts)

    entries = scan_dng_entries(work_dir, exclude_dir=output_dir)
    file_entries = [
        {
            "name": item.name,
            "size": item.size,
            "mtime_ns": item.mtime_ns,
            "saved_count": counts.get(str(item.path), 0),
        }
        for item in entries
    ]

    return {
        "work_dir": str(work_dir),
        "output_dir": str(output_dir),
        "sync_output_dir": sync_out,
        "custom_output_dir": not sync_out,
        "mode": mode.value,
        "dng_save": dng_save.to_dict(),
        "preview_max_dim": preview_max_dim,
        "is_remote": is_remote,
        "config_path": config_path,
        "capabilities": get_codec_capabilities(dng_save.adobe_dng_converter_path),
        "queue": state.save_queue.snapshot(),
        "files": file_entries,
    }


def create_app(
    work_dir: Path | None = None,
    output_dir: Path | None = None,
    default_mode: CropMode | None = None,
    app_config: AppConfig | None = None,
) -> Flask:
    """Create and configure the Flask WebUI application."""
    cfg = app_config if app_config is not None else load_config()
    resolved_work = (
        work_dir.resolve()
        if work_dir is not None
        else cfg.resolve_work_dir()
    )
    default_synced_out = (resolved_work / DEFAULT_CROP_SUBDIR).resolve()
    if output_dir is not None:
        resolved_out = output_dir.resolve()
        sync_out = resolved_out == default_synced_out
    else:
        sync_out = bool(cfg.sync_output_dir)
        resolved_out = cfg.resolve_output_dir(resolved_work)
    resolved_mode = default_mode if default_mode is not None else cfg.crop_mode

    state_holder: list[WebState] = []

    def _on_job_update(job: SaveJob) -> None:
        if job.status == "done" and job.result is not None and state_holder:
            st = state_holder[0]
            key = str(job.result.input_path.resolve())
            with st.lock:
                st.saved_counts[key] = st.saved_counts.get(key, 0) + 1
                st.out_names_cache_ts = 0.0

    save_queue = AsyncSaveQueue(on_job_update=_on_job_update)
    state = WebState(
        work_dir=resolved_work,
        output_dir=resolved_out,
        sync_output_dir=sync_out,
        mode=resolved_mode,
        dng_save=cfg.dng_save,
        app_config=cfg,
        save_queue=save_queue,
    )
    state_holder.append(state)
    preview_cache = PreviewCache(max_items=32, max_concurrent_renders=2)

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
        return jsonify(_serialize_state(state, is_remote=_is_remote_request()))

    @app.post("/api/config")
    def api_update_config() -> tuple[Response, int] | Response:
        payload = request.get_json(silent=True) or {}

        new_work_str = payload.get("work_dir")
        new_out_str = payload.get("output_dir")
        new_sync_out = payload.get("sync_output_dir")
        new_mode_str = payload.get("mode")
        new_dng_save = payload.get("dng_save")
        persist_yaml = bool(payload.get("persist", False))

        with state.lock:
            if new_sync_out is not None:
                state.sync_output_dir = bool(new_sync_out)

            if new_work_str is not None:
                candidate = Path(str(new_work_str).strip()).expanduser().resolve()
                if not candidate.is_dir():
                    return (
                        jsonify({"error": f"Working directory does not exist: {candidate}"}),
                        400,
                    )
                state.work_dir = candidate
                if state.sync_output_dir and new_out_str is None:
                    state.output_dir = (state.work_dir / DEFAULT_CROP_SUBDIR).resolve()

            if new_out_str is not None:
                cleaned = str(new_out_str).strip()
                if cleaned:
                    out_candidate = Path(cleaned).expanduser().resolve()
                    state.output_dir = out_candidate
                    # Manual Save Dir edit unlinks sync unless explicitly re-enabled
                    if new_sync_out is None:
                        state.sync_output_dir = False

            if state.sync_output_dir:
                state.output_dir = (state.work_dir / DEFAULT_CROP_SUBDIR).resolve()

            if new_work_str is not None or new_out_str is not None or new_sync_out is not None:
                state.out_names_cache_ts = 0.0

            if new_mode_str is not None:
                try:
                    state.mode = CropMode(str(new_mode_str))
                except ValueError:
                    return (jsonify({"error": f"Invalid crop mode: {new_mode_str}"}), 400)

            if isinstance(new_dng_save, dict):
                merged = state.dng_save.to_dict()
                merged.update(new_dng_save)
                state.dng_save = DngSaveOptions.from_dict(merged)

            saved_yaml_path: str | None = None
            if persist_yaml:
                state.app_config.work_dir = str(state.work_dir)
                state.app_config.sync_output_dir = bool(state.sync_output_dir)
                state.app_config.output_dir = (
                    DEFAULT_CROP_SUBDIR
                    if state.sync_output_dir
                    else str(state.output_dir)
                )
                state.app_config.crop_mode = state.mode
                state.app_config.dng_save = state.dng_save
                saved_yaml_path = str(save_config(state.app_config))

        resp_data = _serialize_state(state, is_remote=_is_remote_request())
        if saved_yaml_path is not None:
            resp_data["saved_config_path"] = saved_yaml_path
        return jsonify(resp_data)

    @app.get("/api/fs/list")
    def api_fs_list() -> tuple[Response, int] | Response:
        raw_path = request.args.get("path", "").strip()
        if not raw_path:
            with state.lock:
                target = state.work_dir
        else:
            target = Path(raw_path).expanduser().resolve()

        if not target.is_dir():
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
            with os.scandir(target) as it:
                for entry in it:
                    try:
                        if entry.is_dir():
                            subdirs.append(
                                {
                                    "name": entry.name,
                                    "path": entry.path,
                                }
                            )
                        elif entry.name.lower().endswith(".dng") and entry.is_file():
                            dng_count_here += 1
                    except OSError:
                        continue
            subdirs.sort(key=lambda item: item["name"].lower())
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
            info = preview_cache.get_info(file_path)
            existing_names = _get_cached_output_names(state, output_dir)
            next_out = get_next_output_path(
                file_path,
                output_dir,
                existing_lower=existing_names,
            )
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
            default_full_dim = state.app_config.preview_max_dim
        file_path = _resolve_file_in_work_dir(work_dir, filename)
        if file_path is None:
            return (jsonify({"error": f"DNG file not found: {filename}"}), 404)

        tier = request.args.get("tier", default="full").strip().lower()
        if tier == "thumb":
            default_dim = 640
            default_quality = 72
        else:
            default_dim = default_full_dim
            default_quality = 90

        max_dim = request.args.get("max_dim", default=default_dim, type=int)
        max_dim = max(160, min(4096, max_dim))
        quality = request.args.get("quality", default=default_quality, type=int)
        quality = max(45, min(95, quality))

        stat = file_path.stat()
        etag = f'"{stat.st_mtime_ns}-{stat.st_size}-{tier}-{max_dim}-{quality}"'
        if request.headers.get("If-None-Match") == etag:
            return Response(status=304)

        try:
            jpeg_bytes = preview_cache.get_preview_jpeg_bytes(
                file_path,
                max_dim=max_dim,
                quality=quality,
            )
        except Exception as exc:
            return (jsonify({"error": str(exc)}), 500)

        resp = Response(jpeg_bytes, mimetype="image/jpeg")
        resp.headers["ETag"] = etag
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    @app.post("/api/crop")
    def api_crop() -> tuple[Response, int] | Response:
        payload = request.get_json(silent=True) or {}
        filename = str(payload.get("filename", ""))
        rect_data = payload.get("rect")
        mode_str = payload.get("mode")
        opts_override = payload.get("dng_save")

        if not isinstance(rect_data, dict):
            return (jsonify({"error": "Missing or invalid 'rect' payload."}), 400)

        with state.lock:
            work_dir = state.work_dir
            output_dir = state.output_dir
            default_mode_val = state.mode
            save_opts = state.dng_save

        if isinstance(opts_override, dict):
            merged = save_opts.to_dict()
            merged.update(opts_override)
            save_opts = DngSaveOptions.from_dict(merged)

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
                save_options=save_opts,
            )
        except RuntimeError as exc:
            return (jsonify({"error": str(exc), "suggest_metadata": True}), 422)
        except Exception as exc:
            return (jsonify({"error": str(exc)}), 500)

        key = str(file_path.resolve())
        with state.lock:
            state.saved_counts[key] = state.saved_counts.get(key, 0) + 1
            saved_cnt = state.saved_counts[key]
            state.out_names_cache_ts = 0.0

        next_out = get_next_output_path(file_path, output_dir)
        return jsonify(
            {
                "result": result.to_dict(),
                "saved_count": saved_cnt,
                "next_output_name": next_out.name,
                "next_output_path": str(next_out),
            }
        )

    @app.post("/api/crop/enqueue")
    def api_crop_enqueue() -> tuple[Response, int] | Response:
        payload = request.get_json(silent=True) or {}
        filename = str(payload.get("filename", ""))
        rect_data = payload.get("rect")
        mode_str = payload.get("mode")
        opts_override = payload.get("dng_save")

        if not isinstance(rect_data, dict):
            return (jsonify({"error": "Missing or invalid 'rect' payload."}), 400)

        with state.lock:
            work_dir = state.work_dir
            output_dir = state.output_dir
            default_mode_val = state.mode
            save_opts = state.dng_save

        if isinstance(opts_override, dict):
            merged = save_opts.to_dict()
            merged.update(opts_override)
            save_opts = DngSaveOptions.from_dict(merged)

        file_path = _resolve_file_in_work_dir(work_dir, filename)
        if file_path is None:
            return (jsonify({"error": f"DNG file not found: {filename}"}), 404)

        try:
            mode = CropMode(mode_str) if mode_str else default_mode_val
            rect = CropRect.from_dict(rect_data)
        except Exception as exc:
            return (jsonify({"error": f"Invalid crop parameters: {exc}"}), 400)

        job = state.save_queue.enqueue(
            input_path=file_path,
            crop_rect=rect,
            output_dir=output_dir,
            mode=mode,
            save_options=save_opts,
        )
        return (
            jsonify(
                {
                    "job": job.to_dict(),
                    "queue": state.save_queue.snapshot(),
                }
            ),
            202,
        )

    @app.get("/api/queue")
    def api_queue_status() -> Response:
        with state.lock:
            work_dir = state.work_dir
            counts_by_path = dict(state.saved_counts)

        # Pure in-memory lookup: zero directory scanning on 450ms queue polls!
        saved_by_name: dict[str, int] = {}
        for path_str, cnt in counts_by_path.items():
            p = Path(path_str)
            if p.parent == work_dir:
                saved_by_name[p.name] = cnt
        return jsonify(
            {
                "queue": state.save_queue.snapshot(),
                "saved_counts": saved_by_name,
            }
        )

    return app
