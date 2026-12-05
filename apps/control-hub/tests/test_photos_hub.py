"""Unit and API tests for Phase 3B Photos Hub, ML scheduler, XMP parser, and folder health."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sys

HUB_DIR = Path(__file__).resolve().parents[1]
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import server  # noqa: E402
from widgets import cron_tasks, photos_hub  # noqa: E402


class TestPhotosHub(unittest.TestCase):
    def setUp(self) -> None:
        self.app = server.create_app()
        self.token = self.app.config["CONTROL_HUB_TOKEN"]
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.client = self.app.test_client()

    def test_ml_cron_parse_write_and_disable_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cron_file = str(Path(tmp) / "immich-ml")
            photos_hub.write_ml_cron_file(cron_file, True, "06:15", "11:30")
            parsed = photos_hub.parse_ml_cron_file(cron_file)
            self.assertTrue(parsed["exists"])
            self.assertTrue(parsed["enabled"])
            self.assertEqual(parsed["start_time"], "06:15")
            self.assertEqual(parsed["stop_time"], "11:30")

            # Cron tasks widget reflects enabled schedule
            sched, _ = cron_tasks._parse_immich_ml_schedule(cron_file, "IST")
            self.assertIn("06:15 (Start)", sched)
            self.assertIn("11:30 (Stop)", sched)

            # Now pause the schedule and confirm DISABLED state propagates
            photos_hub.write_ml_cron_file(cron_file, False, "06:15", "11:30")
            paused = photos_hub.parse_ml_cron_file(cron_file)
            self.assertFalse(paused["enabled"])
            self.assertEqual(paused["start_time"], "06:15")
            self.assertEqual(paused["stop_time"], "11:30")

            sched_paused, _ = cron_tasks._parse_immich_ml_schedule(cron_file, "IST")
            self.assertIn("Disabled (was 06:15", sched_paused)

    def test_ml_cron_validation_rejects_bad_or_equal_times(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cron_file = str(Path(tmp) / "immich-ml")
            with mock.patch.object(photos_hub, "IMMICH_ML_CRON_FILE", cron_file):
                r1 = self.client.post(
                    "/api/photos/ml/schedule",
                    headers=self.headers,
                    json={"enabled": True, "start_time": "25:00", "stop_time": "10:00"},
                )
                self.assertEqual(r1.status_code, 400)

                r2 = self.client.post(
                    "/api/photos/ml/schedule",
                    headers=self.headers,
                    json={"enabled": True, "start_time": "06:00", "stop_time": "06:00"},
                )
                self.assertEqual(r2.status_code, 400)

                r3 = self.client.post(
                    "/api/photos/ml/schedule",
                    headers=self.headers,
                    json={"enabled": True, "start_time": "05:30", "stop_time": "09:45"},
                )
                self.assertEqual(r3.status_code, 200)
                body = r3.get_json()
                self.assertTrue(body["ok"])
                self.assertEqual(body["schedule"]["start_time"], "05:30")
                self.assertEqual(body["schedule"]["stop_time"], "09:45")

    def test_parse_face_export_status_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "backup.log"
            cache_file = Path(tmp) / "cache.json"
            cache_file.write_text(json.dumps({"a": ["Alice"], "b": ["Bob"]}), encoding="utf-8")

            log_file.write_text(
                "\n".join([
                    "Starting Immich Backup: Tue Nov 24 22:00:01 IST 2026",
                    "[1/4] Running Face-to-XMP Exporter...",
                    "Found 1200 assets with named faces.",
                    "Pending export: 14 assets (skipped 1186 cached).",
                    "Batch export completed successfully!",
                    "[2/4] Creating PostgreSQL database dump...",
                ]),
                encoding="utf-8",
            )
            res = photos_hub.parse_face_export_status(str(log_file), str(cache_file), "IST")
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["files_written"], 14)
            self.assertEqual(res["cached_skipped"], 1186)
            self.assertEqual(res["errors"], 0)
            self.assertIn("Tue Nov 24", res["last_run"])

            # Error/warning block overwrites previous status
            log_file.write_text(
                "\n".join([
                    "Starting Immich Backup: Wed Nov 25 22:00:01 IST 2026",
                    "[1/4] Running Face-to-XMP Exporter...",
                    "Found 1200 assets with named faces.",
                    "Pending export: 2 assets (skipped 1198 cached).",
                    "ExifTool had warnings/errors: permission denied",
                    "[2/4] Creating PostgreSQL database dump...",
                ]),
                encoding="utf-8",
            )
            err_res = photos_hub.parse_face_export_status(str(log_file), str(cache_file), "IST")
            self.assertEqual(err_res["status"], "warning")
            self.assertEqual(err_res["errors"], 1)
            self.assertIn("ExifTool had warnings/errors", err_res["error_detail"])

    def test_probe_folder_health_missing_and_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            upload_dir = Path(tmp) / "upload"
            upload_dir.mkdir()
            (upload_dir / "sample.jpg").write_bytes(b"img")

            ok = photos_hub.probe_folder_health(str(upload_dir), "Upload Folder", "upload")
            self.assertTrue(ok["exists"])
            self.assertTrue(ok["readable"])
            self.assertEqual(ok["status"], "healthy")
            self.assertEqual(ok["unreadable_count"], 0)
            self.assertGreater(ok["total_gb"], 0)

            missing = photos_hub.probe_folder_health(str(Path(tmp) / "missing"), "External", "external")
            self.assertFalse(missing["exists"])
            self.assertEqual(missing["status"], "missing")

    def test_photos_overview_and_ml_action_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            upload_dir = Path(tmp) / "upload"
            upload_dir.mkdir()
            cron_file = Path(tmp) / "immich-ml"
            photos_hub.write_ml_cron_file(str(cron_file), True, "06:05", "10:00")

            fake_meta = {
                "disk_size": "264.3 GB",
                "disk_partial": False,
                "disk_reason": None,
                "photos_free_gb": 512.0,
                "photos_total_gb": 1800.0,
                "assets": {
                    "total_assets": 35765,
                    "photos_count": 33400,
                    "videos_count": 2365,
                    "named_people": 12,
                    "unhidden_people": 18,
                    "assets_with_named_faces": 18904,
                    "total_face_instances": 42000,
                    "offline_assets": 0,
                    "pending_faces": 49,
                    "pending_metadata": 2,
                    "users": [
                        {"name": "Hemonesh", "assets": 35762, "used_bytes": 281570581686, "quota_bytes": None},
                    ],
                    "libraries": [
                        {"name": "Stills", "paths": [str(upload_dir)], "refreshed_at": "2026-11-25T07:30:00Z", "assets": 100, "offline_assets": 0},
                    ],
                },
            }
            fake_redis = {
                "available": True,
                "total_active": 1,
                "total_waiting": 4,
                "total_delayed": 0,
                "total_failed": 0,
                "queues": [{"id": "faceDetection", "label": "Face Detection", "waiting": 4, "active": 1, "delayed": 0, "failed": 0}],
            }

            with mock.patch.object(photos_hub, "fetch_immich_library_telemetry", return_value=fake_meta), \
                 mock.patch.object(photos_hub, "_query_redis_queues", return_value=fake_redis), \
                 mock.patch.object(photos_hub, "IMMICH_ML_CRON_FILE", str(cron_file)), \
                 mock.patch.object(photos_hub, "PHOTO_UPLOAD_DIR", str(upload_dir)), \
                 mock.patch.object(photos_hub, "HDD_MEMORIES", str(upload_dir)), \
                 mock.patch.object(photos_hub.subprocess, "run") as mock_run:
                mock_run.return_value = mock.Mock(returncode=0, stdout="true\n", stderr="")
                resp = self.client.get("/api/photos/overview", headers=self.headers)
                self.assertEqual(resp.status_code, 200)
                data = resp.get_json()
                self.assertTrue(data["installed"])
                self.assertEqual(data["library"]["offline_assets"], 0)
                self.assertEqual(len(data["users"]), 1)
                self.assertEqual(data["ml"]["queue"]["active"], 1)
                self.assertEqual(data["ml"]["schedule"]["start_time"], "06:05")

                # Invalid ML action returns 400; valid start returns 200
                bad = self.client.post("/api/photos/ml/action", headers=self.headers, json={"action": "restart"})
                self.assertEqual(bad.status_code, 400)

                act = self.client.post("/api/photos/ml/action", headers=self.headers, json={"action": "start"})
                self.assertEqual(act.status_code, 200)
                self.assertTrue(act.get_json()["ok"])

    def _sample_album_map(self, root: Path) -> Path:
        map_path = root / "album_folder_map.json"
        map_path.write_text(
            json.dumps({
                "owner_id": "00000000-0000-0000-0000-000000000001",
                "api_base_url": "http://127.0.0.1:2283",
                "timezone_offset": "+00:00",
                "albums": [
                    {
                        "album_id": "00000000-0000-0000-0000-000000000101",
                        "album_name": "Trips / Summer 2025",
                        "folder_prefix": "/mnt/photos/Trips/Summer 2025/",
                        "spaces": ["Family Memories > Trips", "All Photos > Trips"],
                    },
                    {
                        "album_id": "00000000-0000-0000-0000-000000000102",
                        "album_name": "Events / Birthday",
                        "folder_prefix": "/mnt/photos/Events/Birthday/",
                        "spaces": ["Family Memories > Events"],
                    },
                ],
                "watch_roots": [
                    {"root_path": "/mnt/photos/Trips/", "name_prefix": "Trips / ", "spaces": []},
                ],
                "extractor": {
                    "phone_folders": {
                        "alice": {"label": "Alice Phone", "path": "/mnt/photos/Phones/Alice/"},
                        "bob": {"label": "Bob Phone", "path": "/mnt/photos/Phones/Bob/"},
                    },
                    "categories": {
                        "trips": {
                            "aliases": ["trip"],
                            "root": "/mnt/photos/Trips",
                            "library_ids": ["00000000-0000-0000-0000-000000000401"],
                            "album_prefix": "Trips / ",
                            "spaces": "Family Memories > Trips, All Photos > Trips",
                        },
                        "events": {
                            "aliases": ["event"],
                            "root": "/mnt/photos/Events",
                            "library_ids": ["00000000-0000-0000-0000-000000000401"],
                            "album_prefix": "Events / ",
                            "spaces": "Family Memories > Events",
                        },
                    },
                },
            }),
            encoding="utf-8",
        )
        return map_path

    def test_photo_albums_status_hides_when_unconfigured_and_renders_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_map = str(root / "missing.json")
            missing_cron = str(root / "missing.cron")
            with mock.patch.object(photos_hub, "PHOTO_ALBUM_MAP_FILE", missing_map), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_CRON_FILE", missing_cron):
                r = self.client.get("/api/photos/albums/status", headers=self.headers)
                self.assertEqual(r.status_code, 200)
                body = r.get_json()
                self.assertFalse(body["installed"])
                self.assertEqual(body["status"], "not_configured")

            map_path = self._sample_album_map(root)
            status_path = root / "status.json"
            status_path.write_text(
                json.dumps({
                    "status": "ok",
                    "last_run": "2026-12-05T12:45:00+00:00",
                    "albums_mapped": 2,
                    "watch_roots_count": 1,
                    "albums_created": 0,
                    "albums_touched": 1,
                    "assets_added": 4,
                    "errors": 0,
                    "missing_albums": [],
                    "history": [
                        {
                            "timestamp": "2026-12-05T12:45:00+00:00",
                            "status": "ok",
                            "albums_created": 0,
                            "assets_added": 4,
                            "albums_touched": 1,
                            "errors": 0,
                        }
                    ],
                }),
                encoding="utf-8",
            )
            cron_path = root / "immich-album-sync"
            cron_path.write_text(
                f"*/15 * * * * root /usr/bin/flock -n /tmp/l /usr/bin/python3 /opt/s/sync_folder_albums.py --config {map_path}\n",
                encoding="utf-8",
            )
            fake_script = root / "extract_to_album.py"
            fake_script.write_text("# stub\n", encoding="utf-8")
            fake_helper = root / "homelab-photo-albums"
            fake_helper.write_text("# stub\n", encoding="utf-8")

            # Empty PHOTO_ALBUM_MAP_FILE still discovers --config from cron file
            with mock.patch.object(photos_hub, "PHOTO_ALBUM_MAP_FILE", ""), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_STATUS_FILE", str(status_path)), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_CRON_FILE", str(cron_path)), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_LOCK_FILE", str(root / "lock")), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_HELPER", str(fake_helper)), \
                 mock.patch.object(photos_hub, "PHOTO_EXTRACT_SCRIPT", str(fake_script)):
                r2 = self.client.get("/api/photos/albums/status", headers=self.headers)
                self.assertEqual(r2.status_code, 200)
                data = r2.get_json()
                self.assertTrue(data["installed"])
                self.assertEqual(data["status"], "synced")
                self.assertEqual(data["albums_mapped"], 2)
                self.assertEqual(data["watch_roots_count"], 1)
                self.assertTrue(data["schedule"]["enabled"])
                self.assertEqual(data["schedule"]["interval_minutes"], 15)
                self.assertEqual(data["space_filters"], ["Family Memories", "All Photos"])
                self.assertTrue(data["extractor"]["available"])
                self.assertEqual(len(data["extractor"]["categories"]), 2)
                self.assertEqual(len(data["extractor"]["phones"]), 2)

    def test_photo_albums_sync_and_schedule_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            map_path = self._sample_album_map(root)
            fake_helper = root / "homelab-photo-albums"
            fake_helper.write_text("# stub\n", encoding="utf-8")
            cron_path = root / "immich-album-sync"

            with mock.patch.object(photos_hub, "PHOTO_ALBUM_MAP_FILE", str(map_path)), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_HELPER", str(fake_helper)), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_CRON_FILE", str(cron_path)), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_LOCK_FILE", str(root / "lock")):
                # Schedule rejects arbitrary cron strings, bad intervals, and non-boolean enabled
                for bad_payload in (
                    {"enabled": True, "interval_minutes": "*/5 * * * *"},
                    {"enabled": True, "interval_minutes": 7},
                    {"enabled": True, "interval_minutes": True},
                    {"enabled": "yes", "interval_minutes": 15},
                ):
                    r_bad = self.client.post("/api/photos/albums/schedule", headers=self.headers, json=bad_payload)
                    self.assertEqual(r_bad.status_code, 400, f"Expected 400 for {bad_payload}")

                # Valid schedule invokes helper with allowlisted args
                with mock.patch.object(photos_hub.subprocess, "run") as m_run:
                    m_run.return_value = mock.Mock(returncode=0, stdout=json.dumps({"ok": True}), stderr="")
                    r_ok = self.client.post(
                        "/api/photos/albums/schedule",
                        headers=self.headers,
                        json={"enabled": True, "interval_minutes": 30},
                    )
                    self.assertEqual(r_ok.status_code, 200)
                    called = m_run.call_args[0][0]
                    self.assertEqual(called, ["sudo", str(fake_helper), "schedule", "enable", "30"])

                # Sync returns 409 when lock is held
                with mock.patch.object(photos_hub, "_is_album_lock_held", return_value=True):
                    r_busy = self.client.post("/api/photos/albums/sync", headers=self.headers)
                    self.assertEqual(r_busy.status_code, 409)

                # Sync runs helper and returns summary
                with mock.patch.object(photos_hub, "_is_album_lock_held", return_value=False), \
                     mock.patch.object(photos_hub.subprocess, "run") as m_sync:
                    m_sync.return_value = mock.Mock(
                        returncode=0,
                        stdout=json.dumps({"ok": True, "summary": {"albums_created": 1, "assets_added": 12}}),
                        stderr="",
                    )
                    r_sync = self.client.post("/api/photos/albums/sync", headers=self.headers)
                    self.assertEqual(r_sync.status_code, 200)
                    self.assertTrue(r_sync.get_json()["ok"])
                    self.assertIn("1 new album", r_sync.get_json()["message"])

    def test_photo_albums_extract_preview_validation_and_apply_jobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            map_path = self._sample_album_map(root)
            fake_script = root / "extract_to_album.py"
            fake_script.write_text("# stub\n", encoding="utf-8")
            fake_helper = root / "homelab-photo-albums"
            fake_helper.write_text("# stub\n", encoding="utf-8")
            jobs_dir = root / "jobs"

            with mock.patch.object(photos_hub, "PHOTO_ALBUM_MAP_FILE", str(map_path)), \
                 mock.patch.object(photos_hub, "PHOTO_EXTRACT_SCRIPT", str(fake_script)), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_HELPER", str(fake_helper)), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_JOBS_DIR", str(jobs_dir)), \
                 mock.patch.object(photos_hub, "PHOTO_ALBUM_LOCK_FILE", str(root / "lock")):
                # Invalid inputs must be rejected with 400
                bad_cases = [
                    {"category": "trips", "name": "../escape", "from": "2025-07-01", "to": "2025-07-02"},
                    {"category": "trips", "name": "a/b", "from": "2025-07-01", "to": "2025-07-02"},
                    {"category": "trips", "name": ".hidden", "from": "2025-07-01", "to": "2025-07-02"},
                    {"category": "trips", "name": "   ", "from": "2025-07-01", "to": "2025-07-02"},
                    {"category": "unknown_cat", "name": "Goa", "from": "2025-07-01", "to": "2025-07-02"},
                    {"category": "trips", "name": "Goa", "from": "2025-07-05", "to": "2025-07-01"},
                    {"category": "trips", "name": "Goa", "from": "2025-07-01", "to": "2025-07-02", "phones": ["ghost"]},
                    {"category": "trips", "name": "Goa", "from": "2025-07-01", "to": "2025-07-02", "pad_minutes": -1},
                ]
                for payload in bad_cases:
                    resp = self.client.post("/api/photos/albums/extract/preview", headers=self.headers, json=payload)
                    self.assertEqual(resp.status_code, 400, f"Expected 400 for {payload}")

                # Valid preview invokes extract_to_album.py read-only (no --apply)
                preview_stub = {
                    "ok": True,
                    "applied": False,
                    "preview": {
                        "total_matched": 5,
                        "photos_count": 4,
                        "videos_count": 1,
                        "target_album": "Trips / Goa 2025",
                        "target_folder": "/mnt/photos/Trips/Goa 2025/",
                        "formats": {"jpg": 4, "mp4": 1},
                        "by_phone": {"Alice Phone": {"IMAGE": 4, "VIDEO": 1}},
                        "named_face_assets": 2,
                        "xmp_sidecars_on_disk": 1,
                        "nearest_before": [],
                        "nearest_after": [],
                    },
                }
                with mock.patch.object(photos_hub.subprocess, "run") as m_prev:
                    m_prev.return_value = mock.Mock(returncode=0, stdout=json.dumps(preview_stub), stderr="")
                    r_prev = self.client.post(
                        "/api/photos/albums/extract/preview",
                        headers=self.headers,
                        json={
                            "category": "trips",
                            "name": "Goa 2025",
                            "from": "2025-07-01 09:00",
                            "to": "2025-07-03 20:00",
                            "phones": ["alice"],
                        },
                    )
                    self.assertEqual(r_prev.status_code, 200)
                    self.assertEqual(r_prev.get_json()["preview"]["total_matched"], 5)
                    cmd = m_prev.call_args[0][0]
                    self.assertNotIn("--apply", cmd)
                    self.assertIn("--json", cmd)

                # Apply returns 409 when lock is held
                valid_apply = {
                    "category": "trips",
                    "name": "Goa 2025",
                    "from": "2025-07-01",
                    "to": "2025-07-03",
                    "phones": ["alice"],
                }
                with mock.patch.object(photos_hub, "_is_album_lock_held", return_value=True):
                    r_busy = self.client.post("/api/photos/albums/extract/apply", headers=self.headers, json=valid_apply)
                    self.assertEqual(r_busy.status_code, 409)

                # Valid apply returns 202, spawns helper, and job endpoint serves status
                with mock.patch.object(photos_hub, "_is_album_lock_held", return_value=False), \
                     mock.patch.object(photos_hub.subprocess, "Popen") as m_popen:
                    r_apply = self.client.post("/api/photos/albums/extract/apply", headers=self.headers, json=valid_apply)
                    self.assertEqual(r_apply.status_code, 202)
                    apply_body = r_apply.get_json()
                    self.assertTrue(apply_body["ok"])
                    job_id = apply_body["job_id"]
                    self.assertRegex(job_id, r"^[0-9a-f-]{36}$")
                    self.assertEqual(
                        m_popen.call_args[0][0],
                        ["sudo", str(fake_helper), "extract-apply", job_id],
                    )

                    r_job = self.client.get(f"/api/photos/albums/jobs/{job_id}", headers=self.headers)
                    self.assertEqual(r_job.status_code, 200)
                    self.assertEqual(r_job.get_json()["status"], "queued")

                # Invalid job_id format rejected with 400 (blocks path traversal)
                self.assertEqual(
                    self.client.get("/api/photos/albums/jobs/not-a-uuid", headers=self.headers).status_code,
                    400,
                )
                self.assertEqual(
                    self.client.get(
                        "/api/photos/albums/jobs/00000000-0000-0000-0000-000000000099",
                        headers=self.headers,
                    ).status_code,
                    404,
                )


if __name__ == "__main__":
    unittest.main()
