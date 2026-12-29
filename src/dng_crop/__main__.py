from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

from .core.cropper import crop_dng
from .core.models import CropMode, CropRect
from .core.naming import DEFAULT_CROP_SUBDIR


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dng-crop",
        description="Easy lossless .dng photo cropping tool with HDR preservation.",
    )
    subparsers = parser.add_subparsers(dest="command")

    # GUI subcommand
    gui_parser = subparsers.add_parser(
        "gui",
        help="Launch Python desktop GUI (tkinter).",
    )
    gui_parser.add_argument(
        "--dir",
        dest="work_dir",
        default=None,
        help="Working directory containing .dng files (defaults to current directory).",
    )
    gui_parser.add_argument(
        "--output",
        dest="output_dir",
        default=None,
        help="Output folder for cropped files (defaults to <work_dir>/crop).",
    )
    gui_parser.add_argument(
        "--mode",
        choices=[CropMode.PHYSICAL.value, CropMode.METADATA.value],
        default=CropMode.PHYSICAL.value,
        help="Default lossless crop mode (default: physical).",
    )

    # WebUI subcommand
    web_parser = subparsers.add_parser(
        "web",
        help="Launch local WebUI server (Flask + HTML5 Canvas).",
    )
    web_parser.add_argument(
        "--dir",
        dest="work_dir",
        default=None,
        help="Working directory containing .dng files (defaults to current directory).",
    )
    web_parser.add_argument(
        "--output",
        dest="output_dir",
        default=None,
        help="Output folder for cropped files (defaults to <work_dir>/crop).",
    )
    web_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host interface to bind (default: 127.0.0.1).",
    )
    web_parser.add_argument(
        "--port",
        type=int,
        default=5000,
        help="Port to bind (default: 5000).",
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
        default=CropMode.PHYSICAL.value,
        help="Default lossless crop mode (default: physical).",
    )

    # Headless CLI crop subcommand
    crop_parser = subparsers.add_parser(
        "crop",
        help="Crop a single .dng file from the command line.",
    )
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
        help="Output directory (defaults to <input_dir>/crop).",
    )
    crop_parser.add_argument(
        "--mode",
        choices=[CropMode.PHYSICAL.value, CropMode.METADATA.value],
        default=CropMode.PHYSICAL.value,
        help="Lossless crop mode (default: physical).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    command = args.command or "gui"

    if command == "gui":
        from .gui.app import launch_gui

        work_dir = Path(args.work_dir).resolve() if getattr(args, "work_dir", None) else Path.cwd()
        output_dir = (
            Path(args.output_dir).resolve()
            if getattr(args, "output_dir", None)
            else work_dir / DEFAULT_CROP_SUBDIR
        )
        mode = CropMode(getattr(args, "mode", CropMode.PHYSICAL.value))
        launch_gui(
            work_dir=work_dir,
            output_dir=output_dir,
            default_mode=mode,
        )
        return 0

    if command == "web":
        from .web.server import create_app

        work_dir = Path(args.work_dir).resolve() if args.work_dir else Path.cwd()
        output_dir = (
            Path(args.output_dir).resolve()
            if args.output_dir
            else work_dir / DEFAULT_CROP_SUBDIR
        )
        mode = CropMode(args.mode)
        app = create_app(
            work_dir=work_dir,
            output_dir=output_dir,
            default_mode=mode,
        )
        url = f"http://{args.host}:{args.port}/"
        print(f"Easy DNG Crop WebUI running at {url}")
        print(f"  Working dir: {work_dir}")
        print(f"  Output dir : {output_dir}")
        if args.open_browser:
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        app.run(
            host=args.host,
            port=args.port,
            debug=False,
            threaded=True,
        )
        return 0

    if command == "crop":
        src = Path(args.input_file).resolve()
        out_dir = (
            Path(args.output_dir).resolve()
            if args.output_dir
            else src.parent / DEFAULT_CROP_SUBDIR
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
            mode=CropMode(args.mode),
        )
        print(f"Saved: {result.output_path} ({result.output_file_size:,} bytes, mode={result.mode_used.value})")
        if result.preserved_hdr_features:
            print("HDR preserved:", ", ".join(result.preserved_hdr_features))
        for warn in result.warnings:
            print("Warning:", warn, file=sys.stderr)
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
