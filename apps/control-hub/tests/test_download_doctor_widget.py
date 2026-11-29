"""Unified media queue and Download Doctor card (media pipeline plan section 9.2): the join of
Radarr/Sonarr queues with qBittorrent and the Doctor's status, the protect / extend overrides
the hub writes for the Doctor, and replace / remove through the apps."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

CH_DIR = Path(__file__).resolve().parent.parent
if str(CH_DIR) not in sys.path:
    sys.path.insert(0, str(CH_DIR))

import server  # noqa: E402
from core import telemetry_sampler  # noqa: E402
from widgets import download_doctor as dd  # noqa: E402

H1, H2, H3 = "ab" * 20, "cd" * 20, "ef" * 20


def resp(status=200, payload=None):
    r = mock.Mock(status_code=status)
    r.json.return_value = payload
    r.raise_for_status = mock.Mock(side_effect=None if status < 400 else Exception(f"HTTP {status}"))
    return r


def movie_rec(h, title="Goldfinger", year=1964, score=5010, langs=("Hindi", "English")):
    return {"_app": "radarr", "id": 1, "downloadId": h.upper(), "title": f"{title}.{year}.1080p.BDRip.HEVC",
            "movie": {"title": title, "year": year, "titleSlug": f"{title.lower()}-{year}", "qualityProfileId": 9},
            "quality": {"quality": {"name": "Bluray-1080p"}}, "customFormatScore": score,
            "languages": [{"id": 1, "name": n} for n in langs], "indexer": "1337x", "size": 5.2e9,
            "trackedDownloadState": "downloading", "statusMessages": []}


def episode_rec(h, n, season=1):
    return {"_app": "sonarr", "id": 100 + n, "downloadId": h.upper(), "title": "Succession.S01.1080p.x265",
            "series": {"title": "Succession", "titleSlug": "succession", "qualityProfileId": 9},
            "episode": {"seasonNumber": season, "episodeNumber": n}, "quality": {"quality": {"name": "WEBDL-1080p"}},
            "customFormatScore": 3330, "languages": [{"id": 1, "name": "English"}], "indexer": "TPB", "size": 17.5e9,
            "trackedDownloadState": "downloading", "statusMessages": []}


class TestBuildQueue(unittest.TestCase):
    def test_join_on_download_id_with_doctor_and_swarm(self):
        status = {"mode": "watch-only", "problems": [
            {"hash": H1.upper(), "title": "Goldfinger", "app": "radarr", "reason": "dead", "hours_bad": 8.7, "patience_hours": 12.0}]}
        torrents = [{"hash": H1, "progress": 4.0, "health": "stalled", "dl_mbs": 0.0, "seeds": 0, "peers": 3, "availability": 0.41}]
        rows = dd.build_queue(status, {"protect": [], "extend": {}}, torrents, [movie_rec(H1)],
                              {"radarr": {9: "1080p Compact"}}, {"radarr": 7878})
        (row,) = rows
        self.assertEqual(row["title"], "Goldfinger (1964)")
        self.assertEqual(row["profile"], "1080p Compact")
        self.assertEqual(row["languages"], ["HI", "EN"])
        self.assertEqual((row["seeds"], row["peers"], row["availability"]), (0, 3, 0.41))
        self.assertEqual(row["doctor_note"], "would replace in 3 h 18 m")
        self.assertEqual((row["app_port"], row["app_path"]), (7878, "/movie/goldfinger-1964"))

    def test_active_mode_counts_down_to_auto_replace_and_due_items_show_the_action(self):
        p = {"hash": H1.upper(), "reason": "metadata", "hours_bad": 1.5, "patience_hours": 2.0}
        self.assertEqual(dd._doctor_note(p, "active"), "auto-replace in 30 m")
        self.assertEqual(dd._doctor_note(dict(p, action="waiting (rate limit)"), "active"), "waiting (rate limit)")
        self.assertEqual(dd._doctor_note(dict(p, patience_hours=None), "active"), "given more time")

    def test_season_pack_is_one_row_and_problems_come_first(self):
        records = [episode_rec(H2, n) for n in range(1, 11)] + [movie_rec(H1)]
        status = {"problems": [{"hash": H2.upper(), "reason": "stalled", "hours_bad": 1, "patience_hours": 12}]}
        rows = dd.build_queue(status, {}, [], records)
        self.assertEqual([r["title"] for r in rows], ["Succession S01 (10 episodes)", "Goldfinger (1964)"])
        self.assertEqual(rows[0]["episodes"], 10)
        self.assertFalse(rows[0]["in_client"])

    def test_single_episode_title_and_protected_flag(self):
        rows = dd.build_queue({}, {"protect": [H2.upper()], "extend": {}}, [], [episode_rec(H2, 1)])
        self.assertEqual(rows[0]["title"], "Succession S01E01")
        self.assertTrue(rows[0]["protected"])


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.status_file = root / "download-doctor" / "status.json"
        self.overrides_file = root / "download-doctor" / "overrides.d" / "control-hub.json"
        self.status_file.parent.mkdir(parents=True)
        self._orig = os.environ.get("CONTROL_HUB_TOKEN")
        os.environ["CONTROL_HUB_TOKEN"] = "doctor-test-token"
        self.client = server.create_app().test_client()
        self.headers = {"Authorization": "Bearer doctor-test-token"}
        patches = [mock.patch.object(dd, "DOCTOR_STATUS_FILE", str(self.status_file)),
                   mock.patch.object(dd, "DOCTOR_OVERRIDES_FILE", str(self.overrides_file)),
                   mock.patch.object(dd, "RADARR_API_KEY", "rk"), mock.patch.object(dd, "RADARR_URL", "http://127.0.0.1:7878"),
                   mock.patch.object(dd, "SONARR_API_KEY", "sk"), mock.patch.object(dd, "SONARR_URL", "http://127.0.0.1:8989")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        dd.clear_cache()

    def tearDown(self) -> None:
        self.tmp.cleanup()
        if self._orig is None:
            os.environ.pop("CONTROL_HUB_TOKEN", None)
        else:
            os.environ["CONTROL_HUB_TOKEN"] = self._orig

    def post(self, h, action):
        return self.client.post(f"/api/media/doctor/{h}/{action}", headers=self.headers)


class TestRoutes(Base):
    def test_doctor_not_installed(self):
        data = self.client.get("/api/media/doctor", headers=self.headers).get_json()
        self.assertFalse(data["configured"])

    def test_doctor_status_and_queue(self):
        self.status_file.write_text(json.dumps({"mode": "watch-only", "problems": [], "recent": [
            {"title": "Spectre (2015)", "reason": "dead", "action": "replace", "outcome": "imported", "imported_after_hours": 1.2,
             "ts": "2026-11-29T01:00:00+00:00", "would": False}]}), encoding="utf-8")

        def get(url, params=None, headers=None, timeout=None):
            if url.endswith("/qualityprofile"):
                return resp(200, [{"id": 9, "name": "1080p Compact"}])
            return resp(200, {"records": [movie_rec(H1)] if "7878" in url else []})

        with telemetry_sampler.telemetry_lock:
            saved = telemetry_sampler.telemetry_state["torrents_queue"]
            telemetry_sampler.telemetry_state["torrents_queue"] = {"items": [{"hash": H1, "progress": 50.0, "health": "moving"}]}
        try:
            with mock.patch.object(dd.requests, "get", side_effect=get) as g:
                data = self.client.get("/api/media/queue", headers=self.headers).get_json()
                self.client.get("/api/media/queue", headers=self.headers)
                queue_calls = [c for c in g.call_args_list if c.args[0].endswith("/queue")]
                self.assertEqual(len(queue_calls), 2, "the second call within 10 s is served from the cache")
        finally:
            with telemetry_sampler.telemetry_lock:
                telemetry_sampler.telemetry_state["torrents_queue"] = saved
        self.assertEqual(data["doctor_mode"], "watch-only")
        self.assertEqual(data["items"][0]["health"], "moving")
        self.assertEqual(data["items"][0]["profile"], "1080p Compact")
        self.assertEqual(data["recent"][0]["outcome"], "imported")
        doc = self.client.get("/api/media/doctor", headers=self.headers).get_json()
        self.assertTrue(doc["configured"])

    def test_one_app_down_does_not_hide_the_other(self):
        def get(url, params=None, headers=None, timeout=None):
            if "8989" in url:
                raise ConnectionError("refused")
            return resp(200, [] if url.endswith("/qualityprofile") else {"records": [movie_rec(H1)]})

        with mock.patch.object(dd.requests, "get", side_effect=get):
            data = self.client.get("/api/media/queue", headers=self.headers).get_json()
        self.assertEqual(len(data["items"]), 1)
        self.assertTrue(data["errors"][0].startswith("sonarr:"))


class TestOverrides(Base):
    def test_protect_extend_unprotect_written_atomically_for_the_doctor(self):
        self.assertTrue(self.post(H1, "protect").get_json()["success"])
        self.assertTrue(self.post(H2, "extend").get_json()["success"])
        data = json.loads(self.overrides_file.read_text(encoding="utf-8"))
        self.assertEqual(data["protect"], [H1.upper()])
        self.assertGreater(data["extend"][H2.upper()], time.time() + 23 * 3600)
        self.assertFalse(list(self.overrides_file.parent.glob("*.tmp")))
        self.post(H1, "unprotect")
        self.assertEqual(json.loads(self.overrides_file.read_text(encoding="utf-8"))["protect"], [])

    def test_expired_extensions_are_dropped_and_the_doctors_own_file_is_shown(self):
        self.overrides_file.parent.mkdir(parents=True)
        self.overrides_file.write_text(json.dumps({"extend": {H1: time.time() - 5, H2: time.time() + 600}}), encoding="utf-8")
        (self.status_file.parent / "overrides.json").write_text(json.dumps({"protect": [H3.lower()]}), encoding="utf-8")
        data = self.client.get("/api/media/doctor", headers=self.headers).get_json()["overrides"]
        self.assertEqual(list(data["extend"]), [H2.upper()])
        self.assertEqual(data["protect"], [H3.upper()])

    def test_unwritable_folder_explains_the_fix(self):
        with mock.patch.object(dd, "_write_overrides", side_effect=PermissionError(13, "Permission denied")):
            r = self.post(H1, "protect")
        self.assertEqual(r.status_code, 500)
        self.assertIn("overrides.d", r.get_json()["error"])


class TestActions(Base):
    def test_validation(self):
        self.assertEqual(self.post("not-a-hash", "replace").status_code, 400)
        self.assertEqual(self.post(H1, "delete-everything").status_code, 400)

    def test_replace_goes_through_the_app_with_blocklist_and_search(self):
        owner = ("radarr", "http://radarr", "rk", [7])
        with mock.patch.object(dd, "_queue_owner", return_value=owner), \
                mock.patch.object(dd, "_remove_through_app", return_value=(True, "")) as rm:
            data = self.post(H1, "replace").get_json()
        rm.assert_called_once_with(owner, blocklist=True, search=True)
        self.assertEqual((data["via"], data["blocklisted"], data["search_again"]), ("radarr", True, True))

    def test_remove_only_neither_blocklists_nor_searches(self):
        owner = ("sonarr", "http://sonarr", "sk", [101, 102])
        with mock.patch.object(dd, "_queue_owner", return_value=owner), \
                mock.patch.object(dd, "_remove_through_app", return_value=(True, "")) as rm:
            self.post(H2, "remove")
        rm.assert_called_once_with(owner, blocklist=False, search=False)

    def test_not_owned_and_app_unreachable(self):
        with mock.patch.object(dd, "_queue_owner", return_value=None):
            self.assertEqual(self.post(H1, "replace").status_code, 404)
        with mock.patch.object(dd, "_queue_owner", side_effect=RuntimeError("radarr: timeout")):
            self.assertEqual(self.post(H1, "replace").status_code, 502)


if __name__ == "__main__":
    unittest.main()
