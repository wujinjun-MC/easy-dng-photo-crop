from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dng_crop.core.config import (
    AppConfig,
    ensure_config_file,
    load_config,
    save_config,
)
from dng_crop.core.cropper import crop_dng
from dng_crop.core.models import (
    CropMode,
    CropRect,
    DngSaveOptions,
    HdrOutputMode,
    JpegPreviewSize,
)
from dng_crop.core.tiff_dng import (
    TAG_COMPRESSION,
    TAG_PHOTOMETRIC,
    TAG_XMP,
    int_list,
    parse_dng,
)
from tests.dng_factory import create_bayer_cfa_dng


class TestConfigAndSaveOptions(unittest.TestCase):
    def test_yaml_config_roundtrip_defaults_and_custom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "custom_config.yaml"
            # Missing file falls back to expected defaults
            cfg_default = load_config(cfg_file)
            self.assertEqual(cfg_default.crop_mode, CropMode.PHYSICAL)
            self.assertTrue(cfg_default.sync_output_dir)
            self.assertTrue(cfg_default.dng_save.lossless_compression)
            self.assertTrue(cfg_default.dng_save.embed_fast_load_data)
            self.assertEqual(cfg_default.dng_save.jpeg_preview, JpegPreviewSize.FULL)
            self.assertTrue(cfg_default.dng_save.hdr_enabled)
            self.assertEqual(cfg_default.dng_save.hdr_mode, HdrOutputMode.FULL)
            self.assertEqual(cfg_default.dng_save.exposure, 0.0)

            # Mutate and persist to YAML
            cfg_default.sync_output_dir = False
            cfg_default.output_dir = "my_crops"
            cfg_default.crop_mode = CropMode.METADATA
            cfg_default.dng_save = DngSaveOptions(
                lossless_compression=False,
                embed_fast_load_data=False,
                jpeg_preview=JpegPreviewSize.MEDIUM,
                hdr_enabled=True,
                hdr_mode=HdrOutputMode.PRESERVE,
                hdr_max_value="+6.00",
                exposure=1.75,
                backend="builtin",
            )
            save_config(cfg_default, cfg_file)
            self.assertTrue(cfg_file.is_file())

            reloaded = load_config(cfg_file)
            self.assertFalse(reloaded.sync_output_dir)
            self.assertEqual(reloaded.output_dir, "my_crops")
            self.assertEqual(reloaded.crop_mode, CropMode.METADATA)
            self.assertFalse(reloaded.dng_save.lossless_compression)
            self.assertFalse(reloaded.dng_save.embed_fast_load_data)
            self.assertEqual(reloaded.dng_save.jpeg_preview, JpegPreviewSize.MEDIUM)
            self.assertEqual(reloaded.dng_save.hdr_mode, HdrOutputMode.PRESERVE)
            self.assertEqual(reloaded.dng_save.hdr_max_value, "+6.00")
            self.assertEqual(reloaded.dng_save.exposure, 1.75)
            self.assertEqual(reloaded.dng_save.backend, "builtin")

    def test_auto_copy_from_config_example_yaml_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            example_file = tmp_dir / "config.example.yaml"
            target_file = tmp_dir / "config.yaml"
            example_content = (
                "# Template test\n"
                "paths:\n"
                "  work_dir: null\n"
                "  output_dir: custom_crop\n"
                "  sync_output_dir: false\n"
                "crop:\n"
                "  mode: metadata\n"
                "dng_save:\n"
                "  exposure: 1.25\n"
            )
            example_file.write_text(example_content, encoding="utf-8")

            # Starting in tmp_dir with no config.yaml copies config.example.yaml -> config.yaml
            old_cwd = Path.cwd()
            try:
                os.chdir(tmp_dir)
                cfg = load_config()
            finally:
                os.chdir(old_cwd)

            self.assertTrue(target_file.is_file())
            self.assertEqual(cfg.config_path, target_file.resolve())
            self.assertEqual(target_file.read_text(encoding="utf-8"), example_content)
            self.assertEqual(cfg.crop_mode, CropMode.METADATA)
            self.assertEqual(cfg.output_dir, "custom_crop")
            self.assertFalse(cfg.sync_output_dir)
            self.assertEqual(cfg.dng_save.exposure, 1.25)

            # Subsequent calls must NOT overwrite an existing config.yaml
            target_file.write_text("crop:\n  mode: physical\n", encoding="utf-8")
            self.assertFalse(ensure_config_file(target_file, example_file))
            reloaded = load_config(target_file)
            self.assertEqual(reloaded.crop_mode, CropMode.PHYSICAL)

    def test_builtin_save_options_lossless_preview_fastload_hdr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            src_path, _ = create_bayer_cfa_dng(
                work / "opts_test.dng",
                width=160,
                height=120,
                compression=1,
            )
            rect = CropRect(x=10, y=10, width=100, height=80)

            # 1. Full options + exposure compensation via builtin backend
            opts_full = DngSaveOptions(
                lossless_compression=True,
                embed_fast_load_data=True,
                jpeg_preview=JpegPreviewSize.FULL,
                hdr_enabled=True,
                hdr_mode=HdrOutputMode.FULL,
                exposure=1.5,
                backend="builtin",
            )
            res_full = crop_dng(
                src_path,
                rect,
                out_dir,
                CropMode.PHYSICAL,
                save_options=opts_full,
            )
            doc_full = parse_dng(res_full.output_path)
            raw_ifd = doc_full.find_raw_ifd()
            self.assertEqual(int_list(raw_ifd.get_tag(TAG_COMPRESSION), doc_full.endian)[0], 7)
            xmp_tag = doc_full.ifd0.get_tag(TAG_XMP)
            self.assertIsNotNone(xmp_tag)
            xmp_str = xmp_tag.raw_bytes.decode("utf-8", errors="ignore")
            self.assertIn('crs:HDREditMode="1"', xmp_str)
            self.assertIn('crs:HDRMaxValue="+8.00"', xmp_str)
            self.assertIn('crs:Exposure2012="+1.50"', xmp_str)
            # Check LinearRaw Fast Load SubIFD + JPEG previews exist
            sub_photos = [
                int_list(sub.get_tag(TAG_PHOTOMETRIC), doc_full.endian)[0]
                for sub in doc_full.ifd0.sub_ifds
            ]
            self.assertIn(34892, sub_photos)  # Fast Load LinearRaw
            self.assertIn(6, sub_photos)      # JPEG YCbCr preview

            # 2. Uncompressed + no preview + no fast load + HDR off
            opts_min = DngSaveOptions(
                lossless_compression=False,
                embed_fast_load_data=False,
                jpeg_preview=JpegPreviewSize.NONE,
                hdr_enabled=False,
                hdr_mode=HdrOutputMode.OFF,
                backend="builtin",
            )
            res_min = crop_dng(
                src_path,
                rect,
                out_dir,
                CropMode.PHYSICAL,
                save_options=opts_min,
            )
            doc_min = parse_dng(res_min.output_path)
            raw_min = doc_min.find_raw_ifd()
            self.assertEqual(int_list(raw_min.get_tag(TAG_COMPRESSION), doc_min.endian)[0], 1)
            sub_photos_min = [
                int_list(sub.get_tag(TAG_PHOTOMETRIC), doc_min.endian)[0]
                for sub in doc_min.ifd0.sub_ifds
            ]
            self.assertNotIn(34892, sub_photos_min)
            self.assertNotIn(6, sub_photos_min)


if __name__ == "__main__":
    unittest.main()
