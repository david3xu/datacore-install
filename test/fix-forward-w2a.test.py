#!/usr/bin/env python3
"""Regression tests for W2a build-id bundle names during fix-forward recovery."""

import importlib.util
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("install_flow_fixture", HERE / "install-flow.test.py")
install_flow = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(install_flow)

REAL_MKTEMP = shutil.which("mktemp") or "/usr/bin/mktemp"
W2A_104 = "0.1.104-112233445566-20261219T015500Z"
W2A_105_A = "0.1.105-c6998d5a612a-20261220T100921Z"
W2A_105_B = "0.1.105-3f9a1c2d4e5b-20261220T110000Z"
W2A_106 = "0.1.106-abcdef012345-20261220T120000Z"


class FixForwardW2aTests(unittest.TestCase):
    prepare_upgrade = install_flow.InstallFlowTests.prepare_upgrade
    pack_bundle = install_flow.InstallFlowTests.pack_bundle
    installer_with_local_bundle = install_flow.InstallFlowTests.installer_with_local_bundle
    run_transactional_startup = install_flow.InstallFlowTests.run_transactional_startup
    run_recovery_cli = install_flow.InstallFlowTests.run_recovery_cli
    assert_failure_hold = install_flow.InstallFlowTests.assert_failure_hold

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="datacore-fix-forward-w2a-")
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def prepare_upgrade_isolated(self, previous_version="0.1.104", candidate_version=W2A_105_A):
        fixture = self.prepare_upgrade(previous_version=previous_version, candidate_version=candidate_version)
        # On macOS, /usr/bin/mktemp with no template ignores TMPDIR and targets /var/folders,
        # which is outside a worker sandbox's TMPDIR write allowlist. Redirect bare mktemp calls
        # inside this test fixture's PATH to TMPDIR without altering install.sh behavior.
        mktemp_shim = self.home / "mktemp"
        mktemp_shim.write_text(
            "#!/bin/sh\n"
            'if [ "$#" -eq 0 ]; then\n'
            f'  exec {shlex.quote(REAL_MKTEMP)} "${{TMPDIR:-/tmp}}/tmp.XXXXXXXX"\n'
            'elif [ "$#" -eq 1 ] && [ "$1" = -d ]; then\n'
            f'  exec {shlex.quote(REAL_MKTEMP)} -d "${{TMPDIR:-/tmp}}/tmp.XXXXXXXX"\n'
            "fi\n"
            f'exec {shlex.quote(REAL_MKTEMP)} "$@"\n'
        )
        mktemp_shim.chmod(0o755)
        return fixture

    def parse_bundle_version(self, name):
        result = install_flow.shell(
            install_flow.function("bundle_release_version") + "\n"
            f"bundle_release_version {shlex.quote(name)}",
            self.home,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def check_fix_forward(self, floor_name, retry_name):
        return install_flow.shell(
            "die() { printf '%s\\n' \"$@\" >&2; exit 1; }\n"
            + install_flow.function("bundle_release_version") + "\n"
            + install_flow.function("require_fix_forward_version") + "\n"
            + f"UPDATE_RETRY_FLOOR={shlex.quote('/versions/' + floor_name)}\n"
            + f"BUNDLE_DIR={shlex.quote('/versions/' + retry_name)}\n"
            + "require_fix_forward_version",
            self.home,
        )

    def test_bundle_release_version_extracts_valid_names_and_rejects_malformed(self):
        valid = [
            ("datacore-local-edition-0.1.105", "0.1.105"),
            (f"datacore-local-edition-{W2A_105_A}", "0.1.105"),
            ("datacore-local-edition-0.1.105-3f9a1c2d4e5b-20261219T015500Z", "0.1.105"),
            ("datacore-local-edition-0.1.105-aB12cD34", "0.1.105"),
            (f"datacore-local-edition-{W2A_105_A}-aB12cD34", "0.1.105"),
            ("datacore-local-edition-12.34.567-0123456789ab-20261220T000000Z", "12.34.567"),
        ]
        for name, expected in valid:
            with self.subTest(valid=name):
                self.assertEqual(self.parse_bundle_version(name), expected)

        invalid = [
            "",
            "other-0.1.105",
            "datacore-local-edition-0.1",
            "datacore-local-edition-0.1.105.1",
            "datacore-local-edition-0.1.105-rc1",
            "datacore-local-edition-0.1.105-Ab12Cd3",
            "datacore-local-edition-0.1.105-Ab12Cd345",
            "datacore-local-edition-0.1.105-C6998D5A612A-20261220T100921Z",
            "datacore-local-edition-0.1.105-c6998d5a612g-20261220T100921Z",
            "datacore-local-edition-0.1.105-c6998d5a612-20261220T100921Z",
            "datacore-local-edition-0.1.105-c6998d5a612a0-20261220T100921Z",
            "datacore-local-edition-0.1.105-c6998d5a612a-20261220T100921",
            "datacore-local-edition-0.1.105-c6998d5a612a-20261220t100921Z",
            "datacore-local-edition-0.1.105-c6998d5a612a",
            "datacore-local-edition-0.1.105-20261220T100921Z",
            "datacore-local-edition-0.1.105-Ab12Cd34-Ef56Gh78",
            f"datacore-local-edition-0.1.105-Ab12Cd34-{W2A_105_A.removeprefix('0.1.105-')}",
            f"datacore-local-edition-{W2A_105_A}-short",
            "versions/datacore-local-edition-0.1.105",
            "bad\ndatacore-local-edition-0.1.105",
        ]
        for name in invalid:
            with self.subTest(invalid=name):
                self.assertEqual(self.parse_bundle_version(name), "")

    def test_require_fix_forward_version_matrix(self):
        cases = [
            # W2a floor with W2a retries
            (f"datacore-local-edition-{W2A_105_A}", f"datacore-local-edition-{W2A_105_A}", True),
            (f"datacore-local-edition-{W2A_105_A}", f"datacore-local-edition-{W2A_105_B}", True),
            (f"datacore-local-edition-{W2A_105_B}", f"datacore-local-edition-{W2A_105_A}", True),
            (f"datacore-local-edition-{W2A_105_A}", f"datacore-local-edition-{W2A_106}", True),
            (f"datacore-local-edition-{W2A_105_A}", f"datacore-local-edition-{W2A_104}", False),
            # W2a + staged 8-char floor
            (f"datacore-local-edition-{W2A_105_A}-Ab12Cd34", f"datacore-local-edition-{W2A_105_B}", True),
            (f"datacore-local-edition-{W2A_105_A}-Ab12Cd34", f"datacore-local-edition-{W2A_106}", True),
            (f"datacore-local-edition-{W2A_105_A}-Ab12Cd34", f"datacore-local-edition-{W2A_104}", False),
            # Legacy bare and 8-character staged floors
            ("datacore-local-edition-0.1.105", "datacore-local-edition-0.1.105", True),
            ("datacore-local-edition-0.1.105", "datacore-local-edition-0.1.106", True),
            ("datacore-local-edition-0.1.105", "datacore-local-edition-0.1.104", False),
            ("datacore-local-edition-0.1.105-Ab12Cd34", "datacore-local-edition-0.1.105", True),
            ("datacore-local-edition-0.1.105-Ab12Cd34", "datacore-local-edition-0.1.106", True),
            ("datacore-local-edition-0.1.105-Ab12Cd34", "datacore-local-edition-0.1.104", False),
            # Cross-format bare <-> W2a
            ("datacore-local-edition-0.1.105-Ab12Cd34", f"datacore-local-edition-{W2A_105_A}", True),
            (f"datacore-local-edition-{W2A_105_A}", "datacore-local-edition-0.1.105", True),
            (f"datacore-local-edition-{W2A_105_A}", "datacore-local-edition-0.1.104", False),
            # Numeric semver ordering (not lexical)
            ("datacore-local-edition-0.1.9-c6998d5a612a-20261220T100921Z",
             "datacore-local-edition-0.1.10-3f9a1c2d4e5b-20261220T110000Z", True),
            ("datacore-local-edition-0.1.10-3f9a1c2d4e5b-20261220T110000Z",
             "datacore-local-edition-0.1.9-c6998d5a612a-20261220T100921Z", False),
            ("datacore-local-edition-0.1.105-c6998d5a612a-20261220T100921Z",
             "datacore-local-edition-0.2.0-3f9a1c2d4e5b-20261220T110000Z", True),
            # Malformed names fail closed
            ("datacore-local-edition-0.1.105-invalid", f"datacore-local-edition-{W2A_106}", False),
            (f"datacore-local-edition-{W2A_105_A}", "datacore-local-edition-0.1.106-invalid", False),
        ]
        for floor_name, retry_name, allowed in cases:
            with self.subTest(floor=floor_name, retry=retry_name):
                result = self.check_fix_forward(floor_name, retry_name)
                if allowed:
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("[update_requires_fix_forward]", result.stderr)

    def test_require_startup_gate_reports_plain_release_tag_for_w2a_bundle(self):
        for name, expected_tag in (
            (f"datacore-local-edition-{W2A_105_A}", "v0.1.105"),
            ("datacore-local-edition-0.1.79", "v0.1.79"),
        ):
            with self.subTest(bundle=name):
                result = install_flow.shell(
                    "die() { printf '%s\\n' \"$@\" >&2; exit 1; }\n"
                    + install_flow.function("bundle_release_version") + "\n"
                    + install_flow.function("require_startup_gate") + "\n"
                    + "TARGET_SUPPORTS_STARTUP_GATE=0\n"
                    + f"BUNDLE_DIR={shlex.quote('/versions/' + name)}\n"
                    + "require_startup_gate",
                    self.home,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"Cannot install {name}:", result.stderr)
                self.assertIn(f"matching release tag ({expected_tag})", result.stderr)

    def test_w2a_same_version_retry_passes_after_candidate_started_failure(self):
        # Retry with a different build id of the same release version.
        fixture = self.prepare_upgrade_isolated(previous_version=W2A_104, candidate_version=W2A_105_A)
        root, previous, target, data, executable = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, install_flow.BLOCKING), fixture)
        original = archive.read_bytes()
        (data / "postgres/ledger").write_text("008 plus acknowledged writes\n")

        same_version_new_build = target.with_name(f"datacore-local-edition-{W2A_105_B}")
        target.rename(same_version_new_build)
        retried = self.run_transactional_startup(
            (root, previous, same_version_new_build, data, executable), install_flow.MISSING_CLI,
        )
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        expected_dir = (root / "versions" / same_version_new_build.name).resolve()
        self.assertEqual((root / "current").resolve(), expected_dir)
        self.assertEqual((data / ".last-good-bundle").read_text().strip(), str(expected_dir))
        self.assertEqual((data / "postgres/ledger").read_text(), "008 plus acknowledged writes\n")
        self.assertEqual(list((root / "backups").glob("pre-update-*/backup.tar.gz")), [archive])
        self.assertEqual(archive.read_bytes(), original)
        self.assertFalse((root / ".pre-update-backup").exists())

    def test_w2a_reinstall_collision_floor_allows_subsequent_same_version_retry(self):
        # Retrying the exact same W2a bundle twice produces a W2a + 8-char staged directory floor.
        fixture = self.prepare_upgrade_isolated(previous_version="0.1.104", candidate_version=W2A_105_A)
        root, previous, target, data, executable = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, install_flow.BLOCKING), fixture)

        second_failure = self.run_transactional_startup(fixture, install_flow.BLOCKING)
        self.assert_failure_hold(second_failure, fixture)
        staged_floor = (root / ".pre-update-backup").read_text().splitlines()[2]
        self.assertRegex(
            Path(staged_floor).name,
            rf"^{re.escape(target.name)}-[A-Za-z0-9]{{8}}$",
        )

        # Older W2a bundle must still be refused against the W2a+staged floor.
        older = target.with_name(f"datacore-local-edition-{W2A_104}")
        target.rename(older)
        refused = self.run_transactional_startup((root, previous, older, data, executable), install_flow.MISSING_CLI)
        self.assert_failure_hold(refused, fixture)
        self.assertIn("[update_requires_fix_forward]", refused.stderr)

        # Same-version W2a retry passes against the W2a+staged floor.
        same_version = older.with_name(f"datacore-local-edition-{W2A_105_B}")
        older.rename(same_version)
        retried = self.run_transactional_startup(
            (root, previous, same_version, data, executable), install_flow.MISSING_CLI,
        )
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        expected_dir = (root / "versions" / same_version.name).resolve()
        self.assertEqual((root / "current").resolve(), expected_dir)
        self.assertEqual((data / ".last-good-bundle").read_text().strip(), str(expected_dir))
        self.assertEqual(list((root / "backups").glob("pre-update-*/backup.tar.gz")), [archive])
        self.assertFalse((root / ".pre-update-backup").exists())

    def test_w2a_newer_version_retry_passes_after_candidate_started_failure(self):
        fixture = self.prepare_upgrade_isolated(previous_version="0.1.104", candidate_version=W2A_105_A)
        root, previous, target, data, executable = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, install_flow.BLOCKING), fixture)

        newer = target.with_name(f"datacore-local-edition-{W2A_106}")
        target.rename(newer)
        retried = self.run_transactional_startup((root, previous, newer, data, executable), install_flow.MISSING_CLI)
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        expected_dir = (root / "versions" / newer.name).resolve()
        self.assertEqual((root / "current").resolve(), expected_dir)
        self.assertEqual((data / ".last-good-bundle").read_text().strip(), str(expected_dir))
        self.assertEqual(list((root / "backups").glob("pre-update-*/backup.tar.gz")), [archive])
        self.assertFalse((root / ".pre-update-backup").exists())

    def test_w2a_older_version_retry_is_refused_with_update_requires_fix_forward(self):
        fixture = self.prepare_upgrade_isolated(previous_version="0.1.104", candidate_version=W2A_105_A)
        root, previous, target, data, executable = fixture
        self.assert_failure_hold(self.run_transactional_startup(fixture, install_flow.BLOCKING), fixture)

        older = target.with_name(f"datacore-local-edition-{W2A_104}")
        target.rename(older)
        refused = self.run_transactional_startup((root, previous, older, data, executable), install_flow.MISSING_CLI)
        self.assert_failure_hold(refused, fixture)
        self.assertIn("[update_requires_fix_forward]", refused.stderr)
        self.assertEqual((self.home / "calls").read_text().count("candidate start and migrate"), 1)

    def test_legacy_bare_and_8char_staged_retries_keep_existing_behavior(self):
        fixture = self.prepare_upgrade_isolated(previous_version="0.1.104", candidate_version="0.1.105")
        root, previous, target, data, executable = fixture
        archive = self.assert_failure_hold(self.run_transactional_startup(fixture, install_flow.BLOCKING), fixture)

        # Older bare release refused against bare floor.
        older = target.with_name("datacore-local-edition-0.1.104")
        target.rename(older)
        refused = self.run_transactional_startup((root, previous, older, data, executable), install_flow.MISSING_CLI)
        self.assert_failure_hold(refused, fixture)
        self.assertIn("[update_requires_fix_forward]", refused.stderr)

        # Second failed attempt of bare 0.1.105 creates an 8-character staged reinstall floor.
        same = older.with_name("datacore-local-edition-0.1.105")
        older.rename(same)
        second_failure = self.run_transactional_startup(
            (root, previous, same, data, executable), install_flow.BLOCKING,
        )
        self.assert_failure_hold(second_failure, fixture)
        staged_floor = (root / ".pre-update-backup").read_text().splitlines()[2]
        self.assertRegex(Path(staged_floor).name, r"^datacore-local-edition-0\.1\.105-[A-Za-z0-9]{8}$")

        # Older bare release is still refused against the 8-character staged floor.
        same.rename(older)
        refused_staged = self.run_transactional_startup(
            (root, previous, older, data, executable), install_flow.MISSING_CLI,
        )
        self.assert_failure_hold(refused_staged, fixture)
        self.assertIn("[update_requires_fix_forward]", refused_staged.stderr)

        # Same bare release succeeds against the 8-character staged floor.
        older.rename(same)
        retried = self.run_transactional_startup(
            (root, previous, same, data, executable), install_flow.MISSING_CLI,
        )
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertRegex((root / "current").resolve().name, r"^datacore-local-edition-0\.1\.105-[A-Za-z0-9]{8}$")
        self.assertEqual(list((root / "backups").glob("pre-update-*/backup.tar.gz")), [archive])
        self.assertFalse((root / ".pre-update-backup").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
