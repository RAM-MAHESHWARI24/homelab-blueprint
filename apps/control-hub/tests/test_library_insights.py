"""Library insights and indexer scoreboard (media pipeline plan section 9.4): the analysis in
core/library_insights.py and the endpoints in widgets/library_insights.py.

Field shapes follow Radarr 6 / Sonarr 4 / Prowlarr as read from a live server (2026-12-02):
media info carries ISO 639-2 audio codes such as ``hin/eng`` and ``und`` for untagged
tracks, and Dolby Vision with a fallback reads ``DV HDR10Plus``."""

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
from core import library_insights as li  # noqa: E402
from widgets import download_doctor as dd  # noqa: E402
from widgets import library_insights as w  # noqa: E402
from widgets import media_profiles as mp  # noqa: E402

GB = 1e9
PROFILES = {1: "1080p Compact", 2: "1080p Family"}
MIN_MB = {"Bluray-1080p": 12.0, "WEBDL-1080p": 12.0, "HDTV-1080p": 5.0}


def movie(mid, title, year, original="English", audio="eng", size_gb=4.0, minutes=120, quality="Bluray-1080p",
          profile=1, codec="x265", hdr="", tags=None):
    return {"id": mid, "title": title, "year": year, "runtime": minutes, "qualityProfileId": profile, "tags": tags or [],
            "originalLanguage": {"id": 1, "name": original},
            "movieFile": {"size": size_gb * GB, "quality": {"quality": {"name": quality}},
                          "mediaInfo": {"audioLanguages": audio, "videoCodec": codec, "videoDynamicRangeType": hdr,
                                        "runTime": f"{minutes // 60}:{minutes % 60:02d}:00"}}}


def ep(season, size_gb, minutes=60, audio="eng", quality="HDTV-1080p", codec="x264"):
    return {"seasonNumber": season, "size": size_gb * GB, "quality": {"quality": {"name": quality}},
            "mediaInfo": {"audioLanguages": audio, "videoCodec": codec, "runTime": f"0:{minutes:02d}:00"}}


class TestHelpers(unittest.TestCase):
    def test_audio_codes_drop_untagged(self):
        self.assertEqual(li.audio_codes({"audioLanguages": "hin/eng/und"}), {"hin", "eng"})
        self.assertEqual(li.audio_codes({"audioLanguages": "und"}), set())
        self.assertEqual(li.audio_codes(None), set())

    def test_runtime_from_media_info_else_app(self):
        self.assertAlmostEqual(li.runtime_minutes({"runTime": "1:48:30"}), 108.5)
        self.assertEqual(li.runtime_minutes({"runTime": ""}, 95), 95.0)
        self.assertEqual(li.runtime_minutes({}, None), 0.0)

    def test_tv_compatibility(self):
        self.assertEqual(li.tv_incompatible({"videoCodec": "AV1"}), "AV1")
        self.assertEqual(li.tv_incompatible({"videoDynamicRangeType": "DV"}), "Dolby Vision without HDR10 fallback")
        self.assertEqual(li.tv_incompatible({"videoDynamicRangeType": "DV HDR10Plus"}), "")
        self.assertEqual(li.tv_incompatible({"videoDynamicRangeType": "DV HDR10"}), "")
        self.assertEqual(li.tv_incompatible({"videoCodec": "x265", "videoDynamicRangeType": "HDR10"}), "")

    def test_indexer_names_match_across_apps(self):
        self.assertEqual(li.indexer_name("1337x (Prowlarr)"), "1337x")
        self.assertEqual(li.indexer_name("YTS"), "YTS")


class TestMovies(unittest.TestCase):
    def analyze(self, rows, language="Hindi", keep=None):
        return li.analyze_movies(rows, MIN_MB, PROFILES, keep or set(), language)

    def test_dual_audio_coverage_and_candidates(self):
        rows = [
            movie(1, "Dune", 2021, audio="hin/eng"),
            movie(2, "Jaws", 1975, audio="eng"),
            movie(3, "Heat", 1995, audio="und"),            # untagged: neither counted nor listed
            movie(4, "3 Idiots", 2009, original="Hindi", audio="hin"),  # already in the second language
            movie(5, "Amelie", 2001, original="French", audio="fre/hin"),
        ]
        out = self.analyze(rows)
        self.assertEqual(out["coverage"], {"eligible": 4, "with_both": 2, "untagged": 1, "percent": 67.0, "language": "Hindi"})
        self.assertEqual([r["title"] for r in out["upgrade_candidates"]], ["Jaws (1975)"])

    def test_no_second_language_means_no_coverage(self):
        out = self.analyze([movie(1, "Dune", 2021)], language="")
        self.assertIsNone(out["coverage"]["percent"])
        self.assertEqual(out["upgrade_candidates"], [])

    def test_wrong_language_needs_known_tracks(self):
        rows = [movie(1, "Quantum of Solace", 2008, audio="ger"),
                movie(2, "Drishyam", 2015, original="Hindi", audio="eng"),
                movie(3, "Heat", 1995, audio="und"),
                movie(4, "Dune", 2021, audio="hin")]
        out = self.analyze(rows)
        self.assertEqual([r["title"] for r in out["wrong_language"]], ["Drishyam (2015)", "Quantum of Solace (2008)"])

    def test_low_bitrate_uses_the_apps_minimum(self):
        rows = [movie(1, "A Few Good Men", 1992, size_gb=0.73, minutes=138),   # 5.3 MB/min
                movie(2, "Fine", 2020, size_gb=2.0, minutes=120)]                # 16.7 MB/min
        out = self.analyze(rows)
        self.assertEqual([(r["title"], r["mb_per_min"], r["minimum"]) for r in out["low_bitrate"]],
                         [("A Few Good Men (1992)", 5.3, 12.0)])

    def test_tv_incompatible_listed(self):
        out = self.analyze([movie(1, "Alien", 1979, codec="AV1"), movie(2, "Dune", 2021, hdr="DV HDR10Plus")])
        self.assertEqual([(r["title"], r["reason"]) for r in out["tv_incompatible"]], [("Alien (1979)", "AV1")])

    def test_oversized_only_on_compact_with_savings(self):
        rows = [movie(1, "Jaws", 1975, size_gb=9.4, minutes=120),                    # 78 MB/min
                movie(2, "Family Film", 2020, size_gb=9.4, minutes=120, profile=2),  # Family: not compacted
                movie(3, "Kept", 2020, size_gb=9.4, minutes=120, tags=[7])]
        out = self.analyze(rows, keep={7})
        self.assertEqual([(r["title"], r["saving_gb"], r["kept"]) for r in out["oversized"]],
                         [("Jaws (1975)", 5.2, False), ("Kept (2020)", 5.2, True)])
        self.assertEqual(li.space_summary(out, {}, None)["reclaimable_gb"], 5.2, "kept titles don't count")

    def test_rows_without_files_are_skipped(self):
        out = self.analyze([{"id": 9, "title": "Wanted", "year": 2026, "movieFile": None}, "junk"])
        self.assertEqual(out["files"], 0)


class TestSeries(unittest.TestCase):
    SERIES = [{"id": 2, "title": "Succession", "runtime": 60, "qualityProfileId": 1, "tags": [],
               "originalLanguage": {"name": "English"}},
              {"id": 3, "title": "Friends", "runtime": 22, "qualityProfileId": 2, "tags": [],
               "originalLanguage": {"name": "English"}}]

    def test_season_rows_with_compact_progress(self):
        files = {2: [ep(1, 4.3) for _ in range(10)] + [ep(2, 1.0) for _ in range(10)],
                 3: [ep(5, 0.07, minutes=22, quality="HDTV-1080p") for _ in range(24)]}
        status = {"inflight": None, "titles": {"sonarr:2:1": {"last_result": "would replace with pack",
                                                              "last_search": 1796204101.4, "failures": 0}}}
        out = li.analyze_series(self.SERIES, files, MIN_MB, PROFILES, set(), "Hindi", compact_status=status)
        self.assertEqual([(r["title"], r["saving_gb"]) for r in out["oversized"]], [("Succession S01", 32.2)])
        row = out["oversized"][0]
        self.assertEqual(row["key"], "sonarr:2:1")
        self.assertEqual(row["compact"]["last_result"], "would replace with pack")
        self.assertEqual(row["compact"]["last_search"], "2026-12-02T09:35:01Z")
        self.assertEqual([(r["title"], r["affected"]) for r in out["low_bitrate"]], [("Friends S05", 24)])

    def test_episode_checks_group_per_season(self):
        files = {2: [ep(1, 1.0, audio="ger"), ep(1, 1.0, audio="eng"), ep(1, 1.0, codec="AV1")]}
        out = li.analyze_series(self.SERIES[:1], files, MIN_MB, PROFILES, set(), "Hindi")
        self.assertEqual([(r["title"], r["affected"]) for r in out["wrong_language"]], [("Succession S01", 1)])
        self.assertEqual([(r["title"], r["reason"]) for r in out["tv_incompatible"]], [("Succession S01", "AV1")])


class TestPictureQuality(unittest.TestCase):
    """Bitrate floors by width, codec and bit depth. Figures from the live library (2026-12-08):
    the 720p 8-bit x264 Khauf encode at 0.9 Mbps showed blocky dark scenes; 10-bit HEVC 1080p
    at 1.1-1.5 Mbps looked fine to the owner."""

    @staticmethod
    def mi(res, codec, depth=8, run="45:00", abr=0, streams=1):
        return {"resolution": res, "videoCodec": codec, "videoBitDepth": depth, "runTime": run,
                "audioBitrate": abr, "audioStreamCount": streams}

    def test_runtime_under_an_hour_is_minutes_and_seconds(self):
        self.assertAlmostEqual(li.runtime_minutes({"runTime": "43:15"}, 99), 43.25)

    def test_video_bitrate_subtracts_every_audio_track(self):
        # 0.5 GB over 45 min = 1.48 Mbps; two 192 kbps tracks leave about 1.1
        rate = li.video_mbps(self.mi("1920x1080", "x265", abr=192_000, streams=2), 0.5 * GB, 45)
        self.assertAlmostEqual(rate, 1.1, places=1)
        self.assertEqual(li.video_mbps({"videoBitrate": 3_000_000}, 0, 0), 3.0)

    def test_low_8bit_720p_x264_is_flagged_with_a_reason(self):
        issue = li.picture_issue(self.mi("1280x544", "x264"), 0.37 * GB, 43.25)
        self.assertIsNotNone(issue)
        self.assertIn("720p x264 8-bit", issue["reason"])
        self.assertEqual(issue["floor"], 1.5)

    def test_rate_just_under_the_floor_does_not_read_as_equal(self):
        """Live Friends S00: 0.96 Mbps showed as "about 1.0 Mbps; clean needs 1.0 Mbps or more"."""
        issue = li.picture_issue(self.mi("1920x1080", "x265", 10), 0, 45, rate=0.96)
        self.assertIn("just under 1.0 Mbps", issue["reason"])
        self.assertEqual(issue["video_mbps"], 0.96)
        self.assertIn("about 0.5 Mbps", li.picture_issue(self.mi("1280x720", "x265"), 0, 45, rate=0.5)["reason"])

    def test_10bit_hevc_needs_less_than_8bit(self):
        ten = li.picture_issue(self.mi("1920x1080", "x265", 10), 0.5 * GB, 45)    # ~1.5 Mbps
        eight = li.picture_issue(self.mi("1920x1080", "x265", 8), 0.5 * GB, 45)
        self.assertIsNone(ten)
        self.assertIsNotNone(eight)

    def test_scope_film_counts_as_1080p_by_width(self):
        self.assertIsNone(li.picture_issue(self.mi("1920x800", "x265", 10, run="2:00:00"), 2.0 * GB, 120))

    def test_standard_definition_only_on_an_hd_profile(self):
        sd = self.mi("720x416", "XviD")
        self.assertIn("standard definition", li.picture_issue(sd, 0.3 * GB, 30, "1080p Compact")["reason"])
        self.assertIsNone(li.picture_issue(sd, 0.3 * GB, 30, "Any"))

    def test_no_media_info_is_never_flagged(self):
        self.assertIsNone(li.picture_issue({}, 0.1 * GB, 45))

    def test_season_is_judged_on_its_average(self):
        """A CRF encode varies by episode: one quiet episode below the floor is not a problem."""
        files = [dict(ep(1, 0.6, 45, codec="x265"), mediaInfo=dict(self.mi("1920x1080", "x265", 8)))
                 for _ in range(7)]
        files.append(dict(ep(1, 0.3, 45, codec="x265"), mediaInfo=dict(self.mi("1920x1080", "x265", 8))))
        out = li.analyze_series([{"id": 1, "title": "Show", "qualityProfileId": 1, "runtime": 45}], {1: files},
                                {}, PROFILES, set())
        self.assertEqual(out["low_bitrate"], [])
        thin = [dict(ep(1, 0.1, 22, codec="h265"), mediaInfo=dict(self.mi("1280x720", "h265", 8, run="22:00")))
                for _ in range(4)]
        out = li.analyze_series([{"id": 2, "title": "Sitcom", "qualityProfileId": 1, "runtime": 22}], {2: thin},
                                {}, PROFILES, set())
        (row,) = out["low_bitrate"]
        self.assertEqual(row["affected"], 4)
        self.assertIn("720p h265 8-bit", row["reason"])

    def test_downloads_left_counts_a_pack_once(self):
        sonarr = [{"downloadId": "A", "sizeleft": 7e9}] * 10 + [{"downloadId": "B", "sizeleft": 1e9}]
        radarr = [{"downloadId": "C", "sizeleft": 2e9}, {"downloadId": "D", "sizeleft": None}]
        self.assertEqual(li.downloads_left_bytes([sonarr, radarr]), 10e9)


class TestScoreboard(unittest.TestCase):
    def grabs(self, indexer, n, imported=0, queued=0, hours=1.0, prefix=None):
        prefix = prefix or indexer[:3].upper()
        rows, imp, q = [], {}, set()
        for i in range(n):
            did = f"{prefix}{i:04d}"
            rows.append({"download_id": did, "indexer": f"{indexer} (Prowlarr)", "date": "2026-11-20T10:00:00Z", "app": "radarr"})
            if i < imported:
                imp[did] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(
                    li._parse_ts("2026-11-20T10:00:00Z") + hours * 3600 * (i + 1)))
            elif i < imported + queued:
                q.add(did)
        return rows, imp, q

    def board(self, specs, actions=(), prowlarr=None):
        rows, imp, q = [], {}, set()
        for spec in specs:
            g, i, qq = self.grabs(*spec)
            rows += g
            imp.update(i)
            q |= qq
        return li.scoreboard({"grabs": rows, "imported_at": imp, "queued": q, "prowlarr": []}, actions, prowlarr or [])

    PROWLARR = [{"id": 4, "name": "1337x", "priority": 25, "enable": True},
                {"id": 2, "name": "The Pirate Bay", "priority": 40, "enable": True},
                {"id": 6, "name": "EZTV", "priority": 10, "enable": True}]

    def test_rates_median_and_queued_not_counted(self):
        b = self.board([("1337x", 10, 4, 2, 2.0)], prowlarr=self.PROWLARR)
        r = next(x for x in b["indexers"] if x["indexer"] == "1337x")
        self.assertEqual((r["grabs"], r["finished"], r["imported"], r["import_rate"]), (10, 8, 4, 50))
        self.assertEqual(r["median_hours_to_import"], 5.0)   # 2, 4, 6, 8 h
        self.assertEqual((r["prowlarr_id"], r["priority"]), (4, 25))

    def test_suggestion_swaps_numbers_by_import_rate(self):
        b = self.board([("1337x", 40, 20), ("The Pirate Bay", 10, 10), ("EZTV", 3, 3)], prowlarr=self.PROWLARR)
        self.assertEqual([(s["indexer"], s["current"], s["suggested"]) for s in b["suggestions"]],
                         [("The Pirate Bay", 40, 25), ("1337x", 25, 40)])
        self.assertNotIn("EZTV", [s["indexer"] for s in b["suggestions"]], "3 grabs is too few to move it")

    def test_no_suggestion_when_order_is_already_right(self):
        b = self.board([("1337x", 10, 9), ("The Pirate Bay", 10, 5)], prowlarr=self.PROWLARR)
        self.assertEqual(b["suggestions"], [])

    def test_dead_on_arrival_from_doctor_replacements(self):
        actions = [{"action": "replace", "hash": "aa", "indexer": "1337x (Prowlarr)", "result": "ok"},
                   {"action": "replace", "hash": "AA", "indexer": "1337x", "result": "ok"},
                   {"action": "would_replace", "hash": "bb", "indexer": "1337x"},
                   {"action": "replace", "hash": "cc", "indexer": "1337x", "result": "failed: timeout"}]
        b = self.board([("1337x", 4, 2)], actions=actions, prowlarr=self.PROWLARR)
        r = next(x for x in b["indexers"] if x["indexer"] == "1337x")
        self.assertEqual((r["dead_on_arrival"], r["dead_on_arrival_rate"]), (1, 25))

    def test_indexers_without_grabs_still_listed(self):
        b = self.board([], prowlarr=self.PROWLARR)
        self.assertEqual([r["indexer"] for r in b["indexers"]], ["EZTV", "1337x", "The Pirate Bay"])
        self.assertIsNone(b["indexers"][0]["import_rate"])


class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload
        self.content = b"" if payload is None else json.dumps(payload).encode()

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class TestEndpoints(unittest.TestCase):
    def setUp(self):
        self._token = os.environ.get("CONTROL_HUB_TOKEN")
        os.environ["CONTROL_HUB_TOKEN"] = "insights-test-token-1234567890"
        self.client = server.create_app().test_client()
        self.headers = {"Authorization": "Bearer insights-test-token-1234567890"}
        self.tmp = tempfile.TemporaryDirectory()
        self.overrides = Path(self.tmp.name) / "overrides.d" / "control-hub.json"
        self.patches = [mock.patch.object(dd, "DOCTOR_OVERRIDES_FILE", str(self.overrides)),
                        mock.patch.object(mp, "_apps", return_value={"radarr": ("http://r", "k"), "sonarr": ("http://s", "k")})]
        for p in self.patches:
            p.start()
        mp.clear_cache()
        self.calls = []

    def tearDown(self):
        for p in self.patches:
            p.stop()
        mp.clear_cache()
        self.tmp.cleanup()
        if self._token is None:
            os.environ.pop("CONTROL_HUB_TOKEN", None)
        else:
            os.environ["CONTROL_HUB_TOKEN"] = self._token

    def fake_arr(self, app, method, path, params=None, payload=None, timeout=10):
        self.calls.append((app, method, path, payload))
        if path == "/api/v3/tag":
            return [{"id": 7, "label": "keep"}] if method == "GET" else {"id": 7, "label": "keep"}
        return {}

    def test_search_starts_the_apps_own_search(self):
        with mock.patch.object(mp, "_arr", side_effect=self.fake_arr):
            r = self.client.post("/api/media/insights/search", json={"kind": "series", "id": 2, "season": 1}, headers=self.headers)
            self.assertEqual(r.status_code, 200)
            r = self.client.post("/api/media/insights/search", json={"kind": "movie", "id": 5}, headers=self.headers)
            self.assertEqual(r.status_code, 200)
        self.assertEqual(self.calls, [
            ("sonarr", "POST", "/api/v3/command", {"name": "SeasonSearch", "seriesId": 2, "seasonNumber": 1}),
            ("radarr", "POST", "/api/v3/command", {"name": "MoviesSearch", "movieIds": [5]}),
        ])
        r = self.client.post("/api/media/insights/search", json={"kind": "album", "id": 1}, headers=self.headers)
        self.assertEqual(r.status_code, 400)

    def test_compact_next_is_written_and_kept_by_protect(self):
        r = self.client.post("/api/media/insights/compact", json={"action": "next", "series_id": 2, "season": 1}, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        saved = json.loads(self.overrides.read_text(encoding="utf-8"))
        self.assertIn("sonarr:2:1", saved["compact_next"])
        did = "A" * 40
        with mock.patch.object(dd, "_queue_owner", return_value=None):
            self.client.post(f"/api/media/doctor/{did}/protect", headers=self.headers)
        saved = json.loads(self.overrides.read_text(encoding="utf-8"))
        self.assertIn(did, saved["protect"])
        self.assertIn("sonarr:2:1", saved["compact_next"], "a protect must not drop a compact request")

    def test_old_compact_requests_expire(self):
        self.overrides.parent.mkdir(parents=True)
        self.overrides.write_text(json.dumps({"compact_next": {"sonarr:2:1": time.time() - 8 * 86400,
                                                               "sonarr:2:2": time.time(), "bad": 1}}), encoding="utf-8")
        self.assertEqual(list(dd._hub_overrides()["compact_next"]), ["sonarr:2:2"])

    def test_never_and_allow_compact_use_the_keep_tag(self):
        with mock.patch.object(mp, "_arr", side_effect=self.fake_arr):
            for action in ("never", "allow"):
                r = self.client.post("/api/media/insights/compact", json={"action": action, "series_id": 2}, headers=self.headers)
                self.assertEqual(r.status_code, 200)
        edits = [c[3] for c in self.calls if c[2] == "/api/v3/series/editor"]
        self.assertEqual(edits, [{"seriesIds": [2], "tags": [7], "applyTags": "add"},
                                 {"seriesIds": [2], "tags": [7], "applyTags": "remove"}])

    def test_priority_change_sends_the_whole_indexer_back(self):
        sent = []

        def fake(method, url, json=None, headers=None, timeout=None):
            sent.append((method, url, json))
            if method == "GET":
                return FakeResponse(200, {"id": 4, "name": "1337x", "priority": 25, "fields": [{"name": "baseUrl"}]})
            return FakeResponse(202, json)

        with mock.patch.object(w, "_prowlarr_key", return_value="k"), mock.patch.object(w.requests, "request", side_effect=fake):
            r = self.client.post("/api/media/indexers/4/priority", json={"priority": 40}, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["before"], 25)
        self.assertEqual(sent[1][0], "PUT")
        self.assertEqual(sent[1][2], {"id": 4, "name": "1337x", "priority": 40, "fields": [{"name": "baseUrl"}]})
        for bad in (0, 51, "x"):
            r = self.client.post("/api/media/indexers/4/priority", json={"priority": bad}, headers=self.headers)
            self.assertEqual(r.status_code, 400)

    def test_insights_endpoint_survives_one_app_down(self):
        def arr(app, method, path, params=None, payload=None, timeout=10):
            if app == "sonarr":
                raise ConnectionError("refused")
            return {"/api/v3/movie": [movie(1, "Jaws", 1975, size_gb=9.4)], "/api/v3/tag": [],
                    "/api/v3/qualitydefinition": [{"quality": {"name": "Bluray-1080p"}, "minSize": 12}]}.get(path, [])

        with mock.patch.object(mp, "_arr", side_effect=arr), mock.patch.object(mp, "_profile_map", return_value=PROFILES), \
                mock.patch.object(mp, "read_status", return_value={"settings": {"language_name": "Hindi"}}):
            r = self.client.get("/api/media/insights?refresh=1", headers=self.headers)
        data = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["title"] for x in data["movies"]["oversized"]], ["Jaws (1975)"])
        self.assertTrue(any(e.startswith("Sonarr") for e in data["errors"]))

    def test_doctor_actions_read_the_audit_log(self):
        folder = Path(self.tmp.name)
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 40 * 86400))
        (folder / "actions.jsonl").write_text("\n".join([
            json.dumps({"action": "replace", "hash": "aa", "indexer": "1337x", "ts": now}),
            json.dumps({"action": "would_replace", "hash": "bb", "ts": now}),
            json.dumps({"action": "replace", "hash": "cc", "ts": old}),
            "not json",
        ]), encoding="utf-8")
        with mock.patch.object(w, "DOCTOR_STATUS_FILE", str(folder / "status.json")):
            self.assertEqual([a["hash"] for a in w.doctor_actions()], ["aa"])

    def test_forecast_resolves_mount_root_for_data_subdir(self):
        from core import storage_sizes
        from widgets import alerts as alerts_widget

        folder = Path(self.tmp.name)
        hist = str(folder / "storage_history.json")
        now = time.time()
        total = 1000 * 10**9
        # Simulate system_vitals recording against mount root while HDD_DATA is <mount>/data
        mount_root = str(folder)
        data_dir = str(folder / "data")
        storage_sizes.record_storage_sample(hist, mount_root, 850 * 10**9, total, now_ts=now - 5 * 86400)
        fake_du = type("DU", (), {"total": total, "used": 900 * 10**9, "free": 100 * 10**9})()

        with mock.patch.object(w, "STORAGE_HISTORY_FILE", hist), \
             mock.patch.object(w, "HDD_DATA", data_dir), \
             mock.patch.object(w, "_downloads_left", return_value=0), \
             mock.patch.object(storage_sizes, "resolve_data_mount", return_value=(mount_root, True)), \
             mock.patch.object(w.shutil, "disk_usage", return_value=fake_du):
            fc = w._forecast()
        self.assertTrue(fc["ready"])
        self.assertEqual(fc["mount"], data_dir)
        self.assertAlmostEqual(fc["daily_delta_gb"], 10.0, places=1)
        self.assertAlmostEqual(fc["days_until_full"], 10.0, places=1)

        with mock.patch.object(alerts_widget, "STORAGE_HISTORY_FILE", hist), \
             mock.patch.object(alerts_widget, "HDD_DATA", data_dir), \
             mock.patch.object(alerts_widget, "_read_doctor_status", return_value={}), \
             mock.patch.object(mp, "read_status", return_value=None), \
             mock.patch.object(mp, "_apps", return_value={}), \
             mock.patch.object(storage_sizes, "resolve_data_mount", return_value=(mount_root, True)), \
             mock.patch.object(alerts_widget.shutil, "disk_usage", return_value=fake_du):
            conds = alerts_widget.collect_media({"rules": {"disk_forecast": {"enabled": True, "days": 30}}}, {})
        self.assertEqual([c.rule for c in conds], ["disk_forecast"])


if __name__ == "__main__":
    unittest.main()
