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
        fake_start.write_text(
            '#!/bin/sh\n'
            'if [ "$TEST_OS" = Darwin ]; then docker compose up || exit $?; fi\n'
            'touch "$HOME/start-invoked"\n'
        )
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

        fake_uname = self.home / "uname"
        fake_uname.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_OS"\n')
        fake_uname.chmod(0o755)

        fake_docker = self.home / "docker"
        fake_docker.write_text(r"""#!/bin/sh
set -eu
case "$*" in
  'context inspect desktop-linux')
    test "${DOCKER_HOST+x}${DOCKER_CONTEXT+x}" = ''
    test "${TEST_DESKTOP_OFFLINE:-0}" = 1
    exit $? ;;
  '--context desktop-linux '*)
    test "${DOCKER_HOST+x}${DOCKER_CONTEXT+x}" = ''
    exit 1 ;;
esac
test "$DOCKER_CONTEXT" = colima
test "${DOCKER_HOST+x}" != x
case "$*" in
  'context inspect colima --format {{.Endpoints.docker.Host}}')
    printf '%s\n' "${TEST_COLIMA_ENDPOINT:-unix://$HOME/.colima/default/docker.sock}" ;;
  info) test -f "$HOME/colima-running" ;;
  'compose up') touch "$HOME/compose-invoked" ;;
  *) exit 99 ;;
esac
""")
        fake_docker.chmod(0o755)

        fake_colima = self.home / "colima"
        fake_colima.write_text("""#!/bin/sh
set -eu
test "$*" = 'start --profile default --activate=false'
test "${COLIMA_HOME+x}" != x
touch "$HOME/colima-invoked"
test "${TEST_COLIMA_FAIL:-0}" = 0
touch "$HOME/colima-running"
""")
        fake_colima.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, **test_env):
        env = {
            **os.environ,
            "HOME": str(self.home),
            "TMPDIR": str(self.home),
            "PATH": f"{self.home}:{os.environ['PATH']}",
            "DATACORE_INSTALL_ROOT": str(self.install_root),
            "TEST_OS": "Linux",
            **test_env,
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

    def test_start_ignores_the_active_context_and_host_override_and_starts_colima(self):
        result = self.run_cli(
            "start", TEST_OS="Darwin", DOCKER_CONTEXT="default", DOCKER_HOST="unix:///elsewhere.sock",
            COLIMA_HOME="/elsewhere",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.home / "colima-invoked").exists())
        self.assertTrue((self.home / "compose-invoked").exists())
        self.assertTrue(self.start_marker.exists())

    def test_colima_start_failure_blocks_the_bundle_start(self):
        result = self.run_cli("start", TEST_OS="Darwin", TEST_COLIMA_FAIL="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[colima_unavailable]", result.stderr)
        self.assertIn("Run: env -u COLIMA_HOME colima start --profile default --activate=false", result.stderr)
        self.assertTrue((self.home / "colima-invoked").exists())
        self.assertFalse(self.start_marker.exists())

    def test_manual_start_can_confirm_an_offline_desktop_for_one_invocation(self):
        options = {"TEST_OS": "Darwin", "TEST_DESKTOP_OFFLINE": "1"}
        result = self.run_cli("start", **options)
        self.assertIn("[docker_desktop_unverified]", result.stderr)
        self.assertFalse(self.start_marker.exists())
        result = self.run_cli("start", "--confirm-no-docker-desktop-stack", **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.start_marker.exists())
        self.start_marker.unlink()
        result = self.run_cli("start", **options)
        self.assertIn("[docker_desktop_unverified]", result.stderr)
        self.assertFalse(self.start_marker.exists())

    def test_manual_start_rejects_saved_docker_target_overrides(self):
        config = self.current / ".env"
        assignment = "DOCKER_HOST=fixture-private-host\n"
        config.write_text(assignment)
        result = self.run_cli("start", TEST_OS="Darwin")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"[bundle_docker_target_override] DOCKER_HOST in {config}", result.stderr)
        self.assertNotIn("fixture-private-host", result.stderr)
        self.assertEqual(config.read_text(), assignment)
        self.assertFalse(self.start_marker.exists())

    def test_retargeted_colima_context_blocks_the_bundle_start(self):
        result = self.run_cli("start", TEST_OS="Darwin", TEST_COLIMA_ENDPOINT="unix:///elsewhere.sock")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[colima_unavailable]", result.stderr)
        self.assertFalse((self.home / "compose-invoked").exists())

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
