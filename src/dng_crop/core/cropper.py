from __future__ import annotations

import datetime
import io
import os
import subprocess
import tempfile
import zlib
from pathlib import Path
from typing import Any

import numpy as np
import tifffile
from PIL import Image

from .config import detect_adobe_dng_converter
from .geometry import (
    align_raw_crop_for_cfa,
    compute_sensor_crop_rect,
    oriented_size,
    scale_rect_proportionally,
    unoriented_rect_to_display_rect,
)
from .hdr_meta import (
    _extract_raw_preview_jpeg_bytes,
    apply_xmp_hdr_settings,
    crop_jpeg_preserving_gainmap,
    detect_hdr_info,
    parse_xmp_crop,
    remap_opcode_list,
    remap_profile_gain_table_map,
    strip_xmp_crop_tags,
)
from .models import (
    CropMode,
    CropRect,
    CropResult,
    DngInfo,
    DngSaveOptions,
    HdrOutputMode,
    JpegPreviewSize,
)
from .naming import reserve_output_path
from .tiff_dng import (
    TAG_ACTIVE_AREA,
    TAG_BITS_PER_SAMPLE,
    TAG_BLACK_LEVEL,
    TAG_BLACK_LEVEL_DELTA_H,
    TAG_BLACK_LEVEL_DELTA_V,
    TAG_BLACK_LEVEL_REPEAT_DIM,
    TAG_CACHE_VERSION,
    TAG_CFA_PATTERN,
    TAG_CFA_REPEAT_PATTERN_DIM,
    TAG_COMPRESSION,
    TAG_DEFAULT_CROP_ORIGIN,
    TAG_DEFAULT_CROP_SIZE,
    TAG_DEFAULT_SCALE,
    TAG_DEFAULT_USER_CROP,
    TAG_DNG_VERSION,
    TAG_IMAGE_LENGTH,
    TAG_IMAGE_WIDTH,
    TAG_MASKED_AREAS,
    TAG_MODEL,
    TAG_NEW_RAW_IMAGE_DIGEST,
    TAG_NEW_SUBFILE_TYPE,
    TAG_OPCODE_LIST_1,
    TAG_OPCODE_LIST_2,
    TAG_OPCODE_LIST_3,
    TAG_ORIENTATION,
    TAG_PHOTOMETRIC,
    TAG_PLANAR_CONFIG,
    TAG_PREDICTOR,
    TAG_PREVIEW_APP_NAME,
    TAG_PREVIEW_APP_VERSION,
    TAG_PREVIEW_COLOR_SPACE,
    TAG_PREVIEW_DATE_TIME,
    TAG_PROFILE_GAIN_TABLE_MAP,
    TAG_RAW_IMAGE_DIGEST,
    TAG_ROWS_PER_STRIP,
    TAG_SAMPLE_FORMAT,
    TAG_SAMPLES_PER_PIXEL,
    TAG_STRIP_BYTE_COUNTS,
    TAG_STRIP_OFFSETS,
    TAG_TILE_BYTE_COUNTS,
    TAG_TILE_LENGTH,
    TAG_TILE_OFFSETS,
    TAG_TILE_WIDTH,
    TAG_WHITE_LEVEL,
    TAG_XMP,
    TYPE_ASCII,
    TYPE_BYTE,
    TYPE_LONG,
    TYPE_RATIONAL,
    TYPE_SHORT,
    TYPE_UNDEFINED,
    TiffDocument,
    TiffIfd,
    ascii_string,
    int_list,
    numeric_list,
    parse_dng,
    serialize_full_dng,
    serialize_metadata_patched_dng,
)

try:
    import imagecodecs  # type: ignore[import-not-found]
except Exception:
    imagecodecs = None

try:
    import rawpy  # type: ignore[import-not-found]
except Exception:
    rawpy = None

_COMPRESSION_NAMES: dict[int, str] = {
    1: "Uncompressed",
    6: "Old JPEG",
    7: "Lossless JPEG",
    8: "Deflate",
    32946: "Adobe Deflate",
    34892: "Lossy JPEG",
    52546: "JPEG-XL",
}

_PHOTOMETRIC_NAMES: dict[int, str] = {
    1: "BlackIsZero",
    2: "RGB",
    32803: "Bayer CFA",
    34892: "LinearRaw",
}

_SAMPLE_FORMAT_NAMES: dict[int, str] = {
    1: "uint",
    2: "int",
    3: "float",
}

# Tags belonging to the Raw Image SubIFD when promoting IFD0-RAW into SubIFD[0]
_RAW_SUBIFD_TAG_IDS: set[int] = {
    TAG_NEW_SUBFILE_TYPE,
    TAG_IMAGE_WIDTH,
    TAG_IMAGE_LENGTH,
    TAG_BITS_PER_SAMPLE,
    TAG_COMPRESSION,
    TAG_PHOTOMETRIC,
    TAG_STRIP_OFFSETS,
    TAG_SAMPLES_PER_PIXEL,
    TAG_ROWS_PER_STRIP,
    TAG_STRIP_BYTE_COUNTS,
    TAG_PLANAR_CONFIG,
    TAG_PREDICTOR,
    TAG_TILE_WIDTH,
    TAG_TILE_LENGTH,
    TAG_TILE_OFFSETS,
    TAG_TILE_BYTE_COUNTS,
    TAG_SAMPLE_FORMAT,
    TAG_CFA_REPEAT_PATTERN_DIM,
    TAG_CFA_PATTERN,
    50710,  # CFAPlaneColor
    50711,  # CFALayout
    50712,  # LinearizationTable
    TAG_BLACK_LEVEL_REPEAT_DIM,
    TAG_BLACK_LEVEL,
    TAG_BLACK_LEVEL_DELTA_H,
    TAG_BLACK_LEVEL_DELTA_V,
    TAG_WHITE_LEVEL,
    TAG_DEFAULT_SCALE,
    TAG_DEFAULT_CROP_ORIGIN,
    TAG_DEFAULT_CROP_SIZE,
    50733,  # BayerGreenSplit
    50738,  # AntiAliasStrength
    50780,  # BestQualityScale
    TAG_ACTIVE_AREA,
    TAG_MASKED_AREAS,
    TAG_OPCODE_LIST_1,
    TAG_OPCODE_LIST_2,
    TAG_OPCODE_LIST_3,
    TAG_DEFAULT_USER_CROP,
    TAG_PROFILE_GAIN_TABLE_MAP,
}


def get_codec_capabilities(adobe_dng_converter_path: str | None = None) -> dict[str, Any]:
    """Report runtime availability of optional codecs and Adobe DNG Converter."""
    adc_path = detect_adobe_dng_converter(adobe_dng_converter_path)
    return {
        "imagecodecs": imagecodecs is not None,
        "rawpy": rawpy is not None,
        "ljpeg": bool(imagecodecs is not None and hasattr(imagecodecs, "ljpeg_decode")),
        "jpegxl": bool(imagecodecs is not None and hasattr(imagecodecs, "jpegxl_decode")),
        "adobe_dng_converter": adc_path is not None,
        "adobe_dng_converter_path": str(adc_path) if adc_path is not None else None,
    }


def _check_physical_support(compression_code: int) -> tuple[bool, str | None]:
    if compression_code in (1, 8, 32946):
        return (True, None)
    if compression_code == 7:
        if imagecodecs is not None:
            return (True, None)
        return (
            False,
            "Lossless JPEG DNG requires 'imagecodecs' for physical crop; use Metadata mode or install imagecodecs.",
        )
    if compression_code == 52546:
        if imagecodecs is not None and hasattr(imagecodecs, "jpegxl_decode"):
            return (True, None)
        return (
            False,
            "JPEG-XL DNG requires 'imagecodecs' with JPEG-XL support; use Metadata mode or install imagecodecs.",
        )
    if compression_code == 34892:
        return (
            False,
            "Lossy JPEG DNG cannot be physically re-encoded losslessly; use Metadata mode instead.",
        )
    return (
        False,
        f"Compression code {compression_code} is not supported for physical re-encoding; use Metadata mode.",
    )


def inspect_dng_from_doc(doc: TiffDocument, file_path: Path) -> DngInfo:
    """Inspect an already-parsed TiffDocument without re-reading disk."""
    raw_ifd = doc.find_raw_ifd()

    width_list = int_list(raw_ifd.get_tag(TAG_IMAGE_WIDTH), doc.endian)
    height_list = int_list(raw_ifd.get_tag(TAG_IMAGE_LENGTH), doc.endian)
    raw_w = width_list[0] if width_list else 0
    raw_h = height_list[0] if height_list else 0

    aa_list = int_list(raw_ifd.get_tag(TAG_ACTIVE_AREA), doc.endian)
    if len(aa_list) == 4:
        active_area = (aa_list[0], aa_list[1], aa_list[2], aa_list[3])
    else:
        active_area = (0, 0, raw_h, raw_w)

    aa_w = max(1, active_area[3] - active_area[1])
    aa_h = max(1, active_area[2] - active_area[0])

    origin_vals = numeric_list(raw_ifd.get_tag(TAG_DEFAULT_CROP_ORIGIN), doc.endian)
    if len(origin_vals) >= 2:
        default_origin = (origin_vals[0], origin_vals[1])
    else:
        default_origin = (0.0, 0.0)

    size_vals = numeric_list(raw_ifd.get_tag(TAG_DEFAULT_CROP_SIZE), doc.endian)
    if len(size_vals) >= 2 and size_vals[0] > 0 and size_vals[1] > 0:
        default_size = (size_vals[0], size_vals[1])
    else:
        default_size = (
            max(1.0, aa_w - default_origin[0]),
            max(1.0, aa_h - default_origin[1]),
        )

    # Compose non-destructive XMP crs:Crop* (Photoshop / ACR / Lightroom)
    # or DNG DefaultUserCrop (tag 51125) on top of DefaultCropOrigin/Size.
    xmp_tag = doc.ifd0.get_tag(TAG_XMP) or raw_ifd.get_tag(TAG_XMP)
    user_crop_norm = parse_xmp_crop(xmp_tag.raw_bytes if xmp_tag is not None else None)
    if user_crop_norm is None:
        duc_vals = numeric_list(raw_ifd.get_tag(TAG_DEFAULT_USER_CROP), doc.endian)
        if not duc_vals:
            duc_vals = numeric_list(doc.ifd0.get_tag(TAG_DEFAULT_USER_CROP), doc.endian)
        if len(duc_vals) >= 4:
            ut, ul, ub, ur = (
                max(0.0, min(1.0, duc_vals[0])),
                max(0.0, min(1.0, duc_vals[1])),
                max(0.0, min(1.0, duc_vals[2])),
                max(0.0, min(1.0, duc_vals[3])),
            )
            if (
                ur > ul + 1e-6
                and ub > ut + 1e-6
                and not (ut <= 1e-6 and ul <= 1e-6 and ub >= 1.0 - 1e-6 and ur >= 1.0 - 1e-6)
            ):
                user_crop_norm = (ut, ul, ub, ur)

    if user_crop_norm is not None:
        u_top, u_left, u_bottom, u_right = user_crop_norm
        base_w, base_h = default_size
        sub_x0 = int(round(u_left * base_w))
        sub_y0 = int(round(u_top * base_h))
        sub_w = max(1, int(round((u_right - u_left) * base_w)))
        sub_h = max(1, int(round((u_bottom - u_top) * base_h)))
        sub_x0 = max(0, min(sub_x0, max(0, int(round(base_w)) - 1)))
        sub_y0 = max(0, min(sub_y0, max(0, int(round(base_h)) - 1)))
        sub_w = max(1, min(sub_w, max(1, int(round(base_w)) - sub_x0)))
        sub_h = max(1, min(sub_h, max(1, int(round(base_h)) - sub_y0)))
        default_origin = (default_origin[0] + sub_x0, default_origin[1] + sub_y0)
        default_size = (float(sub_w), float(sub_h))

    orient_list = int_list(doc.ifd0.get_tag(TAG_ORIENTATION), doc.endian)
    if not orient_list:
        orient_list = int_list(raw_ifd.get_tag(TAG_ORIENTATION), doc.endian)
    orientation = orient_list[0] if orient_list and 1 <= orient_list[0] <= 8 else 1

    disp_w, disp_h = oriented_size(
        int(round(default_size[0])),
        int(round(default_size[1])),
        orientation,
    )

    photometric_list = int_list(raw_ifd.get_tag(TAG_PHOTOMETRIC), doc.endian)
    photometric_code = photometric_list[0] if photometric_list else 2
    spp_list = int_list(raw_ifd.get_tag(TAG_SAMPLES_PER_PIXEL), doc.endian)
    samples_per_pixel = spp_list[0] if spp_list else 1
    bps_list = int_list(raw_ifd.get_tag(TAG_BITS_PER_SAMPLE), doc.endian)
    bits_per_sample = tuple(bps_list) if bps_list else (16,)
    sf_list = int_list(raw_ifd.get_tag(TAG_SAMPLE_FORMAT), doc.endian)
    sample_format_code = sf_list[0] if sf_list else 1
    comp_list = int_list(raw_ifd.get_tag(TAG_COMPRESSION), doc.endian)
    compression_code = comp_list[0] if comp_list else 1

    cfa_dim_list = int_list(raw_ifd.get_tag(TAG_CFA_REPEAT_PATTERN_DIM), doc.endian)
    cfa_repeat_dim: tuple[int, int] | None = None
    if photometric_code == 32803:
        if len(cfa_dim_list) >= 2:
            cfa_repeat_dim = (cfa_dim_list[0], cfa_dim_list[1])
        else:
            cfa_repeat_dim = (2, 2)

    dng_ver_tag = doc.ifd0.get_tag(TAG_DNG_VERSION)
    dng_version: str | None = None
    if dng_ver_tag is not None and len(dng_ver_tag.raw_bytes) >= 4:
        b = dng_ver_tag.raw_bytes
        dng_version = f"{b[0]}.{b[1]}.{b[2]}.{b[3]}"

    camera_model = ascii_string(doc.ifd0.get_tag(TAG_MODEL))
    hdr_info = detect_hdr_info(doc, raw_ifd)
    phys_ok, phys_reason = _check_physical_support(compression_code)

    file_size = doc.file_size if doc.file_size > 0 else file_path.stat().st_size
    return DngInfo(
        path=file_path,
        file_size=file_size,
        raw_width=raw_w,
        raw_height=raw_h,
        active_area=active_area,
        default_crop_origin=default_origin,
        default_crop_size=default_size,
        display_width=disp_w,
        display_height=disp_h,
        orientation=orientation,
        photometric_code=photometric_code,
        photometric_name=_PHOTOMETRIC_NAMES.get(
            photometric_code,
            f"Code {photometric_code}",
        ),
        samples_per_pixel=samples_per_pixel,
        bits_per_sample=bits_per_sample,
        sample_format_code=sample_format_code,
        sample_format_name=_SAMPLE_FORMAT_NAMES.get(
            sample_format_code,
            f"Code {sample_format_code}",
        ),
        compression_code=compression_code,
        compression_name=_COMPRESSION_NAMES.get(
            compression_code,
            f"Code {compression_code}",
        ),
        cfa_repeat_dim=cfa_repeat_dim,
        dng_version=dng_version,
        camera_model=camera_model,
        hdr_info=hdr_info,
        physical_crop_supported=phys_ok,
        physical_crop_reason=phys_reason,
    )


def inspect_dng(path: Path) -> DngInfo:
    """Inspect a DNG file's dimensions, format, orientation, and HDR features."""
    file_path = Path(path)
    doc = parse_dng(file_path, load_payloads=False)
    return inspect_dng_from_doc(doc, file_path)


def _iter_tifffile_pages(pages_seq: Any) -> list[tifffile.TiffPage]:
    found: list[tifffile.TiffPage] = []
    if not pages_seq:
        return found
    for page in pages_seq:
        found.append(page)
        sub_pages = getattr(page, "pages", None)
        if sub_pages:
            found.extend(_iter_tifffile_pages(sub_pages))
    return found


def _find_tifffile_page(tif: tifffile.TiffFile, target_offset: int) -> tifffile.TiffPage | None:
    for page in _iter_tifffile_pages(tif.pages):
        if getattr(page, "offset", -1) == target_offset:
            return page
    return None


def _to_file_endian_bytes(arr: np.ndarray, endian: str) -> bytes:
    """Convert contiguous NumPy array to raw bytes in the TIFF file's endianness."""
    contiguous = np.ascontiguousarray(arr)
    if contiguous.dtype.itemsize == 1:
        return contiguous.tobytes()
    target_dtype = contiguous.dtype.newbyteorder(endian)
    return np.ascontiguousarray(contiguous, dtype=target_dtype).tobytes()


def _encode_tiled_ljpeg(
    cropped_arr: np.ndarray,
    bitspersample: int,
    tile_size: int = 256,
) -> tuple[list[bytes], int, int] | None:
    """Encode a 2D/3D uint8/uint16 raw array into 256x256 Lossless JPEG tiles."""
    if imagecodecs is None or not hasattr(imagecodecs, "ljpeg_encode"):
        return None
    if cropped_arr.dtype not in (np.uint8, np.uint16):
        return None
    if cropped_arr.ndim == 3 and cropped_arr.shape[2] not in (1, 3, 4):
        return None

    h, w = cropped_arr.shape[:2]
    tw = min(tile_size, max(16, ((w + 15) // 16) * 16))
    tl = min(tile_size, max(16, ((h + 15) // 16) * 16))

    # Quick bit-exact verification on first tile before encoding entire image
    def make_tile(y0: int, x0: int) -> np.ndarray:
        y1 = min(h, y0 + tl)
        x1 = min(w, x0 + tw)
        if cropped_arr.ndim == 2:
            buf = np.zeros((tl, tw), dtype=cropped_arr.dtype)
            buf[: y1 - y0, : x1 - x0] = cropped_arr[y0:y1, x0:x1]
        else:
            buf = np.zeros((tl, tw, cropped_arr.shape[2]), dtype=cropped_arr.dtype)
            buf[: y1 - y0, : x1 - x0, :] = cropped_arr[y0:y1, x0:x1, :]
        return buf

    try:
        first_tile = make_tile(0, 0)
        enc0 = bytes(imagecodecs.ljpeg_encode(first_tile, bitspersample=bitspersample))
        dec0 = imagecodecs.ljpeg_decode(enc0)
        if dec0.shape != first_tile.shape or not np.array_equal(
            dec0.astype(first_tile.dtype),
            first_tile,
        ):
            return None

        tiles: list[bytes] = []
        for y0 in range(0, h, tl):
            for x0 in range(0, w, tw):
                if y0 == 0 and x0 == 0:
                    tiles.append(enc0)
                else:
                    tile_buf = make_tile(y0, x0)
                    tiles.append(
                        bytes(imagecodecs.ljpeg_encode(tile_buf, bitspersample=bitspersample))
                    )
        return (tiles, tw, tl)
    except Exception:
        return None


def _encode_lossless_payload(
    cropped_arr: np.ndarray,
    orig_compression: int,
    endian: str,
    photometric_code: int,
    bits_per_sample: tuple[int, ...],
    lossless_compression: bool,
) -> tuple[list[bytes] | None, list[bytes] | None, int, int, int, int, int, list[str]]:
    """Encode cropped raw pixels as strips or tiles honoring lossless_compression.

    Returns (strip_chunks, tile_chunks, rows_per_strip, tile_w, tile_h, comp, pred, warnings).
    """
    warnings: list[str] = []
    height = cropped_arr.shape[0]
    row_bytes = max(1, cropped_arr[0].nbytes)
    rows_per_strip = min(height, max(16, (256 * 1024) // row_bytes))
    is_float = np.issubdtype(cropped_arr.dtype, np.floating)

    # Uncompressed mode explicitly requested
    if not lossless_compression:
        strips = [
            _to_file_endian_bytes(cropped_arr[y : y + rows_per_strip], endian)
            for y in range(0, height, rows_per_strip)
        ]
        return (strips, None, rows_per_strip, 0, 0, 1, 1, warnings)

    # Lossless compression enabled:
    # 1. Preserve lossless JPEG-XL when source used JPEG-XL (52546)
    if (
        orig_compression == 52546
        and imagecodecs is not None
        and hasattr(imagecodecs, "jpegxl_encode")
        and cropped_arr.dtype in (np.uint8, np.uint16, np.float32)
    ):
        try:
            encoded_jxl = imagecodecs.jpegxl_encode(
                np.ascontiguousarray(cropped_arr),
                lossless=True,
            )
            decoded_check = imagecodecs.jpegxl_decode(encoded_jxl)
            if (
                decoded_check.shape == cropped_arr.shape
                and decoded_check.dtype == cropped_arr.dtype
                and np.array_equal(decoded_check, cropped_arr)
            ):
                return ([bytes(encoded_jxl)], None, height, 0, 0, 52546, 1, warnings)
        except Exception:
            pass

    # 2. Float HDR (SampleFormat == 3): Deflate (Compression = 8) is standard & bit-exact
    if is_float:
        strips = [
            zlib.compress(
                _to_file_endian_bytes(cropped_arr[y : y + rows_per_strip], endian),
                level=6,
            )
            for y in range(0, height, rows_per_strip)
        ]
        return (strips, None, rows_per_strip, 0, 0, 8, 1, warnings)

    # 3. Integer CFA / Linear DNG: Tiled 256x256 Lossless JPEG (Compression = 7)
    bps = bits_per_sample[0] if bits_per_sample else 16
    tiled = _encode_tiled_ljpeg(cropped_arr, bitspersample=bps, tile_size=256)
    if tiled is not None:
        tiles, tw, tl = tiled
        return (None, tiles, 0, tw, tl, 7, 1, warnings)

    # 4. Fallback lossless Deflate (for Linear) or Uncompressed (for CFA)
    if photometric_code != 32803:
        strips = [
            zlib.compress(
                _to_file_endian_bytes(cropped_arr[y : y + rows_per_strip], endian),
                level=6,
            )
            for y in range(0, height, rows_per_strip)
        ]
        return (strips, None, rows_per_strip, 0, 0, 8, 1, warnings)

    strips = [
        _to_file_endian_bytes(cropped_arr[y : y + rows_per_strip], endian)
        for y in range(0, height, rows_per_strip)
    ]
    return (strips, None, rows_per_strip, 0, 0, 1, 1, warnings)


def _crop_existing_preview_ifds(
    doc: TiffDocument,
    info: DngInfo,
    new_raw_rect: tuple[int, int, int, int],
) -> None:
    """Proportionally crop existing embedded preview/thumbnail IFDs."""
    aa_top, aa_left, _, _ = info.active_area
    old_crop_x0 = aa_left + int(round(info.default_crop_origin[0]))
    old_crop_y0 = aa_top + int(round(info.default_crop_origin[1]))
    old_crop_w = max(1, int(round(info.default_crop_size[0])))
    old_crop_h = max(1, int(round(info.default_crop_size[1])))

    rx0, ry0, rx1, ry1 = new_raw_rect
    rel_rect = (
        max(0, rx0 - old_crop_x0),
        max(0, ry0 - old_crop_y0),
        min(old_crop_w, rx1 - old_crop_x0),
        min(old_crop_h, ry1 - old_crop_y0),
    )

    for prev_ifd in doc.find_preview_ifds():
        jpeg_bytes = _extract_raw_preview_jpeg_bytes(prev_ifd, doc)
        if jpeg_bytes is not None:
            try:
                with Image.open(io.BytesIO(jpeg_bytes)) as probe:
                    pw, ph = probe.size
                use_rect = rel_rect
                use_size = (old_crop_w, old_crop_h)
                if (
                    info.orientation in (5, 6, 7, 8)
                    and old_crop_w != old_crop_h
                    and (pw > ph) != (old_crop_w > old_crop_h)
                ):
                    disp_sub = unoriented_rect_to_display_rect(
                        rel_rect,
                        old_crop_w,
                        old_crop_h,
                        info.orientation,
                    )
                    use_rect = (disp_sub.x, disp_sub.y, disp_sub.x2, disp_sub.y2)
                    use_size = (info.display_width, info.display_height)

                new_jpeg, new_w, new_h = crop_jpeg_preserving_gainmap(
                    jpeg_bytes=jpeg_bytes,
                    source_rect=use_rect,
                    source_size=use_size,
                )
            except Exception:
                continue

            prev_ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, new_w, doc.endian)
            prev_ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, new_h, doc.endian)
            if prev_ifd.get_tag(513) is not None:  # JPEGInterchangeFormat
                prev_ifd.jpeg_interchange_bytes = new_jpeg
            else:
                prev_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, new_h, doc.endian)
                prev_ifd.strip_chunks = [new_jpeg]
                prev_ifd.tile_chunks = None
                for t_tag in (
                    TAG_TILE_WIDTH,
                    TAG_TILE_LENGTH,
                    TAG_TILE_OFFSETS,
                    TAG_TILE_BYTE_COUNTS,
                ):
                    prev_ifd.remove_tag(t_tag)
            continue

        # Handle uncompressed 8-bit RGB thumbnail IFD (common in DNG IFD0)
        comp = int_list(prev_ifd.get_tag(TAG_COMPRESSION), doc.endian)
        if comp and comp[0] == 1:
            try:
                tif_src = (
                    io.BytesIO(doc.raw_file_bytes)
                    if doc.raw_file_bytes
                    else doc.source_path
                )
                with tifffile.TiffFile(tif_src) as tif:
                    page = _find_tifffile_page(tif, prev_ifd.offset)
                    if page is None:
                        continue
                    thumb_arr = page.asarray()
                if thumb_arr.ndim not in (2, 3) or thumb_arr.dtype != np.uint8:
                    continue
                th, tw = thumb_arr.shape[:2]
                tx0, ty0, tx1, ty1 = scale_rect_proportionally(
                    source_rect=rel_rect,
                    source_size=(old_crop_w, old_crop_h),
                    target_size=(tw, th),
                )
                cropped_thumb = np.ascontiguousarray(thumb_arr[ty0:ty1, tx0:tx1])
                nh, nw = cropped_thumb.shape[:2]
                prev_ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, nw, doc.endian)
                prev_ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, nh, doc.endian)
                prev_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, nh, doc.endian)
                prev_ifd.strip_chunks = [cropped_thumb.tobytes()]
                prev_ifd.tile_chunks = None
            except Exception:
                continue


def _build_unoriented_preview_rgb(
    doc: TiffDocument,
    raw_ifd: TiffIfd,
    cropped_arr: np.ndarray,
    info: DngInfo,
    new_origin: tuple[int, int],
    new_crop_size: tuple[int, int],
    exposure: float = 0.0,
) -> Image.Image:
    """Render an unoriented RGB PIL image matching the cropped sensor pixels."""
    from .preview import _cfa_pattern_to_cv2_code, _tone_map_linear_rgb_to_srgb8
    import cv2

    ox, oy = new_origin
    cw, ch = new_crop_size
    sub = cropped_arr[oy : oy + ch, ox : ox + cw]
    if sub.size == 0:
        sub = cropped_arr

    black_vals = numeric_list(raw_ifd.get_tag(TAG_BLACK_LEVEL), doc.endian)
    white_vals = numeric_list(raw_ifd.get_tag(TAG_WHITE_LEVEL), doc.endian)
    black_level = float(np.mean(black_vals)) if black_vals else 0.0
    is_float = np.issubdtype(sub.dtype, np.floating)
    ev_gain = float(2.0 ** max(-5.0, min(5.0, exposure)))

    if sub.ndim == 2 and info.photometric_code == 32803:
        # Ensure even top-left for demosaic alignment
        adj_y = (oy // 2) * 2
        adj_x = (ox // 2) * 2
        cfa_src = cropped_arr[adj_y : adj_y + ch, adj_x : adj_x + cw]
        cfa_u16 = (
            cfa_src
            if cfa_src.dtype == np.uint16
            else np.clip(cfa_src, 0, 65535).astype(np.uint16)
        )
        cfa_tag = raw_ifd.get_tag(TAG_CFA_PATTERN)
        cv_code = _cfa_pattern_to_cv2_code(cfa_tag.raw_bytes if cfa_tag else None)
        rgb_u16 = cv2.cvtColor(cfa_u16, cv_code)
        rgb_f = np.maximum(rgb_u16.astype(np.float32) - black_level, 0.0)
        white_level = (
            float(white_vals[0])
            if white_vals and white_vals[0] > black_level
            else float(np.percentile(rgb_u16, 99.5) or 65535.0)
        )
        rgb_f = rgb_f / max(white_level - black_level, 1.0)
        neutral = numeric_list(doc.ifd0.get_tag(50728), doc.endian) or numeric_list(
            raw_ifd.get_tag(50728),
            doc.endian,
        )
        if len(neutral) >= 3 and all(v > 1e-6 for v in neutral[:3]):
            gains = np.array(
                [1.0 / neutral[0], 1.0 / neutral[1], 1.0 / neutral[2]],
                dtype=np.float32,
            )
            gains = gains / np.min(gains)
            rgb_f = rgb_f * gains[None, None, :]
        srgb8 = _tone_map_linear_rgb_to_srgb8(rgb_f * ev_gain, is_float_hdr=False)
    elif sub.ndim == 2:
        gray_f = sub.astype(np.float32)
        if not is_float:
            white_level = (
                float(white_vals[0])
                if white_vals and white_vals[0] > black_level
                else float(np.max(gray_f) or 65535.0)
            )
            gray_f = np.maximum(gray_f - black_level, 0.0) / max(white_level - black_level, 1.0)
        srgb8 = _tone_map_linear_rgb_to_srgb8(
            np.stack([gray_f, gray_f, gray_f], axis=-1) * ev_gain,
            is_float_hdr=is_float,
        )
    else:
        rgb_f = sub[..., :3].astype(np.float32)
        if not is_float:
            white_level = (
                float(white_vals[0])
                if white_vals and white_vals[0] > black_level
                else float((1 << (info.bits_per_sample[0] if info.bits_per_sample else 16)) - 1)
            )
            rgb_f = np.maximum(rgb_f - black_level, 0.0) / max(white_level - black_level, 1.0)
        srgb8 = _tone_map_linear_rgb_to_srgb8(rgb_f * ev_gain, is_float_hdr=is_float)

    return Image.fromarray(srgb8, mode="RGB")


def _make_jpeg_preview_subifd(
    rgb_img: Image.Image,
    max_edge: int | None,
    endian: str,
    quality: int = 90,
) -> TiffIfd:
    """Create a standard DNG JPEG preview SubIFD (NewSubfileType=1, Compression=7)."""
    target = rgb_img
    if max_edge is not None and max(rgb_img.width, rgb_img.height) > max_edge:
        target = rgb_img.copy()
        target.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    target.save(buf, format="JPEG", quality=quality)
    jpeg_bytes = buf.getvalue()

    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ifd = TiffIfd(offset=0, strip_chunks=[jpeg_bytes], dirty=True)
    ifd.set_tag(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, endian)
    ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, target.width, endian)
    ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, target.height, endian)
    ifd.set_tag(TAG_BITS_PER_SAMPLE, TYPE_SHORT, (8, 8, 8), endian)
    ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, 7, endian)
    ifd.set_tag(TAG_PHOTOMETRIC, TYPE_SHORT, 6, endian)  # YCbCr
    ifd.set_tag(TAG_SAMPLES_PER_PIXEL, TYPE_SHORT, 3, endian)
    ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, target.height, endian)
    ifd.set_tag(TAG_PLANAR_CONFIG, TYPE_SHORT, 1, endian)
    ifd.set_tag(TAG_PREVIEW_APP_NAME, TYPE_ASCII, "Easy DNG Crop", endian)
    ifd.set_tag(TAG_PREVIEW_APP_VERSION, TYPE_ASCII, "0.1.0", endian)
    ifd.set_tag(TAG_PREVIEW_COLOR_SPACE, TYPE_LONG, 2, endian)  # sRGB
    ifd.set_tag(TAG_PREVIEW_DATE_TIME, TYPE_ASCII, now_iso, endian)
    return ifd


def _make_fast_load_subifd(
    rgb_img: Image.Image,
    endian: str,
    max_edge: int = 1024,
) -> TiffIfd:
    """Create a DNG LinearRaw reduced-resolution Fast Load SubIFD."""
    target = rgb_img
    if max(rgb_img.width, rgb_img.height) > max_edge:
        target = rgb_img.copy()
        target.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)

    # Convert sRGB 8-bit preview to 16-bit linear RGB for LinearRaw SubIFD
    srgb = np.asarray(target, dtype=np.float32) / 255.0
    linear = np.power(np.clip(srgb, 0.0, 1.0), 2.2)
    linear_u16 = np.clip(np.round(linear * 65535.0), 0, 65535).astype(np.uint16)
    compressed = zlib.compress(_to_file_endian_bytes(linear_u16, endian), level=6)

    ifd = TiffIfd(offset=0, strip_chunks=[compressed], dirty=True)
    ifd.set_tag(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, endian)
    ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, target.width, endian)
    ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, target.height, endian)
    ifd.set_tag(TAG_BITS_PER_SAMPLE, TYPE_SHORT, (16, 16, 16), endian)
    ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, 8, endian)  # Deflate
    ifd.set_tag(TAG_PREDICTOR, TYPE_SHORT, 1, endian)
    ifd.set_tag(TAG_PHOTOMETRIC, TYPE_SHORT, 34892, endian)  # LinearRaw
    ifd.set_tag(TAG_SAMPLES_PER_PIXEL, TYPE_SHORT, 3, endian)
    ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, target.height, endian)
    ifd.set_tag(TAG_PLANAR_CONFIG, TYPE_SHORT, 1, endian)
    ifd.set_tag(TAG_PREVIEW_APP_NAME, TYPE_ASCII, "Easy DNG Crop", endian)
    ifd.set_tag(TAG_PREVIEW_APP_VERSION, TYPE_ASCII, "0.1.0", endian)
    return ifd


def _promote_ifd0_raw_to_subifd(
    doc: TiffDocument,
    thumb_rgb: Image.Image,
) -> TiffIfd:
    """Promote an IFD0-only RAW DNG into standard IFD0 (thumbnail) + SubIFD[0] (RAW)."""
    ifd0 = doc.ifd0
    new_raw_ifd = TiffIfd(
        offset=0,
        strip_chunks=ifd0.strip_chunks,
        tile_chunks=ifd0.tile_chunks,
        dirty=True,
    )
    for tag_id in list(ifd0.tags.keys()):
        if tag_id in _RAW_SUBIFD_TAG_IDS:
            new_raw_ifd.tags[tag_id] = ifd0.tags.pop(tag_id)

    thumb = thumb_rgb.copy()
    thumb.thumbnail((256, 256), Image.Resampling.LANCZOS)
    if thumb.mode != "RGB":
        thumb = thumb.convert("RGB")
    thumb_bytes = np.ascontiguousarray(np.asarray(thumb, dtype=np.uint8)).tobytes()

    ifd0.strip_chunks = [thumb_bytes]
    ifd0.tile_chunks = None
    ifd0.jpeg_interchange_bytes = None
    ifd0.set_tag(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, doc.endian)
    ifd0.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, thumb.width, doc.endian)
    ifd0.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, thumb.height, doc.endian)
    ifd0.set_tag(TAG_BITS_PER_SAMPLE, TYPE_SHORT, (8, 8, 8), doc.endian)
    ifd0.set_tag(TAG_COMPRESSION, TYPE_SHORT, 1, doc.endian)
    ifd0.set_tag(TAG_PHOTOMETRIC, TYPE_SHORT, 2, doc.endian)  # RGB
    ifd0.set_tag(TAG_SAMPLES_PER_PIXEL, TYPE_SHORT, 3, doc.endian)
    ifd0.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, thumb.height, doc.endian)
    ifd0.set_tag(TAG_PLANAR_CONFIG, TYPE_SHORT, 1, doc.endian)
    ifd0.sub_ifds.insert(0, new_raw_ifd)
    ifd0.dirty = True
    return new_raw_ifd


def _apply_builtin_preview_and_fast_load_options(
    doc: TiffDocument,
    raw_ifd: TiffIfd,
    cropped_arr: np.ndarray,
    info: DngInfo,
    raw_rect: tuple[int, int, int, int],
    new_origin: tuple[int, int],
    new_crop_size: tuple[int, int],
    save_options: DngSaveOptions,
) -> list[str]:
    """Apply jpeg_preview and embed_fast_load_data in the Built-in Python encoder."""
    notes: list[str] = []
    # Keep existing preview IFDs cropped first (preserves MPF GainMaps if present)
    _crop_existing_preview_ifds(doc, info, raw_rect)

    # Remove stale CacheVersion Fast Load SubIFDs before rebuilding if requested
    doc.ifd0.sub_ifds = [
        sub for sub in doc.ifd0.sub_ifds if sub.get_tag(TAG_CACHE_VERSION) is None
    ]

    need_subifd_previews = save_options.jpeg_preview != JpegPreviewSize.NONE
    need_fast_load = save_options.embed_fast_load_data

    # Strip medium/full JPEG preview SubIFDs when jpeg_preview == "none"
    if not need_subifd_previews:
        kept_subs: list[TiffIfd] = []
        for sub in doc.ifd0.sub_ifds:
            if sub is raw_ifd:
                kept_subs.append(sub)
                continue
            subfile = int_list(sub.get_tag(TAG_NEW_SUBFILE_TYPE), doc.endian)
            st = subfile[0] if subfile else 0
            # Keep auxiliary (e.g. GainMap 0x10001); drop reduced-res JPEG preview SubIFDs
            if (st & 0x10000) != 0:
                kept_subs.append(sub)
        doc.ifd0.sub_ifds = kept_subs
        doc.ifd0.dirty = True
        if not need_fast_load:
            return notes

    preview_rgb = _build_unoriented_preview_rgb(
        doc=doc,
        raw_ifd=raw_ifd,
        cropped_arr=cropped_arr,
        info=info,
        new_origin=new_origin,
        new_crop_size=new_crop_size,
        exposure=save_options.exposure,
    )

    # If RAW lived directly in IFD0, promote it to SubIFD[0] so SubIFDs work cleanly
    if raw_ifd is doc.ifd0:
        raw_ifd = _promote_ifd0_raw_to_subifd(doc, preview_rgb)

    if need_subifd_previews:
        # Remove old reduced-res JPEG SubIFDs (preserving Aux GainMap SubIFDs & IFD0 MPF)
        preserved_subs: list[TiffIfd] = []
        for sub in doc.ifd0.sub_ifds:
            if sub is raw_ifd:
                preserved_subs.append(sub)
                continue
            subfile = int_list(sub.get_tag(TAG_NEW_SUBFILE_TYPE), doc.endian)
            st = subfile[0] if subfile else 0
            if (st & 0x10000) != 0:
                preserved_subs.append(sub)
        doc.ifd0.sub_ifds = preserved_subs

        # Medium preview (1024 px)
        doc.ifd0.sub_ifds.append(
            _make_jpeg_preview_subifd(
                rgb_img=preview_rgb,
                max_edge=1024,
                endian=doc.endian,
                quality=88,
            )
        )
        if save_options.jpeg_preview == JpegPreviewSize.FULL:
            doc.ifd0.sub_ifds.append(
                _make_jpeg_preview_subifd(
                    rgb_img=preview_rgb,
                    max_edge=None,
                    endian=doc.endian,
                    quality=92,
                )
            )
            notes.append("JPEG Preview: Full")
        else:
            notes.append("JPEG Preview: Medium")

    if need_fast_load:
        doc.ifd0.sub_ifds.append(
            _make_fast_load_subifd(
                rgb_img=preview_rgb,
                endian=doc.endian,
                max_edge=1024,
            )
        )
        notes.append("Fast Load Data embedded")

    doc.ifd0.dirty = True
    return notes


def _crop_aux_gainmap_ifds(
    doc: TiffDocument,
    info: DngInfo,
    slice_rect: tuple[int, int, int, int],
) -> list[str]:
    """Proportionally crop auxiliary HDR GainMap SubIFDs for Physical Mode."""
    preserved: list[str] = []
    aux_ifds = doc.find_aux_gainmap_ifds()
    if not aux_ifds:
        return preserved

    aa_top, aa_left, aa_bottom, aa_right = info.active_area
    old_aa_w = max(1, aa_right - aa_left)
    old_aa_h = max(1, aa_bottom - aa_top)
    rx0, ry0, rx1, ry1 = slice_rect
    rel_in_aa = (
        max(0, rx0 - aa_left),
        max(0, ry0 - aa_top),
        min(old_aa_w, rx1 - aa_left),
        min(old_aa_h, ry1 - aa_top),
    )

    tif_src = (
        io.BytesIO(doc.raw_file_bytes)
        if doc.raw_file_bytes
        else doc.source_path
    )
    with tifffile.TiffFile(tif_src) as tif:
        for aux_ifd in aux_ifds:
            jpeg_bytes = _extract_raw_preview_jpeg_bytes(aux_ifd, doc)
            if jpeg_bytes is not None:
                try:
                    new_jpeg, nw, nh = crop_jpeg_preserving_gainmap(
                        jpeg_bytes=jpeg_bytes,
                        source_rect=rel_in_aa,
                        source_size=(old_aa_w, old_aa_h),
                        quality=96,
                    )
                    aux_ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, nw, doc.endian)
                    aux_ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, nh, doc.endian)
                    aux_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, nh, doc.endian)
                    aux_ifd.strip_chunks = [new_jpeg]
                    aux_ifd.tile_chunks = None
                    preserved.append("Aux GainMap SubIFD (JPEG cropped)")
                except Exception:
                    continue
                continue

            page = _find_tifffile_page(tif, aux_ifd.offset)
            if page is None:
                continue
            try:
                aux_arr = page.asarray()
            except Exception:
                continue
            if aux_arr.ndim not in (2, 3):
                continue
            ah, aw = aux_arr.shape[:2]
            ax0, ay0, ax1, ay1 = scale_rect_proportionally(
                source_rect=rel_in_aa,
                source_size=(old_aa_w, old_aa_h),
                target_size=(aw, ah),
            )
            cropped_aux = np.ascontiguousarray(aux_arr[ay0:ay1, ax0:ax1])
            nh, nw = cropped_aux.shape[:2]
            aux_comp_list = int_list(aux_ifd.get_tag(TAG_COMPRESSION), doc.endian)
            aux_comp = aux_comp_list[0] if aux_comp_list else 1
            if aux_comp in (8, 32946):
                aux_chunks = [zlib.compress(_to_file_endian_bytes(cropped_aux, doc.endian), level=6)]
                final_comp = 8
            else:
                aux_chunks = [_to_file_endian_bytes(cropped_aux, doc.endian)]
                final_comp = 1
            aux_ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, nw, doc.endian)
            aux_ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, nh, doc.endian)
            aux_ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, final_comp, doc.endian)
            aux_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, nh, doc.endian)
            aux_ifd.set_tag(TAG_PREDICTOR, TYPE_SHORT, 1, doc.endian)
            aux_ifd.strip_chunks = aux_chunks
            aux_ifd.tile_chunks = None
            for t_tag in (
                TAG_TILE_WIDTH,
                TAG_TILE_LENGTH,
                TAG_TILE_OFFSETS,
                TAG_TILE_BYTE_COUNTS,
            ):
                aux_ifd.remove_tag(t_tag)
            preserved.append("Aux GainMap SubIFD (lossless cropped)")

    return preserved


def _slice_black_level_deltas(
    raw_ifd: TiffIfd,
    endian: str,
    old_active_area: tuple[int, int, int, int],
    slice_rect: tuple[int, int, int, int],
) -> None:
    aa_top, aa_left, _, _ = old_active_area
    rx0, ry0, rx1, ry1 = slice_rect

    delta_h_tag = raw_ifd.get_tag(TAG_BLACK_LEVEL_DELTA_H)
    if delta_h_tag is not None:
        from .tiff_dng import decode_tag_values

        vals = decode_tag_values(
            delta_h_tag.tag_type,
            delta_h_tag.count,
            delta_h_tag.raw_bytes,
            endian,
        )
        if isinstance(vals, tuple) and delta_h_tag.count > 1:
            start = max(0, rx0 - aa_left)
            end = min(len(vals), rx1 - aa_left)
            if end > start:
                raw_ifd.set_tag(
                    TAG_BLACK_LEVEL_DELTA_H,
                    delta_h_tag.tag_type,
                    vals[start:end],
                    endian,
                )

    delta_v_tag = raw_ifd.get_tag(TAG_BLACK_LEVEL_DELTA_V)
    if delta_v_tag is not None:
        from .tiff_dng import decode_tag_values

        vals = decode_tag_values(
            delta_v_tag.tag_type,
            delta_v_tag.count,
            delta_v_tag.raw_bytes,
            endian,
        )
        if isinstance(vals, tuple) and delta_v_tag.count > 1:
            start = max(0, ry0 - aa_top)
            end = min(len(vals), ry1 - aa_top)
            if end > start:
                raw_ifd.set_tag(
                    TAG_BLACK_LEVEL_DELTA_V,
                    delta_v_tag.tag_type,
                    vals[start:end],
                    endian,
                )


def _write_bytes_to_reserved_path(reserved_path: Path, data: bytes) -> None:
    """Write output bytes safely via a sibling temp file and atomic replace."""
    tmp_path = reserved_path.with_suffix(reserved_path.suffix + ".tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, reserved_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        if reserved_path.exists():
            try:
                reserved_path.unlink()
            except OSError:
                pass
        raise


def _try_finalize_with_adobe_dng_converter(
    intermediate_bytes: bytes,
    info: DngInfo,
    save_options: DngSaveOptions,
) -> bytes | None:
    """Optionally finalize a cropped DNG via Adobe DNG Converter CLI.

    Produces official Adobe 2-comp Lossless JPEG compression (-c), official Fast Load
    Data (-fl), official JPEG previews (-p0/-p1/-p2), and recomputed NewRawImageDigest.
    Returns None if unavailable or if ADC cannot preserve HDR structure (triggers builtin fallback).
    """
    if save_options.backend == "builtin":
        return None
    adc_exe = detect_adobe_dng_converter(save_options.adobe_dng_converter_path)
    if adc_exe is None:
        return None
    # Skip ADC when source has Float HDR or Aux GainMap SubIFD unless verified safe
    if info.hdr_info.is_float_hdr or info.hdr_info.has_aux_gain_map_subifd:
        return None

    args: list[str] = [str(adc_exe)]
    args.append("-c" if save_options.lossless_compression else "-u")
    if save_options.embed_fast_load_data:
        args.append("-fl")

    if save_options.jpeg_preview == JpegPreviewSize.NONE:
        args.append("-p0")
    elif save_options.jpeg_preview == JpegPreviewSize.MEDIUM:
        args.append("-p1")
    else:
        args.append("-p2")

    with tempfile.TemporaryDirectory(prefix="dng_crop_adc_") as tmp:
        tmp_dir = Path(tmp)
        in_file = tmp_dir / "stage_in.dng"
        out_name = "stage_out.dng"
        out_file = tmp_dir / out_name
        in_file.write_bytes(intermediate_bytes)

        cmd = args + ["-d", str(tmp_dir), "-o", out_name, str(in_file)]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=120,
            )
        except Exception:
            return None

        if proc.returncode != 0 or not out_file.is_file() or out_file.stat().st_size == 0:
            return None

        # Verify output is valid and kept HDR metadata
        try:
            out_info = inspect_dng(out_file)
            if info.hdr_info.has_profile_gain_table_map and not out_info.hdr_info.has_profile_gain_table_map:
                return None
            return out_file.read_bytes()
        except Exception:
            return None


def _execute_physical_crop(
    input_path: Path,
    info: DngInfo,
    clamped_display_rect: CropRect,
    raw_rect: tuple[int, int, int, int],
    output_dir: Path,
    save_options: DngSaveOptions,
) -> CropResult:
    if not info.physical_crop_supported:
        raise RuntimeError(
            info.physical_crop_reason
            or "Physical pixel crop is not supported for this DNG compression format."
        )

    doc = parse_dng(input_path, load_payloads=True)
    raw_ifd = doc.find_raw_ifd()

    slice_rect, new_origin, new_crop_size = align_raw_crop_for_cfa(
        raw_rect=raw_rect,
        active_area=info.active_area,
        raw_width=info.raw_width,
        raw_height=info.raw_height,
        cfa_repeat_dim=info.cfa_repeat_dim,
    )
    sx0, sy0, sx1, sy1 = slice_rect

    # 1. Decode raw image losslessly without demosaicing or quantization
    with tifffile.TiffFile(input_path) as tif:
        raw_page = _find_tifffile_page(tif, raw_ifd.offset)
        if raw_page is None:
            raw_page = tif.pages[0]
        raw_arr = raw_page.asarray()

    was_planar = False
    if (
        raw_arr.ndim == 3
        and raw_arr.shape[0] == info.samples_per_pixel
        and raw_arr.shape[1] == info.raw_height
    ):
        raw_arr = np.moveaxis(raw_arr, 0, -1)
        was_planar = True

    cropped_arr = np.ascontiguousarray(raw_arr[sy0:sy1, sx0:sx1])
    new_raw_h, new_raw_w = cropped_arr.shape[:2]

    # 2. Update DNG geometry tags & remove stale integrity digests
    raw_ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, new_raw_w, doc.endian)
    raw_ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, new_raw_h, doc.endian)
    if was_planar:
        raw_ifd.set_tag(TAG_PLANAR_CONFIG, TYPE_SHORT, 1, doc.endian)

    raw_ifd.set_tag(TAG_ACTIVE_AREA, TYPE_LONG, (0, 0, new_raw_h, new_raw_w), doc.endian)
    raw_ifd.set_tag(
        TAG_DEFAULT_CROP_ORIGIN,
        TYPE_RATIONAL,
        ((new_origin[0], 1), (new_origin[1], 1)),
        doc.endian,
    )
    raw_ifd.set_tag(
        TAG_DEFAULT_CROP_SIZE,
        TYPE_RATIONAL,
        ((new_crop_size[0], 1), (new_crop_size[1], 1)),
        doc.endian,
    )
    raw_ifd.remove_tag(TAG_DEFAULT_USER_CROP)
    raw_ifd.remove_tag(TAG_MASKED_AREAS)
    for digest_ifd in (raw_ifd, doc.ifd0):
        digest_ifd.remove_tag(TAG_RAW_IMAGE_DIGEST)
        digest_ifd.remove_tag(TAG_NEW_RAW_IMAGE_DIGEST)
    _slice_black_level_deltas(raw_ifd, doc.endian, info.active_area, slice_rect)

    # 3. Preserve & remap HDR luminance metadata
    warnings: list[str] = []
    preserved_hdr: list[str] = []
    if info.hdr_info.is_float_hdr:
        preserved_hdr.append(
            f"Bit-exact {cropped_arr.dtype} Float HDR pixels (max={float(np.max(cropped_arr)):.3f})"
        )

    for target_ifd in (raw_ifd, doc.ifd0):
        pgtm_tag = target_ifd.get_tag(TAG_PROFILE_GAIN_TABLE_MAP)
        if pgtm_tag is not None:
            remapped_pgtm = remap_profile_gain_table_map(
                blob=pgtm_tag.raw_bytes,
                old_active_area=info.active_area,
                new_slice_rect=slice_rect,
            )
            target_ifd.set_tag(
                TAG_PROFILE_GAIN_TABLE_MAP,
                TYPE_UNDEFINED,
                remapped_pgtm,
                doc.endian,
            )
            if "ProfileGainTableMap remapped" not in preserved_hdr:
                preserved_hdr.append("ProfileGainTableMap remapped")

    for op_tag_id, label in (
        (TAG_OPCODE_LIST_1, "OpcodeList1"),
        (TAG_OPCODE_LIST_2, "OpcodeList2"),
        (TAG_OPCODE_LIST_3, "OpcodeList3"),
    ):
        op_tag = raw_ifd.get_tag(op_tag_id)
        if op_tag is not None:
            new_op_blob, op_warnings = remap_opcode_list(
                blob=op_tag.raw_bytes,
                old_active_area=info.active_area,
                new_slice_rect=slice_rect,
            )
            raw_ifd.set_tag(op_tag_id, TYPE_UNDEFINED, new_op_blob, doc.endian)
            warnings.extend(op_warnings)
            preserved_hdr.append(f"{label} remapped")

    preserved_hdr.extend(_crop_aux_gainmap_ifds(doc, info, slice_rect))

    # Apply XMP HDR mode & Exposure2012 and strip stale crs:Crop*
    eff_hdr_mode = save_options.effective_hdr_mode
    xmp_existing = doc.ifd0.get_tag(TAG_XMP)
    xmp_updated = apply_xmp_hdr_settings(
        xmp_bytes=xmp_existing.raw_bytes if xmp_existing is not None else None,
        hdr_mode=eff_hdr_mode.value,
        hdr_max_value=save_options.hdr_max_value,
        exposure=save_options.exposure,
    )
    if xmp_updated is not None:
        doc.ifd0.set_tag(
            TAG_XMP,
            xmp_existing.tag_type if xmp_existing is not None else TYPE_BYTE,
            xmp_updated,
            doc.endian,
        )
        if eff_hdr_mode == HdrOutputMode.FULL:
            preserved_hdr.append(f"HDR Full (HDREditMode=1, Max={save_options.hdr_max_value})")
        elif info.hdr_info.has_xmp_hdr_gain_map:
            preserved_hdr.append("XMP HDR metadata preserved")
        if abs(save_options.exposure) >= 1e-4:
            preserved_hdr.append(f"Exposure {save_options.exposure:+.2f} EV")

    if raw_ifd is not doc.ifd0:
        raw_xmp = raw_ifd.get_tag(TAG_XMP)
        if raw_xmp is not None:
            raw_ifd.set_tag(
                TAG_XMP,
                raw_xmp.tag_type,
                strip_xmp_crop_tags(raw_xmp.raw_bytes),
                doc.endian,
            )

    if info.hdr_info.has_apple_hdr_tags:
        preserved_hdr.append("Apple HDR metadata preserved")

    # 4. Try Adobe DNG Converter backend first (when configured & eligible)
    out_bytes: bytes | None = None
    use_adc = (
        save_options.backend in ("auto", "adobe_dng_converter")
        and detect_adobe_dng_converter(save_options.adobe_dng_converter_path) is not None
        and not info.hdr_info.is_float_hdr
        and not info.hdr_info.has_aux_gain_map_subifd
    )

    if use_adc:
        # Stage fast uncompressed strips for Adobe DNG Converter to compress & embed previews/FastLoad
        row_bytes = max(1, cropped_arr[0].nbytes)
        rps = min(new_raw_h, max(16, (256 * 1024) // row_bytes))
        raw_ifd.strip_chunks = [
            _to_file_endian_bytes(cropped_arr[y : y + rps], doc.endian)
            for y in range(0, new_raw_h, rps)
        ]
        raw_ifd.tile_chunks = None
        for t_tag in (TAG_TILE_WIDTH, TAG_TILE_LENGTH, TAG_TILE_OFFSETS, TAG_TILE_BYTE_COUNTS):
            raw_ifd.remove_tag(t_tag)
        raw_ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, 1, doc.endian)
        raw_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, rps, doc.endian)
        raw_ifd.remove_tag(TAG_PREDICTOR)

        stage_bytes = serialize_full_dng(doc)
        adc_bytes = _try_finalize_with_adobe_dng_converter(
            intermediate_bytes=stage_bytes,
            info=info,
            save_options=save_options,
        )
        if adc_bytes is not None:
            out_bytes = adc_bytes
            preserved_hdr.append("Adobe DNG Converter finalized")

    # 5. Built-in Pure-Python lossless encoder (default fallback or backend='builtin')
    if out_bytes is None:
        (
            strip_chunks,
            tile_chunks,
            rows_per_strip,
            tile_w,
            tile_h,
            final_comp,
            final_pred,
            enc_warnings,
        ) = _encode_lossless_payload(
            cropped_arr=cropped_arr,
            orig_compression=info.compression_code,
            endian=doc.endian,
            photometric_code=info.photometric_code,
            bits_per_sample=info.bits_per_sample,
            lossless_compression=save_options.lossless_compression,
        )
        warnings.extend(enc_warnings)

        if tile_chunks is not None:
            raw_ifd.tile_chunks = tile_chunks
            raw_ifd.strip_chunks = None
            for s_tag in (TAG_STRIP_OFFSETS, TAG_STRIP_BYTE_COUNTS, TAG_ROWS_PER_STRIP):
                raw_ifd.remove_tag(s_tag)
            raw_ifd.set_tag(TAG_TILE_WIDTH, TYPE_LONG, tile_w, doc.endian)
            raw_ifd.set_tag(TAG_TILE_LENGTH, TYPE_LONG, tile_h, doc.endian)
        else:
            raw_ifd.strip_chunks = strip_chunks
            raw_ifd.tile_chunks = None
            for t_tag in (
                TAG_TILE_WIDTH,
                TAG_TILE_LENGTH,
                TAG_TILE_OFFSETS,
                TAG_TILE_BYTE_COUNTS,
            ):
                raw_ifd.remove_tag(t_tag)
            raw_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, rows_per_strip, doc.endian)

        raw_ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, final_comp, doc.endian)
        if final_pred != 1 or raw_ifd.get_tag(TAG_PREDICTOR) is not None:
            raw_ifd.set_tag(TAG_PREDICTOR, TYPE_SHORT, final_pred, doc.endian)

        extra_notes = _apply_builtin_preview_and_fast_load_options(
            doc=doc,
            raw_ifd=raw_ifd,
            cropped_arr=cropped_arr,
            info=info,
            raw_rect=raw_rect,
            new_origin=new_origin,
            new_crop_size=new_crop_size,
            save_options=save_options,
        )
        preserved_hdr.extend(extra_notes)
        if info.hdr_info.has_preview_mpf_gain_map:
            preserved_hdr.append("Preview MPF GainMap cropped")

        out_bytes = serialize_full_dng(doc)

    # 6. Save atomically with sequential conflict-free naming
    reserved_path = reserve_output_path(input_path, output_dir)
    _write_bytes_to_reserved_path(reserved_path, out_bytes)

    return CropResult(
        input_path=input_path,
        output_path=reserved_path,
        mode_used=CropMode.PHYSICAL,
        display_crop=clamped_display_rect,
        raw_slice_rect=slice_rect,
        output_file_size=len(out_bytes),
        preserved_hdr_features=tuple(preserved_hdr),
        warnings=tuple(warnings),
    )


def _execute_metadata_crop(
    input_path: Path,
    info: DngInfo,
    clamped_display_rect: CropRect,
    raw_rect: tuple[int, int, int, int],
    output_dir: Path,
    save_options: DngSaveOptions,
) -> CropResult:
    doc = parse_dng(input_path, load_payloads=False)
    raw_ifd = doc.find_raw_ifd()

    aa_top, aa_left, _, _ = info.active_area
    rx0, ry0, rx1, ry1 = raw_rect
    new_origin_x = max(0, rx0 - aa_left)
    new_origin_y = max(0, ry0 - aa_top)
    new_crop_w = max(1, rx1 - rx0)
    new_crop_h = max(1, ry1 - ry0)

    raw_ifd.set_tag(
        TAG_DEFAULT_CROP_ORIGIN,
        TYPE_RATIONAL,
        ((new_origin_x, 1), (new_origin_y, 1)),
        doc.endian,
    )
    raw_ifd.set_tag(
        TAG_DEFAULT_CROP_SIZE,
        TYPE_RATIONAL,
        ((new_crop_w, 1), (new_crop_h, 1)),
        doc.endian,
    )
    raw_ifd.remove_tag(TAG_DEFAULT_USER_CROP)

    # Apply XMP HDR mode & Exposure2012 and strip stale crs:Crop*
    eff_hdr_mode = save_options.effective_hdr_mode
    xmp_existing = doc.ifd0.get_tag(TAG_XMP)
    xmp_updated = apply_xmp_hdr_settings(
        xmp_bytes=xmp_existing.raw_bytes if xmp_existing is not None else None,
        hdr_mode=eff_hdr_mode.value,
        hdr_max_value=save_options.hdr_max_value,
        exposure=save_options.exposure,
    )
    if xmp_updated is not None and (
        xmp_existing is None or xmp_updated != xmp_existing.raw_bytes
    ):
        doc.ifd0.set_tag(
            TAG_XMP,
            xmp_existing.tag_type if xmp_existing is not None else TYPE_BYTE,
            xmp_updated,
            doc.endian,
        )

    # Sync existing embedded JPEG preview / thumbnail so OS & quick viewers show cropped view
    _crop_existing_preview_ifds(doc, info, raw_rect)

    out_bytes = serialize_metadata_patched_dng(doc)
    reserved_path = reserve_output_path(input_path, output_dir)
    _write_bytes_to_reserved_path(reserved_path, out_bytes)

    preserved_hdr: list[str] = ["Raw bitstream 100% untouched"]
    if eff_hdr_mode == HdrOutputMode.FULL:
        preserved_hdr.append(f"HDR Full (HDREditMode=1, Max={save_options.hdr_max_value})")
    if abs(save_options.exposure) >= 1e-4:
        preserved_hdr.append(f"Exposure {save_options.exposure:+.2f} EV")
    preserved_hdr.extend(info.hdr_info.summary_badges)

    return CropResult(
        input_path=input_path,
        output_path=reserved_path,
        mode_used=CropMode.METADATA,
        display_crop=clamped_display_rect,
        raw_slice_rect=raw_rect,
        output_file_size=len(out_bytes),
        preserved_hdr_features=tuple(preserved_hdr),
        warnings=(),
    )


def crop_dng(
    input_path: Path,
    crop_rect: CropRect,
    output_dir: Path,
    mode: CropMode = CropMode.PHYSICAL,
    save_options: DngSaveOptions | None = None,
) -> CropResult:
    """Losslessly crop a DNG file in Physical Pixel or DNG Metadata mode."""
    src = Path(input_path)
    out_dir = Path(output_dir)
    opts = save_options if save_options is not None else DngSaveOptions()
    info = inspect_dng(src)
    clamped = crop_rect.normalized(info.display_width, info.display_height)

    raw_rect = compute_sensor_crop_rect(
        display_rect=clamped,
        active_area=info.active_area,
        default_crop_origin=info.default_crop_origin,
        default_crop_size=info.default_crop_size,
        orientation=info.orientation,
    )

    if mode == CropMode.PHYSICAL:
        return _execute_physical_crop(
            input_path=src,
            info=info,
            clamped_display_rect=clamped,
            raw_rect=raw_rect,
            output_dir=out_dir,
            save_options=opts,
        )
    return _execute_metadata_crop(
        input_path=src,
        info=info,
        clamped_display_rect=clamped,
        raw_rect=raw_rect,
        output_dir=out_dir,
        save_options=opts,
    )
