from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dng_crop.core.geometry import (
    align_raw_crop_for_cfa,
    compute_sensor_crop_rect,
    display_rect_to_unoriented_rect,
    oriented_size,
    unoriented_rect_to_display_rect,
)
from dng_crop.core.models import CropRect
from dng_crop.core.preview import apply_orientation


class TestGeometry(unittest.TestCase):
    def test_all_eight_orientations_match_pil_crop(self) -> None:
        w, h = 40, 28
        # Build unique pixel-coordinate encoded RGB image
        yy, xx = np.indices((h, w), dtype=np.uint8)
        rgb = np.stack([xx * 5, yy * 7, (xx + yy) * 3], axis=-1)
        sensor_img = Image.fromarray(rgb, mode="RGB")

        for orientation in range(1, 9):
            disp_img = apply_orientation(sensor_img, orientation)
            disp_w, disp_h = oriented_size(w, h, orientation)
            self.assertEqual(disp_img.size, (disp_w, disp_h))

            # Pick an asymmetric rectangle in display coordinates
            rect = CropRect(x=5, y=3, width=14, height=11)
            sx0, sy0, sx1, sy1 = display_rect_to_unoriented_rect(rect, w, h, orientation)

            # Cropping the unoriented image and then orienting MUST match cropping display image
            cropped_sensor = sensor_img.crop((sx0, sy0, sx1, sy1))
            reoriented = apply_orientation(cropped_sensor, orientation)
            direct_disp = disp_img.crop((rect.x, rect.y, rect.x2, rect.y2))
            self.assertTrue(
                np.array_equal(np.asarray(reoriented), np.asarray(direct_disp)),
                msg=f"Orientation {orientation} mismatch",
            )

            # Round-trip back to display coordinates
            back = unoriented_rect_to_display_rect((sx0, sy0, sx1, sy1), w, h, orientation)
            self.assertEqual(back, rect)

    def test_cfa_alignment_preserves_exact_crop_and_even_phase(self) -> None:
        # Odd coordinates on 2x2 Bayer CFA with ActiveArea (4, 4, 116, 156)
        raw_rect = (15, 19, 84, 72)
        active_area = (4, 4, 116, 156)
        slice_rect, new_origin, new_size = align_raw_crop_for_cfa(
            raw_rect=raw_rect,
            active_area=active_area,
            raw_width=160,
            raw_height=120,
            cfa_repeat_dim=(2, 2),
        )
        sx0, sy0, sx1, sy1 = slice_rect
        # Slice start relative to ActiveArea must be divisible by 2
        self.assertEqual((sx0 - 4) % 2, 0)
        self.assertEqual((sy0 - 4) % 2, 0)
        # Exact user crop preserved via DefaultCropOrigin + DefaultCropSize
        self.assertEqual(sx0 + new_origin[0], raw_rect[0])
        self.assertEqual(sy0 + new_origin[1], raw_rect[1])
        self.assertEqual(new_size, (raw_rect[2] - raw_rect[0], raw_rect[3] - raw_rect[1]))

    def test_sensor_crop_composition_with_existing_crop(self) -> None:
        active_area = (10, 20, 110, 220)  # 200 x 100
        origin = (8.0, 6.0)
        size = (100.0, 60.0)
        # Portrait orientation 6 -> display size is 60 x 100
        rect = CropRect(x=10, y=20, width=30, height=40)
        rx0, ry0, rx1, ry1 = compute_sensor_crop_rect(
            display_rect=rect,
            active_area=active_area,
            default_crop_origin=origin,
            default_crop_size=size,
            orientation=6,
        )
        self.assertEqual((rx1 - rx0, ry1 - ry0), (40, 30))
        self.assertGreaterEqual(rx0, 20)
        self.assertGreaterEqual(ry0, 10)
        self.assertLessEqual(rx1, 220)
        self.assertLessEqual(ry1, 110)


if __name__ == "__main__":
    unittest.main()
