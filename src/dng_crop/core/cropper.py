from __future__ import annotations

import io
import os
import zlib
from pathlib import Path
from typing import Any

import numpy as np
import tifffile
from PIL import Image

from .geometry import (
    align_raw_crop_for_cfa,
    compute_sensor_crop_rect,
    oriented_size,
    scale_rect_proportionally,
)
from .hdr_meta import (
    _extract_raw_preview_jpeg_bytes,
    crop_jpeg_preserving_gainmap,
    detect_hdr_info,
    remap_opcode_list,
    remap_profile_gain_table_map,
    strip_xmp_crop_tags,
)
from .models import CropMode, CropRect, CropResult, DngInfo
from .naming import reserve_output_path
from .tiff_dng import (
    TAG_ACTIVE_AREA,
    TAG_BITS_PER_SAMPLE,
    TAG_BLACK_LEVEL_DELTA_H,
    TAG_BLACK_LEVEL_DELTA_V,
    TAG_CFA_REPEAT_PATTERN_DIM,
    TAG_COMPRESSION,
    TAG_DEFAULT_CROP_ORIGIN,
    TAG_DEFAULT_CROP_SIZE,
    TAG_DEFAULT_USER_CROP,
    TAG_DNG_VERSION,
    TAG_IMAGE_LENGTH,
    TAG_IMAGE_WIDTH,
    TAG_MASKED_AREAS,
    TAG_MODEL,
    TAG_NEW_RAW_IMAGE_DIGEST,
    TAG_OPCODE_LIST_1,
    TAG_OPCODE_LIST_2,
    TAG_OPCODE_LIST_3,
    TAG_ORIENTATION,
    TAG_PHOTOMETRIC,
    TAG_PLANAR_CONFIG,
    TAG_PREDICTOR,
    TAG_PROFILE_GAIN_TABLE_MAP,
    TAG_RAW_IMAGE_DIGEST,
    TAG_ROWS_PER_STRIP,
    TAG_SAMPLE_FORMAT,
    TAG_SAMPLES_PER_PIXEL,
    TAG_TILE_BYTE_COUNTS,
    TAG_TILE_LENGTH,
    TAG_TILE_OFFSETS,
    TAG_TILE_WIDTH,
    TAG_XMP,
    TYPE_LONG,
    TYPE_RATIONAL,
    TYPE_SHORT,
    TYPE_SRATIONAL,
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


def get_codec_capabilities() -> dict[str, Any]:
    """Report runtime availability of optional codecs for UI display."""
    return {
        "imagecodecs": imagecodecs is not None,
        "rawpy": rawpy is not None,
        "ljpeg": bool(imagecodecs is not None and hasattr(imagecodecs, "ljpeg_decode")),
        "jpegxl": bool(imagecodecs is not None and hasattr(imagecodecs, "jpegxl_decode")),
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


def inspect_dng(path: Path) -> DngInfo:
    """Inspect a DNG file's dimensions, format, orientation, and HDR features."""
    file_path = Path(path)
    doc = parse_dng(file_path, load_payloads=False)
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

    return DngInfo(
        path=file_path,
        file_size=file_path.stat().st_size,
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


def _encode_lossless_strips(
    cropped_arr: np.ndarray,
    target_compression: int,
    endian: str,
    photometric_code: int,
    bits_per_sample: tuple[int, ...],
) -> tuple[list[bytes], int, int, int, list[str]]:
    """Encode a cropped raw pixel array into lossless strips.

    Returns (strip_chunks, rows_per_strip, final_compression, final_predictor, warnings).
    """
    warnings: list[str] = []
    height = cropped_arr.shape[0]
    row_bytes = max(1, cropped_arr[0].nbytes)
    rows_per_strip = min(height, max(16, (256 * 1024) // row_bytes))

    # Try Lossless JPEG-XL if source used JPEG-XL and imagecodecs supports bit-exact roundtrip
    if (
        target_compression == 52546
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
                return ([bytes(encoded_jxl)], height, 52546, 1, warnings)
        except Exception:
            pass
        # Lossless fallback to Deflate (8) for Linear/Float or Uncompressed (1) for CFA
        fallback_comp = 1 if photometric_code == 32803 else 8
        warnings.append(
            "Re-encoded JPEG-XL raw stream using bit-exact "
            f"{'Uncompressed' if fallback_comp == 1 else 'Deflate'} lossless encoding."
        )
        target_compression = fallback_comp

    # Try Lossless JPEG (SOF3 / LJPEG) if source used compression 7
    if target_compression == 7:
        if (
            imagecodecs is not None
            and hasattr(imagecodecs, "ljpeg_encode")
            and cropped_arr.dtype in (np.uint8, np.uint16)
        ):
            bitspersample = bits_per_sample[0] if bits_per_sample else 16
            try:
                encoded_lj = imagecodecs.ljpeg_encode(
                    np.ascontiguousarray(cropped_arr),
                    bitspersample=bitspersample,
                )
                decoded_check = imagecodecs.ljpeg_decode(encoded_lj)
                if (
                    decoded_check.shape == cropped_arr.shape
                    and np.array_equal(decoded_check.astype(cropped_arr.dtype), cropped_arr)
                ):
                    return ([bytes(encoded_lj)], height, 7, 1, warnings)
            except Exception:
                pass
        # Universal bit-exact lossless fallback
        fallback_comp = 1 if photometric_code == 32803 else 8
        warnings.append(
            "Re-encoded Lossless JPEG raw stream using bit-exact "
            f"{'Uncompressed' if fallback_comp == 1 else 'Deflate'} lossless encoding."
        )
        target_compression = fallback_comp

    if target_compression in (8, 32946):
        strips: list[bytes] = []
        for y in range(0, height, rows_per_strip):
            chunk = _to_file_endian_bytes(cropped_arr[y : y + rows_per_strip], endian)
            strips.append(zlib.compress(chunk, level=6))
        return (strips, rows_per_strip, 8, 1, warnings)

    # Default: Uncompressed (1) — universally valid across all DNG 1.0–1.7 readers
    strips = []
    for y in range(0, height, rows_per_strip):
        strips.append(_to_file_endian_bytes(cropped_arr[y : y + rows_per_strip], endian))
    return (strips, rows_per_strip, 1, 1, warnings)


def _crop_preview_ifds(
    doc: TiffDocument,
    info: DngInfo,
    new_raw_rect: tuple[int, int, int, int],
) -> None:
    """Proportionally crop embedded preview/thumbnail IFDs to match the new crop."""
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
                    from .geometry import unoriented_rect_to_display_rect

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
                with tifffile.TiffFile(io.BytesIO(doc.raw_file_bytes)) as tif:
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

    with tifffile.TiffFile(io.BytesIO(doc.raw_file_bytes)) as tif:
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


def _execute_physical_crop(
    input_path: Path,
    info: DngInfo,
    clamped_display_rect: CropRect,
    raw_rect: tuple[int, int, int, int],
    output_dir: Path,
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

    # Handle PlanarConfiguration == 2 (separate planes: shape (C, H, W))
    was_planar = False
    if raw_arr.ndim == 3 and raw_arr.shape[0] == info.samples_per_pixel and raw_arr.shape[1] == info.raw_height:
        raw_arr = np.moveaxis(raw_arr, 0, -1)
        was_planar = True

    cropped_arr = np.ascontiguousarray(raw_arr[sy0:sy1, sx0:sx1])
    new_raw_h, new_raw_w = cropped_arr.shape[:2]

    # 2. Re-encode cropped raw pixels losslessly
    strips, rows_per_strip, final_comp, final_pred, warnings = _encode_lossless_strips(
        cropped_arr=cropped_arr,
        target_compression=info.compression_code,
        endian=doc.endian,
        photometric_code=info.photometric_code,
        bits_per_sample=info.bits_per_sample,
    )

    raw_ifd.strip_chunks = strips
    raw_ifd.tile_chunks = None
    for t_tag in (
        TAG_TILE_WIDTH,
        TAG_TILE_LENGTH,
        TAG_TILE_OFFSETS,
        TAG_TILE_BYTE_COUNTS,
    ):
        raw_ifd.remove_tag(t_tag)

    raw_ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, new_raw_w, doc.endian)
    raw_ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, new_raw_h, doc.endian)
    raw_ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, final_comp, doc.endian)
    raw_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, rows_per_strip, doc.endian)
    if final_pred != 1 or raw_ifd.get_tag(TAG_PREDICTOR) is not None:
        raw_ifd.set_tag(TAG_PREDICTOR, TYPE_SHORT, final_pred, doc.endian)
    if was_planar:
        raw_ifd.set_tag(TAG_PLANAR_CONFIG, TYPE_SHORT, 1, doc.endian)

    # 3. Update DNG geometry tags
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
    # Remove stale raw pixel MD5 digests so Adobe Camera Raw / Photoshop
    # does not flag physically cropped pixels as "damaged".
    for digest_ifd in (raw_ifd, doc.ifd0):
        digest_ifd.remove_tag(TAG_RAW_IMAGE_DIGEST)
        digest_ifd.remove_tag(TAG_NEW_RAW_IMAGE_DIGEST)
    _slice_black_level_deltas(raw_ifd, doc.endian, info.active_area, slice_rect)

    # 4. Preserve & remap HDR luminance metadata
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

    # Strip stale Lightroom/ACR crs:Crop* tags from XMP while keeping hdrgm:* intact
    for target_ifd in (doc.ifd0, raw_ifd):
        xmp_tag = target_ifd.get_tag(TAG_XMP)
        if xmp_tag is not None:
            cleaned_xmp = strip_xmp_crop_tags(xmp_tag.raw_bytes)
            target_ifd.set_tag(TAG_XMP, xmp_tag.tag_type, cleaned_xmp, doc.endian)
            if info.hdr_info.has_xmp_hdr_gain_map and "XMP HDR metadata preserved" not in preserved_hdr:
                preserved_hdr.append("XMP HDR metadata preserved")

    if info.hdr_info.has_apple_hdr_tags:
        preserved_hdr.append("Apple HDR metadata preserved")

    # 5. Crop embedded preview/thumbnail IFDs proportionally
    _crop_preview_ifds(doc, info, raw_rect)
    if info.hdr_info.has_preview_mpf_gain_map:
        preserved_hdr.append("Preview MPF GainMap cropped")

    # 6. Serialize full DNG and save with sequential conflict-free naming
    out_bytes = serialize_full_dng(doc)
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

    # Clear stale XMP crs:Crop* while keeping HDR XMP untouched
    for target_ifd in (doc.ifd0, raw_ifd):
        xmp_tag = target_ifd.get_tag(TAG_XMP)
        if xmp_tag is not None:
            cleaned_xmp = strip_xmp_crop_tags(xmp_tag.raw_bytes)
            if cleaned_xmp != xmp_tag.raw_bytes:
                target_ifd.set_tag(TAG_XMP, xmp_tag.tag_type, cleaned_xmp, doc.endian)

    # Sync embedded JPEG preview / thumbnail so OS & quick viewers show the cropped view
    _crop_preview_ifds(doc, info, raw_rect)

    out_bytes = serialize_metadata_patched_dng(doc)
    reserved_path = reserve_output_path(input_path, output_dir)
    _write_bytes_to_reserved_path(reserved_path, out_bytes)

    preserved_hdr: list[str] = ["Raw bitstream 100% untouched"]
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
) -> CropResult:
    """Losslessly crop a DNG file in Physical Pixel or DNG Metadata mode."""
    src = Path(input_path)
    out_dir = Path(output_dir)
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
        )
    return _execute_metadata_crop(
        input_path=src,
        info=info,
        clamped_display_rect=clamped,
        raw_rect=raw_rect,
        output_dir=out_dir,
    )
