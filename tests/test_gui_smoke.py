from __future__ import annotations

import sys
import tempfile
import time
import tkinter as tk
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dng_crop.core.config import AppConfig
from dng_crop.core.models import CropMode, CropRect, DngSaveOptions, JpegPreviewSize
from dng_crop.gui.app import DngCropApp
from tests.dng_factory import create_bayer_cfa_dng, create_float_hdr_dng


def _wait_until(root: tk.Tk, pred, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    while not pred() and time.time() < deadline:
        root.update()
        time.sleep(0.02)


class TestGuiSmoke(unittest.TestCase):
    def test_tkinter_app_queue_crop_memory_and_wheel_shortcuts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            create_float_hdr_dng(work / "01_gui_hdr.dng")
            create_bayer_cfa_dng(work / "02_gui_bayer.dng")

            cfg = AppConfig(
                dng_save=DngSaveOptions(
                    lossless_compression=True,
                    embed_fast_load_data=False,
                    jpeg_preview=JpegPreviewSize.NONE,
                    backend="builtin",
                ),
            )
            root = tk.Tk()
            root.withdraw()
            try:
                app = DngCropApp(
                    root=root,
                    work_dir=work,
                    output_dir=out_dir,
                    default_mode=CropMode.PHYSICAL,
                    app_config=cfg,
                )
                _wait_until(root, lambda: app.current_info is not None)
                self.assertEqual(len(app.files), 2)
                self.assertEqual(app.current_index, 0)

                # Set crop rect, test nudge & undo
                app.canvas.set_crop_rect(CropRect(10, 10, 60, 40), emit=True, final=True)
                app.canvas.nudge_crop(4, 2, resize=False)
                self.assertEqual(app.canvas.get_crop_rect(), CropRect(14, 12, 60, 40))

                app.undo_crop()
                self.assertEqual(app.canvas.get_crop_rect(), CropRect(10, 10, 60, 40))

                # Test Shift+Wheel (horizontal pan) and Alt+Wheel (vertical pan)
                orig_pan_x, orig_pan_y = app.canvas._pan_x, app.canvas._pan_y
                app.canvas._on_mousewheel(
                    types.SimpleNamespace(state=0x0001, delta=120, x=50, y=50)
                )
                self.assertGreater(app.canvas._pan_x, orig_pan_x)
                app.canvas._on_mousewheel(
                    types.SimpleNamespace(state=0x20000, delta=-120, x=50, y=50)
                )
                self.assertLess(app.canvas._pan_y, orig_pan_y)

                # Non-blocking Save & Next immediately advances to photo 1 while queueing photo 0
                app.save_current_crop(advance_next=True)
                self.assertEqual(app.current_index, 1)
                _wait_until(
                    root,
                    lambda: app.current_info is not None
                    and app.current_info.path.name == "02_gui_bayer.dng",
                )

                # Test Ctrl+Alt+Wheel back to photo 0 — remembered crop MUST be restored!
                app.canvas._on_mousewheel(
                    types.SimpleNamespace(state=0x0004 | 0x20000, delta=120, x=50, y=50)
                )
                self.assertEqual(app.current_index, 0)
                _wait_until(
                    root,
                    lambda: app.current_info is not None
                    and app.current_info.path.name == "01_gui_hdr.dng",
                )
                self.assertEqual(app.canvas.get_crop_rect(), CropRect(10, 10, 60, 40))

                # Wait for async save queue to finish and confirm no extra jump occurred
                self.assertTrue(app.save_queue.wait_idle(timeout=10.0))
                _wait_until(root, lambda: app.saved_counts.get(app.files[0].resolve(), 0) == 1)
                self.assertEqual(app.current_index, 0)

                # Test Save Dir Sync: follows work_dir, unlinks on manual edit, re-links on check
                other_work = work / "sub_album"
                other_work.mkdir()
                self.assertTrue(app.sync_output_dir)
                app.set_work_dir(other_work)
                self.assertEqual(app.output_dir, (other_work / "crop").resolve())

                custom_save = work / "my_custom_out"
                app.var_output_dir.set(str(custom_save))
                app._apply_output_dir_entry()
                self.assertFalse(app.sync_output_dir)
                self.assertFalse(app.var_sync_output.get())
                app.set_work_dir(work)
                self.assertEqual(app.output_dir, custom_save.resolve())

                app.var_sync_output.set(True)
                app._on_sync_output_toggled()
                self.assertTrue(app.sync_output_dir)
                self.assertEqual(app.output_dir, (work / "crop").resolve())

                # Reload photo 0 and test Exposure slider LUT + Auto-zoom on create + Undo restore
                _wait_until(root, lambda: app.current_info is not None)
                app._on_exposure_changed("1.5")
                self.assertEqual(app.canvas._exposure_ev, 1.5)
                app._reset_exposure()
                self.assertEqual(app.canvas._exposure_ev, 0.0)

                # Simulate canvas viewport & creating a small crop box -> auto-zooms to crop
                root.geometry("800x600")
                root.update()
                app.canvas.clear_crop()
                app.canvas.fit_to_window(user_action=False)
                pre_zoom = app.canvas._zoom
                pre_pan = (app.canvas._pan_x, app.canvas._pan_y)

                # Simulate drag-create of a small 30x20 box inside 128x96 image
                app.canvas._drag_mode = "create"
                app.canvas._drag_orig_rect = None
                app.canvas._crop_rect = CropRect(20, 20, 30, 20)
                app.canvas._on_left_release(types.SimpleNamespace())
                self.assertGreater(app.canvas._zoom, pre_zoom)

                # Clear crop without panning/zooming -> MUST restore original viewport!
                app.canvas.clear_crop()
                self.assertAlmostEqual(app.canvas._zoom, pre_zoom, places=4)
                self.assertAlmostEqual(app.canvas._pan_x, pre_pan[0], places=2)

                # Create again, then pan manually -> clear crop MUST NOT revert manual pan!
                app.canvas._drag_mode = "create"
                app.canvas._drag_orig_rect = None
                app.canvas._crop_rect = CropRect(20, 20, 30, 20)
                app.canvas._on_left_release(types.SimpleNamespace())
                app.canvas.pan_by(25.0, 15.0)
                zoom_after_pan = app.canvas._zoom
                pan_after_manual = app.canvas._pan_x
                app.canvas.clear_crop()
                self.assertAlmostEqual(app.canvas._zoom, zoom_after_pan, places=4)
                self.assertAlmostEqual(app.canvas._pan_x, pan_after_manual, places=2)

                saved = list(out_dir.glob("*.dng"))
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0].name, "01_gui_hdr-01.dng")
            finally:
                app.save_queue.shutdown(wait=False)
                root.destroy()


if __name__ == "__main__":
    unittest.main()
