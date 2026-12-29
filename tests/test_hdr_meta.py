from __future__ import annotations

import math
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dng_crop.core.hdr_meta import (
    OPCODE_FIX_VIGNETTE_RADIAL,
    OPCODE_GAIN_MAP,
    pack_opcode_list,
    parse_opcode_list,
    remap_opcode_list,
    remap_profile_gain_table_map,
    strip_xmp_crop_tags,
)
from tests.dng_factory import (
    make_gain_map_opcode_params,
    make_profile_gain_table_map,
    make_vignette_opcode_params,
)


def _eval_pgtm(blob: bytes, u: float, v: float, n_idx: int = 0) -> float:
    """Bilinearly evaluate ProfileGainTableMap at normalized active-area coord (u, v)."""
    pv, ph = struct.unpack_from(">II", blob, 0)
    sv, sh, ov, oh = struct.unpack_from(">dddd", blob, 8)
    pn = struct.unpack_from(">I", blob, 40)[0]
    table = struct.unpack_from(f">{pv * ph * pn}f", blob, 64)

    gv = (v - ov) / sv
    gh = (u - oh) / sh
    v0 = max(0, min(pv - 2, int(math.floor(gv))))
    h0 = max(0, min(ph - 2, int(math.floor(gh))))
    fv = gv - v0
    fh = gh - h0

    def at(vi: int, hi: int) -> float:
        return table[(vi * ph + hi) * pn + n_idx]

    top = at(v0, h0) * (1 - fh) + at(v0, h0 + 1) * fh
    bot = at(v0 + 1, h0) * (1 - fh) + at(v0 + 1, h0 + 1) * fh
    return top * (1 - fv) + bot * fv


def _eval_vignette(params: bytes, x_px: float, y_px: float, w: float, h: float) -> float:
    k0, k1, k2, k3, k4, cx, cy = struct.unpack_from(">7d", params, 0)
    cx_px = cx * w
    cy_px = cy * h
    corners = ((0.0, 0.0), (w, 0.0), (0.0, h), (w, h))
    m = max(math.hypot(px - cx_px, py - cy_px) for px, py in corners)
    r2 = ((x_px - cx_px) ** 2 + (y_px - cy_px) ** 2) / (m ** 2)
    return 1.0 + k0 * r2 + k1 * (r2 ** 2) + k2 * (r2 ** 3) + k3 * (r2 ** 4) + k4 * (r2 ** 5)


class TestHdrMeta(unittest.TestCase):
    def test_profile_gain_table_map_exact_physical_equivalence(self) -> None:
        old_aa = (0, 0, 200, 300)
        new_slice = (60, 40, 210, 160)  # 150 x 120 cropped window
        orig_blob = make_profile_gain_table_map(points_v=12, points_h=16, points_n=2)
        new_blob = remap_profile_gain_table_map(orig_blob, old_aa, new_slice)

        # Sample arbitrary sensor coordinates inside the cropped region
        for px, py in ((65, 45), (120, 95), (205, 155), (135, 100)):
            u_old = px / 300.0
            v_old = py / 200.0
            u_new = (px - 60) / 150.0
            v_new = (py - 40) / 120.0
            for n_idx in (0, 1):
                g_old = _eval_pgtm(orig_blob, u_old, v_old, n_idx)
                g_new = _eval_pgtm(new_blob, u_new, v_new, n_idx)
                self.assertAlmostEqual(g_old, g_new, places=5)

    def test_opcode_gainmap_and_vignette_exact_equivalence(self) -> None:
        old_aa = (0, 0, 200, 300)
        new_slice = (50, 30, 220, 170)  # 170 x 140

        gm_params = make_gain_map_opcode_params(0, 0, 200, 300)
        vig_params = make_vignette_opcode_params(0.48, 0.52)
        blob = pack_opcode_list(
            [
                (OPCODE_GAIN_MAP, 0x01030000, 0, gm_params),
                (OPCODE_FIX_VIGNETTE_RADIAL, 0x01030000, 0, vig_params),
            ]
        )

        new_blob, warnings = remap_opcode_list(blob, old_aa, new_slice)
        self.assertEqual(warnings, [])
        ops = parse_opcode_list(new_blob)
        self.assertEqual(len(ops), 2)

        # Check GainMap rect & non-negative [0, 1] resampled origin
        new_gm = ops[0][3]
        top, left, bottom, right = struct.unpack_from(">IIII", new_gm, 0)
        self.assertEqual((top, left, bottom, right), (0, 0, 140, 170))
        _, _, sv, sh, ov, oh = struct.unpack_from(">IIdddd", new_gm, 32)
        self.assertGreaterEqual(ov, 0.0)
        self.assertGreaterEqual(oh, 0.0)
        self.assertGreater(sv, 0.0)
        self.assertGreater(sh, 0.0)

        # Check FixVignetteRadial gain equivalence at physical pixels inside crop
        new_vig = ops[1][3]
        for px, py in ((60.0, 40.0), (140.0, 100.0), (210.0, 165.0)):
            val_old = _eval_vignette(vig_params, px, py, 300.0, 200.0)
            val_new = _eval_vignette(new_vig, px - 50.0, py - 30.0, 170.0, 140.0)
            self.assertAlmostEqual(val_old, val_new, places=6)

    def test_four_channel_bayer_gainmap_preserves_pitch_phase_and_values(self) -> None:
        """Regression test: 4-channel Bayer GainMaps (pitch 2x2) must keep R/G1/G2/B phase."""
        old_aa = (0, 0, 3072, 4096)
        new_slice = (48, 64, 4048, 3072)  # crop_left=48 (even), crop_top=64 (even)

        def make_channel_gm(top: int, left: int, base_gain: float) -> bytes:
            pv, ph = 5, 5
            hdr = struct.pack(
                ">IIIIIIIIIIddddI",
                top,
                left,
                3072,
                4096,
                0,
                1,
                2,
                2,
                pv,
                ph,
                1.0 / (pv - 1),
                1.0 / (ph - 1),
                0.0,
                0.0,
                1,
            )
            gains = [base_gain + 0.2 * v + 0.1 * h for v in range(pv) for h in range(ph)]
            return hdr + struct.pack(f">{len(gains)}f", *gains)

        blob = pack_opcode_list(
            [
                (OPCODE_GAIN_MAP, 0x01030000, 0, make_channel_gm(0, 0, 1.0)),  # R
                (OPCODE_GAIN_MAP, 0x01030000, 0, make_channel_gm(0, 1, 2.0)),  # G1
                (OPCODE_GAIN_MAP, 0x01030000, 0, make_channel_gm(1, 0, 3.0)),  # G2
                (OPCODE_GAIN_MAP, 0x01030000, 0, make_channel_gm(1, 1, 4.0)),  # B
            ]
        )

        new_blob, warnings = remap_opcode_list(blob, old_aa, new_slice)
        self.assertEqual(warnings, [])
        ops = parse_opcode_list(new_blob)
        self.assertEqual(len(ops), 4)

        expected_phases = [(0, 0), (0, 1), (1, 0), (1, 1)]
        for idx, (exp_t, exp_l) in enumerate(expected_phases):
            params = ops[idx][3]
            t, l, b, r, _, _, rp, cp, pv, ph, sv, sh, ov, oh, mp = struct.unpack_from(
                ">IIIIIIIIIIddddI",
                params,
                0,
            )
            self.assertEqual((t, l), (exp_t, exp_l), msg=f"Channel {idx} phase corrupted")
            self.assertEqual((rp, cp), (2, 2))
            self.assertEqual(ov, 0.0)
            self.assertEqual(oh, 0.0)
            self.assertAlmostEqual(sv, 1.0 / (pv - 1), places=6)
            self.assertAlmostEqual(sh, 1.0 / (ph - 1), places=6)
            self.assertEqual(b, 3008)
            self.assertEqual(r, 4000)

    def test_strip_xmp_crop_preserves_hdrgm(self) -> None:
        raw_xmp = (
            b'<rdf:Description hdrgm:GainMapMax="3.5" crs:HasCrop="True" '
            b'crs:CropTop="0.2" apple:HDRHeadroom="2.8"/>'
        )
        cleaned = strip_xmp_crop_tags(raw_xmp)
        self.assertIn(b'hdrgm:GainMapMax="3.5"', cleaned)
        self.assertIn(b'apple:HDRHeadroom="2.8"', cleaned)
        self.assertNotIn(b"crs:HasCrop", cleaned)
        self.assertNotIn(b"crs:CropTop", cleaned)


if __name__ == "__main__":
    unittest.main()
