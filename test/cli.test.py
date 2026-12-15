#!/usr/bin/env python3
"""Exercise datacore CLI dispatch guards without starting Docker or services."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
DATACORE = REPO / "datacore"


class CliGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="datacore-cli-test-")
        self.home = Path(self.tmp.name)
        self.install_root = self.home / ".datacore"
        self.current = self.install_root / "current"
        self.current.mkdir(parents=True)

        self.backup_marker = self.home / "backup-invoked"
        self.restore_marker = self.home / "restore-invoked"
        self.start_marker = self.home / "start-invoked"
        self.fetch_marker = self.home / "fetch-invoked"

        fake_start = self.current / "start-datacore-local.sh"
        fake_start.write_text('#!/bin/sh\ntouch "$HOME/start-invoked"\n')
        fake_start.chmod(0o755)
        fake_curl = self.home / "curl"
        fake_curl.write_text('#!/bin/sh\ntouch "$HOME/fetch-invoked"\nexit 99\n')
        fake_curl.chmod(0o755)

        fake_backup = self.current / "backup-datacore-local.sh"
        fake_backup.write_text('#!/bin/sh\ntouch "$HOME/backup-invoked"\n')
        fake_backup.chmod(0o755)

        fake_restore = self.current / "restore-datacore-local.sh"
        fake_restore.write_text('#!/bin/sh\ntouch "$HOME/restore-invoked"\n')
        fake_restore.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        env = {
            **os.environ,
            "HOME": str(self.home),
            "TMPDIR": str(self.home),
            "PATH": f"{self.home}:{os.environ['PATH']}",
            "DATACORE_INSTALL_ROOT": str(self.install_root),
        }
        return subprocess.run(
            ["sh", str(DATACORE), *args],
            cwd=self.home,
            env=env,
            capture_output=True,
            text=True,
        )

    def test_backup_help_prints_usage_and_does_not_run_bundle_script(self):
        for flag in ["--help", "-h"]:
            with self.subTest(flag=flag):
                result = self.run_cli("backup", flag)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Usage: datacore backup [archive-path]", result.stdout)
                self.assertIn("Stops the Datacore services", result.stdout)
                self.assertIn("bundles before\n0.1.88 leave the services stopped", result.stdout)
                self.assertFalse(self.backup_marker.exists())

    def test_restore_help_prints_usage_and_does_not_run_bundle_script(self):
        for flag in ["--help", "-h"]:
            with self.subTest(flag=flag):
                result = self.run_cli("restore", flag)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Usage: datacore restore <archive-path>", result.stdout)
                self.assertFalse(self.restore_marker.exists())

    def test_backup_without_help_dispatches_to_bundle_script(self):
        result = self.run_cli("backup", str(self.home / "archive.tar.gz"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.backup_marker.exists())

    def test_restore_without_help_dispatches_to_bundle_script(self):
        result = self.run_cli("restore", str(self.home / "archive.tar.gz"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.restore_marker.exists())

    def test_recovery_blocks_any_wrapper_path_that_can_start_services(self):
        (self.install_root / ".pre-update-backup").write_text("candidate-launching\n")
        for args in (("start",), ("backup",), ("restore", "archive.tar.gz"),
                     ("worker", "sync"), ("project", "link"), ("uninstall",)):
            with self.subTest(args=args):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("[rollback_recovery_pending]", result.stderr)
                self.assertIn("datacore recover", result.stderr)
        for marker in (self.start_marker, self.fetch_marker, self.backup_marker, self.restore_marker):
            self.assertFalse(marker.exists())

    def test_update_can_fetch_a_fix_forward_installer_while_start_is_held(self):
        (self.install_root / ".pre-update-backup").write_text("candidate-launching\n")
        fake_curl = self.home / "curl"
        fake_curl.write_text(
            '#!/bin/sh\n'
            'test "$4" = -o || exit 99\n'
            'printf "%s\\n" \'test "$DATACORE_VERSION" = latest\' > "$5"\n'
        )
        result = self.run_cli("update")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.install_root / ".pre-update-backup").exists())
        self.assertFalse(self.start_marker.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
