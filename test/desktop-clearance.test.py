#!/usr/bin/env python3
"""Check the installer against the bundle README's Move from Docker Desktop to Colima rules."""

import errno
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
COLIMA = (REPO / "lib/colima.sh").read_text().replace(
    " /Applications/Docker.app /var/run/docker.sock",
    ' "$HOME/system/Applications/Docker.app" "$HOME/var/run/docker.sock"',
).replace('env -i HOME="$HOME" PATH="$PATH" /usr/bin/curl', "desktop_curl")
FS_FIXTURE = REPO / "test/fixtures/docker-desktop-fs.cjs"
USER_SOCKET = ".docker/run/docker.sock"
SYSTEM_SOCKET = "var/run/docker.sock"
COLIMA_SOCKET = ".colima/default/docker.sock"
CONTAINER = "Library/Containers/com.docker.docker"
CONTAINER_SOCKET = CONTAINER + "/Data/docker.sock"
MARKER = "install/.docker-desktop-cleared"
CONTAINERS_URL = "http://localhost/containers/json?all=1"


class DesktopClearanceTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="desktop-clearance-")
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.helper = self.temp / "colima.sh"
        self.helper.write_text(COLIMA)

    def case_home(self, name: str) -> Path:
        home = self.temp / name
        (home / "install/current").mkdir(parents=True)
        (home / "response").write_text("[]\n200")
        return home

    def verify(self, home: Path, *, confirm: bool = False,
               config: str | Path | None = None, context_error: str = "") -> subprocess.CompletedProcess[str]:
        env = {
            "HOME": str(home),
            "PATH": os.environ["PATH"],
            "TEST_HELPER": str(self.helper),
            "TEST_FS": str(FS_FIXTURE),
            "TEST_DESKTOP_CONTEXT_ERROR": context_error,
            "INSTALLER_CONFIRMED_NO_DESKTOP_STACK": str(int(confirm)),
        }
        if config is not None:
            env["DOCKER_CONFIG"] = str(config)
        return subprocess.run(["sh", "-eu", "-c", r"""
            die() { printf '%s\n' "$@" >&2; exit 1; }
            id() { printf 'fixture:*:1:1::0:0:Fixture:%s:/bin/sh\n' "$HOME"; }
            bun() { command bun --preload "$TEST_FS" "$@"; }
            desktop_curl() {
              test "$1:$2:$3:$4:$5:$6:$7:$8:$9" = '-q:--fail:--silent:--max-time:5:--noproxy:*:--write-out:\n%{http_code}'
              shift 9
              test "$1" = --unix-socket
              printf '%s\n' "$2" "$3" >> "$HOME/probes"
              if [ -f "$2.response" ]; then cat "$2.response"; else cat "$HOME/response"; fi
              if [ -f "$2.status" ]; then return "$(cat "$2.status")"; fi
            }
            . "$TEST_HELPER"
            require_no_desktop_stack requested "$HOME/install"
        """], cwd=home, env=env, capture_output=True, text=True)

    def make_socket(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        path.with_name(path.name + ".fixture-socket").touch()

    def link(self, path: Path, target: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)

    def context(self, config: Path, directory: str, content: str) -> None:
        path = config / "contexts/meta" / directory / "meta.json"
        path.parent.mkdir(parents=True)
        path.write_text(content)

    def assert_clearance(self, home: Path, *targets: Path) -> None:
        marker = home / MARKER
        self.assertTrue(stat.S_ISREG(marker.lstat().st_mode))
        self.assertEqual(marker.stat().st_size, 0)
        self.assertEqual(list(marker.parent.glob(marker.name + ".*")), [])
        self.assert_probes(home, *targets)

    def assert_probes(self, home: Path, *targets: Path) -> None:
        self.assertEqual((home / "probes").read_text().splitlines(),
                         [value for target in targets for value in (str(target.resolve()), CONTAINERS_URL)])

    def test_clearance_checks_all_sockets_before_applying_confirmation(self) -> None:
        cases = (
            ("offline", "active", False, False),
            ("offline", "active", True, False),
            ("active", "empty", True, False),
            ("offline", "offline", False, False),
            ("offline", "offline", True, True),
            ("empty", "empty", False, True),
            ("empty", "offline", False, False),
            ("empty", "offline", True, True),
            ("empty", "timeout", False, False),
            ("empty", "timeout", True, False),
            ("empty", "empty reply", True, False),
        )
        failed_replies = {"offline": 7, "timeout": 28, "empty reply": 52}
        for index, (first, second, confirm, cleared) in enumerate(cases):
            with self.subTest(first=first, second=second, confirm=confirm):
                home = self.case_home(f"multiple {index}")
                targets = (home / USER_SOCKET, home / CONTAINER_SOCKET)
                for target, reply in zip(targets, (first, second)):
                    self.make_socket(target)
                    if reply in failed_replies:
                        target.with_suffix(".sock.status").write_text(f"{failed_replies[reply]}\n")
                        target.with_suffix(".sock.response").write_text("\n000")
                    elif reply == "active":
                        target.with_suffix(".sock.response").write_text(
                            '[{"Id":"stopped","Image":"datacore-local-runtime"}]\n200')
                self.link(home / SYSTEM_SOCKET, "../../" + USER_SOCKET)
                result = self.verify(home, confirm=confirm)
                if cleared:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assert_clearance(home, *targets)
                else:
                    self.assertEqual(result.returncode, 1, result.stderr)
                    error = "docker_desktop_stack_running" if "active" in (first, second) else "docker_desktop_unverified"
                    self.assertIn(f"[{error}]", result.stderr)
                    self.assertFalse(os.path.lexists(home / MARKER))
                    self.assert_probes(home, *targets)

    def test_desktop_context_socket_is_probed_with_the_default_paths(self) -> None:
        home = self.case_home("context socket")
        default_socket = home / USER_SOCKET
        context_path = CONTAINER + "/Data/alternate.sock"
        context_socket = home / context_path
        for target in (default_socket, context_socket):
            self.make_socket(target)
        self.context(home / ".docker", "desktop", json.dumps({"Name": "desktop-linux", "Endpoints": {
            "docker": {"Host": f"unix://{context_socket}"},
        }}))
        result = self.verify(home)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clearance(home, default_socket, context_socket)

    def test_readme_socket_rules_follow_the_final_target(self) -> None:
        # The README names three probe paths but classifies the actual socket at the end of the chain.
        cases = (
            ("Desktop link", {SYSTEM_SOCKET: "../../" + USER_SOCKET}, USER_SOCKET, True),
            ("Desktop container link", {SYSTEM_SOCKET: "../bridge", "var/bridge": "../" + CONTAINER + "/Data/alternate.sock"},
             CONTAINER + "/Data/alternate.sock", True),
            ("Desktop Data socket", {}, CONTAINER + "/Data/docker.sock", True),
            ("direct Colima link", {USER_SOCKET: "../../" + COLIMA_SOCKET}, COLIMA_SOCKET, False),
            ("chained var run to Docker run to Colima",
             {SYSTEM_SOCKET: "../../" + USER_SOCKET, USER_SOCKET: "../../" + COLIMA_SOCKET}, COLIMA_SOCKET, False),
            ("regular file at the user socket path", {}, None, False),
            ("DOCKER_CONFIG is dev null", {}, None, False),
        )
        for name, links, target, desktop in cases:
            with self.subTest(rule=name):
                home = self.case_home(name)
                for path, link in links.items():
                    self.link(home / path, link)
                if target:
                    self.make_socket(home / target)
                if name == "regular file at the user socket path":
                    (home / USER_SOCKET).parent.mkdir(parents=True)
                    (home / USER_SOCKET).touch()
                result = self.verify(home, config="/dev/null" if name == "DOCKER_CONFIG is dev null" else None)
                self.assertEqual(result.returncode, 0, result.stderr)
                if desktop:
                    self.assert_clearance(home, home / target)
                else:
                    self.assertFalse(os.path.lexists(home / MARKER))
                    self.assertFalse((home / "probes").exists())

    def socket_behind_directory_link(self, source: str) -> tuple[Path, Path]:
        home = self.case_home(source)
        target = home / CONTAINER / "Data/alternate.sock"
        (target.parent / "nested/deep").mkdir(parents=True)
        self.link(home / "a/link-dir", "../" + CONTAINER + "/Data/nested/deep")
        route = "a/link-dir/../../alternate.sock"
        if source == "system socket":
            self.link(home / SYSTEM_SOCKET, "../../" + route)
        else:
            self.context(home / ".docker", "desktop", json.dumps({"Name": "desktop", "Endpoints": {
                "docker": {"Host": f"unix://{home / route}"},
            }}))
        return home, target

    def test_socket_behind_directory_link_with_parent_components(self) -> None:
        for source in ("system socket", "context socket"):
            with self.subTest(source=source):
                home, target = self.socket_behind_directory_link(source)
                self.make_socket(target)
                result = self.verify(home)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_clearance(home, target)

    def test_live_socket_behind_symlink_chain(self) -> None:
        home, target = self.socket_behind_directory_link("system socket")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            # Bind by basename to stay within the UNIX socket address length limit.
            cwd = Path.cwd()
            os.chdir(target.parent)
            try:
                listener.bind(target.name)
            except OSError as error:
                if error.errno == errno.EPERM:
                    self.skipTest("The test runner forbids binding AF_UNIX sockets")
                raise
            finally:
                os.chdir(cwd)
            listener.listen()
            result = self.verify(home)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assert_clearance(home, target)

    def test_unresolved_socket_chains_are_unverified_even_with_confirmation(self) -> None:
        cases = (
            ("dangling socket", {SYSTEM_SOCKET: "../../" + USER_SOCKET, USER_SOCKET: "missing.sock"}),
            ("dangling directory link", {SYSTEM_SOCKET: "../bridge/docker.sock", "var/bridge": "missing"}),
            ("directory link loop", {SYSTEM_SOCKET: "../bridge/docker.sock", "var/bridge": "relay",
                                     "var/relay": "bridge"}),
        )
        for name, links in cases:
            with self.subTest(case=name):
                home = self.case_home(name)
                for path, target in links.items():
                    self.link(home / path, target)
                result = self.verify(home, confirm=True)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("[docker_desktop_unverified]", result.stderr)
                self.assertFalse(os.path.lexists(home / MARKER))
                self.assertFalse((home / "probes").exists())

    def test_socket_chain_counts_directory_and_leaf_hops_together(self) -> None:
        for total in (40, 41):
            with self.subTest(hops=total):
                # Exclude any TMPDIR alias from the fixture's hop count.
                home = self.case_home(f"hops {total}").resolve()
                target = home / CONTAINER / "Data/alternate.sock"
                self.make_socket(target)
                self.link(home / "bridge", CONTAINER + "/Data")
                self.link(home / SYSTEM_SOCKET, "../../bridge/hop-1")
                leaf_hops = total - 2
                for hop in range(1, leaf_hops + 1):
                    next_entry = "alternate.sock" if hop == leaf_hops else f"hop-{hop + 1}"
                    self.link(target.parent / f"hop-{hop}", next_entry)
                result = self.verify(home, confirm=True)
                if total == 40:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assert_clearance(home, target)
                else:
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("[docker_desktop_unverified]", result.stderr)
                    self.assertFalse(os.path.lexists(home / MARKER))
                    self.assertFalse((home / "probes").exists())

    def test_readme_trace_entries_and_context_rules(self) -> None:
        # A dangling app or container entry counts. A hashed Desktop context needs a meta.json entry.
        trace_entries = (
            "system/Applications/Docker.app",
            "Applications/Docker.app",
            CONTAINER,
            *(".docker/contexts/meta/" + hashlib.sha256(name.encode()).hexdigest() + "/meta.json"
              for name in ("desktop", "desktop-linux")),
        )
        for index, entry in enumerate(trace_entries):
            with self.subTest(entry=entry):
                home = self.case_home(f"entry {index}")
                self.link(home / entry, "missing")
                if entry == CONTAINER:
                    # Even a broken container directory counts as an installed app entry.
                    self.assertFalse((home / entry).exists())
                result = self.verify(home)
                self.assertIn("[docker_desktop_unverified]", result.stderr)
                self.assertFalse(os.path.lexists(home / MARKER))
                self.assertFalse((home / "probes").exists())

        home = self.case_home("context names")
        config = home / "separate docker config"
        self.make_socket(home / COLIMA_SOCKET)
        for config_dir in (home / ".docker", config):
            clean_result = self.verify(home, config=config.name)
            self.assertEqual(clean_result.returncode, 0, clean_result.stderr)
            self.context(config_dir, "renamed", '{"Name":"desktop","Endpoints":{"docker":{"Host":"unix://~/.colima/default/docker.sock"}}}')
            result = self.verify(home, config=config.name)
            self.assertIn("[docker_desktop_unverified]", result.stderr)
            self.assertFalse((home / "probes").exists())
            (config_dir / "contexts/meta/renamed/meta.json").unlink()

        self.context(config, "other", '{"Name":"other","Endpoints":{"docker":{"Host":"unix://~/.colima/default/docker.sock"}}}')
        self.context(config, "relative", '{"Endpoints":{"docker":{"Host":"unix://.docker/run/docker.sock"}}}')
        self.context(config, "malformed", "{")
        result = self.verify(home, config=config)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.lexists(home / MARKER))
        for error in ("EACCES", "EIO"):
            with self.subTest(error=error):
                result = self.verify(home, config=config, context_error=error)
                self.assertIn("[docker_desktop_unverified]", result.stderr)
                self.assertFalse(os.path.lexists(home / MARKER))

    def test_readme_api_checks_project_image_and_postgres_mount(self) -> None:
        home = self.case_home("api")
        self.make_socket(home / USER_SOCKET)
        bundle = home / "install/current"
        (bundle / "data/postgres").mkdir(parents=True)
        (bundle / "data-link").symlink_to("data")
        config = bundle / ".env"
        config.write_text('DATACORE_LOCAL_COMPOSE_PROJECT=installed\nDATACORE_HOME="data-link"\n')
        conflicts = (
            *({"Labels": {"com.docker.compose.project": project}} for project in ("installed", "datacore-local")),
            {"Image": "example.com/project/datacore-local-runtime:fixture"},
            {"Image": "example.com/project/datacore-local-coordinator@sha256:fixture"},
            {"Image": "datacore-local-gateway"},
            *({"Mounts": [{"Source": prefix + str(bundle / "data/postgres")}]} for prefix in
              ("", "/host_mnt", "/run/desktop/mnt/host")),
        )
        for conflict in conflicts:
            with self.subTest(conflict=conflict):
                (home / "response").write_text(json.dumps([{"Id": "stopped", "Image": "other", **conflict}]) + "\n200")
                result = self.verify(home)
                self.assertIn("[docker_desktop_unverified]", result.stderr)
                self.assertFalse(os.path.lexists(home / MARKER))

        config.write_text('DATACORE_COMPOSE_PROJECT=legacy\nDATACORE_HOME="data-link"\n')
        (home / "response").write_text(
            '[{"Id":"stopped","Image":"other","Labels":{"com.docker.compose.project":"legacy"}}]\n200')
        self.assertIn("[docker_desktop_stack_running]", self.verify(home).stderr)
        self.assertFalse(os.path.lexists(home / MARKER))
        config.write_text('COMPOSE_PROJECT_NAME=installed\nDATACORE_HOME="data-link"\n')
        for response in ("[]\n204", "[]\n500", "{}\n200", "[{}]\n200", "malformed\n200"):
            with self.subTest(response=response):
                (home / "response").write_text(response)
                self.assertIn("[docker_desktop_unverified]", self.verify(home).stderr)
                self.assertFalse(os.path.lexists(home / MARKER))

        (home / "probes").unlink()
        (home / "response").write_text('[{"Id":"other","Image":"datacore-local-runtime-extra","Labels":{"com.docker.compose.project":"requested"}}]\n200')
        self.link(home / MARKER, "../response")
        result = self.verify(home)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clearance(home, home / USER_SOCKET)
        (home / USER_SOCKET).unlink()
        (home / "Applications/Docker.app").mkdir(parents=True)
        self.assertEqual(self.verify(home).returncode, 0)
        self.assert_clearance(home, home / USER_SOCKET)


if __name__ == "__main__":
    unittest.main()
