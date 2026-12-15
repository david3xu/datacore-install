#!/usr/bin/env python3
"""Exercise installer and CI failure paths without Docker, network, or launchd."""

import hashlib
import json
import os
from pathlib import Path
import pty
import re
import shlex
import subprocess
import tarfile
import tempfile
from textwrap import dedent
import unittest


REPO = Path(__file__).resolve().parents[1]
INSTALL = (REPO / "install.sh").read_text()
WORKFLOW = (REPO / ".github/workflows/install.yml").read_text()


def function(name):
    match = re.search(r"^" + re.escape(name) + r"\(\) \{.*?^\}", INSTALL, re.M | re.S)
    if not match:
        raise AssertionError(f"installer function not found: {name}")
    return match.group(0)


def shell(code, home, *, tmpdir=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("DATACORE_")}
    env.update(HOME=str(home), TMPDIR=str(home if tmpdir is None else tmpdir))
    return subprocess.run(
        ["sh", "-c", "set -eu\n" + code], cwd=REPO, env=env,
        text=True, input="", capture_output=True,
    )


HEALTHY = "✓ OK   runtime:reachable\n· SKIP bridge_dispatch:launcher:muse\nsummary: 1 ok, 0 fail, 1 skip (2 total)\n"
MISSING_CLI = "✓ OK   runtime:reachable\n✗ FAIL bridge_dispatch:launcher:muse\nsummary: 1 ok, 1 fail, 0 skip (2 total)\n"
BLOCKING = "✗ FAIL runtime:reachable\nsummary: 0 ok, 1 fail, 0 skip (1 total)\n"

HEALTHY_NEW = "✓ OK   runtime:reachable\n· SKIP bridge_dispatch:launcher:muse\nsummary: 1 ok, 0 fail, 0 warn, 1 skip (2 total)\n"
WARNED_NEW = (
    "✓ OK   runtime:reachable\n"
    "! WARN bridge:bind\n"
    "· SKIP bridge_dispatch:launcher:muse\n"
    "summary: 1 ok, 0 fail, 1 warn, 1 skip (3 total)\n"
)
MISSING_CLI_NEW = (
    "✓ OK   runtime:reachable\n"
    "✗ FAIL bridge_dispatch:launcher:muse\n"
    "summary: 1 ok, 1 fail, 0 warn, 0 skip (2 total)\n"
)
BLOCKING_NEW = "✗ FAIL runtime:reachable\nsummary: 0 ok, 1 fail, 0 warn, 0 skip (1 total)\n"


class InstallFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="datacore-install-flow-")
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def report_ok(self, report, status=0, optional=True):
        log = self.home / "doctor.log"
        log.write_text(report)
        return shell(
            function("doctor_report_ok") + "\n" +
            f"doctor_report_ok {shlex.quote(str(log))} {status} {int(optional)}", self.home,
        )

    def test_complete_report_and_expected_exit_are_required(self):
        cases = [
            ("healthy", HEALTHY, 0, True),
            ("executable path check", HEALTHY.replace("runtime:reachable", "executor_command:/bin/sh"), 0, True),
            ("missing optional CLI", MISSING_CLI, 1, True),
            ("blocking failure", BLOCKING, 1, False),
            ("crash", "Runtime exception before checks\n", 37, False),
            ("empty", "", 0, False),
            ("truncated", "✓ OK   runtime:reachable\n", 0, False),
            ("no checks", "summary: 0 ok, 0 fail, 0 skip (0 total)\n", 0, False),
            ("wrong counts", HEALTHY.replace("1 ok", "2 ok"), 0, False),
            ("wrong total", HEALTHY.replace("2 total", "3 total"), 0, False),
            ("duplicate summary", HEALTHY + HEALTHY.splitlines()[-1] + "\n", 0, False),
            ("exception after summary", HEALTHY + "doctor crashed\n", 1, False),
            ("crash after complete report", HEALTHY, 37, False),
            ("nonzero without failures", HEALTHY, 1, False),
            ("zero despite failures", MISSING_CLI, 0, False),
            ("healthy new format with 0 warn", HEALTHY_NEW, 0, True),
            ("healthy new format with warn > 0", WARNED_NEW, 0, True),
            ("nonzero with warnings but no failures", WARNED_NEW, 1, False),
            ("missing optional CLI new format", MISSING_CLI_NEW, 1, True),
            ("missing optional CLI new format zero exit", MISSING_CLI_NEW, 0, False),
            ("blocking failure new format", BLOCKING_NEW, 1, False),
            ("blocking failure new format zero exit", BLOCKING_NEW, 0, False),
            ("warn count mismatch: check without summary count",
             "✓ OK   runtime:reachable\n! WARN bridge:bind\nsummary: 1 ok, 0 fail, 0 warn, 0 skip (1 total)\n", 0, False),
            ("warn count mismatch: summary count without check",
             "✓ OK   runtime:reachable\nsummary: 1 ok, 0 fail, 1 warn, 0 skip (2 total)\n", 0, False),
            ("warn count mismatch: count differs", WARNED_NEW.replace("1 warn", "2 warn"), 0, False),
            ("malformed summary missing parens",
             "✓ OK   runtime:reachable\nsummary: 1 ok, 0 fail, 0 warn, 0 skip 1 total\n", 0, False),
            ("malformed summary missing fields", "✓ OK   runtime:reachable\nsummary: 1 ok, 0 fail, 0 warn\n", 0, False),
            ("malformed summary non-numeric count",
             "✓ OK   runtime:reachable\nsummary: one ok, 0 fail, 0 warn, 0 skip (1 total)\n", 0, False),
            ("malformed summary wrong total",
             "✓ OK   runtime:reachable\nsummary: 1 ok, 0 fail, 0 warn, 0 skip (2 total)\n", 0, False),
            ("malformed summary trailing text",
             "✓ OK   runtime:reachable\nsummary: 1 ok, 0 fail, 0 warn, 0 skip (1 total) extra\n", 0, False),
        ]
        for name, report, status, expected in cases:
            with self.subTest(name=name):
                result = self.report_ok(report, status)
                self.assertEqual(result.returncode == 0, expected, result.stderr)
        self.assertNotEqual(self.report_ok(MISSING_CLI, 1, optional=False).returncode, 0)
        self.assertNotEqual(self.report_ok(MISSING_CLI_NEW, 1, optional=False).returncode, 0)

    def test_installer_gate_warns_on_nonblocking_doctor_warnings_and_continues(self):
        bundle = self.home / "bundle"
        bundle.mkdir()
        doctor = bundle / "doctor.sh"
        doctor.write_text(
            "#!/bin/sh\n"
            "cat << 'EOF'\n"
            "✓ OK   runtime:reachable\n"
            "! WARN bridge:bind\n"
            "! WARN executor_config:path_set\n"
            "· SKIP bridge_dispatch:launcher:muse\n"
            "summary: 1 ok, 0 fail, 2 warn, 1 skip (4 total)\n"
            "EOF\n"
            "exit 0\n"
        )
        doctor.chmod(0o755)
        result = shell(
            "ok() { printf 'SUCCESS %s\\n' \"$*\"; }\n"
            "warn() { printf 'WARN %s\\n' \"$*\"; }\n"
            "die() { printf '%s\\n' \"$*\" >&2; exit 1; }\n" +
            function("doctor_report_ok") + "\n" + function("gate_on_doctor") + "\n" +
            f"BUNDLE_DIR={shlex.quote(str(bundle))}\nBIN_DIR=$HOME/bin\ngate_on_doctor", self.home,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WARN doctor: bridge:bind, executor_config:path_set — run: datacore doctor", result.stdout)
        self.assertIn("SUCCESS doctor: no blocking failures", result.stdout)

    def test_installer_gate_rejects_crash_and_keeps_diagnostic_log(self):
        bundle = self.home / "bundle"
        bundle.mkdir()
        doctor = bundle / "doctor.sh"
        doctor.write_text("#!/bin/sh\necho 'Runtime exception before checks'\nexit 37\n")
        doctor.chmod(0o755)
        result = shell(
            "ok() { printf 'SUCCESS %s\\n' \"$*\"; }\n"
            "die() { printf '%s\\n' \"$*\" >&2; exit 1; }\n" +
            function("doctor_report_ok") + "\n" + function("gate_on_doctor") + "\n" +
            f"BUNDLE_DIR={shlex.quote(str(bundle))}\nBIN_DIR=$HOME/bin\ngate_on_doctor", self.home,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("SUCCESS", result.stdout)
        self.assertIn("doctor exit 37", result.stderr)
        logs = list(self.home.glob("datacore-doctor.*.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("Runtime exception before checks", logs[0].read_text())

    def prepare_upgrade(self):
        root = self.home / "install"
        previous = root / "versions" / "datacore-local-edition-0.1.96"
        target = self.home / "datacore-local-edition-0.1.97"
        data = self.home / "custom data"
        for directory in (previous / "images", target, data / "postgres", data / "coordinator"):
            directory.mkdir(parents=True)
        (root / "current").symlink_to(previous, target_is_directory=True)
        # The shipped bundle records the resolved version directory.
        (data / ".last-good-bundle").write_text(f"{previous.resolve()}\n")
        (data / "postgres/ledger").write_text("006\n")
        (data / "coordinator/executors.json").write_text("previous executors\n")
        (previous / "images/runtime.tar").touch()
        for bundle, port in ((previous, 43123), (target, 43124)):
            (bundle / ".env").write_text(f'DATACORE_HOME="{data}"\nDATACORE_HTTP_PORT={port}\n')

        def executable(path, body):
            path.write_text("#!/bin/sh\nset -eu\n" + dedent(body).lstrip())
            path.chmod(0o755)

        executable(self.home / "curl", 'case "$*" in */health) exit 0;; *) exit 97;; esac\n')
        executable(self.home / "docker", """
            case "$1" in
              load)
                test "$(cat "$TEST_DATA/postgres/ledger")" = 006
                echo 'load previous image' >> "$HOME/calls"
                exit 0 ;;
            esac
            if [ "${1:-}" = compose ]; then shift; fi
            if [ "${1:-}" = run ]; then
              bundle=$(cat "$HOME/compose-source")
            else
              bundle=$(basename "$PWD")
            fi
            case "$bundle" in
              *0.1.96) echo 'unsafe previous stack start' >> "$HOME/calls"; exit 96 ;;
              *0.1.97)
                echo 'candidate start and migrate' >> "$HOME/calls"
                echo 008 > "$TEST_DATA/postgres/ledger"
                echo 'candidate executors' > "$TEST_DATA/coordinator/executors.json" ;;
              *) exit 97 ;;
            esac
        """)
        (self.home / "docker-compose").symlink_to("docker")
        executable(previous / "backup-datacore-local.sh", """
            test "$(cd -P "$HOME/install/current" && pwd)" = "$PWD"
            echo backup >> "$HOME/calls"
            tar -czf "$1" -C "$TEST_DATA" postgres coordinator
        """)
        executable(previous / "restore-datacore-local.sh", """
            test "$(cat "$TEST_DATA/postgres/ledger")" = 008
            test "$(cat "$HOME/stack-state")" = stopped
            echo restore >> "$HOME/calls"
            if [ "${FAIL_RESTORE:-0}" = 1 ]; then exit 1; fi
            tar -xzf "$1" -C "$TEST_DATA"
        """)
        executable(previous / "start-datacore-local.sh", """
            test "$(cd -P "$HOME/install/current" && pwd)" = "$PWD"
            test "$(cat "$TEST_DATA/postgres/ledger")" = 006
            test "$(cat "$TEST_DATA/coordinator/executors.json")" = 'previous executors'
            echo 'start previous' >> "$HOME/calls"
        """)
        executable(previous / "doctor.sh",
                   'echo "previous doctor" >> "$HOME/calls"\n'
                   f'printf "%s" {shlex.quote(HEALTHY)}\n')
        executable(target / "stop-datacore-local.sh", """
            echo stop >> "$HOME/calls"
            echo stopped > "$HOME/stack-state"
        """)
        executable(target / "update-datacore-local.sh", """
            if [ "$#" -eq 1 ] && [ "$1" = "--supports-startup-gate" ]; then exit 0; fi
            root="$HOME/install"
            snapshot="$TEST_DATA/.last-good-bundle"
            test "$(cat "$snapshot")" = "$1"
            archive=$(sed -n '1p' "$root/.pre-update-backup")
            test -s "$archive"
            if [ "${FAIL_BEFORE_START:-0}" = 1 ]; then exit 1; fi
            compose() (
              bundle=$1
              shift
              case "$COMPOSE_MODE" in
                plugin) cd "$bundle"; docker compose -p test -f docker-compose.yml "$@" ;;
                standalone) cd "$bundle"; docker-compose -p test -f docker-compose.yml "$@" ;;
                fallback)
                  mkdir -p "$HOME/compose workspace"
                  cp "$bundle/.env" "$HOME/compose workspace/.env"
                  basename "$bundle" > "$HOME/compose-source"
                  docker run --rm --entrypoint /docker-compose -v socket:socket \
                    -v "$HOME/compose workspace:/workspace" -w /workspace docker/compose-bin \
                    -p test -f docker-compose.yml "$@" ;;
              esac
            )
            compose "$PWD" up -d --pull never postgres runtime
            if [ -n "${TEST_TMPDIR_LINK:-}" ]; then rm "$TEST_TMPDIR_LINK"; fi
            if [ "${FAIL_BEFORE_GATE:-0}" = 1 ] || ! sh -eu "$DATACORE_LOCAL_EDITION_STARTUP_GATE"; then
              # Mirror the bundle's own rollback before the outer installer has control again.
              ln -sfn "$1" "$root/current"
              if compose "$1" up -d --pull never --remove-orphans; then exit 95; fi
              exit 1
            fi
            printf 'commit\n' >> "$HOME/calls"
            printf '%s\n' "$PWD" > "$snapshot"
        """)
        return root, previous, target, data, executable

    def run_transactional_startup(self, fixture, report, setup="", *, tmpdir=None):
        _, _, target, _, executable = fixture
        executable(target / "doctor.sh", 'echo "candidate doctor" >> "$HOME/calls"\n'
                   f'printf "%s" {shlex.quote(report)}\nexit 1\n')
        self.pack_bundle(target)
        return shell(self.installer_with_local_bundle() + """
            PATH="$HOME:$PATH"; export PATH
            TEST_DATA="$HOME/custom data"; export TEST_DATA
            COMPOSE_MODE=plugin; export COMPOSE_MODE
            detect_platform() { :; }
            ensure_container_runtime() { :; }
            ensure_bun() { :; }
            accept_eula() { :; }
            install_command() { :; }
            lean_workers() { :; }
            register_clients() { :; }
            install_login_agent() { :; }
            summarise_projects() { :; }
            print_summary() { :; }
        """ + setup + '\nmain "$@"\n', self.home, tmpdir=tmpdir)

    def test_outer_doctor_failure_restores_before_starting_previous_version(self):
        original_home = self.home
        for mode in ("plugin", "standalone", "fallback"):
            with self.subTest(mode=mode):
                self.home = original_home / mode
                fixture = self.prepare_upgrade()
                root, previous, _, data, _ = fixture
                result = self.run_transactional_startup(fixture, BLOCKING, f"COMPOSE_MODE={mode}")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("health checks did not pass", result.stderr)
                self.assertIn("Rollback restored the database and verified", result.stderr)
                self.assertEqual((self.home / "calls").read_text().splitlines(), [
                    "backup", "candidate start and migrate", "candidate doctor", "stop", "restore",
                    "load previous image", "start previous", "previous doctor",
                ])
                self.assertEqual((root / "current").resolve(), previous.resolve())
                self.assertEqual((data / ".last-good-bundle").read_text().strip(), str(previous.resolve()))
                self.assertFalse((root / ".pre-update-backup").exists())

    def test_failure_before_the_startup_callback_also_restores_the_migrated_database(self):
        fixture = self.prepare_upgrade()
        result = self.run_transactional_startup(fixture, MISSING_CLI, "export FAIL_BEFORE_GATE=1")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Rollback restored the database and verified", result.stderr)
        self.assertEqual((self.home / "calls").read_text().splitlines(), [
            "backup", "candidate start and migrate", "stop", "restore",
            "load previous image", "start previous", "previous doctor",
        ])

    def test_update_rolls_back_with_a_symlinked_tmpdir_containing_spaces(self):
        fixture = self.prepare_upgrade()
        root, previous, _, data, _ = fixture
        physical_temp = self.home / "physical temp"
        physical_temp.mkdir()
        temp_link = self.home / "linked temp"
        temp_link.symlink_to(physical_temp.resolve(), target_is_directory=True)
        # Remove the alias after migration to check that the rollback marker and logs stay reachable.
        result = self.run_transactional_startup(
            fixture, BLOCKING, f"export TEST_TMPDIR_LINK={shlex.quote(str(temp_link))}", tmpdir=temp_link,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("health checks did not pass", result.stderr)
        self.assertIn("Rollback restored the database and verified", result.stderr)
        self.assertEqual((self.home / "calls").read_text().splitlines(), [
            "backup", "candidate start and migrate", "candidate doctor", "stop", "restore",
            "load previous image", "start previous", "previous doctor",
        ])
        self.assertEqual((root / "current").resolve(), previous.resolve())
        self.assertEqual((data / "postgres/ledger").read_text(), "006\n")
        self.assertFalse((root / ".pre-update-backup").exists())

    def test_preflight_failure_leaves_the_previous_database_and_stack_in_place(self):
        fixture = self.prepare_upgrade()
        root, previous, _, data, _ = fixture
        result = self.run_transactional_startup(fixture, MISSING_CLI, "export FAIL_BEFORE_START=1")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("failed before starting the new version", result.stderr)
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["backup"])
        self.assertEqual((root / "current").resolve(), previous.resolve())
        self.assertEqual((data / "postgres/ledger").read_text(), "006\n")
        self.assertFalse((root / ".pre-update-backup").exists())

    def test_restore_failure_stops_and_names_the_archive_and_manual_restore(self):
        fixture = self.prepare_upgrade()
        root, previous, target, data, _ = fixture
        result = self.run_transactional_startup(fixture, BLOCKING, "export FAIL_RESTORE=1")
        self.assertEqual(result.returncode, 1, result.stderr)
        archive = next((root / "backups").glob("pre-update-*/backup.tar.gz"))
        self.assertIn("[rollback_restore_failed]", result.stderr)
        self.assertIn(f"Pre-update backup: {archive.resolve()}", result.stderr)
        self.assertIn(f"{previous.resolve()}/restore-datacore-local.sh", result.stderr)
        self.assertEqual((self.home / "calls").read_text().splitlines(), [
            "backup", "candidate start and migrate", "candidate doctor", "stop", "restore",
        ])
        self.assertEqual((self.home / "stack-state").read_text(), "stopped\n")
        self.assertEqual((data / "postgres/ledger").read_text(), "008\n")
        self.assertEqual((root / "current").resolve().name, target.name)
        state = root / ".pre-update-backup"
        self.assertEqual(state.read_text().splitlines(), [str(archive.resolve()), str(previous.resolve())])
        retry = self.run_transactional_startup(fixture, MISSING_CLI)
        self.assertEqual(retry.returncode, 1, retry.stderr)
        self.assertIn("[rollback_restore_pending]", retry.stderr)

        manual_command = "\n".join(line.strip() for line in result.stderr.splitlines()
                                   if line.startswith(("  PATH=", "  ln -sfn", "  rm -f")))
        manual = shell('export TEST_DATA="$HOME/custom data"\n' + manual_command, self.home)
        self.assertEqual(manual.returncode, 0, manual.stderr)
        self.assertEqual((data / "postgres/ledger").read_text(), "006\n")
        self.assertEqual((root / "current").resolve(), previous.resolve())
        self.assertFalse(state.exists())

    def test_update_backs_up_before_start_and_allows_missing_optional_cli(self):
        fixture = self.prepare_upgrade()
        root, _, target, data, _ = fixture
        result = self.run_transactional_startup(fixture, MISSING_CLI)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("1 optional worker CLI not installed", result.stdout)
        self.assertEqual((self.home / "calls").read_text().splitlines(), [
            "backup", "candidate start and migrate", "candidate doctor", "commit",
        ])
        archive = next((root / "backups").glob("pre-update-*/backup.tar.gz"))
        with tarfile.open(archive) as backup:
            self.assertEqual(backup.extractfile("postgres/ledger").read(), b"006\n")
            self.assertEqual(backup.extractfile("coordinator/executors.json").read(), b"previous executors\n")
        installed = (root / "versions" / target.name).resolve()
        self.assertEqual((root / "current").resolve(), installed)
        self.assertEqual((data / ".last-good-bundle").read_text().strip(), str(installed))
        self.assertFalse((root / ".pre-update-backup").exists())

    def test_update_refuses_when_disk_space_is_short(self):
        fixture = self.prepare_upgrade()
        root, previous, _, _, _ = fixture
        result = self.run_transactional_startup(fixture, MISSING_CLI, """
            df() {
              printf '%s\n' 'Filesystem 1024-blocks Used Available Capacity Mounted on' \
                'disk 2048 2047 1 99% /'
            }
        """)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("[update_backup_insufficient_space]", result.stderr)
        self.assertIn("have 1 KiB", result.stderr)
        self.assertFalse((self.home / "calls").exists())
        self.assertEqual((root / "current").resolve(), previous.resolve())

    def test_retention_keeps_active_and_two_latest_pre_update_backups(self):
        fixture = self.prepare_upgrade()
        root, _, _, _, _ = fixture
        backup_root = root / "backups"
        backup_root.mkdir()
        (backup_root / "manual.tar.gz").touch()
        old_archives = []
        for index in range(4):
            archive = backup_root / f"pre-update-{index:08d}" / "backup.tar.gz"
            archive.parent.mkdir()
            archive.touch()
            os.utime(archive.parent, (index + 100, index + 100))
            old_archives.append(archive)
        result = self.run_transactional_startup(fixture, BLOCKING)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Rollback restored the database and verified", result.stderr)
        retained = set(backup_root.glob("pre-update-*/backup.tar.gz"))
        self.assertEqual(retained.intersection(old_archives), set(old_archives[-2:]))
        self.assertEqual(len(retained), 3)
        self.assertTrue((backup_root / "manual.tar.gz").exists())

    def pack_bundle(self, target):
        archive = target.parent / "datacore-local-edition-arm64.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(target, arcname=target.name)
        checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
        (target.parent / "SHA256SUMS").write_text(f"{checksum}  {archive.name}\n")

    def installer_with_local_bundle(self):
        installer = INSTALL.rsplit('\nmain "$@"', 1)[0]
        return 'DATACORE_INSTALL_ROOT="$HOME/install"\n' + installer + """
PLATFORM_ARCH=arm64
TMP="$HOME"
fetch() { cp "$HOME/${1##*/}" "$2"; }
export DATA_HOME
"""

    def test_callbackless_bundle_refuses_before_preparation_or_staging(self):
        cases = (
            ("fresh home", False, False, False),
            ("current only", True, False, False),
            ("last-good only", False, True, False),
            ("running stack without either record", False, False, True),
        )
        for name, has_current, has_last_good, has_running_stack in cases:
            for entry_point in ("main", "start_stack"):
                with self.subTest(state=name, entry_point=entry_point):
                    with tempfile.TemporaryDirectory(dir=self.home) as directory:
                        self.assert_callbackless_bundle_refused(
                            Path(directory), entry_point, has_current, has_last_good, has_running_stack,
                        )

    def assert_callbackless_bundle_refused(self, home, entry_point, has_current, has_last_good, has_running_stack):
        root = home / "install"
        previous = root / "versions" / "datacore-local-edition-0.1.91"
        current = root / "current"
        data = root / "data"
        last_good = data / ".last-good-bundle"
        running = data / "running-stack"
        has_previous = has_current or has_last_good or has_running_stack
        if has_previous:
            previous.mkdir(parents=True)
            (previous / ".env").touch()
            data.mkdir()
        if has_current:
            current.symlink_to(previous, target_is_directory=True)
        if has_last_good:
            last_good.write_text(f"{previous}\n")
        if has_running_stack:
            running.write_text(f"{previous}\n")

        target = home / "datacore-local-edition-0.1.79"
        target.mkdir()
        for name in ("install", "update", "start"):
            helper = target / f"{name}-datacore-local.sh"
            helper.write_text("""#!/bin/sh
set -eu
echo called >> "$HOME/helper-calls"
mkdir -p "$DATA_HOME"
printf '%s\n' "$PWD" > "$DATA_HOME/running-stack"
printf '%s\n' "$PWD" > "$DATA_HOME/.last-good-bundle"
""")
            helper.chmod(0o755)
        self.pack_bundle(target)

        setup = self.installer_with_local_bundle() + """
detect_platform() { :; }
ensure_container_runtime() { touch "$HOME/runtime-preparation"; }
ensure_bun() { touch "$HOME/runtime-preparation"; }
accept_eula() { :; }
install_command() { :; }
prepare_env() { :; }
check_startup() { return 1; }
lean_workers() { exit 98; }
"""
        command = 'main "$@"'
        if entry_point == "start_stack":
            prior = str(previous) if has_current else ""
            command = f"PREVIOUS_DIR={shlex.quote(prior)}\nBUNDLE_DIR={shlex.quote(str(target))}\nstart_stack\n"
        result = shell(setup + command, home)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("does not support the Startup callback", result.stderr)
        self.assertIn("matching release tag (v0.1.79)", result.stderr)
        self.assertFalse((home / "runtime-preparation").exists())
        self.assertFalse((home / "helper-calls").exists())
        self.assertEqual(root.exists(), has_previous)
        self.assertEqual(list((root / "versions").glob("*")), [previous] if has_previous else [])
        self.assertEqual(os.path.lexists(current), has_current)
        if has_current:
            self.assertEqual(current.readlink(), previous)
        for marker, present in ((last_good, has_last_good), (running, has_running_stack)):
            self.assertEqual(marker.exists(), present, marker.name)
            if present:
                self.assertEqual(marker.read_text(), f"{previous}\n")

    def test_fresh_install_runs_the_advertised_startup_callback(self):
        target = self.home / "datacore-local-edition-0.1.94"
        target.mkdir()
        update = target / "update-datacore-local.sh"
        update.write_text("""#!/bin/sh
if [ "$#" -eq 1 ] && [ "$1" = "--supports-startup-gate" ]; then exit 0; fi
echo unexpected-update >> "$HOME/calls"
exit 98
""")
        update.chmod(0o755)
        install = target / "install-datacore-local.sh"
        install.write_text("""#!/bin/sh
set -eu
sh -eu "$DATACORE_LOCAL_EDITION_STARTUP_GATE"
""")
        install.chmod(0o755)
        self.pack_bundle(target)

        result = shell(self.installer_with_local_bundle() + """
startup_gate_functions() { printf '%s\n' 'check_startup() { echo callback >> "$HOME/calls"; }'; }
set_runtime_url() { :; }
download_and_verify
lock_install
stage_bundle
backup_before_update
start_stack
""", self.home)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Skipping the pre-update backup because no PostgreSQL data directory exists", result.stdout)
        self.assertFalse((self.home / "install/backups").exists())
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["callback"])

    def prepare_desktop_merge(self, *, version="0.1.96", symlink_versions=False):
        root = self.home / "install"
        if symlink_versions:
            versions = self.home / "relocated bundles" / "versions"
            versions.mkdir(parents=True)
            root.mkdir()
            (root / "versions").symlink_to(versions, target_is_directory=True)
        bundle = root / "versions" / f"datacore-local-edition-{version}"
        previous = bundle.with_name("datacore-local-edition-previous")
        previous.mkdir(parents=True)
        generated = bundle / "generated"
        generated.mkdir(parents=True)
        current = root / "current"
        current.symlink_to(previous, target_is_directory=True)

        (generated / "client-tokens.env").write_text("CLAUDE_CODE_TOKEN=fixture-registration-token\n")
        entry = {"command": "datacore", "env": {"TOKEN": "fixture-snippet-token"}}
        (generated / "claude-desktop.mcp.json").write_text(json.dumps({"mcpServers": {"datacore": entry}}))
        writer = bundle / "write-claude-desktop-config.sh"
        writer.write_text("#!/bin/sh\nexit 0\n")
        writer.chmod(0o755)

        config = self.home / "Library/Application Support/Claude/claude_desktop_config.json"
        config.parent.mkdir(parents=True)
        helper = root / "bin" / "lib" / "install-desktop-entry.py"
        helper.parent.mkdir(parents=True)
        helper.write_bytes((REPO / "lib" / helper.name).read_bytes())
        return bundle, config, entry, helper

    def run_desktop_registration(self, setup="write_desktop_registration_command"):
        return shell(self.installer_with_local_bundle() + "\n" + setup + """
export DATACORE_INSTALL_ROOT
BUNDLE_DIR="$INSTALL_ROOT/versions/datacore-local-edition-${VERSION#v}"
RUNTIME_URL=http://runtime.invalid
ensure_front_door_identity() { :; }
mcp_bundle_works() { :; }
claude() { return 1; }
point_current_at "$BUNDLE_DIR"
register_clients
""", self.home)

    def test_desktop_merge_failure_reports_promotion_and_recognized_diagnostics(self):
        bundle, config, _, _ = self.prepare_desktop_merge()
        for content, diagnostic in (
            (b'["fixture-config-value"]', "claude_desktop_config.json is not a JSON object"),
            (b'{"mcpServers": "fixture-config-value"}',
             'claude_desktop_config.json has a non-object "mcpServers"'),
            (b'{"mcpServers": {"test": {"env": {"TOKEN": "fixture-config-value\xff"}}}}',
             "The Claude Desktop merge helper could not read or write a required file."),
            (b'{"mcpServers":\n}', "The Claude Desktop merge helper could not read or write a required file."),
        ):
            with self.subTest(diagnostic=diagnostic):
                config.write_bytes(content)
                result = self.run_desktop_registration()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"\n{diagnostic}\n", result.stderr)
                self.assertIn("Datacore 0.1.96 was promoted.", result.stderr)
                self.assertNotIn(diagnostic, result.stdout)
                self.assertNotIn("fixture-", result.stdout + result.stderr)
                self.assertEqual((self.home / "install" / "current").resolve(), bundle.resolve())
                self.assertEqual(config.read_bytes(), content)

    def test_v0195_desktop_helper_exit_one_skips_registration(self):
        bundle, config, _, helper = self.prepare_desktop_merge(version="0.1.95")
        (bundle / "generated" / "claude-desktop.mcp.json").write_text('{"mcpServers":{}}')
        config.write_text('{"theme":"dark"}')
        release = self.home / "release"
        release.mkdir()
        # This fixture preserves the v0.1.95 helper's status for an empty snippet.
        (release / helper.name).write_text(
            "import json, sys\n"
            "with open(sys.argv[2]) as snippet:\n"
            "    assert not json.load(snippet)['mcpServers']\n"
            "raise SystemExit(1)\n"
        )
        for name in ("datacore", "worker.sh"):
            (release / name).write_text("#!/bin/sh\nexit 0\n")
        (release / "SHA256SUMS").write_text("".join(
            f"{hashlib.sha256(asset.read_bytes()).hexdigest()}  {asset.name}\n"
            for asset in release.iterdir()
        ))
        result = self.run_desktop_registration("""
VERSION=v0.1.95
SELF_DIR=
SUMS_FILE="$HOME/release/SHA256SUMS"
fetch() {
  case "$1" in
    */download/v0.1.95/*) cp "$HOME/release/${1##*/}" "$2" ;;
    *) return 1 ;;
  esac
}
install_command
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("the generated Claude Desktop entry named no server; skipped", result.stdout)
        self.assertEqual(result.stderr, "")
        self.assertEqual(config.read_text(), '{"theme":"dark"}')
        self.assertEqual((self.home / "install" / "current").resolve(), bundle.resolve())

    def desktop_retry_command(self, output):
        command = '  "$install_root/bin/retry-claude-desktop-registration"'
        self.assertIn(command, output.splitlines())
        return 'install_root="$HOME/install"\n' + command.strip()

    def test_desktop_merge_exit_codes_select_fixed_messages(self):
        _, _, _, helper = self.prepare_desktop_merge()
        helper.write_text("raise SystemExit(37)\n")
        retry = self.desktop_retry_command(self.run_desktop_registration().stderr)
        messages = {
            0: "registered with Claude Desktop",
            1: "the generated Claude Desktop entry named no server; skipped",
            2: "The Claude Desktop merge helper received incorrect arguments.",
            3: "The Claude Desktop merge helper could not read or write a required file.",
            14: "claude_desktop_config.json is not a JSON object",
            15: 'claude_desktop_config.json has a non-object "mcpServers"',
            18: 'claude_desktop_config.json has no "mcpServers" object after writing',
            19: "the generated entry does not match the saved Claude Desktop config",
            20: "an existing MCP server is missing from the saved Claude Desktop config",
            37: "The Claude Desktop merge helper failed unexpectedly.",
        }
        for code, message in messages.items():
            with self.subTest(code=code):
                helper.write_text("import sys\n"
                                  "sys.stdout.buffer.write(b'unexpected helper stdout\\0')\n"
                                  "sys.stderr.buffer.write(b'unexpected helper stderr\\0')\n"
                                  f"raise SystemExit({code})\n")
                result = self.run_desktop_registration()
                retried = shell(retry, self.home)
                if code in (0, 1):
                    self.assertEqual(result.returncode, 0)
                    self.assertIn(message, result.stdout)
                    self.assertEqual(result.stderr, "")
                    self.assertEqual((retried.returncode, retried.stdout, retried.stderr), (0, message + "\n", ""))
                else:
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(f"\n{message}\n", result.stderr)
                    self.assertEqual((retried.returncode, retried.stdout, retried.stderr), (code, "", message + "\n"))
                for forbidden in ("unexpected helper stdout", "unexpected helper stderr", "\0", "null byte"):
                    self.assertNotIn(forbidden, result.stdout + result.stderr)

    def test_unexpected_desktop_merge_exit_codes_hide_paths_and_env_values(self):
        _, config, _, helper = self.prepare_desktop_merge()
        config.write_text("{}")
        helper.unlink()
        failures = {
            "missing helper": None,
            "python exception": """import os, sys, traceback
try:
    raise RuntimeError(f"{sys.argv[1]} {os.environ['CLAUDE_CODE_TOKEN']}")
except RuntimeError:
    traceback.print_exc()
    raise SystemExit(37)
""",
            "unknown code without output": "raise SystemExit(37)\n",
            "NUL in a former diagnostic": """import sys
sys.stderr.buffer.write(b'claude_desktop_config.json is not a JSON\\0 object\\n')
raise SystemExit(37)
""",
            "arbitrary stderr and stdout": """import os, sys
details = f"arbitrary helper output: {sys.argv[0]} {os.environ['CLAUDE_CODE_TOKEN']}"
print(details, file=sys.stderr)
print(details)
raise SystemExit(37)
""",
        }
        generic = "The Claude Desktop merge helper failed unexpectedly."
        for label, helper_source in failures.items():
            with self.subTest(label=label):
                if helper_source is not None:
                    helper.write_text(helper_source)
                result = self.run_desktop_registration()
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"\n\n{generic}\nSet install_root", result.stderr)
                for forbidden in (str(self.home), str(REPO), "fixture-registration-token", "Traceback",
                                  "arbitrary helper output", "null byte", "\0", "is not a JSON"):
                    self.assertFalse(forbidden in result.stdout or forbidden in result.stderr,
                                     "unexpected Python output reached the terminal")

    def test_desktop_merge_retry_uses_install_root_with_symlinked_versions(self):
        bundle, config, entry, helper = self.prepare_desktop_merge(symlink_versions=True)
        self.assertNotEqual(bundle.resolve().parents[1] / "bin" / "lib" / helper.name, helper)
        config.write_text('{"mcpServers": null}')
        result = self.run_desktop_registration()
        self.assertNotEqual(result.returncode, 0)
        retry = self.desktop_retry_command(result.stderr)
        self.assertIn(f"\n{retry.splitlines()[-1]}\n", (REPO / "README.md").read_text())

        existing = {"other": {"command": "other", "env": {"TOKEN": "fixture-config-value"}}}
        config.write_text(json.dumps({"mcpServers": existing}))
        result = shell(retry, self.home)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(config.read_text()), {"mcpServers": {**existing, "datacore": entry}})

    def test_workflow_checks_desktop_merger_exit_codes(self):
        step = re.search(
            r"^      - name: The Claude Desktop merger keeps its contract\n"
            r"        run: \|\n((?: {10}.*\n|\n)+)",
            WORKFLOW, re.M,
        )
        self.assertIsNotNone(step)
        result = shell(dedent(step.group(1)), self.home)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Merger exit codes verified", result.stdout)

    def test_mac_detection_reaches_login_helper_without_real_launchctl(self):
        bundle = self.home / "bundle"
        bundle.mkdir()
        helper = bundle / "install-macos-login-agent.sh"
        helper.write_text("#!/bin/sh\nprintf called > \"$HOME/login-called\"\n")
        helper.chmod(0o755)
        result = shell(
            "ok() { :; }; info() { :; }; warn() { :; }; die() { exit 1; }\n"
            "uname() { case \"$1\" in -s) echo Darwin ;; -m) echo arm64 ;; esac; }\n"
            "launchctl() { return 0; }\n" + function("detect_platform") + "\n" +
            function("install_login_agent") + "\n" +
            f"BUNDLE_DIR={shlex.quote(str(bundle))}\nBIN_DIR=$HOME/bin\n"
            "detect_platform\ninstall_login_agent", self.home,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.home / "login-called").exists())

    def test_piped_licence_prompt_fails_without_recording_acceptance(self):
        bundle = self.home / "bundle"
        bundle.mkdir()
        (bundle / "EULA.md").write_text("Synthetic rejection-only test terms.\n")
        result = shell(
            "ok() { :; }; say() { printf '%s\\n' \"$*\"; }\n"
            "die() { printf '%s\\n' \"$*\" >&2; exit 1; }\n" +
            function("record_eula_acceptance") + "\n" + function("accept_eula") + "\n" +
            f"BUNDLE_DIR={shlex.quote(str(bundle))}\nINSTALL_ROOT=$HOME/install\naccept_eula", self.home,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot prompt", result.stderr)
        self.assertFalse((self.home / "install/.eula-accepted").exists())

    def test_downloaded_script_can_prompt_and_honours_rejection(self):
        bundle = self.home / "bundle"
        bundle.mkdir()
        (bundle / "EULA.md").write_text("Synthetic rejection-only test terms.\n")
        code = (
            "set -eu\nok() { :; }; say() { printf '%s\\n' \"$*\"; }\n"
            "die() { printf '%s\\n' \"$*\" >&2; exit 1; }\n" +
            function("record_eula_acceptance") + "\n" + function("accept_eula") + "\n" +
            f"BUNDLE_DIR={shlex.quote(str(bundle))}\nINSTALL_ROOT=$HOME/install\naccept_eula"
        )
        script = self.home / "installer-fixture.sh"
        script.write_text(code)
        env = {k: v for k, v in os.environ.items() if not k.startswith("DATACORE_")}
        env.update(HOME=str(self.home), TMPDIR=str(self.home))
        master, slave = pty.openpty()
        try:
            process = subprocess.Popen(
                ["sh", str(script)], stdin=slave, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, env=env,
            )
            os.write(master, b"n\n")
            stdout, stderr = process.communicate(timeout=5)
        finally:
            os.close(master)
            os.close(slave)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("Accept these terms?", stdout)
        self.assertIn("Licence not accepted", stderr)
        self.assertNotIn("Cannot prompt", stderr)
        self.assertFalse((self.home / "install/.eula-accepted").exists())

    def test_ci_checks_every_captured_doctor_report_with_production_rule(self):
        capture = re.compile(
            r"          doctor_status=0\n"
            r"          ~/.datacore/bin/datacore doctor > (\S+) 2>&1 \|\| doctor_status=\$\?\n"
            r"          eval .*\n"
            r"          doctor_report_ok .*\n"
        )
        blocks = list(capture.finditer(WORKFLOW))
        self.assertEqual(len(blocks), 8, "every captured doctor call must validate its output")
        fake = self.home / ".datacore/bin/datacore"
        fake.parent.mkdir(parents=True)
        fake.write_text("#!/bin/sh\necho 'Runtime exception before checks'\nexit 37\n")
        fake.chmod(0o755)
        for block in blocks:
            with self.subTest(log=block.group(1)):
                code = "\n".join(line[10:] for line in block.group(0).splitlines())
                code = code.replace(block.group(1), shlex.quote(str(self.home / block.group(1))))
                result = shell(code, self.home)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("complete, healthy report", result.stdout)

    def test_documented_worker_failure_is_not_repaired_before_assertion(self):
        start = WORKFLOW.index("      - name: Install a CLI, then `worker add`")
        end = WORKFLOW.index("      - name:", start + 10)
        step = WORKFLOW[start:end]
        command = "          ~/.datacore/bin/datacore worker add claude"
        command_start = step.index(command)
        assertion_end = step.index("          ~/.datacore/bin/datacore worker list", command_start)
        code = "\n".join(line[10:] for line in step[command_start:assertion_end].splitlines())
        fake = self.home / ".datacore/bin/datacore"
        fake.parent.mkdir(parents=True)
        fake.write_text(
            "#!/bin/sh\ncase \"$*\" in\n"
            "'worker add claude') echo 'runtime connection failure' >&2; exit 55 ;;\n"
            "'worker add claude-worker') touch \"$HOME/repaired\"; exit 0 ;;\nesac\nexit 99\n"
        )
        fake.chmod(0o755)
        result = shell(code, self.home)
        self.assertEqual(result.returncode, 55)
        self.assertFalse((self.home / "repaired").exists())

    def run_worker_install_step(self, helper_code):
        helper = self.home / "bin/lib/worker.sh"
        helper.parent.mkdir(parents=True)
        if helper_code is not None:
            helper.write_text("#!/bin/sh\n" + helper_code)
        return shell(
            "info() { printf '%s\\n' \"$*\"; }\n"
            "die() { printf '%s\\n' \"$*\" >&2; exit 1; }\n" +
            function("lean_workers") + "\n" +
            "BIN_DIR=$HOME/bin\nINSTALL_ROOT=$HOME/install\nDATA_HOME=$HOME/data\n"
            "PATH=$HOME/bin:$PATH\nexport PATH\n"
            "lean_workers\nprintf 'SUMMARY %s\\n' \"$WORKERS_SUMMARY\"", self.home,
        )

    def test_worker_choice_failure_stops_install_and_preserves_diagnostic(self):
        result = self.run_worker_install_step(
            "case \"$1\" in\n"
            "prune) echo 'Worker state is invalid; preserve and repair worker-state.json' >&2; exit 7 ;;\n"
            "sync) touch \"$HOME/sync-called\"; exit 0 ;;\nesac\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not apply your worker choices", result.stderr)
        self.assertIn("Worker state is invalid", result.stderr)
        self.assertNotIn("SUMMARY", result.stdout)
        self.assertFalse((self.home / "sync-called").exists())

    def test_worker_sync_failure_stops_install_and_preserves_diagnostic(self):
        result = self.run_worker_install_step(
            "case \"$1\" in\n"
            "prune) echo '  2 worker(s) enabled of 4 the bundle minted'; exit 0 ;;\n"
            "sync) echo 'cannot write executor profiles' >&2; exit 1 ;;\nesac\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not sync the worker configuration", result.stderr)
        self.assertIn("cannot write executor profiles", result.stderr)
        self.assertNotIn("SUMMARY", result.stdout)

    def test_successful_worker_configuration_reports_enabled_count(self):
        result = self.run_worker_install_step(
            "case \"$1\" in\n"
            "prune) echo '  2 worker(s) enabled of 4 the bundle minted'; exit 0 ;;\n"
            "sync) echo 'worker configuration synced'; exit 0 ;;\nesac\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("worker configuration synced", result.stdout)
        self.assertIn("SUMMARY 2 enabled", result.stdout)

    def test_lean_workers_passes_through_worker_change_warning(self):
        result = self.run_worker_install_step(
            "case \"$1\" in\n"
            "prune)\n"
            "  echo '  1 worker(s) enabled of 4 the bundle minted'\n"
            "  echo '  ! this update changed which workers are enabled:'\n"
            "  echo '      - codex-worker@default   (was enabled; now off: the CLI is not on PATH)'\n"
            "  echo '    keep a worker off for good: datacore worker remove <family>; turn one back on: datacore worker add <id>'\n"
            "  exit 0 ;;\n"
            "sync) echo 'worker configuration synced'; exit 0 ;;\nesac\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("this update changed which workers are enabled:", result.stdout)
        self.assertIn("- codex-worker@default", result.stdout)
        self.assertIn("SUMMARY 1 enabled", result.stdout)

    def test_missing_worker_helper_stops_install(self):
        result = self.run_worker_install_step(None)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("worker helper is missing", result.stderr)
        self.assertNotIn("SUMMARY", result.stdout)

    def test_disabled_workers_do_not_claim_the_installed_cli_is_missing(self):
        binary = self.home / "bin/codex"
        binary.parent.mkdir()
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
        result = self.run_worker_install_step(
            "case \"$1\" in\n"
            "prune) echo '  0 worker(s) enabled of 4 the bundle minted'; exit 0 ;;\n"
            "sync) exit 0 ;;\nesac\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SUMMARY none enabled", result.stdout)
        self.assertIn("datacore worker add", result.stdout)
        self.assertNotIn("no worker CLI installed", result.stdout)

    def run_upgrade_flow(self, env_content):
        bundle = self.home / "bundle"
        bundle.mkdir(parents=True, exist_ok=True)
        prev = self.home / "prev"
        prev.mkdir(parents=True, exist_ok=True)
        if env_content is not None:
            (bundle / ".env").write_text(env_content)
        return shell(
            "ok() { :; }; info() { :; }; warn() { :; }; die() { exit 1; }\n"
            "PROJECTS_MAPPED=0\nPROJECTS_SUMMARY='not configured'\n"
            "WORKERS_SUMMARY='left as generated'\nRUNTIME_URL='http://127.0.0.1:43123'\n"
            "REGISTERED='Claude Code'\nB=''; R=''\n" +
            function("prepare_env") + "\n" +
            function("summarise_projects") + "\n" +
            function("print_summary") + "\n" +
            f"BUNDLE_DIR={shlex.quote(str(bundle))}\nPREVIOUS_DIR={shlex.quote(str(prev))}\n"
            "prepare_env\nsummarise_projects\nprint_summary",
            self.home,
        )

    def test_upgrade_with_real_project_mapping_reports_mapped(self):
        result = self.run_upgrade_flow(
            'DATACORE_WORKER_PROJECT_WORKSPACES=\'{"my-project":"/home/user/repo"}\'\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Projects   mapped (see: datacore project list)", result.stdout)
        self.assertIn("Next:  restart Claude Code", result.stdout)

    def test_upgrade_with_unconfigured_standin_reports_none_mapped(self):
        result = self.run_upgrade_flow(
            'DATACORE_WORKER_PROJECT_WORKSPACES=\'{"_unconfigured":"/path/to/workspaces/_unconfigured"}\'\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Projects   none mapped — nothing can be dispatched yet", result.stdout)
        self.assertIn("Next:  datacore project link", result.stdout)

    def run_install_command_step(self, sums_dict, fetch_func, cli_files=None):
        sums_path = self.home / "SHA256SUMS"
        sums_lines = [f"{digest}  {name}\n" for name, digest in sums_dict.items()]
        sums_path.write_text("".join(sums_lines))
        cli_def = f'CLI_FILES="{cli_files}"\n' if cli_files is not None else ""
        return shell(
            "B=''; D=''; R=''\n"
            "say() { printf '%s\\n' \"$*\"; }\n"
            "ok() { printf 'OK %s\\n' \"$*\"; }\n"
            "info() { printf 'INFO %s\\n' \"$*\"; }\n"
            "warn() { printf 'WARN %s\\n' \"$*\"; }\n"
            "die() {\n"
            "  printf '\\nInstall stopped. %s\\n\\n' \"$1\" >&2\n"
            "  shift\n"
            "  while [ $# -gt 0 ]; do printf '%s\\n' \"$1\" >&2; shift; done\n"
            "  printf '\\n' >&2\n"
            "  exit 1\n"
            "}\n"
            + function("step") + "\n"
            + function("sha256_of") + "\n"
            + fetch_func + "\n"
            + function("write_desktop_registration_command") + "\n"
            + function("install_command") + "\n"
            + "BIN_DIR=$HOME/bin\n"
            + "RELEASE_BASE=https://github.com/david3xu/datacore-install/releases\n"
            + "VERSION=v0.1.89\n"
            + "SELF_DIR=''\n"
            + f"SUMS_FILE={shlex.quote(str(sums_path))}\n"
            + cli_def
            + "lean_workers() { touch \"$HOME/lean-workers-called\"; printf 'LEAN_WORKERS\\n'; }\n"
            + "step 'Installing the command'; install_command\n"
            + "step 'Workers'; lean_workers\n",
            self.home,
        )

    def test_listed_helper_download_failure_stops_install_and_never_reaches_lean_workers(self):
        script_content = "#!/bin/sh\nexit 0\n"
        digest = hashlib.sha256(script_content.encode("utf-8")).hexdigest()
        sums = {"datacore": digest, "worker.sh": digest}
        fetch_stub = (
            "fetch() {\n"
            "  case \"$1\" in\n"
            "    */datacore)\n"
            "      mkdir -p \"$(dirname \"$2\")\"\n"
            "      printf '#!/bin/sh\\nexit 0\\n' > \"$2\" ;;\n"
            "    */worker.sh)\n"
            "      printf 'curl: (22) The requested URL returned error: 504 Gateway Timeout\\n' >&2\n"
            "      return 22 ;;\n"
            "  esac\n"
            "}\n"
        )
        result = self.run_install_command_step(sums, fetch_stub, cli_files="datacore lib/worker.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Installing the command", result.stdout)
        self.assertNotIn("Workers", result.stdout)
        self.assertNotIn("LEAN_WORKERS", result.stdout)
        self.assertFalse((self.home / "lean-workers-called").exists())
        self.assertIn(
            "Could not download worker.sh from https://github.com/david3xu/datacore-install/releases/download/v0.1.89/worker.sh.",
            result.stderr,
        )
        self.assertIn(
            "This release carries it, so the download failed: check your network or try again in a few minutes.",
            result.stderr,
        )
        self.assertIn("curl: (22) The requested URL returned error: 504 Gateway Timeout", result.stderr)
        self.assertIn("Install stopped.", result.stderr)

    def test_listed_helper_bad_checksum_dies(self):
        script_content = "#!/bin/sh\nexit 0\n"
        digest = hashlib.sha256(script_content.encode("utf-8")).hexdigest()
        sums = {
            "datacore": digest,
            "worker.sh": "0000000000000000000000000000000000000000000000000000000000000000",
        }
        fetch_stub = (
            "fetch() {\n"
            "  mkdir -p \"$(dirname \"$2\")\"\n"
            "  printf '#!/bin/sh\\nexit 0\\n' > \"$2\"\n"
            "}\n"
        )
        result = self.run_install_command_step(sums, fetch_stub, cli_files="datacore lib/worker.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Checksum mismatch on worker.sh — refusing to install.", result.stderr)
        self.assertIn("Install stopped.", result.stderr)
        self.assertFalse((self.home / "bin/lib/worker.sh").exists())
        self.assertFalse((self.home / "lean-workers-called").exists())

    def test_helper_absent_from_sums_skipped_with_warn_and_install_continues(self):
        script_content = "#!/bin/sh\nexit 0\n"
        digest = hashlib.sha256(script_content.encode("utf-8")).hexdigest()
        sums = {"datacore": digest, "worker.sh": digest}
        fetch_stub = (
            "fetch() {\n"
            "  case \"$1\" in\n"
            "    */project.sh)\n"
            "      touch \"$HOME/project-fetched\"\n"
            "      return 1 ;;\n"
            "    *)\n"
            "      mkdir -p \"$(dirname \"$2\")\"\n"
            "      printf '#!/bin/sh\\nexit 0\\n' > \"$2\" ;;\n"
            "  esac\n"
            "}\n"
        )
        result = self.run_install_command_step(sums, fetch_stub, cli_files="datacore lib/worker.sh lib/project.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.home / "project-fetched").exists())
        self.assertFalse((self.home / "bin/lib/project.sh").exists())
        self.assertIn("WARN not installed: project.sh — the matching 'datacore' subcommand will say it is unavailable", result.stdout)
        self.assertIn("LEAN_WORKERS", result.stdout)
        self.assertTrue((self.home / "lean-workers-called").exists())

    def test_worker_helper_absent_from_sums_dies_with_installer_needs_message(self):
        script_content = "#!/bin/sh\nexit 0\n"
        digest = hashlib.sha256(script_content.encode("utf-8")).hexdigest()
        sums = {"datacore": digest}
        fetch_stub = (
            "fetch() {\n"
            "  mkdir -p \"$(dirname \"$2\")\"\n"
            "  printf '#!/bin/sh\\nexit 0\\n' > \"$2\"\n"
            "}\n"
        )
        result = self.run_install_command_step(sums, fetch_stub, cli_files="datacore lib/worker.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("this release does not include worker.sh, which the installer needs", result.stderr)
        self.assertIn("installer needs", result.stderr)
        self.assertIn("Install stopped.", result.stderr)
        self.assertFalse((self.home / "lean-workers-called").exists())

    def test_install_desktop_entry_absent_from_sums_dies_with_installer_needs_message(self):
        script_content = "#!/bin/sh\nexit 0\n"
        digest = hashlib.sha256(script_content.encode("utf-8")).hexdigest()
        sums = {"datacore": digest}
        fetch_stub = (
            "fetch() {\n"
            "  mkdir -p \"$(dirname \"$2\")\"\n"
            "  printf '#!/bin/sh\\nexit 0\\n' > \"$2\"\n"
            "}\n"
        )
        result = self.run_install_command_step(sums, fetch_stub, cli_files="datacore lib/install-desktop-entry.py")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("this release does not include install-desktop-entry.py, which the installer needs", result.stderr)
        self.assertIn("installer needs", result.stderr)
        self.assertIn("Install stopped.", result.stderr)
        self.assertFalse((self.home / "lean-workers-called").exists())

    def test_retry_flags_appear_in_fetch_guarded_by_support_check(self):
        fetch_code = function("fetch")
        self.assertIn("--retry 5", fetch_code)
        self.assertIn("--retry-delay 3", fetch_code)
        self.assertIn("--retry-all-errors", fetch_code)
        self.assertIn("curl --help all", fetch_code)

        # 1. Curl supports --retry-all-errors: check flags passed and support detected only once.
        curl_bin = self.home / "curl"
        curl_bin.write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "  *\"--help all\"*)\n"
            "    echo 'check' >> \"$HOME/curl-help.log\"\n"
            "    echo '  --retry-all-errors Retry all errors'\n"
            "    exit 0 ;;\n"
            "esac\n"
            "printf '%s\\n' \"$*\" >> \"$HOME/curl-fetch.log\"\n"
            "while [ $# -gt 0 ]; do\n"
            "  if [ \"$1\" = '-o' ]; then touch \"$2\"; shift 2; else shift; fi\n"
            "done\n"
            "exit 0\n"
        )
        curl_bin.chmod(0o755)
        res = shell(
            f"PATH={shlex.quote(str(self.home))}:$PATH\n"
            + "CURL_RETRY_CHECKED=''\nCURL_RETRY_FLAGS=''\n"
            + function("fetch") + "\n"
            + f"fetch http://example.com/one {shlex.quote(str(self.home / 'out1'))}\n"
            + f"fetch http://example.com/two {shlex.quote(str(self.home / 'out2'))}\n",
            self.home,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        help_log = (self.home / "curl-help.log").read_text().splitlines()
        self.assertEqual(len(help_log), 1, "support check must run only once across multiple fetches")
        fetch_log = (self.home / "curl-fetch.log").read_text().splitlines()
        self.assertEqual(len(fetch_log), 2)
        for line in fetch_log:
            self.assertIn("--retry 5", line)
            self.assertIn("--retry-delay 3", line)
            self.assertIn("--retry-all-errors", line)

        # 2. Curl does not support --retry-all-errors.
        curl_bin.write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "  *\"--help all\"*)\n"
            "    echo 'standard curl help without retry all errors'\n"
            "    exit 0 ;;\n"
            "esac\n"
            "printf '%s\\n' \"$*\" >> \"$HOME/curl-fetch-noall.log\"\n"
            "while [ $# -gt 0 ]; do\n"
            "  if [ \"$1\" = '-o' ]; then touch \"$2\"; shift 2; else shift; fi\n"
            "done\n"
            "exit 0\n"
        )
        curl_bin.chmod(0o755)
        res_noall = shell(
            f"PATH={shlex.quote(str(self.home))}:$PATH\n"
            + "CURL_RETRY_CHECKED=''\nCURL_RETRY_FLAGS=''\n"
            + function("fetch") + "\n"
            + f"fetch http://example.com/three {shlex.quote(str(self.home / 'out3'))}\n",
            self.home,
        )
        self.assertEqual(res_noall.returncode, 0, res_noall.stderr)
        fetch_log_noall = (self.home / "curl-fetch-noall.log").read_text().splitlines()
        self.assertEqual(len(fetch_log_noall), 1)
        self.assertIn("--retry 5", fetch_log_noall[0])
        self.assertIn("--retry-delay 3", fetch_log_noall[0])
        self.assertNotIn("--retry-all-errors", fetch_log_noall[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
