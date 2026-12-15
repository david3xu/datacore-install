#!/usr/bin/env python3
"""Run the shipped desktop clearance guard against isolated socket fixtures."""

import errno
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlsplit


REPO = Path(__file__).resolve().parents[1]
COLIMA = (REPO / "lib/colima.sh").read_text()
RECOVERY = REPO / "lib/update-recovery.sh"
HOST_CANDIDATES = " /Applications/Docker.app /var/run/docker.sock"
FIXTURE_CANDIDATES = ' "$HOME/system/Applications/Docker.app" "$HOME/system/var/run/docker.sock"'
CURL = 'env -i HOME="$HOME" PATH="$PATH" LC_ALL=C /usr/bin/curl'
CASES = json.loads((REPO / "test/fixtures/desktop-clearance-cases.json").read_text())
COLIMA_SOCKET = ".colima/default/docker.sock"
SYSTEM_SOCKET = "system/var/run/docker.sock"
USER_SOCKET = ".docker/run/docker.sock"
CONTAINER = "Library/Containers/com.docker.docker"
MARKER = "install/.docker-desktop-cleared"
PROJECT_LABEL = "com.docker.compose.project"
STACK = '[{"Id":"fixture-id","Image":"fixture-image","Labels":{"com.docker.compose.project":"datacore-local"}}]'


class DesktopClearanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="desktop-clearance-")
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.assertEqual(COLIMA.count(HOST_CANDIDATES), 1)
        self.assertEqual(COLIMA.count(CURL), 1)
        helper = COLIMA.replace(HOST_CANDIDATES, FIXTURE_CANDIDATES)
        self.helper = self.temp / "colima.sh"
        self.helper.write_text(helper.replace(CURL, "desktop_curl"))
        self.live_helper = self.temp / "colima-live.sh"
        self.live_helper.write_text(helper)
        bun = self.temp / "bun"
        bun.write_text('#!/bin/sh\nexec node --require "$TEST_NODE_PLATFORM" "$@"\n')
        bun.chmod(0o755)
        self.node_platform = self.temp / "platform.cjs"
        self.node_platform.write_text('Object.defineProperty(process, "platform", { value: "darwin" });\n')
        # The table uses regular files as sockets. The curl integration uses real sockets.
        self.fake_sockets = self.temp / "fake-sockets"
        self.fake_sockets.mkdir()
        fixture_test = self.fake_sockets / "test"
        fixture_test.write_text('#!/bin/sh\nif [ "$1" = -S ]; then [ -f "$2" ]; else exec /bin/test "$@"; fi\n')
        fixture_test.chmod(0o755)

    def case_home(self, path):
        (path / "install/current").mkdir(parents=True)
        self.entry(path / COLIMA_SOCKET)
        return path

    def entry(self, path, target=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        if target is None:
            path.touch()
        else:
            path.symlink_to(target)
        return path

    def context(self, home, endpoint, *, config=".docker", name="fixture"):
        path = self.entry(home / config / "contexts/meta" / name / "meta.json")
        path.write_text(json.dumps({"Name": name, "Endpoints": {"docker": {"Host": f"unix://{endpoint}"}}}))

    def verify(self, home, *, confirm=False, live=False, config=None, platform="macos"):
        path = f"{self.temp}:{os.environ['PATH']}"
        env = {
            "HOME": str(home),
            "PATH": path if live else f"{self.fake_sockets}:{path}",
            "PLATFORM_OS": platform,
            "TEST_RECOVERY": str(RECOVERY),
            "TEST_HELPER": str(self.live_helper if live else self.helper),
            "TEST_NODE_PLATFORM": str(self.node_platform),
            "TEST_REPLIES": str(self.temp),
            "INSTALLER_CONFIRMED_NO_DESKTOP_STACK": str(int(confirm)),
        }
        if "TMPDIR" in os.environ:
            env["TMPDIR"] = os.environ["TMPDIR"]
        if config is not None:
            env["DOCKER_CONFIG"] = str(config)
        return subprocess.run(["sh", "-eu", "-c", r"""
            die() { printf '%s\n' "$@" >&2; exit 1; }
            id() { printf 'fixture:*:1:1::0:0:Fixture:%s:/bin/sh\n' "$HOME"; }
            stat() {
              case "$4" in
                /|"$HOME"/*) command stat "$@" ;;
                *) printf '%s\n' 'stat target is outside the fixture' >&2; return 2 ;;
              esac
            }
            desktop_curl() {
              test "$1:$2:$3:$4:$5:$6:$7:$8:$9" = '-q:--fail:--silent:--verbose:--max-time:5:--noproxy:*:--write-out'
              shift 9
              test "$1:$2" = '\n%{http_code}:--unix-socket'
              printf '%s\n' "$3" "$4" >> "$HOME/probes"
              identity=$(desktop_socket_identity "$(desktop_stat_format)" "$3")
              reply=$TEST_REPLIES/$identity
              if [ -f "$reply.error" ]; then cat "$reply.error" >&2; fi
              cat "$reply.response"
              return "$(cat "$reply.status")"
            }
            . "$TEST_HELPER"
            . "$TEST_RECOVERY"
            require_update_runtime() { :; }
            INSTALL_ROOT="$HOME/install"
            COMPOSE_PROJECT=datacore-local
            require_update_launch_runtime
        """], cwd=home, env=env, capture_output=True, text=True)

    def daemon(self, path, response, *, containers=None):
        self.entry(path)
        body, code, status, error = {
            "active": (STACK, "200", 0, ""),
            "clean": ("[]", "200", 0, ""),
            "timeout": ("", "000", 28, ""),
            "http-000": ("", "000", 52, ""),
            "malformed": ('[{"Id":1}]', "200", 0, ""),
            "binary-malformed": ("[]\0", "200", 0, ""),
            "connect-error": ("", "000", 7, "Permission denied"),
            "stopped": ("", "000", 7, "Connection refused"),
        }[response]
        if containers is not None:
            body = json.dumps(containers)
        identity = path.stat()
        reply = self.temp / f"{identity.st_dev}:{identity.st_ino}"
        reply.with_suffix(".response").write_text(f"{body}\n{code}")
        reply.with_suffix(".status").write_text(str(status))
        if error:
            reply.with_suffix(".error").write_text(f"* Immediate connect fail for {path}: {error}\n")

    def arrange(self, home, entries):
        for index, kind in enumerate(entries):
            if kind == "missing-colima":
                (home / COLIMA_SOCKET).unlink()
            elif kind == "colima-symlink":
                self.entry(home / SYSTEM_SOCKET, home / COLIMA_SOCKET)
            elif kind in ("colima-parent-chain", "desktop-parent-chain"):
                physical = home / (".colima/default" if kind.startswith("colima") else "desktop")
                (physical / "nested").mkdir(parents=True)
                self.entry(home / "relay", physical / "nested")
                self.entry(home / SYSTEM_SOCKET, "../../../relay/../docker.sock")
                if kind.startswith("desktop"):
                    self.daemon(physical / "docker.sock", "active")
            elif kind == "dangling-symlink":
                self.entry(home / SYSTEM_SOCKET, home / "missing.sock")
            elif kind == "non-directory":
                self.entry(home / "not-directory")
                self.entry(home / SYSTEM_SOCKET, home / "not-directory/child")
            elif kind == "symlink-loop":
                self.entry(home / SYSTEM_SOCKET, "docker.sock")
            elif kind == "case-insensitive-desktop":
                stored = home / CONTAINER / "Data/context.sock"
                alias = home / CONTAINER.swapcase() / "dATA/context.sock"
                self.daemon(stored, "active")
                # On case-sensitive filesystems, create an independently named socket fixture.
                if not alias.exists():
                    self.daemon(alias, "active")
                self.context(home, alias)
            elif kind == "desktop-trace":
                (home / "Applications/Docker.app").mkdir(parents=True)
            elif kind in (
                "other-project-postgres-mount", "postgres-ancestor-mount", "postgres-descendant-mount",
                "postgres-prefix-sibling-mount", "postgres-different-case-mount",
            ):
                bundle = home / "install/current"
                postgres = home / "physical data/postgres"
                (postgres / "nested").mkdir(parents=True)
                sibling = postgres.with_name("postgres2")
                sibling.mkdir()
                (bundle / "saved data").symlink_to(postgres.parent)
                (home / "alias").symlink_to(postgres / "nested")
                (bundle / ".env").write_text('DATACORE_HOME="saved data"\n')
                source = {
                    "other-project-postgres-mount": f"{home}/alias/..",
                    "postgres-ancestor-mount": f"{home}/alias/../..",
                    "postgres-descendant-mount": home / "alias",
                    "postgres-prefix-sibling-mount": sibling,
                    # Keep the source spelling even where realpath canonicalizes case for existing entries.
                    "postgres-different-case-mount": postgres.parent.resolve() / "POSTGRES/daemon-only",
                }[kind]
                self.daemon(home / USER_SOCKET, "clean", containers=[{
                    "Id": "foreign-container", "Image": "postgres:16", "State": "exited",
                    "Labels": {PROJECT_LABEL: "other-project"},
                    "Mounts": [{"Type": "bind", "Source": f"/run/desktop/mnt/host{source}", "Destination": "/data"}],
                }])
            elif kind == "legacy-desktop-socket":
                self.daemon(home / CONTAINER / "Data/docker.sock", "active")
            elif kind == "home-context-with-docker-config":
                path = home / "context-only.sock"
                self.daemon(path, "active")
                self.context(home, path)
                (home / "docker config/contexts/meta").mkdir(parents=True)
            else:
                path = home / (USER_SOCKET if index == 0 else f".docker/desktop/docker.sock")
                self.daemon(path, kind)

    def assert_outcome(self, result, expected):
        if expected == "pass":
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn(f"[{expected}]", result.stderr)

    def assert_query(self, url):
        parts = urlsplit(url)
        self.assertEqual(parts.path, "/containers/json")
        query = parse_qs(parts.query)
        self.assertEqual(query, {"all": ["1"]})

    def test_shared_cases(self):
        for case in CASES:
            with self.subTest(case=case["name"]):
                home = self.case_home(self.temp / case["name"])
                self.arrange(home, case["entries"])
                if case["marker"]:
                    self.entry(home / MARKER)
                config = home / "docker config" if "home-context-with-docker-config" in case["entries"] else None
                result = self.verify(home, config=config)
                self.assert_outcome(result, case["expected"])
                probes = home / "probes"
                calls = probes.read_text().splitlines() if probes.exists() else []
                self.assertEqual(len(calls), 2 * case["probes"])
                for url in calls[1::2]:
                    self.assert_query(url)
                if case["name"] == "colima-only":
                    self.assertFalse((home / MARKER).exists())
                if case["name"] == "trace-with-clean":
                    self.assertTrue((home / MARKER).is_file())

    def test_linux_skips_desktop_clearance(self):
        home = self.case_home(self.temp / "linux")
        self.daemon(home / SYSTEM_SOCKET, "active")
        self.assert_outcome(self.verify(home, platform="linux"), "pass")
        self.assertFalse((home / "probes").exists())
        self.assertFalse((home / MARKER).exists())

    def test_confirmation_applies_only_to_stopped_daemons(self):
        for state, expected in (("stopped", "pass"), ("active", "docker_desktop_stack_present"),
                                ("timeout", "docker_desktop_unverified")):
            with self.subTest(state=state):
                home = self.case_home(self.temp / state)
                self.daemon(home / USER_SOCKET, state)
                self.assert_outcome(self.verify(home, confirm=True), expected)
                self.assertEqual((home / MARKER).is_file(), state == "stopped")

    def test_binary_response_cannot_clear_a_daemon(self):
        home = self.case_home(self.temp / "binary response")
        self.entry(home / MARKER)
        self.daemon(home / USER_SOCKET, "binary-malformed")
        self.assert_outcome(self.verify(home), "docker_desktop_unverified")

    def test_context_socket_with_line_breaks_is_probed(self):
        home = self.case_home(self.temp / "multiline endpoint")
        socket_path = home / "other\nsocket\n"
        self.context(home, socket_path)
        self.entry(home / MARKER)
        self.daemon(socket_path, "active")
        self.assert_outcome(self.verify(home), "docker_desktop_stack_present")
        self.daemon(socket_path, "stopped")
        self.assert_outcome(self.verify(home), "docker_desktop_unverified")

    def test_probes_all_fixed_candidates_on_each_call(self):
        home = self.case_home(self.temp / "fixed paths")
        # Keep every fixed path from the pre-inode implementation in this list.
        paths = [
            SYSTEM_SOCKET,
            USER_SOCKET,
            ".docker/desktop/docker.sock",
            f"{CONTAINER}/Data/docker.sock",
            f"{CONTAINER}/Data/docker.raw.sock",
            f"{CONTAINER}/Data/docker-cli.sock",
        ]
        for path in paths:
            self.daemon(home / path, "clean")
        self.assert_outcome(self.verify(home), "pass")
        self.assertTrue((home / MARKER).is_file())
        self.daemon(home / paths[-1], "active")
        self.assert_outcome(self.verify(home), "docker_desktop_stack_present")
        probes = (home / "probes").read_text().splitlines()[::2]
        self.assertEqual(probes, [str(home / path) for path in paths] * 2)

    def test_context_from_custom_config_and_installed_project_label(self):
        home = self.case_home(self.temp / "custom config")
        daemon = home / "different.sock"
        self.context(home, daemon, config="docker config")
        (home / "install/current/.env").write_text('COMPOSE_PROJECT_NAME=fixture-project\nDATACORE_HOME="saved data"\n')
        for project, image, expected in (
            ("foreign-project", "postgres:16", "pass"),
            ("fixture-project", "postgres:16", "docker_desktop_stack_present"),
            ("datacore-local", "postgres:16", "docker_desktop_stack_present"),
            ("foreign-project", "registry/team/datacore-local-runtime:old", "docker_desktop_stack_present"),
        ):
            with self.subTest(project=project, image=image):
                self.daemon(daemon, "clean", containers=[{
                    "Id": "fixture", "Image": image, "Labels": {PROJECT_LABEL: project},
                    "Mounts": [{"Source": str(home / "elsewhere"), "Destination": "/var/lib/postgresql/data"}],
                }])
                self.assert_outcome(self.verify(home, config=home / "docker config"), expected)
        for url in (home / "probes").read_text().splitlines()[1::2]:
            self.assert_query(url)

    def test_real_unix_daemon_with_marker(self):
        # Keep these sockaddr_un paths short even when TMPDIR is long or symlinked.
        with tempfile.TemporaryDirectory(prefix="dc.", dir="/tmp") as directory:
            home = self.case_home(Path(directory))
            colima_path = home / COLIMA_SOCKET
            colima_path.unlink()
            other = home / USER_SOCKET
            other.parent.mkdir(parents=True)
            self.entry(home / MARKER)
            with socket.socket(socket.AF_UNIX) as colima, socket.socket(socket.AF_UNIX) as daemon:
                try:
                    colima.bind(str(colima_path))
                    daemon.bind(str(other))
                except OSError as error:
                    if error.errno in (errno.EACCES, errno.EPERM):
                        self.skipTest("sandbox denies AF_UNIX bind")
                    raise
                daemon.listen()
                daemon.settimeout(8)
                queries = []
                stop = threading.Event()

                def serve():
                    with daemon.accept()[0] as client:
                        with client.makefile("rb") as request:
                            queries.append(request.readline().decode().split()[1])
                            while request.readline() not in (b"\r\n", b""):
                                pass
                        client.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {len(STACK)}\r\n\r\n{STACK}".encode())
                    with daemon.accept()[0]:
                        stop.wait(8)

                worker = threading.Thread(target=serve, daemon=True)
                worker.start()
                try:
                    self.assert_outcome(self.verify(home, live=True), "docker_desktop_stack_present")
                    self.assertEqual(len(queries), 1)
                    self.assert_query(queries[0])
                    self.assert_outcome(self.verify(home, live=True), "docker_desktop_unverified")
                finally:
                    stop.set()
                    worker.join(8)
            self.assert_outcome(self.verify(home, live=True), "pass")
            (home / MARKER).unlink()
            self.assert_outcome(self.verify(home, live=True), "docker_desktop_unverified")


if __name__ == "__main__":
    unittest.main()
