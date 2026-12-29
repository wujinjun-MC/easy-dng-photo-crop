from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

from .core.config import load_config
from .core.cropper import crop_dng
from .core.models import (
    CropMode,
    CropRect,
    DngSaveOptions,
    HdrOutputMode,
    JpegPreviewSize,
)


def _add_common_config_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        dest="config_path",
        default=None,
        help="Path to YAML configuration file (defaults to ./config.yaml).",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dng-crop",
        description="Easy lossless .dng photo cropping tool with HDR preservation.",
    )
    _add_common_config_arg(parser)
    subparsers = parser.add_subparsers(dest="command")

    # GUI subcommand
    gui_parser = subparsers.add_parser(
        "gui",
        help="Launch Python desktop GUI (tkinter).",
    )
    _add_common_config_arg(gui_parser)
    gui_parser.add_argument(
        "--dir",
        dest="work_dir",
        default=None,
        help="Working directory containing .dng files (overrides config.yaml).",
    )
    gui_parser.add_argument(
        "--output",
        dest="output_dir",
        default=None,
        help="Output folder for cropped files (overrides config.yaml).",
    )
    gui_parser.add_argument(
        "--mode",
        choices=[CropMode.PHYSICAL.value, CropMode.METADATA.value],
        default=None,
        help="Default lossless crop mode (overrides config.yaml).",
    )

    # WebUI subcommand
    web_parser = subparsers.add_parser(
        "web",
        help="Launch local WebUI server (Flask + HTML5 Canvas).",
    )
    _add_common_config_arg(web_parser)
    web_parser.add_argument(
        "--dir",
        dest="work_dir",
        default=None,
        help="Working directory containing .dng files (overrides config.yaml).",
    )
    web_parser.add_argument(
        "--output",
        dest="output_dir",
        default=None,
        help="Output folder for cropped files (overrides config.yaml).",
    )
    web_parser.add_argument(
        "--host",
        default=None,
        help="Host interface to bind (overrides config.yaml).",
    )
    web_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Port to bind (overrides config.yaml).",
    )
    web_parser.add_argument(
        "--open",
        dest="open_browser",
        action="store_true",
        help="Automatically open the WebUI in the default browser.",
    )
    web_parser.add_argument(
        "--mode",
        choices=[CropMode.PHYSICAL.value, CropMode.METADATA.value],
        default=None,
        help="Default lossless crop mode (overrides config.yaml).",
    )

    # Headless CLI crop subcommand
    crop_parser = subparsers.add_parser(
        "crop",
        help="Crop a single .dng file from the command line.",
    )
    _add_common_config_arg(crop_parser)
    crop_parser.add_argument("input_file", help="Path to input .dng file.")
    crop_parser.add_argument(
        "--box",
        nargs=4,
        type=int,
        metavar=("X", "Y", "W", "H"),
        required=True,
        help="Display-space crop box: X Y WIDTH HEIGHT in pixels.",
    )
    crop_parser.add_argument(
        "--output",
        dest="output_dir",
        default=None,
        help="Output directory (defaults to config output_dir relative to input file).",
    )
    crop_parser.add_argument(
        "--mode",
        choices=[CropMode.PHYSICAL.value, CropMode.METADATA.value],
        default=None,
        help="Lossless crop mode (overrides config.yaml).",
    )
    crop_parser.add_argument(
        "--no-compress",
        action="store_true",
        help="Disable lossless compression (save uncompressed).",
    )
    crop_parser.add_argument(
        "--no-fast-load",
        action="store_true",
        help="Disable embedding Fast Load Data.",
    )
    crop_parser.add_argument(
        "--jpeg-preview",
        choices=[e.value for e in JpegPreviewSize],
        default=None,
        help="Embedded JPEG preview size: none | medium | full.",
    )
    crop_parser.add_argument(
        "--hdr",
        choices=[e.value for e in HdrOutputMode],
        default=None,
        help="HDR output mode: full | preserve | off.",
    )
    crop_parser.add_argument(
        "--exposure",
        type=float,
        default=None,
        help="Exposure compensation in EV (-5.0 to +5.0), saved to XMP metadata.",
    )
    crop_parser.add_argument(
        "--backend",
        choices=["auto", "adobe_dng_converter", "builtin"],
        default=None,
        help="DNG encoder backend: auto | adobe_dng_converter | builtin.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    command = args.command or "gui"

    cfg_path = Path(args.config_path) if getattr(args, "config_path", None) else None
    app_config = load_config(cfg_path)

    if command == "gui":
        from .gui.app import launch_gui

        work_dir = (
            Path(args.work_dir).resolve()
            if getattr(args, "work_dir", None)
            else app_config.resolve_work_dir()
        )
        output_dir = (
            Path(args.output_dir).resolve()
            if getattr(args, "output_dir", None)
            else app_config.resolve_output_dir(work_dir)
        )
        mode = (
            CropMode(args.mode)
            if getattr(args, "mode", None)
            else app_config.crop_mode
        )
        launch_gui(
            work_dir=work_dir,
            output_dir=output_dir,
            default_mode=mode,
            app_config=app_config,
        )
        return 0

    if command == "web":
        from .web.server import create_app

        work_dir = (
            Path(args.work_dir).resolve()
            if args.work_dir
            else app_config.resolve_work_dir()
        )
        output_dir = (
            Path(args.output_dir).resolve()
            if args.output_dir
            else app_config.resolve_output_dir(work_dir)
        )
        mode = CropMode(args.mode) if args.mode else app_config.crop_mode
        host = args.host or app_config.web_host
        port = args.port if args.port is not None else app_config.web_port

        app = create_app(
            work_dir=work_dir,
            output_dir=output_dir,
            default_mode=mode,
            app_config=app_config,
        )
        url = f"http://{host}:{port}/"
        print(f"Easy DNG Crop WebUI running at {url}")
        print(f"  Config file: {app_config.config_path}")
        print(f"  Working dir: {work_dir}")
        print(f"  Output dir : {output_dir}")
        if args.open_browser:
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        app.run(
            host=host,
            port=port,
            debug=False,
            threaded=True,
        )
        return 0

    if command == "crop":
        src = Path(args.input_file).resolve()
        out_dir = (
            Path(args.output_dir).resolve()
            if args.output_dir
            else app_config.resolve_output_dir(src.parent)
        )
        mode = CropMode(args.mode) if args.mode else app_config.crop_mode

        base_opts = app_config.dng_save
        hdr_mode = (
            HdrOutputMode(args.hdr) if args.hdr else base_opts.hdr_mode
        )
        hdr_enabled = (hdr_mode != HdrOutputMode.OFF) if args.hdr else base_opts.hdr_enabled
        save_opts = DngSaveOptions(
            lossless_compression=False if args.no_compress else base_opts.lossless_compression,
            embed_fast_load_data=False if args.no_fast_load else base_opts.embed_fast_load_data,
            jpeg_preview=(
                JpegPreviewSize(args.jpeg_preview)
                if args.jpeg_preview
                else base_opts.jpeg_preview
            ),
            hdr_enabled=hdr_enabled,
            hdr_mode=hdr_mode,
            hdr_max_value=base_opts.hdr_max_value,
            exposure=(
                max(-5.0, min(5.0, round(args.exposure, 2)))
                if args.exposure is not None
                else base_opts.exposure
            ),
            backend=args.backend or base_opts.backend,
            adobe_dng_converter_path=base_opts.adobe_dng_converter_path,
        )

        rect = CropRect(
            x=args.box[0],
            y=args.box[1],
            width=args.box[2],
            height=args.box[3],
        )
        result = crop_dng(
            input_path=src,
            crop_rect=rect,
            output_dir=out_dir,
            mode=mode,
            save_options=save_opts,
        )
        print(
            f"Saved: {result.output_path} "
            f"({result.output_file_size:,} bytes, mode={result.mode_used.value})"
        )
        if result.preserved_hdr_features:
            print("Details:", ", ".join(result.preserved_hdr_features))
        for warn in result.warnings:
            print("Warning:", warn, file=sys.stderr)
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
