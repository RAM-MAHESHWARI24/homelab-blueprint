"""Now playing on the TVs: smbstatus --json parsing, names and the sampler fallback.

The fixture follows the shape Samba 4.23 printed on a live server (2026-12-02),
with placeholder addresses: one PC with two mapped shares and a video open,
plus directory handles that must not count.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import smb_activity  # noqa: E402

PC = "192.0.2.20"
TV = "192.0.2.31"
MOVIE = "media/movies/Dune Part Two (2024)/Dune Part Two (2024) [Hindi English] 1080p.mkv"
EPISODE = "media/tv/Slow Horses (2022)/Season 03/Slow Horses - S03E02 - Strange Games.mkv"


def _open(pid, read=True, write=False, at="2026-12-02T20:54:33.645230+05:30"):
    return {
        "server_id": {"pid": pid, "task_id": "0", "vnn": "4294967295", "unique_id": "1"},
        "uid": 1000,
        "share_file_id": 2,
        "opened_at": at,
        "access_mask": {"READ_DATA": read, "WRITE_DATA": write, "APPEND_DATA": False, "text": "R"},
    }


def _file(svc, name, *opens):
    return {
        "service_path": svc,
        "filename": name,
        "fileid": {"devid": 1, "inode": 2, "extid": 0},
        "num_pending_deletes": 0,
        "opens": {f"{o['server_id']['pid']}/{i}": o for i, o in enumerate(opens)},
    }


def fixture(open_files=None):
    return {
        "timestamp": "2026-12-02T20:54:35+0530",
        "version": "4.23.6",
        "sessions": {
            "1": {"session_id": "1", "server_id": {"pid": "100", "task_id": "0"},
                  "remote_machine": PC, "hostname": f"ipv4:{PC}:50123"},
            "2": {"session_id": "2", "server_id": {"pid": "200", "task_id": "0"},
                  "remote_machine": TV, "hostname": f"ipv4:{TV}:41000"},
        },
        "tcons": {
            "a": {"service": "RootFS", "server_id": {"pid": "100"}, "machine": PC,
                  "connected_at": "2026-12-02T19:32:28+05:30"},
            "b": {"service": "MediaDrive", "server_id": {"pid": "100"}, "machine": PC,
                  "connected_at": "2026-12-02T19:32:29+05:30"},
            "c": {"service": "MediaDrive", "server_id": {"pid": "200"}, "machine": TV,
                  "connected_at": "2026-12-02T20:00:00+05:30"},
            "d": {"service": "IPC$", "server_id": {"pid": "200"}, "machine": TV},
        },
        "open_files": open_files or {},
    }


FILES = {
    "/mnt/data/" + MOVIE,
    "/mnt/data/" + EPISODE,
    "/mnt/data/notes/list.txt",
}


def is_file(path):
    return path in FILES


class TestTitles(unittest.TestCase):
    def test_movie_folder_is_the_title(self):
        self.assertEqual(smb_activity.title_from_path("/mnt/data/" + MOVIE),
                         {"kind": "movie", "title": "Dune Part Two (2024)"})

    def test_episode_uses_show_folder_and_code(self):
        self.assertEqual(smb_activity.title_from_path("/mnt/data/" + EPISODE),
                         {"kind": "episode", "title": "Slow Horses (2022) S03E02"})

    def test_loose_file_uses_its_name(self):
        got = smb_activity.title_from_path("/mnt/data/home.videos/Birthday.2019.mp4")
        self.assertEqual(got["kind"], "video")
        self.assertEqual(got["title"], "Birthday 2019")

    def test_client_ip_forms(self):
        self.assertEqual(smb_activity._client_ip("ipv4:192.0.2.5:445"), "192.0.2.5")
        self.assertEqual(smb_activity._client_ip("ipv6:[fe80::1]:445"), "fe80::1")
        self.assertEqual(smb_activity._client_ip("192.0.2.5"), "192.0.2.5")


class TestParse(unittest.TestCase):
    def test_idle_mounts_are_clients_but_nothing_plays(self):
        """Defect D5: a mapped drive with nothing open is not activity."""
        out = smb_activity.parse_smbstatus(fixture(), {TV: "Living Room TV"}, is_file=is_file)
        self.assertEqual(out["now_playing"], [])
        rows = [(c["ip"], c["shares"], c["share"], c["open_files"]) for c in out["clients"]]
        self.assertEqual(rows, [(PC, ["MediaDrive", "RootFS"], "MediaDrive, RootFS", 0),
                                (TV, ["MediaDrive"], "MediaDrive", 0)], "IPC$ is not a share")
        self.assertEqual(out["clients"][0]["connected_at"], "2026-12-02T19:32:28+05:30", "earliest connection")
        self.assertEqual([c["name"] for c in out["clients"] if c["ip"] == TV], ["Living Room TV"])

    def test_tv_playing_a_movie_is_named(self):
        files = {
            "/mnt/data/" + MOVIE: _file("/mnt/data", MOVIE, _open("200")),
            # Nova keeps the folder it browses open: a directory handle
            "/mnt/data/media/movies": _file("/mnt/data", "media/movies", _open("200")),
            "/.": _file("/", ".", _open("100", read=False)),
        }
        out = smb_activity.parse_smbstatus(fixture(files), {TV: "Living Room TV"}, is_file=is_file)
        self.assertEqual(len(out["now_playing"]), 1)
        item = out["now_playing"][0]
        self.assertEqual(item["name"], "Living Room TV")
        self.assertTrue(item["is_known_device"])
        self.assertEqual(item["title"], "Dune Part Two (2024)")
        self.assertEqual(item["kind"], "movie")
        self.assertFalse(item["writing"])
        self.assertEqual(item["client_ip"], TV)
        tv = [c for c in out["clients"] if c["ip"] == TV][0]
        self.assertEqual(tv["open_files"], 1, "directory handles are not open files")

    def test_unknown_device_falls_back_to_ip_and_counts_other_files(self):
        files = {
            "/mnt/data/" + EPISODE: _file("/mnt/data", EPISODE, _open("100"), _open("100")),
            "/mnt/data/notes/list.txt": _file("/mnt/data", "notes/list.txt", _open("100", write=True)),
        }
        out = smb_activity.parse_smbstatus(fixture(files), {}, is_file=is_file)
        self.assertEqual([(p["name"], p["title"]) for p in out["now_playing"]],
                         [(PC, "Slow Horses (2022) S03E02")])
        self.assertFalse(out["now_playing"][0]["is_known_device"])
        pc = [c["open_files"] for c in out["clients"] if c["ip"] == PC]
        self.assertEqual(pc, [2], "two handles on one file count once, plus the text file")

    def test_unreadable_video_path_still_counts(self):
        """The hub runs unprivileged; a video it cannot stat is still playback."""
        files = {"/srv/private/" + MOVIE: _file("/srv/private", MOVIE, _open("200"))}
        out = smb_activity.parse_smbstatus(fixture(files), {}, is_file=lambda p: False)
        self.assertEqual(len(out["now_playing"]), 1)

    def test_garbage_input_is_empty(self):
        for bad in (None, [], {"sessions": "x", "tcons": 3, "open_files": [1]}):
            out = smb_activity.parse_smbstatus(bad, {})
            self.assertEqual(out, {"clients": [], "now_playing": []})


class TestSample(unittest.TestCase):
    def setUp(self):
        smb_activity._json_retry_at = 0.0
        smb_activity.set_name_source(lambda: {TV: "Bedroom TV"})
        self.addCleanup(smb_activity.set_name_source, None)

    def test_json_path(self):
        files = {"/mnt/data/" + MOVIE: _file("/mnt/data", MOVIE, _open("200"))}
        calls = []

        def run(args):
            calls.append(list(args))
            return json.dumps(fixture(files))

        with mock.patch.object(smb_activity.os.path, "isfile", side_effect=is_file):
            out = smb_activity.sample(run=run)
        self.assertTrue(out["open_files_supported"])
        self.assertEqual(out["now_playing"][0]["name"], "Bedroom TV")
        self.assertEqual(calls, [["sudo", "-n", "/usr/bin/smbstatus", "--json"]])

    def test_fallback_to_share_list_and_backoff(self):
        share_text = (
            "\nService      pid     Machine       Connected at                     Encryption   Signing\n"
            "---------------------------------------------------------------------------------------------\n"
            f"MediaDrive   200     {TV}   Tue Dec  2 20:00:00 2026 IST     -            -\n"
            f"IPC$         200     {TV}   Tue Dec  2 20:00:00 2026 IST     -            -\n"
        )
        calls = []

        def run(args):
            calls.append(args[-1])
            return None if args[-1] == "--json" else share_text

        clock = [1000.0]
        out = smb_activity.sample(run=run, now=lambda: clock[0])
        self.assertFalse(out["open_files_supported"])
        self.assertEqual(out["now_playing"], [])
        self.assertEqual([(c["share"], c["ip"], c["name"], c["open_files"]) for c in out["clients"]],
                         [("MediaDrive", TV, "Bedroom TV", None)])
        smb_activity.sample(run=run, now=lambda: clock[0] + 60)
        self.assertEqual(calls, ["--json", "-S", "-S"], "a refused --json is not retried every poll")
        smb_activity.sample(run=run, now=lambda: clock[0] + smb_activity.JSON_RETRY_SEC + 1)
        self.assertEqual(calls[-2:], ["--json", "-S"])

    def test_broken_name_source_is_ignored(self):
        def boom():
            raise RuntimeError("no TV module")

        smb_activity.set_name_source(boom)
        self.assertEqual(smb_activity.device_names(), {})


class TestTvNames(unittest.TestCase):
    def test_nickname_beats_profile_name_and_uses_cached_ip(self):
        from types import SimpleNamespace
        from widgets import tv_updater as widget

        fake = SimpleNamespace(
            load_cached_ips=lambda: {"living": "192.0.2.31"},
            load_nicknames=lambda: {"bedroom": "Parents' TV"},
            get_target_profiles=lambda: [
                {"id": "living", "name": "Living Room TV", "default_ip": "192.0.2.99"},
                {"id": "bedroom", "name": "Bedroom TV", "default_ip": "192.0.2.32"},
            ],
        )
        widget._names_cache.update(at=-1e9, names={})
        with mock.patch.object(widget, "tv_updater", fake), \
                mock.patch.object(widget, "tv_module_installed", return_value=True):
            names = widget.tv_names_by_ip()
        self.assertEqual(names, {"192.0.2.31": "Living Room TV", "192.0.2.32": "Parents' TV"})
        widget._names_cache.update(at=-1e9, names={})

    def test_widget_registers_the_name_source(self):
        src = (Path(__file__).resolve().parent.parent / "widgets" / "tv_updater.py").read_text(encoding="utf-8")
        self.assertIn("smb_activity.set_name_source(tv_names_by_ip)", src)


if __name__ == "__main__":
    unittest.main()
