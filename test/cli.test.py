#!/usr/bin/env python3
"""Exercise datacore CLI dispatch guards without starting Docker or services."""

import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
DATACORE = REPO / "datacore"


class CliGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="datacore-cli-test-")
        self.home = Path(self.tmp.name)
        self.real_home = self.home
        self.socket = self.real_home / ".colima/default/docker.sock"
        self.socket.parent.mkdir(parents=True)
        self.socket.touch()
        self.socket.with_suffix(".sock.fixture-socket").touch()
        self.install_root = self.home / ".datacore"
        self.current = self.install_root / "current"
        self.current.mkdir(parents=True)
        self.cli = self.home / "cli/datacore"
        (self.cli.parent / "lib").mkdir(parents=True)
        self.cli.write_text(DATACORE.read_text())
        colima_helper = (REPO / "lib/colima.sh").read_text()
        (self.cli.parent / "lib/colima.sh").write_text(colima_helper.replace(
            " /Applications/Docker.app /var/run/docker.sock",
            ' "$HOME/system/Applications/Docker.app" "$HOME/system/var/run/docker.sock"',
        ).replace(
            'env -i HOME="$HOME" PATH="$PATH" LC_ALL=C /usr/bin/curl', '"$HOME/desktop-curl"',
        ))
        bun = self.home / "bun"
        bun.write_text('#!/bin/sh\nexec node "$@"\n')
        bun.chmod(0o755)
        desktop_curl = self.home / "desktop-curl"
        desktop_curl.write_text("#!/bin/sh\nprintf '%s\\n200' '[]'\n")
        desktop_curl.chmod(0o755)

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
        fake_id = self.home / "id"
        fake_id.write_text('#!/bin/sh\ntest "$1" = -P\nprintf "test:*:1:1::0:0:Test:%s:/bin/sh\\n" "$TEST_REAL_HOME"\n')
        fake_id.chmod(0o755)
        fake_test = self.home / "test"
        fake_test.write_text('''#!/bin/sh
# Model socket presence without binding a socket in a restricted test runner.
if [ "$1" = -S ]; then
  [ -f "$2" ] && [ -f "$2.fixture-socket" ]
else
  exec /bin/test "$@"
fi
''')
        fake_test.chmod(0o755)

        fake_docker = self.home / "docker"
        fake_docker.write_text(r"""#!/bin/sh
set -eu
test "$DOCKER_HOST" = "unix://$TEST_REAL_HOME/.colima/default/docker.sock"
test "${DOCKER_CONTEXT+x}" != x
case "$*" in
  info)
    touch "$TEST_REAL_HOME/colima-info"
    test -f "$TEST_REAL_HOME/colima-socket-ready" ;;
  'compose up') touch "$TEST_REAL_HOME/compose-invoked" ;;
  *) exit 99 ;;
esac
""")
        fake_docker.chmod(0o755)

        fake_colima = self.home / "colima"
        fake_colima.write_text("""#!/bin/sh
set -eu
test "$*" = 'start --profile default --activate=false'
test "${COLIMA_HOME+x}" != x
test "$HOME" = "$TEST_REAL_HOME"
touch "$HOME/colima-invoked"
test "${TEST_COLIMA_FAIL:-0}" = 0
touch "$HOME/colima-socket-ready"
""")
        fake_colima.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, **test_env):
        env = {
            **{key: value for key, value in os.environ.items()
               if key not in ("DOCKER_CONFIG", "DOCKER_HOST", "DOCKER_CONTEXT", "COLIMA_HOME")},
            "HOME": str(self.home),
            "TMPDIR": str(self.home),
            "PATH": f"{self.home}:{os.environ['PATH']}",
            "DATACORE_INSTALL_ROOT": str(self.install_root),
            "TEST_OS": "Linux",
            "TEST_REAL_HOME": str(self.real_home),
            **test_env,
        }
        return subprocess.run(
            ["sh", str(self.cli), *args],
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

    def test_start_ignores_inherited_context_and_accepts_the_exact_host(self):
        result = self.run_cli(
            "start", TEST_OS="Darwin", DOCKER_CONTEXT="default", DOCKER_HOST=f"unix://{self.socket}",
            COLIMA_HOME="/elsewhere",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.home / "colima-invoked").exists())
        self.assertTrue((self.home / "compose-invoked").exists())
        self.assertTrue(self.start_marker.exists())

    def test_start_refuses_an_inherited_host_that_differs(self):
        for host in ("unix:///fixture-private.sock", ""):
            with self.subTest(host_is_empty=not host):
                result = self.run_cli("start", TEST_OS="Darwin", DOCKER_HOST=host)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("[docker_host_override]", result.stderr)
                self.assertNotIn("fixture-private", result.stderr)
                self.assertFalse((self.home / "colima-invoked").exists())
                self.assertFalse(self.start_marker.exists())

    def test_start_uses_account_home_even_if_home_is_changed(self):
        other_home = self.home / "alternate home"
        other_home.mkdir()
        result = self.run_cli("start", TEST_OS="Darwin", HOME=str(other_home), DOCKER_CONTEXT="colima")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.home / "colima-socket-ready").exists())
        self.assertTrue((self.home / "colima-info").exists())
        self.assertTrue((self.home / "compose-invoked").exists())
        self.assertTrue((other_home / "start-invoked").exists())

    def test_colima_start_failure_blocks_the_bundle_start(self):
        result = self.run_cli("start", TEST_OS="Darwin", TEST_COLIMA_FAIL="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[colima_unavailable]", result.stderr)
        self.assertIn("Run: env -u COLIMA_HOME colima start --profile default --activate=false", result.stderr)
        self.assertTrue((self.home / "colima-invoked").exists())
        self.assertFalse(self.start_marker.exists())

    def test_desktop_clearance_is_required_for_start_backup_and_restore(self):
        options = {"TEST_OS": "Darwin"}
        (self.home / "Applications/Docker.app").mkdir(parents=True)
        clearance = self.install_root / ".docker-desktop-cleared"
        clearance.symlink_to(self.home)
        for args in (("start", "--confirm-no-docker-desktop-stack"),
                     ("backup",), ("restore", "archive.tar.gz")):
            with self.subTest(args=args):
                result = self.run_cli(*args, **options)
                self.assertIn("[docker_desktop_unverified]", result.stderr)
        for marker in (self.start_marker, self.backup_marker, self.restore_marker):
            self.assertFalse(marker.exists())
        self.assertTrue(clearance.is_symlink())
        desktop = self.home / ".docker/run/docker.sock"
        desktop.parent.mkdir(parents=True)
        desktop.touch()
        desktop.with_suffix(".sock.fixture-socket").touch()
        result = self.run_cli("start", **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(clearance.is_file())
        self.assertFalse(clearance.is_symlink())
        self.assertTrue(self.start_marker.exists())
        self.start_marker.unlink()
        desktop.unlink()
        result = self.run_cli("start", **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.start_marker.exists())
        self.start_marker.unlink()
        clearance.unlink()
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

    def test_manual_start_refuses_duplicate_env_keys_before_starting_colima(self):
        (self.current / ".env").write_text(
            "COMPOSE_PROJECT_NAME=fixture-private-first\n"
            "export COMPOSE_PROJECT_NAME=fixture-private-second\n"
        )
        result = self.run_cli("start", TEST_OS="Darwin")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("[bundle_env_duplicate_key]", result.stderr)
        self.assertIn("COMPOSE_PROJECT_NAME on lines 1 and 2", result.stderr)
        self.assertNotIn("fixture-private-", result.stdout + result.stderr)
        self.assertFalse((self.home / "colima-invoked").exists())
        self.assertFalse(self.start_marker.exists())

    def test_manual_start_refuses_conflicting_project_aliases(self):
        (self.current / ".env").write_text(
            "DATACORE_LOCAL_COMPOSE_PROJECT=fixture-private-first\n"
            "export COMPOSE_PROJECT_NAME=fixture-private-second\n"
        )
        for platform in ("Darwin", "Linux"):
            with self.subTest(platform=platform):
                result = self.run_cli("start", TEST_OS=platform)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("[bundle_env_project_conflict]", result.stderr)
                self.assertIn("DATACORE_LOCAL_COMPOSE_PROJECT on line 1", result.stderr)
                self.assertIn("COMPOSE_PROJECT_NAME on line 2", result.stderr)
                self.assertNotIn("fixture-private-", result.stdout + result.stderr)
                self.assertFalse((self.home / "colima-invoked").exists())
                self.assertFalse(self.start_marker.exists())

    def test_missing_socket_or_regular_file_is_unavailable_without_a_docker_probe(self):
        self.socket.unlink()
        self.socket.with_suffix(".sock.fixture-socket").unlink()
        for socket_present in (False, True):
            with self.subTest(regular_file=socket_present):
                if socket_present:
                    self.socket.touch()
                result = self.run_cli("status", TEST_OS="Darwin")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("[colima_unavailable]", result.stderr)
                self.assertIn("colima start", result.stderr)
                self.assertFalse((self.home / "colima-info").exists())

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
