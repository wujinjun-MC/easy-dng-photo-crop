from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import tifffile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dng_crop.core.cropper import crop_dng, inspect_dng
from dng_crop.core.models import CropMode, CropRect
from dng_crop.core.preview import render_dng_preview
from tests.dng_factory import create_bayer_cfa_dng, create_float_hdr_dng


def _read_raw_page_array(dng_path: Path) -> np.ndarray:
    with tifffile.TiffFile(dng_path) as tif:
        for page in tif.pages:
            sub_pages = getattr(page, "pages", None)
            if sub_pages:
                for sub in sub_pages:
                    tag = sub.tags.get("NewSubfileType")
                    if tag is not None and tag.value == 0:
                        return sub.asarray()
            tag = page.tags.get("NewSubfileType")
            if tag is None or tag.value == 0:
                return page.asarray()
        return tif.pages[0].asarray()


class TestCropper(unittest.TestCase):
    def test_physical_crop_float_hdr_preserves_bit_exact_hdr_pixels_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            src_path, orig_hdr = create_float_hdr_dng(
                work / "sunset_hdr.dng",
                width=128,
                height=96,
                orientation=1,
                include_hdr_meta=True,
            )

            info_before = inspect_dng(src_path)
            self.assertTrue(info_before.hdr_info.is_float_hdr)
            self.assertTrue(info_before.hdr_info.has_profile_gain_table_map)
            self.assertTrue(info_before.hdr_info.has_opcode_gain_map)
            self.assertTrue(info_before.hdr_info.has_aux_gain_map_subifd)
            self.assertTrue(info_before.hdr_info.has_xmp_hdr_gain_map)
            self.assertTrue(info_before.hdr_info.has_preview_mpf_gain_map)

            rect = CropRect(x=24, y=16, width=64, height=48)
            res = crop_dng(
                input_path=src_path,
                crop_rect=rect,
                output_dir=out_dir,
                mode=CropMode.PHYSICAL,
            )

            self.assertEqual(res.output_path.name, "sunset_hdr-01.dng")
            self.assertTrue(res.output_path.exists())
            self.assertLess(res.output_file_size, src_path.stat().st_size)

            # Bit-exact float32 HDR pixel verification (luminance > 1.0 intact!)
            cropped_arr = _read_raw_page_array(res.output_path)
            expected = orig_hdr[16:64, 24:88]
            self.assertEqual(cropped_arr.dtype, np.float32)
            self.assertTrue(np.array_equal(cropped_arr, expected))
            self.assertGreater(float(np.max(cropped_arr)), 5.0)

            # Inspect output DNG metadata & HDR indicators
            info_after = inspect_dng(res.output_path)
            self.assertEqual((info_after.display_width, info_after.display_height), (64, 48))
            self.assertTrue(info_after.hdr_info.is_float_hdr)
            self.assertTrue(info_after.hdr_info.has_profile_gain_table_map)
            self.assertTrue(info_after.hdr_info.has_opcode_gain_map)
            self.assertTrue(info_after.hdr_info.has_aux_gain_map_subifd)
            self.assertTrue(info_after.hdr_info.has_xmp_hdr_gain_map)

            # Verify preview renders cleanly on the cropped HDR DNG
            preview_img, _ = render_dng_preview(res.output_path, max_dim=512)
            self.assertEqual(preview_img.size, (64, 48))

            # Optional external verification via exiftool if installed
            exiftool_bin = shutil.which("exiftool")
            if exiftool_bin:
                proc = subprocess.run(
                    [exiftool_bin, "-j", "-G1", str(res.output_path)],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                meta = json.loads(proc.stdout)[0]
                self.assertEqual(meta.get("IFD0:Model"), "Synthetic Float HDR Camera")
                self.assertEqual(meta.get("XMP-hdrgm:GainMapMax"), 3.5)
                self.assertEqual(meta.get("XMP-crs:HDREditMode"), 1)
                self.assertEqual(meta.get("XMP-crs:HDRMaxValue"), "+8.00")
                self.assertIs(meta.get("XMP-crs:HasCrop"), False)

    def test_physical_crop_bayer_cfa_with_portrait_orientation_and_odd_coords(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            src_path, orig_raw = create_bayer_cfa_dng(
                work / "portrait_raw.dng",
                width=160,
                height=120,
                orientation=6,  # 90 deg CW
                active_margin=4,
                compression=1,
            )

            info_before = inspect_dng(src_path)
            # ActiveArea=152x112, DefaultCropSize=148x108 -> Orientation 6 display=108x148
            self.assertEqual((info_before.display_width, info_before.display_height), (108, 148))

            rect = CropRect(x=13, y=17, width=51, height=73)
            res = crop_dng(
                input_path=src_path,
                crop_rect=rect,
                output_dir=out_dir,
                mode=CropMode.PHYSICAL,
            )
            self.assertEqual(res.output_path.name, "portrait_raw-01.dng")

            sx0, sy0, sx1, sy1 = res.raw_slice_rect
            cropped_arr = _read_raw_page_array(res.output_path)
            self.assertTrue(np.array_equal(cropped_arr, orig_raw[sy0:sy1, sx0:sx1]))

            info_after = inspect_dng(res.output_path)
            self.assertEqual((info_after.display_width, info_after.display_height), (51, 73))
            self.assertEqual(info_after.orientation, 6)

    def test_metadata_crop_preserves_raw_pixels_byte_for_byte_and_updates_crop_tags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            src_path, orig_hdr = create_float_hdr_dng(
                work / "meta_test.dng",
                width=128,
                height=96,
                orientation=1,
                include_hdr_meta=True,
            )

            rect1 = CropRect(x=16, y=12, width=80, height=60)
            res1 = crop_dng(
                input_path=src_path,
                crop_rect=rect1,
                output_dir=out_dir,
                mode=CropMode.METADATA,
            )
            self.assertEqual(res1.output_path.name, "meta_test-01.dng")

            # Raw array must remain 100% identical to original
            raw_after = _read_raw_page_array(res1.output_path)
            self.assertTrue(np.array_equal(raw_after, orig_hdr))

            # Display dimensions must reflect the new DefaultCropOrigin / DefaultCropSize
            info1 = inspect_dng(res1.output_path)
            self.assertEqual(info1.default_crop_origin, (16.0, 12.0))
            self.assertEqual(info1.default_crop_size, (80.0, 60.0))
            self.assertEqual((info1.display_width, info1.display_height), (80, 60))

            # Second crop produces -02.dng automatically
            rect2 = CropRect(x=0, y=0, width=50, height=40)
            res2 = crop_dng(
                input_path=src_path,
                crop_rect=rect2,
                output_dir=out_dir,
                mode=CropMode.METADATA,
            )
            self.assertEqual(res2.output_path.name, "meta_test-02.dng")

    def test_big_endian_dng_physical_and_metadata_crop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            src_path, orig_raw = create_bayer_cfa_dng(
                work / "big_endian.dng",
                width=120,
                height=100,
                orientation=1,
                active_margin=4,
                compression=8,
                endian=">",
            )
            rect = CropRect(x=10, y=8, width=48, height=40)
            res_phys = crop_dng(src_path, rect, out_dir, CropMode.PHYSICAL)
            self.assertEqual(res_phys.output_path.name, "big_endian-01.dng")
            sx0, sy0, sx1, sy1 = res_phys.raw_slice_rect
            cropped = _read_raw_page_array(res_phys.output_path)
            self.assertTrue(np.array_equal(cropped, orig_raw[sy0:sy1, sx0:sx1]))

            res_meta = crop_dng(src_path, rect, out_dir, CropMode.METADATA)
            self.assertEqual(res_meta.output_path.name, "big_endian-02.dng")
            self.assertTrue(np.array_equal(_read_raw_page_array(res_meta.output_path), orig_raw))

    def test_physical_crop_removes_stale_raw_image_digests(self) -> None:
        """Regression test: stale NewRawImageDigest/RawImageDigest triggers Adobe ACR 'damaged' error."""
        from dng_crop.core.tiff_dng import (
            TAG_NEW_RAW_IMAGE_DIGEST,
            TAG_RAW_IMAGE_DIGEST,
            TYPE_BYTE,
            parse_dng,
            serialize_full_dng,
        )

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            src_path, _ = create_bayer_cfa_dng(work / "with_digest.dng")
            doc = parse_dng(src_path, load_payloads=True)
            doc.ifd0.set_tag(TAG_RAW_IMAGE_DIGEST, TYPE_BYTE, tuple(range(16)), doc.endian)
            doc.ifd0.set_tag(TAG_NEW_RAW_IMAGE_DIGEST, TYPE_BYTE, tuple(range(16)), doc.endian)
            src_path.write_bytes(serialize_full_dng(doc))

            rect = CropRect(x=10, y=10, width=60, height=40)
            # Physical mode MUST strip stale digests
            res_phys = crop_dng(src_path, rect, out_dir, CropMode.PHYSICAL)
            doc_phys = parse_dng(res_phys.output_path)
            self.assertIsNone(doc_phys.ifd0.get_tag(TAG_RAW_IMAGE_DIGEST))
            self.assertIsNone(doc_phys.ifd0.get_tag(TAG_NEW_RAW_IMAGE_DIGEST))

            # Metadata mode keeps raw pixels untouched so digests remain valid
            res_meta = crop_dng(src_path, rect, out_dir, CropMode.METADATA)
            doc_meta = parse_dng(res_meta.output_path)
            self.assertIsNotNone(doc_meta.ifd0.get_tag(TAG_NEW_RAW_IMAGE_DIGEST))

    def test_photoshop_xmp_crs_crop_display_size_preview_and_recrop(self) -> None:
        """Regression test: Photoshop/ACR XMP crs:HasCrop='True' must apply to info, preview, and re-crop."""
        from dng_crop.core.models import DngSaveOptions, JpegPreviewSize
        from dng_crop.core.tiff_dng import TAG_XMP, TYPE_BYTE, parse_dng, serialize_full_dng

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            src_path, orig_raw = create_bayer_cfa_dng(
                work / "ps_cropped.dng",
                width=200,
                height=160,
                orientation=6,  # 90 deg CW portrait
                active_margin=0,
                compression=1,
            )
            # Base DefaultCropSize = 196 x 156 (origin 2, 2).
            # Apply XMP crs:Crop* = left 0.25..0.75 (98 px), top 0.5..1.0 (78 px)
            # After Orientation=6 rotation, display MUST be 78 x 98!
            xmp = (
                b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
                b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
                b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                b'<rdf:Description rdf:about="" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" '
                b'crs:HasCrop="True" crs:CropLeft="0.25" crs:CropRight="0.75" '
                b'crs:CropTop="0.5" crs:CropBottom="1.0" crs:CropAngle="0"/>'
                b'</rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
            )
            doc = parse_dng(src_path, load_payloads=True)
            doc.ifd0.set_tag(TAG_XMP, TYPE_BYTE, xmp, doc.endian)
            src_path.write_bytes(serialize_full_dng(doc))

            info = inspect_dng(src_path)
            self.assertEqual((info.display_width, info.display_height), (78, 98))
            self.assertEqual(info.default_crop_size, (98.0, 78.0))
            self.assertEqual(info.default_crop_origin, (51.0, 80.0))

            # Preview MUST match cropped aspect ratio (stale full embedded JPEG rejected)
            prev_img, _ = render_dng_preview(src_path, max_dim=1024)
            self.assertEqual(prev_img.size, (78, 98))

            # Re-cropping the full displayed Photoshop crop physically extracts the exact region
            opts = DngSaveOptions(
                lossless_compression=False,
                embed_fast_load_data=False,
                jpeg_preview=JpegPreviewSize.NONE,
                backend="builtin",
            )
            res = crop_dng(
                src_path,
                CropRect(0, 0, 78, 98),
                out_dir,
                CropMode.PHYSICAL,
                save_options=opts,
            )
            out_info = inspect_dng(res.output_path)
            self.assertEqual((out_info.display_width, out_info.display_height), (78, 98))
            sx0, sy0, sx1, sy1 = res.raw_slice_rect
            self.assertTrue(
                np.array_equal(_read_raw_page_array(res.output_path), orig_raw[sy0:sy1, sx0:sx1])
            )

    def test_jpegxl_linear_hdr_physical_crop_lossless(self) -> None:
        try:
            import imagecodecs
        except Exception:
            self.skipTest("imagecodecs not installed")
        if not hasattr(imagecodecs, "jpegxl_encode"):
            self.skipTest("jpegxl codec unavailable")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            src_path, orig_arr = create_float_hdr_dng(
                work / "jxl_hdr.dng",
                width=96,
                height=64,
                orientation=1,
                include_hdr_meta=True,
            )
            # Re-pack raw strip as lossless JPEG-XL uint16 Linear DNG
            from dng_crop.core.tiff_dng import (
                TAG_BITS_PER_SAMPLE,
                TAG_COMPRESSION,
                TAG_SAMPLE_FORMAT,
                TYPE_SHORT,
                parse_dng,
                serialize_full_dng,
            )

            u16_rgb = np.clip(orig_arr * 4000.0, 0, 65535).astype(np.uint16)
            jxl_bytes = bytes(imagecodecs.jpegxl_encode(u16_rgb, lossless=True))
            doc = parse_dng(src_path, load_payloads=True)
            raw_ifd = doc.find_raw_ifd()
            raw_ifd.strip_chunks = [jxl_bytes]
            raw_ifd.set_tag(TAG_BITS_PER_SAMPLE, TYPE_SHORT, (16, 16, 16), doc.endian)
            raw_ifd.set_tag(TAG_SAMPLE_FORMAT, TYPE_SHORT, (1, 1, 1), doc.endian)
            raw_ifd.set_tag(TAG_COMPRESSION, TYPE_SHORT, 52546, doc.endian)
            jxl_path = work / "proraw_jxl.dng"
            jxl_path.write_bytes(serialize_full_dng(doc))

            rect = CropRect(x=16, y=8, width=48, height=32)
            res = crop_dng(jxl_path, rect, out_dir, CropMode.PHYSICAL)
            self.assertEqual(res.output_path.name, "proraw_jxl-01.dng")
            cropped = _read_raw_page_array(res.output_path)
            self.assertTrue(np.array_equal(cropped, u16_rgb[8:40, 16:64]))

    def test_cli_crop_subcommand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "cli_out"
            src_path, _ = create_float_hdr_dng(work / "cli_photo.dng")
            proc = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve().parents[1] / "main.py"),
                    "crop",
                    str(src_path),
                    "--box",
                    "12",
                    "10",
                    "50",
                    "40",
                    "--output",
                    str(out_dir),
                    "--mode",
                    "physical",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("cli_photo-01.dng", proc.stdout)
            self.assertTrue((out_dir / "cli_photo-01.dng").exists())


if __name__ == "__main__":
    unittest.main()
