from __future__ import annotations

import math

from .models import CropRect

# Orientation values that swap width and height
_TRANSPOSED_ORIENTATIONS = {5, 6, 7, 8}


def oriented_size(width: int, height: int, orientation: int) -> tuple[int, int]:
    """Return (display_width, display_height) after applying EXIF Orientation (1-8)."""
    if orientation in _TRANSPOSED_ORIENTATIONS:
        return (height, width)
    return (width, height)


def display_rect_to_unoriented_rect(
    rect: CropRect,
    unoriented_width: int,
    unoriented_height: int,
    orientation: int,
) -> tuple[int, int, int, int]:
    """Map display-space CropRect back to unoriented sensor-view (x0, y0, x1, y1)."""
    disp_w, disp_h = oriented_size(unoriented_width, unoriented_height, orientation)
    clamped = rect.normalized(disp_w, disp_h)
    dx0, dy0, dx1, dy1 = clamped.x, clamped.y, clamped.x2, clamped.y2
    w = unoriented_width
    h = unoriented_height

    if orientation == 1 or orientation not in range(1, 9):
        sx0, sy0, sx1, sy1 = dx0, dy0, dx1, dy1
    elif orientation == 2:
        sx0, sy0, sx1, sy1 = w - dx1, dy0, w - dx0, dy1
    elif orientation == 3:
        sx0, sy0, sx1, sy1 = w - dx1, h - dy1, w - dx0, h - dy0
    elif orientation == 4:
        sx0, sy0, sx1, sy1 = dx0, h - dy1, dx1, h - dy0
    elif orientation == 5:
        sx0, sy0, sx1, sy1 = dy0, dx0, dy1, dx1
    elif orientation == 6:
        # 90 deg CW: sensor (sx, sy) -> display (h - 1 - sy, sx)
        sx0, sy0, sx1, sy1 = dy0, h - dx1, dy1, h - dx0
    elif orientation == 7:
        sx0, sy0, sx1, sy1 = w - dy1, h - dx1, w - dy0, h - dx0
    elif orientation == 8:
        # 90 deg CCW: sensor (sx, sy) -> display (sy, w - 1 - sx)
        sx0, sy0, sx1, sy1 = w - dy1, dx0, w - dy0, dx1
    else:
        sx0, sy0, sx1, sy1 = dx0, dy0, dx1, dy1

    sx0 = max(0, min(sx0, w - 1))
    sy0 = max(0, min(sy0, h - 1))
    sx1 = max(sx0 + 1, min(sx1, w))
    sy1 = max(sy0 + 1, min(sy1, h))
    return (sx0, sy0, sx1, sy1)


def unoriented_rect_to_display_rect(
    rect_xyxy: tuple[int, int, int, int],
    unoriented_width: int,
    unoriented_height: int,
    orientation: int,
) -> CropRect:
    """Map unoriented (x0, y0, x1, y1) forward to display-space CropRect."""
    sx0, sy0, sx1, sy1 = rect_xyxy
    w = unoriented_width
    h = unoriented_height

    if orientation == 1 or orientation not in range(1, 9):
        dx0, dy0, dx1, dy1 = sx0, sy0, sx1, sy1
    elif orientation == 2:
        dx0, dy0, dx1, dy1 = w - sx1, sy0, w - sx0, sy1
    elif orientation == 3:
        dx0, dy0, dx1, dy1 = w - sx1, h - sy1, w - sx0, h - sy0
    elif orientation == 4:
        dx0, dy0, dx1, dy1 = sx0, h - sy1, sx1, h - sy0
    elif orientation == 5:
        dx0, dy0, dx1, dy1 = sy0, sx0, sy1, sx1
    elif orientation == 6:
        dx0, dy0, dx1, dy1 = h - sy1, sx0, h - sy0, sx1
    elif orientation == 7:
        dx0, dy0, dx1, dy1 = h - sy1, w - sx1, h - sy0, w - sx0
    elif orientation == 8:
        dx0, dy0, dx1, dy1 = sy0, w - sx1, sy1, w - sx0
    else:
        dx0, dy0, dx1, dy1 = sx0, sy0, sx1, sy1

    return CropRect(
        x=dx0,
        y=dy0,
        width=dx1 - dx0,
        height=dy1 - dy0,
    )


def compute_sensor_crop_rect(
    display_rect: CropRect,
    active_area: tuple[int, int, int, int],
    default_crop_origin: tuple[float, float],
    default_crop_size: tuple[float, float],
    orientation: int,
) -> tuple[int, int, int, int]:
    """Convert display-space CropRect into full-raw-image sensor coords (x0, y0, x1, y1).

    active_area is DNG spec (top, left, bottom, right).
    default_crop_origin is (origin_h, origin_v) relative to active_area.
    default_crop_size is (crop_w, crop_h).
    """
    aa_top, aa_left, aa_bottom, aa_right = active_area
    unoriented_w = max(1, int(round(default_crop_size[0])))
    unoriented_h = max(1, int(round(default_crop_size[1])))

    sx0, sy0, sx1, sy1 = display_rect_to_unoriented_rect(
        rect=display_rect,
        unoriented_width=unoriented_w,
        unoriented_height=unoriented_h,
        orientation=orientation,
    )

    origin_x = aa_left + int(round(default_crop_origin[0]))
    origin_y = aa_top + int(round(default_crop_origin[1]))

    raw_x0 = max(aa_left, min(origin_x + sx0, aa_right - 1))
    raw_y0 = max(aa_top, min(origin_y + sy0, aa_bottom - 1))
    raw_x1 = max(raw_x0 + 1, min(origin_x + sx1, aa_right))
    raw_y1 = max(raw_y0 + 1, min(origin_y + sy1, aa_bottom))
    return (raw_x0, raw_y0, raw_x1, raw_y1)


def align_raw_crop_for_cfa(
    raw_rect: tuple[int, int, int, int],
    active_area: tuple[int, int, int, int],
    raw_width: int,
    raw_height: int,
    cfa_repeat_dim: tuple[int, int] | None,
) -> tuple[tuple[int, int, int, int], tuple[int, int], tuple[int, int]]:
    """Align a physical raw slice to CFA repeat pattern boundaries without shifting phase.

    Returns:
        slice_rect: (slice_x0, slice_y0, slice_x1, slice_y1) aligned to CFA pattern.
        new_crop_origin: (origin_h, origin_v) relative to the sliced ActiveArea.
        new_crop_size: (exact_w, exact_h) preserving exact 1-pixel user crop.
    """
    rx0, ry0, rx1, ry1 = raw_rect
    exact_w = max(1, rx1 - rx0)
    exact_h = max(1, ry1 - ry0)

    if cfa_repeat_dim is None or cfa_repeat_dim == (1, 1):
        return (
            (rx0, ry0, rx1, ry1),
            (0, 0),
            (exact_w, exact_h),
        )

    pat_rows, pat_cols = cfa_repeat_dim
    pat_rows = max(1, int(pat_rows))
    pat_cols = max(1, int(pat_cols))

    # Align relative to (0, 0) of the full sensor array so CFAPattern phase is unchanged.
    # (In DNG spec, CFAPattern phase is anchored at top-left of ActiveArea; aligning
    # relative to active_area top/left preserves phase when ActiveArea resets to (0,0,h,w).)
    aa_top, aa_left, aa_bottom, aa_right = active_area

    rel_x0 = rx0 - aa_left
    rel_y0 = ry0 - aa_top
    rel_x1 = rx1 - aa_left
    rel_y1 = ry1 - aa_top

    aligned_rel_x0 = (rel_x0 // pat_cols) * pat_cols
    aligned_rel_y0 = (rel_y0 // pat_rows) * pat_rows
    aligned_rel_x1 = int(math.ceil(rel_x1 / pat_cols)) * pat_cols
    aligned_rel_y1 = int(math.ceil(rel_y1 / pat_rows)) * pat_rows

    slice_x0 = max(aa_left, aa_left + aligned_rel_x0)
    slice_y0 = max(aa_top, aa_top + aligned_rel_y0)
    slice_x1 = min(min(aa_right, raw_width), aa_left + aligned_rel_x1)
    slice_y1 = min(min(aa_bottom, raw_height), aa_top + aligned_rel_y1)

    # Ensure slice size is at least one CFA block if bounds allow
    if slice_x1 <= slice_x0:
        slice_x1 = min(raw_width, slice_x0 + pat_cols)
    if slice_y1 <= slice_y0:
        slice_y1 = min(raw_height, slice_y0 + pat_rows)

    new_origin_x = rx0 - slice_x0
    new_origin_y = ry0 - slice_y0
    max_crop_w = (slice_x1 - slice_x0) - new_origin_x
    max_crop_h = (slice_y1 - slice_y0) - new_origin_y
    final_w = max(1, min(exact_w, max_crop_w))
    final_h = max(1, min(exact_h, max_crop_h))

    return (
        (slice_x0, slice_y0, slice_x1, slice_y1),
        (new_origin_x, new_origin_y),
        (final_w, final_h),
    )


def scale_rect_proportionally(
    source_rect: tuple[int, int, int, int],
    source_size: tuple[int, int],
    target_size: tuple[int, int],
) -> tuple[int, int, int, int]:
    """Scale an (x0, y0, x1, y1) rectangle proportionally onto a target (w, h) image."""
    src_w, src_h = source_size
    tgt_w, tgt_h = target_size
    if src_w <= 0 or src_h <= 0 or tgt_w <= 0 or tgt_h <= 0:
        return (0, 0, max(1, tgt_w), max(1, tgt_h))

    x0, y0, x1, y1 = source_rect
    tx0 = max(0, min(int(round(x0 * tgt_w / src_w)), tgt_w - 1))
    ty0 = max(0, min(int(round(y0 * tgt_h / src_h)), tgt_h - 1))
    tx1 = max(tx0 + 1, min(int(round(x1 * tgt_w / src_w)), tgt_w))
    ty1 = max(ty0 + 1, min(int(round(y1 * tgt_h / src_h)), tgt_h))
    return (tx0, ty0, tx1, ty1)
