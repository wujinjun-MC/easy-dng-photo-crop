from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

# Standard TIFF / DNG tag IDs
TAG_NEW_SUBFILE_TYPE = 254
TAG_IMAGE_WIDTH = 256
TAG_IMAGE_LENGTH = 257
TAG_BITS_PER_SAMPLE = 258
TAG_COMPRESSION = 259
TAG_PHOTOMETRIC = 262
TAG_MAKE = 271
TAG_MODEL = 272
TAG_STRIP_OFFSETS = 273
TAG_ORIENTATION = 274
TAG_SAMPLES_PER_PIXEL = 277
TAG_ROWS_PER_STRIP = 278
TAG_STRIP_BYTE_COUNTS = 279
TAG_PLANAR_CONFIG = 284
TAG_PREDICTOR = 317
TAG_TILE_WIDTH = 322
TAG_TILE_LENGTH = 323
TAG_TILE_OFFSETS = 324
TAG_TILE_BYTE_COUNTS = 325
TAG_SUB_IFDS = 330
TAG_SAMPLE_FORMAT = 339
TAG_JPEG_INTERCHANGE_FORMAT = 513
TAG_JPEG_INTERCHANGE_LENGTH = 514
TAG_XMP = 700
TAG_CFA_REPEAT_PATTERN_DIM = 33421
TAG_CFA_PATTERN = 33422
TAG_EXIF_IFD = 34665
TAG_GPS_IFD = 34853
TAG_MAKER_NOTE = 37500
TAG_INTEROP_IFD = 40965
TAG_DNG_VERSION = 50706
TAG_DNG_BACKWARD_VERSION = 50707
TAG_BLACK_LEVEL_REPEAT_DIM = 50713
TAG_BLACK_LEVEL = 50714
TAG_BLACK_LEVEL_DELTA_H = 50715
TAG_BLACK_LEVEL_DELTA_V = 50716
TAG_WHITE_LEVEL = 50717
TAG_DEFAULT_SCALE = 50718
TAG_DEFAULT_CROP_ORIGIN = 50719
TAG_DEFAULT_CROP_SIZE = 50720
TAG_AS_SHOT_NEUTRAL = 50728
TAG_BASELINE_EXPOSURE = 50730
TAG_ACTIVE_AREA = 50829
TAG_MASKED_AREAS = 50830
TAG_PREVIEW_APP_NAME = 50966
TAG_PREVIEW_APP_VERSION = 50967
TAG_PREVIEW_COLOR_SPACE = 50970
TAG_PREVIEW_DATE_TIME = 50971
TAG_RAW_IMAGE_DIGEST = 50972
TAG_OPCODE_LIST_1 = 51008
TAG_OPCODE_LIST_2 = 51009
TAG_OPCODE_LIST_3 = 51022
TAG_NEW_RAW_IMAGE_DIGEST = 51111
TAG_CACHE_VERSION = 51114
TAG_DEFAULT_USER_CROP = 51125
TAG_PROFILE_GAIN_TABLE_MAP = 52525
TAG_SEMANTIC_NAME = 52529

# TIFF field type definitions: type_id -> (struct_char_or_special, byte_size)
TYPE_BYTE = 1
TYPE_ASCII = 2
TYPE_SHORT = 3
TYPE_LONG = 4
TYPE_RATIONAL = 5
TYPE_SBYTE = 6
TYPE_UNDEFINED = 7
TYPE_SSHORT = 8
TYPE_SLONG = 9
TYPE_SRATIONAL = 10
TYPE_FLOAT = 11
TYPE_DOUBLE = 12
TYPE_IFD = 13
TYPE_LONG8 = 16
TYPE_SLONG8 = 17
TYPE_IFD8 = 18

TYPE_SIZES: dict[int, int] = {
    TYPE_BYTE: 1,
    TYPE_ASCII: 1,
    TYPE_SHORT: 2,
    TYPE_LONG: 4,
    TYPE_RATIONAL: 8,
    TYPE_SBYTE: 1,
    TYPE_UNDEFINED: 1,
    TYPE_SSHORT: 2,
    TYPE_SLONG: 4,
    TYPE_SRATIONAL: 8,
    TYPE_FLOAT: 4,
    TYPE_DOUBLE: 8,
    TYPE_IFD: 4,
    TYPE_LONG8: 8,
    TYPE_SLONG8: 8,
    TYPE_IFD8: 8,
}

_SIMPLE_STRUCT_FMT: dict[int, str] = {
    TYPE_BYTE: "B",
    TYPE_SBYTE: "b",
    TYPE_SHORT: "H",
    TYPE_SSHORT: "h",
    TYPE_LONG: "I",
    TYPE_SLONG: "i",
    TYPE_FLOAT: "f",
    TYPE_DOUBLE: "d",
    TYPE_IFD: "I",
    TYPE_LONG8: "Q",
    TYPE_SLONG8: "q",
    TYPE_IFD8: "Q",
}

POINTER_TAG_IDS = {
    TAG_SUB_IFDS,
    TAG_EXIF_IFD,
    TAG_GPS_IFD,
    TAG_INTEROP_IFD,
}


def decode_tag_values(
    tag_type: int,
    count: int,
    raw_bytes: bytes,
    endian: str,
) -> Any:
    """Decode raw TIFF tag bytes into Python values."""
    if tag_type in (TYPE_ASCII, TYPE_UNDEFINED):
        return raw_bytes
    if tag_type in _SIMPLE_STRUCT_FMT:
        fmt = f"{endian}{count}{_SIMPLE_STRUCT_FMT[tag_type]}"
        vals = struct.unpack(fmt, raw_bytes)
        return vals[0] if count == 1 else vals
    if tag_type == TYPE_RATIONAL:
        vals = struct.unpack(f"{endian}{count * 2}I", raw_bytes)
        pairs = tuple((vals[i], vals[i + 1]) for i in range(0, len(vals), 2))
        return pairs[0] if count == 1 else pairs
    if tag_type == TYPE_SRATIONAL:
        vals = struct.unpack(f"{endian}{count * 2}i", raw_bytes)
        pairs = tuple((vals[i], vals[i + 1]) for i in range(0, len(vals), 2))
        return pairs[0] if count == 1 else pairs
    return raw_bytes


def encode_tag_values(
    tag_type: int,
    values: Any,
    endian: str,
) -> tuple[int, bytes]:
    """Encode Python values into (count, raw_bytes) for a TIFF tag."""
    if tag_type in (TYPE_ASCII, TYPE_UNDEFINED):
        if isinstance(values, str):
            data = values.encode("utf-8") + b"\x00"
        else:
            data = bytes(values)
        return (len(data), data)

    if tag_type in _SIMPLE_STRUCT_FMT:
        if isinstance(values, (int, float)):
            seq = (values,)
        else:
            seq = tuple(values)
        fmt = f"{endian}{len(seq)}{_SIMPLE_STRUCT_FMT[tag_type]}"
        return (len(seq), struct.pack(fmt, *seq))

    if tag_type in (TYPE_RATIONAL, TYPE_SRATIONAL):
        code = "I" if tag_type == TYPE_RATIONAL else "i"
        if (
            isinstance(values, tuple)
            and len(values) == 2
            and isinstance(values[0], int)
        ):
            pairs = (values,)
        else:
            pairs = tuple(values)
        flat: list[int] = []
        for num, den in pairs:
            flat.append(int(num))
            flat.append(int(den))
        return (len(pairs), struct.pack(f"{endian}{len(flat)}{code}", *flat))

    raise ValueError(f"Unsupported TIFF tag type: {tag_type}")


def numeric_list(tag: TiffTag | None, endian: str) -> list[float]:
    """Convert any integer/rational/float TIFF tag to a flat list of floats."""
    if tag is None:
        return []
    val = decode_tag_values(tag.tag_type, tag.count, tag.raw_bytes, endian)
    if tag.tag_type in (TYPE_RATIONAL, TYPE_SRATIONAL):
        pairs = [val] if tag.count == 1 else list(val)
        return [
            (num / den if den != 0 else 0.0)
            for num, den in pairs
        ]
    if isinstance(val, (int, float)):
        return [float(val)]
    if isinstance(val, (tuple, list)):
        return [float(v) for v in val]
    return []


def int_list(tag: TiffTag | None, endian: str) -> list[int]:
    """Convert an integer/rational TIFF tag to a list of ints."""
    return [int(round(v)) for v in numeric_list(tag, endian)]


def ascii_string(tag: TiffTag | None) -> str | None:
    """Decode ASCII/UTF-8 TIFF tag stripping trailing null bytes."""
    if tag is None:
        return None
    try:
        return tag.raw_bytes.rstrip(b"\x00").decode("utf-8", errors="replace").strip()
    except Exception:
        return None


@dataclass
class TiffTag:
    """A single TIFF IFD tag entry with preserved raw representation."""

    tag_id: int
    tag_type: int
    count: int
    raw_bytes: bytes
    orig_value_offset: int = 0
    is_inline: bool = False


@dataclass
class TiffIfd:
    """Parsed TIFF IFD with child IFDs and optional image payload chunks."""

    offset: int
    tags: dict[int, TiffTag] = field(default_factory=dict)
    sub_ifds: list[TiffIfd] = field(default_factory=list)
    exif_ifd: TiffIfd | None = None
    gps_ifd: TiffIfd | None = None
    interop_ifd: TiffIfd | None = None
    next_ifd: TiffIfd | None = None
    strip_chunks: list[bytes] | None = None
    tile_chunks: list[bytes] | None = None
    jpeg_interchange_bytes: bytes | None = None
    dirty: bool = False

    def get_tag(self, tag_id: int) -> TiffTag | None:
        return self.tags.get(tag_id)

    def set_tag(
        self,
        tag_id: int,
        tag_type: int,
        values: Any,
        endian: str,
    ) -> None:
        count, raw_bytes = encode_tag_values(tag_type, values, endian)
        self.tags[tag_id] = TiffTag(
            tag_id=tag_id,
            tag_type=tag_type,
            count=count,
            raw_bytes=raw_bytes,
        )
        self.dirty = True

    def remove_tag(self, tag_id: int) -> bool:
        if tag_id in self.tags:
            del self.tags[tag_id]
            self.dirty = True
            return True
        return False

    def all_ifds(self) -> list[TiffIfd]:
        """Return all IFDs reachable from this IFD (excluding Exif/GPS/Interop)."""
        out: list[TiffIfd] = [self]
        for sub in self.sub_ifds:
            out.extend(sub.all_ifds())
        if self.next_ifd is not None:
            out.extend(self.next_ifd.all_ifds())
        return out


@dataclass
class TiffDocument:
    """Parsed TIFF/DNG document tree."""

    endian: str
    is_bigtiff: bool
    ifd0: TiffIfd
    raw_file_bytes: bytes = b""
    source_path: Path | None = None
    file_size: int = 0

    def read_range(self, offset: int, length: int) -> bytes:
        """Read a byte slice from raw_file_bytes if loaded, else directly from source_path."""
        if offset < 0 or length <= 0:
            return b""
        if self.raw_file_bytes:
            return self.raw_file_bytes[offset : offset + length]
        if self.source_path is None:
            return b""
        with self.source_path.open("rb") as fp:
            fp.seek(offset)
            return fp.read(length)

    def get_raw_file_bytes(self) -> bytes:
        """Return full source DNG bytes, lazily reading from disk only when required."""
        if self.raw_file_bytes:
            return self.raw_file_bytes
        if self.source_path is not None:
            self.raw_file_bytes = self.source_path.read_bytes()
            self.file_size = len(self.raw_file_bytes)
        return self.raw_file_bytes

    def all_image_ifds(self) -> list[TiffIfd]:
        return self.ifd0.all_ifds()

    def find_raw_ifd(self) -> TiffIfd:
        """Locate the full-resolution RAW image IFD (NewSubfileType == 0)."""
        candidates: list[tuple[int, int, TiffIfd]] = []
        for idx, ifd in enumerate(self.all_image_ifds()):
            width_list = int_list(ifd.get_tag(TAG_IMAGE_WIDTH), self.endian)
            height_list = int_list(ifd.get_tag(TAG_IMAGE_LENGTH), self.endian)
            if not width_list or not height_list:
                continue
            subfile_list = int_list(ifd.get_tag(TAG_NEW_SUBFILE_TYPE), self.endian)
            subfile_type = subfile_list[0] if subfile_list else 0
            area = width_list[0] * height_list[0]
            if subfile_type == 0:
                candidates.append((area, -idx, ifd))

        if candidates:
            candidates.sort(reverse=True)
            return candidates[0][2]

        # Fallback: largest image IFD
        largest: tuple[int, TiffIfd] | None = None
        for ifd in self.all_image_ifds():
            width_list = int_list(ifd.get_tag(TAG_IMAGE_WIDTH), self.endian)
            height_list = int_list(ifd.get_tag(TAG_IMAGE_LENGTH), self.endian)
            if width_list and height_list:
                area = width_list[0] * height_list[0]
                if largest is None or area > largest[0]:
                    largest = (area, ifd)
        if largest is not None:
            return largest[1]
        return self.ifd0

    def find_preview_ifds(self) -> list[TiffIfd]:
        """Locate embedded reduced-resolution preview/thumbnail IFDs."""
        raw_ifd = self.find_raw_ifd()
        previews: list[TiffIfd] = []
        for ifd in self.all_image_ifds():
            if ifd is raw_ifd:
                continue
            subfile_list = int_list(ifd.get_tag(TAG_NEW_SUBFILE_TYPE), self.endian)
            subfile_type = subfile_list[0] if subfile_list else 0
            # Bit 0 (1) = reduced resolution preview; exclude auxiliary (0x10000)
            if (subfile_type & 0x10000) != 0:
                continue
            if (
                subfile_type in (1, 0)
                and (
                    ifd.get_tag(TAG_STRIP_OFFSETS) is not None
                    or ifd.get_tag(TAG_TILE_OFFSETS) is not None
                    or ifd.get_tag(TAG_JPEG_INTERCHANGE_FORMAT) is not None
                )
            ):
                previews.append(ifd)
        return previews

    def find_aux_gainmap_ifds(self) -> list[TiffIfd]:
        """Locate auxiliary HDR GainMap SubIFDs (NewSubfileType == 0x10001 / SemanticName)."""
        raw_ifd = self.find_raw_ifd()
        aux_list: list[TiffIfd] = []
        for ifd in self.all_image_ifds():
            if ifd is raw_ifd:
                continue
            subfile_list = int_list(ifd.get_tag(TAG_NEW_SUBFILE_TYPE), self.endian)
            subfile_type = subfile_list[0] if subfile_list else 0
            semantic = (ascii_string(ifd.get_tag(TAG_SEMANTIC_NAME)) or "").lower()
            if (subfile_type & 0x10000) != 0 or "gainmap" in semantic or "hdr" in semantic:
                aux_list.append(ifd)
        return aux_list


def _read_ifd(
    data: bytes,
    offset: int,
    endian: str,
    is_bigtiff: bool,
    visited: set[int],
    load_payloads: bool,
) -> TiffIfd | None:
    if offset <= 0 or offset >= len(data) or offset in visited:
        return None
    visited.add(offset)

    if is_bigtiff:
        if offset + 8 > len(data):
            return None
        num_entries = struct.unpack_from(f"{endian}Q", data, offset)[0]
        pos = offset + 8
        entry_size = 20
        inline_limit = 8
        offset_fmt = f"{endian}Q"
    else:
        if offset + 2 > len(data):
            return None
        num_entries = struct.unpack_from(f"{endian}H", data, offset)[0]
        pos = offset + 2
        entry_size = 12
        inline_limit = 4
        offset_fmt = f"{endian}I"

    ifd = TiffIfd(offset=offset)
    for _ in range(num_entries):
        if pos + entry_size > len(data):
            break
        if is_bigtiff:
            tag_id, tag_type, count = struct.unpack_from(f"{endian}HHQ", data, pos)
            val_field = data[pos + 12 : pos + 20]
        else:
            tag_id, tag_type, count = struct.unpack_from(f"{endian}HHI", data, pos)
            val_field = data[pos + 8 : pos + 12]
        pos += entry_size

        type_size = TYPE_SIZES.get(tag_type, 1)
        total_bytes = count * type_size
        if total_bytes <= inline_limit:
            raw_bytes = val_field[:total_bytes]
            orig_val_offset = 0
            is_inline = True
        else:
            orig_val_offset = struct.unpack(offset_fmt, val_field)[0]
            if orig_val_offset + total_bytes > len(data):
                raw_bytes = data[orig_val_offset:]
            else:
                raw_bytes = data[orig_val_offset : orig_val_offset + total_bytes]
            is_inline = False

        ifd.tags[tag_id] = TiffTag(
            tag_id=tag_id,
            tag_type=tag_type,
            count=count,
            raw_bytes=raw_bytes,
            orig_value_offset=orig_val_offset,
            is_inline=is_inline,
        )

    # Read next IFD offset
    next_size = 8 if is_bigtiff else 4
    if pos + next_size <= len(data):
        next_offset = struct.unpack_from(offset_fmt, data, pos)[0]
        if next_offset > 0:
            ifd.next_ifd = _read_ifd(
                data=data,
                offset=next_offset,
                endian=endian,
                is_bigtiff=is_bigtiff,
                visited=visited,
                load_payloads=load_payloads,
            )

    # Parse child IFD pointers
    sub_tag = ifd.get_tag(TAG_SUB_IFDS)
    if sub_tag is not None:
        for sub_off in int_list(sub_tag, endian):
            child = _read_ifd(
                data=data,
                offset=sub_off,
                endian=endian,
                is_bigtiff=is_bigtiff,
                visited=visited,
                load_payloads=load_payloads,
            )
            if child is not None:
                ifd.sub_ifds.append(child)

    exif_tag = ifd.get_tag(TAG_EXIF_IFD)
    if exif_tag is not None:
        offs = int_list(exif_tag, endian)
        if offs:
            ifd.exif_ifd = _read_ifd(
                data=data,
                offset=offs[0],
                endian=endian,
                is_bigtiff=is_bigtiff,
                visited=visited,
                load_payloads=load_payloads,
            )

    gps_tag = ifd.get_tag(TAG_GPS_IFD)
    if gps_tag is not None:
        offs = int_list(gps_tag, endian)
        if offs:
            ifd.gps_ifd = _read_ifd(
                data=data,
                offset=offs[0],
                endian=endian,
                is_bigtiff=is_bigtiff,
                visited=visited,
                load_payloads=load_payloads,
            )

    interop_tag = ifd.get_tag(TAG_INTEROP_IFD)
    if interop_tag is not None:
        offs = int_list(interop_tag, endian)
        if offs:
            ifd.interop_ifd = _read_ifd(
                data=data,
                offset=offs[0],
                endian=endian,
                is_bigtiff=is_bigtiff,
                visited=visited,
                load_payloads=load_payloads,
            )

    if load_payloads:
        _extract_ifd_payloads(ifd, data, endian)

    return ifd


def _extract_ifd_payloads(ifd: TiffIfd, data: bytes, endian: str) -> None:
    strip_offs = int_list(ifd.get_tag(TAG_STRIP_OFFSETS), endian)
    strip_cnts = int_list(ifd.get_tag(TAG_STRIP_BYTE_COUNTS), endian)
    if strip_offs and strip_cnts and len(strip_offs) == len(strip_cnts):
        ifd.strip_chunks = [
            data[off : off + cnt]
            for off, cnt in zip(strip_offs, strip_cnts)
        ]

    tile_offs = int_list(ifd.get_tag(TAG_TILE_OFFSETS), endian)
    tile_cnts = int_list(ifd.get_tag(TAG_TILE_BYTE_COUNTS), endian)
    if tile_offs and tile_cnts and len(tile_offs) == len(tile_cnts):
        ifd.tile_chunks = [
            data[off : off + cnt]
            for off, cnt in zip(tile_offs, tile_cnts)
        ]

    jpeg_off = int_list(ifd.get_tag(TAG_JPEG_INTERCHANGE_FORMAT), endian)
    jpeg_len = int_list(ifd.get_tag(TAG_JPEG_INTERCHANGE_LENGTH), endian)
    if jpeg_off and jpeg_len and jpeg_off[0] > 0 and jpeg_len[0] > 0:
        ifd.jpeg_interchange_bytes = data[jpeg_off[0] : jpeg_off[0] + jpeg_len[0]]


def _read_ifd_from_file(
    fp: BinaryIO,
    file_size: int,
    offset: int,
    endian: str,
    is_bigtiff: bool,
    visited: set[int],
) -> TiffIfd | None:
    """Seek-based IFD parser that reads only metadata tables & tag values (never raw payloads)."""
    if offset <= 0 or offset >= file_size or offset in visited:
        return None
    visited.add(offset)

    if is_bigtiff:
        if offset + 8 > file_size:
            return None
        fp.seek(offset)
        cnt_bytes = fp.read(8)
        if len(cnt_bytes) < 8:
            return None
        num_entries = struct.unpack_from(f"{endian}Q", cnt_bytes, 0)[0]
        entry_size = 20
        inline_limit = 8
        offset_fmt = f"{endian}Q"
        next_size = 8
    else:
        if offset + 2 > file_size:
            return None
        fp.seek(offset)
        cnt_bytes = fp.read(2)
        if len(cnt_bytes) < 2:
            return None
        num_entries = struct.unpack_from(f"{endian}H", cnt_bytes, 0)[0]
        entry_size = 12
        inline_limit = 4
        offset_fmt = f"{endian}I"
        next_size = 4

    table_bytes_len = num_entries * entry_size + next_size
    table_buf = fp.read(table_bytes_len)

    ifd = TiffIfd(offset=offset)
    out_of_line: list[tuple[int, int, int, int, int]] = []  # (orig_off, total_bytes, tag_id, tag_type, count)
    pos = 0
    for _ in range(num_entries):
        if pos + entry_size > len(table_buf):
            break
        if is_bigtiff:
            tag_id, tag_type, count = struct.unpack_from(f"{endian}HHQ", table_buf, pos)
            val_field = table_buf[pos + 12 : pos + 20]
        else:
            tag_id, tag_type, count = struct.unpack_from(f"{endian}HHI", table_buf, pos)
            val_field = table_buf[pos + 8 : pos + 12]
        pos += entry_size

        type_size = TYPE_SIZES.get(tag_type, 1)
        total_bytes = count * type_size
        if total_bytes <= inline_limit:
            ifd.tags[tag_id] = TiffTag(
                tag_id=tag_id,
                tag_type=tag_type,
                count=count,
                raw_bytes=val_field[:total_bytes],
                orig_value_offset=0,
                is_inline=True,
            )
        else:
            orig_val_offset = struct.unpack(offset_fmt, val_field)[0]
            out_of_line.append((orig_val_offset, total_bytes, tag_id, tag_type, count))

    next_offset = 0
    if pos + next_size <= len(table_buf):
        next_offset = struct.unpack_from(offset_fmt, table_buf, pos)[0]

    # Sort out-of-line tag reads by ascending file offset to minimize HDD head seeks
    out_of_line.sort(key=lambda item: item[0])
    for orig_val_offset, total_bytes, tag_id, tag_type, count in out_of_line:
        if orig_val_offset >= file_size:
            raw_bytes = b""
        else:
            read_len = min(total_bytes, file_size - orig_val_offset)
            fp.seek(orig_val_offset)
            raw_bytes = fp.read(read_len)
        ifd.tags[tag_id] = TiffTag(
            tag_id=tag_id,
            tag_type=tag_type,
            count=count,
            raw_bytes=raw_bytes,
            orig_value_offset=orig_val_offset,
            is_inline=False,
        )

    if next_offset > 0:
        ifd.next_ifd = _read_ifd_from_file(
            fp=fp,
            file_size=file_size,
            offset=next_offset,
            endian=endian,
            is_bigtiff=is_bigtiff,
            visited=visited,
        )

    sub_tag = ifd.get_tag(TAG_SUB_IFDS)
    if sub_tag is not None:
        for sub_off in int_list(sub_tag, endian):
            child = _read_ifd_from_file(
                fp=fp,
                file_size=file_size,
                offset=sub_off,
                endian=endian,
                is_bigtiff=is_bigtiff,
                visited=visited,
            )
            if child is not None:
                ifd.sub_ifds.append(child)

    exif_tag = ifd.get_tag(TAG_EXIF_IFD)
    if exif_tag is not None:
        offs = int_list(exif_tag, endian)
        if offs:
            ifd.exif_ifd = _read_ifd_from_file(
                fp=fp,
                file_size=file_size,
                offset=offs[0],
                endian=endian,
                is_bigtiff=is_bigtiff,
                visited=visited,
            )

    gps_tag = ifd.get_tag(TAG_GPS_IFD)
    if gps_tag is not None:
        offs = int_list(gps_tag, endian)
        if offs:
            ifd.gps_ifd = _read_ifd_from_file(
                fp=fp,
                file_size=file_size,
                offset=offs[0],
                endian=endian,
                is_bigtiff=is_bigtiff,
                visited=visited,
            )

    interop_tag = ifd.get_tag(TAG_INTEROP_IFD)
    if interop_tag is not None:
        offs = int_list(interop_tag, endian)
        if offs:
            ifd.interop_ifd = _read_ifd_from_file(
                fp=fp,
                file_size=file_size,
                offset=offs[0],
                endian=endian,
                is_bigtiff=is_bigtiff,
                visited=visited,
            )

    return ifd


def parse_dng(path: Path, load_payloads: bool = False) -> TiffDocument:
    """Parse a TIFF/DNG file into a structured TiffDocument.

    When load_payloads=False (default), uses seek-based header parsing so huge
    20-100 MB RAW files are inspected in <1 ms without reading image payloads.
    """
    file_path = Path(path)

    if not load_payloads:
        with file_path.open("rb", buffering=131072) as fp:
            file_size = os.fstat(fp.fileno()).st_size
            if file_size < 8:
                raise ValueError(f"File too small to be a valid TIFF/DNG: {path}")
            header = fp.read(16)
            bom = header[:2]
            if bom == b"II":
                endian = "<"
            elif bom == b"MM":
                endian = ">"
            else:
                raise ValueError(f"Invalid TIFF byte-order mark in {path}: {bom!r}")

            version = struct.unpack_from(f"{endian}H", header, 2)[0]
            if version == 42:
                is_bigtiff = False
                first_offset = struct.unpack_from(f"{endian}I", header, 4)[0]
            elif version == 43:
                is_bigtiff = True
                if len(header) < 16:
                    raise ValueError(f"Truncated BigTIFF header in {path}")
                first_offset = struct.unpack_from(f"{endian}Q", header, 8)[0]
            else:
                raise ValueError(f"Unsupported TIFF version {version} in {path}")

            visited: set[int] = set()
            ifd0 = _read_ifd_from_file(
                fp=fp,
                file_size=file_size,
                offset=first_offset,
                endian=endian,
                is_bigtiff=is_bigtiff,
                visited=visited,
            )
            if ifd0 is None:
                raise ValueError(f"Could not read IFD0 from {path}")

            return TiffDocument(
                endian=endian,
                is_bigtiff=is_bigtiff,
                ifd0=ifd0,
                raw_file_bytes=b"",
                source_path=file_path,
                file_size=file_size,
            )

    raw_bytes = file_path.read_bytes()
    if len(raw_bytes) < 8:
        raise ValueError(f"File too small to be a valid TIFF/DNG: {path}")

    bom = raw_bytes[:2]
    if bom == b"II":
        endian = "<"
    elif bom == b"MM":
        endian = ">"
    else:
        raise ValueError(f"Invalid TIFF byte-order mark in {path}: {bom!r}")

    version = struct.unpack_from(f"{endian}H", raw_bytes, 2)[0]
    if version == 42:
        is_bigtiff = False
        first_offset = struct.unpack_from(f"{endian}I", raw_bytes, 4)[0]
    elif version == 43:
        is_bigtiff = True
        if len(raw_bytes) < 16:
            raise ValueError(f"Truncated BigTIFF header in {path}")
        first_offset = struct.unpack_from(f"{endian}Q", raw_bytes, 8)[0]
    else:
        raise ValueError(f"Unsupported TIFF version {version} in {path}")

    visited = set()
    ifd0 = _read_ifd(
        data=raw_bytes,
        offset=first_offset,
        endian=endian,
        is_bigtiff=is_bigtiff,
        visited=visited,
        load_payloads=True,
    )
    if ifd0 is None:
        raise ValueError(f"Could not read IFD0 from {path}")

    return TiffDocument(
        endian=endian,
        is_bigtiff=is_bigtiff,
        ifd0=ifd0,
        raw_file_bytes=raw_bytes,
        source_path=file_path,
        file_size=len(raw_bytes),
    )


def _align_even(buf: bytearray) -> None:
    if len(buf) % 2 != 0:
        buf.append(0)


def _write_ifd_tree_into_buffer(
    buf: bytearray,
    ifd: TiffIfd,
    endian: str,
    is_bigtiff: bool,
    only_dirty: bool = False,
) -> int:
    """Serialize an IFD tree into buf and return this IFD's offset.

    When only_dirty=True (Metadata Mode), clean child IFDs return their
    original byte offset verbatim so untouched data and MakerNotes never move.
    """
    if only_dirty and not _is_subtree_dirty(ifd):
        return ifd.offset

    offset_type = TYPE_LONG8 if is_bigtiff else TYPE_LONG
    ifd_ptr_type = TYPE_IFD8 if is_bigtiff else TYPE_LONG
    offset_fmt = f"{endian}Q" if is_bigtiff else f"{endian}I"
    inline_limit = 8 if is_bigtiff else 4

    # 1. Recursively write child IFDs first so we know their final offsets
    next_ifd_offset = 0
    if ifd.next_ifd is not None:
        next_ifd_offset = _write_ifd_tree_into_buffer(
            buf=buf,
            ifd=ifd.next_ifd,
            endian=endian,
            is_bigtiff=is_bigtiff,
            only_dirty=only_dirty,
        )

    sub_offsets: list[int] = []
    for sub in ifd.sub_ifds:
        sub_offsets.append(
            _write_ifd_tree_into_buffer(
                buf=buf,
                ifd=sub,
                endian=endian,
                is_bigtiff=is_bigtiff,
                only_dirty=only_dirty,
            )
        )

    exif_offset = 0
    if ifd.exif_ifd is not None:
        exif_offset = _write_ifd_tree_into_buffer(
            buf=buf,
            ifd=ifd.exif_ifd,
            endian=endian,
            is_bigtiff=is_bigtiff,
            only_dirty=only_dirty,
        )

    gps_offset = 0
    if ifd.gps_ifd is not None:
        gps_offset = _write_ifd_tree_into_buffer(
            buf=buf,
            ifd=ifd.gps_ifd,
            endian=endian,
            is_bigtiff=is_bigtiff,
            only_dirty=only_dirty,
        )

    interop_offset = 0
    if ifd.interop_ifd is not None:
        interop_offset = _write_ifd_tree_into_buffer(
            buf=buf,
            ifd=ifd.interop_ifd,
            endian=endian,
            is_bigtiff=is_bigtiff,
            only_dirty=only_dirty,
        )

    # 2. Write image payload chunks (only when full rewrite or explicitly replaced)
    working_tags = dict(ifd.tags)

    if ifd.strip_chunks is not None:
        strip_offs: list[int] = []
        strip_cnts: list[int] = []
        for chunk in ifd.strip_chunks:
            _align_even(buf)
            strip_offs.append(len(buf))
            buf.extend(chunk)
            strip_cnts.append(len(chunk))
        cnt_o, raw_o = encode_tag_values(offset_type, strip_offs, endian)
        cnt_c, raw_c = encode_tag_values(offset_type, strip_cnts, endian)
        working_tags[TAG_STRIP_OFFSETS] = TiffTag(
            TAG_STRIP_OFFSETS,
            offset_type,
            cnt_o,
            raw_o,
        )
        working_tags[TAG_STRIP_BYTE_COUNTS] = TiffTag(
            TAG_STRIP_BYTE_COUNTS,
            offset_type,
            cnt_c,
            raw_c,
        )

    if ifd.tile_chunks is not None:
        tile_offs: list[int] = []
        tile_cnts: list[int] = []
        for chunk in ifd.tile_chunks:
            _align_even(buf)
            tile_offs.append(len(buf))
            buf.extend(chunk)
            tile_cnts.append(len(chunk))
        cnt_o, raw_o = encode_tag_values(offset_type, tile_offs, endian)
        cnt_c, raw_c = encode_tag_values(offset_type, tile_cnts, endian)
        working_tags[TAG_TILE_OFFSETS] = TiffTag(
            TAG_TILE_OFFSETS,
            offset_type,
            cnt_o,
            raw_o,
        )
        working_tags[TAG_TILE_BYTE_COUNTS] = TiffTag(
            TAG_TILE_BYTE_COUNTS,
            offset_type,
            cnt_c,
            raw_c,
        )

    if ifd.jpeg_interchange_bytes is not None:
        _align_even(buf)
        jpeg_off = len(buf)
        buf.extend(ifd.jpeg_interchange_bytes)
        jpeg_len = len(ifd.jpeg_interchange_bytes)
        cnt_o, raw_o = encode_tag_values(offset_type, jpeg_off, endian)
        cnt_c, raw_c = encode_tag_values(offset_type, jpeg_len, endian)
        working_tags[TAG_JPEG_INTERCHANGE_FORMAT] = TiffTag(
            TAG_JPEG_INTERCHANGE_FORMAT,
            offset_type,
            cnt_o,
            raw_o,
        )
        working_tags[TAG_JPEG_INTERCHANGE_LENGTH] = TiffTag(
            TAG_JPEG_INTERCHANGE_LENGTH,
            offset_type,
            cnt_c,
            raw_c,
        )

    # 3. Update child IFD pointer tags
    if sub_offsets:
        orig_sub = working_tags.get(TAG_SUB_IFDS)
        sub_type = (
            orig_sub.tag_type
            if (orig_sub is not None and not is_bigtiff and orig_sub.tag_type in (TYPE_LONG, TYPE_IFD))
            else ifd_ptr_type
        )
        cnt_s, raw_s = encode_tag_values(sub_type, sub_offsets, endian)
        working_tags[TAG_SUB_IFDS] = TiffTag(TAG_SUB_IFDS, sub_type, cnt_s, raw_s)
    elif TAG_SUB_IFDS in working_tags:
        del working_tags[TAG_SUB_IFDS]

    if exif_offset > 0:
        cnt_e, raw_e = encode_tag_values(ifd_ptr_type, exif_offset, endian)
        working_tags[TAG_EXIF_IFD] = TiffTag(TAG_EXIF_IFD, ifd_ptr_type, cnt_e, raw_e)
    elif TAG_EXIF_IFD in working_tags:
        del working_tags[TAG_EXIF_IFD]

    if gps_offset > 0:
        cnt_g, raw_g = encode_tag_values(ifd_ptr_type, gps_offset, endian)
        working_tags[TAG_GPS_IFD] = TiffTag(TAG_GPS_IFD, ifd_ptr_type, cnt_g, raw_g)
    elif TAG_GPS_IFD in working_tags:
        del working_tags[TAG_GPS_IFD]

    if interop_offset > 0:
        cnt_i, raw_i = encode_tag_values(ifd_ptr_type, interop_offset, endian)
        working_tags[TAG_INTEROP_IFD] = TiffTag(
            TAG_INTEROP_IFD,
            ifd_ptr_type,
            cnt_i,
            raw_i,
        )
    elif TAG_INTEROP_IFD in working_tags:
        del working_tags[TAG_INTEROP_IFD]

    # 4. Write out-of-line tag payloads first
    sorted_tag_ids = sorted(working_tags.keys())
    out_of_line_offsets: dict[int, int] = {}
    for tag_id in sorted_tag_ids:
        tag = working_tags[tag_id]
        if len(tag.raw_bytes) > inline_limit:
            if only_dirty and tag.orig_value_offset > 0:
                out_of_line_offsets[tag_id] = tag.orig_value_offset
            else:
                _align_even(buf)
                out_of_line_offsets[tag_id] = len(buf)
                buf.extend(tag.raw_bytes)

    # 5. Write IFD entry table
    _align_even(buf)
    ifd_offset = len(buf)
    if is_bigtiff:
        buf.extend(struct.pack(f"{endian}Q", len(sorted_tag_ids)))
    else:
        buf.extend(struct.pack(f"{endian}H", len(sorted_tag_ids)))

    for tag_id in sorted_tag_ids:
        tag = working_tags[tag_id]
        if is_bigtiff:
            buf.extend(struct.pack(f"{endian}HHQ", tag_id, tag.tag_type, tag.count))
        else:
            buf.extend(struct.pack(f"{endian}HHI", tag_id, tag.tag_type, tag.count))

        if len(tag.raw_bytes) <= inline_limit:
            padded = tag.raw_bytes + b"\x00" * (inline_limit - len(tag.raw_bytes))
            buf.extend(padded)
        else:
            buf.extend(struct.pack(offset_fmt, out_of_line_offsets[tag_id]))

    buf.extend(struct.pack(offset_fmt, next_ifd_offset))
    return ifd_offset


def _is_subtree_dirty(ifd: TiffIfd) -> bool:
    if (
        ifd.dirty
        or ifd.strip_chunks is not None
        or ifd.tile_chunks is not None
        or ifd.jpeg_interchange_bytes is not None
    ):
        return True
    if any(_is_subtree_dirty(sub) for sub in ifd.sub_ifds):
        return True
    if ifd.exif_ifd is not None and _is_subtree_dirty(ifd.exif_ifd):
        return True
    if ifd.gps_ifd is not None and _is_subtree_dirty(ifd.gps_ifd):
        return True
    if ifd.interop_ifd is not None and _is_subtree_dirty(ifd.interop_ifd):
        return True
    if ifd.next_ifd is not None and _is_subtree_dirty(ifd.next_ifd):
        return True
    return False


def serialize_full_dng(doc: TiffDocument) -> bytes:
    """Serialize a full TiffDocument cleanly from scratch (used by Physical Mode)."""
    endian = doc.endian
    bom = b"II" if endian == "<" else b"MM"

    # Estimate size to decide Classic TIFF vs BigTIFF
    est_size = 4096
    for ifd in doc.all_image_ifds():
        if ifd.strip_chunks:
            est_size += sum(len(c) for c in ifd.strip_chunks)
        if ifd.tile_chunks:
            est_size += sum(len(c) for c in ifd.tile_chunks)
        if ifd.jpeg_interchange_bytes:
            est_size += len(ifd.jpeg_interchange_bytes)
        est_size += sum(len(t.raw_bytes) for t in ifd.tags.values()) + 2048

    use_bigtiff = doc.is_bigtiff or est_size >= (4 * 1024 * 1024 * 1024 - 64 * 1024 * 1024)
    buf = bytearray()
    if use_bigtiff:
        buf.extend(bom)
        buf.extend(struct.pack(f"{endian}HHHQ", 43, 8, 0, 0))
        header_ptr_pos = 8
        offset_fmt = f"{endian}Q"
    else:
        buf.extend(bom)
        buf.extend(struct.pack(f"{endian}HI", 42, 0))
        header_ptr_pos = 4
        offset_fmt = f"{endian}I"

    ifd0_offset = _write_ifd_tree_into_buffer(
        buf=buf,
        ifd=doc.ifd0,
        endian=endian,
        is_bigtiff=use_bigtiff,
        only_dirty=False,
    )
    struct.pack_into(offset_fmt, buf, header_ptr_pos, ifd0_offset)
    return bytes(buf)


def serialize_metadata_patched_dng(doc: TiffDocument) -> bytes:
    """Append only modified IFDs/previews onto an untouched copy of original bytes.

    All original raw strips/tiles, MakerNotes, ExifIFD, ProfileGainTableMap,
    and OpcodeList offsets remain 100% identical to the source DNG file.
    """
    endian = doc.endian
    is_bigtiff = doc.is_bigtiff
    buf = bytearray(doc.get_raw_file_bytes())
    _align_even(buf)

    ifd0_offset = _write_ifd_tree_into_buffer(
        buf=buf,
        ifd=doc.ifd0,
        endian=endian,
        is_bigtiff=is_bigtiff,
        only_dirty=True,
    )
    if is_bigtiff:
        struct.pack_into(f"{endian}Q", buf, 8, ifd0_offset)
    else:
        if len(buf) >= 0xFFFFFFFF:
            raise ValueError("Patched Classic TIFF exceeds 4 GiB limit.")
        struct.pack_into(f"{endian}I", buf, 4, ifd0_offset)
    return bytes(buf)
