from __future__ import annotations

import sys
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dng_crop.core.models import CropMode, CropRect
from dng_crop.gui.app import DngCropApp
from tests.dng_factory import create_bayer_cfa_dng, create_float_hdr_dng


class TestGuiSmoke(unittest.TestCase):
    def test_tkinter_app_load_crop_undo_and_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            create_float_hdr_dng(work / "gui_hdr.dng")
            create_bayer_cfa_dng(work / "gui_bayer.dng")

            root = tk.Tk()
            root.withdraw()
            try:
                app = DngCropApp(
                    root=root,
                    work_dir=work,
                    output_dir=out_dir,
                    default_mode=CropMode.PHYSICAL,
                )
                # Pump event loop until background preview finishes loading
                deadline = time.time() + 5.0
                while app.current_info is None and time.time() < deadline:
                    root.update()
                    time.sleep(0.02)

                self.assertIsNotNone(app.current_info)
                self.assertEqual(len(app.files), 2)

                # Set crop rect, test nudge & undo, then save
                app.canvas.set_crop_rect(CropRect(10, 10, 60, 40), emit=True, final=True)
                app.canvas.nudge_crop(4, 2, resize=False)
                self.assertEqual(app.canvas.get_crop_rect(), CropRect(14, 12, 60, 40))

                app.undo_crop()
                self.assertEqual(app.canvas.get_crop_rect(), CropRect(10, 10, 60, 40))

                app.save_current_crop(advance_next=False)
                deadline = time.time() + 5.0
                while app._saving and time.time() < deadline:
                    root.update()
                    time.sleep(0.02)
                root.update()

                saved = list(out_dir.glob("*.dng"))
                self.assertEqual(len(saved), 1)
                self.assertTrue(saved[0].name.endswith("-01.dng"))
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
