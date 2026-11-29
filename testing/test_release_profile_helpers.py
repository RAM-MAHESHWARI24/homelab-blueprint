"""
Root helpers behind the Control Hub's Release profiles card (media pipeline plan section 9.3).

* system/helpers/homelab-config-apply: the release preferences (media_* keys) are validated
  with the Setup Wizard's own rules, and an install upgraded from before that wizard step keeps
  its choices from mediaserver.env when any setting is applied (they used to reset to defaults).
  Installed copies find the checkout from the install manifest, not from /usr/local/sbin.
* system/helpers/homelab-media-profiles: accepts only `check` and `apply`, and builds the same
  wire_arr.py command line as the installer and the cron job.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
HELPERS = REPO_ROOT / "system" / "helpers"


def load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


config_apply = load("homelab_config_apply", HELPERS / "homelab-config-apply")
media_profiles = load("homelab_media_profiles", HELPERS / "homelab-media-profiles")

UPGRADED_ENV = ("MEDIA_PROFILES=on\nMEDIA_SECOND_LANGUAGE=Hindi\nMEDIA_DEFAULT_PROFILE=compact\nMEDIA_CODECS=hevc\n"
                "MEDIA_SEEDING=while-it-helps\nMEDIA_STUCK_DOWNLOADS=replace\nMEDIA_PUBLIC_TRACKERS=on\n")


class ConfigApplyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.etc = Path(self.tmp.name)
        self.cfg = self.etc / "config.json"
        self.cfg.write_text(json.dumps({"timezone": "UTC", "hdd_data": "/mnt/hdd/data"}), encoding="utf-8")
        (self.etc / "mediaserver.env").write_text(UPGRADED_ENV, encoding="utf-8")
        self.rendered = []
        patches = [mock.patch.object(config_apply, "CONFIG_JSON", self.cfg),
                   mock.patch.object(config_apply, "BACKUP_JSON", self.etc / "config.json.bak"),
                   mock.patch.object(config_apply, "sync_all_blueprint_envs",
                                     side_effect=lambda root, cfg, env_dir=None: self.rendered.append(dict(cfg)) or {})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def saved(self):
        return json.loads(self.cfg.read_text(encoding="utf-8"))


class TestReleasePreferences(ConfigApplyCase):
    def test_upgraded_install_keeps_its_choices_on_any_apply(self):
        res = config_apply.cmd_apply({"timezone": "Asia/Kolkata"})
        self.assertTrue(res["ok"], res)
        cfg = self.rendered[-1]
        self.assertEqual(cfg["media_second_language"], "Hindi", "the env renderer must not drop the language")
        self.assertTrue(cfg["media_profiles"])
        self.assertEqual(cfg["media_codecs"], ["hevc"])
        self.assertEqual(self.saved()["media_second_language"], "Hindi", "recorded in config.json from now on")

    def test_opted_out_install_stays_opted_out(self):
        (self.etc / "mediaserver.env").write_text("MEDIA_SECOND_LANGUAGE=\n", encoding="utf-8")
        config_apply.cmd_apply({"timezone": "Asia/Kolkata"})
        self.assertFalse(self.rendered[-1]["media_profiles"], "no MEDIA_PROFILES line means the pack stays off")

    def test_change_language_and_profile(self):
        res = config_apply.cmd_apply({"media_default_profile": "family", "media_codecs": ["hevc", "av1"]})
        self.assertTrue(res["ok"], res)
        changed = {c["field"]: (c["old"], c["new"]) for c in res["changes"]}
        self.assertEqual(changed["media_default_profile"], ("compact", "family"))
        self.assertEqual(changed["media_codecs"], (["hevc"], ["hevc", "av1"]))
        self.assertEqual(self.saved()["media_default_profile"], "family")

    def test_family_needs_a_language(self):
        res = config_apply.cmd_preview({"media_second_language": "", "media_default_profile": "family"})
        self.assertFalse(res["valid"])
        self.assertTrue(any("second audio language" in e for e in res["errors"]), res["errors"])

    def test_rejects_unknown_values(self):
        for payload in ({"media_second_language": "Klingon"}, {"media_codecs": "h266"}, {"media_seeding": "forever"},
                        {"media_stuck_downloads": "delete"}, {"media_default_profile": "4k"}):
            res = config_apply.cmd_preview(payload)
            self.assertFalse(res["valid"], payload)

    def test_language_is_matched_case_insensitively(self):
        res = config_apply.cmd_apply({"media_second_language": "tamil"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.saved()["media_second_language"], "Tamil")

    def test_unchanged_values_make_no_change(self):
        res = config_apply.cmd_preview({"media_second_language": "Hindi", "media_seeding": "while-it-helps"})
        self.assertTrue(res["valid"])
        self.assertEqual(res["changes"], [])

    def test_undo_keeps_env_choices(self):
        config_apply.cmd_apply({"timezone": "Asia/Kolkata"})
        config_apply.cmd_undo()
        self.assertEqual(self.rendered[-1]["media_second_language"], "Hindi")


class TestRepoRoot(unittest.TestCase):
    def test_checkout_copy_uses_its_checkout(self):
        self.assertEqual(config_apply.REPO_ROOT, REPO_ROOT)

    def test_installed_copy_reads_the_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            sbin, state = Path(tmp) / "sbin", Path(tmp) / "state"
            sbin.mkdir()
            state.mkdir()
            (state / "installed.json").write_text(json.dumps({"install_dir": str(REPO_ROOT)}), encoding="utf-8")
            for name in ("homelab-config-apply", "homelab-media-profiles"):
                shutil.copy(HELPERS / name, sbin / name)
            env = {"HOMELAB_STATE_DIR": str(state), "HOMELAB_BLUEPRINT_ROOT": "", "HOMELAB_INSTALL_DIR": ""}
            with mock.patch.dict("os.environ", env):
                installed = load("installed_config_apply", sbin / "homelab-config-apply")
                self.assertEqual(installed.REPO_ROOT, REPO_ROOT)
                installed_mp = load("installed_media_profiles", sbin / "homelab-media-profiles")
                self.assertEqual(installed_mp.repo_root(), REPO_ROOT)


class TestMediaProfilesHelper(unittest.TestCase):
    def test_only_check_and_apply(self):
        for argv in (["x"], ["x", "migrate"], ["x", "check", "--status-file=/etc/shadow"], ["x", "apply", "now"]):
            with mock.patch.object(media_profiles, "run") as run, mock.patch("builtins.print"):
                self.assertEqual(media_profiles.main(argv), 2, argv)
                run.assert_not_called()

    def test_check_command_matches_the_cron_job(self):
        cmd = media_profiles.build_command("check", {"config_dir": "/srv/app/mediaserver"}, Path("/opt/hb"))
        self.assertEqual(cmd[1:4], [str(Path("/opt/hb/apps/mediaserver/scripts/wire_arr.py")), "profiles", "check"])
        self.assertIn("--status-file", cmd)
        self.assertEqual(cmd[cmd.index("--config-dir") + 1], "/srv/app/mediaserver")
        self.assertNotIn("--data-dir", cmd)
        cron = (REPO_ROOT / "apps" / "mediaserver" / "host" / "cron" / "mediaserver-profiles").read_text(encoding="utf-8")
        for flag in ("profiles check", "--config-dir", "--env-file", "--status-file {{STATE_DIR}}/media-profiles/status.json"):
            self.assertIn(flag, cron)

    def test_apply_command_carries_the_data_root(self):
        cmd = media_profiles.build_command("apply", {"config_dir": "./config", "hdd_data": "/mnt/pool/data", "puid": 1001},
                                           Path("/opt/hb"))
        self.assertEqual(cmd[cmd.index("--data-dir") + 1], "/mnt/pool/data")
        self.assertEqual(cmd[cmd.index("--puid") + 1], "1001")
        self.assertTrue(cmd[cmd.index("--config-dir") + 1].endswith("mediaserver"), "./config falls back to appdata")

    def test_sudoers_allows_exactly_the_two_actions(self):
        sudoers = (REPO_ROOT / "system" / "systemd" / "homelab-sudoers.example").read_text(encoding="utf-8")
        lines = [ln for ln in sudoers.splitlines() if "homelab-media-profiles" in ln and not ln.startswith("#")]
        self.assertEqual(sorted(ln.split()[-1] for ln in lines), ["apply", "check"])
        self.assertFalse(any(ln.rstrip().endswith("*") for ln in lines))

    @unittest.skipIf(sys.platform == "win32", "fcntl locking is Linux-only")
    def test_run_records_the_result_and_clears_the_running_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "media-profiles"
            fake = Path(tmp) / "apps" / "mediaserver" / "scripts" / "wire_arr.py"
            fake.parent.mkdir(parents=True)
            fake.write_text(
                "import json, sys\n"
                "p = sys.argv[sys.argv.index('--status-file') + 1]\n"
                "assert __import__('os').path.exists(p.replace('status.json', 'running.json'))\n"
                "json.dump({'in_sync': False, 'changes': [{}], 'findings': []}, open(p, 'w'))\n"
                "sys.exit(1)\n", encoding="utf-8")
            with mock.patch.object(media_profiles, "STATE_DIR", state), \
                 mock.patch.object(media_profiles, "PYTHON", sys.executable), \
                 mock.patch.object(media_profiles, "repo_root", return_value=Path(tmp)), \
                 mock.patch.object(media_profiles, "load_config", return_value={}):
                res = media_profiles.run("check")
            self.assertTrue(res["ok"], res)
            self.assertEqual((res["rc"], res["in_sync"], res["changes"]), (1, False, 1))
            self.assertFalse((state / "running.json").exists())
            self.assertTrue((state / "check.log").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
