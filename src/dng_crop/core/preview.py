from __future__ import annotations

import io
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import tifffile
from PIL import Image

from .hdr_meta import _extract_raw_preview_jpeg_bytes, _get_preview_jpeg_span
from .models import DngInfo
from .tiff_dng import (
    TAG_AS_SHOT_NEUTRAL,
    TAG_BLACK_LEVEL,
    TAG_CFA_PATTERN,
    TAG_IMAGE_LENGTH,
    TAG_IMAGE_WIDTH,
    TAG_WHITE_LEVEL,
    TiffDocument,
    TiffIfd,
    int_list,
    numeric_list,
    parse_dng,
)

try:
    import rawpy  # type: ignore[import-not-found]
except Exception:
    rawpy = None


def apply_orientation(image: Image.Image, orientation: int) -> Image.Image:
    """Apply EXIF Orientation (1-8) to a PIL Image."""
    if orientation == 2:
        return image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if orientation == 3:
        return image.transpose(Image.Transpose.ROTATE_180)
    if orientation == 4:
        return image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    if orientation == 5:
        return image.transpose(Image.Transpose.TRANSPOSE)
    if orientation == 6:
        return image.transpose(Image.Transpose.ROTATE_270)
    if orientation == 7:
        return image.transpose(Image.Transpose.TRANSVERSE)
    if orientation == 8:
        return image.transpose(Image.Transpose.ROTATE_90)
    return image


def _iter_tifffile_pages(pages_seq: object) -> list[tifffile.TiffPage]:
    found: list[tifffile.TiffPage] = []
    if not pages_seq:
        return found
    for page in pages_seq:  # type: ignore[attr-defined]
        found.append(page)
        sub_pages = getattr(page, "pages", None)
        if sub_pages:
            found.extend(_iter_tifffile_pages(sub_pages))
    return found


def _find_tifffile_page_by_offset(tif: tifffile.TiffFile, target_offset: int) -> tifffile.TiffPage | None:
    """Recursively locate the tifffile TiffPage matching a parsed IFD byte offset."""
    for page in _iter_tifffile_pages(tif.pages):
        if getattr(page, "offset", -1) == target_offset:
            return page
    return None


def _try_extract_embedded_jpeg_preview(
    doc: TiffDocument,
    info: DngInfo,
    max_dim: int = 2048,
) -> Image.Image | None:
    """Tier 1: Extract the best embedded JPEG preview with minimal disk I/O.

    Ranks candidate preview IFDs by TIFF metadata BEFORE reading or decoding
    any JPEG bytes, and uses libjpeg DCT draft downscaling when possible.
    """
    min_useful = min(512, max(64, int(max(info.display_width, info.display_height) * 0.45)))
    target_dim = max(min_useful, max_dim) if max_dim > 0 else 10**9

    # Gather candidate metadata without reading JPEG payloads yet
    candidates: list[tuple[int, int, int, TiffIfd]] = []
    for prev_ifd in doc.find_preview_ifds():
        if prev_ifd.jpeg_interchange_bytes is not None:
            byte_len = len(prev_ifd.jpeg_interchange_bytes)
        else:
            span = _get_preview_jpeg_span(prev_ifd, doc)
            if span is None:
                continue
            byte_len = span[1]

        w_list = int_list(prev_ifd.get_tag(TAG_IMAGE_WIDTH), doc.endian)
        h_list = int_list(prev_ifd.get_tag(TAG_IMAGE_LENGTH), doc.endian)
        tag_w = w_list[0] if w_list else 0
        tag_h = h_list[0] if h_list else 0
        tag_max = max(tag_w, tag_h)
        if tag_max > 0 and tag_max < min_useful:
            continue
        candidates.append((tag_max, tag_w * tag_h, byte_len, prev_ifd))

    if not candidates:
        return None

    # Prefer the smallest preview that still satisfies target_dim (saves huge I/O for thumbs);
    # otherwise pick the largest available preview.
    def _rank(item: tuple[int, int, int, TiffIfd]) -> tuple[int, int, int]:
        tag_max, area, byte_len, _ = item
        if tag_max > 0:
            if tag_max >= target_dim:
                return (0, tag_max, byte_len)
            return (1, -area, -byte_len)
        return (2, -byte_len, 0)

    candidates.sort(key=_rank)

    unoriented_w = max(1, int(round(info.default_crop_size[0])))
    unoriented_h = max(1, int(round(info.default_crop_size[1])))
    disp_ratio = info.display_width / max(1, info.display_height)

    for _, _, _, prev_ifd in candidates:
        jpeg_bytes = _extract_raw_preview_jpeg_bytes(prev_ifd, doc)
        if jpeg_bytes is None:
            continue
        try:
            with Image.open(io.BytesIO(jpeg_bytes)) as img:
                orig_w, orig_h = img.size
                if max(orig_w, orig_h) < min_useful:
                    continue

                # Determine oriented dimensions BEFORE optional draft downscaling so
                # stale-preview guards remain 100% accurate.
                needs_orient = False
                eff_w, eff_h = orig_w, orig_h
                if info.orientation in (5, 6, 7, 8):
                    prev_landscape = orig_w >= orig_h
                    unoriented_landscape = unoriented_w >= unoriented_h
                    if prev_landscape == unoriented_landscape and unoriented_w != unoriented_h:
                        needs_orient = True
                        eff_w, eff_h = orig_h, orig_w
                elif info.orientation in (2, 3, 4):
                    needs_orient = True

                # Guard against stale embedded previews whose aspect ratio disagrees with
                # the effective crop OR whose pixel dimensions exceed the effective crop
                # (e.g. same-aspect XMP crs:Crop without updated embedded JPEG).
                prev_ratio = eff_w / max(1, eff_h)
                if abs(prev_ratio - disp_ratio) / max(prev_ratio, disp_ratio, 1e-6) > 0.03:
                    continue
                if eff_w > info.display_width + 4 or eff_h > info.display_height + 4:
                    continue

                # Fast libjpeg DCT downscale when decoding a much larger embedded JPEG
                if max_dim > 0 and max(orig_w, orig_h) >= max_dim * 2:
                    img.draft("RGB", (max_dim, max_dim))
                img.load()
                rgb = img.convert("RGB")
                if needs_orient:
                    rgb = apply_orientation(rgb, info.orientation)
                return rgb
        except Exception:
            continue

    return None


def _tone_map_linear_rgb_to_srgb8(rgb: np.ndarray, is_float_hdr: bool) -> np.ndarray:
    """Tone-map linear HDR/SDR RGB float32 array to 8-bit sRGB for preview display."""
    arr = np.nan_to_num(rgb.astype(np.float32, copy=False), nan=0.0, posinf=10.0, neginf=0.0)
    arr = np.maximum(arr, 0.0)

    if is_float_hdr:
        # Preserve HDR highlight detail using luminance-based Reinhard tone mapping
        lum = 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]
        positive = lum[lum > 1e-5]
        if positive.size > 0:
            p95 = float(np.percentile(positive, 95))
            median = float(np.median(positive))
            scale = 0.28 / max(median, 1e-4)
            if p95 * scale > 4.0:
                scale = 4.0 / max(p95, 1e-4)
            arr = arr * scale
        lum_scaled = 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]
        mapped_lum = lum_scaled / (1.0 + lum_scaled)
        ratio = np.divide(
            mapped_lum,
            np.maximum(lum_scaled, 1e-6),
        )
        arr = arr * ratio[..., None]
    else:
        # Gentle highlight compression for linear raw
        p995 = float(np.percentile(arr, 99.5)) if arr.size > 0 else 1.0
        if p995 > 1e-6:
            arr = arr / p995
        arr = arr / (1.0 + 0.25 * arr) * 1.25

    arr = np.clip(arr, 0.0, 1.0)
    # Standard sRGB OETF
    srgb = np.where(
        arr <= 0.0031308,
        12.92 * arr,
        1.055 * np.power(np.maximum(arr, 1e-7), 1.0 / 2.4) - 0.055,
    )
    return np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)


def _cfa_pattern_to_cv2_code(cfa_bytes: bytes | None) -> int:
    """Map 2x2 DNG CFAPattern (0=R, 1=G, 2=B) to OpenCV demosaicing constant."""
    if not cfa_bytes or len(cfa_bytes) < 4:
        return cv2.COLOR_BAYER_BG2RGB
    pattern = tuple(cfa_bytes[:4])
    # Note: OpenCV naming uses the 2x2 block starting at row 1, col 1 (flipped convention)
    mapping = {
        (0, 1, 1, 2): cv2.COLOR_BAYER_BG2RGB,  # RGGB
        (2, 1, 1, 0): cv2.COLOR_BAYER_RG2RGB,  # BGGR
        (1, 0, 2, 1): cv2.COLOR_BAYER_GB2RGB,  # GRBG
        (1, 2, 0, 1): cv2.COLOR_BAYER_GR2RGB,  # GBRG
    }
    return mapping.get(pattern, cv2.COLOR_BAYER_BG2RGB)


def _render_via_rawpy(path: Path, info: DngInfo, max_dim: int) -> Image.Image | None:
    """Tier 2: Decode camera RAW using rawpy and apply effective crop + orientation."""
    if rawpy is None or info.hdr_info.is_float_hdr:
        return None
    try:
        use_half = max(info.display_width, info.display_height) > max_dim * 1.5
        with rawpy.imread(str(path)) as raw:
            # Capture full-resolution sensor dimensions BEFORE postprocess()
            # (LibRaw mutates raw.sizes.width/height in-place when half_size=True).
            raw_left = int(getattr(raw.sizes, "left_margin", 0))
            raw_top = int(getattr(raw.sizes, "top_margin", 0))
            raw_visible_w = max(1, int(getattr(raw.sizes, "width", info.raw_width)))
            raw_visible_h = max(1, int(getattr(raw.sizes, "height", info.raw_height)))
            rgb = raw.postprocess(
                use_camera_wb=True,
                half_size=use_half,
                output_bps=8,
                no_auto_bright=False,
                user_flip=0,
            )

        out_h, out_w = rgb.shape[:2]
        aa_top, aa_left, _, _ = info.active_area
        eff_x0 = aa_left + info.default_crop_origin[0]
        eff_y0 = aa_top + info.default_crop_origin[1]
        eff_w = max(1.0, info.default_crop_size[0])
        eff_h = max(1.0, info.default_crop_size[1])

        # Map effective sensor crop rectangle into rawpy's unoriented postprocess output
        scale_x = out_w / float(raw_visible_w)
        scale_y = out_h / float(raw_visible_h)
        px0 = max(0, min(out_w - 1, int(round((eff_x0 - raw_left) * scale_x))))
        py0 = max(0, min(out_h - 1, int(round((eff_y0 - raw_top) * scale_y))))
        px1 = max(px0 + 1, min(out_w, int(round((eff_x0 + eff_w - raw_left) * scale_x))))
        py1 = max(py0 + 1, min(out_h, int(round((eff_y0 + eff_h - raw_top) * scale_y))))

        if px0 > 0 or py0 > 0 or px1 < out_w or py1 < out_h:
            rgb = np.ascontiguousarray(rgb[py0:py1, px0:px1])

        img = Image.fromarray(rgb, mode="RGB")
        return apply_orientation(img, info.orientation)
    except Exception:
        return None


def _render_via_tifffile(
    path: Path,
    doc: TiffDocument,
    raw_ifd: TiffIfd,
    info: DngInfo,
) -> Image.Image:
    """Tier 3: Direct raw/HDR array preview via tifffile + numpy + OpenCV."""
    with tifffile.TiffFile(path) as tif:
        page = _find_tifffile_page_by_offset(tif, raw_ifd.offset)
        if page is None:
            page = tif.pages[0]
        arr = page.asarray()

    # Handle planar (C, H, W) if needed
    if arr.ndim == 3 and arr.shape[0] in (3, 4) and arr.shape[2] not in (3, 4):
        arr = np.moveaxis(arr, 0, -1)

    # Slice to ActiveArea + DefaultCropOrigin/Size
    aa_top, aa_left, aa_bottom, aa_right = info.active_area
    cx0 = max(aa_left, aa_left + int(round(info.default_crop_origin[0])))
    cy0 = max(aa_top, aa_top + int(round(info.default_crop_origin[1])))
    cx1 = min(aa_right, cx0 + max(1, int(round(info.default_crop_size[0]))))
    cy1 = min(aa_bottom, cy0 + max(1, int(round(info.default_crop_size[1]))))

    # Align Bayer slice to even offset for clean demosaic
    if info.photometric_code == 32803:
        cx0 = aa_left + ((cx0 - aa_left) // 2) * 2
        cy0 = aa_top + ((cy0 - aa_top) // 2) * 2

    cropped = arr[cy0:cy1, cx0:cx1]

    black_vals = numeric_list(raw_ifd.get_tag(TAG_BLACK_LEVEL), doc.endian)
    white_vals = numeric_list(raw_ifd.get_tag(TAG_WHITE_LEVEL), doc.endian)
    black_level = float(np.mean(black_vals)) if black_vals else 0.0

    is_float = np.issubdtype(cropped.dtype, np.floating)
    if cropped.ndim == 2 and info.photometric_code == 32803:
        # Bayer CFA demosaic
        if cropped.dtype != np.uint16:
            if is_float:
                max_v = float(np.max(cropped)) if cropped.size > 0 else 1.0
                scale = 65535.0 / max(max_v, 1e-6)
                cfa_u16 = np.clip(cropped * scale, 0, 65535).astype(np.uint16)
            else:
                cfa_u16 = cropped.astype(np.uint16)
        else:
            cfa_u16 = cropped

        cfa_tag = raw_ifd.get_tag(TAG_CFA_PATTERN)
        cv_code = _cfa_pattern_to_cv2_code(cfa_tag.raw_bytes if cfa_tag else None)
        rgb_u16 = cv2.cvtColor(cfa_u16, cv_code)
        rgb_f = rgb_u16.astype(np.float32) - black_level
        white_level = (
            float(white_vals[0])
            if white_vals and white_vals[0] > black_level
            else float(np.percentile(rgb_u16, 99.5) or 65535.0)
        )
        rgb_f = np.maximum(rgb_f, 0.0) / max(white_level - black_level, 1.0)

        neutral = numeric_list(doc.ifd0.get_tag(TAG_AS_SHOT_NEUTRAL), doc.endian)
        if not neutral:
            neutral = numeric_list(raw_ifd.get_tag(TAG_AS_SHOT_NEUTRAL), doc.endian)
        if len(neutral) >= 3 and all(v > 1e-6 for v in neutral[:3]):
            gains = np.array([1.0 / neutral[0], 1.0 / neutral[1], 1.0 / neutral[2]], dtype=np.float32)
            gains = gains / np.min(gains)
            rgb_f = rgb_f * gains[None, None, :]

        srgb8 = _tone_map_linear_rgb_to_srgb8(rgb_f, is_float_hdr=False)
    elif cropped.ndim == 2:
        # Grayscale linear/float
        gray_f = cropped.astype(np.float32)
        if not is_float:
            white_level = (
                float(white_vals[0])
                if white_vals and white_vals[0] > black_level
                else float(np.max(gray_f) or 65535.0)
            )
            gray_f = np.maximum(gray_f - black_level, 0.0) / max(white_level - black_level, 1.0)
        rgb_f = np.stack([gray_f, gray_f, gray_f], axis=-1)
        srgb8 = _tone_map_linear_rgb_to_srgb8(rgb_f, is_float_hdr=is_float)
    else:
        rgb_f = cropped[..., :3].astype(np.float32)
        if not is_float:
            white_level = (
                float(white_vals[0])
                if white_vals and white_vals[0] > black_level
                else float((1 << (info.bits_per_sample[0] if info.bits_per_sample else 16)) - 1)
            )
            rgb_f = np.maximum(rgb_f - black_level, 0.0) / max(white_level - black_level, 1.0)
        srgb8 = _tone_map_linear_rgb_to_srgb8(rgb_f, is_float_hdr=is_float)

    img = Image.fromarray(srgb8, mode="RGB")
    return apply_orientation(img, info.orientation)


def render_dng_preview(
    path: Path,
    max_dim: int = 2048,
    info: DngInfo | None = None,
) -> tuple[Image.Image, DngInfo]:
    """Render an upright, tone-mapped RGB PIL preview image for a DNG file.

    Parses the DNG headers only once via seek-based parse_dng(load_payloads=False).
    """
    from .cropper import inspect_dng_from_doc

    file_path = Path(path)
    doc = parse_dng(file_path, load_payloads=False)
    dng_info = info if info is not None else inspect_dng_from_doc(doc, file_path)
    raw_ifd = doc.find_raw_ifd()

    img: Image.Image | None = None
    # For float HDR DNGs, prefer HDR-aware tone mapping unless a high-res preview exists
    if not dng_info.hdr_info.is_float_hdr:
        img = _try_extract_embedded_jpeg_preview(doc, dng_info, max_dim=max_dim)

    if img is None and not dng_info.hdr_info.is_float_hdr:
        img = _render_via_rawpy(file_path, dng_info, max_dim)

    if img is None:
        img = _render_via_tifffile(file_path, doc, raw_ifd, dng_info)

    if max_dim > 0 and max(img.width, img.height) > max_dim:
        img = img.copy()
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)

    return (img, dng_info)


class _SingleflightSlot:
    """Coalesces concurrent identical cache misses so disk I/O is never duplicated."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None


class PreviewCache:
    """Thread-safe bounded LRU cache for DngInfo, rendered previews, and JPEG bytes.

    Includes singleflight deduplication and bounded I/O concurrency to prevent
    head thrashing on mechanical HDDs.
    """

    def __init__(
        self,
        max_items: int = 24,
        max_info_items: int = 256,
        max_concurrent_renders: int = 2,
    ) -> None:
        self._max_items = max(1, max_items)
        self._max_info_items = max(16, max_info_items)
        self._lock = threading.Lock()
        self._render_sem = threading.BoundedSemaphore(max(1, max_concurrent_renders))
        self._info_cache: OrderedDict[tuple[str, int, int], DngInfo] = OrderedDict()
        self._cache: OrderedDict[tuple[str, int, int, int], tuple[Image.Image, DngInfo]] = OrderedDict()
        self._jpeg_cache: OrderedDict[tuple[str, int, int, int, int], bytes] = OrderedDict()
        self._inflight: dict[tuple[Any, ...], _SingleflightSlot] = {}

    def _stat_path(self, path: Path) -> tuple[Path, int, int]:
        resolved = path if path.is_absolute() else path.resolve()
        st = resolved.stat()
        return (resolved, st.st_mtime_ns, st.st_size)

    def get_info(self, path: Path) -> DngInfo:
        """Return cached DngInfo, parsing headers at most once per file version."""
        from .cropper import inspect_dng

        resolved, mtime_ns, size = self._stat_path(Path(path))
        ikey = (str(resolved), mtime_ns, size)
        sf_key = ("info", ikey)

        with self._lock:
            cached = self._info_cache.get(ikey)
            if cached is not None:
                self._info_cache.move_to_end(ikey)
                return cached
            existing = self._inflight.get(sf_key)
            if existing is None:
                slot = _SingleflightSlot()
                self._inflight[sf_key] = slot
                owner = True
            else:
                slot = existing
                owner = False

        if not owner:
            slot.event.wait()
            if slot.error is not None:
                raise slot.error
            return slot.value

        try:
            info = inspect_dng(resolved)
            with self._lock:
                self._info_cache[ikey] = info
                self._info_cache.move_to_end(ikey)
                while len(self._info_cache) > self._max_info_items:
                    self._info_cache.popitem(last=False)
            slot.value = info
            return info
        except BaseException as exc:
            slot.error = exc
            raise
        finally:
            with self._lock:
                self._inflight.pop(sf_key, None)
            slot.event.set()

    def get_preview(self, path: Path, max_dim: int = 2048) -> tuple[Image.Image, DngInfo]:
        resolved, mtime_ns, size = self._stat_path(Path(path))
        path_str = str(resolved)
        ikey = (path_str, mtime_ns, size)
        key = (path_str, mtime_ns, size, max_dim)
        sf_key = ("preview", key)

        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached

            # Reuse a larger already-cached preview for the same file instead of re-decoding RAW
            for (c_path, c_mtime, c_size, c_dim), (c_img, c_info) in reversed(self._cache.items()):
                if (
                    c_path == path_str
                    and c_mtime == mtime_ns
                    and c_size == size
                    and c_dim >= max_dim
                ):
                    resized = c_img.copy()
                    if max(resized.width, resized.height) > max_dim:
                        resized.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                    self._cache[key] = (resized, c_info)
                    self._cache.move_to_end(key)
                    while len(self._cache) > self._max_items:
                        self._cache.popitem(last=False)
                    return (resized, c_info)

            cached_info = self._info_cache.get(ikey)
            existing = self._inflight.get(sf_key)
            if existing is None:
                slot = _SingleflightSlot()
                self._inflight[sf_key] = slot
                owner = True
            else:
                slot = existing
                owner = False

        if not owner:
            slot.event.wait()
            if slot.error is not None:
                raise slot.error
            return slot.value

        try:
            with self._render_sem:
                result = render_dng_preview(resolved, max_dim=max_dim, info=cached_info)
            with self._lock:
                self._cache[key] = result
                self._cache.move_to_end(key)
                while len(self._cache) > self._max_items:
                    self._cache.popitem(last=False)
                self._info_cache[ikey] = result[1]
                self._info_cache.move_to_end(ikey)
                while len(self._info_cache) > self._max_info_items:
                    self._info_cache.popitem(last=False)
            slot.value = result
            return result
        except BaseException as exc:
            slot.error = exc
            raise
        finally:
            with self._lock:
                self._inflight.pop(sf_key, None)
            slot.event.set()

    def get_preview_jpeg_bytes(
        self,
        path: Path,
        max_dim: int = 2048,
        quality: int = 90,
    ) -> bytes:
        """Return cached JPEG-encoded preview bytes for fast WebUI serving."""
        resolved, mtime_ns, size = self._stat_path(Path(path))
        jkey = (str(resolved), mtime_ns, size, max_dim, quality)
        sf_key = ("jpeg", jkey)

        with self._lock:
            cached_bytes = self._jpeg_cache.get(jkey)
            if cached_bytes is not None:
                self._jpeg_cache.move_to_end(jkey)
                return cached_bytes
            existing = self._inflight.get(sf_key)
            if existing is None:
                slot = _SingleflightSlot()
                self._inflight[sf_key] = slot
                owner = True
            else:
                slot = existing
                owner = False

        if not owner:
            slot.event.wait()
            if slot.error is not None:
                raise slot.error
            return slot.value

        try:
            img, _ = self.get_preview(resolved, max_dim=max_dim)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, progressive=True)
            jpeg_bytes = buf.getvalue()

            with self._lock:
                self._jpeg_cache[jkey] = jpeg_bytes
                self._jpeg_cache.move_to_end(jkey)
                while len(self._jpeg_cache) > self._max_items * 2:
                    self._jpeg_cache.popitem(last=False)
            slot.value = jpeg_bytes
            return jpeg_bytes
        except BaseException as exc:
            slot.error = exc
            raise
        finally:
            with self._lock:
                self._inflight.pop(sf_key, None)
            slot.event.set()

    def clear(self) -> None:
        with self._lock:
            self._info_cache.clear()
            self._cache.clear()
            self._jpeg_cache.clear()
