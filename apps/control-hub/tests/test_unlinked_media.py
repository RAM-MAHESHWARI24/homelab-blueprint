"""Unit and API tests for unlinked_media auditing, helper scan inventory, and alerts."""

import importlib.machinery
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HUB_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = HUB_DIR.parents[1]
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

import server  # noqa: E402
from core import alerts, unlinked_media  # noqa: E402
from widgets import alerts as alerts_widget  # noqa: E402
from widgets import media_profiles as mp  # noqa: E402
from widgets import storage_hub  # noqa: E402


def _load_storage_ops_helper():
    path = REPO_ROOT / "system" / "helpers" / "homelab-storage-ops"
    loader = importlib.machinery.SourceFileLoader("homelab_storage_ops", str(path))
    spec = importlib.util.spec_from_loader("homelab_storage_ops", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestUnlinkedMedia(unittest.TestCase):
    def setUp(self) -> None:
        self.app = server.create_app()
        self.token = self.app.config["CONTROL_HUB_TOKEN"]
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.client = self.app.test_client()
        storage_hub._unlinked_cache = (0.0, None)

    def test_analyze_detects_drift_unlinked_extras_and_tmm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hdd_data = Path(tmp)
            movies = hdd_data / "media" / "movies"
            tv = hdd_data / "media" / "tv"
            # 1. Tracked movie cleanly linked
            clean_m = movies / "Good Movie (2024)"
            clean_m.mkdir(parents=True)
            (clean_m / "Good Movie (2024) 1080p.mkv").write_bytes(b"a" * 2048)

            # 2. Folder drift (disk lacks - Extended Edition / Radarr lacks suffix)
            drift_m = movies / "Saga Part 1 - Extended Edition (2011)"
            drift_m.mkdir(parents=True)
            (drift_m / "Saga Part 1.mkv").write_bytes(b"b" * 4096)

            # 3. Manual / unmanaged movie not in Radarr
            orphan_m = movies / "Manual Drop (2025)"
            orphan_m.mkdir(parents=True)
            (orphan_m / "Manual Drop.mkv").write_bytes(b"c" * 3072)

            # 4. .deletedByTMM in movies
            tmm_m = movies / ".deletedByTMM"
            tmm_m.mkdir()
            (tmm_m / "old.nfo").write_bytes(b"nfo")

            # 5. Tracked TV with extra Featurettes + Sample
            tracked_tv = tv / "Spy Show (2015)"
            (tracked_tv / "Season 01").mkdir(parents=True)
            (tracked_tv / "Featurettes").mkdir()
            (tracked_tv / "Season 01" / "Spy Show - S01E01.mkv").write_bytes(b"d" * 2048)
            (tracked_tv / "Featurettes" / "Making Of.mkv").write_bytes(b"e" * 60_000_000)
            (tracked_tv / "Spy.Sample.mkv").write_bytes(b"f" * 512)

            # 6. TV Folder Rename Drift (disk lacks {tvdb-123})
            drift_tv = tv / "Comedy Show (2009)"
            (drift_tv / "Season 1").mkdir(parents=True)
            (drift_tv / "Season 1" / "Comedy Show - S01E01.mkv").write_bytes(b"g" * 1024)

            # 7. Empty placeholder series dir must NOT trigger alert
            (tv / "Placeholder Empty (2026)").mkdir()

            inv = unlinked_media.local_media_inventory(str(hdd_data))
            helper = _load_storage_ops_helper()
            helper_inv = helper._media_inventory({"libraries": [tv, movies]})
            self.assertEqual(inv, helper_inv)

            radarr_movies = [
                {"id": 1, "title": "Good Movie", "year": 2024, "path": "/data/media/movies/Good Movie (2024)",
                 "hasFile": True, "movieFile": {"relativePath": "Good Movie (2024) 1080p.mkv"}},
                {"id": 2, "title": "Saga Part 1", "year": 2011, "path": "/data/media/movies/Saga Part 1 (2011)",
                 "hasFile": False, "movieFile": None},
            ]
            sonarr_series = [
                {"id": 10, "title": "Spy Show", "year": 2015, "path": "/data/media/tv/Spy Show (2015)/",
                 "statistics": {"episodeFileCount": 1}},
                {"id": 11, "title": "Comedy Show", "year": 2009, "path": "/data/media/tv/Comedy Show (2009) {tvdb-123}",
                 "statistics": {"episodeFileCount": 0}},
                {"id": 12, "title": "Placeholder Empty", "year": 2026, "path": "/data/media/tv/Placeholder Empty (2026)",
                 "statistics": {"episodeFileCount": 0}},
            ]
            sonarr_eps = {10: [{"relativePath": "Season 01/Spy Show - S01E01.mkv"}]}

            report = unlinked_media.analyze_unlinked(inv, radarr_movies, sonarr_series, sonarr_eps)
            self.assertTrue(report["available"])
            by_key = {item["key"]: item for item in report["items"]}
            self.assertIn("drift:movies:Saga Part 1 - Extended Edition (2011)", by_key)
            self.assertEqual(by_key["drift:movies:Saga Part 1 - Extended Edition (2011)"]["kind"], "folder_drift")
            self.assertIn("unlinked:movies:Manual Drop (2025)", by_key)
            self.assertEqual(by_key["unlinked:movies:Manual Drop (2025)"]["kind"], "unlinked_folder")
            self.assertIn("tmm:movies", by_key)
            self.assertIn("extra:tv:Spy Show (2015)", by_key)
            self.assertEqual(by_key["extra:tv:Spy Show (2015)"]["video_count"], 2)
            self.assertIn("drift:tv:Comedy Show (2009)", by_key)
            self.assertIn("{tvdb-123}", by_key["drift:tv:Comedy Show (2009)"]["hint"])
            self.assertFalse(any("Placeholder Empty" in k for k in by_key))

            conds = alerts.collect_unlinked_media(report)
            self.assertTrue(all(c.rule == "unlinked_media" for c in conds))
            self.assertEqual(len(conds), 5)

    def test_unlinked_endpoint_and_alert_collector_integration(self) -> None:
        fake_inv = {
            "present": True,
            "movies": {"folders": [{"name": "Orphan (2024)", "bytes": 2_000_000_000, "files": 1,
                                    "videos": [{"rel": "Orphan.mkv", "bytes": 2_000_000_000}]}],
                       "tmm_dirs": [], "loose_videos": []},
            "tv": {"folders": [], "tmm_dirs": [], "loose_videos": []},
        }
        with mock.patch.object(mp, "_apps", return_value={"radarr": ("http://127.0.0.1:7878", "k")}), \
             mock.patch.object(mp, "_arr", return_value=[]), \
             mock.patch.object(storage_hub, "_run_storage_helper", return_value={"ok": True, "media": fake_inv}):
            resp = self.client.get("/api/media/unlinked?refresh=1", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["available"])
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["items"][0]["title"], "Orphan (2024)")

        with mock.patch.object(alerts_widget, "_read_doctor_status", return_value=None), \
             mock.patch.object(mp, "read_status", return_value=None), \
             mock.patch.object(mp, "_apps", return_value={}), \
             mock.patch.object(alerts_widget, "HDD_DATA", "/mnt/hdd/data"), \
             mock.patch.object(storage_hub, "scan_unlinked_media", return_value=body) as scan_mock, \
             mock.patch.object(alerts_widget.storage_sizes, "resolve_data_mount", return_value=("/mnt/hdd/data", False)):
            fired = alerts_widget.collect_media({"rules": {"disk_forecast": {"enabled": False}, "unlinked_media": {"enabled": True}}}, {})
        scan_mock.assert_called_once()
        self.assertEqual([c.rule for c in fired], ["unlinked_media"])


if __name__ == "__main__":
    unittest.main()
