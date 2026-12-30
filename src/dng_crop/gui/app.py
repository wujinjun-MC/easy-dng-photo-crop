from __future__ import annotations

import ctypes
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from ..core.config import AppConfig, load_config, save_config
from ..core.cropper import crop_dng, get_codec_capabilities, inspect_dng
from ..core.models import (
    CropMode,
    CropRect,
    CropResult,
    DngInfo,
    DngSaveOptions,
    HdrOutputMode,
    JpegPreviewSize,
)
from ..core.naming import (
    DEFAULT_CROP_SUBDIR,
    ScannedDngFile,
    get_next_output_path,
    scan_dng_entries,
)
from ..core.preview import PreviewCache
from ..core.save_queue import AsyncSaveQueue, SaveJob
from .canvas import CropCanvas

_ASPECT_PRESETS: list[tuple[str, float | None]] = [
    ("Free", None),
    ("Original", -1.0),
    ("1:1", 1.0),
    ("3:2", 3.0 / 2.0),
    ("4:3", 4.0 / 3.0),
    ("16:9", 16.0 / 9.0),
]

_JPEG_PREVIEW_LABELS: list[tuple[str, str]] = [
    ("Full (完整大小)", JpegPreviewSize.FULL.value),
    ("Medium (中等大小)", JpegPreviewSize.MEDIUM.value),
    ("None (无)", JpegPreviewSize.NONE.value),
]

_HDR_MODE_LABELS: list[tuple[str, str]] = [
    ("Full (完全)", HdrOutputMode.FULL.value),
    ("Preserve (仅保留)", HdrOutputMode.PRESERVE.value),
    ("Off (关闭)", HdrOutputMode.OFF.value),
]

_SHORTCUT_HELP = """Keyboard Shortcuts

  Enter / Ctrl+S          Save cropped .dng (-01, -02...)
  Ctrl+Alt+S              Save crop and open next photo
  Esc / C / Delete        Clear current crop selection
  A                       Select full image
  Arrow Keys              Move crop by 1 px (Shift: 10 px)
                          Or prev/next photo when no crop active
  Ctrl + Arrow Keys       Resize crop edge by 1 px (Shift: 10 px)
  [ / ]  or  PgUp / PgDn  Previous / Next .dng photo
  Ctrl+Alt+Mouse Wheel    Previous / Next .dng photo
  + / -  or  Mouse Wheel  Zoom in / Zoom out
  Shift+Mouse Wheel       Pan canvas left / right
  Alt+Mouse Wheel         Pan canvas up / down
  0 / F                   Fit image to window
  1                       Zoom to 100% (1:1 pixels)
  Space + Drag / Mid-Drag Pan canvas
  M                       Toggle Physical / Metadata lossless mode
  Ctrl+Z                  Undo last crop box adjustment
  R / F5                  Refresh working directory
  Ctrl+O                  Change working directory
  Ctrl+Shift+O            Change output folder
  ? / F1                  Show this shortcut reference
"""


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


class DngCropApp:
    """Tkinter desktop studio application for lossless .dng cropping."""

    def __init__(
        self,
        root: tk.Tk,
        work_dir: Path | None = None,
        output_dir: Path | None = None,
        default_mode: CropMode | None = None,
        app_config: AppConfig | None = None,
    ) -> None:
        self.root = root
        self.root.title("Easy DNG Crop — Lossless HDR Photo Cropper")
        self.root.geometry("1360x860")
        self.root.minsize(1000, 660)
        self.root.configure(bg="#14161a")

        self.app_config: AppConfig = app_config if app_config is not None else load_config()
        resolved_mode = default_mode if default_mode is not None else self.app_config.crop_mode

        self.work_dir: Path = (
            work_dir.resolve()
            if work_dir is not None
            else self.app_config.resolve_work_dir()
        )
        default_synced_out = (self.work_dir / DEFAULT_CROP_SUBDIR).resolve()
        if output_dir is not None:
            self.output_dir = output_dir.resolve()
            self.sync_output_dir = self.output_dir == default_synced_out
        else:
            self.sync_output_dir = bool(self.app_config.sync_output_dir)
            self.output_dir = self.app_config.resolve_output_dir(self.work_dir)

        self.files: list[Path] = []
        self._file_index_by_path: dict[Path, int] = {}
        self.current_index: int = -1
        self.current_info: DngInfo | None = None
        self.saved_counts: dict[Path, int] = {}
        self.remembered_crops: dict[Path, CropRect | None] = {}
        self.undo_stack: list[CropRect | None] = []
        self._last_committed_crop: CropRect | None = None
        self._preview_cache = PreviewCache(max_items=16, max_concurrent_renders=1)
        self._scan_generation: int = 0
        self._load_generation: int = 0
        self._nav_generation: int = 0
        self._next_name_generation: int = 0
        self._updating_spinboxes: bool = False
        self._aspect_swapped: bool = False
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._loader_cond = threading.Condition()
        self._loader_stop: bool = False
        self._pending_load_req: tuple[int, Path, Path] | None = None
        self._preload_queue: list[Path] = []
        self._loader_thread = threading.Thread(
            target=self._preview_worker_loop,
            name="DngPreviewLoader",
            daemon=True,
        )
        self._loader_thread.start()
        self.save_queue = AsyncSaveQueue(on_job_update=self._on_queue_job_event_bg)

        # Tk variables
        self.var_work_dir = tk.StringVar(value=str(self.work_dir))
        self.var_output_dir = tk.StringVar(value=str(self.output_dir))
        self.var_sync_output = tk.BooleanVar(value=self.sync_output_dir)
        self.var_mode = tk.StringVar(value=resolved_mode.value)
        initial_aspect = next(
            (name for name, _ in _ASPECT_PRESETS if name.lower() == self.app_config.aspect_ratio.lower()),
            "Free",
        )
        self.var_aspect = tk.StringVar(value=initial_aspect)
        self.var_zoom = tk.StringVar(value="Fit")
        self.var_status = tk.StringVar(value="Ready")
        self.var_queue_status = tk.StringVar(value="Queue: Idle")
        self.var_next_name = tk.StringVar(value="Next output: —")

        # DNG save option Tk variables (loaded from YAML config)
        opts = self.app_config.dng_save
        self.var_lossless_comp = tk.BooleanVar(value=opts.lossless_compression)
        self.var_fast_load = tk.BooleanVar(value=opts.embed_fast_load_data)
        initial_prev_label = next(
            (lbl for lbl, val in _JPEG_PREVIEW_LABELS if val == opts.jpeg_preview.value),
            _JPEG_PREVIEW_LABELS[0][0],
        )
        self.var_jpeg_preview = tk.StringVar(value=initial_prev_label)
        eff_hdr = opts.effective_hdr_mode.value
        initial_hdr_label = next(
            (lbl for lbl, val in _HDR_MODE_LABELS if val == eff_hdr),
            _HDR_MODE_LABELS[0][0],
        )
        self.var_hdr_mode = tk.StringVar(value=initial_hdr_label)
        self.var_exposure = tk.DoubleVar(value=opts.exposure)
        self.var_exposure_label = tk.StringVar(value=f"{opts.exposure:+.2f} EV")

        self.var_x = tk.StringVar(value="0")
        self.var_y = tk.StringVar(value="0")
        self.var_w = tk.StringVar(value="0")
        self.var_h = tk.StringVar(value="0")

        self._configure_styles()
        self._build_layout()
        self._bind_shortcuts()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_window)
        self.root.after(20, self._poll_ui_queue)
        self.refresh_file_list(select_first=True)

    def _poll_ui_queue(self) -> None:
        while True:
            try:
                cb = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                cb()
            except tk.TclError:
                return
        try:
            self.root.after(20, self._poll_ui_queue)
        except tk.TclError:
            pass

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        bg = "#14161a"
        panel = "#1c1f26"
        ctrl = "#262b36"
        fg = "#e6edf3"
        muted = "#8b949e"
        accent = "#0284c7"

        style.configure(".", background=panel, foreground=fg, font=("Segoe UI", 9))
        style.configure("Root.TFrame", background=bg)
        style.configure("Panel.TFrame", background=panel)
        style.configure("Card.TFrame", background="#181b22", relief="flat")
        style.configure("TLabel", background=panel, foreground=fg)
        style.configure("Muted.TLabel", background=panel, foreground=muted)
        style.configure("Card.TLabel", background="#181b22", foreground=fg)
        style.configure("CardMuted.TLabel", background="#181b22", foreground=muted)
        style.configure("Hdr.TLabel", background="#422006", foreground="#fbbf24", padding=(6, 2))
        style.configure(
            "TButton",
            background=ctrl,
            foreground=fg,
            borderwidth=0,
            padding=(10, 5),
        )
        style.map(
            "TButton",
            background=[("active", "#333a48"), ("disabled", "#1b1f27")],
            foreground=[("disabled", "#555d69")],
        )
        style.configure(
            "Accent.TButton",
            background=accent,
            foreground="#ffffff",
            font=("Segoe UI", 9, "bold"),
            padding=(12, 6),
        )
        style.map(
            "Accent.TButton",
            background=[("active", "#0369a1"), ("disabled", "#1e3a4c")],
        )
        style.configure(
            "TRadiobutton",
            background=panel,
            foreground=fg,
            padding=(6, 3),
        )
        style.map("TRadiobutton", background=[("active", panel)])
        style.configure(
            "TCheckbutton",
            background=panel,
            foreground=fg,
            padding=(4, 2),
        )
        style.map("TCheckbutton", background=[("active", panel)])
        style.configure(
            "TCombobox",
            fieldbackground=ctrl,
            background=ctrl,
            foreground=fg,
            arrowcolor=fg,
        )
        style.configure(
            "TEntry",
            fieldbackground=ctrl,
            foreground=fg,
            insertcolor=fg,
            borderwidth=0,
            padding=(6, 4),
        )

    def _build_layout(self) -> None:
        # Top toolbar
        top_bar = ttk.Frame(self.root, style="Panel.TFrame", padding=(10, 8))
        top_bar.pack(side="top", fill="x")

        # Row 1: Working & Output directories
        dir_row = ttk.Frame(top_bar, style="Panel.TFrame")
        dir_row.pack(side="top", fill="x", pady=(0, 6))

        ttk.Label(dir_row, text="Work Dir:", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        work_entry = ttk.Entry(dir_row, textvariable=self.var_work_dir, width=38)
        work_entry.pack(side="left", fill="x", expand=True, padx=(0, 4))
        work_entry.bind("<Return>", lambda _e: self._apply_work_dir_entry())
        ttk.Button(dir_row, text="Browse...", command=self.choose_work_dir).pack(side="left", padx=(0, 14))

        ttk.Label(dir_row, text="Save Dir:", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        out_entry = ttk.Entry(dir_row, textvariable=self.var_output_dir, width=32)
        out_entry.pack(side="left", fill="x", expand=True, padx=(0, 4))
        out_entry.bind("<Return>", lambda _e: self._apply_output_dir_entry())
        ttk.Button(dir_row, text="Browse...", command=self.choose_output_dir).pack(
            side="left",
            padx=(0, 6),
        )
        ttk.Checkbutton(
            dir_row,
            text="同步 (/crop)",
            variable=self.var_sync_output,
            command=self._on_sync_output_toggled,
        ).pack(side="left")

        # Row 2: Mode, Aspect, Zoom, Shortcuts
        ctrl_row = ttk.Frame(top_bar, style="Panel.TFrame")
        ctrl_row.pack(side="top", fill="x")

        ttk.Label(ctrl_row, text="Lossless Mode:", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        ttk.Radiobutton(
            ctrl_row,
            text="Physical Pixels",
            value=CropMode.PHYSICAL.value,
            variable=self.var_mode,
            command=self._on_mode_changed,
        ).pack(side="left")
        ttk.Radiobutton(
            ctrl_row,
            text="DNG Metadata",
            value=CropMode.METADATA.value,
            variable=self.var_mode,
            command=self._on_mode_changed,
        ).pack(side="left", padx=(0, 14))

        ttk.Label(ctrl_row, text="Aspect:", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        aspect_combo = ttk.Combobox(
            ctrl_row,
            textvariable=self.var_aspect,
            values=[name for name, _ in _ASPECT_PRESETS],
            state="readonly",
            width=9,
        )
        aspect_combo.pack(side="left", padx=(0, 4))
        aspect_combo.bind("<<ComboboxSelected>>", lambda _e: self._apply_aspect_ratio())
        ttk.Button(ctrl_row, text="Swap", width=5, command=self._swap_aspect_ratio).pack(
            side="left",
            padx=(0, 14),
        )

        # Zoom controls
        ttk.Button(ctrl_row, text="−", width=3, command=lambda: self.canvas.zoom_by(1 / 1.25)).pack(
            side="left",
            padx=2,
        )
        ttk.Label(ctrl_row, textvariable=self.var_zoom, width=7, anchor="center").pack(side="left")
        ttk.Button(ctrl_row, text="+", width=3, command=lambda: self.canvas.zoom_by(1.25)).pack(
            side="left",
            padx=2,
        )
        ttk.Button(ctrl_row, text="Fit", width=4, command=lambda: self.canvas.fit_to_window()).pack(
            side="left",
            padx=(4, 2),
        )
        ttk.Button(ctrl_row, text="100%", width=5, command=lambda: self.canvas.zoom_to_100()).pack(
            side="left",
            padx=2,
        )

        ttk.Button(ctrl_row, text="Shortcuts (?)", command=self.show_shortcuts_dialog).pack(
            side="right",
        )
        ttk.Button(ctrl_row, text="Refresh", command=lambda: self.refresh_file_list(select_first=False)).pack(
            side="right",
            padx=(0, 6),
        )

        # Row 3: DNG Save Options + YAML Config Persistence
        save_row = ttk.Frame(top_bar, style="Panel.TFrame")
        save_row.pack(side="top", fill="x", pady=(6, 0))

        ttk.Label(save_row, text="DNG Save:", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        ttk.Checkbutton(
            save_row,
            text="无损压缩 (Lossless)",
            variable=self.var_lossless_comp,
        ).pack(side="left", padx=(0, 10))
        ttk.Checkbutton(
            save_row,
            text="快速载入数据 (Fast Load)",
            variable=self.var_fast_load,
        ).pack(side="left", padx=(0, 12))

        ttk.Label(save_row, text="JPEG预览:", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        ttk.Combobox(
            save_row,
            textvariable=self.var_jpeg_preview,
            values=[lbl for lbl, _ in _JPEG_PREVIEW_LABELS],
            state="readonly",
            width=16,
        ).pack(side="left", padx=(0, 12))

        ttk.Label(save_row, text="HDR:", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        ttk.Combobox(
            save_row,
            textvariable=self.var_hdr_mode,
            values=[lbl for lbl, _ in _HDR_MODE_LABELS],
            state="readonly",
            width=14,
        ).pack(side="left", padx=(0, 12))

        ttk.Label(save_row, text="曝光:", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        self.scale_exposure = ttk.Scale(
            save_row,
            from_=-5.0,
            to=5.0,
            orient="horizontal",
            variable=self.var_exposure,
            length=135,
            command=self._on_exposure_changed,
        )
        self.scale_exposure.pack(side="left", padx=(0, 4))
        ttk.Label(
            save_row,
            textvariable=self.var_exposure_label,
            width=8,
            anchor="e",
        ).pack(side="left", padx=(0, 4))
        ttk.Button(save_row, text="0", width=2, command=self._reset_exposure).pack(
            side="left",
            padx=(0, 10),
        )

        ttk.Button(
            save_row,
            text="Save YAML Config",
            command=self.save_yaml_config,
        ).pack(side="right")

        # Main workspace split (sidebar + canvas)
        body = ttk.Frame(self.root, style="Root.TFrame")
        body.pack(side="top", fill="both", expand=True)

        # Left sidebar
        sidebar = ttk.Frame(body, style="Panel.TFrame", width=285, padding=(10, 8))
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        list_hdr = ttk.Frame(sidebar, style="Panel.TFrame")
        list_hdr.pack(side="top", fill="x", pady=(0, 6))
        self.lbl_file_count = ttk.Label(list_hdr, text="DNG Files (0)", font=("Segoe UI", 10, "bold"))
        self.lbl_file_count.pack(side="left")

        list_frame = ttk.Frame(sidebar, style="Panel.TFrame")
        list_frame.pack(side="top", fill="both", expand=True)

        self.file_listbox = tk.Listbox(
            list_frame,
            bg="#111318",
            fg="#e6edf3",
            selectbackground="#0284c7",
            selectforeground="#ffffff",
            highlightthickness=0,
            bd=0,
            activestyle="none",
            font=("Segoe UI", 9),
        )
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=self.file_listbox.yview)
        self.file_listbox.configure(yscrollcommand=scrollbar.set)
        self.file_listbox.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.file_listbox.bind("<<ListboxSelect>>", self._on_listbox_select)

        # Info & HDR card
        info_card = ttk.Frame(sidebar, style="Card.TFrame", padding=(10, 8))
        info_card.pack(side="bottom", fill="x", pady=(8, 0))

        ttk.Label(
            info_card,
            text="File & HDR Info",
            style="Card.TLabel",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w", pady=(0, 4))

        self.lbl_meta_dims = ttk.Label(info_card, text="Dimensions: —", style="CardMuted.TLabel")
        self.lbl_meta_dims.pack(anchor="w")
        self.lbl_meta_fmt = ttk.Label(info_card, text="Format: —", style="CardMuted.TLabel")
        self.lbl_meta_fmt.pack(anchor="w")
        self.lbl_meta_comp = ttk.Label(info_card, text="Compression: —", style="CardMuted.TLabel")
        self.lbl_meta_comp.pack(anchor="w")

        self.hdr_badge_frame = ttk.Frame(info_card, style="Card.TFrame")
        self.hdr_badge_frame.pack(fill="x", pady=(6, 4))

        ttk.Label(
            info_card,
            textvariable=self.var_next_name,
            style="Card.TLabel",
            foreground="#38bdf8",
            wraplength=245,
        ).pack(anchor="w", pady=(4, 0))

        # Right area: canvas + bottom action bar
        right_pane = ttk.Frame(body, style="Root.TFrame")
        right_pane.pack(side="left", fill="both", expand=True)

        self.canvas = CropCanvas(
            right_pane,
            on_crop_change=self._on_canvas_crop_change,
            on_zoom_change=self._on_canvas_zoom_change,
            on_navigate_file=self.step_file,
        )
        self.canvas.set_exposure(self.app_config.dng_save.exposure)
        self.canvas.pack(side="top", fill="both", expand=True)

        # Bottom action bar
        bottom_bar = ttk.Frame(right_pane, style="Panel.TFrame", padding=(10, 8))
        bottom_bar.pack(side="bottom", fill="x")

        coord_frame = ttk.Frame(bottom_bar, style="Panel.TFrame")
        coord_frame.pack(side="left")

        for label, var in (
            ("X:", self.var_x),
            ("Y:", self.var_y),
            ("W:", self.var_w),
            ("H:", self.var_h),
        ):
            ttk.Label(coord_frame, text=label, style="Muted.TLabel").pack(side="left", padx=(6, 2))
            entry = ttk.Entry(coord_frame, textvariable=var, width=6)
            entry.pack(side="left")
            entry.bind("<Return>", lambda _e: self._apply_numeric_crop())
            entry.bind("<FocusOut>", lambda _e: self._apply_numeric_crop())

        btn_frame = ttk.Frame(bottom_bar, style="Panel.TFrame")
        btn_frame.pack(side="right")

        ttk.Button(btn_frame, text="◀ Prev", command=lambda: self.step_file(-1)).pack(
            side="left",
            padx=2,
        )
        ttk.Button(btn_frame, text="Next ▶", command=lambda: self.step_file(1)).pack(
            side="left",
            padx=(2, 10),
        )
        ttk.Button(btn_frame, text="Full (A)", command=self.canvas.select_full).pack(
            side="left",
            padx=2,
        )
        ttk.Button(btn_frame, text="Clear (Esc)", command=self.canvas.clear_crop).pack(
            side="left",
            padx=(2, 10),
        )
        self.btn_save = ttk.Button(
            btn_frame,
            text="Save Crop (Enter)",
            style="Accent.TButton",
            command=lambda: self.save_current_crop(advance_next=False),
        )
        self.btn_save.pack(side="left", padx=2)
        self.btn_save_next = ttk.Button(
            btn_frame,
            text="Save & Next",
            command=lambda: self.save_current_crop(advance_next=True),
        )
        self.btn_save_next.pack(side="left", padx=(2, 0))

        # Status bar
        status_bar = ttk.Frame(self.root, style="Root.TFrame", padding=(10, 4))
        status_bar.pack(side="bottom", fill="x")
        ttk.Label(
            status_bar,
            textvariable=self.var_status,
            background="#14161a",
            foreground="#9ca3af",
            font=("Segoe UI", 8),
        ).pack(side="left")

        self.lbl_queue_status = ttk.Label(
            status_bar,
            textvariable=self.var_queue_status,
            background="#14161a",
            foreground="#6b7280",
            font=("Segoe UI", 8, "bold"),
        )
        self.lbl_queue_status.pack(side="right", padx=(12, 0))

        caps = get_codec_capabilities(self.app_config.dng_save.adobe_dng_converter_path)
        cap_text = (
            f"Adobe DNG Conv={'OK' if caps['adobe_dng_converter'] else 'Builtin'} · "
            f"imagecodecs={'OK' if caps['imagecodecs'] else 'NO'} · "
            f"rawpy={'OK' if caps['rawpy'] else 'NO'}"
        )
        ttk.Label(
            status_bar,
            text=cap_text,
            background="#14161a",
            foreground="#6b7280",
            font=("Segoe UI", 8),
        ).pack(side="right")

    def _is_typing_in_entry(self) -> bool:
        widget = self.root.focus_get()
        return isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox))

    def _bind_shortcuts(self) -> None:
        self.root.bind("<Control-s>", lambda _e: self.save_current_crop(advance_next=False))
        self.root.bind("<Control-Alt-s>", lambda _e: self.save_current_crop(advance_next=True))
        self.root.bind("<Control-Alt-S>", lambda _e: self.save_current_crop(advance_next=True))
        self.root.bind("<Control-o>", lambda _e: self.choose_work_dir())
        self.root.bind("<Control-O>", lambda _e: self.choose_output_dir())
        self.root.bind("<Control-z>", lambda _e: self.undo_crop())
        self.root.bind("<F1>", lambda _e: self.show_shortcuts_dialog())
        self.root.bind("<F5>", lambda _e: self.refresh_file_list(select_first=False))
        self.root.bind("<Escape>", self._on_escape_key)
        self.root.bind("<Return>", self._on_return_key)
        self.root.bind("<Delete>", self._on_delete_key)
        self.root.bind("<Prior>", lambda _e: self.step_file(-1))
        self.root.bind("<Next>", lambda _e: self.step_file(1))
        self.root.bind(
            "<Control-Alt-MouseWheel>",
            lambda e: self.step_file(-1 if e.delta > 0 else 1),
        )
        self.root.bind("<KeyPress-space>", self._on_space_down)
        self.root.bind("<KeyRelease-space>", self._on_space_up)

        # Arrow keys: move / resize crop or navigate files
        for key, dx, dy in (
            ("Left", -1, 0),
            ("Right", 1, 0),
            ("Up", 0, -1),
            ("Down", 0, 1),
        ):
            self.root.bind(
                f"<{key}>",
                lambda e, x=dx, y=dy: self._on_arrow_key(x, y, step=1, resize=False),
            )
            self.root.bind(
                f"<Shift-{key}>",
                lambda e, x=dx, y=dy: self._on_arrow_key(x, y, step=10, resize=False),
            )
            self.root.bind(
                f"<Control-{key}>",
                lambda e, x=dx, y=dy: self._on_arrow_key(x, y, step=1, resize=True),
            )
            self.root.bind(
                f"<Control-Shift-{key}>",
                lambda e, x=dx, y=dy: self._on_arrow_key(x, y, step=10, resize=True),
            )

        self.root.bind("<Key>", self._on_char_key)

    def _on_escape_key(self, _event: tk.Event) -> None:
        if self._is_typing_in_entry():
            self.canvas.focus_set()
            return
        self.canvas.clear_crop()

    def _on_return_key(self, _event: tk.Event) -> None:
        if self._is_typing_in_entry():
            return
        self.save_current_crop(advance_next=False)

    def _on_delete_key(self, _event: tk.Event) -> None:
        if self._is_typing_in_entry():
            return
        self.canvas.clear_crop()

    def _on_space_down(self, _event: tk.Event) -> None:
        if not self._is_typing_in_entry():
            self.canvas.set_space_pan(True)

    def _on_space_up(self, _event: tk.Event) -> None:
        self.canvas.set_space_pan(False)

    def _on_arrow_key(self, dx: int, dy: int, step: int, resize: bool) -> None:
        if self._is_typing_in_entry():
            return
        if self.canvas.get_crop_rect() is None and not resize:
            if dx < 0:
                self.step_file(-1)
            elif dx > 0:
                self.step_file(1)
            return
        self.canvas.nudge_crop(dx * step, dy * step, resize=resize)

    def _on_char_key(self, event: tk.Event) -> None:
        if self._is_typing_in_entry():
            return
        # Ignore when Control is held (handled separately)
        if event.state & 0x0004:
            return
        ch = event.char.lower() if event.char else ""
        if ch == "c":
            self.canvas.clear_crop()
        elif ch == "a":
            self.canvas.select_full()
        elif ch == "[":
            self.step_file(-1)
        elif ch == "]":
            self.step_file(1)
        elif ch in ("+", "="):
            self.canvas.zoom_by(1.25)
        elif ch in ("-", "_"):
            self.canvas.zoom_by(1.0 / 1.25)
        elif ch in ("0", "f"):
            self.canvas.fit_to_window()
        elif ch == "1":
            self.canvas.zoom_to_100()
        elif ch == "m":
            self.toggle_mode()
        elif ch == "r":
            self.refresh_file_list(select_first=False)
        elif ch == "?":
            self.show_shortcuts_dialog()

    def toggle_mode(self) -> None:
        new_mode = (
            CropMode.METADATA.value
            if self.var_mode.get() == CropMode.PHYSICAL.value
            else CropMode.PHYSICAL.value
        )
        self.var_mode.set(new_mode)
        self._on_mode_changed()

    def _on_mode_changed(self) -> None:
        mode = self.var_mode.get()
        label = "Physical Pixel Lossless" if mode == "physical" else "DNG Metadata Lossless"
        self.var_status.set(f"Crop mode switched to: {label}")

    def _apply_aspect_ratio(self) -> None:
        name = self.var_aspect.get()
        ratio: float | None = None
        for preset_name, val in _ASPECT_PRESETS:
            if preset_name == name:
                ratio = val
                break
        if ratio == -1.0:
            if self.current_info is not None and self.current_info.display_height > 0:
                ratio = self.current_info.display_width / self.current_info.display_height
            else:
                ratio = None
        if ratio is not None and self._aspect_swapped and ratio > 0:
            ratio = 1.0 / ratio
        self.canvas.set_aspect_ratio(ratio)

    def _swap_aspect_ratio(self) -> None:
        self._aspect_swapped = not self._aspect_swapped
        self._apply_aspect_ratio()

    def _apply_work_dir_entry(self) -> None:
        candidate = Path(self.var_work_dir.get().strip()).expanduser()
        if candidate.is_dir():
            self.set_work_dir(candidate.resolve())
        else:
            messagebox.showwarning("Invalid Directory", f"Folder does not exist:\n{candidate}")
            self.var_work_dir.set(str(self.work_dir))

    def _on_sync_output_toggled(self) -> None:
        self.sync_output_dir = bool(self.var_sync_output.get())
        if self.sync_output_dir:
            self.output_dir = (self.work_dir / DEFAULT_CROP_SUBDIR).resolve()
            self.var_output_dir.set(str(self.output_dir))
            self._update_next_name_preview()
            self.var_status.set(f"Output directory synced to: {self.output_dir}")
        else:
            self.var_status.set("Output directory sync disabled (custom path)")

    def _on_exposure_changed(self, raw_val: str) -> None:
        try:
            ev = max(-5.0, min(5.0, round(float(raw_val) * 20.0) / 20.0))
        except ValueError:
            return
        self.var_exposure_label.set(f"{ev:+.2f} EV")
        self.canvas.set_exposure(ev)

    def _reset_exposure(self) -> None:
        self.var_exposure.set(0.0)
        self.var_exposure_label.set("+0.00 EV")
        self.canvas.set_exposure(0.0)
        self.var_status.set("Exposure reset to 0.00 EV")

    def _apply_output_dir_entry(self) -> None:
        text = self.var_output_dir.get().strip()
        if not text:
            return
        candidate = Path(text).expanduser().resolve()
        self.output_dir = candidate
        self.sync_output_dir = False
        self.var_sync_output.set(False)
        self.var_output_dir.set(str(self.output_dir))
        self._update_next_name_preview()
        self.var_status.set(f"Output directory set to: {self.output_dir} (sync off)")

    def choose_work_dir(self) -> None:
        selected = filedialog.askdirectory(
            title="Select Working Directory (.dng photos)",
            initialdir=str(self.work_dir),
        )
        if selected:
            self.set_work_dir(Path(selected).resolve())

    def set_work_dir(self, new_dir: Path) -> None:
        self.work_dir = new_dir
        self.var_work_dir.set(str(self.work_dir))
        if self.sync_output_dir:
            self.output_dir = (self.work_dir / DEFAULT_CROP_SUBDIR).resolve()
            self.var_output_dir.set(str(self.output_dir))
        self.refresh_file_list(select_first=True)

    def choose_output_dir(self) -> None:
        initial = self.output_dir if self.output_dir.exists() else self.work_dir
        selected = filedialog.askdirectory(
            title="Select Output Save Folder",
            initialdir=str(initial),
        )
        if selected:
            self.output_dir = Path(selected).resolve()
            self.sync_output_dir = False
            self.var_sync_output.set(False)
            self.var_output_dir.set(str(self.output_dir))
            self._update_next_name_preview()
            self.var_status.set(f"Output directory set to: {self.output_dir} (sync off)")

    def refresh_file_list(self, select_first: bool = False) -> None:
        prev_path = (
            self.files[self.current_index]
            if 0 <= self.current_index < len(self.files)
            else None
        )
        self._scan_generation += 1
        scan_gen = self._scan_generation
        target_work = self.work_dir
        target_out = self.output_dir

        # Cancel pending preloads while scanning a new folder
        with self._loader_cond:
            self._preload_queue.clear()

        self.lbl_file_count.configure(text="DNG Files (scanning...)")
        self.var_status.set(f"Scanning {target_work}...")

        def scan_worker() -> None:
            entries = scan_dng_entries(target_work, exclude_dir=target_out)
            self._ui_queue.put(
                lambda: self._on_scan_complete(
                    scan_gen,
                    target_work,
                    entries,
                    prev_path,
                    select_first,
                )
            )

        threading.Thread(target=scan_worker, name="DngDirScanner", daemon=True).start()

    def _on_scan_complete(
        self,
        scan_gen: int,
        scanned_dir: Path,
        entries: list[ScannedDngFile],
        prev_path: Path | None,
        select_first: bool,
    ) -> None:
        if scan_gen != self._scan_generation or scanned_dir != self.work_dir:
            return

        self.files = [entry.path for entry in entries]
        self._file_index_by_path = {p: idx for idx, p in enumerate(self.files)}
        self.lbl_file_count.configure(text=f"DNG Files ({len(self.files)})")
        self._rebuild_listbox()

        if not self.files:
            self.current_index = -1
            self.current_info = None
            self.canvas.set_placeholder(
                f"No .dng files found in:\n{self.work_dir}\n\nClick 'Browse...' (Ctrl+O) to choose another folder."
            )
            self.canvas.set_image(None)
            self._update_info_card(None)
            self.var_status.set(f"No .dng files in {self.work_dir}")
            return

        target_idx = 0
        if not select_first and prev_path is not None and prev_path in self._file_index_by_path:
            target_idx = self._file_index_by_path[prev_path]
        self.select_file(target_idx)

    def _format_listbox_label(self, path: Path) -> str:
        cnt = self.saved_counts.get(path, 0)
        has_crop = self.remembered_crops.get(path) is not None
        marks: list[str] = []
        if cnt > 0:
            marks.append(f"✓{cnt}")
        if has_crop:
            marks.append("✂")
        prefix = f"[{' '.join(marks)}] " if marks else "  "
        return f"{prefix}{path.name}"

    def _rebuild_listbox(self) -> None:
        self.file_listbox.delete(0, tk.END)
        if not self.files:
            return
        labels = [self._format_listbox_label(path) for path in self.files]
        self.file_listbox.insert(tk.END, *labels)

    def _update_listbox_row(self, path: Path) -> None:
        """Update a single listbox row in O(1) without rebuilding all items."""
        idx = self._file_index_by_path.get(path)
        if idx is None or idx >= self.file_listbox.size():
            return
        is_selected = idx == self.current_index
        self.file_listbox.delete(idx)
        self.file_listbox.insert(idx, self._format_listbox_label(path))
        if is_selected:
            self.file_listbox.selection_set(idx)

    def _on_listbox_select(self, _event: tk.Event) -> None:
        sel = self.file_listbox.curselection()
        if not sel:
            return
        idx = int(sel[0])
        if idx != self.current_index:
            self.select_file(idx)

    def step_file(self, delta: int) -> None:
        if not self.files:
            return
        new_idx = max(0, min(len(self.files) - 1, self.current_index + delta))
        if new_idx != self.current_index:
            self.select_file(new_idx)

    def _preview_worker_loop(self) -> None:
        """Dedicated single background loader (latest-wins active + sequential preload).

        Prevents unbounded thread spawning and HDD head thrashing when the user
        scrolls rapidly through hundreds of DNG files.
        """
        max_dim = max(512, int(self.app_config.preview_max_dim or 2048))
        while True:
            active_req: tuple[int, Path, Path] | None = None
            preload_path: Path | None = None

            with self._loader_cond:
                while (
                    not self._loader_stop
                    and self._pending_load_req is None
                    and not self._preload_queue
                ):
                    self._loader_cond.wait(timeout=0.5)
                if self._loader_stop:
                    return
                if self._pending_load_req is not None:
                    active_req = self._pending_load_req
                    self._pending_load_req = None
                elif self._preload_queue:
                    preload_path = self._preload_queue.pop(0)

            if active_req is not None:
                gen, path, out_dir = active_req
                try:
                    img, info = self._preview_cache.get_preview(path, max_dim=max_dim)
                    next_name = get_next_output_path(path, out_dir).name
                    self._ui_queue.put(
                        lambda g=gen, im=img, inf=info, nn=next_name: self._on_preview_loaded(
                            g,
                            im,
                            inf,
                            nn,
                            None,
                        )
                    )
                except Exception as exc:
                    self._ui_queue.put(
                        lambda g=gen, err=str(exc): self._on_preview_loaded(
                            g,
                            None,
                            None,
                            None,
                            err,
                        )
                    )
            elif preload_path is not None:
                try:
                    self._preview_cache.get_preview(preload_path, max_dim=max_dim)
                except Exception:
                    pass

    def _schedule_gui_preload(self, center_idx: int) -> None:
        """Queue gentle sequential preload of nearest neighbors (+1, +2, -1)."""
        neighbors: list[Path] = []
        for off in (1, 2, -1):
            idx = center_idx + off
            if 0 <= idx < len(self.files):
                neighbors.append(self.files[idx])
        with self._loader_cond:
            self._preload_queue = neighbors
            self._loader_cond.notify()

    def select_file(self, index: int) -> None:
        if not (0 <= index < len(self.files)):
            return
        # Remember current photo's crop rect before navigating away
        if self.current_info is not None:
            self.remembered_crops[self.current_info.path] = self.canvas.get_crop_rect()

        self._nav_generation += 1
        self.current_index = index
        self.file_listbox.selection_clear(0, tk.END)
        self.file_listbox.selection_set(index)
        self.file_listbox.see(index)

        path = self.files[index]
        self.undo_stack.clear()
        self._last_committed_crop = None
        self._load_generation += 1
        gen = self._load_generation
        self.var_status.set(f"Loading {path.name}...")

        with self._loader_cond:
            self._pending_load_req = (gen, path, self.output_dir)
            self._preload_queue.clear()
            self._loader_cond.notify()

    def _on_preview_loaded(
        self,
        gen: int,
        image: object | None,
        info: DngInfo | None,
        next_output_name: str | None,
        error: str | None,
    ) -> None:
        if gen != self._load_generation:
            return
        if error is not None or info is None or image is None:
            self.current_info = None
            self.canvas.set_placeholder(f"Failed to load DNG:\n{error}")
            self.canvas.set_image(None)
            self._update_info_card(None)
            self.var_status.set(f"Load error: {error}")
            return

        self.current_info = info
        remembered = self.remembered_crops.get(info.path)
        self.canvas.set_image(
            preview_image=image,  # type: ignore[arg-type]
            full_width=info.display_width,
            full_height=info.display_height,
            clear_crop=True,
            initial_crop=remembered,
        )
        restored = self.canvas.get_crop_rect()
        self._last_committed_crop = restored
        self._apply_aspect_ratio()
        self._update_info_card(info, next_output_name=next_output_name)
        self._sync_coord_vars(restored)
        restored_note = " (restored previous crop)" if restored is not None else " — Drag on image to crop"
        self.var_status.set(
            f"Loaded {info.path.name} ({info.display_width}×{info.display_height}, "
            f"{_format_size(info.file_size)}){restored_note}"
        )
        self._schedule_gui_preload(self.current_index)

    def _update_info_card(
        self,
        info: DngInfo | None,
        next_output_name: str | None = None,
    ) -> None:
        for child in self.hdr_badge_frame.winfo_children():
            child.destroy()

        if info is None:
            self.lbl_meta_dims.configure(text="Dimensions: —")
            self.lbl_meta_fmt.configure(text="Format: —")
            self.lbl_meta_comp.configure(text="Compression: —")
            self.var_next_name.set("Next output: —")
            return

        bps_str = "/".join(str(b) for b in info.bits_per_sample)
        self.lbl_meta_dims.configure(
            text=f"Display: {info.display_width}×{info.display_height} (Raw: {info.raw_width}×{info.raw_height})",
        )
        self.lbl_meta_fmt.configure(
            text=f"Format: {info.photometric_name} · {bps_str}-bit {info.sample_format_name}",
        )
        self.lbl_meta_comp.configure(
            text=f"Compression: {info.compression_name} · {_format_size(info.file_size)}",
        )

        if info.hdr_info.summary_badges:
            for badge in info.hdr_info.summary_badges[:4]:
                ttk.Label(self.hdr_badge_frame, text=f"HDR: {badge}", style="Hdr.TLabel").pack(
                    anchor="w",
                    pady=1,
                )
        else:
            ttk.Label(
                self.hdr_badge_frame,
                text="Lossless RAW / Full Dynamic Range",
                style="CardMuted.TLabel",
            ).pack(anchor="w")

        if next_output_name is not None:
            self.var_next_name.set(f"Next save: {self.output_dir.name}/{next_output_name}")
        else:
            self._update_next_name_preview()

    def _update_next_name_preview(self) -> None:
        if self.current_info is None:
            self.var_next_name.set("Next output: —")
            return
        self._next_name_generation += 1
        gen = self._next_name_generation
        src_path = self.current_info.path
        out_dir = self.output_dir

        def worker() -> None:
            next_name = get_next_output_path(src_path, out_dir).name

            def apply() -> None:
                if gen == self._next_name_generation and self.current_info is not None:
                    self.var_next_name.set(f"Next save: {out_dir.name}/{next_name}")

            self._ui_queue.put(apply)

        threading.Thread(target=worker, daemon=True).start()

    def _on_canvas_zoom_change(self, zoom: float) -> None:
        self.var_zoom.set(f"{int(round(zoom * 100))}%")

    def _on_canvas_crop_change(self, rect: CropRect | None, final: bool) -> None:
        self._sync_coord_vars(rect)
        if self.current_info is not None:
            resolved = self.current_info.path
            prev_had = self.remembered_crops.get(resolved) is not None
            self.remembered_crops[resolved] = rect
            if final and prev_had != (rect is not None):
                self._update_listbox_row(resolved)
        if final and rect != self._last_committed_crop:
            self.undo_stack.append(self._last_committed_crop)
            if len(self.undo_stack) > 50:
                self.undo_stack.pop(0)
            self._last_committed_crop = rect

    def undo_crop(self) -> None:
        if not self.undo_stack:
            return
        prev = self.undo_stack.pop()
        self._last_committed_crop = prev
        if self.current_info is not None:
            self.remembered_crops[self.current_info.path] = prev
        self.canvas.set_crop_rect(prev, emit=False)
        if prev is None or prev == self.canvas._pre_create_crop_snapshot:
            self.canvas.restore_pre_create_view_if_clean()
        self._sync_coord_vars(prev)
        if self.current_info is not None:
            self._update_listbox_row(self.current_info.path)
        self.var_status.set("Undid last crop adjustment")

    def _sync_coord_vars(self, rect: CropRect | None) -> None:
        self._updating_spinboxes = True
        try:
            if rect is None:
                self.var_x.set("0")
                self.var_y.set("0")
                self.var_w.set("0")
                self.var_h.set("0")
            else:
                self.var_x.set(str(rect.x))
                self.var_y.set(str(rect.y))
                self.var_w.set(str(rect.width))
                self.var_h.set(str(rect.height))
        finally:
            self._updating_spinboxes = False

    def _apply_numeric_crop(self) -> None:
        if self._updating_spinboxes or self.current_info is None:
            return
        try:
            x = int(self.var_x.get().strip())
            y = int(self.var_y.get().strip())
            w = int(self.var_w.get().strip())
            h = int(self.var_h.get().strip())
        except ValueError:
            self._sync_coord_vars(self.canvas.get_crop_rect())
            return
        if w <= 0 or h <= 0:
            self.canvas.clear_crop()
            return
        self.canvas.set_crop_rect(CropRect(x, y, w, h), emit=True, final=True)

    def current_save_options(self) -> DngSaveOptions:
        """Build DngSaveOptions from the current GUI controls."""
        prev_label = self.var_jpeg_preview.get()
        prev_val = next(
            (val for lbl, val in _JPEG_PREVIEW_LABELS if lbl == prev_label),
            JpegPreviewSize.FULL.value,
        )
        hdr_label = self.var_hdr_mode.get()
        hdr_val = next(
            (val for lbl, val in _HDR_MODE_LABELS if lbl == hdr_label),
            HdrOutputMode.FULL.value,
        )
        hdr_mode = HdrOutputMode(hdr_val)
        ev = max(-5.0, min(5.0, round(float(self.var_exposure.get()) * 20.0) / 20.0))
        return DngSaveOptions(
            lossless_compression=bool(self.var_lossless_comp.get()),
            embed_fast_load_data=bool(self.var_fast_load.get()),
            jpeg_preview=JpegPreviewSize(prev_val),
            hdr_enabled=(hdr_mode != HdrOutputMode.OFF),
            hdr_mode=hdr_mode,
            hdr_max_value=self.app_config.dng_save.hdr_max_value,
            exposure=ev,
            backend=self.app_config.dng_save.backend,
            adobe_dng_converter_path=self.app_config.dng_save.adobe_dng_converter_path,
        )

    def save_yaml_config(self) -> None:
        """Persist current directories, mode, aspect, and DNG save options to config.yaml."""
        self.app_config.work_dir = str(self.work_dir)
        self.app_config.sync_output_dir = bool(self.sync_output_dir)
        self.app_config.output_dir = (
            DEFAULT_CROP_SUBDIR
            if self.sync_output_dir
            else str(self.output_dir)
        )
        self.app_config.crop_mode = CropMode(self.var_mode.get())
        self.app_config.aspect_ratio = self.var_aspect.get().lower()
        self.app_config.dng_save = self.current_save_options()
        saved_path = save_config(self.app_config)
        self.var_status.set(f"Saved YAML config to: {saved_path}")

    def _update_queue_indicator(self) -> None:
        snap = self.save_queue.snapshot()
        pending = int(snap["pending_count"])
        active = snap["active_job"]
        if pending > 0:
            active_name = active["filename"] if active else ""
            detail = f" ({active_name})" if active_name else ""
            self.var_queue_status.set(f"Queue: {pending} pending{detail}")
            self.lbl_queue_status.configure(foreground="#fbbf24")
        else:
            self.var_queue_status.set("Queue: Idle")
            self.lbl_queue_status.configure(foreground="#6b7280")

    def _on_queue_job_event_bg(self, job: SaveJob) -> None:
        # Push onto UI queue so Tk widgets are only touched on the main thread
        self._ui_queue.put(lambda j=job: self._on_queue_job_update(j))

    def _on_queue_job_update(self, job: SaveJob) -> None:
        self._update_queue_indicator()
        if job.status == "done" and job.result is not None:
            result = job.result
            resolved = result.input_path.resolve()
            self.saved_counts[resolved] = self.saved_counts.get(resolved, 0) + 1
            self._update_listbox_row(resolved)
            self._update_next_name_preview()
            hdr_note = (
                f" | HDR: {', '.join(result.preserved_hdr_features[:2])}"
                if result.preserved_hdr_features
                else ""
            )
            self.var_status.set(
                f"Saved {result.output_path.name} ({_format_size(result.output_file_size)}, "
                f"{result.mode_used.value}){hdr_note}"
            )
        elif job.status == "failed":
            self.var_status.set(f"Save failed ({job.input_path.name}): {job.error}")
            messagebox.showerror(
                "Crop Failed",
                f"Could not save cropped DNG ({job.input_path.name}):\n{job.error}",
            )

    def _on_close_window(self) -> None:
        pending = self.save_queue.pending_count()
        if pending > 0:
            confirm = messagebox.askyesno(
                "保存队列仍在进行",
                f"当前仍有 {pending} 个 DNG 裁剪保存任务正在后台队列中处理。\n"
                "如果现在关闭窗口，未完成的保存可能会中断或丢失。\n\n"
                "确定要强制关闭吗？",
                default=messagebox.NO,
            )
            if not confirm:
                return
        with self._loader_cond:
            self._loader_stop = True
            self._loader_cond.notify_all()
        self.save_queue.shutdown(wait=False)
        self.root.destroy()

    def save_current_crop(self, advance_next: bool = False) -> None:
        if self.current_info is None:
            return
        rect = self.canvas.get_crop_rect()
        if rect is None:
            self.var_status.set("Draw a crop area first (or press A to select full image)")
            return

        nav_token = self._nav_generation
        mode = CropMode(self.var_mode.get())
        save_opts = self.current_save_options()
        info = self.current_info
        if mode == CropMode.PHYSICAL and not info.physical_crop_supported:
            use_meta = messagebox.askyesno(
                "Physical Mode Unavailable for Codec",
                f"{info.physical_crop_reason}\n\n"
                "Switch to DNG Metadata Lossless Crop for this save?",
            )
            if not use_meta:
                return
            mode = CropMode.METADATA

        src_path = info.path
        out_dir = self.output_dir
        self.remembered_crops[src_path.resolve()] = rect

        # Enqueue immediately into background FIFO worker — zero blocking!
        job = self.save_queue.enqueue(
            input_path=src_path,
            crop_rect=rect,
            output_dir=out_dir,
            mode=mode,
            save_options=save_opts,
        )
        self._update_queue_indicator()
        self.var_status.set(
            f"Queued #{job.job_id}: {src_path.name} ({mode.value}) — "
            f"{self.save_queue.pending_count()} pending"
        )

        # Advance immediately without waiting, ONLY if user hasn't manually switched image
        if (
            advance_next
            and self._nav_generation == nav_token
            and self.current_index + 1 < len(self.files)
        ):
            self.step_file(1)

    def show_shortcuts_dialog(self) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("Keyboard Shortcuts")
        dialog.configure(bg="#1c1f26")
        dialog.resizable(False, False)
        dialog.transient(self.root)

        lbl = tk.Label(
            dialog,
            text=_SHORTCUT_HELP.strip(),
            bg="#1c1f26",
            fg="#e6edf3",
            font=("Consolas", 10),
            justify="left",
            padx=20,
            pady=16,
        )
        lbl.pack()
        ttk.Button(dialog, text="Close (Esc)", command=dialog.destroy).pack(pady=(0, 12))
        dialog.bind("<Escape>", lambda _e: dialog.destroy())


def launch_gui(
    work_dir: Path | None = None,
    output_dir: Path | None = None,
    default_mode: CropMode | None = None,
    app_config: AppConfig | None = None,
) -> None:
    """Start the tkinter Easy DNG Crop desktop application."""
    _enable_windows_dpi_awareness()
    root = tk.Tk()
    DngCropApp(
        root=root,
        work_dir=work_dir,
        output_dir=output_dir,
        default_mode=default_mode,
        app_config=app_config,
    )
    root.mainloop()
