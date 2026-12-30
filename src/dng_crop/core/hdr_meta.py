from __future__ import annotations

import io
import math
import re
import struct
from typing import Any

import numpy as np
from PIL import Image

from .geometry import scale_rect_proportionally
from .models import HdrInfo
from .tiff_dng import (
    TAG_MAKER_NOTE,
    TAG_OPCODE_LIST_1,
    TAG_OPCODE_LIST_2,
    TAG_OPCODE_LIST_3,
    TAG_PROFILE_GAIN_TABLE_MAP,
    TAG_SAMPLE_FORMAT,
    TAG_XMP,
    TiffDocument,
    TiffIfd,
    int_list,
)

OPCODE_WARP_RECTILINEAR = 1
OPCODE_WARP_FISHEYE = 2
OPCODE_FIX_VIGNETTE_RADIAL = 3
OPCODE_GAIN_MAP = 9
OPCODE_WARP_RECTILINEAR_2 = 14

_CRS_CROP_ATTR_RE = re.compile(
    r'\s+crs:(?:CropTop|CropLeft|CropBottom|CropRight|CropAngle|HasCrop|CropConstrainToWarp)="[^"]*"',
    re.IGNORECASE,
)
_CRS_CROP_ELEM_RE = re.compile(
    r"<crs:(?:CropTop|CropLeft|CropBottom|CropRight|CropAngle|HasCrop|CropConstrainToWarp)>[^<]*</crs:[^>]+>",
    re.IGNORECASE,
)


def _extract_xmp_crs_value(text: str, name: str) -> str | None:
    attr_match = re.search(rf'crs:{name}="([^"]*)"', text, flags=re.IGNORECASE)
    if attr_match:
        return attr_match.group(1).strip()
    elem_match = re.search(
        rf"<crs:{name}>([^<]*)</crs:{name}>",
        text,
        flags=re.IGNORECASE,
    )
    if elem_match:
        return elem_match.group(1).strip()
    return None


def parse_xmp_crop(xmp_bytes: bytes | None) -> tuple[float, float, float, float] | None:
    """Parse active Adobe Camera Raw / Photoshop XMP crs:Crop* rectangle.

    Returns normalized (top, left, bottom, right) in [0.0, 1.0] unoriented
    DefaultCropSize coordinates if crs:HasCrop is True, else None.
    """
    if not xmp_bytes:
        return None
    text = xmp_bytes.decode("utf-8", errors="ignore")
    has_crop = _extract_xmp_crs_value(text, "HasCrop")
    if has_crop is None or has_crop.lower() != "true":
        return None

    top_s = _extract_xmp_crs_value(text, "CropTop")
    left_s = _extract_xmp_crs_value(text, "CropLeft")
    bottom_s = _extract_xmp_crs_value(text, "CropBottom")
    right_s = _extract_xmp_crs_value(text, "CropRight")
    if None in (top_s, left_s, bottom_s, right_s):
        return None

    try:
        top = float(top_s)  # type: ignore[arg-type]
        left = float(left_s)  # type: ignore[arg-type]
        bottom = float(bottom_s)  # type: ignore[arg-type]
        right = float(right_s)  # type: ignore[arg-type]
    except ValueError:
        return None

    top = max(0.0, min(1.0, top))
    left = max(0.0, min(1.0, left))
    bottom = max(0.0, min(1.0, bottom))
    right = max(0.0, min(1.0, right))
    if right <= left + 1e-6 or bottom <= top + 1e-6:
        return None
    if top <= 1e-6 and left <= 1e-6 and bottom >= 1.0 - 1e-6 and right >= 1.0 - 1e-6:
        return None
    return (top, left, bottom, right)


def parse_opcode_list(blob: bytes) -> list[tuple[int, int, int, bytes]]:
    """Parse a DNG Big-Endian OpcodeList binary blob into (id, version, flags, params)."""
    if len(blob) < 4:
        return []
    count = struct.unpack_from(">I", blob, 0)[0]
    pos = 4
    opcodes: list[tuple[int, int, int, bytes]] = []
    for _ in range(count):
        if pos + 16 > len(blob):
            break
        opcode_id, dng_ver, flags, param_len = struct.unpack_from(">IIII", blob, pos)
        pos += 16
        params = blob[pos : pos + param_len]
        pos += param_len
        opcodes.append((opcode_id, dng_ver, flags, params))
    return opcodes


def pack_opcode_list(opcodes: list[tuple[int, int, int, bytes]]) -> bytes:
    """Pack (id, version, flags, params) items into a DNG Big-Endian OpcodeList blob."""
    out = bytearray(struct.pack(">I", len(opcodes)))
    for opcode_id, dng_ver, flags, params in opcodes:
        out.extend(struct.pack(">IIII", opcode_id, dng_ver, flags, len(params)))
        out.extend(params)
    return bytes(out)


def detect_hdr_info(doc: TiffDocument, raw_ifd: TiffIfd) -> HdrInfo:
    """Inspect a DNG document for all HDR luminance & gain-map mechanisms."""
    sample_formats = int_list(raw_ifd.get_tag(TAG_SAMPLE_FORMAT), doc.endian)
    is_float_hdr = any(fmt == 3 for fmt in sample_formats)

    has_pgtm = (
        raw_ifd.get_tag(TAG_PROFILE_GAIN_TABLE_MAP) is not None
        or doc.ifd0.get_tag(TAG_PROFILE_GAIN_TABLE_MAP) is not None
    )

    has_opcode_gain_map = False
    for tag_id in (TAG_OPCODE_LIST_1, TAG_OPCODE_LIST_2, TAG_OPCODE_LIST_3):
        op_tag = raw_ifd.get_tag(tag_id)
        if op_tag is None:
            continue
        for opcode_id, _, _, _ in parse_opcode_list(op_tag.raw_bytes):
            if opcode_id == OPCODE_GAIN_MAP:
                has_opcode_gain_map = True
                break

    has_aux_gain_map = len(doc.find_aux_gainmap_ifds()) > 0

    has_xmp_hdr = False
    has_apple_hdr = False
    xmp_tag = doc.ifd0.get_tag(TAG_XMP) or raw_ifd.get_tag(TAG_XMP)
    if xmp_tag is not None:
        xmp_text = xmp_tag.raw_bytes.decode("utf-8", errors="ignore").lower()
        if any(
            marker in xmp_text
            for marker in ("hdrgm:", "hdrgainmap", "gainmapmax", "hdr-gain-map")
        ):
            has_xmp_hdr = True
        if any(
            marker in xmp_text
            for marker in ("apple:hdr", "hdrheadroom", "hdrgain")
        ):
            has_apple_hdr = True

    if doc.ifd0.exif_ifd is not None:
        maker = doc.ifd0.exif_ifd.get_tag(TAG_MAKER_NOTE)
        if maker is not None and b"Apple iOS" in maker.raw_bytes[:32]:
            has_apple_hdr = True

    has_preview_mpf = False
    for prev_ifd in doc.find_preview_ifds():
        if _preview_ifd_has_mpf_gainmap(prev_ifd, doc):
            has_preview_mpf = True
            break

    badges: list[str] = []
    if is_float_hdr:
        badges.append("Float HDR")
    if has_pgtm:
        badges.append("ProfileGainTableMap")
    if has_opcode_gain_map:
        badges.append("Opcode GainMap")
    if has_aux_gain_map:
        badges.append("Aux GainMap SubIFD")
    if has_xmp_hdr:
        badges.append("XMP HDR GainMap")
    if has_apple_hdr:
        badges.append("Apple HDR Metadata")
    if has_preview_mpf:
        badges.append("Preview MPF GainMap")

    return HdrInfo(
        is_float_hdr=is_float_hdr,
        has_profile_gain_table_map=has_pgtm,
        has_opcode_gain_map=has_opcode_gain_map,
        has_aux_gain_map_subifd=has_aux_gain_map,
        has_xmp_hdr_gain_map=has_xmp_hdr,
        has_apple_hdr_tags=has_apple_hdr,
        has_preview_mpf_gain_map=has_preview_mpf,
        summary_badges=tuple(badges),
    )


def _bilinear_sample_grid(
    grid: np.ndarray,
    gv: float,
    gh: float,
) -> np.ndarray:
    """Bilinearly sample a (V, H, C) float32 grid at continuous indices (gv, gh)."""
    pv, ph = grid.shape[:2]
    gv_c = max(0.0, min(float(pv - 1), gv))
    gh_c = max(0.0, min(float(ph - 1), gh))
    v0 = min(pv - 1, int(math.floor(gv_c)))
    h0 = min(ph - 1, int(math.floor(gh_c)))
    v1 = min(pv - 1, v0 + 1)
    h1 = min(ph - 1, h0 + 1)
    fv = gv_c - v0
    fh = gh_c - h0
    top_val = grid[v0, h0] * (1.0 - fh) + grid[v0, h1] * fh
    bot_val = grid[v1, h0] * (1.0 - fh) + grid[v1, h1] * fh
    return top_val * (1.0 - fv) + bot_val * fv


def remap_profile_gain_table_map(
    blob: bytes,
    old_active_area: tuple[int, int, int, int],
    new_slice_rect: tuple[int, int, int, int],
) -> bytes:
    """Remap DNG 1.6 ProfileGainTableMap (tag 52525) to a cropped ActiveArea.

    Resamples the gain table cleanly onto [0.0, 1.0] so MapOriginV/H are always
    strictly non-negative (0.0) for full Adobe Camera Raw / DNG SDK compliance.

    old_active_area: (top, left, bottom, right) in full raw coords.
    new_slice_rect: (x0, y0, x1, y1) in full raw coords.
    """
    # Header: 2*uint32 (8) + 4*float64 (32) + 1*uint32 (4) + 5*float32 (20) = 64 bytes
    if len(blob) < 64:
        return blob

    points_v, points_h = struct.unpack_from(">II", blob, 0)
    spacing_v, spacing_h, origin_v, origin_h = struct.unpack_from(">dddd", blob, 8)
    points_n = struct.unpack_from(">I", blob, 40)[0]
    weights = struct.unpack_from(">5f", blob, 44)

    expected_count = points_v * points_h * points_n
    table_bytes = blob[64:]
    if expected_count <= 0 or len(table_bytes) < expected_count * 4:
        return blob

    orig_grid = np.frombuffer(
        table_bytes[: expected_count * 4],
        dtype=">f4",
    ).astype(np.float32).reshape((points_v, points_h, points_n))

    aa_top, aa_left, aa_bottom, aa_right = old_active_area
    old_w = float(max(1, aa_right - aa_left))
    old_h = float(max(1, aa_bottom - aa_top))

    rx0, ry0, rx1, ry1 = new_slice_rect
    new_w = float(max(1, rx1 - rx0))
    new_h = float(max(1, ry1 - ry0))
    dx = float(rx0 - aa_left)
    dy = float(ry0 - aa_top)

    new_origin_v = 0.0
    new_origin_h = 0.0
    new_spacing_v = (1.0 / (points_v - 1)) if points_v > 1 else 1.0
    new_spacing_h = (1.0 / (points_h - 1)) if points_h > 1 else 1.0

    resampled = np.empty((points_v, points_h, points_n), dtype=np.float32)
    for vi in range(points_v):
        v_new = vi * new_spacing_v if points_v > 1 else 0.5
        v_old = (dy + v_new * new_h) / old_h
        gv = ((v_old - origin_v) / spacing_v) if spacing_v > 0 else 0.0
        for hi in range(points_h):
            u_new = hi * new_spacing_h if points_h > 1 else 0.5
            u_old = (dx + u_new * new_w) / old_w
            gh = ((u_old - origin_h) / spacing_h) if spacing_h > 0 else 0.0
            resampled[vi, hi] = _bilinear_sample_grid(orig_grid, gv, gh)

    header = struct.pack(
        ">IIddddI5f",
        points_v,
        points_h,
        new_spacing_v,
        new_spacing_h,
        new_origin_v,
        new_origin_h,
        points_n,
        *weights,
    )
    return header + resampled.astype(">f4").tobytes()


def _remap_gain_map_opcode(
    params: bytes,
    old_active_area: tuple[int, int, int, int],
    new_slice_rect: tuple[int, int, int, int],
) -> bytes | None:
    """Remap DNG Opcode 9 (GainMap) preserving RowPitch/ColPitch CFA phase & [0, 1] bounds."""
    # Fixed header: 8*uint32 (32) + 2*uint32 (8) + 4*float64 (32) + 1*uint32 (4) = 76 bytes
    if len(params) < 76:
        return params

    (
        top,
        left,
        bottom,
        right,
        plane,
        planes,
        row_pitch,
        col_pitch,
        map_points_v,
        map_points_h,
        map_spacing_v,
        map_spacing_h,
        map_origin_v,
        map_origin_h,
        map_planes,
    ) = struct.unpack_from(">IIIIIIIIIIddddI", params, 0)

    aa_top, aa_left, _, _ = old_active_area
    rx0, ry0, rx1, ry1 = new_slice_rect
    crop_top = ry0 - aa_top
    crop_left = rx0 - aa_left
    crop_bottom = ry1 - aa_top
    crop_right = rx1 - aa_left

    # Preserve exact AreaSpec pitch phase: (row - top) % row_pitch == 0,
    # so per-channel Bayer GainMaps (R/G1/G2/B with pitch 2x2) stay locked to their channel!
    rp = max(1, row_pitch)
    cp = max(1, col_pitch)
    if crop_top > top:
        rem_v = (crop_top - top) % rp
        inter_top = crop_top if rem_v == 0 else crop_top + (rp - rem_v)
    else:
        inter_top = top

    if crop_left > left:
        rem_h = (crop_left - left) % cp
        inter_left = crop_left if rem_h == 0 else crop_left + (cp - rem_h)
    else:
        inter_left = left

    inter_bottom = min(bottom, crop_bottom)
    inter_right = min(right, crop_right)
    if inter_bottom <= inter_top or inter_right <= inter_left:
        return None

    old_rect_h = float(max(1, bottom - top))
    old_rect_w = float(max(1, right - left))
    new_rect_h = float(inter_bottom - inter_top)
    new_rect_w = float(inter_right - inter_left)

    new_top = inter_top - crop_top
    new_left = inter_left - crop_left
    new_bottom = inter_bottom - crop_top
    new_right = inter_right - crop_left

    expected_count = map_points_v * map_points_h * map_planes
    table_bytes = params[76:]
    if expected_count <= 0 or len(table_bytes) < expected_count * 4:
        return params

    orig_grid = np.frombuffer(
        table_bytes[: expected_count * 4],
        dtype=">f4",
    ).astype(np.float32).reshape((map_points_v, map_points_h, map_planes))

    # Resample onto [0.0, 1.0] so MapOriginV/H are always 0.0 (>= 0) for Adobe DNG SDK compliance
    new_origin_v = 0.0
    new_origin_h = 0.0
    new_spacing_v = (1.0 / (map_points_v - 1)) if map_points_v > 1 else 1.0
    new_spacing_h = (1.0 / (map_points_h - 1)) if map_points_h > 1 else 1.0

    resampled = np.empty((map_points_v, map_points_h, map_planes), dtype=np.float32)
    for vi in range(map_points_v):
        v_new = vi * new_spacing_v if map_points_v > 1 else 0.5
        row_old = inter_top + v_new * new_rect_h
        v_old = (row_old - top) / old_rect_h
        gv = ((v_old - map_origin_v) / map_spacing_v) if map_spacing_v > 0 else 0.0
        for hi in range(map_points_h):
            u_new = hi * new_spacing_h if map_points_h > 1 else 0.5
            col_old = inter_left + u_new * new_rect_w
            u_old = (col_old - left) / old_rect_w
            gh = ((u_old - map_origin_h) / map_spacing_h) if map_spacing_h > 0 else 0.0
            resampled[vi, hi] = _bilinear_sample_grid(orig_grid, gv, gh)

    header = struct.pack(
        ">IIIIIIIIIIddddI",
        new_top,
        new_left,
        new_bottom,
        new_right,
        plane,
        planes,
        row_pitch,
        col_pitch,
        map_points_v,
        map_points_h,
        new_spacing_v,
        new_spacing_h,
        new_origin_v,
        new_origin_h,
        map_planes,
    )
    return header + resampled.astype(">f4").tobytes()


def _max_corner_dist(width: float, height: float, cx_px: float, cy_px: float) -> float:
    corners = ((0.0, 0.0), (width, 0.0), (0.0, height), (width, height))
    return max(math.hypot(x - cx_px, y - cy_px) for x, y in corners)


def _remap_fix_vignette_radial_opcode(
    params: bytes,
    old_active_area: tuple[int, int, int, int],
    new_slice_rect: tuple[int, int, int, int],
) -> bytes:
    """Remap DNG Opcode 3 (FixVignetteRadial) optical center & radial coefficients."""
    if len(params) < 56:
        return params

    k0, k1, k2, k3, k4, cx, cy = struct.unpack_from(">7d", params, 0)
    aa_top, aa_left, aa_bottom, aa_right = old_active_area
    old_w = float(max(1, aa_right - aa_left))
    old_h = float(max(1, aa_bottom - aa_top))

    rx0, ry0, rx1, ry1 = new_slice_rect
    new_w = float(max(1, rx1 - rx0))
    new_h = float(max(1, ry1 - ry0))
    dx = float(rx0 - aa_left)
    dy = float(ry0 - aa_top)

    old_cx_px = cx * old_w
    old_cy_px = cy * old_h
    new_cx_px = old_cx_px - dx
    new_cy_px = old_cy_px - dy

    m_old = max(1e-9, _max_corner_dist(old_w, old_h, old_cx_px, old_cy_px))
    m_new = max(1e-9, _max_corner_dist(new_w, new_h, new_cx_px, new_cy_px))
    ratio_sq = (m_new / m_old) ** 2

    new_k = [
        k_val * (ratio_sq ** (idx + 1))
        for idx, k_val in enumerate((k0, k1, k2, k3, k4))
    ]
    new_cx = new_cx_px / new_w
    new_cy = new_cy_px / new_h
    return struct.pack(">7d", *new_k, new_cx, new_cy) + params[56:]


def remap_opcode_list(
    blob: bytes,
    old_active_area: tuple[int, int, int, int],
    new_slice_rect: tuple[int, int, int, int],
) -> tuple[bytes, list[str]]:
    """Remap spatial opcodes inside OpcodeList1/2/3 and return (new_blob, warnings)."""
    opcodes = parse_opcode_list(blob)
    if not opcodes:
        return (blob, [])

    remapped: list[tuple[int, int, int, bytes]] = []
    warnings: list[str] = []
    for opcode_id, dng_ver, flags, params in opcodes:
        if opcode_id == OPCODE_GAIN_MAP:
            updated = _remap_gain_map_opcode(params, old_active_area, new_slice_rect)
            if updated is not None:
                remapped.append((opcode_id, dng_ver, flags, updated))
        elif opcode_id == OPCODE_FIX_VIGNETTE_RADIAL:
            updated = _remap_fix_vignette_radial_opcode(
                params,
                old_active_area,
                new_slice_rect,
            )
            remapped.append((opcode_id, dng_ver, flags, updated))
        elif opcode_id in (
            OPCODE_WARP_RECTILINEAR,
            OPCODE_WARP_FISHEYE,
            OPCODE_WARP_RECTILINEAR_2,
        ):
            warnings.append(
                f"Detected lens warp opcode (ID {opcode_id}); kept verbatim. "
                "Use Metadata mode if exact unwarped optical-center alignment is required."
            )
            remapped.append((opcode_id, dng_ver, flags, params))
        else:
            remapped.append((opcode_id, dng_ver, flags, params))

    return (pack_opcode_list(remapped), warnings)


def strip_xmp_crop_tags(xmp_bytes: bytes) -> bytes:
    """Remove stale Lightroom/ACR crs:Crop* entries while keeping all HDR/XMP tags."""
    try:
        text = xmp_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return xmp_bytes
    cleaned = _CRS_CROP_ATTR_RE.sub("", text)
    cleaned = _CRS_CROP_ELEM_RE.sub("", cleaned)
    return cleaned.encode("utf-8")


_CRS_HDR_ATTR_RE = re.compile(
    r'\s+crs:(?:HDREditMode|HDRMaxValue|SDRBrightness|SDRContrast|SDRClarity|'
    r'SDRHighlights|SDRShadows|SDRWhites|SDRBlend|HasSettings|AlreadyApplied|'
    r'Exposure2012)="[^"]*"',
    re.IGNORECASE,
)


def _format_exposure_ev(exposure: float) -> str:
    clamped = max(-5.0, min(5.0, round(float(exposure), 2)))
    if abs(clamped) < 1e-4:
        return "0.00"
    return f"{clamped:+.2f}"


def apply_xmp_hdr_settings(
    xmp_bytes: bytes | None,
    hdr_mode: str,
    hdr_max_value: str = "+8.00",
    exposure: float = 0.0,
) -> bytes | None:
    """Update or create XMP packet with Adobe Camera Raw HDR & Exposure2012 settings.

    Always strips stale crs:Crop* attributes while preserving existing hdrgm:*,
    apple:*, and other XMP namespaces untouched.
    """
    exp_clamped = max(-5.0, min(5.0, round(float(exposure), 2)))
    has_exposure = abs(exp_clamped) >= 1e-4
    exp_str = _format_exposure_ev(exp_clamped)

    if hdr_mode == "preserve" and not has_exposure:
        return strip_xmp_crop_tags(xmp_bytes) if xmp_bytes is not None else None

    if hdr_mode == "off" and not has_exposure:
        if xmp_bytes is None:
            return None
        cleaned = strip_xmp_crop_tags(xmp_bytes).decode("utf-8", errors="ignore")
        cleaned = re.sub(
            r'crs:HDREditMode="[^"]*"',
            'crs:HDREditMode="0"',
            cleaned,
            flags=re.IGNORECASE,
        )
        return cleaned.encode("utf-8")

    # Build CRS attribute fragment for HDR and/or Exposure2012
    parts = [
        ' crs:Version="16.5"',
        ' crs:ProcessVersion="15.4"',
        f' crs:Exposure2012="{exp_str}"',
    ]
    if hdr_mode == "full":
        parts.extend(
            [
                ' crs:HDREditMode="1"',
                f' crs:HDRMaxValue="{hdr_max_value}"',
                ' crs:SDRBrightness="0"',
                ' crs:SDRContrast="0"',
                ' crs:SDRClarity="0"',
                ' crs:SDRHighlights="0"',
                ' crs:SDRShadows="0"',
                ' crs:SDRWhites="0"',
                ' crs:SDRBlend="0"',
            ]
        )
    elif hdr_mode == "off":
        parts.append(' crs:HDREditMode="0"')

    parts.extend(
        [
            ' crs:HasSettings="True"',
            ' crs:HasCrop="False"',
            ' crs:AlreadyApplied="False"',
        ]
    )
    crs_attrs = "".join(parts)

    if xmp_bytes is None:
        packet = (
            '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="Easy DNG Crop">\n'
            ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '  <rdf:Description rdf:about=""'
            ' xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"'
            f'{crs_attrs}/>\n'
            ' </rdf:RDF>\n'
            '</x:xmpmeta>\n'
            '<?xpacket end="w"?>'
        )
        return packet.encode("utf-8")

    text = strip_xmp_crop_tags(xmp_bytes).decode("utf-8", errors="ignore")
    text = _CRS_HDR_ATTR_RE.sub("", text)
    text = re.sub(r'\s+crs:(?:Version|ProcessVersion)="[^"]*"', "", text)

    match = re.search(r"<rdf:Description\b([^>]*?)(/?)>", text, flags=re.DOTALL)
    if match:
        attrs_existing = match.group(1)
        closing = match.group(2)
        ns_decl = (
            ""
            if "xmlns:crs=" in text
            else ' xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"'
        )
        replacement = f"<rdf:Description{attrs_existing}{ns_decl}{crs_attrs}{closing}>"
        updated = text[: match.start()] + replacement + text[match.end() :]
        return updated.encode("utf-8")

    return apply_xmp_hdr_settings(
        None,
        hdr_mode=hdr_mode,
        hdr_max_value=hdr_max_value,
        exposure=exp_clamped,
    )


def _get_preview_jpeg_span(ifd: TiffIfd, doc: TiffDocument) -> tuple[int, int] | None:
    """Return (file_offset, byte_length) of an embedded JPEG preview without reading it."""
    from .tiff_dng import (
        TAG_COMPRESSION,
        TAG_JPEG_INTERCHANGE_FORMAT,
        TAG_JPEG_INTERCHANGE_LENGTH,
        TAG_STRIP_BYTE_COUNTS,
        TAG_STRIP_OFFSETS,
    )

    j_off = int_list(ifd.get_tag(TAG_JPEG_INTERCHANGE_FORMAT), doc.endian)
    j_len = int_list(ifd.get_tag(TAG_JPEG_INTERCHANGE_LENGTH), doc.endian)
    if j_off and j_len and j_off[0] > 0 and j_len[0] > 0:
        return (j_off[0], j_len[0])

    comp = int_list(ifd.get_tag(TAG_COMPRESSION), doc.endian)
    if comp and comp[0] in (6, 7):
        s_off = int_list(ifd.get_tag(TAG_STRIP_OFFSETS), doc.endian)
        s_cnt = int_list(ifd.get_tag(TAG_STRIP_BYTE_COUNTS), doc.endian)
        if s_off and s_cnt and len(s_off) == 1 and s_cnt[0] > 2:
            return (s_off[0], s_cnt[0])
    return None


def _extract_raw_preview_jpeg_bytes(ifd: TiffIfd, doc: TiffDocument) -> bytes | None:
    if ifd.jpeg_interchange_bytes is not None:
        return ifd.jpeg_interchange_bytes

    span = _get_preview_jpeg_span(ifd, doc)
    if span is None:
        return None
    offset, length = span
    chunk = doc.read_range(offset, length)
    if chunk.startswith(b"\xff\xd8"):
        return chunk
    return None


def _preview_ifd_has_mpf_gainmap(ifd: TiffIfd, doc: TiffDocument) -> bool:
    """Fast MPF GainMap check that avoids reading multi-MB JPEGs when no MPF header exists."""
    if ifd.jpeg_interchange_bytes is not None:
        return _find_mpf_second_jpeg_offset(ifd.jpeg_interchange_bytes) is not None

    span = _get_preview_jpeg_span(ifd, doc)
    if span is None:
        return False
    offset, length = span
    # Small previews (<= 256 KB) can be scanned directly; large previews check header first
    if length <= 262144:
        chunk = doc.read_range(offset, length)
        return chunk.startswith(b"\xff\xd8") and _find_mpf_second_jpeg_offset(chunk) is not None

    head = doc.read_range(offset, 65536)
    if not head.startswith(b"\xff\xd8"):
        return False
    if b"MPF\x00" not in head and b"hdrgm" not in head:
        return False
    full = doc.read_range(offset, length)
    return _find_mpf_second_jpeg_offset(full) is not None


def _find_mpf_second_jpeg_offset(jpeg_bytes: bytes) -> int | None:
    """Locate an appended secondary JPEG (e.g. Ultra HDR / Apple GainMap) inside MPF JPEG."""
    if not jpeg_bytes.startswith(b"\xff\xd8"):
        return None
    # Scan past first EOI marker for a secondary SOI (FFD8FFE0/FFE1/FFE2/FFDB)
    eoi_pos = jpeg_bytes.find(b"\xff\xd9", 2)
    if eoi_pos < 0 or eoi_pos + 6 >= len(jpeg_bytes):
        return None
    next_soi = jpeg_bytes.find(b"\xff\xd8\xff", eoi_pos + 2)
    if next_soi > eoi_pos:
        return next_soi
    return None


def _extract_jpeg_app_segments(jpeg_bytes: bytes) -> list[bytes]:
    """Extract XMP (APP1) and ICC (APP2, non-MPF) segments from a JPEG stream."""
    segments: list[bytes] = []
    if not jpeg_bytes.startswith(b"\xff\xd8"):
        return segments
    pos = 2
    length = len(jpeg_bytes)
    while pos + 4 <= length:
        if jpeg_bytes[pos] != 0xFF:
            break
        marker = jpeg_bytes[pos + 1]
        if marker in (0xDA, 0xD9):  # SOS or EOI
            break
        if marker == 0x00 or 0xD0 <= marker <= 0xD8:
            pos += 2
            continue
        seg_len = struct.unpack_from(">H", jpeg_bytes, pos + 2)[0]
        seg_end = pos + 2 + seg_len
        payload = jpeg_bytes[pos + 4 : seg_end]
        if marker == 0xE1 and (
            payload.startswith(b"http://ns.adobe.com/xap/1.0/\x00")
            or payload.startswith(b"http://ns.adobe.com/xmp/extension/\x00")
        ):
            segments.append(jpeg_bytes[pos:seg_end])
        elif marker == 0xE2 and payload.startswith(b"ICC_PROFILE\x00"):
            segments.append(jpeg_bytes[pos:seg_end])
        pos = seg_end
    return segments


def _inject_jpeg_segments(jpeg_bytes: bytes, segments: list[bytes]) -> bytes:
    """Insert APP segments right after SOI (FFD8) of a freshly encoded JPEG."""
    if not segments or not jpeg_bytes.startswith(b"\xff\xd8"):
        return jpeg_bytes
    return b"\xff\xd8" + b"".join(segments) + jpeg_bytes[2:]


def crop_jpeg_preserving_gainmap(
    jpeg_bytes: bytes,
    source_rect: tuple[int, int, int, int],
    source_size: tuple[int, int],
    quality: int = 92,
) -> tuple[bytes, int, int]:
    """Crop an embedded JPEG preview (and secondary MPF HDR GainMap if present).

    Returns (new_jpeg_bytes, new_width, new_height).
    """
    second_soi = _find_mpf_second_jpeg_offset(jpeg_bytes)
    primary_raw = jpeg_bytes[:second_soi] if second_soi is not None else jpeg_bytes
    gainmap_raw = jpeg_bytes[second_soi:] if second_soi is not None else None

    preserved_segments = _extract_jpeg_app_segments(primary_raw)

    with Image.open(io.BytesIO(primary_raw)) as img:
        img.load()
        orig_w, orig_h = img.size
        tx0, ty0, tx1, ty1 = scale_rect_proportionally(
            source_rect=source_rect,
            source_size=source_size,
            target_size=(orig_w, orig_h),
        )
        cropped = img.crop((tx0, ty0, tx1, ty1))
        if cropped.mode not in ("RGB", "L"):
            cropped = cropped.convert("RGB")
        new_w, new_h = cropped.size
        out_primary_buf = io.BytesIO()
        cropped.save(
            out_primary_buf,
            format="JPEG",
            quality=quality,
            subsampling=0,
        )
        primary_out = _inject_jpeg_segments(
            out_primary_buf.getvalue(),
            preserved_segments,
        )

    if gainmap_raw is None:
        return (primary_out, new_w, new_h)

    try:
        gm_segments = _extract_jpeg_app_segments(gainmap_raw)
        with Image.open(io.BytesIO(gainmap_raw)) as gm_img:
            gm_img.load()
            gm_w, gm_h = gm_img.size
            gx0, gy0, gx1, gy1 = scale_rect_proportionally(
                source_rect=source_rect,
                source_size=source_size,
                target_size=(gm_w, gm_h),
            )
            gm_cropped = gm_img.crop((gx0, gy0, gx1, gy1))
            if gm_cropped.mode not in ("RGB", "L"):
                gm_cropped = gm_cropped.convert("L")
            gm_buf = io.BytesIO()
            gm_cropped.save(gm_buf, format="JPEG", quality=95)
            gainmap_out = _inject_jpeg_segments(gm_buf.getvalue(), gm_segments)

        # Build MPF APP2 segment right after SOI (offset 2 -> TIFF header starts at offset 10)
        tiff_header_pos = 10
        # Fixed MPF payload size: 4 ("MPF\0") + 8 (hdr) + 2 (count=3) + 3*12 (entries)
        # + 4 (next=0) + 32 (2*16 MP entries) = 86 bytes; total APP2 segment = 2 + 2 + 86 = 90 bytes
        mpf_seg_total = 90
        final_primary_len = len(primary_out) + mpf_seg_total
        gainmap_rel_offset = final_primary_len - tiff_header_pos

        mpf_tiff = bytearray()
        mpf_tiff.extend(b"MM")
        mpf_tiff.extend(struct.pack(">HI", 42, 8))
        mpf_tiff.extend(struct.pack(">H", 3))
        # Tag 0xB000 MPFVersion = "0100"
        mpf_tiff.extend(struct.pack(">HHI", 0xB000, 7, 4) + b"0100")
        # Tag 0xB001 NumberOfImages = 2
        mpf_tiff.extend(struct.pack(">HHII", 0xB001, 4, 1, 2))
        # Tag 0xB002 MPEntry (32 bytes at offset 8 + 2 + 36 + 4 = 50)
        mpf_tiff.extend(struct.pack(">HHII", 0xB002, 7, 32, 50))
        # Next IFD = 0
        mpf_tiff.extend(struct.pack(">I", 0))
        # Entry 0: Primary image (attr=0x030000, size=final_primary_len, offset=0)
        mpf_tiff.extend(struct.pack(">IIIHH", 0x030000, final_primary_len, 0, 0, 0))
        # Entry 1: GainMap image (attr=0x000000, size=len(gainmap_out), offset=gainmap_rel_offset)
        mpf_tiff.extend(
            struct.pack(">IIIHH", 0x000000, len(gainmap_out), gainmap_rel_offset, 0, 0)
        )

        mpf_payload = b"MPF\x00" + bytes(mpf_tiff)
        mpf_segment = b"\xff\xe2" + struct.pack(">H", len(mpf_payload) + 2) + mpf_payload
        combined = b"\xff\xd8" + mpf_segment + primary_out[2:] + gainmap_out
        return (combined, new_w, new_h)
    except Exception:
        return (primary_out, new_w, new_h)
