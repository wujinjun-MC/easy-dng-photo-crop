from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class CropMode(str, Enum):
    """Lossless DNG cropping strategies."""

    PHYSICAL = "physical"
    METADATA = "metadata"


class JpegPreviewSize(str, Enum):
    """Embedded JPEG preview size options for saved DNG files."""

    NONE = "none"
    MEDIUM = "medium"
    FULL = "full"


class HdrOutputMode(str, Enum):
    """HDR handling options for saved DNG files."""

    OFF = "off"
    PRESERVE = "preserve"
    FULL = "full"


@dataclass(frozen=True)
class DngSaveOptions:
    """Configurable DNG save options matching Adobe DNG / Camera Raw settings."""

    lossless_compression: bool = True
    embed_fast_load_data: bool = True
    jpeg_preview: JpegPreviewSize = JpegPreviewSize.FULL
    hdr_enabled: bool = True
    hdr_mode: HdrOutputMode = HdrOutputMode.FULL
    hdr_max_value: str = "+8.00"
    exposure: float = 0.0
    backend: str = "auto"  # "auto" | "adobe_dng_converter" | "builtin"
    adobe_dng_converter_path: str | None = None

    @property
    def effective_hdr_mode(self) -> HdrOutputMode:
        if not self.hdr_enabled:
            return HdrOutputMode.OFF
        return self.hdr_mode

    def to_dict(self) -> dict[str, Any]:
        return {
            "lossless_compression": self.lossless_compression,
            "embed_fast_load_data": self.embed_fast_load_data,
            "jpeg_preview": self.jpeg_preview.value,
            "hdr_enabled": self.hdr_enabled,
            "hdr_mode": self.hdr_mode.value,
            "hdr_max_value": self.hdr_max_value,
            "exposure": round(float(self.exposure), 2),
            "backend": self.backend,
            "adobe_dng_converter_path": self.adobe_dng_converter_path,
        }

    def to_yaml_dict(self) -> dict[str, Any]:
        return {
            "lossless_compression": self.lossless_compression,
            "embed_fast_load_data": self.embed_fast_load_data,
            "jpeg_preview": self.jpeg_preview.value,
            "exposure": round(float(self.exposure), 2),
            "hdr": {
                "enabled": self.hdr_enabled,
                "mode": self.hdr_mode.value,
                "max_value": self.hdr_max_value,
            },
            "backend": self.backend,
            "adobe_dng_converter_path": self.adobe_dng_converter_path,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> DngSaveOptions:
        raw = data if isinstance(data, dict) else {}
        hdr_block = raw.get("hdr") if isinstance(raw.get("hdr"), dict) else {}

        lossless = bool(raw.get("lossless_compression", True))
        fast_load = bool(raw.get("embed_fast_load_data", True))

        prev_str = str(raw.get("jpeg_preview", JpegPreviewSize.FULL.value)).strip().lower()
        try:
            jpeg_preview = JpegPreviewSize(prev_str)
        except ValueError:
            jpeg_preview = JpegPreviewSize.FULL

        if "hdr_enabled" in raw:
            hdr_enabled = bool(raw["hdr_enabled"])
        else:
            hdr_enabled = bool(hdr_block.get("enabled", True))

        hdr_mode_raw = raw.get("hdr_mode", hdr_block.get("mode", HdrOutputMode.FULL.value))
        try:
            hdr_mode = HdrOutputMode(str(hdr_mode_raw).strip().lower())
        except ValueError:
            hdr_mode = HdrOutputMode.FULL

        if hdr_mode == HdrOutputMode.OFF:
            hdr_enabled = False

        hdr_max_value = str(
            raw.get("hdr_max_value", hdr_block.get("max_value", "+8.00"))
        ).strip() or "+8.00"

        try:
            exposure = max(-5.0, min(5.0, round(float(raw.get("exposure", 0.0)), 2)))
        except (TypeError, ValueError):
            exposure = 0.0

        backend = str(raw.get("backend", "auto")).strip().lower()
        if backend not in ("auto", "adobe_dng_converter", "builtin"):
            backend = "auto"

        adc_path = raw.get("adobe_dng_converter_path")
        adc_str = str(adc_path).strip() if adc_path else None

        return cls(
            lossless_compression=lossless,
            embed_fast_load_data=fast_load,
            jpeg_preview=jpeg_preview,
            hdr_enabled=hdr_enabled,
            hdr_mode=hdr_mode,
            hdr_max_value=hdr_max_value,
            exposure=exposure,
            backend=backend,
            adobe_dng_converter_path=adc_str,
        )


@dataclass(frozen=True)
class CropRect:
    """Display-oriented crop rectangle in integer pixel coordinates."""

    x: int
    y: int
    width: int
    height: int

    def normalized(self, max_width: int, max_height: int) -> CropRect:
        """Clamp rectangle strictly inside [0, max_width) x [0, max_height)."""
        if max_width <= 0 or max_height <= 0:
            raise ValueError("Image dimensions must be positive.")

        x0 = max(0, min(int(round(self.x)), max_width - 1))
        y0 = max(0, min(int(round(self.y)), max_height - 1))
        x1 = max(x0 + 1, min(int(round(self.x + self.width)), max_width))
        y1 = max(y0 + 1, min(int(round(self.y + self.height)), max_height))
        return CropRect(
            x=x0,
            y=y0,
            width=x1 - x0,
            height=y1 - y0,
        )

    @property
    def x2(self) -> int:
        return self.x + self.width

    @property
    def y2(self) -> int:
        return self.y + self.height

    def to_dict(self) -> dict[str, int]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CropRect:
        return cls(
            x=int(round(float(data["x"]))),
            y=int(round(float(data["y"]))),
            width=int(round(float(data["width"]))),
            height=int(round(float(data["height"]))),
        )


@dataclass(frozen=True)
class HdrInfo:
    """Detected HDR luminance and gain-map metadata inside a DNG."""

    is_float_hdr: bool = False
    has_profile_gain_table_map: bool = False
    has_opcode_gain_map: bool = False
    has_aux_gain_map_subifd: bool = False
    has_xmp_hdr_gain_map: bool = False
    has_apple_hdr_tags: bool = False
    has_preview_mpf_gain_map: bool = False
    summary_badges: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_hdr(self) -> bool:
        return any(
            [
                self.is_float_hdr,
                self.has_profile_gain_table_map,
                self.has_opcode_gain_map,
                self.has_aux_gain_map_subifd,
                self.has_xmp_hdr_gain_map,
                self.has_apple_hdr_tags,
                self.has_preview_mpf_gain_map,
            ]
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_hdr": self.is_hdr,
            "is_float_hdr": self.is_float_hdr,
            "has_profile_gain_table_map": self.has_profile_gain_table_map,
            "has_opcode_gain_map": self.has_opcode_gain_map,
            "has_aux_gain_map_subifd": self.has_aux_gain_map_subifd,
            "has_xmp_hdr_gain_map": self.has_xmp_hdr_gain_map,
            "has_apple_hdr_tags": self.has_apple_hdr_tags,
            "has_preview_mpf_gain_map": self.has_preview_mpf_gain_map,
            "summary_badges": list(self.summary_badges),
        }


@dataclass(frozen=True)
class DngInfo:
    """Inspected structural and HDR metadata of a DNG file."""

    path: Path
    file_size: int
    raw_width: int
    raw_height: int
    active_area: tuple[int, int, int, int]
    default_crop_origin: tuple[float, float]
    default_crop_size: tuple[float, float]
    display_width: int
    display_height: int
    orientation: int
    photometric_code: int
    photometric_name: str
    samples_per_pixel: int
    bits_per_sample: tuple[int, ...]
    sample_format_code: int
    sample_format_name: str
    compression_code: int
    compression_name: str
    cfa_repeat_dim: tuple[int, int] | None
    dng_version: str | None
    camera_model: str | None
    hdr_info: HdrInfo
    physical_crop_supported: bool
    physical_crop_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.path.name,
            "path": str(self.path),
            "file_size": self.file_size,
            "raw_width": self.raw_width,
            "raw_height": self.raw_height,
            "active_area": list(self.active_area),
            "default_crop_origin": list(self.default_crop_origin),
            "default_crop_size": list(self.default_crop_size),
            "display_width": self.display_width,
            "display_height": self.display_height,
            "orientation": self.orientation,
            "photometric_code": self.photometric_code,
            "photometric_name": self.photometric_name,
            "samples_per_pixel": self.samples_per_pixel,
            "bits_per_sample": list(self.bits_per_sample),
            "sample_format_code": self.sample_format_code,
            "sample_format_name": self.sample_format_name,
            "compression_code": self.compression_code,
            "compression_name": self.compression_name,
            "cfa_repeat_dim": (
                list(self.cfa_repeat_dim) if self.cfa_repeat_dim is not None else None
            ),
            "dng_version": self.dng_version,
            "camera_model": self.camera_model,
            "hdr_info": self.hdr_info.to_dict(),
            "physical_crop_supported": self.physical_crop_supported,
            "physical_crop_reason": self.physical_crop_reason,
        }


@dataclass(frozen=True)
class CropResult:
    """Result summary after saving a lossless cropped DNG."""

    input_path: Path
    output_path: Path
    mode_used: CropMode
    display_crop: CropRect
    raw_slice_rect: tuple[int, int, int, int]
    output_file_size: int
    preserved_hdr_features: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_path": str(self.input_path),
            "output_path": str(self.output_path),
            "output_filename": self.output_path.name,
            "mode_used": self.mode_used.value,
            "display_crop": self.display_crop.to_dict(),
            "raw_slice_rect": list(self.raw_slice_rect),
            "output_file_size": self.output_file_size,
            "preserved_hdr_features": list(self.preserved_hdr_features),
            "warnings": list(self.warnings),
        }
