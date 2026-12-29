from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dng_crop.core.naming import (
    get_next_output_path,
    reserve_output_path,
    scan_dng_files,
)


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


if __name__ == "__main__":
    unittest.main()
