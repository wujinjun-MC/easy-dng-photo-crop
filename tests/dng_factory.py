from __future__ import annotations

import io
import struct
import zlib
from pathlib import Path

import numpy as np
from PIL import Image

from dng_crop.core.hdr_meta import (
    OPCODE_FIX_VIGNETTE_RADIAL,
    OPCODE_GAIN_MAP,
    pack_opcode_list,
)
from dng_crop.core.tiff_dng import (
    TAG_ACTIVE_AREA,
    TAG_AS_SHOT_NEUTRAL,
    TAG_BITS_PER_SAMPLE,
    TAG_BLACK_LEVEL,
    TAG_BLACK_LEVEL_DELTA_H,
    TAG_BLACK_LEVEL_DELTA_V,
    TAG_CFA_PATTERN,
    TAG_CFA_REPEAT_PATTERN_DIM,
    TAG_COMPRESSION,
    TAG_DEFAULT_CROP_ORIGIN,
    TAG_DEFAULT_CROP_SIZE,
    TAG_DNG_BACKWARD_VERSION,
    TAG_DNG_VERSION,
    TAG_EXIF_IFD,
    TAG_IMAGE_LENGTH,
    TAG_IMAGE_WIDTH,
    TAG_MAKER_NOTE,
    TAG_MODEL,
    TAG_NEW_SUBFILE_TYPE,
    TAG_OPCODE_LIST_2,
    TAG_ORIENTATION,
    TAG_PHOTOMETRIC,
    TAG_PLANAR_CONFIG,
    TAG_PREDICTOR,
    TAG_PROFILE_GAIN_TABLE_MAP,
    TAG_ROWS_PER_STRIP,
    TAG_SAMPLE_FORMAT,
    TAG_SAMPLES_PER_PIXEL,
    TAG_SEMANTIC_NAME,
    TAG_WHITE_LEVEL,
    TAG_XMP,
    TYPE_ASCII,
    TYPE_BYTE,
    TYPE_LONG,
    TYPE_RATIONAL,
    TYPE_SHORT,
    TYPE_SRATIONAL,
    TYPE_UNDEFINED,
    TiffDocument,
    TiffIfd,
    serialize_full_dng,
)


def make_jpeg_preview_bytes(
    width: int,
    height: int,
    with_mpf_gainmap: bool = False,
) -> bytes:
    """Create a synthetic RGB gradient JPEG preview (optionally with MPF HDR GainMap)."""
    y_grad = np.linspace(0, 255, height, dtype=np.uint8)[:, None]
    x_grad = np.linspace(0, 255, width, dtype=np.uint8)[None, :]
    rgb = np.zeros((height, width, 3), dtype=np.uint8)
    rgb[..., 0] = x_grad
    rgb[..., 1] = y_grad
    rgb[..., 2] = ((x_grad.astype(np.uint16) + y_grad.astype(np.uint16)) // 2).astype(np.uint8)

    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="JPEG", quality=92)
    primary = buf.getvalue()
    if not with_mpf_gainmap:
        return primary

    gm_w = max(1, width // 2)
    gm_h = max(1, height // 2)
    gm_x = np.linspace(0, 255, gm_w, dtype=np.uint8)[None, :]
    gm_2d = np.broadcast_to(gm_x, (gm_h, gm_w)).copy()
    gm_buf = io.BytesIO()
    Image.fromarray(gm_2d, mode="L").save(gm_buf, format="JPEG", quality=92)
    return primary + gm_buf.getvalue()


def make_profile_gain_table_map(
    points_v: int = 8,
    points_h: int = 10,
    points_n: int = 2,
) -> bytes:
    """Build a valid DNG 1.6 Big-Endian ProfileGainTableMap binary blob."""
    spacing_v = 1.0 / (points_v - 1)
    spacing_h = 1.0 / (points_h - 1)
    origin_v = 0.0
    origin_h = 0.0
    weights = (0.2, 0.5, 0.2, 0.1, 0.0)
    header = struct.pack(
        ">IIddddI5f",
        points_v,
        points_h,
        spacing_v,
        spacing_h,
        origin_v,
        origin_h,
        points_n,
        *weights,
    )
    vals: list[float] = []
    for v in range(points_v):
        for h in range(points_h):
            for n in range(points_n):
                vals.append(1.0 + 0.15 * v + 0.08 * h + 0.5 * n)
    body = struct.pack(f">{len(vals)}f", *vals)
    return header + body


def make_gain_map_opcode_params(
    top: int,
    left: int,
    bottom: int,
    right: int,
    points_v: int = 6,
    points_h: int = 8,
) -> bytes:
    """Build a valid DNG Opcode 9 (GainMap) parameter payload."""
    spacing_v = 1.0 / (points_v - 1)
    spacing_h = 1.0 / (points_h - 1)
    header = struct.pack(
        ">IIIIIIIIIIddddI",
        top,
        left,
        bottom,
        right,
        0,
        3,
        1,
        1,
        points_v,
        points_h,
        spacing_v,
        spacing_h,
        0.0,
        0.0,
        1,
    )
    gains = [1.0 + 0.05 * v + 0.03 * h for v in range(points_v) for h in range(points_h)]
    return header + struct.pack(f">{len(gains)}f", *gains)


def make_vignette_opcode_params(cx: float = 0.5, cy: float = 0.5) -> bytes:
    """Build a valid DNG Opcode 3 (FixVignetteRadial) parameter payload."""
    return struct.pack(">7d", 0.25, -0.08, 0.02, 0.0, 0.0, cx, cy)


def create_bayer_cfa_dng(
    path: Path,
    width: int = 160,
    height: int = 120,
    orientation: int = 1,
    active_margin: int = 4,
    compression: int = 1,
    endian: str = "<",
) -> tuple[Path, np.ndarray]:
    """Generate a standards-compliant 16-bit Bayer RGGB CFA DNG with embedded preview."""
    rng = np.random.default_rng(42)
    raw_arr = rng.integers(512, 16000, size=(height, width), dtype=np.uint16)
    # Encode deterministic spatial ramp so any pixel shift is immediately detectable
    yy, xx = np.indices((height, width), dtype=np.uint16)
    raw_arr = ((xx * 37 + yy * 71) % 15000 + 512).astype(np.uint16)

    raw_bytes = raw_arr.astype(raw_arr.dtype.newbyteorder(endian)).tobytes()
    if compression == 8:
        raw_chunk = zlib.compress(raw_bytes, level=6)
    else:
        raw_chunk = raw_bytes

    aa_top = active_margin
    aa_left = active_margin
    aa_bottom = height - active_margin
    aa_right = width - active_margin
    aa_w = aa_right - aa_left
    aa_h = aa_bottom - aa_top

    raw_ifd = TiffIfd(offset=0, strip_chunks=[raw_chunk])
    raw_ifd.set_tag(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 0, endian)
    raw_ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, width, endian)
    raw_ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, height, endian)
    raw_ifd.set_tag(TAG_BITS_PER_SAMPLE, TYPE_SHORT, 16, endian)
    raw_ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, compression, endian)
    raw_ifd.set_tag(TAG_PHOTOMETRIC, TYPE_SHORT, 32803, endian)  # CFA
    raw_ifd.set_tag(TAG_SAMPLES_PER_PIXEL, TYPE_SHORT, 1, endian)
    raw_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, height, endian)
    raw_ifd.set_tag(TAG_PLANAR_CONFIG, TYPE_SHORT, 1, endian)
    raw_ifd.set_tag(TAG_SAMPLE_FORMAT, TYPE_SHORT, 1, endian)
    raw_ifd.set_tag(TAG_CFA_REPEAT_PATTERN_DIM, TYPE_SHORT, (2, 2), endian)
    raw_ifd.set_tag(TAG_CFA_PATTERN, TYPE_BYTE, (0, 1, 1, 2), endian)  # RGGB
    raw_ifd.set_tag(TAG_BLACK_LEVEL, TYPE_SHORT, 512, endian)
    raw_ifd.set_tag(TAG_WHITE_LEVEL, TYPE_LONG, 16383, endian)
    raw_ifd.set_tag(
        TAG_BLACK_LEVEL_DELTA_H,
        TYPE_SRATIONAL,
        tuple((i, 10) for i in range(aa_w)),
        endian,
    )
    raw_ifd.set_tag(
        TAG_BLACK_LEVEL_DELTA_V,
        TYPE_SRATIONAL,
        tuple((-i, 10) for i in range(aa_h)),
        endian,
    )
    raw_ifd.set_tag(TAG_ACTIVE_AREA, TYPE_LONG, (aa_top, aa_left, aa_bottom, aa_right), endian)
    raw_ifd.set_tag(TAG_DEFAULT_CROP_ORIGIN, TYPE_RATIONAL, ((2, 1), (2, 1)), endian)
    raw_ifd.set_tag(
        TAG_DEFAULT_CROP_SIZE,
        TYPE_RATIONAL,
        ((aa_w - 4, 1), (aa_h - 4, 1)),
        endian,
    )

    prev_jpeg = make_jpeg_preview_bytes(aa_w - 4, aa_h - 4)
    prev_ifd = TiffIfd(offset=0, strip_chunks=[prev_jpeg])
    prev_ifd.set_tag(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, endian)
    prev_ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, aa_w - 4, endian)
    prev_ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, aa_h - 4, endian)
    prev_ifd.set_tag(TAG_BITS_PER_SAMPLE, TYPE_SHORT, (8, 8, 8), endian)
    prev_ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, 7, endian)
    prev_ifd.set_tag(TAG_PHOTOMETRIC, TYPE_SHORT, 6, endian)
    prev_ifd.set_tag(TAG_SAMPLES_PER_PIXEL, TYPE_SHORT, 3, endian)
    prev_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, aa_h - 4, endian)

    exif_ifd = TiffIfd(offset=0)
    exif_ifd.set_tag(TAG_MAKER_NOTE, TYPE_UNDEFINED, b"Apple iOS\x00\x00\x01MM_HDR_TEST", endian)

    ifd0 = TiffIfd(
        offset=0,
        sub_ifds=[raw_ifd, prev_ifd],
        exif_ifd=exif_ifd,
    )
    ifd0.set_tag(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, endian)
    ifd0.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, aa_w - 4, endian)
    ifd0.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, aa_h - 4, endian)
    ifd0.set_tag(TAG_BITS_PER_SAMPLE, TYPE_SHORT, (8, 8, 8), endian)
    ifd0.set_tag(TAG_COMPRESSION, TYPE_SHORT, 7, endian)
    ifd0.set_tag(TAG_PHOTOMETRIC, TYPE_SHORT, 6, endian)
    ifd0.set_tag(TAG_SAMPLES_PER_PIXEL, TYPE_SHORT, 3, endian)
    ifd0.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, aa_h - 4, endian)
    ifd0.strip_chunks = [prev_jpeg]
    ifd0.set_tag(TAG_ORIENTATION, TYPE_SHORT, orientation, endian)
    ifd0.set_tag(TAG_MODEL, TYPE_ASCII, "Synthetic Bayer Camera", endian)
    ifd0.set_tag(TAG_DNG_VERSION, TYPE_BYTE, (1, 6, 0, 0), endian)
    ifd0.set_tag(TAG_DNG_BACKWARD_VERSION, TYPE_BYTE, (1, 4, 0, 0), endian)
    ifd0.set_tag(TAG_AS_SHOT_NEUTRAL, TYPE_RATIONAL, ((500, 1000), (1000, 1000), (650, 1000)), endian)

    doc = TiffDocument(endian=endian, is_bigtiff=False, ifd0=ifd0, raw_file_bytes=b"")
    data = serialize_full_dng(doc)
    path.write_bytes(data)
    return (path, raw_arr)


def create_float_hdr_dng(
    path: Path,
    width: int = 128,
    height: int = 96,
    orientation: int = 1,
    include_hdr_meta: bool = True,
) -> tuple[Path, np.ndarray]:
    """Generate a 32-bit IEEE Float Linear HDR DNG with luminance > 1.0 + HDR metadata."""
    endian = "<"
    yy, xx = np.indices((height, width), dtype=np.float32)
    # HDR luminance ranging from 0.02 up to 12.5 stops of linear brightness!
    hdr_arr = np.zeros((height, width, 3), dtype=np.float32)
    hdr_arr[..., 0] = 0.05 + (xx / width) * 12.0
    hdr_arr[..., 1] = 0.02 + (yy / height) * 8.5
    hdr_arr[..., 2] = 0.10 + ((xx + yy) / (width + height)) * 6.25

    raw_chunk = zlib.compress(hdr_arr.astype("<f4").tobytes(), level=6)

    raw_ifd = TiffIfd(offset=0, strip_chunks=[raw_chunk])
    raw_ifd.set_tag(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 0, endian)
    raw_ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, width, endian)
    raw_ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, height, endian)
    raw_ifd.set_tag(TAG_BITS_PER_SAMPLE, TYPE_SHORT, (32, 32, 32), endian)
    raw_ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, 8, endian)  # Deflate
    raw_ifd.set_tag(TAG_PREDICTOR, TYPE_SHORT, 1, endian)
    raw_ifd.set_tag(TAG_PHOTOMETRIC, TYPE_SHORT, 34892, endian)  # LinearRaw
    raw_ifd.set_tag(TAG_SAMPLES_PER_PIXEL, TYPE_SHORT, 3, endian)
    raw_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, height, endian)
    raw_ifd.set_tag(TAG_PLANAR_CONFIG, TYPE_SHORT, 1, endian)
    raw_ifd.set_tag(TAG_SAMPLE_FORMAT, TYPE_SHORT, (3, 3, 3), endian)  # IEEE Float
    raw_ifd.set_tag(TAG_ACTIVE_AREA, TYPE_LONG, (0, 0, height, width), endian)
    raw_ifd.set_tag(TAG_DEFAULT_CROP_ORIGIN, TYPE_RATIONAL, ((0, 1), (0, 1)), endian)
    raw_ifd.set_tag(TAG_DEFAULT_CROP_SIZE, TYPE_RATIONAL, ((width, 1), (height, 1)), endian)

    sub_ifds = [raw_ifd]

    if include_hdr_meta:
        pgtm = make_profile_gain_table_map(points_v=8, points_h=10, points_n=2)
        raw_ifd.set_tag(TAG_PROFILE_GAIN_TABLE_MAP, TYPE_UNDEFINED, pgtm, endian)

        op_blob = pack_opcode_list(
            [
                (
                    OPCODE_GAIN_MAP,
                    0x01030000,
                    0,
                    make_gain_map_opcode_params(0, 0, height, width),
                ),
                (
                    OPCODE_FIX_VIGNETTE_RADIAL,
                    0x01030000,
                    0,
                    make_vignette_opcode_params(0.5, 0.5),
                ),
            ]
        )
        raw_ifd.set_tag(TAG_OPCODE_LIST_2, TYPE_UNDEFINED, op_blob, endian)

        # Auxiliary HDR GainMap SubIFD (half-res uint16)
        gm_h, gm_w = height // 2, width // 2
        gm_y, gm_x = np.indices((gm_h, gm_w), dtype=np.uint16)
        gm_arr = ((gm_x * 400 + gm_y * 300) % 65000).astype(np.uint16)
        aux_ifd = TiffIfd(
            offset=0,
            strip_chunks=[zlib.compress(gm_arr.astype("<u2").tobytes(), level=6)],
        )
        aux_ifd.set_tag(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 0x10001, endian)
        aux_ifd.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, gm_w, endian)
        aux_ifd.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, gm_h, endian)
        aux_ifd.set_tag(TAG_BITS_PER_SAMPLE, TYPE_SHORT, 16, endian)
        aux_ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, 8, endian)
        aux_ifd.set_tag(TAG_PHOTOMETRIC, TYPE_SHORT, 1, endian)
        aux_ifd.set_tag(TAG_SAMPLES_PER_PIXEL, TYPE_SHORT, 1, endian)
        aux_ifd.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, gm_h, endian)
        aux_ifd.set_tag(
            TAG_SEMANTIC_NAME,
            TYPE_ASCII,
            "urn:com:apple:photo:2020:aux:hdrgainmap",
            endian,
        )
        sub_ifds.append(aux_ifd)

    prev_jpeg = make_jpeg_preview_bytes(width, height, with_mpf_gainmap=include_hdr_meta)
    ifd0 = TiffIfd(offset=0, sub_ifds=sub_ifds, strip_chunks=[prev_jpeg])
    ifd0.set_tag(TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, endian)
    ifd0.set_tag(TAG_IMAGE_WIDTH, TYPE_LONG, width, endian)
    ifd0.set_tag(TAG_IMAGE_LENGTH, TYPE_LONG, height, endian)
    ifd0.set_tag(TAG_BITS_PER_SAMPLE, TYPE_SHORT, (8, 8, 8), endian)
    ifd0.set_tag(TAG_COMPRESSION, TYPE_SHORT, 7, endian)
    ifd0.set_tag(TAG_PHOTOMETRIC, TYPE_SHORT, 6, endian)
    ifd0.set_tag(TAG_SAMPLES_PER_PIXEL, TYPE_SHORT, 3, endian)
    ifd0.set_tag(TAG_ROWS_PER_STRIP, TYPE_LONG, height, endian)
    ifd0.set_tag(TAG_ORIENTATION, TYPE_SHORT, orientation, endian)
    ifd0.set_tag(TAG_MODEL, TYPE_ASCII, "Synthetic Float HDR Camera", endian)
    ifd0.set_tag(TAG_DNG_VERSION, TYPE_BYTE, (1, 6, 0, 0), endian)
    ifd0.set_tag(TAG_DNG_BACKWARD_VERSION, TYPE_BYTE, (1, 4, 0, 0), endian)

    if include_hdr_meta:
        xmp = (
            b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            b'<rdf:Description xmlns:hdrgm="http://ns.adobe.com/hdr-gain-map/1.0/" '
            b'xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" '
            b'hdrgm:Version="1.0" hdrgm:GainMapMax="3.5" crs:HasCrop="True" crs:CropTop="0.1"/>'
            b"</rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>"
        )
        ifd0.set_tag(TAG_XMP, TYPE_BYTE, xmp, endian)

    doc = TiffDocument(endian=endian, is_bigtiff=False, ifd0=ifd0, raw_file_bytes=b"")
    path.write_bytes(serialize_full_dng(doc))
    return (path, hdr_arr)
