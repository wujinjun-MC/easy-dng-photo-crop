from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dng_crop.core.models import CropMode
from dng_crop.web.server import create_app
from tests.dng_factory import create_bayer_cfa_dng, create_float_hdr_dng


class TestWebApi(unittest.TestCase):
    def test_web_api_full_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out_dir = work / "crop"
            create_bayer_cfa_dng(work / "alpha.dng")
            create_float_hdr_dng(work / "beta_hdr.dng")

            app = create_app(
                work_dir=work,
                output_dir=out_dir,
                default_mode=CropMode.PHYSICAL,
            )
            client = app.test_client()

            # Home HTML
            home = client.get("/")
            self.assertEqual(home.status_code, 200)
            self.assertIn(b"Easy DNG Crop", home.data)

            # State listing (localhost default + remote detection + mtime_ns)
            state = client.get("/api/state").get_json()
            self.assertEqual([f["name"] for f in state["files"]], ["alpha.dng", "beta_hdr.dng"])
            self.assertEqual(state["mode"], "physical")
            self.assertFalse(state["is_remote"])
            self.assertGreater(state["files"][0]["mtime_ns"], 0)

            remote_state = client.get(
                "/api/state",
                environ_base={"REMOTE_ADDR": "192.168.1.42"},
            ).get_json()
            self.assertTrue(remote_state["is_remote"])

            # Info endpoint
            info_res = client.get("/api/files/beta_hdr.dng/info").get_json()
            self.assertTrue(info_res["info"]["hdr_info"]["is_float_hdr"])
            self.assertEqual(info_res["next_output_name"], "beta_hdr-01.dng")

            # Preview endpoint: tier=thumb & tier=full + ETag 304 caching
            thumb_res = client.get("/api/files/beta_hdr.dng/preview?tier=thumb")
            self.assertEqual(thumb_res.status_code, 200)
            self.assertEqual(thumb_res.mimetype, "image/jpeg")
            self.assertTrue(thumb_res.data.startswith(b"\xff\xd8"))
            thumb_etag = thumb_res.headers.get("ETag")
            self.assertIsNotNone(thumb_etag)
            thumb_304 = client.get(
                "/api/files/beta_hdr.dng/preview?tier=thumb",
                headers={"If-None-Match": thumb_etag},
            )
            self.assertEqual(thumb_304.status_code, 304)

            prev_res = client.get("/api/files/beta_hdr.dng/preview?tier=full&max_dim=512")
            self.assertEqual(prev_res.status_code, 200)
            self.assertEqual(prev_res.mimetype, "image/jpeg")
            self.assertTrue(prev_res.data.startswith(b"\xff\xd8"))

            # Path traversal rejection
            bad_res = client.get("/api/files/../alpha.dng/info")
            self.assertEqual(bad_res.status_code, 404)

            # Crop physical -> -01.dng
            crop1 = client.post(
                "/api/crop",
                json={
                    "filename": "beta_hdr.dng",
                    "rect": {"x": 10, "y": 10, "width": 60, "height": 40},
                    "mode": "physical",
                },
            ).get_json()
            self.assertEqual(crop1["result"]["output_filename"], "beta_hdr-01.dng")
            self.assertEqual(crop1["next_output_name"], "beta_hdr-02.dng")
            self.assertEqual(crop1["saved_count"], 1)

            # Crop metadata -> -02.dng
            crop2 = client.post(
                "/api/crop",
                json={
                    "filename": "beta_hdr.dng",
                    "rect": {"x": 20, "y": 10, "width": 50, "height": 40},
                    "mode": "metadata",
                },
            ).get_json()
            self.assertEqual(crop2["result"]["output_filename"], "beta_hdr-02.dng")
            self.assertEqual(crop2["saved_count"], 2)

            # Async enqueue endpoint (/api/crop/enqueue -> 202 + /api/queue)
            enq_res = client.post(
                "/api/crop/enqueue",
                json={
                    "filename": "beta_hdr.dng",
                    "rect": {"x": 5, "y": 5, "width": 40, "height": 30},
                    "mode": "physical",
                    "dng_save": {"backend": "builtin", "jpeg_preview": "none", "embed_fast_load_data": False},
                },
            )
            self.assertEqual(enq_res.status_code, 202)
            self.assertTrue(app.config["DNG_STATE"].save_queue.wait_idle(timeout=10.0))
            q_data = client.get("/api/queue").get_json()
            self.assertEqual(q_data["queue"]["pending_count"], 0)
            self.assertEqual(q_data["queue"]["total_completed"], 1)
            self.assertEqual(q_data["saved_counts"]["beta_hdr.dng"], 3)

            # Directory browser API
            fs_res = client.get(f"/api/fs/list?path={work}").get_json()
            self.assertEqual(fs_res["dng_count"], 2)
            self.assertTrue(any(d["name"] == "crop" for d in fs_res["subdirs"]))

            # Changing output folder (unlinks sync), re-enabling sync, & exposure persistence
            custom_out = work / "exports"
            yaml_path = work / "web_cfg.yaml"
            app.config["DNG_STATE"].app_config.config_path = yaml_path
            cfg_res = client.post(
                "/api/config",
                json={
                    "output_dir": str(custom_out),
                    "dng_save": {
                        "lossless_compression": True,
                        "embed_fast_load_data": False,
                        "jpeg_preview": "medium",
                        "hdr_mode": "full",
                        "exposure": -1.25,
                    },
                    "persist": True,
                },
            ).get_json()
            self.assertEqual(Path(cfg_res["output_dir"]), custom_out.resolve())
            self.assertFalse(cfg_res["sync_output_dir"])
            self.assertFalse(cfg_res["dng_save"]["embed_fast_load_data"])
            self.assertEqual(cfg_res["dng_save"]["jpeg_preview"], "medium")
            self.assertEqual(cfg_res["dng_save"]["exposure"], -1.25)
            self.assertTrue(yaml_path.is_file())

            # Re-checking sync_output_dir snaps output_dir back to <work_dir>/crop
            relink_res = client.post(
                "/api/config",
                json={"sync_output_dir": True},
            ).get_json()
            self.assertTrue(relink_res["sync_output_dir"])
            self.assertEqual(Path(relink_res["output_dir"]), (work / "crop").resolve())


if __name__ == "__main__":
    unittest.main()
