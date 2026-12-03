"""Request tracker and cleanup suggestions (media pipeline plan section 9.7): each Seerr request's
stage, "why isn't it downloading?" from the app's own search, watched titles from Nova's resume
files, and deletes that go through Radarr/Sonarr (unmonitor first, then the files)."""

from __future__ import annotations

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

from core import media_cleanup as mc  # noqa: E402
from core import media_requests as mr  # noqa: E402
from core.media_activity import parse_ts  # noqa: E402

NOW = parse_ts("2026-12-03T12:00:00Z")
DAY = 86400


def iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def req(rid, status=2, mstatus=3, kind="movie", ext=7, tmdb=100, seasons=None, created=NOW - DAY, added=None):
    media = {"status": mstatus, "tmdbId": tmdb, "externalServiceId": ext, "mediaType": kind}
    if added is not None:
        media["mediaAddedAt"] = iso(added)
    return {"id": rid, "status": status, "type": kind, "media": media, "createdAt": iso(created), "updatedAt": iso(NOW),
            "seasons": [{"seasonNumber": s} for s in seasons or []], "requestedBy": {"displayName": "Maa"}}


class TestRequestStage(unittest.TestCase):
    def stage(self, r, item=None, queue=()):
        return mr.request_stage(r, item, list(queue))

    def test_seerr_states(self):
        self.assertEqual(self.stage(req(1, status=1))["stage"], "waiting")
        self.assertEqual(self.stage(req(1, status=3))["stage"], "declined")
        self.assertEqual(self.stage(req(1, status=4))["stage"], "failed")
        self.assertEqual(self.stage(req(1, status=5, mstatus=5))["stage"], "ready")

    def test_downloading_with_progress_and_a_warning(self):
        q = [{"size": 1000, "sizeleft": 250, "trackedDownloadState": "downloading", "trackedDownloadStatus": "ok"}]
        s = self.stage(req(1), {"id": 7}, q)
        self.assertEqual((s["stage"], s["progress"]), ("downloading", 75.0))
        q = [dict(q[0], trackedDownloadStatus="warning", statusMessages=[{"messages": ["No files found are eligible for import"]}])]
        self.assertEqual(self.stage(req(1), {"id": 7}, q)["detail"], "Needs attention: No files found are eligible for import")

    def test_searching_upcoming_and_partial(self):
        self.assertEqual(self.stage(req(1), {"id": 7, "monitored": True})["detail"], "No release has passed the profile yet")
        self.assertIn("Not monitored", self.stage(req(1), {"id": 7, "monitored": False})["detail"])
        self.assertEqual(self.stage(req(1), None)["detail"], "Not in Radarr or Sonarr yet")
        s = self.stage(req(1), {"id": 7, "isAvailable": False, "digitalRelease": "2027-01-15T00:00:00Z"})
        self.assertEqual(s["stage"], "upcoming")
        self.assertIn("expected 2027-01-15", s["detail"])
        self.assertEqual(self.stage(req(1, kind="tv"), {"id": 3, "status": "upcoming"})["stage"], "upcoming")
        self.assertEqual(self.stage(req(1, mstatus=4, kind="tv"), {"id": 3, "status": "continuing"})["stage"], "partly_ready")
        self.assertEqual(self.stage(req(1), {"id": 7, "hasFile": True})["stage"], "ready")

    def test_build_tracker_orders_open_first_and_drops_old_ready(self):
        reqs = [req(1, status=5, mstatus=5, added=NOW - 2 * DAY), req(2, status=5, mstatus=5, ext=8, added=NOW - 20 * DAY),
                req(3, ext=9), req(4, status=1, ext=None, tmdb=555, created=NOW - 3 * DAY),
                req(5, kind="tv", ext=3, seasons=[2, 3])]
        items = {"radarr": {7: {"title": "Dune", "year": 2021}, 8: {"title": "Old"}, 9: {"title": "Heat", "year": 1995, "monitored": True}},
                 "sonarr": {3: {"title": "Panchayat", "monitored": True}}}
        queues = {"radarr": {9: [{"size": 10, "sizeleft": 5}]}, "sonarr": {}}
        rows = mr.build_tracker(reqs, items, queues, {"movie:555": "Tumbbad (2018)"}, NOW, parse_ts)
        self.assertEqual([r["id"] for r in rows], [3, 5, 4, 1])  # downloading, searching, waiting, ready
        by = {r["id"]: r for r in rows}
        self.assertEqual(by[3]["title"], "Heat (1995)")
        self.assertEqual(by[5]["title"], "Panchayat S02, S03")
        self.assertEqual(by[4]["title"], "Tumbbad (2018)")
        self.assertEqual(by[1]["requested_by"], "Maa")
        self.assertNotIn(2, by)  # ready 20 days ago: off the list


class TestWhy(unittest.TestCase):
    def test_reason_keys_group_numbers_away(self):
        self.assertEqual(mr.reason_key("Not enough seeders: 2. Minimum: 4"), "Not enough seeders")
        self.assertEqual(mr.reason_key("Size (3.2 GiB) is larger than maximum allowed size (2 GiB)"),
                         "Size is larger than maximum allowed size")
        self.assertEqual(mr.reason_key(""), "Rejected")

    def test_summaries(self):
        self.assertEqual(mr.summarize_rejections([])["summary"], "No releases found on any indexer.")
        rel = [{"title": f"R{i}", "rejected": True, "rejections": [f"Not enough seeders: {i}. Minimum: 4"]} for i in range(3)]
        rel.append({"title": "X", "rejected": True, "rejections": [{"reason": "Custom Formats score 0 is below minimum 100"},
                                                                   "Not enough seeders: 0. Minimum: 4"]})
        s = mr.summarize_rejections(rel)
        self.assertEqual((s["candidates"], s["acceptable"]), (4, 0))
        self.assertEqual(s["reasons"][0], {"reason": "Not enough seeders", "count": 4})
        self.assertTrue(s["summary"].startswith("All 4 releases were rejected: not enough seeders (4)"))
        ok = mr.summarize_rejections(rel + [{"title": "Good.1080p", "rejected": False, "rejections": [], "seeders": 40,
                                            "size": 3e9, "indexer": "1337x", "downloadUrl": "http://x?apikey=SECRET"}])
        self.assertEqual(ok["acceptable"], 1)
        self.assertEqual(ok["best"]["title"], "Good.1080p")
        self.assertNotIn("SECRET", repr(ok))


RESUME = """<?xml version="1.0" encoding="UTF-8"?>
<network_database><path>{name}</path><last_position>{pos}</last_position><bookmark_position>0</bookmark_position>
<last_time_played>{played}</last_time_played></network_database>"""


def write_resume(folder: Path, video: str, pos: int, played: float, n: int = 0) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f".{video}.{n}.archos.resume.xml").write_text(RESUME.format(name=video, pos=pos, played=int(played)), encoding="utf-8")


class TestResume(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.media = self.root / "media"

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_scan_and_latest_play_wins(self):
        self.assertIsNone(mc.parse_resume("<broken"))
        d = self.media / "movies" / "Dune (2021)"
        write_resume(d, "Dune.mkv", 600000, NOW - 5 * DAY, n=0)
        write_resume(d, "Dune.mkv", -2, NOW - 2 * DAY, n=18)   # a second TV, later
        write_resume(self.media / ".recycle" / "Old", "Old.mkv", -2, NOW)
        found = mc.scan_resume_files(self.media)
        self.assertEqual(list(found), [str(d / "Dune.mkv")])
        self.assertEqual(found[str(d / "Dune.mkv")]["position_ms"], -2)

    def test_watched_rules_and_host_path(self):
        self.assertTrue(mc.watched({"position_ms": -2}, 0))
        self.assertTrue(mc.watched({"position_ms": 100 * 60000}, 105))
        self.assertFalse(mc.watched({"position_ms": 50 * 60000}, 105))
        self.assertFalse(mc.watched({"position_ms": 0}, 105))
        self.assertFalse(mc.watched(None, 105))
        self.assertEqual(mc.host_path("/data/media/movies/X/X.mkv", "/mnt/hdd/data"),
                         str(Path("/mnt/hdd/data") / "media/movies/X/X.mkv"))
        self.assertIsNone(mc.host_path("/movies/X.mkv", "/mnt/hdd/data"))

    def _movie(self, mid, folder, file, added_days, tags=(), runtime="1:50:00", size=4e9):
        return {"id": mid, "title": folder.split(" (")[0], "year": 2021, "tags": list(tags), "runtime": 110,
                "movieFile": {"id": mid * 10, "path": f"/data/media/movies/{folder}/{file}", "size": size,
                              "dateAdded": iso(NOW - added_days * DAY), "mediaInfo": {"runTime": runtime}}}

    def test_movies_follow_the_title_across_an_upgrade_and_respect_age_and_keep(self):
        folder = self.media / "movies" / "Dune (2021)"
        write_resume(folder, "Dune.2021.720p.old.mkv", -2, NOW - 40 * DAY)       # watched, then upgraded
        write_resume(folder, "Dune.2021.1080p.mkv", 0, NOW - 39 * DAY, n=1)      # new file just opened
        recent = self.media / "movies" / "Heat (1995)"
        write_resume(recent, "Heat.mkv", -2, NOW - 3 * DAY)
        resume = mc.scan_resume_files(self.media)
        movies = [self._movie(1, "Dune (2021)", "Dune.2021.1080p.mkv", 45),
                  self._movie(2, "Heat (1995)", "Heat.mkv", 200),
                  self._movie(3, "Dune (2021)", "Dune.2021.1080p.mkv", 45, tags=[9])]
        rows = mc.suggest_movies(movies, resume, str(self.root), {9}, NOW, parse_ts)
        # Age counts from the latest play in the folder (the new file opened a day later)
        self.assertEqual([(r["id"], r["watched_days"], r["size_gb"]) for r in rows], [(1, 39, 4.0)])
        self.assertEqual(mc.suggest_movies(movies[:1], resume, str(self.root), set(), NOW, parse_ts, min_days=50), [])
        rewatch = self.media / "movies" / "Jaws (1975)"
        write_resume(rewatch, "Jaws.mkv", -2, NOW - 60 * DAY)
        write_resume(rewatch, "Jaws.4k.mkv", 20 * 60000, NOW - 5 * DAY, n=1)  # started again last week
        jaws = [self._movie(4, "Jaws (1975)", "Jaws.mkv", 90)]
        self.assertEqual(mc.suggest_movies(jaws, mc.scan_resume_files(self.media), str(self.root), set(), NOW, parse_ts), [],
                         "someone is watching it again")
        young = [self._movie(1, "Dune (2021)", "Dune.2021.1080p.mkv", 10)]
        self.assertEqual(mc.suggest_movies(young, resume, str(self.root), set(), NOW, parse_ts), [], "imported 10 days ago")

    def test_a_season_needs_every_episode_watched(self):
        show = self.media / "tv" / "Office (2005)"
        s6 = show / "Season 6"
        for ep in (1, 2):
            write_resume(s6, f"Office - S06E0{ep} - x.mkv", -2, NOW - 35 * DAY)
        write_resume(show / "Season 7", "Office - S07E01 - old.mkv", -2, NOW - 35 * DAY)  # upgraded file name
        resume = mc.scan_resume_files(self.media)

        def ep(fid, season, num, name=None):
            name = name or f"Office - S{season:02d}E{num:02d} - x.mkv"
            return {"id": fid, "seasonNumber": season, "path": f"/data/media/tv/Office (2005)/Season {season}/{name}",
                    "size": 1e9, "dateAdded": iso(NOW - 100 * DAY), "mediaInfo": {"runTime": "0:22:00"}}
        series = [{"id": 5, "title": "Office", "path": "/data/media/tv/Office (2005)", "tags": [], "runtime": 22}]
        files = {5: [ep(1, 6, 1), ep(2, 6, 2), ep(3, 7, 1, "Office - S07E01 - new.mkv"), ep(4, 7, 2), ep(5, 0, 1)]}
        rows = mc.suggest_seasons(series, files, resume, str(self.root), set(), NOW, parse_ts)
        self.assertEqual([(r["title"], r["files"]) for r in rows], [("Office S06", 2)])
        write_resume(show / "Season 7", "Office - S07E02 - x.mkv", -2, NOW - 31 * DAY)
        write_resume(show / "Season 6", "Office - S06E01 - y.mkv", 60000, NOW - 2 * DAY, n=1)  # S06E01 again, 2 days ago
        rows = mc.suggest_seasons(series, files, mc.scan_resume_files(self.media), str(self.root), set(), NOW, parse_ts)
        self.assertEqual([r["title"] for r in rows], ["Office S07"], "S06 was opened again 2 days ago")
        self.assertEqual(rows[0]["watched_days"], 31)
        summary = mc.summarize(rows)
        self.assertEqual((summary["count"], summary["total_gb"]), (1, 2.0))


class TestWidget(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_token = os.environ.get("CONTROL_HUB_TOKEN")
        os.environ["CONTROL_HUB_TOKEN"] = "requests-test-token-1234567890"
        import server
        from widgets import media_profiles as mp
        from widgets import media_requests as widget
        self.widget, self.mp = widget, mp
        mp.clear_cache()
        self.client = server.create_app().test_client()
        self.h = {"Authorization": "Bearer requests-test-token-1234567890"}
        self.calls = []

    def tearDown(self):
        self.mp.clear_cache()
        if self._old_token is None:
            os.environ.pop("CONTROL_HUB_TOKEN", None)
        else:
            os.environ["CONTROL_HUB_TOKEN"] = self._old_token
        self.tmp.cleanup()

    def _apps(self):
        return {"radarr": ("http://r", "rk"), "sonarr": ("http://s", "sk")}

    def test_tracker_endpoint_and_why(self):
        reqs = {"results": [req(3, ext=9), req(4, status=1, ext=None, tmdb=555)]}

        def arr(app, method, path, params=None, payload=None, timeout=10):
            self.calls.append((app, method, path, params))
            if path == "/api/v3/movie":
                return [{"id": 9, "title": "Heat", "year": 1995, "monitored": True}]
            if path == "/api/v3/series":
                return []
            if path == "/api/v3/release":
                return [{"title": "A", "rejected": True, "rejections": ["Not enough seeders: 1. Minimum: 4"]}]
            raise AssertionError(path)

        def seerr(path, params=None, timeout=15):
            return reqs if path == "/api/v1/request" else {"title": "Tumbbad", "releaseDate": "2018-10-12"}

        with mock.patch.object(self.widget, "SEERR_URL", "http://seerr"), mock.patch.object(self.widget, "SEERR_API_KEY", "k"), \
                mock.patch.object(self.mp, "_apps", self._apps), mock.patch.object(self.mp, "_arr", arr), \
                mock.patch.object(self.widget, "_seerr", seerr), \
                mock.patch.object(self.widget.download_doctor, "_arr_queue", lambda app, url, key: []):
            data = self.client.get("/api/media/tracker", headers=self.h).get_json()
            self.assertEqual([(r["title"], r["stage"]) for r in data["items"]],
                             [("Heat (1995)", "searching"), ("Tumbbad (2018)", "waiting")])
            out = self.client.post("/api/media/tracker/3/why", headers=self.h).get_json()
            self.assertTrue(out["success"])
            self.assertIn("All 1 releases were rejected", out["summary"])
            self.assertIn(("radarr", "GET", "/api/v3/release", {"movieId": 9}), self.calls)
            self.assertEqual(self.client.post("/api/media/tracker/4/why", headers=self.h).status_code, 409)
            self.assertEqual(self.client.post("/api/media/tracker/99/why", headers=self.h).status_code, 404)
        self.assertEqual(self.client.get("/api/media/tracker").status_code, 401)

    def _cleanup_setup(self):
        root = Path(self.tmp.name)
        write_resume(root / "media" / "movies" / "Dune (2021)", "Dune.mkv", -2, time.time() - 40 * DAY)
        for n in (1, 2):
            write_resume(root / "media" / "tv" / "Office" / "Season 6", f"Office - S06E0{n}.mkv", -2, time.time() - 40 * DAY)
        movie = {"id": 1, "title": "Dune", "year": 2021, "tags": [], "monitored": True, "runtime": 155,
                 "movieFile": {"id": 11, "path": "/data/media/movies/Dune (2021)/Dune.mkv", "size": 5e9,
                               "dateAdded": iso(time.time() - 100 * DAY), "mediaInfo": {"runTime": "2:35:00"}}}
        series = {"id": 5, "title": "Office", "path": "/data/media/tv/Office", "tags": [], "runtime": 22,
                  "statistics": {"episodeFileCount": 2}, "seasons": [{"seasonNumber": 6, "monitored": True},
                                                                      {"seasonNumber": 7, "monitored": True}]}
        files = [{"id": 100 + n, "seasonNumber": 6, "path": f"/data/media/tv/Office/Season 6/Office - S06E0{n}.mkv",
                  "size": 1e9, "dateAdded": iso(time.time() - 100 * DAY), "mediaInfo": {"runTime": "0:22:00"}} for n in (1, 2)]

        def arr(app, method, path, params=None, payload=None, timeout=10):
            self.calls.append((app, method, path, payload))
            if method != "GET":
                return {"id": 3} if path == "/api/v3/tag" else None
            return {"/api/v3/movie": [movie], "/api/v3/movie/1": movie, "/api/v3/series": [series], "/api/v3/series/5": series,
                    "/api/v3/episodefile": files, "/api/v3/tag": [],
                    "/api/v3/config/mediamanagement": {"recycleBin": "/data/media/.recycle", "recycleBinCleanupDays": 7}}[path]
        return root, arr

    def test_cleanup_list_delete_and_keep(self):
        root, arr = self._cleanup_setup()
        with mock.patch.object(self.widget, "HDD_DATA", str(root)), mock.patch.object(self.mp, "_apps", self._apps), \
                mock.patch.object(self.mp, "_arr", arr):
            data = self.client.get("/api/media/cleanup", headers=self.h).get_json()
            self.assertEqual([(r["title"], r["size_gb"]) for r in data["items"]], [("Dune (2021)", 5.0), ("Office S06", 2.0)])
            self.assertEqual((data["total_gb"], data["resume_files"]), (7.0, 3))
            self.assertEqual(data["recycle_bins"]["radarr"]["days"], 7)
            self.assertTrue(data["items"][0]["watched_on"])

            # Only what is on the list can be deleted
            res = self.client.post("/api/media/cleanup/delete", headers=self.h, json={"kind": "movie", "id": 2})
            self.assertEqual(res.status_code, 404)

            res = self.client.post("/api/media/cleanup/delete", headers=self.h, json={"kind": "movie", "id": 1})
            self.assertEqual(res.status_code, 200)
            self.assertIn("recycle bin (emptied after 7 days)", res.get_json()["message"])
            writes = [c for c in self.calls if c[1] != "GET"]
            self.assertEqual(writes[0][:3], ("radarr", "PUT", "/api/v3/movie/1"))
            self.assertFalse(writes[0][3]["monitored"])
            self.assertEqual(writes[1][:3], ("radarr", "DELETE", "/api/v3/moviefile/11"))

            self.calls.clear()
            res = self.client.post("/api/media/cleanup/delete", headers=self.h, json={"kind": "series", "id": 5, "season": 6})
            self.assertEqual(res.status_code, 200)
            writes = [c for c in self.calls if c[1] != "GET"]
            put = writes[0]
            self.assertEqual(put[:3], ("sonarr", "PUT", "/api/v3/series/5"))
            self.assertEqual([s["monitored"] for s in put[3]["seasons"]], [False, True])
            self.assertEqual(writes[1], ("sonarr", "DELETE", "/api/v3/episodefile/bulk", {"episodeFileIds": [101, 102]}))

            self.calls.clear()
            res = self.client.post("/api/media/cleanup/keep", headers=self.h, json={"kind": "movie", "id": 1})
            self.assertEqual(res.status_code, 200)
            writes = [c for c in self.calls if c[1] != "GET"]
            self.assertEqual(writes[0][:3], ("radarr", "POST", "/api/v3/tag"))
            self.assertEqual(writes[1][3], {"movieIds": [1], "tags": [3], "applyTags": "add"})
            self.assertEqual(self.client.post("/api/media/cleanup/keep", headers=self.h, json={"kind": "x", "id": 1}).status_code, 400)

    def test_family_role_cannot_reach_tracker_or_cleanup(self):
        from core import auth
        for path in ("/api/media/tracker", "/api/media/cleanup"):
            self.assertNotIn(path, auth.FAMILY_ALLOWED_GET_PATHS)
        self.assertNotIn("/api/media/cleanup/delete", auth.FAMILY_ALLOWED_POST_PATHS)


if __name__ == "__main__":
    unittest.main()
