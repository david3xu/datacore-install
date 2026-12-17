#!/usr/bin/env python3
"""Exercise installer and CI failure paths without Docker, network, or launchd."""

import hashlib
import json
import os
from pathlib import Path
import pty
import re
import shlex
import stat
import subprocess
import tarfile
import tempfile
from textwrap import dedent
import unittest


REPO = Path(__file__).resolve().parents[1]
INSTALL = (REPO / "install.sh").read_text()
PINNED_VERSION = re.search(r'^PINNED_RELEASE="v([^"]+)"$', INSTALL, re.M)[1]
WORKFLOW = (REPO / ".github/workflows/install.yml").read_text()
FIXTURE_COLIMA = (REPO / "lib/colima.sh").read_text().replace(
    " /Applications/Docker.app /var/run/docker.sock",
    ' "$HOME/system/Applications/Docker.app" "$HOME/system/var/run/docker.sock"',
).replace('env -i HOME="$HOME" PATH="$PATH" LC_ALL=C /usr/bin/curl', '"$HOME/desktop-curl"')


def function(name):
    match = re.search(r"^" + re.escape(name) + r"\(\) \{.*?^\}", INSTALL, re.M | re.S)
    if not match:
        raise AssertionError(f"installer function not found: {name}")
    return match.group(0)


def shell(code, home, *, tmpdir=None):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("DATACORE_") and k not in ("DOCKER_CONFIG", "DOCKER_HOST", "DOCKER_CONTEXT", "COLIMA_HOME")}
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

    def test_doctor_report_requires_single_word_disk_check_ids(self):
        report = (
            "datacore doctor report\n"
            "✓ OK   runtime:reachable\n"
            "· SKIP bridge_dispatch:launcher:muse\n"
            "✓ OK   disk:bridge_run_scratch\n"
            "    0.1 GiB on disk, 23.4 GiB free on volume (76% used)\n"
            "! WARN disk:bridge_run_logs\n"
            "    6.0 GiB on disk, 23.4 GiB free on volume (76% used)\n"
            "✓ OK   disk:checkout:sample\n"
            "    1.0 GiB on disk, 23.4 GiB free on volume (76% used)\n"
            "summary: 3 ok, 0 fail, 1 warn, 1 skip (5 total)\n"
        )
        result = self.report_ok(report)
        self.assertEqual(result.returncode, 0, result.stderr)

        result = self.report_ok(report.replace("disk:bridge_run_logs", "Bridge run logs"))
        self.assertEqual(result.returncode, 1, result.stderr)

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

    def prepare_upgrade(self, previous_version="0.1.96", candidate_version=PINNED_VERSION):
        colima_socket = self.home / ".colima/default/docker.sock"
        colima_socket.parent.mkdir(parents=True)
        colima_socket.touch()
        root = self.home / "install"
        previous = root / "versions" / f"datacore-local-edition-{previous_version}"
        target = self.home / f"datacore-local-edition-{candidate_version}"
        data = self.home / "custom data"
        for directory in (previous / "images", target, data / "postgres", data / "coordinator"):
            directory.mkdir(parents=True)
        (root / "current").symlink_to(previous, target_is_directory=True)
        # The shipped bundle records the resolved version directory.
        (data / ".last-good-bundle").write_text(f"{previous.resolve()}\n")
        (data / "postgres/ledger").write_text("006\n")
        (data / "coordinator/executors.json").write_text("previous executors\n")
        (data / "coordinator/dispatch-state.json").write_text("open at backup\n")
        (data / "local-user-file").write_text("unlisted durable data\n")
        (self.home / "stack-state").write_text("old running\n")
        (self.home / "colima-fixture.sh").write_text(FIXTURE_COLIMA)
        (previous / "images/runtime.tar").touch()
        for bundle, port in ((previous, 43123), (target, 43124)):
            (bundle / ".env").write_text(f'DATACORE_HOME="{data}"\nDATACORE_HTTP_PORT={port}\n')

        def executable(path, body):
            pin_check = ""
            if path.parent in (previous, target):
                pin_check = (
                    'if [ "${TEST_PLATFORM:-linux}" = macos ]; then\n'
                    f'  test "$DOCKER_HOST" = {shlex.quote(f"unix://{colima_socket}")}\n'
                    '  test "${DOCKER_CONTEXT+x}" != x\n'
                    'fi\n'
                )
            path.write_text("#!/bin/sh\nset -eu\n" + pin_check + dedent(body).lstrip())
            path.chmod(0o755)

        executable(self.home / "curl", 'case "$*" in */health) exit 0;; *) exit 97;; esac\n')
        executable(self.home / "bun", 'exec node "$@"\n')
        executable(self.home / "desktop-curl", r"""
            test "$1:$2:$3:$4:$5:$6:$7:$8:$9" = '-q:--fail:--silent:--verbose:--max-time:5:--noproxy:*:--write-out'
            shift 9
            test "$1:$2" = '\n%{http_code}:--unix-socket'
            test "$3" = "$HOME/.docker/run/docker.sock"
            test "$4" = 'http://localhost/containers/json?all=1'
            printf '%s\n' "$3 http://localhost/containers/json?all=1" >> "$HOME/desktop-probes"
            if [ -f "$HOME/desktop-lost" ] || [ "${TEST_DESKTOP_DOWN:-0}" = 7 ]; then
              printf '%s\n' "* Immediate connect fail for $3: Connection refused" >&2
              exit 7
            fi
            if [ "${TEST_DESKTOP_DOWN:-0}" != 0 ]; then
              printf '\n000'
              exit "$TEST_DESKTOP_DOWN"
            fi
            if [ "${TEST_DESKTOP_LIST_FAILS:-0}" = 1 ]; then
              printf '\n500'
              exit 22
            elif [ "${TEST_DESKTOP_STACK:-absent}" != absent ]; then
              printf '%s\n200' '[{"Id":"desktop-container","Image":"other","Labels":{"com.docker.compose.project":"datacore-local"}}]'
            else
              printf '%s\n200' '[]'
            fi
        """)
        executable(self.home / "tar", """
            case "$1" in
              -czf)
                test "$(cat "$HOME/stack-state")" = stopped
                echo backup >> "$HOME/calls" ;;
              -xpzf|-xzf)
                case "$2" in */backup.tar.gz) exit 99 ;; esac ;;
            esac
            exec /usr/bin/tar "$@"
        """)
        executable(self.home / "launchctl", """
            case "$1" in
              bootout) rm -f "$HOME/login-loaded" ;;
              print) test -f "$HOME/login-loaded" ;;
              list) if [ -f "$HOME/login-loaded" ]; then echo com.datacore.local-edition; fi ;;
              bootstrap)
                test ! -e "$HOME/install/.pre-update-backup"
                test "${FAIL_BOOTSTRAP:-0}" = 0
                touch "$HOME/login-loaded" ;;
              *) exit 99 ;;
            esac
        """)
        executable(self.home / "uname", """
            case "$1:${TEST_PLATFORM:-linux}" in -s:macos) echo Darwin ;; *) echo Linux ;; esac
        """)
        executable(self.home / "id", f"""
            if [ "$1" = -P ]; then
              printf 'test:*:1:1::0:0:Test:%s:/bin/sh\\n' {shlex.quote(str(self.home))}
            else
              exec /usr/bin/id "$@"
            fi
        """)
        executable(self.home / "test", f"""
            if [ "$1" = -S ]; then
              [ "$2" = {shlex.quote(str(colima_socket))} ] || [ -f "$2.fixture-socket" ]
            else
              exec /bin/test "$@"
            fi
        """)
        executable(self.home / "plutil", """
            case "$1:$2" in
              -replace:ProgramArguments.0)
                test "$4" = "$HOME/install/bin/datacore" && test -x "$4"
                echo 'login wrapper' >> "$HOME/plist-changes" ;;
              -replace:ProgramArguments.1) exit 1 ;;
              -insert:ProgramArguments.1)
                test "$4" = start
                echo 'login start verb' >> "$HOME/plist-changes" ;;
              *) exit 99 ;;
            esac
        """)
        executable(self.home / "colima", """
            test "$*" = 'start --profile default --activate=false'
            test "$HOME" = "$(id -P | cut -d: -f9)"
            test "$DOCKER_HOST" = "unix://$HOME/.colima/default/docker.sock"
            test "${DOCKER_CONTEXT+x}" != x
            echo 'start colima' >> "$HOME/calls"
            test "${FAIL_COLIMA:-0}" = 0
            touch "$HOME/runtime-started"
        """)
        executable(self.home / "docker", """
            context=${DOCKER_CONTEXT:-${TEST_DOCKER_CONTEXT:-default}}
            if [ "${TEST_PLATFORM:-linux}" = macos ]; then
              account_home=$(id -P | cut -d: -f9)
              test "$DOCKER_HOST" = "unix://$account_home/.colima/default/docker.sock"
              test "${DOCKER_CONTEXT+x}" != x
              context=colima
            fi
            endpoint_for() {
              case "$1" in
                default) printf '%s\n' "${DOCKER_HOST:-unix:///var/run/docker.sock}" ;;
                *) return 1 ;;
              esac
            }
            printf '%s %s\n' "$context" "$1" >> "$HOME/docker-routing"
            case "$1:${2:-}" in
              context:show) printf '%s\n' "$context"; exit 0 ;;
              context:inspect) test "$4:$5" = '--format:{{.Endpoints.docker.Host}}'; endpoint_for "$3"; exit $? ;;
            esac
            case "$context" in
              colima)
                test ! -f "$HOME/colima-lost" || exit 1
                test "${TEST_COLIMA_DOWN:-0}" = 0 || test -f "$HOME/runtime-started" || exit 1
                daemon=colima-daemon
                engine=Colima ;;
              default) daemon=linux-daemon; engine=Linux ;;
              *) exit 91 ;;
            esac
            if [ "$1" != info ]; then printf '%s %s\\n' "$daemon" "$1" >> "$HOME/docker-actions"; fi
            case "$1" in
              info)
                case "${3:-}" in
                  '{{.ID}}') printf '%s\\n' "$daemon" ;;
                  '{{.ID}}|{{.OperatingSystem}}') printf '%s|%s\\n' "$daemon" "$engine" ;;
                  '{{.OperatingSystem}}/{{.Architecture}}') printf '%s/arm64\\n' "$engine" ;;
                esac
                exit 0 ;;
              image)
                test "$2:$3" = 'inspect:postgres:fixture'
                test "${POSTGRES_CACHE_MISS:-0}" = 0 || test -f "$HOME/postgres-loaded"
                exit $? ;;
              run)
                if [ "$2" = --rm ] && [ "${3:-}" = --pull=never ]; then
                  test "${POSTGRES_CACHE_MISS:-0}" = 0 || test -f "$HOME/postgres-loaded"
                  test "$4:$5:$6:$7" = "--network:none:--user:0"
                  physical_data=$(cd -P "$TEST_DATA" && pwd)
                  test "$8:$9" = "-v:$physical_data:$physical_data:ro"
                  shift 9
                  test "$1:$3" = "--entrypoint:postgres:fixture"
                  tool=$2
                  shift 3
                  echo "snapshot container $tool" >> "$HOME/calls"
                  case "$tool" in
                    du|find) exec "$tool" "$@" ;;
                    tar)
                      test "$(cat "$HOME/stack-state")" = stopped
                      test "$1:$2" = "-czf:-"
                      shift 2
                      /usr/bin/tar -czf "$HOME/container-archive.gz" "$@"
                      cat "$HOME/container-archive.gz"
                      exit 0 ;;
                  esac
                  exit 93
                fi ;;
              load)
                test "$(cat "$TEST_DATA/postgres/ledger")" = 006
                if [ "$3" = "${TEST_PREVIOUS:-}/images/postgres.tar" ]; then
                  echo 'load postgres image' >> "$HOME/calls"
                  test "${FAIL_POSTGRES_LOAD:-0}" = 0
                  touch "$HOME/postgres-loaded"
                else
                  echo 'load previous image' >> "$HOME/calls"
                fi
                exit 0 ;;
              ps)
                case "$*" in *"label=com.docker.compose.project=${TEST_COMPOSE_PROJECT:-datacore-local}") ;; *) exit 92 ;; esac
                test "$2" = -q
                case "$(cat "$HOME/stack-state")" in
                  'old running') echo previous-container ;;
                  'candidate running') echo candidate-container ;;
                esac
                exit 0 ;;
              stop)
                test "$2" = candidate-container
                echo 'stop candidate container' >> "$HOME/calls"
                echo stopped > "$HOME/stack-state"
                exit 0 ;;
            esac
            if [ "${1:-}" = compose ]; then shift; fi
            if [ "${1:-}" = run ]; then
              bundle=$(cat "$HOME/compose-source")
              shift 11
            else
              bundle=$PWD
            fi
            if [ -n "${TEST_COMPOSE_PROJECT:-}" ]; then
              test "$COMPOSE_PROJECT_NAME" = "$TEST_COMPOSE_PROJECT"
              test "$1:$2" = "-p:$TEST_COMPOSE_PROJECT"
              touch "$HOME/custom-compose-project-verified"
            fi
            case "$bundle" in
              "$TEST_PREVIOUS") echo 'unsafe previous stack start' >> "$HOME/calls"; exit 96 ;;
              *)
                test "$(cat "$HOME/stack-state")" = stopped
                echo 'candidate start and migrate' >> "$HOME/calls"
                echo 'candidate running' > "$HOME/stack-state"
                if [ "$(cat "$TEST_DATA/postgres/ledger")" = 006 ]; then echo 008 > "$TEST_DATA/postgres/ledger"; fi
                echo 'candidate executors' > "$TEST_DATA/coordinator/executors.json" ;;
            esac
        """)
        (self.home / "docker-compose").symlink_to("docker")
        executable(previous / "backup-datacore-local.sh", """
            /usr/bin/tar -czf "$1" -C "$TEST_DATA" postgres
            echo 'unexpected old backup helper restart' >> "$HOME/calls"
            echo 'old running' > "$HOME/stack-state"
        """)
        executable(previous / "restore-datacore-local.sh", r"""
            case "$1" in
              --supports-installer-restore-v2)
                if [ "${RECORD_RESTORE_PROBE:-0}" = 1 ]; then touch "$HOME/restore-probed"; fi
                if [ "${LEGACY_RESTORE:-0}" = 1 ]; then exit 2; fi
                exit 0 ;;
              --installer-restore) test "$#" -eq 3 ;;
              *) exit 2 ;;
            esac
            test "$(cat "$HOME/stack-state")" = stopped
            test "$(sed -n '1p' "$HOME/install/.pre-update-backup")" = restoring
            test "$2" = "$(sed -n '6p' "$HOME/install/.pre-update-backup")"
            test "$3" = "$(sed -n '4p' "$HOME/install/.pre-update-backup")"
            configured=$(sed -n 's/^DATACORE_HOME="\(.*\)"$/\1/p' .env)
            test "$(cd -P "$configured" && pwd -P)" = "$3"
            test "$(cd -P "$3" && pwd -P)" = "$3"
            echo 'restore previous bundle' >> "$HOME/calls"
            test "${FAIL_RESTORE:-0}" != 1
            if [ "${FAIL_RESTORE_BEFORE_WRITE:-0}" = 1 ]; then exit 75; fi
            /usr/bin/tar -xOzf "$2" ./postgres/ledger > "$3/postgres/ledger"
            if [ "${CRASH_DURING_RESTORE:-0}" = 1 ]; then kill -KILL "$$"; fi
            /usr/bin/tar -xOzf "$2" ./coordinator/executors.json > "$3/coordinator/executors.json"
        """)
        executable(previous / "stop-datacore-local.sh", """
            echo 'stop previous' >> "$HOME/calls"
            if [ "${LOSE_COLIMA_AT_SHUTDOWN:-0}" = 1 ]; then touch "$HOME/colima-lost"; exit 1; fi
            if [ "${TEST_COMPOSE_DOWN:-0}" = 1 ]; then
              test "$(cat "$HOME/stack-state")" = stopped
              exit 1
            fi
            echo stopped > "$HOME/stack-state"
        """)
        executable(previous / "start-datacore-local.sh", """
            test "$(cat "$TEST_DATA/postgres/ledger")" = 006
            test "$(cat "$TEST_DATA/coordinator/executors.json")" = 'previous executors'
            echo 'start previous' >> "$HOME/calls"
            echo 'old running' > "$HOME/stack-state"
        """)
        executable(previous / "doctor.sh",
                   'echo "previous doctor" >> "$HOME/calls"\n'
                   'test -f "$HOME/install/.pre-update-backup"\n'
                   'if [ "${FAIL_PREVIOUS_READY:-0}" = 1 ]; then exit 1; fi\n'
                   f'printf "%s" {shlex.quote(HEALTHY)}\n')
        executable(target / "stop-datacore-local.sh", """
            echo 'stop candidate' >> "$HOME/calls"
            test "${FAIL_CANDIDATE_STOP:-0}" = 0
            echo stopped > "$HOME/stack-state"
        """)
        executable(target / "update-datacore-local.sh", """
            if [ "$#" -eq 1 ] && [ "$1" = "--supports-startup-gate" ]; then exit 0; fi
            root="$HOME/install"
            if [ "${REQUIRE_DESKTOP_CLEARANCE_MARKER:-0}" = 1 ]; then
              test -f "$root/.docker-desktop-cleared" && test ! -L "$root/.docker-desktop-cleared"
            fi
            snapshot="$TEST_DATA/.last-good-bundle"
            archive=$(sed -n '6p' "$root/.pre-update-backup")
            test -s "$archive"
            if [ "${FAIL_BEFORE_START:-0}" = 1 ]; then exit 1; fi
            crash_at() {
              if [ "${CRASH_AT:-}" = "$1" ]; then
                kill -KILL "$TEST_INSTALL_PID"
                exit 99
              fi
            }
            crash_at backup-taken
            compose_child() {
              if [ "${TEST_FILTER_COMPOSE_ENV:-0}" = 1 ]; then
                env -i HOME="$HOME" PATH="$PATH" TEST_PLATFORM="$TEST_PLATFORM" \
                  TEST_DATA="$TEST_DATA" TEST_PREVIOUS="$TEST_PREVIOUS" TEST_COMPOSE_PROJECT="$TEST_COMPOSE_PROJECT" "$@"
              else
                "$@"
              fi
            }
            compose() (
              bundle=$1
              shift
              project=${DATACORE_LOCAL_COMPOSE_PROJECT:-test}
              case "$COMPOSE_MODE" in
                plugin) cd "$bundle"; compose_child docker compose -p "$project" -f docker-compose.yml "$@" ;;
                standalone) cd "$bundle"; compose_child docker-compose -p "$project" -f docker-compose.yml "$@" ;;
                fallback)
                  mkdir -p "$HOME/compose workspace"
                  cp "$bundle/.env" "$HOME/compose workspace/.env"
                  printf '%s\n' "$bundle" > "$HOME/compose-source"
                  compose_child docker run --rm --entrypoint /docker-compose -v socket:socket \
                    -v "$HOME/compose workspace:/workspace" -w /workspace docker/compose-bin \
                    -p "$project" -f docker-compose.yml "$@" ;;
              esac
            )
            compose "$PWD" up -d --pull never postgres runtime
            if [ "${LOSE_DESKTOP_AFTER_START:-0}" = 1 ]; then touch "$HOME/desktop-lost"; fi
            crash_at candidate-launching
            if [ -n "${TEST_TMPDIR_LINK:-}" ]; then rm "$TEST_TMPDIR_LINK"; fi
            if [ "${FAIL_BEFORE_GATE:-0}" = 1 ] || ! sh -eu "$DATACORE_LOCAL_EDITION_STARTUP_GATE" ||
              [ "${FAIL_PROMOTION:-0}" = 1 ]; then
              # Mirror the bundle's own rollback before the outer installer has control again.
              ln -sfn "$1" "$root/current"
              if compose "$1" up -d --pull never --remove-orphans; then exit 95; fi
              exit 1
            fi
            test "$(sed -n '1p' "$root/.pre-update-backup")" = candidate-launching
            if [ "${SKIP_PROMOTION:-0}" != 1 ]; then
              ln -sfn "$PWD" "$(dirname "$PWD")/current"
            fi
            printf 'commit\n' >> "$HOME/calls"
            if [ "${SKIP_LAST_GOOD:-0}" != 1 ]; then printf '%s\n' "$PWD" > "$snapshot"; fi
            crash_at committed
        """)
        for bundle in (previous, target):
            launcher = bundle / "support/launchd/start-datacore-local-login.sh"
            launcher.parent.mkdir(parents=True)
            executable(launcher, 'exit 0\n')
        return root, previous, target, data, executable

    def run_transactional_startup(self, fixture, report, setup="", *, tmpdir=None, via_cli=False,
                                  args=(), real_login_agent=False):
        _, previous, target, _, executable = fixture
        executable(target / "doctor.sh", 'echo "candidate doctor" >> "$HOME/calls"\n'
                   f'printf "%s" {shlex.quote(report)}\nexit 1\n')
        self.pack_bundle(target)
        installer = self.installer_with_local_bundle() + """
            PATH="$HOME:$PATH"; export PATH
            TEST_DATA="$HOME/custom data"; export TEST_DATA
            TEST_INSTALL_PID=$$; export TEST_INSTALL_PID
            COMPOSE_MODE=plugin; export COMPOSE_MODE
            detect_platform() { PLATFORM_OS=${TEST_PLATFORM:-linux}; }
            ensure_bun() { :; }
            accept_eula() { :; }
            install_command() {
              touch "$HOME/cli-staging"
              mkdir -p "$BIN_DIR/lib"
              cp datacore "$BIN_DIR/datacore"
              chmod +x "$BIN_DIR/datacore"
              cp lib/update-recovery.sh "$BIN_DIR/lib/"
              cp "$HOME/colima-fixture.sh" "$BIN_DIR/lib/colima.sh"
            }
            lean_workers() { :; }
            register_clients() { :; }
            summarise_projects() { :; }
            print_summary() { :; }
        """
        if not real_login_agent:
            installer += "install_login_agent() { :; }\n"
        installer += f"export TEST_PREVIOUS={shlex.quote(str(previous.resolve()))}\n" + setup + "\n"
        if via_cli:
            (self.home / "installer-fixture").write_text(installer + 'main "$@"\n')
            executable(self.home / "curl", """
                case "$*" in
                  */health) exit 0 ;;
                  *fixture://installer) test "$4" = -o; cp "$HOME/installer-fixture" "$5" ;;
                  *) exit 97 ;;
                esac
            """)
            return self.run_recovery_cli("update", *args, setup="export DATACORE_INSTALLER_URL=fixture://installer")
        return shell(installer + f"main {shlex.join(args)}\n", self.home, tmpdir=tmpdir)

    def run_recovery_cli(self, *args, setup=""):
        return shell('''
            PATH="$HOME:$PATH"; export PATH
            TEST_DATA="$HOME/custom data"; export TEST_DATA
        ''' + setup + '\n"$HOME/install/bin/datacore" ' + shlex.join(args), self.home)

    def assert_failure_hold(self, result, fixture, *, can_restore=True):
        root, _, _, data, _ = fixture
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[update_failed_after_start]", result.stderr)
        self.assertIn("Retry the update with: datacore update", result.stderr)
        if can_restore:
            self.assertIn("datacore recover --restore-backup", result.stderr)
        else:
            self.assertNotIn("--restore-backup", result.stderr)
            self.assertIn("Your data and the pre-update backup archive are kept.", result.stderr)
            self.assertIn("Restoring this backup requires a newer installer or bundle with a compatible restore helper.", result.stderr)
        archives = list((root / "backups").glob("pre-update-*/backup.tar.gz"))
        self.assertEqual(len(archives), 1)
        self.assertIn(f"Pre-update backup: {archives[0].resolve()}", result.stderr)
        self.assertEqual((root / ".pre-update-backup").read_text().splitlines()[0], "candidate-launching")
        self.assertEqual((data / "postgres/ledger").read_text(), "008\n")
        self.assertEqual((self.home / "stack-state").read_text(), "stopped\n")
        return archives[0]

    def test_outer_doctor_failure_stops_and_holds_without_downgrading(self):
        original_home = self.home
        for mode in ("plugin", "standalone", "fallback"):
            with self.subTest(mode=mode):
                self.home = original_home / mode
                fixture = self.prepare_upgrade()
                result = self.run_transactional_startup(fixture, BLOCKING, f"COMPOSE_MODE={mode}")
                self.assert_failure_hold(result, fixture)
                self.assertIn("health checks did not pass", result.stderr)
                self.assertEqual((self.home / "calls").read_text().splitlines(), [
                    "stop previous", "backup", "candidate start and migrate", "candidate doctor", "stop candidate",
                ])
                recovered = self.run_recovery_cli("recover")
                self.assert_failure_hold(recovered, fixture)
                self.assertNotIn("start previous", (self.home / "calls").read_text())
                self.assertIn("[rollback_recovery_pending]", self.run_recovery_cli("start").stderr)

    def test_upgrade_guard_reports_why_it_refuses_to_run(self):
        root, previous, target, data, _ = self.prepare_upgrade()
        state = root / ".pre-update-backup"
        cases = [
            ("invalid-state", "broken", data, "compose up", "[rollback_state_invalid]"),
            ("invalid-data", "backup-taken", "relative", "compose up", "DATACORE_HOME must be an absolute path"),
            ("wrong-phase", "restoring", data, "compose up", "startup is blocked during update phase 'restoring'"),
            ("wrong-image", "backup-taken", data, "load -i /previous/image.tar", "loads are limited to the candidate bundle"),
        ]
        for label, phase, candidate_data, args, diagnostic in cases:
            with self.subTest(label=label):
                state.write_text("\n".join([
                    phase, str(previous), str(target), str(data.resolve()), "fixture-project", "backup.tar.gz",
                    "digest", "update-runtime-v2", "linux", "default", "unix:///var/run/docker.sock", "linux-daemon",
                ]) + "\n")
                (target / ".env").write_text(f'DATACORE_HOME="{candidate_data}"\n')
                result = shell(
                    self.installer_with_local_bundle() +
                    f'TMP="$HOME/{label}"; mkdir "$TMP"\n'
                    f'BUNDLE_DIR={shlex.quote(str(target.resolve()))}\n'
                    'PATH="$HOME:$PATH"; export PATH\n'
                    'RECOVERY_LIB="$PWD/lib/update-recovery.sh"\n'
                    'PLATFORM_OS=linux\nCOMPOSE_PROJECT=fixture-project\n'
                    'prepare_upgrade_guard\ncd "$BUNDLE_DIR"\n'
                    f'"$TMP/update-bin/docker" {args}', self.home,
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(diagnostic, result.stderr)

    def test_failure_before_the_startup_callback_stops_the_candidate(self):
        fixture = self.prepare_upgrade()
        result = self.run_transactional_startup(fixture, MISSING_CLI, "export FAIL_BEFORE_GATE=1 FAIL_CANDIDATE_STOP=1")
        self.assert_failure_hold(result, fixture)
        self.assertEqual((self.home / "calls").read_text().splitlines(), [
            "stop previous", "backup", "candidate start and migrate", "stop candidate", "stop candidate container",
        ])

    def test_stock_previous_bundle_only_offers_fix_forward(self):
        fixture = self.prepare_upgrade("0.1.96")
        legacy = "export LEGACY_RESTORE=1"
        result = self.run_transactional_startup(fixture, BLOCKING, legacy)
        archive = self.assert_failure_hold(result, fixture, can_restore=False)
        recovered = self.run_recovery_cli("recover", setup=legacy)
        self.assert_failure_hold(recovered, fixture, can_restore=False)
        retried = self.run_transactional_startup(fixture, MISSING_CLI, legacy)
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertTrue(archive.exists())

    def test_stock_0196_explicit_restore_rejection_names_update_retry(self):
        fixture = self.prepare_upgrade("0.1.96")
        legacy = "export LEGACY_RESTORE=1"
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING, legacy), fixture,
                                           can_restore=False)
        result = self.run_recovery_cli("recover", "--restore-backup", setup=legacy)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[update_restore_unsupported]", result.stderr)
        self.assertIn(f"Keep the pre-update backup: {archive.resolve()}", result.stderr)
        self.assertIn("Retry the update with: datacore update", result.stderr)
        self.assertNotIn("restore previous bundle", (self.home / "calls").read_text())

    def test_failed_update_is_held_when_tmpdir_symlink_changes(self):
        fixture = self.prepare_upgrade()
        physical_temp = self.home / "physical temp"
        physical_temp.mkdir()
        temp_link = self.home / "linked temp"
        temp_link.symlink_to(physical_temp.resolve(), target_is_directory=True)
        result = self.run_transactional_startup(
            fixture, BLOCKING, f"export TEST_TMPDIR_LINK={shlex.quote(str(temp_link))}", tmpdir=temp_link,
        )
        self.assert_failure_hold(result, fixture)
        self.assertFalse(temp_link.exists())
        self.assertIn("health checks did not pass", result.stderr)
        self.assertTrue(list(physical_temp.glob("datacore-start.*")))

    def test_prelaunch_failure_restarts_previous_without_restore(self):
        for failure in ("export FAIL_BEFORE_START=1", "prepare_env() { return 1; }"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory(dir=self.tmp.name) as directory:
                self.home = Path(directory)
                fixture = self.prepare_upgrade()
                root, previous, _, data, _ = fixture
                result = self.run_transactional_startup(fixture, MISSING_CLI, failure)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("The candidate never launched", result.stdout)
                self.assertEqual((self.home / "calls").read_text().splitlines(), [
                    "stop previous", "backup", "load previous image", "start previous", "previous doctor",
                ])
                self.assertEqual((root / "current").resolve(), previous.resolve())
                self.assertEqual((data / "postgres/ledger").read_text(), "006\n")
                self.assertFalse((root / ".pre-update-backup").exists())

    def test_prelaunch_unhealthy_0196_can_fix_forward(self):
        fixture = self.prepare_upgrade("0.1.96")
        root, previous, target, data, _ = fixture
        unhealthy = "export FAIL_PREVIOUS_READY=1 LEGACY_RESTORE=1"
        result = self.run_transactional_startup(fixture, MISSING_CLI, unhealthy + " FAIL_BEFORE_START=1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[update_previous_unhealthy]", result.stderr)
        marker = root / ".pre-update-backup"
        self.assertEqual(marker.read_text().splitlines()[0], "previous-unhealthy")
        self.assertEqual((data / "postgres/ledger").read_text(), "006\n")
        self.assertEqual((root / "current").resolve(), previous.resolve())
        recovered = self.run_recovery_cli("recover", setup=unhealthy)
        self.assertEqual(recovered.returncode, 1, recovered.stdout + recovered.stderr)
        self.assertIn("The previous version failed readiness checks", recovered.stderr)
        self.assertIn("datacore update", recovered.stderr)
        self.assertEqual(marker.read_text().splitlines()[0], "previous-unhealthy")

        # A hard interruption during the previous startup can leave this phase behind.
        marker.write_text(marker.read_text().replace("previous-unhealthy\n", "previous-starting\n", 1))
        failed_download = self.run_transactional_startup(
            fixture, MISSING_CLI, unhealthy + "\nfetch() { return 1; }", via_cli=True,
        )
        self.assertEqual(failed_download.returncode, 1, failed_download.stdout + failed_download.stderr)
        self.assertIn("Continuing the update", failed_download.stdout)
        self.assertIn("Downloading", failed_download.stdout)
        self.assertEqual(marker.read_text().splitlines()[0], "previous-unhealthy")

        calls = self.home / "calls"
        previous_calls = calls.read_text().splitlines()
        retried = self.run_transactional_startup(fixture, MISSING_CLI, unhealthy, via_cli=True)
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertEqual(calls.read_text().splitlines()[len(previous_calls):], [
            "stop previous", "backup", "candidate start and migrate", "candidate doctor", "commit",
        ])
        self.assertTrue((root / "current").resolve().name.startswith(target.name + "-"))
        self.assertEqual((data / "postgres/ledger").read_text(), "008\n")
        self.assertFalse(marker.exists())

    def test_download_verification_and_extraction_failures_leave_previous_running(self):
        for failure in ('fetch() { return 1; }', 'sha256_of() { echo mismatch; }',
                        'tar() { if [ "$1" = "-xzf" ]; then return 1; fi; /usr/bin/tar "$@"; }'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory(dir=self.tmp.name) as directory:
                self.home = Path(directory)
                fixture = self.prepare_upgrade()
                root, previous, _, data, _ = fixture
                result = self.run_transactional_startup(fixture, MISSING_CLI, failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.home / "calls").exists())
                self.assertEqual((self.home / "stack-state").read_text(), "old running\n")
                self.assertEqual((root / "current").resolve(), previous.resolve())
                self.assertEqual((data / "postgres/ledger").read_text(), "006\n")
                self.assertFalse((root / ".pre-update-backup").exists())

    def test_explicit_restore_delegates_then_verifies_before_clearing_hold(self):
        fixture = self.prepare_upgrade()
        root, previous, _, data, _ = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING), fixture)
        dispatch = data / "coordinator/dispatch-state.json"
        dispatch.write_text("operator hold after backup\n")
        archive_before = archive.read_bytes()
        result = self.run_recovery_cli("recover", "--restore-backup")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.home / "calls").read_text().splitlines()[-5:], [
            "stop candidate", "restore previous bundle", "load previous image", "start previous", "previous doctor",
        ])
        self.assertEqual((root / "current").resolve(), previous.resolve())
        self.assertEqual((data / ".last-good-bundle").read_text().strip(), str(previous.resolve()))
        self.assertFalse((root / ".pre-update-backup").exists())
        self.assertEqual(archive.read_bytes(), archive_before)
        self.assertEqual(dispatch.read_text(), "operator hold after backup\n")
        self.assertFalse(list(data.parent.glob(f"{data.name}.recovery-*")))

    def test_restore_rejects_a_changed_env_or_retargeted_data_symlink(self):
        for changed in ("env", "symlink"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory(dir=self.tmp.name) as directory:
                self.home = Path(directory)
                fixture = self.prepare_upgrade()
                root, previous, _, data, _ = fixture
                link = self.home / "data link"
                link.symlink_to(data, target_is_directory=True)
                config = previous / ".env"
                config.write_text(f'DATACORE_HOME="{link}"\nDATACORE_HTTP_PORT=43123\n')
                self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING), fixture)
                marker = root / ".pre-update-backup"
                state = marker.read_text()
                self.assertEqual(state.splitlines()[3], str(data.resolve()))
                wrong = self.home / "other data"
                (wrong / "postgres").mkdir(parents=True)
                (wrong / "postgres/ledger").write_text("other database\n")
                if changed == "env":
                    config.write_text(f'DATACORE_HOME="{wrong}"\nDATACORE_HTTP_PORT=43123\n')
                else:
                    link.unlink()
                    link.symlink_to(wrong, target_is_directory=True)

                result = self.run_recovery_cli("recover", "--restore-backup", setup="export RECORD_RESTORE_PROBE=1")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("[update_restore_destination_mismatch]", result.stderr)
                self.assertIn(str(data.resolve()), result.stderr)
                self.assertFalse((self.home / "restore-probed").exists())
                self.assertEqual(marker.read_text(), state)
                self.assertEqual((wrong / "postgres/ledger").read_text(), "other database\n")
                self.assertEqual((data / "postgres/ledger").read_text(), "008\n")
                self.assertNotIn("start previous", (self.home / "calls").read_text())

    def test_restore_failure_before_writing_returns_to_fix_forward_hold(self):
        fixture = self.prepare_upgrade()
        root, _, _, data, _ = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING), fixture)
        result = self.run_recovery_cli("recover", "--restore-backup", setup="export FAIL_RESTORE_BEFORE_WRITE=1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[rollback_restore_failed]", result.stderr)
        self.assertIn("failed before changing data", result.stderr)
        self.assertIn("datacore update", result.stderr)
        self.assertEqual((root / ".pre-update-backup").read_text().splitlines()[0], "candidate-launching")
        result = self.run_transactional_startup(fixture, MISSING_CLI)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((root / ".pre-update-backup").exists())
        self.assertEqual((data / "postgres/ledger").read_text(), "008\n")
        self.assertTrue(archive.exists())

    def test_interrupted_restore_tells_both_commands_how_to_finish_it(self):
        fixture = self.prepare_upgrade()
        root, _, _, data, _ = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING), fixture)
        result = self.run_recovery_cli("recover", "--restore-backup", setup="export CRASH_DURING_RESTORE=1")
        self.assertIn("[rollback_restore_failed]", result.stderr)
        marker = root / ".pre-update-backup"
        self.assertEqual(marker.read_text().splitlines()[0], "restoring")
        self.assertEqual((data / "postgres/ledger").read_text(), "006\n")
        self.assertEqual((data / "coordinator/executors.json").read_text(), "candidate executors\n")
        for result in (self.run_recovery_cli("recover"), self.run_transactional_startup(fixture, MISSING_CLI)):
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("[update_restore_pending]", result.stderr)
            self.assertIn("run: datacore recover --restore-backup", result.stderr)
            self.assertIn(str(archive.resolve()), result.stderr)

        result = self.run_recovery_cli("recover", "--restore-backup", setup="export FAIL_RESTORE_BEFORE_WRITE=1")
        self.assertIn("[rollback_restore_failed]", result.stderr)
        self.assertEqual(marker.read_text().splitlines()[0], "restoring")
        result = self.run_recovery_cli("recover", "--restore-backup")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(marker.exists())

    def test_restore_failure_requires_another_explicit_restore(self):
        fixture = self.prepare_upgrade()
        root, _, _, data, _ = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING), fixture)
        result = self.run_recovery_cli("recover", "--restore-backup", setup="export FAIL_RESTORE=1")
        self.assertIn("[rollback_restore_failed]", result.stderr)
        self.assertEqual((root / ".pre-update-backup").read_text().splitlines()[0], "restoring")
        self.assertEqual((data / "postgres/ledger").read_text(), "008\n")
        self.assertTrue(archive.exists())
        self.assertIn("[update_restore_pending]", self.run_recovery_cli("recover").stderr)
        self.assertIn("[update_restore_pending]", self.run_transactional_startup(fixture, MISSING_CLI).stderr)
        self.assertNotIn("start previous", (self.home / "calls").read_text())
        result = self.run_recovery_cli("recover", "--restore-backup")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_legacy_restore_and_corrupt_archive_are_rejected_before_restore(self):
        fixture = self.prepare_upgrade("0.1.95")
        _, _, _, data, _ = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING), fixture)
        legacy = self.run_recovery_cli("recover", "--restore-backup", setup="export LEGACY_RESTORE=1")
        self.assertIn("[update_restore_unsupported]", legacy.stderr)
        archive.write_bytes(archive.read_bytes() + b"changed")
        corrupt = self.run_recovery_cli("recover", "--restore-backup")
        self.assertIn("[rollback_restore_failed]", corrupt.stderr)
        self.assertNotIn("restore previous bundle", (self.home / "calls").read_text())
        self.assertEqual((data / "postgres/ledger").read_text(), "008\n")

    def test_success_promotes_candidate_and_retains_unmigrated_backup(self):
        fixture = self.prepare_upgrade()
        root, _, target, data, _ = fixture
        result = self.run_transactional_startup(fixture, MISSING_CLI)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.home / "calls").read_text().splitlines(), [
            "stop previous", "backup", "candidate start and migrate", "candidate doctor", "commit",
        ])
        archive = next((root / "backups").glob("pre-update-*/backup.tar.gz"))
        with tarfile.open(archive) as backup:
            self.assertEqual(backup.extractfile("./postgres/ledger").read(), b"006\n")
            self.assertEqual(backup.extractfile("./coordinator/executors.json").read(), b"previous executors\n")
        installed = (root / "versions" / target.name).resolve()
        self.assertEqual((root / "current").resolve(), installed)
        self.assertEqual((data / ".last-good-bundle").read_text().strip(), str(installed))
        self.assertFalse((root / ".pre-update-backup").exists())

    def test_promotion_failure_or_missing_commit_records_remain_held(self):
        for failure in ("FAIL_PROMOTION", "SKIP_PROMOTION", "SKIP_LAST_GOOD"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory(dir=self.tmp.name) as directory:
                self.home = Path(directory)
                fixture = self.prepare_upgrade()
                result = self.run_transactional_startup(fixture, MISSING_CLI, f"export {failure}=1")
                self.assert_failure_hold(result, fixture)
                self.assertNotIn("start previous", (self.home / "calls").read_text())

    def test_retry_fixes_forward_using_existing_data_and_original_backup(self):
        fixture = self.prepare_upgrade()
        root, _, target, data, _ = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING), fixture)
        original = archive.read_bytes()
        (data / "postgres/ledger").write_text("008 plus acknowledged writes\n")
        dispatch = data / "coordinator/dispatch-state.json"
        dispatch.write_text("operator hold after failure\n")
        failed_retry = self.run_transactional_startup(fixture, MISSING_CLI, "export FAIL_BEFORE_START=1")
        self.assertIn("[update_failed_after_start]", failed_retry.stderr)
        failed_bundle = (root / "versions" / target.name).resolve()
        self.assertEqual((root / ".pre-update-backup").read_text().splitlines()[2], str(failed_bundle))
        result = self.run_transactional_startup(fixture, MISSING_CLI)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((data / "postgres/ledger").read_text(), "008 plus acknowledged writes\n")
        self.assertEqual(dispatch.read_text(), "operator hold after failure\n")
        self.assertEqual(list((root / "backups").glob("pre-update-*/backup.tar.gz")), [archive])
        self.assertEqual(archive.read_bytes(), original)
        self.assertFalse((root / ".pre-update-backup").exists())
        self.assertNotIn("start previous", (self.home / "calls").read_text())

    def test_retry_rejects_a_release_older_than_the_failed_candidate(self):
        fixture = self.prepare_upgrade()
        root, previous, target, data, executable = fixture
        self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING), fixture)
        older = target.with_name("datacore-local-edition-0.1.104")
        target.rename(older)
        result = self.run_transactional_startup((root, previous, older, data, executable), MISSING_CLI)
        self.assert_failure_hold(result, fixture)
        self.assertIn("[update_requires_fix_forward]", result.stderr)
        self.assertEqual((self.home / "calls").read_text().count("candidate start and migrate"), 1)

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

    def test_container_owned_pgdata_uses_the_previous_local_image_for_a_read_only_backup(self):
        fixture = self.prepare_upgrade()
        root, previous, _, _, _ = fixture
        with (previous / ".env").open("a") as config:
            config.write("POSTGRES_IMAGE=postgres:fixture\n")
        result = self.run_transactional_startup(fixture, MISSING_CLI, "du() { return 1; }")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = (self.home / "calls").read_text().splitlines()
        self.assertEqual(calls[:4], [
            "snapshot container du", "stop previous", "snapshot container find", "snapshot container tar",
        ])
        archive = next((root / "backups").glob("pre-update-*/backup.tar.gz"))
        with tarfile.open(archive) as backup:
            self.assertEqual(backup.extractfile("./postgres/ledger").read(), b"006\n")

    def test_offline_backup_loads_the_bundled_postgres_image_before_stopping(self):
        for load in ("succeeds", "fails", "archive missing"):
            with self.subTest(load=load), tempfile.TemporaryDirectory(dir=self.tmp.name) as directory:
                self.home = Path(directory)
                fixture = self.prepare_upgrade()
                root, previous, _, _, _ = fixture
                postgres_archive = previous / "images/postgres.tar"
                if load != "archive missing":
                    postgres_archive.touch()
                with (previous / ".env").open("a") as config:
                    config.write("POSTGRES_IMAGE=postgres:fixture\n")
                setup = "du() { return 1; }; export POSTGRES_CACHE_MISS=1"
                if load == "fails":
                    setup += " FAIL_POSTGRES_LOAD=1"
                result = self.run_transactional_startup(fixture, MISSING_CLI, setup)
                calls_file = self.home / "calls"
                calls = calls_file.read_text().splitlines() if calls_file.exists() else []
                if load == "succeeds":
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(calls[:5], [
                        "load postgres image", "snapshot container du", "stop previous",
                        "snapshot container find", "snapshot container tar",
                    ])
                else:
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("[update_backup_image_unavailable]", result.stderr)
                    self.assertIn(str(postgres_archive.resolve()), result.stderr)
                    self.assertEqual(calls, ["load postgres image"] if load == "fails" else [])
                    self.assertEqual((self.home / "stack-state").read_text(), "old running\n")
                    self.assertEqual((root / ".pre-update-backup").read_text().splitlines()[0], "preparing")

    def make_desktop_socket(self):
        path = self.home / ".docker/run/docker.sock"
        path.parent.mkdir(parents=True)
        path.touch()
        path.with_suffix(".sock.fixture-socket").touch()

    def assert_desktop_clearance(self, root):
        marker = root / ".docker-desktop-cleared"
        metadata = marker.lstat()
        self.assertTrue(stat.S_ISREG(metadata.st_mode))
        self.assertEqual(metadata.st_uid, os.geteuid())
        self.assertEqual(metadata.st_size, 0)
        self.assertEqual(list(root.glob(".docker-desktop-cleared.*")), [])

    def test_upgrade_refuses_running_and_stopped_desktop_stacks_before_starting_colima(self):
        fixture = self.prepare_upgrade()
        root, previous, _, data, _ = fixture
        self.make_desktop_socket()
        for stack in ("running", "stopped"):
            with self.subTest(stack=stack):
                desktop = f"export TEST_PLATFORM=macos TEST_COLIMA_DOWN=1 TEST_DESKTOP_STACK={stack}"
                failed = self.run_transactional_startup(
                    fixture, MISSING_CLI, desktop, args=("--confirm-no-docker-desktop-stack",),
                )
                self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)
                self.assertIn("[docker_desktop_stack_present]", failed.stderr)
                self.assertIn("Stop and remove that stack on the other daemon", failed.stderr)
                self.assertFalse((self.home / "calls").exists())
                self.assertFalse((self.home / "docker-routing").exists())
                self.assertFalse(os.path.lexists(root / ".docker-desktop-cleared"))
        probes = (self.home / "desktop-probes").read_text().splitlines()
        self.assertEqual(probes, [
            f"{self.home}/.docker/run/docker.sock http://localhost/containers/json?all=1",
        ] * 2)
        self.assertEqual((root / "current").resolve(), previous.resolve())
        self.assertEqual((data / "postgres/ledger").read_text(), "006\n")

        # Retry after removal. Desktop is only queried.
        retried = self.run_transactional_startup(
            fixture, MISSING_CLI, "export TEST_PLATFORM=macos TEST_COLIMA_DOWN=1 REQUIRE_DESKTOP_CLEARANCE_MARKER=1",
            via_cli=True,
        )
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertIn("start colima", (self.home / "calls").read_text())
        self.assertEqual((self.home / "desktop-probes").read_text().splitlines(), probes + probes[:1] * 4)
        self.assertFalse((root / ".pre-update-backup").exists())
        self.assert_desktop_clearance(root)

    def test_desktop_app_requires_a_verified_socket(self):
        fixture = self.prepare_upgrade()
        root, _, _, _, _ = fixture
        app = self.home / "Applications/Docker.app"
        app.mkdir(parents=True)
        offline = "export TEST_PLATFORM=macos TEST_DESKTOP_DOWN=7"
        outcome = self.run_transactional_startup(fixture, MISSING_CLI, offline)
        self.assertEqual(outcome.returncode, 1, outcome.stdout + outcome.stderr)
        self.assertIn("[docker_desktop_unverified]", outcome.stderr)
        self.assertIn("Open Docker Desktop", outcome.stderr)
        self.assertFalse((root / ".pre-update-backup").exists())
        self.assertFalse((self.home / "calls").exists())
        self.assertFalse(os.path.lexists(root / ".docker-desktop-cleared"))
        self.assertFalse((self.home / "desktop-probes").exists())

        self.make_desktop_socket()
        verified = self.run_transactional_startup(
            fixture, MISSING_CLI, "export TEST_PLATFORM=macos REQUIRE_DESKTOP_CLEARANCE_MARKER=1", via_cli=True,
        )
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        self.assertIn("candidate start and migrate", (self.home / "calls").read_text())
        self.assert_desktop_clearance(root)

    def test_update_confirmation_records_desktop_clearance_when_api_is_unreachable(self):
        for trace in ("app", "stale socket"):
            with self.subTest(trace=trace), tempfile.TemporaryDirectory(dir=self.tmp.name) as directory:
                self.home = Path(directory)
                fixture = self.prepare_upgrade()
                root, _, _, _, executable = fixture
                (root / "bin").mkdir()
                executable(root / "bin/datacore", (REPO / "datacore").read_text().removeprefix("#!/bin/sh\n"))
                if trace == "app":
                    (self.home / "Applications/Docker.app").mkdir(parents=True)
                else:
                    self.make_desktop_socket()
                offline = "export TEST_PLATFORM=macos TEST_DESKTOP_DOWN=7 REQUIRE_DESKTOP_CLEARANCE_MARKER=1"
                refused = self.run_transactional_startup(fixture, MISSING_CLI, offline, via_cli=True)
                self.assertIn("[docker_desktop_unverified]", refused.stderr)
                self.assertFalse((self.home / "calls").exists())
                self.assertFalse((root / ".docker-desktop-cleared").exists())

                updated = self.run_transactional_startup(
                    fixture, MISSING_CLI, offline, args=("--confirm-no-docker-desktop-stack",), via_cli=True,
                )
                self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
                self.assert_desktop_clearance(root)
                self.assertIn("candidate start and migrate", (self.home / "calls").read_text())
                self.assertEqual((self.home / "desktop-probes").exists(), trace != "app")

    def test_confirmation_cannot_bypass_a_reachable_desktop_with_a_failed_container_list(self):
        fixture = self.prepare_upgrade()
        self.make_desktop_socket()
        for reply in ("TEST_DESKTOP_DOWN=28", "TEST_DESKTOP_LIST_FAILS=1"):
            with self.subTest(reply=reply):
                failed = self.run_transactional_startup(
                    fixture, MISSING_CLI, f"export TEST_PLATFORM=macos {reply}",
                    args=("--confirm-no-docker-desktop-stack",),
                )
                self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)
                self.assertIn("[docker_desktop_unverified]", failed.stderr)
                self.assertFalse((self.home / "calls").exists())
                self.assertFalse(os.path.lexists(fixture[0] / ".docker-desktop-cleared"))

    def test_confirmation_updates_an_older_helper_before_resuming_an_update(self):
        fixture = self.prepare_upgrade()
        root, _, _, _, _ = fixture
        macos = "export TEST_PLATFORM=macos"
        interrupted = self.run_transactional_startup(fixture, MISSING_CLI, macos + " CRASH_AT=backup-taken")
        self.assertEqual(interrupted.returncode, -9, interrupted.stderr)
        (root / ".install-lock").rmdir()
        (self.home / "cli-staging").unlink()
        (root / "bin/lib/colima.sh").write_text(
            FIXTURE_COLIMA.replace("desktop_socket_identity", "older_desktop_socket_identity")
            .replace("${INSTALLER_CONFIRMED_NO_DESKTOP_STACK:-0}", "0")
        )
        (self.home / "Applications/Docker.app").mkdir(parents=True)

        retried = self.run_transactional_startup(
            fixture, MISSING_CLI, macos + " REQUIRE_DESKTOP_CLEARANCE_MARKER=1",
            args=("--confirm-no-docker-desktop-stack",), via_cli=True,
        )
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertTrue((self.home / "cli-staging").exists())
        self.assert_desktop_clearance(root)
        self.assertFalse((root / ".pre-update-backup").exists())

    def test_macos_upgrade_after_compose_down_uses_only_colima(self):
        fixture = self.prepare_upgrade()
        root, _, _, data, _ = fixture
        (self.home / "stack-state").write_text("stopped\n")
        result = self.run_transactional_startup(
            fixture, MISSING_CLI,
            "export TEST_PLATFORM=macos TEST_DOCKER_CONTEXT=default TEST_COMPOSE_DOWN=1 "
            "DOCKER_CONTEXT=default", args=("--confirm-no-docker-desktop-stack",),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Saved pre-update backup", result.stdout)
        self.assertIn("Checking for running project containers on Colima", result.stdout)
        self.assertFalse((self.home / "desktop-probes").exists())
        self.assertFalse(os.path.lexists(root / ".docker-desktop-cleared"))
        routes = (self.home / "docker-routing").read_text().splitlines()
        self.assertTrue(routes)
        self.assertTrue(all(line.startswith("colima ") for line in routes), routes)
        self.assertEqual((data / "postgres/ledger").read_text(), "008\n")

    def test_macos_update_rejects_bundle_target_overrides_before_any_bundle_child(self):
        fixture = self.prepare_upgrade()
        root, previous, target, _, _ = fixture
        macos = "export TEST_PLATFORM=macos DOCKER_CONTEXT=colima"
        for bundle in (previous, target):
            config = bundle / ".env"
            original = config.read_bytes()
            for key, assignment in (
                ("HOME", b'export HOME="fixture-private-home"\n'),
                ("DOCKER_CONTEXT", b'export DOCKER_CONTEXT="colima"\n'),
                ("DOCKER_HOST", b"DOCKER_HOST=fixture-private-host\n"),
                ("DOCKER_CONFIG", b"DOCKER_CONFIG=fixture-private-config\n"),
                ("DOCKER_CERT_PATH", b"DOCKER_CERT_PATH=fixture-private-cert\n"),
                ("DOCKER_TLS_VERIFY", b"DOCKER_TLS_VERIFY=fixture-private-tls\n"),
                ("DOCKER_API_VERSION", b"DOCKER_API_VERSION=fixture-private-version\n"),
                ("COMPOSE_FILE", b"COMPOSE_FILE=fixture-private-file\n"),
                ("COMPOSE_ENV_FILES", b"COMPOSE_ENV_FILES=fixture-private-env-files\n"),
                ("COMPOSE_PROFILES", b"COMPOSE_PROFILES=fixture-private-profile\n"),
            ):
                with self.subTest(bundle=bundle.name, key=key):
                    config.write_bytes(original + assignment)
                    failed = self.run_transactional_startup(fixture, MISSING_CLI, macos)
                    self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)
                    self.assertIn(f"[bundle_docker_target_override] {key} in ", failed.stderr)
                    # Staged paths are physical and can gain a suffix on retry.
                    self.assertIn(str(root.resolve() / "versions" / bundle.name), failed.stderr)
                    self.assertIn("/.env", failed.stderr)
                    self.assertIn(f"Remove the {key} assignment", failed.stderr)
                    self.assertNotIn("fixture-private-", failed.stdout + failed.stderr)
                    self.assertFalse((self.home / "calls").exists())
                    self.assertFalse((root / ".pre-update-backup").exists())
                    self.assertEqual(config.read_bytes(), original + assignment)
            config.write_bytes(original + b'  # DOCKER_HOST=comment\nexport TEST_SETTING="test value"\n')

        result = self.run_transactional_startup(fixture, MISSING_CLI, macos)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("stop previous", (self.home / "calls").read_text())
        self.assertIn("candidate doctor", (self.home / "calls").read_text())

    def test_macos_update_refuses_malformed_bundle_env_before_any_bundle_child(self):
        fixture = self.prepare_upgrade()
        root, previous, target, _, _ = fixture
        for bundle in (previous, target):
            config = bundle / ".env"
            original = config.read_bytes()
            for label, assignment in (
                ("NBSP before equals", b"DOCKER_HOST\xc2\xa0=fixture-private-host\n"),
                ("NBSP after export", b"export \xc2\xa0DOCKER_HOST=fixture-private-host\n"),
                ("NBSP in bare value", b"SETTING=fixture-private\xc2\xa0DOCKER_HOST=fixture-private-host\n"),
                ("quoted second assignment", b'SETTING="fixture-private" DOCKER_HOST=fixture-private-host\n'),
                ("unquoted second assignment", b'SETTING=fixture-private DOCKER_HOST=fixture-private-host\n'),
                ("CRLF", b"DOCKER_HOST=fixture-private-host\r\n"),
                ("vertical tab", b"\vDOCKER_HOST=fixture-private-host\n"),
                ("tab", b"export\tDOCKER_HOST=fixture-private-host\n"),
                ("tab before comment", b"\t# fixture-private\n"),
                ("NUL", b"SETTING=fixture-private\0 DOCKER_HOST=fixture-private-host\n"),
                ("lowercase", b"setting=fixture-private\n"),
            ):
                with self.subTest(bundle=bundle.name, syntax=label):
                    config.write_bytes(original + assignment)
                    failed = self.run_transactional_startup(fixture, MISSING_CLI, "export TEST_PLATFORM=macos")
                    self.assertEqual(failed.returncode, 1, failed.stderr)
                    self.assertEqual(failed.stderr.strip().removeprefix("Install stopped. "),
                                     "[bundle_env_unparseable] Bundle .env line 3.")
                    self.assertNotIn("fixture-private", failed.stdout)
                    self.assertFalse((self.home / "calls").exists())
                    self.assertFalse((root / ".pre-update-backup").exists())
            config.write_bytes(original)

    def test_update_refuses_duplicate_bundle_env_keys_before_cli_staging(self):
        fixture = self.prepare_upgrade()
        root, previous, target, _, _ = fixture
        cli = root / "bin/datacore"
        cli.parent.mkdir()
        cli.write_text("previous wrapper\n")
        for bundle in (previous, target):
            config = bundle / ".env"
            original = config.read_text()
            for key, second in (
                ("COMPOSE_PROJECT_NAME", "fixture-private-second"),
                ("COMPOSE_PROJECT_NAME", "fixture-private-first"),
                ("OTHER_SETTING", "fixture-private-second"),
            ):
                with self.subTest(bundle=bundle.name, key=key):
                    config.write_text(original + f"{key}=fixture-private-first\n\nexport {key}=\"{second}\"\n")
                    result = self.run_transactional_startup(fixture, MISSING_CLI, "export TEST_PLATFORM=macos")
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("[bundle_env_duplicate_key]", result.stderr)
                    self.assertIn(f"{key} on lines 3 and 5", result.stderr)
                    self.assertIn("Keep exactly one assignment", result.stderr)
                    self.assertIn("docker compose ls", result.stderr)
                    self.assertIn("com.docker.compose.project", result.stderr)
                    self.assertNotIn("fixture-private-", result.stdout + result.stderr)
                    self.assertFalse((self.home / "calls").exists())
                    self.assertFalse((self.home / "cli-staging").exists())
                    self.assertFalse((root / ".pre-update-backup").exists())
                    self.assertEqual(cli.read_text(), "previous wrapper\n")
                    self.assertEqual((root / "current").resolve(), previous.resolve())
            config.write_text(original)

    def test_stage_only_update_refuses_conflicting_project_aliases(self):
        fixture = self.prepare_upgrade()
        root, previous, target, _, _ = fixture
        cli = root / "bin/datacore"
        cli.parent.mkdir()
        cli.write_text("previous wrapper\n")
        project_keys = ("DATACORE_LOCAL_COMPOSE_PROJECT", "COMPOSE_PROJECT_NAME", "DATACORE_COMPOSE_PROJECT")
        setup = "export TEST_PLATFORM=macos DATACORE_SKIP_START=1"
        for bundle in (previous, target):
            config = bundle / ".env"
            original = config.read_text()
            for changed_key in project_keys:
                with self.subTest(bundle=bundle.name, key=changed_key):
                    config.write_text(original + "\n".join(
                        f'export {key}="fixture-private-{int(key == changed_key)}" # saved project'
                        for key in project_keys
                    ) + "\n")
                    result = self.run_transactional_startup(fixture, MISSING_CLI, setup)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("[bundle_env_project_conflict]", result.stderr)
                    for line, key in enumerate(project_keys, 3):
                        self.assertIn(f"{key} on line {line}", result.stderr)
                    self.assertNotIn("fixture-private-", result.stdout + result.stderr)
                    self.assertFalse((self.home / "calls").exists())
                    self.assertFalse((self.home / "cli-staging").exists())
                    self.assertEqual(cli.read_text(), "previous wrapper\n")
                    self.assertEqual(list((root / "versions").iterdir()), [previous])
            config.write_text(original)

    def test_macos_update_carries_saved_project_to_each_filtered_compose_child(self):
        for mode in ("plugin", "standalone", "fallback"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=self.tmp.name) as directory:
                self.home = Path(directory)
                fixture = self.prepare_upgrade()
                root, previous, target, _, _ = fixture
                assignment = ('DATACORE_LOCAL_COMPOSE_PROJECT=fixture-custom\n'
                              "DATACORE_COMPOSE_PROJECT='fixture-custom'\n"
                              'export COMPOSE_PROJECT_NAME="fixture-custom" # existing project\n')
                for bundle in (previous, target):
                    with (bundle / ".env").open("a") as config:
                        config.write(assignment)
                result = self.run_transactional_startup(
                    fixture, MISSING_CLI,
                    f"COMPOSE_MODE={mode}\n"
                    "export TEST_PLATFORM=macos TEST_FILTER_COMPOSE_ENV=1 TEST_COMPOSE_PROJECT=fixture-custom",
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue((self.home / "custom-compose-project-verified").exists())
                self.assertTrue((root / "current/.env").read_text().endswith(assignment))

    def test_macos_recovery_rechecks_the_saved_target_before_running_bundle_children(self):
        fixture = self.prepare_upgrade()
        root, previous, _, _, _ = fixture
        macos = "export TEST_PLATFORM=macos DOCKER_CONTEXT=default"
        self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING, macos), fixture)
        calls = (self.home / "calls").read_text()
        config = previous / ".env"
        original = config.read_bytes()
        config.write_bytes(original + b"DOCKER_HOST=fixture-private-target\n")
        rejected = self.run_recovery_cli("recover", "--restore-backup", setup=macos)
        self.assertEqual(rejected.returncode, 1, rejected.stdout + rejected.stderr)
        self.assertIn("[bundle_docker_target_override] DOCKER_HOST", rejected.stderr)
        self.assertNotIn("fixture-private-target", rejected.stdout + rejected.stderr)
        self.assertEqual((self.home / "calls").read_text(), calls)
        self.assertTrue((root / ".pre-update-backup").exists())
        config.write_bytes(original)
        recovered = self.run_recovery_cli("recover", "--restore-backup", setup=macos)
        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
        self.assertIn("start previous", (self.home / "calls").read_text())
        self.assertFalse((root / ".pre-update-backup").exists())

    def test_macos_update_refreshes_older_recovery_helpers_before_processing_a_hold(self):
        fixture = self.prepare_upgrade()
        root, previous, _, _, _ = fixture
        macos = "export TEST_PLATFORM=macos"
        self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING, macos), fixture)
        calls = (self.home / "calls").read_text()
        marker = root / ".pre-update-backup"
        state = marker.read_bytes()
        helper = root / "bin/lib/update-recovery.sh"
        helper.write_text('require_update_state_v2() { touch "$HOME/legacy-recovery-invoked"; }\n')
        candidate_env = Path(state.decode().splitlines()[2]) / ".env"
        original = candidate_env.read_text()
        staging = self.home / "cli-staging"
        staging.unlink()
        for key, error in (("COMPOSE_PROJECT_NAME", "bundle_env_duplicate_key"),
                           ("DATACORE_COMPOSE_PROJECT", "bundle_env_project_conflict")):
            with self.subTest(error=error):
                candidate_env.write_text(original + f"COMPOSE_PROJECT_NAME=fixture-private\n{key}=other-private\n")
                rejected = self.run_transactional_startup(fixture, MISSING_CLI, macos, via_cli=True)
                self.assertEqual(rejected.returncode, 1, rejected.stderr)
                self.assertIn(f"[{error}]", rejected.stderr)
                self.assertNotIn("fixture-private", rejected.stdout + rejected.stderr)
                self.assertFalse(staging.exists())
                self.assertEqual((self.home / "calls").read_text(), calls)
                self.assertEqual(marker.read_bytes(), state)
        candidate_env.write_text(original)

        with (previous / ".env").open("a") as config:
            config.write("DOCKER_HOST=fixture-private-target\n")
        failed = self.run_transactional_startup(fixture, MISSING_CLI, macos, via_cli=True)
        self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)
        self.assertIn("[bundle_docker_target_override] DOCKER_HOST", failed.stderr)
        self.assertFalse((self.home / "legacy-recovery-invoked").exists())
        self.assertEqual((self.home / "calls").read_text(), calls)
        self.assertEqual(marker.read_bytes(), state)

    def test_update_refuses_backup_while_postgres_still_has_a_writer(self):
        fixture = self.prepare_upgrade()
        root, previous, _, data, _ = fixture
        pid_file = data / "postgres/postmaster.pid"
        pid_file.write_text(f"{os.getpid()}\n")
        result = self.run_transactional_startup(fixture, MISSING_CLI)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[update_backup_failed]", result.stderr)
        self.assertIn("postmaster.pid", result.stderr)
        self.assertIn("then run: datacore update", result.stderr)
        marker = root / ".pre-update-backup"
        state = marker.read_text()
        self.assertEqual(state.splitlines()[0], "preparing")
        self.assertEqual(state.splitlines()[7:], [
            "update-runtime-v2", "linux", "default", "unix:///var/run/docker.sock", "linux-daemon",
        ])
        recovered = self.run_recovery_cli("recover")
        self.assertIn("[update_backup_failed]", recovered.stderr)
        self.assertIn("datacore update", recovered.stderr)
        self.assertEqual(marker.read_text(), state)
        self.assertIn("[rollback_recovery_pending]", self.run_recovery_cli("start").stderr)
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["stop previous"])
        self.assertEqual((root / "current").resolve(), previous.resolve())
        self.assertFalse(list((root / "backups").glob("pre-update-*/backup.tar.gz")))

        pid_file.unlink()
        retried = self.run_transactional_startup(fixture, MISSING_CLI, via_cli=True)
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertIn("Saved pre-update backup", retried.stdout)
        self.assertNotIn("start previous", (self.home / "calls").read_text())
        self.assertFalse(marker.exists())

    def test_update_holds_when_colima_disappears_during_shutdown(self):
        fixture = self.prepare_upgrade()
        root, previous, _, data, _ = fixture
        result = self.run_transactional_startup(
            fixture, MISSING_CLI, "export TEST_PLATFORM=macos LOSE_COLIMA_AT_SHUTDOWN=1",
        )
        marker = root / ".pre-update-backup"
        state = marker.read_text()
        self.assertEqual(state.splitlines()[0], "preparing")
        self.assertEqual(state.splitlines()[7:], ["update-runtime-v2", "macos"])
        recovered = self.run_recovery_cli("recover", setup="export TEST_PLATFORM=macos FAIL_COLIMA=1")
        for outcome in (result, recovered):
            self.assertEqual(outcome.returncode, 1, outcome.stdout + outcome.stderr)
            self.assertIn("[colima_unavailable]", outcome.stderr)
            self.assertIn("Run: env -u COLIMA_HOME colima start --profile default --activate=false", outcome.stderr)
        self.assertEqual(marker.read_text(), state)
        self.assertEqual((root / "current").resolve(), previous.resolve())
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["stop previous", "start colima"])
        self.assertEqual((data / "postgres/ledger").read_text(), "006\n")

    def test_legacy_marker_directs_users_to_keep_the_files_and_report_the_path(self):
        fixture = self.prepare_upgrade()
        root, _, _, _, _ = fixture
        macos = "export TEST_PLATFORM=macos"
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING, macos), fixture)
        marker = root / ".pre-update-backup"
        legacy = "\n".join(marker.read_text().splitlines()[:7]) + "\n"
        (root / "bin/lib/update-startup.sh").unlink()
        routes = self.home / "docker-routing"
        before = routes.read_text()
        for contents in (legacy, legacy + "docker-endpoint-v1\ndesktop-linux\n"
                         "unix:///fixture/.docker/run/docker.sock\ndesktop-daemon\nDocker Desktop\n"):
            marker.write_text(contents)
            for result in (self.run_recovery_cli("recover", setup=macos),
                           self.run_transactional_startup(fixture, MISSING_CLI, macos, via_cli=True)):
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("[rollback_state_invalid]", result.stderr)
                self.assertIn("Keep the recovery marker and the pre-update archive", result.stderr)
                self.assertIn("Leave the Datacore stack stopped", result.stderr)
                self.assertIn(f"Open an issue in this repository and include the recovery marker path: {marker}", result.stderr)
            self.assertEqual(routes.read_text(), before)
            self.assertEqual(marker.read_text(), contents)
        self.assertTrue(archive.exists())

    def test_update_refuses_to_snapshot_another_compose_project(self):
        fixture = self.prepare_upgrade()
        root, previous, _, _, _ = fixture
        with (previous / ".env").open("a") as config:
            config.write("COMPOSE_PROJECT_NAME=existing-project\n")
        result = self.run_transactional_startup(fixture, MISSING_CLI, "DATACORE_COMPOSE_PROJECT=wrong-project; COMPOSE_PROJECT=wrong-project")
        self.assertIn("The previous stack uses Compose project existing-project", result.stderr)
        self.assertFalse((self.home / "calls").exists())
        self.assertFalse((root / ".pre-update-backup").exists())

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
        self.assertIn("[update_failed_after_start]", result.stderr)
        retained = set(backup_root.glob("pre-update-*/backup.tar.gz"))
        self.assertEqual(retained.intersection(old_archives), set(old_archives[-2:]))
        self.assertEqual(len(retained), 3)
        self.assertTrue((backup_root / "manual.tar.gz").exists())

    def test_interrupted_update_recovers_by_phase(self):
        original_home = self.home
        for phase in ("backup-taken", "candidate-launching", "committed", "candidate-ready"):
            with self.subTest(phase=phase):
                self.home = original_home / phase
                fixture = self.prepare_upgrade()
                root, previous, target, data, executable = fixture
                if phase == "candidate-ready":
                    executable(self.home / "bun", """
                        node "$@"
                        marker="$HOME/install/.pre-update-backup"
                        if [ -n "${TEST_INSTALL_PID:-}" ] && [ "${DATACORE_SYNC_PATH:-}" = "$HOME/install" ] &&
                          [ -f "$marker" ] &&
                          [ "$(sed -n '1p' "$marker")" = candidate-ready ]; then
                          kill -KILL "$TEST_INSTALL_PID"
                        fi
                    """)
                result = self.run_transactional_startup(fixture, MISSING_CLI, f"export CRASH_AT={phase}")
                self.assertEqual(result.returncode, -9, result.stderr)
                marker = root / ".pre-update-backup"
                expected_phase = "candidate-launching" if phase == "committed" else phase
                self.assertEqual(marker.read_text().splitlines()[0], expected_phase)
                self.assertIn("[install_busy]", self.run_recovery_cli("recover").stderr)
                (root / ".install-lock").rmdir()
                recovered = self.run_recovery_cli("recover")
                calls = (self.home / "calls").read_text().splitlines()
                self.assertNotIn("restore previous bundle", calls)
                if expected_phase == "candidate-launching":
                    self.assert_failure_hold(recovered, fixture)
                    self.assertNotIn("start previous", calls)
                else:
                    self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
                    self.assertFalse(marker.exists())
                    if phase == "candidate-ready":
                        self.assertIn("passed readiness and remains current", recovered.stdout)
                        self.assertEqual((root / "current").resolve().name, target.name)
                        self.assertEqual((data / "postgres/ledger").read_text(), "008\n")
                        self.assertNotIn("start previous", calls)
                    else:
                        self.assertIn("The candidate never launched", recovered.stdout)
                        self.assertEqual((root / "current").resolve(), previous.resolve())
                        self.assertEqual((data / "postgres/ledger").read_text(), "006\n")
                        self.assertIn("start previous", calls)

    def test_macos_login_agent_stays_disarmed_until_restore_and_is_repaired_on_recover(self):
        fixture = self.prepare_upgrade()
        root, previous, _, _, _ = fixture
        (previous / "bundle-capabilities.txt").write_text("launcher-colima-pinned\n")
        plist = self.home / "Library/LaunchAgents/com.datacore.local-edition.plist"
        plist.parent.mkdir(parents=True)
        plist.write_text("fixture plist\n")
        loaded = self.home / "login-loaded"
        loaded.touch()
        self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING, "export TEST_PLATFORM=macos"), fixture)
        self.assertFalse(plist.exists())
        self.assertFalse(loaded.exists())
        self.assertTrue((root / ".update-suspended-login-agent.plist").exists())
        result = self.run_recovery_cli("recover", "--restore-backup", setup="export TEST_PLATFORM=macos FAIL_BOOTSTRAP=1")
        self.assertIn("[update_login_agent_failed]", result.stderr)
        self.assertFalse((root / ".pre-update-backup").exists())
        self.assertTrue(plist.exists())
        self.assertFalse(loaded.exists())
        calls = (self.home / "calls").read_text()
        for _ in range(2):
            result = self.run_recovery_cli("recover", setup="export TEST_PLATFORM=macos")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(loaded.exists())
        self.assertEqual((self.home / "calls").read_text(), calls)

    def test_update_and_recover_start_colima_for_an_existing_hold(self):
        fixture = self.prepare_upgrade()
        macos = "export TEST_PLATFORM=macos"
        self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING, macos), fixture)
        calls = self.home / "calls"
        down = macos + " TEST_COLIMA_DOWN=1"
        start = calls.read_text().splitlines()
        failed = self.run_recovery_cli("recover", setup=down + " FAIL_COLIMA=1")
        self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)
        self.assertIn("[colima_unavailable]", failed.stderr)
        self.assertIn("Run: env -u COLIMA_HOME colima start --profile default --activate=false", failed.stderr)
        self.assertEqual(calls.read_text().splitlines()[len(start):], ["start colima"])

        self.assert_failure_hold(self.run_recovery_cli("recover", setup=down), fixture)
        self.assertEqual(calls.read_text().splitlines()[len(start):],
                         ["start colima", "start colima", "stop candidate"])

        (self.home / "runtime-started").unlink()
        result = self.run_transactional_startup(fixture, MISSING_CLI, down, via_cli=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls.read_text().splitlines().count("start colima"), 3)
        self.assertFalse((self.home / "desktop-probes").exists())

    def test_cleanup_stops_candidate_on_colima_if_desktop_becomes_unreachable_after_launch(self):
        fixture = self.prepare_upgrade()
        self.make_desktop_socket()
        result = self.run_transactional_startup(
            fixture, BLOCKING,
            "export TEST_PLATFORM=macos LOSE_DESKTOP_AFTER_START=1 FAIL_CANDIDATE_STOP=1",
        )
        self.assert_failure_hold(result, fixture)
        self.assertNotIn("[docker_desktop_unverified]", result.stderr)
        self.assertTrue((self.home / "desktop-lost").exists())
        self.assertIn("stop candidate", (self.home / "calls").read_text().splitlines())
        self.assertIn("colima-daemon stop", (self.home / "docker-actions").read_text().splitlines())
        probes = (self.home / "desktop-probes").read_text().splitlines()
        self.assertEqual(probes, [
            f"{self.home}/.docker/run/docker.sock http://localhost/containers/json?all=1",
        ] * 4)

    def test_recover_stops_candidate_and_update_refuses_to_relaunch_with_desktop_conflict(self):
        fixture = self.prepare_upgrade()
        root, _, _, data, _ = fixture
        macos = "export TEST_PLATFORM=macos"
        result = self.run_transactional_startup(fixture, MISSING_CLI, macos + " CRASH_AT=candidate-launching")
        self.assertEqual(result.returncode, -9, result.stderr)
        (root / ".install-lock").rmdir()
        marker = root / ".pre-update-backup"
        state = marker.read_text()
        self.assertEqual(state.splitlines()[7:], ["update-runtime-v2", "macos"])
        actions = (self.home / "docker-actions").read_text()
        self.make_desktop_socket()
        conflict = macos + " TEST_DESKTOP_STACK=running"
        self.assert_failure_hold(self.run_recovery_cli("recover", setup=conflict + " FAIL_CANDIDATE_STOP=1"), fixture)
        self.assertIn("colima-daemon stop", (self.home / "docker-actions").read_text()[len(actions):].splitlines())
        refused = self.run_transactional_startup(fixture, MISSING_CLI, conflict, via_cli=True)
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn("[docker_desktop_stack_present]", refused.stderr)
        self.assertEqual(marker.read_text(), state)
        self.assertEqual((self.home / "stack-state").read_text(), "stopped\n")

        retried = self.run_transactional_startup(
            fixture, MISSING_CLI, macos + " FAIL_CANDIDATE_STOP=1", via_cli=True,
        )
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertIn("stop candidate container", (self.home / "calls").read_text())
        self.assertEqual((data / "postgres/ledger").read_text(), "008\n")
        self.assertFalse(marker.exists())

    def test_recover_rearms_a_saved_login_plist_after_success(self):
        fixture = self.prepare_upgrade()
        root, _, target, _, _ = fixture
        (target / "bundle-capabilities.txt").write_text("launcher-colima-pinned\n")
        plist = self.home / "Library/LaunchAgents/com.datacore.local-edition.plist"
        plist.parent.mkdir(parents=True)
        plist.write_text("fixture plist\n")
        loaded = self.home / "login-loaded"
        loaded.touch()
        result = self.run_transactional_startup(fixture, MISSING_CLI, "export TEST_PLATFORM=macos")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(loaded.exists())
        saved = root / ".update-suspended-login-agent.plist"
        self.assertFalse(saved.exists())
        # Simulate an interruption after clearing the marker and before moving the saved plist back.
        plist.rename(saved)
        loaded.unlink()
        result = self.run_recovery_cli("recover", setup="export TEST_PLATFORM=macos")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(loaded.exists())
        self.assertTrue(plist.exists())
        self.assertFalse(saved.exists())
        self.assertEqual((self.home / "plist-changes").read_text().splitlines(),
                         ["login wrapper", "login start verb"] * 2)

    def test_successful_update_registers_the_installed_colima_launcher(self):
        fixture = self.prepare_upgrade()
        root, _, target, _, executable = fixture
        (target / "bundle-capabilities.txt").write_text("another-capability\nlauncher-colima-pinned\n")
        executable(target / "install-macos-login-agent.sh", """
            test ! -e "$DATACORE_INSTALL_ROOT/.pre-update-backup"
            test "$PWD" = "$(cd -P "$DATACORE_INSTALL_ROOT/current" && pwd -P)"
            touch "$HOME/login-called" "$HOME/login-loaded"
        """)
        result = self.run_transactional_startup(
            fixture, MISSING_CLI, "export TEST_PLATFORM=macos", real_login_agent=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.home / "login-called").exists())
        self.assertTrue((self.home / "login-loaded").exists())
        self.assertIn("starts automatically at login", result.stdout)
        self.assertFalse((root / ".pre-update-backup").exists())

    def test_successful_update_without_installed_marker_leaves_the_login_agent_off(self):
        fixture = self.prepare_upgrade()
        root, previous, target, _, executable = fixture
        (previous / "bundle-capabilities.txt").write_text("launcher-colima-pinned\n")
        (target / "bundle-capabilities.txt").write_text("launcher-colima-pinned-preview\n")
        executable(target / "install-macos-login-agent.sh", 'touch "$HOME/login-called"\n')
        plist = self.home / "Library/LaunchAgents/com.datacore.local-edition.plist"
        plist.parent.mkdir(parents=True)
        plist.write_text("fixture plist\n")
        loaded = self.home / "login-loaded"
        loaded.touch()
        macos = "export TEST_PLATFORM=macos"
        result = self.run_transactional_startup(fixture, MISSING_CLI, macos, real_login_agent=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Automatic login start is off until a Colima-pinned bundle is installed.", result.stdout)
        self.assertIn("Start manually with: datacore start", result.stdout)
        self.assertFalse((self.home / "login-called").exists())
        self.assertFalse(loaded.exists())
        self.assertFalse(plist.exists())
        self.assertFalse((root / ".pre-update-backup").exists())
        recovered = self.run_recovery_cli("recover", setup=macos)
        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
        self.assertFalse(loaded.exists())
        self.assertFalse(plist.exists())

    def test_previous_readiness_failure_keeps_hold_and_retries_without_restoring_again(self):
        fixture = self.prepare_upgrade()
        root, _, _, _, _ = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, BLOCKING), fixture)
        recovered = self.run_recovery_cli("recover", "--restore-backup", setup="export FAIL_PREVIOUS_READY=1")
        self.assertIn("[rollback_readiness_failed]", recovered.stderr)
        self.assertEqual((root / ".pre-update-backup").read_text().splitlines()[0], "previous-restored")
        recovered = self.run_recovery_cli("recover")
        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
        self.assertFalse((root / ".pre-update-backup").exists())
        self.assertTrue(archive.exists())
        self.assertEqual((self.home / "calls").read_text().count("restore previous bundle"), 1)

    def test_same_version_reinstall_backs_up_and_preserves_the_previous_bundle(self):
        fixture = self.prepare_upgrade(candidate_version="0.1.96")
        root, previous, _, _, _ = fixture
        result = self.run_transactional_startup(fixture, BLOCKING)
        archive = self.assert_failure_hold(result, fixture)
        self.assertEqual((root / "current").resolve(), previous.resolve())
        with tarfile.open(archive) as backup:
            self.assertEqual(backup.extractfile("./postgres/ledger").read(), b"006\n")
        self.assertTrue((previous / "images/runtime.tar").exists())

    def test_upgrade_from_0195_captures_coordinator_config_omitted_by_legacy_backup(self):
        fixture = self.prepare_upgrade(previous_version="0.1.95")
        root, _, _, data, _ = fixture
        result = self.run_transactional_startup(fixture, BLOCKING)
        self.assertIn("[update_failed_after_start]", result.stderr)
        archive = next((root / "backups").glob("pre-update-*/backup.tar.gz"))
        with tarfile.open(archive) as backup:
            self.assertEqual(backup.extractfile("./coordinator/executors.json").read(), b"previous executors\n")
        self.assertEqual((data / "coordinator/executors.json").read_text(), "candidate executors\n")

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
        self.assertIn("Skipping the pre-update backup because the install has no existing data", result.stdout)
        self.assertFalse((self.home / "install/backups").exists())
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["callback"])

    def test_fresh_macos_installer_starts_colima_and_enters_the_bundle_on_colima(self):
        root, _, target, _, executable = self.prepare_upgrade()
        (root / "current").unlink()
        config = target / ".env"
        config.write_text("export " + config.read_text() + "export DATACORE_WORKER_PROJECT_WORKSPACES='{\"project\":\"/fixture\"}'\n")
        source = self.home / "installer source"
        for filename in re.search(r'^CLI_FILES="(.*)"$', INSTALL, re.M).group(1).split():
            path = source / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(self.home / "colima-fixture.sh" if filename == "lib/colima.sh" else REPO / filename)
        executable(target / "install-datacore-local.sh", """
            test "$DATACORE_LOCAL_COMPOSE_PROJECT" = fixture-project
            test "$COMPOSE_PROJECT_NAME" = fixture-project
            docker ps -q --filter label=com.docker.compose.project=datacore-local
            sh -eu "$DATACORE_LOCAL_EDITION_STARTUP_GATE"
        """)
        self.pack_bundle(target)
        result = shell("DATACORE_COMPOSE_PROJECT=fixture-project\n" + self.installer_with_local_bundle() + """
PATH="$HOME:$PATH"; export PATH
SELF_DIR="$HOME/installer source"
export TEST_PLATFORM=macos TEST_COLIMA_DOWN=1 DOCKER_CONTEXT=default
detect_platform() { PLATFORM_OS=macos; }
ensure_bun() { :; }
accept_eula() { :; }
set_runtime_url() { :; }
startup_gate_functions() { printf '%s\n' 'check_startup() { echo callback >> "$HOME/calls"; }'; }
install_login_agent() { :; }
lean_workers() { :; }
register_clients() { :; }
summarise_projects() { :; }
print_summary() { :; }
main "$@"
""", self.home)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["start colima", "callback"])
        self.assertTrue((root / "bin/lib/colima.sh").exists())
        config = (root / "current/.env").read_text().splitlines()
        self.assertIn("COMPOSE_PROJECT_NAME=fixture-project", config)
        self.assertIn("DATACORE_WORKER_PROJECT_WORKSPACES='{\"project\":\"/fixture\"}'", config)
        self.assertTrue(all(line.startswith("colima ")
                            for line in (self.home / "docker-routing").read_text().splitlines()))
        self.assertFalse((self.home / "desktop-probes").exists())

    def prepare_desktop_merge(self, *, version=PINNED_VERSION, symlink_versions=False):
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
                self.assertIn(f"Datacore {PINNED_VERSION} was promoted.", result.stderr)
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
                    if code == 1:
                        skipped = shell(retry + ' "$HOME/install/current"', self.home)
                        self.assertEqual((skipped.returncode, skipped.stdout, skipped.stderr), (1, "", message + "\n"))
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
        root = self.home / "install"
        root.mkdir()
        (root / "current").symlink_to(bundle, target_is_directory=True)
        (bundle / "bundle-capabilities.txt").write_text("launcher-colima-pinned\n")
        helper = bundle / "install-macos-login-agent.sh"
        helper.write_text(
            '#!/bin/sh\n'
            'test "$DOCKER_HOST" = "unix://$HOME/.colima/default/docker.sock" || exit 1\n'
            'printf called > "$HOME/login-called"\n'
        )
        helper.chmod(0o755)
        login = (
            "ok() { :; }; info() { :; }; warn() { printf '%s\\n' \"$@\" >&2; }\n"
            "die() { printf '%s\\n' \"$@\" >&2; exit 1; }\n"
            "uname() { case \"$1\" in -s) echo Darwin ;; -m) echo arm64 ;; esac; }\n"
            "launchctl() { return 0; }; check_recovery_pending() { :; }\n" +
            function("detect_platform") + "\n" + function("install_login_agent") + "\n" +
            ". ./lib/colima.sh\nBIN_DIR=$HOME/bin\nINSTALL_ROOT=$HOME/install\n"
            "detect_platform\ninstall_login_agent"
        )
        marker = self.home / "login-called"
        with self.subTest(account="missing"):
            result = shell("id() { return 1; }\n" + login, self.home)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("[colima_unavailable] Could not determine the current account's home directory", result.stderr)
            self.assertFalse(marker.exists())
        with self.subTest(account="fixture"):
            result = shell(
                """id() {
                    case "$1" in
                      -P) printf 'fixture:*:1:1::0:0:Fixture:%s:/bin/sh\\n' "$HOME" ;;
                      -u) echo 1 ;;
                      *) return 2 ;;
                    esac
                }
                """ + login, self.home,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(marker.exists(), result.stderr)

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
        installed = self.home / "bin/datacore"
        installed.parent.mkdir()
        installed.write_text("existing command\n")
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
        self.assertEqual(installed.read_text(), "existing command\n")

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
