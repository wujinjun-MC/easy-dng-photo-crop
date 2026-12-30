from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dng_crop.core.naming import (
    get_next_output_path,
    reserve_output_path,
    scan_dng_entries,
    scan_dng_files,
)
from dng_crop.core.preview import PreviewCache
from dng_crop.core.tiff_dng import parse_dng
from tests.dng_factory import create_bayer_cfa_dng


class TestNaming(unittest.TestCase):
    def test_sequential_naming_and_conflict_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "crop"
            src = Path(tmp) / "IMG_1234.dng"

            p1 = get_next_output_path(src, out_dir)
            self.assertEqual(p1.name, "IMG_1234-01.dng")

            r1 = reserve_output_path(src, out_dir)
            self.assertEqual(r1.name, "IMG_1234-01.dng")
            self.assertTrue(r1.exists())

            r2 = reserve_output_path(src, out_dir)
            self.assertEqual(r2.name, "IMG_1234-02.dng")

            # Pre-create -03 manually to verify auto-skipping conflicts
            (out_dir / "IMG_1234-03.dng").write_bytes(b"existing")
            r4 = reserve_output_path(src, out_dir)
            self.assertEqual(r4.name, "IMG_1234-04.dng")

    def test_natural_sorting_and_dng_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in ("img10.dng", "img2.DNG", "img1.dng", "notes.txt", "photo.jpg"):
                (work / name).write_bytes(b"x")
            (work / "crop").mkdir()
            (work / "crop" / "img1-01.dng").write_bytes(b"x")

            found = [p.name for p in scan_dng_files(work, exclude_dir=work / "crop")]
            self.assertEqual(found, ["img1.dng", "img2.DNG", "img10.dng"])

    def test_scan_dng_entries_large_folder_and_lazy_parse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            # Create 300 dummy DNG files + 1 real DNG to verify fast scandir & lazy parse
            real_dng = work / "DSC_0001.dng"
            create_bayer_cfa_dng(real_dng)
            for idx in range(2, 301):
                (work / f"DSC_{idx:04d}.dng").write_bytes(b"II*\x00")

            entries = scan_dng_entries(work, exclude_dir=work / "crop")
            self.assertEqual(len(entries), 300)
            self.assertEqual(entries[0].name, "DSC_0001.dng")
            self.assertEqual(entries[-1].name, "DSC_0300.dng")
            self.assertGreater(entries[0].size, 1000)
            self.assertGreater(entries[0].mtime_ns, 0)

            # Exclude directory match returns empty immediately without iterating
            self.assertEqual(scan_dng_entries(work, exclude_dir=work), [])

            # Lazy parse must NOT load full raw_file_bytes into RAM
            doc = parse_dng(real_dng, load_payloads=False)
            self.assertEqual(doc.raw_file_bytes, b"")
            self.assertEqual(doc.file_size, real_dng.stat().st_size)
            self.assertEqual(doc.read_range(0, 2), b"II")

            # PreviewCache.get_info & get_preview populate & share cached info cleanly
            cache = PreviewCache(max_items=8, max_concurrent_renders=2)
            info1 = cache.get_info(real_dng)
            info2 = cache.get_info(real_dng)
            self.assertIs(info1, info2)
            img, info3 = cache.get_preview(real_dng, max_dim=512)
            self.assertIs(info3, info1)
            self.assertGreater(img.width, 0)


if __name__ == "__main__":
    unittest.main()
