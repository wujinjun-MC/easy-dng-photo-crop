from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dng_crop.core.models import CropMode, CropRect, DngSaveOptions, JpegPreviewSize
from dng_crop.core.save_queue import AsyncSaveQueue
from tests.dng_factory import create_float_hdr_dng


class TestAsyncSaveQueue(unittest.TestCase):
    def test_fifo_nonblocking_enqueue_and_sequential_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            src_path, _ = create_float_hdr_dng(work / "queued_hdr.dng")

            events: list[tuple[int, str]] = []
            save_queue = AsyncSaveQueue(
                on_job_update=lambda job: events.append((job.job_id, job.status)),
            )
            try:
                opts = DngSaveOptions(
                    lossless_compression=True,
                    embed_fast_load_data=False,
                    jpeg_preview=JpegPreviewSize.NONE,
                    backend="builtin",
                )
                j1 = save_queue.enqueue(
                    src_path,
                    CropRect(0, 0, 60, 40),
                    out_dir,
                    CropMode.PHYSICAL,
                    opts,
                )
                j2 = save_queue.enqueue(
                    src_path,
                    CropRect(10, 10, 50, 40),
                    out_dir,
                    CropMode.METADATA,
                    opts,
                )
                j3 = save_queue.enqueue(
                    src_path,
                    CropRect(20, 20, 40, 30),
                    out_dir,
                    CropMode.PHYSICAL,
                    opts,
                )
                self.assertEqual((j1.job_id, j2.job_id, j3.job_id), (1, 2, 3))

                finished = save_queue.wait_idle(timeout=15.0)
                self.assertTrue(finished)
                self.assertFalse(save_queue.is_busy())

                snap = save_queue.snapshot()
                self.assertEqual(snap["pending_count"], 0)
                self.assertEqual(snap["total_completed"], 3)
                self.assertEqual(snap["total_failed"], 0)

                saved_names = sorted(p.name for p in out_dir.glob("*.dng"))
                self.assertEqual(
                    saved_names,
                    ["queued_hdr-01.dng", "queued_hdr-02.dng", "queued_hdr-03.dng"],
                )
            finally:
                save_queue.shutdown(wait=True)


if __name__ == "__main__":
    unittest.main()
