from __future__ import annotations

import tkinter as tk
from typing import Callable

from PIL import Image, ImageEnhance, ImageTk

from ..core.models import CropRect

HANDLE_RADIUS = 6
HANDLE_HIT_DIST = 10

_HANDLE_CURSORS: dict[str, str] = {
    "nw": "size_nw_se",
    "se": "size_nw_se",
    "ne": "size_ne_sw",
    "sw": "size_ne_sw",
    "n": "size_ns",
    "s": "size_ns",
    "e": "size_we",
    "w": "size_we",
    "move": "fleur",
    "pan": "hand2",
    "create": "crosshair",
}


class CropCanvas(tk.Canvas):
    """High-DPI interactive image canvas with drag-to-crop, 8 resize handles, zoom & pan."""

    def __init__(
        self,
        master: tk.Misc,
        on_crop_change: Callable[[CropRect | None, bool], None] | None = None,
        on_zoom_change: Callable[[float], None] | None = None,
        on_navigate_file: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(
            master,
            bg="#0f1115",
            highlightthickness=0,
            bd=0,
            cursor="crosshair",
        )
        self._on_crop_change = on_crop_change
        self._on_zoom_change = on_zoom_change
        self._on_navigate_file = on_navigate_file

        self._base_preview_img: Image.Image | None = None
        self._preview_img: Image.Image | None = None
        self._preview_dim_img: Image.Image | None = None
        self._exposure_ev: float = 0.0
        self._full_width: int = 0
        self._full_height: int = 0

        self._zoom: float = 1.0
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._auto_fit: bool = True

        # Auto-zoom to newly created crop & restore on undo/clear if user hasn't panned/zoomed
        self._pre_create_view: tuple[float, float, float, bool] | None = None
        self._pre_create_crop_snapshot: CropRect | None = None
        self._view_dirty_since_auto_zoom: bool = False

        self._crop_rect: CropRect | None = None
        self._aspect_ratio: float | None = None  # width / height, None = free

        # Interaction state
        self._drag_mode: str | None = None
        self._drag_start_canvas: tuple[float, float] = (0.0, 0.0)
        self._drag_start_img: tuple[float, float] = (0.0, 0.0)
        self._drag_orig_rect: CropRect | None = None
        self._drag_orig_pan: tuple[float, float] = (0.0, 0.0)
        self._space_held: bool = False

        # Cached PhotoImage to prevent GC
        self._tk_image: ImageTk.PhotoImage | None = None
        self._placeholder_text: str = "Open a folder with .dng files to start cropping"

        self.bind("<Configure>", self._on_configure)
        self.bind("<ButtonPress-1>", self._on_left_press)
        self.bind("<B1-Motion>", self._on_left_drag)
        self.bind("<ButtonRelease-1>", self._on_left_release)
        self.bind("<Motion>", self._on_motion)
        self.bind("<MouseWheel>", self._on_mousewheel)
        self.bind("<Shift-MouseWheel>", self._on_mousewheel)
        self.bind("<Alt-MouseWheel>", self._on_mousewheel)
        self.bind("<Control-Alt-MouseWheel>", self._on_mousewheel)
        self.bind("<ButtonPress-2>", self._on_pan_press)
        self.bind("<B2-Motion>", self._on_pan_drag)
        self.bind("<ButtonRelease-2>", self._on_pan_release)
        self.bind("<ButtonPress-3>", self._on_pan_press)
        self.bind("<B3-Motion>", self._on_pan_drag)
        self.bind("<ButtonRelease-3>", self._on_pan_release)

    def set_space_pan(self, active: bool) -> None:
        self._space_held = active
        if active and self._drag_mode is None:
            self.configure(cursor=_HANDLE_CURSORS["pan"])
        elif not active and self._drag_mode is None:
            self.configure(cursor="crosshair")

    def set_placeholder(self, text: str) -> None:
        self._placeholder_text = text
        if self._preview_img is None:
            self.redraw()

    @staticmethod
    def _build_exposure_lut(ev: float) -> list[int]:
        gain = 2.0 ** max(-5.0, min(5.0, ev))
        lut: list[int] = []
        for i in range(256):
            s = i / 255.0
            linear = s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4
            adj = max(0.0, min(1.0, linear * gain))
            out = (
                12.92 * adj
                if adj <= 0.0031308
                else 1.055 * (adj ** (1.0 / 2.4)) - 0.055
            )
            lut.append(max(0, min(255, int(round(out * 255.0)))))
        return lut

    def _rebuild_exposed_preview(self) -> None:
        if self._base_preview_img is None:
            self._preview_img = None
            self._preview_dim_img = None
            return
        if abs(self._exposure_ev) < 1e-4:
            self._preview_img = self._base_preview_img
        else:
            lut = self._build_exposure_lut(self._exposure_ev)
            if self._base_preview_img.mode == "RGB":
                self._preview_img = self._base_preview_img.point(lut * 3)
            else:
                self._preview_img = self._base_preview_img.convert("RGB").point(lut * 3)
        self._preview_dim_img = ImageEnhance.Brightness(self._preview_img).enhance(0.36)

    def set_exposure(self, ev: float) -> None:
        clamped = max(-5.0, min(5.0, round(float(ev), 2)))
        if abs(clamped - self._exposure_ev) < 1e-4:
            return
        self._exposure_ev = clamped
        self._rebuild_exposed_preview()
        self.redraw()

    def set_image(
        self,
        preview_image: Image.Image | None,
        full_width: int = 0,
        full_height: int = 0,
        clear_crop: bool = True,
        initial_crop: CropRect | None = None,
    ) -> None:
        self._base_preview_img = preview_image
        self._pre_create_view = None
        self._pre_create_crop_snapshot = None
        self._view_dirty_since_auto_zoom = False
        if preview_image is not None:
            self._full_width = max(1, full_width or preview_image.width)
            self._full_height = max(1, full_height or preview_image.height)
            self._rebuild_exposed_preview()
        else:
            self._preview_img = None
            self._preview_dim_img = None
            self._full_width = 0
            self._full_height = 0

        if initial_crop is not None and self._full_width > 0 and self._full_height > 0:
            self._crop_rect = initial_crop.normalized(self._full_width, self._full_height)
        elif clear_crop:
            self._crop_rect = None
        self._auto_fit = True
        self.fit_to_window(user_action=False)

    def set_aspect_ratio(self, ratio: float | None) -> None:
        self._aspect_ratio = ratio
        if self._crop_rect is not None and ratio is not None and self._full_width > 0:
            self._crop_rect = self._fit_rect_to_aspect(self._crop_rect, ratio)
            self._emit_crop(final=True)
            self.redraw()

    def get_crop_rect(self) -> CropRect | None:
        return self._crop_rect

    def set_crop_rect(
        self,
        rect: CropRect | None,
        emit: bool = True,
        final: bool = True,
    ) -> None:
        if rect is None or self._full_width <= 0 or self._full_height <= 0:
            self._crop_rect = None
        else:
            self._crop_rect = rect.normalized(self._full_width, self._full_height)
        if emit:
            self._emit_crop(final=final)
        self.redraw()

    def select_full(self) -> None:
        if self._full_width <= 0 or self._full_height <= 0:
            return
        self.set_crop_rect(
            CropRect(0, 0, self._full_width, self._full_height),
            emit=True,
            final=True,
        )

    def _mark_manual_view_change(self) -> None:
        self._view_dirty_since_auto_zoom = True
        self._pre_create_view = None

    def zoom_to_crop(self, rect: CropRect, margin_ratio: float = 0.12) -> None:
        """Zoom and center the viewport onto the given crop rectangle with comfortable margin."""
        if self._preview_img is None or self._full_width <= 0:
            return
        cw = max(1, self.winfo_width())
        ch = max(1, self.winfo_height())
        if cw <= 10 or ch <= 10:
            return
        margin_x = max(40.0, cw * margin_ratio)
        margin_y = max(40.0, ch * margin_ratio)
        avail_w = max(20.0, cw - 2.0 * margin_x)
        avail_h = max(20.0, ch - 2.0 * margin_y)
        target_zoom = max(
            0.02,
            min(16.0, min(avail_w / max(1, rect.width), avail_h / max(1, rect.height))),
        )
        self._zoom = target_zoom
        self._pan_x = (cw - rect.width * target_zoom) / 2.0 - rect.x * target_zoom
        self._pan_y = (ch - rect.height * target_zoom) / 2.0 - rect.y * target_zoom
        self._auto_fit = False
        self._emit_zoom()
        self.redraw()

    def restore_pre_create_view_if_clean(self) -> bool:
        """Restore viewport saved prior to crop creation if user hasn't panned or zoomed."""
        if self._pre_create_view is None or self._view_dirty_since_auto_zoom:
            return False
        zoom, pan_x, pan_y, was_auto_fit = self._pre_create_view
        self._pre_create_view = None
        self._pre_create_crop_snapshot = None
        self._view_dirty_since_auto_zoom = False
        if was_auto_fit:
            self.fit_to_window(user_action=False)
        else:
            self._zoom = zoom
            self._pan_x = pan_x
            self._pan_y = pan_y
            self._auto_fit = False
            self._emit_zoom()
            self.redraw()
        return True

    def clear_crop(self) -> None:
        if self._crop_rect is not None:
            self.set_crop_rect(None, emit=True, final=True)
            self.restore_pre_create_view_if_clean()

    def nudge_crop(self, dx: int, dy: int, resize: bool = False) -> None:
        if self._crop_rect is None or self._full_width <= 0:
            return
        r = self._crop_rect
        if resize:
            new_w = max(2, min(self._full_width - r.x, r.width + dx))
            new_h = max(2, min(self._full_height - r.y, r.height + dy))
            new_rect = CropRect(r.x, r.y, new_w, new_h)
        else:
            new_x = max(0, min(self._full_width - r.width, r.x + dx))
            new_y = max(0, min(self._full_height - r.height, r.y + dy))
            new_rect = CropRect(new_x, new_y, r.width, r.height)
        self.set_crop_rect(new_rect, emit=True, final=True)

    def fit_to_window(self, user_action: bool = True) -> None:
        if user_action:
            self._mark_manual_view_change()
        if self._preview_img is None or self._full_width <= 0:
            self.redraw()
            return
        cw = max(1, self.winfo_width())
        ch = max(1, self.winfo_height())
        if cw <= 10 or ch <= 10:
            self._auto_fit = True
            return
        pad = 24
        scale_x = max(0.02, (cw - pad * 2) / self._full_width)
        scale_y = max(0.02, (ch - pad * 2) / self._full_height)
        self._zoom = min(scale_x, scale_y)
        self._pan_x = (cw - self._full_width * self._zoom) / 2.0
        self._pan_y = (ch - self._full_height * self._zoom) / 2.0
        self._auto_fit = True
        self._emit_zoom()
        self.redraw()

    def zoom_to_100(self) -> None:
        if self._preview_img is None:
            return
        self._mark_manual_view_change()
        cw = max(1, self.winfo_width())
        ch = max(1, self.winfo_height())
        self._zoom = 1.0
        self._pan_x = (cw - self._full_width) / 2.0
        self._pan_y = (ch - self._full_height) / 2.0
        self._auto_fit = False
        self._emit_zoom()
        self.redraw()

    def pan_by(self, dx: float, dy: float) -> None:
        if self._preview_img is None:
            return
        self._mark_manual_view_change()
        self._pan_x += dx
        self._pan_y += dy
        self._auto_fit = False
        self.redraw()

    def zoom_by(
        self,
        factor: float,
        anchor_x: float | None = None,
        anchor_y: float | None = None,
    ) -> None:
        if self._preview_img is None:
            return
        cw = max(1, self.winfo_width())
        ch = max(1, self.winfo_height())
        cx = cw / 2.0 if anchor_x is None else anchor_x
        cy = ch / 2.0 if anchor_y is None else anchor_y

        old_zoom = self._zoom
        new_zoom = max(0.02, min(16.0, old_zoom * factor))
        if abs(new_zoom - old_zoom) < 1e-6:
            return

        self._mark_manual_view_change()
        img_x = (cx - self._pan_x) / old_zoom
        img_y = (cy - self._pan_y) / old_zoom
        self._zoom = new_zoom
        self._pan_x = cx - img_x * new_zoom
        self._pan_y = cy - img_y * new_zoom
        self._auto_fit = False
        self._emit_zoom()
        self.redraw()

    def _emit_crop(self, final: bool) -> None:
        if self._on_crop_change is not None:
            self._on_crop_change(self._crop_rect, final)

    def _emit_zoom(self) -> None:
        if self._on_zoom_change is not None:
            self._on_zoom_change(self._zoom)

    def _img_to_canvas(self, ix: float, iy: float) -> tuple[float, float]:
        return (self._pan_x + ix * self._zoom, self._pan_y + iy * self._zoom)

    def _canvas_to_img(self, cx: float, cy: float) -> tuple[float, float]:
        if self._zoom <= 0:
            return (0.0, 0.0)
        return ((cx - self._pan_x) / self._zoom, (cy - self._pan_y) / self._zoom)

    def _handle_positions_canvas(self) -> dict[str, tuple[float, float]]:
        if self._crop_rect is None:
            return {}
        x1, y1 = self._img_to_canvas(self._crop_rect.x, self._crop_rect.y)
        x2, y2 = self._img_to_canvas(self._crop_rect.x2, self._crop_rect.y2)
        mx = (x1 + x2) / 2.0
        my = (y1 + y2) / 2.0
        return {
            "nw": (x1, y1),
            "n": (mx, y1),
            "ne": (x2, y1),
            "e": (x2, my),
            "se": (x2, y2),
            "s": (mx, y2),
            "sw": (x1, y2),
            "w": (x1, my),
        }

    def _hit_test(self, cx: float, cy: float) -> str:
        if self._space_held:
            return "pan"
        if self._crop_rect is None:
            return "create"

        handles = self._handle_positions_canvas()
        # Check corners first so small boxes prioritize corners over edges
        for name in ("nw", "ne", "se", "sw", "n", "s", "e", "w"):
            hx, hy = handles[name]
            if abs(cx - hx) <= HANDLE_HIT_DIST and abs(cy - hy) <= HANDLE_HIT_DIST:
                return name

        x1, y1 = self._img_to_canvas(self._crop_rect.x, self._crop_rect.y)
        x2, y2 = self._img_to_canvas(self._crop_rect.x2, self._crop_rect.y2)
        # Near border line also acts as edge resize handle
        if y1 - HANDLE_HIT_DIST <= cy <= y2 + HANDLE_HIT_DIST:
            if abs(cx - x1) <= HANDLE_HIT_DIST:
                return "w"
            if abs(cx - x2) <= HANDLE_HIT_DIST:
                return "e"
        if x1 - HANDLE_HIT_DIST <= cx <= x2 + HANDLE_HIT_DIST:
            if abs(cy - y1) <= HANDLE_HIT_DIST:
                return "n"
            if abs(cy - y2) <= HANDLE_HIT_DIST:
                return "s"

        if x1 < cx < x2 and y1 < cy < y2:
            return "move"
        return "create"

    def _fit_rect_to_aspect(self, rect: CropRect, ratio: float) -> CropRect:
        cx = rect.x + rect.width / 2.0
        cy = rect.y + rect.height / 2.0
        w = float(rect.width)
        h = float(rect.height)
        if w / max(h, 1.0) > ratio:
            w = h * ratio
        else:
            h = w / ratio
        w = max(2.0, min(w, float(self._full_width)))
        h = max(2.0, min(h, float(self._full_height)))
        x0 = max(0.0, min(cx - w / 2.0, self._full_width - w))
        y0 = max(0.0, min(cy - h / 2.0, self._full_height - h))
        return CropRect(
            x=int(round(x0)),
            y=int(round(y0)),
            width=max(2, int(round(w))),
            height=max(2, int(round(h))),
        ).normalized(self._full_width, self._full_height)

    def _on_configure(self, _event: tk.Event) -> None:
        if self._auto_fit and self._preview_img is not None:
            self.fit_to_window(user_action=False)
        else:
            self.redraw()

    def _on_motion(self, event: tk.Event) -> None:
        if self._preview_img is None or self._drag_mode is not None:
            return
        mode = self._hit_test(event.x, event.y)
        self.configure(cursor=_HANDLE_CURSORS.get(mode, "crosshair"))

    def _on_left_press(self, event: tk.Event) -> None:
        self.focus_set()
        if self._preview_img is None:
            return
        mode = self._hit_test(event.x, event.y)
        self._drag_mode = mode
        self._drag_start_canvas = (float(event.x), float(event.y))
        self._drag_start_img = self._canvas_to_img(event.x, event.y)
        self._drag_orig_rect = self._crop_rect
        self._drag_orig_pan = (self._pan_x, self._pan_y)
        self.configure(cursor=_HANDLE_CURSORS.get(mode, "crosshair"))

    def _on_left_drag(self, event: tk.Event) -> None:
        if self._preview_img is None or self._drag_mode is None:
            return

        if self._drag_mode == "pan":
            self._mark_manual_view_change()
            dx = event.x - self._drag_start_canvas[0]
            dy = event.y - self._drag_start_canvas[1]
            self._pan_x = self._drag_orig_pan[0] + dx
            self._pan_y = self._drag_orig_pan[1] + dy
            self._auto_fit = False
            self.redraw()
            return

        cur_x, cur_y = self._canvas_to_img(event.x, event.y)
        cur_x = max(0.0, min(cur_x, float(self._full_width)))
        cur_y = max(0.0, min(cur_y, float(self._full_height)))
        shift_held = bool(event.state & 0x0001)
        active_ratio = self._aspect_ratio if self._aspect_ratio is not None else (1.0 if shift_held else None)

        if self._drag_mode == "create":
            sx = max(0.0, min(self._drag_start_img[0], float(self._full_width)))
            sy = max(0.0, min(self._drag_start_img[1], float(self._full_height)))
            dx = cur_x - sx
            dy = cur_y - sy
            if active_ratio is not None and (abs(dx) > 0 or abs(dy) > 0):
                sign_x = 1.0 if dx >= 0 else -1.0
                sign_y = 1.0 if dy >= 0 else -1.0
                if abs(dx) / active_ratio >= abs(dy):
                    dy = sign_y * (abs(dx) / active_ratio)
                else:
                    dx = sign_x * (abs(dy) * active_ratio)
                cur_x = max(0.0, min(sx + dx, float(self._full_width)))
                cur_y = max(0.0, min(sy + dy, float(self._full_height)))
                # Re-enforce ratio if clamped by image boundary
                w_clamped = abs(cur_x - sx)
                h_clamped = abs(cur_y - sy)
                if h_clamped > 0 and w_clamped / h_clamped > active_ratio:
                    w_clamped = h_clamped * active_ratio
                elif w_clamped > 0:
                    h_clamped = w_clamped / active_ratio
                cur_x = sx + (1.0 if cur_x >= sx else -1.0) * w_clamped
                cur_y = sy + (1.0 if cur_y >= sy else -1.0) * h_clamped

            x0 = int(round(min(sx, cur_x)))
            y0 = int(round(min(sy, cur_y)))
            x1 = int(round(max(sx, cur_x)))
            y1 = int(round(max(sy, cur_y)))
            if x1 - x0 >= 2 and y1 - y0 >= 2:
                self._crop_rect = CropRect(x0, y0, x1 - x0, y1 - y0).normalized(
                    self._full_width,
                    self._full_height,
                )
                self._emit_crop(final=False)
                self.redraw()
            return

        if self._drag_orig_rect is None:
            return
        orig = self._drag_orig_rect

        if self._drag_mode == "move":
            dx = cur_x - self._drag_start_img[0]
            dy = cur_y - self._drag_start_img[1]
            nx = int(round(max(0.0, min(orig.x + dx, self._full_width - orig.width))))
            ny = int(round(max(0.0, min(orig.y + dy, self._full_height - orig.height))))
            self._crop_rect = CropRect(nx, ny, orig.width, orig.height)
            self._emit_crop(final=False)
            self.redraw()
            return

        # Resize via one of 8 handles
        x0, y0, x1, y1 = float(orig.x), float(orig.y), float(orig.x2), float(orig.y2)
        mode = self._drag_mode
        if "w" in mode:
            x0 = min(cur_x, x1 - 2.0)
        if "e" in mode:
            x1 = max(cur_x, x0 + 2.0)
        if "n" in mode:
            y0 = min(cur_y, y1 - 2.0)
        if "s" in mode:
            y1 = max(cur_y, y0 + 2.0)

        if active_ratio is not None:
            w = max(2.0, x1 - x0)
            h = max(2.0, y1 - y0)
            if mode in ("n", "s"):
                w = h * active_ratio
                cx = (x0 + x1) / 2.0
                x0, x1 = cx - w / 2.0, cx + w / 2.0
            elif mode in ("e", "w"):
                h = w / active_ratio
                cy = (y0 + y1) / 2.0
                y0, y1 = cy - h / 2.0, cy + h / 2.0
            else:
                if w / h > active_ratio:
                    h = w / active_ratio
                else:
                    w = h * active_ratio
                if "w" in mode:
                    x0 = x1 - w
                else:
                    x1 = x0 + w
                if "n" in mode:
                    y0 = y1 - h
                else:
                    y1 = y0 + h

            # Clamp within image while preserving ratio
            x0 = max(0.0, x0)
            y0 = max(0.0, y0)
            x1 = min(float(self._full_width), x1)
            y1 = min(float(self._full_height), y1)

        self._crop_rect = CropRect(
            x=int(round(x0)),
            y=int(round(y0)),
            width=max(2, int(round(x1 - x0))),
            height=max(2, int(round(y1 - y0))),
        ).normalized(self._full_width, self._full_height)
        self._emit_crop(final=False)
        self.redraw()

    def _on_left_release(self, _event: tk.Event) -> None:
        mode = self._drag_mode
        was_editing = mode not in (None, "pan")
        self._drag_mode = None
        if was_editing:
            self._emit_crop(final=True)
            if (
                mode == "create"
                and self._crop_rect is not None
                and self._crop_rect != self._drag_orig_rect
            ):
                self._pre_create_view = (
                    self._zoom,
                    self._pan_x,
                    self._pan_y,
                    self._auto_fit,
                )
                self._pre_create_crop_snapshot = self._drag_orig_rect
                self._view_dirty_since_auto_zoom = False
                self.zoom_to_crop(self._crop_rect)
        self.configure(cursor=_HANDLE_CURSORS["pan"] if self._space_held else "crosshair")

    def _on_pan_press(self, event: tk.Event) -> None:
        if self._preview_img is None:
            return
        self._drag_mode = "pan"
        self._drag_start_canvas = (float(event.x), float(event.y))
        self._drag_orig_pan = (self._pan_x, self._pan_y)
        self.configure(cursor=_HANDLE_CURSORS["pan"])

    def _on_pan_drag(self, event: tk.Event) -> None:
        if self._drag_mode != "pan":
            return
        self._mark_manual_view_change()
        self._pan_x = self._drag_orig_pan[0] + (event.x - self._drag_start_canvas[0])
        self._pan_y = self._drag_orig_pan[1] + (event.y - self._drag_start_canvas[1])
        self._auto_fit = False
        self.redraw()

    def _on_pan_release(self, _event: tk.Event) -> None:
        self._drag_mode = None
        self.configure(cursor="crosshair")

    def _on_mousewheel(self, event: tk.Event) -> str | None:
        state = int(getattr(event, "state", 0))
        shift_held = bool(state & 0x0001)
        ctrl_held = bool(state & 0x0004)
        alt_held = bool(state & (0x20000 | 0x0008))

        # Ctrl+Alt+Wheel: switch previous / next image
        if ctrl_held and alt_held:
            if self._on_navigate_file is not None and event.delta != 0:
                self._on_navigate_file(-1 if event.delta > 0 else 1)
            return "break"

        if self._preview_img is None:
            return None

        # Shift+Wheel: pan horizontally (left / right)
        if shift_held and not ctrl_held and not alt_held:
            step = 64.0 if event.delta > 0 else -64.0
            self.pan_by(step, 0.0)
            return "break"

        # Alt+Wheel: pan vertically (up / down)
        if alt_held and not ctrl_held:
            step = 64.0 if event.delta > 0 else -64.0
            self.pan_by(0.0, step)
            return "break"

        factor = 1.15 if event.delta > 0 else (1.0 / 1.15)
        self.zoom_by(factor, anchor_x=float(event.x), anchor_y=float(event.y))
        return "break"

    def redraw(self) -> None:
        self.delete("all")
        cw = max(1, self.winfo_width())
        ch = max(1, self.winfo_height())

        if self._preview_img is None or self._full_width <= 0:
            self.create_text(
                cw // 2,
                ch // 2,
                text=self._placeholder_text,
                fill="#8b949e",
                font=("Segoe UI", 12),
                justify="center",
            )
            return

        # Compute visible portion of the full image inside canvas viewport
        vis_x0 = max(0.0, (0.0 - self._pan_x) / self._zoom)
        vis_y0 = max(0.0, (0.0 - self._pan_y) / self._zoom)
        vis_x1 = min(float(self._full_width), (cw - self._pan_x) / self._zoom)
        vis_y1 = min(float(self._full_height), (ch - self._pan_y) / self._zoom)
        if vis_x1 <= vis_x0 or vis_y1 <= vis_y0:
            return

        dest_x0 = int(round(self._pan_x + vis_x0 * self._zoom))
        dest_y0 = int(round(self._pan_y + vis_y0 * self._zoom))
        dest_w = max(1, int(round((vis_x1 - vis_x0) * self._zoom)))
        dest_h = max(1, int(round((vis_y1 - vis_y0) * self._zoom)))

        pw, ph = self._preview_img.size
        sx = pw / self._full_width
        sy = ph / self._full_height
        src_box = (
            max(0, int(vis_x0 * sx)),
            max(0, int(vis_y0 * sy)),
            min(pw, max(1, int(round(vis_x1 * sx)))),
            min(ph, max(1, int(round(vis_y1 * sy)))),
        )
        if src_box[2] <= src_box[0] or src_box[3] <= src_box[1]:
            return

        resample = (
            Image.Resampling.NEAREST
            if self._zoom >= 3.0
            else Image.Resampling.BILINEAR
        )

        if self._crop_rect is None or self._preview_dim_img is None:
            rendered = self._preview_img.crop(src_box).resize((dest_w, dest_h), resample)
        else:
            # Smooth true-alpha dimmed background with crisp bright crop region
            dim_crop = self._preview_dim_img.crop(src_box).resize((dest_w, dest_h), resample)
            bright_crop = self._preview_img.crop(src_box).resize((dest_w, dest_h), resample)

            cx1, cy1 = self._img_to_canvas(self._crop_rect.x, self._crop_rect.y)
            cx2, cy2 = self._img_to_canvas(self._crop_rect.x2, self._crop_rect.y2)
            px0 = max(0, min(dest_w, int(round(cx1 - dest_x0))))
            py0 = max(0, min(dest_h, int(round(cy1 - dest_y0))))
            px1 = max(px0, min(dest_w, int(round(cx2 - dest_x0))))
            py1 = max(py0, min(dest_h, int(round(cy2 - dest_y0))))
            if px1 > px0 and py1 > py0:
                dim_crop.paste(bright_crop.crop((px0, py0, px1, py1)), (px0, py0))
            rendered = dim_crop

        self._tk_image = ImageTk.PhotoImage(rendered)
        self.create_image(dest_x0, dest_y0, anchor="nw", image=self._tk_image)

        # Draw crisp subtle border around full image frame
        ix0, iy0 = self._img_to_canvas(0, 0)
        ix1, iy1 = self._img_to_canvas(self._full_width, self._full_height)
        self.create_rectangle(ix0, iy0, ix1, iy1, outline="#30363d", width=1)

        # Draw crop overlay (border, rule-of-thirds, 8 handles, dimension pill)
        if self._crop_rect is not None:
            x1, y1 = self._img_to_canvas(self._crop_rect.x, self._crop_rect.y)
            x2, y2 = self._img_to_canvas(self._crop_rect.x2, self._crop_rect.y2)

            # Rule-of-thirds guides
            bw = x2 - x1
            bh = y2 - y1
            if bw >= 36 and bh >= 36:
                for frac in (1.0 / 3.0, 2.0 / 3.0):
                    self.create_line(
                        x1 + bw * frac,
                        y1,
                        x1 + bw * frac,
                        y2,
                        fill="#e6edf3",
                        dash=(3, 4),
                        width=1,
                    )
                    self.create_line(
                        x1,
                        y1 + bh * frac,
                        x2,
                        y1 + bh * frac,
                        fill="#e6edf3",
                        dash=(3, 4),
                        width=1,
                    )

            # Outer shadow + bright cyan border
            self.create_rectangle(x1 - 1, y1 - 1, x2 + 1, y2 + 1, outline="#090b0f", width=3)
            self.create_rectangle(x1, y1, x2, y2, outline="#38bdf8", width=2)

            # 8 resize handles
            for name, (hx, hy) in self._handle_positions_canvas().items():
                r = HANDLE_RADIUS if len(name) == 2 else HANDLE_RADIUS - 1
                self.create_rectangle(
                    hx - r,
                    hy - r,
                    hx + r,
                    hy + r,
                    fill="#f8fafc",
                    outline="#0284c7",
                    width=2,
                )

            # Dimension badge
            badge_text = f" {self._crop_rect.width} × {self._crop_rect.height} px "
            badge_y = y1 - 16 if y1 >= 26 else y1 + 16
            badge_x = max(55, min(cw - 55, (x1 + x2) / 2.0))
            txt_id = self.create_text(
                badge_x,
                badge_y,
                text=badge_text,
                fill="#f8fafc",
                font=("Segoe UI", 9, "bold"),
            )
            bbox = self.bbox(txt_id)
            if bbox is not None:
                rect_id = self.create_rectangle(
                    bbox[0] - 4,
                    bbox[1] - 2,
                    bbox[2] + 4,
                    bbox[3] + 2,
                    fill="#0c4a6e",
                    outline="#38bdf8",
                    width=1,
                )
                self.tag_lower(rect_id, txt_id)
