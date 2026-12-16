"""The media recycle bin in system/helpers/homelab-storage-ops: `scan` reports each title in
the recycle bin and whether every video in it has a replacement in the library; `clean
recycle_verified` deletes only those titles.

Layout follows the live server (2026-12-08): Sonarr and Radarr move replaced files to
`<HDD_DATA>/media/.recycle/<Series or Film folder>/...`; the library is `media/tv` and
`media/movies`; the folder name can differ in its year (``Derek (2013)`` vs ``Derek (2019)``)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "system" / "helpers" / "homelab-storage-ops"


def load():
    loader = importlib.machinery.SourceFileLoader("homelab_storage_ops", str(HELPER))
    spec = importlib.util.spec_from_loader("homelab_storage_ops", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ops = load()


def write(path: Path, size: int = 10) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


class TestRecycleBin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name) / "data"
        self.media = data / "media"
        self.recycle = self.media / ".recycle"
        self.paths = {"recycle": self.recycle, "libraries": [self.media / "tv", self.media / "movies"]}
        # Library: new copies.
        for n in range(1, 4):
            write(self.media / "tv" / "Khauf (2022)" / "Season 1" / f"Khauf (2022) - S01E{n:02d} - x [WEBDL-1080p].mkv")
        write(self.media / "tv" / "Derek (2019)" / "Season 1" / "Derek - S01E01 [Bluray-1080p].mkv")
        write(self.media / "movies" / "Clayface (2026)" / "Clayface (2026) [WEBRip-1080p].mkv")
        # Recycle bin: replaced copies.
        for n in range(1, 4):
            write(self.recycle / "Khauf (2022)" / "Season 1" / f"Khauf - S01E{n:02d} - x [WEBDL-720p].mkv", 1000)
            write(self.recycle / "Khauf (2022)" / "Season 1" / f"Khauf - S01E{n:02d} - x [WEBDL-720p].nfo", 5)
        write(self.recycle / "Derek (2013)" / "Season 1" / "Derek - S01E01 [SDTV].avi", 500)
        write(self.recycle / "Clayface (2026)" / "Clayface (2026) [WEBRip-1080p]-YTS.mp4", 2000)
        write(self.recycle / "Panchayat (2020)" / "Panchayat - S05E01.archos.nfo", 3)          # leftovers only

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self):
        return {r["title"]: r for r in ops._recycle_report(self.paths)["titles"]}

    def test_titles_with_a_replacement_for_every_video_are_verified(self):
        rows = self.rows()
        self.assertTrue(rows["Khauf (2022)"]["verified"])
        self.assertEqual(rows["Khauf (2022)"]["videos"], 3)
        self.assertEqual(rows["Khauf (2022)"]["bytes"], 3015)
        self.assertTrue(rows["Derek (2013)"]["verified"], "the year in the folder name may differ")
        self.assertTrue(rows["Clayface (2026)"]["verified"])
        self.assertTrue(rows["Panchayat (2020)"]["verified"], "metadata leftovers have no video to lose")

    def test_a_missing_episode_keeps_the_title(self):
        (self.media / "tv" / "Khauf (2022)" / "Season 1" / "Khauf (2022) - S01E02 - x [WEBDL-1080p].mkv").unlink()
        row = self.rows()["Khauf (2022)"]
        self.assertFalse(row["verified"])
        self.assertIn("S01E02", row["reason"])

    def test_a_title_no_longer_in_the_library_is_kept(self):
        write(self.recycle / "Old Show (2001)" / "Season 1" / "Old Show - S01E01.mkv", 100)
        row = self.rows()["Old Show (2001)"]
        self.assertFalse(row["verified"])
        self.assertIn("not in the library", row["reason"])

    def test_clean_deletes_only_verified_titles(self):
        write(self.recycle / "Old Show (2001)" / "Season 1" / "Old Show - S01E01.mkv", 100)
        res = ops._clean_recycle_verified(self.paths)
        self.assertTrue(res["ok"])
        self.assertEqual(sorted(res["titles"]), ["Clayface (2026)", "Derek (2013)", "Khauf (2022)", "Panchayat (2020)"])
        self.assertEqual(sorted(p.name for p in self.recycle.iterdir()), ["Old Show (2001)"])
        self.assertTrue(self.recycle.is_dir(), "the recycle bin itself stays")
        self.assertEqual(res["freed_bytes"], 3015 + 500 + 2000 + 3)
        self.assertIn("Kept 1 title", res["message"])
        self.assertTrue(any(self.media.joinpath("tv", "Khauf (2022)").rglob("*.mkv")), "the library is untouched")

    def test_hard_linked_files_free_nothing(self):
        link_target = self.media.parent / "torrents" / "Clayface.mp4"
        link_target.parent.mkdir(parents=True)
        os.link(self.recycle / "Clayface (2026)" / "Clayface (2026) [WEBRip-1080p]-YTS.mp4", link_target)
        row = self.rows()["Clayface (2026)"]
        self.assertEqual(row["bytes"], 2000)
        self.assertEqual(row["frees_bytes"], 0)

    @unittest.skipIf(sys.platform == "win32", "symlinks need extra rights on Windows")
    def test_a_symlinked_folder_is_never_followed(self):
        outside = Path(self.tmp.name) / "outside"
        write(outside / "Clayface (2026) [WEBRip-1080p].mkv", 50)
        os.symlink(outside, self.recycle / "Clayface (2026) link")
        ops._clean_recycle_verified(self.paths)
        self.assertTrue((outside / "Clayface (2026) [WEBRip-1080p].mkv").exists())

    def test_no_recycle_bin(self):
        paths = {"recycle": Path(self.tmp.name) / "nope", "libraries": []}
        self.assertFalse(ops._recycle_report(paths)["present"])
        self.assertFalse(ops._clean_recycle_verified(paths)["ok"])

    def test_paths_come_from_the_env_file_only(self):
        paths = ops._resolve_paths({"HDD_DATA": "/mnt/hdd/data"})
        self.assertEqual(paths["recycle"], Path("/mnt/hdd/data/media/.recycle"))
        self.assertIsNone(ops._resolve_paths({})["recycle"])
        self.assertEqual(ops._resolve_paths({"HDD_DATA": "/d", "MEDIA_RECYCLE_DIR": "/r"})["recycle"], Path("/r"))

    def test_media_inventory_reports_folders_videos_and_tmm(self):
        write(self.media / "movies" / ".deletedByTMM" / "old.nfo", 12)
        write(self.media / "tv" / "loose.mkv", 25)
        inv = ops._media_inventory(self.paths)
        self.assertTrue(inv["present"])
        self.assertEqual([f["name"] for f in inv["movies"]["folders"]], ["Clayface (2026)"])
        self.assertEqual(inv["movies"]["tmm_dirs"][0]["rel"], "movies/.deletedByTMM")
        self.assertEqual(inv["tv"]["loose_videos"], [{"rel": "loose.mkv", "bytes": 25}])
        self.assertEqual(len(inv["tv"]["folders"][0]["videos"]), 3)


if __name__ == "__main__":
    unittest.main()
