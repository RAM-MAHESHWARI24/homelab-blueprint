"""Choose a better copy and the blocklist with Retry (hub roadmap items 4 and 5): the ranking in
core/better_copy.py and the endpoints in widgets/better_copy.py.
Release shapes follow a live Sonarr 4 season search (Friends S01, 2026-12-09: 383 results, some
for other seasons, truncated titles, an ``infoHash`` on each, no 10-bit custom format) and
live Radarr/Sonarr blocklist records."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

CH_DIR = Path(__file__).resolve().parent.parent
if str(CH_DIR) not in sys.path:
    sys.path.insert(0, str(CH_DIR))

import server  # noqa: E402
from core import better_copy as bc  # noqa: E402
from widgets import better_copy as w  # noqa: E402
from widgets import download_doctor as dd  # noqa: E402
from widgets import media_profiles as mp  # noqa: E402

GB = 1e9
SEASON_MIN = 24 * 22          # Friends S01: 24 episodes of 22 minutes


def rel(title, size_gb, seeders, res=1080, cf=("Eff · HEVC", "Res · 1080p", "TV · Season Pack"), score=3340,
        rejections=(), full=True, episodes=(), info_hash=None, indexer=2):
    return {"title": title, "size": size_gb * GB, "seeders": seeders, "fullSeason": full, "indexerId": indexer,
            "indexer": "The Pirate Bay (Prowlarr)", "infoHash": info_hash or hashlib.sha1(title.encode()).hexdigest(),
            "mappedEpisodeNumbers": list(episodes), "guid": f"https://indexer/download?apikey=SECRET&id={title}",
            "quality": {"quality": {"name": f"Bluray-{res}p", "resolution": res}}, "customFormatScore": score,
            "customFormats": [{"name": n} for n in cf], "rejections": list(rejections), "protocol": "torrent"}


JOY = rel("Friends (1994) S01 S01 (1080p BluRay x265 HEVC 10bit AAC 5", 6.5, 428)
PLAIN = rel("Friends.S01.1080p.BluRay.x265", 9.1, 28)
THIN = rel("Friends S01 S01 (1080p Bluray x265 HEVC AAC 5.1 Joy)[UTR]", 4.2, 9)
ALL10 = rel("Friends (1994) S01-10 S01-S10 (1080p BluRay x265 HEVC 10bit", 170, 260,
            rejections=["169.5 GB is larger than maximum allowed 23.2 GB", "Multi-season releases are not supported"])
DEAD = rel("Friends S01 WEB DLRip HEVC 1080p", 51, 0, rejections=["Not enough seeders: 0. Minimum seeders: 4"])
OTHER_SEASON = rel("Friends.S05E03.1080p.x265", 0.3, 50, full=False, episodes=[3])
STARVED = rel("Friends.S01.720p.x265-TINY", 1.0, 80, res=720)
NUMBERS = list(range(1, 25))


class TestRanking(unittest.TestCase):
    def test_clean_cheap_and_seeded_comes_first(self):
        out = bc.rank([PLAIN, THIN, JOY, ALL10, DEAD, OTHER_SEASON, STARVED], "sonarr:9:1", SEASON_MIN, NUMBERS)
        titles = [c["title"] for c in out["candidates"]]
        self.assertEqual(titles[0], JOY["title"], "10-bit at 0.5 GB/h with 428 seeders: the best value")
        self.assertTrue(out["candidates"][0]["best"])
        self.assertLess(titles.index(PLAIN["title"]), titles.index(THIN["title"]), "9 seeders is below the minimum")
        self.assertNotIn(OTHER_SEASON["title"], titles, "another season's episode")
        self.assertEqual(titles[-2:], [ALL10["title"], DEAD["title"]], "the unchoosable go last")

    def test_releases_of_other_titles_are_left_out(self):
        """Live Friends S05 search: whole seasons of other shows, which Sonarr calls Unknown Series."""
        natsume = rel("[LostYears] Natsume s Book of Friends S02 (BDRip 1080p Hi10P AAC FLAC)", 17, 49, rejections=["Unknown Series"])
        s04 = dict(rel("Friends.S04.1080p.x265.10bit", 6, 40), mappedSeasonNumber=4)
        film = rel("Friends.with.Benefits.2011.1080p", 2, 40, full=False, rejections=["Unknown Movie"])
        out = bc.rank([natsume, s04, JOY], "sonarr:9:1", SEASON_MIN, NUMBERS)
        self.assertEqual([c["title"] for c in out["candidates"]], [JOY["title"]])
        self.assertEqual(bc.rank([film], "radarr:5", 120, [])["total"], 0)

    def test_facts_and_reasons(self):
        joy = bc.judge(JOY, SEASON_MIN)
        self.assertEqual((joy["codec"], joy["tier"], joy["clean"]), ("HEVC 10-bit", "1080p", True))
        self.assertAlmostEqual(joy["gb_per_hour"], 0.74, places=2)
        starved = bc.judge(STARVED, SEASON_MIN)
        self.assertFalse(starved["clean"], "720p 8-bit HEVC at about 0.2 Mbps")
        self.assertEqual(bc.judge(ALL10, SEASON_MIN)["blocked"], "holds several seasons")
        self.assertEqual(bc.judge(DEAD, SEASON_MIN)["blocked"], "no seeders")
        self.assertEqual(bc.codec_of({"title": "Friends S05 2160p MAX WEB-DL DDP 5.1 DV HDR H 265-XEBEC"})["label"], "HEVC 8-bit")
        self.assertEqual(bc.codec_of({"title": "Your Friends 720p WEB DL DDP5 1 H 264 KP"})["label"], "x264 8-bit")
        junk = rel("Friends.S01.1080p.AV1", 3, 40, cf=("Junk · AV1",), score=-10000)
        self.assertEqual(bc.judge(junk, SEASON_MIN)["blocked"], "junk, or a format the TVs can't play")

    def test_the_second_language_counts_when_the_file_has_it(self):
        hindi = rel("Khauf.S01.1080p.WEB.Hindi.English.x264", 12, 30, cf=("Lang · Hindi + Original (named)", "Res · 1080p"))
        english = rel("Khauf.S01.1080p.WEB.x265.10bit", 5, 30)
        out = bc.rank([english, hindi], "sonarr:54:1", 8 * 40, list(range(1, 9)), "Hindi", need_language=True)
        self.assertEqual(out["candidates"][0]["title"], hindi["title"])
        self.assertIn("no Hindi audio named", out["candidates"][1]["notes"])
        out = bc.rank([english, hindi], "sonarr:54:1", 8 * 40, list(range(1, 9)), "Hindi", need_language=False)
        self.assertEqual(out["candidates"][0]["title"], english["title"], "no Hindi on disk: the smaller one wins")

    def test_duplicates_keep_the_best_seeded(self):
        a, b = dict(JOY, seeders=3), dict(JOY, seeders=300, indexerId=1)
        out = bc.rank([a, b], "sonarr:9:1", SEASON_MIN, NUMBERS)
        self.assertEqual([c["seeders"] for c in out["candidates"]], [300])

    def test_the_apps_own_objections_are_shown_but_do_not_rule_out(self):
        big = rel("Friends.S01.1080p.BluRay.x265.10bit-BIG", 30, 40, rejections=[
            "Existing file on disk has Custom Format score within Custom Format score increment: 400",
            "30.0 GB is larger than maximum allowed 23.2 GB", "Release blocklisted"])
        c = bc.rank([big], "sonarr:9:1", SEASON_MIN, NUMBERS)["candidates"][0]
        self.assertTrue(c["choosable"])
        self.assertEqual(c["app_says"], ["30.0 GB is larger than maximum allowed 23.2 GB"])

    def test_blocklist_rows(self):
        radarr = {"id": 20, "movieId": 88, "movie": {"title": "Goldfinger", "year": 1964}, "sourceTitle": "Goldfinger (1964) 1080p",
                  "date": "2026-11-28T19:10:04Z", "message": "Manually marked as failed", "indexer": "1337x (Prowlarr)"}
        self.assertEqual(bc.blocklist_row("radarr", radarr, {})["key"], "radarr:88")
        sonarr = {"id": 3, "seriesId": 56, "series": {"title": "Slow Horses"}, "episodeIds": [3986],
                  "sourceTitle": "Slow.Horses.S01E06.1080p.HEVC.x265-MeGusta[TGx]", "date": "2026-11-28T07:54:17Z"}
        row = bc.blocklist_row("sonarr", sonarr, {3986: 1})
        self.assertEqual((row["key"], row["title"]), ("sonarr:56:1", "Slow Horses S01"))
        self.assertIsNone(bc.blocklist_row("sonarr", sonarr, {}), "season unknown: no Retry")

    def test_request_states(self):
        states = bc.request_states(
            {"radarr:1": {"at": 200, "title": "New"}, "radarr:2": {"at": 100, "title": "Old"}},
            {"radarr:2": {"taken": 100, "result": "replaced: 2.0 GB -> 3.0 GB", "release": "Old"},
             "radarr:3": {"taken": 50, "result": "failed: not finished within 7 days", "release": "X"}})
        self.assertEqual({k: v["state"] for k, v in states.items()}, {"radarr:1": "waiting", "radarr:2": "done", "radarr:3": "failed"})


class TestEndpoints(unittest.TestCase):
    def setUp(self):
        self._token = os.environ.get("CONTROL_HUB_TOKEN")
        os.environ["CONTROL_HUB_TOKEN"] = "better-copy-test-token-1234567890"
        self.client = server.create_app().test_client()
        self.headers = {"Authorization": "Bearer better-copy-test-token-1234567890"}
        self.tmp = tempfile.TemporaryDirectory()
        folder = Path(self.tmp.name)
        self.overrides = folder / "overrides.d" / "control-hub.json"
        self.status = folder / "status.json"
        self.status.write_text(json.dumps({"compact": {"mode": "active", "better": {}}}), encoding="utf-8")
        self.patches = [mock.patch.object(dd, "DOCTOR_OVERRIDES_FILE", str(self.overrides)),
                        mock.patch.object(w, "DOCTOR_STATUS_FILE", str(self.status)),
                        mock.patch.object(mp, "read_status", return_value={"settings": {"language_name": "Hindi"}}),
                        mock.patch.object(mp, "_apps", return_value={"radarr": ("http://r", "k"), "sonarr": ("http://s", "k")}),
                        mock.patch.object(mp, "_arr", side_effect=self.fake_arr)]
        for p in self.patches:
            p.start()
        mp.clear_cache()
        w._searches.clear()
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
        self.calls.append((app, method, path, params, timeout))
        if method != "GET":
            raise AssertionError(f"the hub never changes the apps here: {method} {path}")
        if path == "/api/v3/series/9":
            return {"id": 9, "title": "Friends", "runtime": 22}
        if path == "/api/v3/episode":
            return [{"id": 1000 + n, "seasonNumber": 1, "episodeNumber": n, "hasFile": True, "episodeFileId": 500 + n} for n in NUMBERS]
        if path == "/api/v3/episodefile":
            return [{"id": 500 + n, "size": 0.2 * GB, "mediaInfo": {"runTime": "22:00", "videoCodec": "x265",
                                                                     "resolution": "1280x720", "audioLanguages": "eng"}} for n in NUMBERS]
        if path == "/api/v3/release":
            return [JOY, PLAIN, ALL10, OTHER_SEASON]
        if path == "/api/v3/blocklist":
            if app == "radarr":
                return {"records": [{"id": 20, "movieId": 88, "movie": {"title": "Goldfinger", "year": 1964},
                                     "sourceTitle": "Goldfinger (1964) 1080p HEVC", "date": "2026-11-28T19:10:04Z",
                                     "message": "Manually marked as failed", "indexer": "1337x (Prowlarr)"}]}
            return {"records": [{"id": 5, "seriesId": 9, "series": {"title": "Friends"}, "episodeIds": [1001],
                                 "sourceTitle": "Friends.S01.Joy", "date": "2026-12-08T16:35:02Z", "message": "Manually marked as failed"}]}
        return None

    def search(self):
        r = self.client.post("/api/media/better/search", json={"kind": "series", "id": 9, "season": 1}, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def saved(self):
        return json.loads(self.overrides.read_text(encoding="utf-8"))

    def test_search_ranks_and_never_sends_guids(self):
        data = self.search()
        self.assertEqual(data["key"], "sonarr:9:1")
        self.assertEqual(data["candidates"][0]["title"], JOY["title"])
        self.assertEqual(data["now"]["gb_per_hour"], 0.55)
        self.assertNotIn("SECRET", json.dumps(data))
        self.assertNotIn("guid", json.dumps(data))
        (search,) = [c for c in self.calls if c[2] == "/api/v3/release"]
        self.assertEqual((search[3], search[4]), ({"seriesId": 9, "seasonNumber": 1}, w.SEARCH_TIMEOUT))
        r = self.client.post("/api/media/better/search", json={"kind": "series", "id": 9}, headers=self.headers)
        self.assertEqual(r.status_code, 400, "a season is required")

    def test_choose_writes_a_request_for_the_doctor(self):
        data = self.search()
        r = self.client.post("/api/media/better/choose", json={"key": data["key"], "token": data["candidates"][0]["token"]},
                             headers=self.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        req = self.saved()["better_copy"]["sonarr:9:1"]
        self.assertEqual((req["title"], req["indexer_id"], req["info_hash"]), (JOY["title"], 2, JOY["infoHash"].upper()))
        status = self.client.get("/api/media/better/status", headers=self.headers).get_json()
        self.assertEqual(status["items"]["sonarr:9:1"]["state"], "waiting")
        r = self.client.post("/api/media/insights/compact", json={"action": "next", "series_id": 9, "season": 2}, headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertIn("sonarr:9:1", self.saved()["better_copy"], "another write to the file keeps the request")

    def test_choose_refuses_unknown_or_unchoosable(self):
        data = self.search()
        r = self.client.post("/api/media/better/choose", json={"key": data["key"], "token": "nope"}, headers=self.headers)
        self.assertEqual(r.status_code, 409)
        all10 = next(c for c in data["candidates"] if c["title"] == ALL10["title"])
        r = self.client.post("/api/media/better/choose", json={"key": data["key"], "token": all10["token"]}, headers=self.headers)
        self.assertEqual(r.status_code, 409)
        self.assertIn("several seasons", r.get_json()["error"])
        self.status.write_text(json.dumps({"compact": {"mode": "off"}}), encoding="utf-8")
        r = self.client.post("/api/media/better/choose", json={"key": data["key"], "token": data["candidates"][0]["token"]},
                             headers=self.headers)
        self.assertEqual(r.status_code, 409)
        self.assertIn("switched off", r.get_json()["error"])
        self.assertFalse(self.overrides.exists())

    def test_blocklist_and_retry(self):
        data = self.client.get("/api/media/blocklist", headers=self.headers).get_json()
        self.assertEqual([(r["key"], r["title"]) for r in data["items"]],
                         [("sonarr:9:1", "Friends S01"), ("radarr:88", "Goldfinger (1964)")])
        r = self.client.post("/api/media/blocklist/retry", json={"app": "radarr", "id": 20}, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        req = self.saved()["better_copy"]["radarr:88"]
        self.assertEqual((req["title"], req["blocklist_id"]), ("Goldfinger (1964) 1080p HEVC", 20))
        r = self.client.post("/api/media/blocklist/retry", json={"app": "radarr", "id": 99}, headers=self.headers)
        self.assertEqual(r.status_code, 404)
        r = self.client.post("/api/media/blocklist/retry", json={"app": "lidarr", "id": 1}, headers=self.headers)
        self.assertEqual(r.status_code, 400)

    def test_family_role_cannot_reach_it(self):
        from core import auth
        self.assertNotIn("/api/media/blocklist", auth.FAMILY_ALLOWED_GET_PATHS)
        self.assertNotIn("/api/media/better/choose", auth.FAMILY_ALLOWED_POST_PATHS)


if __name__ == "__main__":
    unittest.main()
