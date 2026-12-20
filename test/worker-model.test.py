#!/usr/bin/env python3
"""Test `datacore worker model` in a disposable install under TMPDIR."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("worker_state_fixture", HERE / "worker-state.test.py")
state = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(state)

FAMILY = "codex-worker"
ALIAS = "custom-one"

# The v0.1.105 file and report schema for the fixture's Codex worker and reviewer.
# The catalogue and role policy belong to the real bundle, which the installer invokes unchanged.
STUB_READER = r"""
const fs = require("node:fs");
const { isAbsolute, join } = require("node:path");
if (process.argv.slice(2).join(" ") !== "--json") throw new Error("expected --json");
const bundle = process.env.DATACORE_LOCAL_BUNDLE_DIR;
const savedEnv = join(bundle, ".env");
const saved = fs.existsSync(savedEnv)
  ? fs.readFileSync(savedEnv, "utf8").match(/^DATACORE_WORKER_MODELS_PATH=(.*)$/m)?.[1]
  : undefined;
const configured = process.env.DATACORE_WORKER_MODELS_PATH;
const path = saved || (configured && process.env.STUB_READER_STAGE_PATH) ||
  configured || join(process.env.DATACORE_HOME, "worker-models.json");
const report = { status: "absent", path, additions: [], ignored: [] };

const marker = process.env.STUB_READER_PAUSE;
if (marker && configured) {
  fs.writeFileSync(marker, path);
  const deadline = Date.now() + 10_000;
  while (!fs.existsSync(marker + ".release")) {
    if (Date.now() >= deadline) throw new Error("timed out waiting for the test to release validation");
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 20);
  }
}

function checkKeys(value, keys) {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("expected an object");
  const unknown = Object.keys(value).find((key) => !keys.includes(key));
  if (unknown !== undefined) throw new Error("unknown key " + JSON.stringify(unknown));
}
try {
  if (!isAbsolute(path)) throw new Error("the settings path must be absolute");
  const stats = fs.lstatSync(path, { throwIfNoEntry: false });
  if (process.env.STUB_READER_LOG) {
    fs.appendFileSync(process.env.STUB_READER_LOG, JSON.stringify({
      path, mode: stats && (stats.mode & 0o777),
    }) + "\n");
  }
  if (stats) {
    if (!stats.isFile() || stats.uid !== process.getuid()) throw new Error("expected a regular, user-owned file");
    if (stats.mode & 0o022) throw new Error("the settings file is group- or world-writable");
    if (stats.size > 64 * 1024) throw new Error("the settings file exceeds the size limit");
    let doc;
    try { doc = JSON.parse(fs.readFileSync(path, "utf8")); }
    catch { throw new Error("it is not valid JSON"); }
    checkKeys(doc, ["version", "models"]);
    if (doc.version !== 1 || !Array.isArray(doc.models) || doc.models.length > 64) {
      throw new Error("expected version 1 and up to 64 models");
    }
    const seen = new Set();
    for (const entry of doc.models) {
      checkKeys(entry, ["family", "alias", "effort"]);
      const { family, alias, effort } = entry;
      if (!["codex-worker", "codex-review"].includes(family)) throw new Error("unknown fixture family");
      if (typeof alias !== "string" || alias.length > 64 || !/^[a-z0-9]+(?:[.-][a-z0-9]+)*$/.test(alias)) {
        throw new Error("not an allowed model alias");
      }
      if (effort !== undefined && !["low", "medium", "high", "xhigh", "max", "ultra"].includes(effort)) {
        throw new Error("effort " + JSON.stringify(effort) + " is not allowed");
      }
      const name = family + "@" + alias;
      if (seen.has(name)) throw new Error("duplicate " + name);
      seen.add(name);
      (["default", "alternate"].includes(alias) ? report.ignored : report.additions).push(entry);
    }
    report.status = "loaded";
  }
} catch (error) {
  Object.assign(report, { status: "invalid", error: error.message, additions: [], ignored: [] });
  process.exitCode = 1;
}
console.log(JSON.stringify(report));
"""


def modes(path):
    return stat.S_IMODE(path.stat().st_mode)


@unittest.skipUnless(state.NODE, "Node is required as the isolated Bun-compatible runner")
class WorkerModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="datacore-worker-model-test-")
        self.addCleanup(self.temp.cleanup)
        self.f = state.Fixture(Path(self.temp.name))
        self.f.version("current")
        self.cli = self.f.bin / "datacore"
        shutil.copyfile(HERE.parent / "datacore", self.cli)
        lib = self.f.bin / "lib"
        lib.mkdir()
        shutil.copyfile(state.SCRIPT, lib / "worker.sh")
        # Exercise the macOS dispatcher. Model edits must succeed with Colima unavailable.
        (lib / "colima.sh").write_text(
            'read_colima_bundle_project() { echo "unexpected Colima invocation" >&2; return 1; }\n'
        )
        uname = self.f.bin / "uname"
        uname.write_text("#!/bin/sh\nprintf 'Darwin\\n'\n")
        uname.chmod(0o755)
        self.settings = self.f.data / "worker-models.json"
        self.reader = self.f.current / "support" / "worker-models.js"
        self.reader.write_text(STUB_READER)
        self.log = self.f.root / "reader-paths.jsonl"

    def model(self, *args, success=True, **overrides):
        env = {**self.f.environment(), "STUB_READER_LOG": str(self.log), **overrides}
        result = subprocess.run(
            ["/bin/sh", str(self.cli), "worker", "model", *args],
            env=env, text=True, capture_output=True, timeout=15,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def write_settings(self, models, mode=0o600, path=None):
        path = self.settings if path is None else path
        state.save(path, {"version": 1, "models": models})
        path.chmod(mode)

    def assert_no_staged_files(self):
        self.assertEqual(list(self.f.root.rglob("*.tmp-*")), [])

    def assert_refused(self, result, *needles):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        for needle in needles:
            self.assertIn(needle, result.stderr)
        self.assert_no_staged_files()

    def test_add_writes_a_private_file_validated_before_installing_it(self):
        before = self.f.snapshot()
        out = self.model("add", FAMILY, ALIAS, "--effort", "ultra")
        self.assertIn(f"datacore worker add {FAMILY}@{ALIAS}", out.stdout)
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.settings.read_text()), {
            "version": 1, "models": [{"family": FAMILY, "alias": ALIAS, "effort": "ultra"}],
        })
        active, staged = map(json.loads, self.log.read_text().splitlines())
        self.assertEqual(active, {"path": str(self.settings)})
        candidate = Path(staged["path"])
        self.assertNotEqual(candidate, self.settings)
        self.assertEqual(candidate.parent.parent, self.settings.parent)
        self.assertEqual(staged["mode"], 0o600)
        self.assert_no_staged_files()
        self.assertEqual(self.f.snapshot(), before)
        self.assertFalse(self.f.mint_log.exists())

    def test_add_narrows_existing_mode_and_keeps_other_entries(self):
        older = {"family": "codex-review", "alias": "older"}
        built_in = {"family": FAMILY, "alias": "alternate"}
        self.write_settings([older, built_in], mode=0o640)
        self.model("add", FAMILY, ALIAS)
        self.assertEqual(modes(self.settings), 0o600)
        self.assertCountEqual(json.loads(self.settings.read_text())["models"],
                              [older, built_in, {"family": FAMILY, "alias": ALIAS}])

    def test_list_shows_family_alias_and_effort(self):
        self.write_settings([{"family": FAMILY, "alias": ALIAS, "effort": "low"},
                             {"family": "codex-review", "alias": "plain"}])
        _, *rows = self.model("list").stdout.splitlines()
        self.assertEqual([line.split() for line in rows], [
            ["FAMILY", "ALIAS", "EFFORT"], [FAMILY, ALIAS, "low"], ["codex-review", "plain", "-"],
        ])

    def test_list_with_no_file_says_so(self):
        self.assertIn("No model aliases configured", self.model("list").stdout)

    def test_remove_atomically_keeps_other_aliases(self):
        other = {"family": "codex-review", "alias": "keep"}
        self.write_settings([{"family": FAMILY, "alias": ALIAS}, other], mode=0o640)
        old_inode = self.settings.stat().st_ino
        self.model("remove", FAMILY, ALIAS)
        self.assertEqual(json.loads(self.settings.read_text())["models"], [other])
        self.assertNotEqual(self.settings.stat().st_ino, old_inode)
        self.assertEqual(modes(self.settings), 0o600)
        self.assert_no_staged_files()

    def test_saved_path_takes_priority_for_add_list_and_remove(self):
        saved = self.f.root / "custom data" / "saved models.json"
        override = self.f.root / "other models.json"
        (self.f.current / ".env").write_text(f"DATACORE_WORKER_MODELS_PATH={saved}\n")
        env = {"DATACORE_WORKER_MODELS_PATH": str(override)}
        self.model("add", FAMILY, ALIAS, **env)
        self.assertIn(f"Model aliases from {saved}", self.model("list", **env).stdout)
        self.assertEqual(json.loads(saved.read_text())["models"], [{"family": FAMILY, "alias": ALIAS}])
        self.model("remove", FAMILY, ALIAS, **env)
        self.assertEqual(json.loads(saved.read_text())["models"], [])
        self.assertFalse(override.exists())
        self.assertFalse(self.settings.exists())

    def test_environment_path_overrides_default(self):
        override = self.f.root / "other models.json"
        env = {"DATACORE_WORKER_MODELS_PATH": str(override)}
        self.model("add", FAMILY, ALIAS, **env)
        self.assertIn(f"Model aliases from {override}", self.model("list", **env).stdout)
        self.assertFalse(self.settings.exists())

    def test_validation_of_a_different_path_is_refused_for_both_mutations(self):
        other = self.f.root / "other models.json"
        self.write_settings([{"family": FAMILY, "alias": ALIAS}])
        before = self.settings.read_bytes()
        # Each change would appear to have taken effect if we believed the other file's report.
        for op, alias, other_models in (
            ("add", "new-model", [{"family": FAMILY, "alias": "new-model"}]),
            ("remove", ALIAS, []),
        ):
            with self.subTest(op=op):
                self.write_settings(other_models, path=other)
                result = self.model(op, FAMILY, alias, success=False, STUB_READER_STAGE_PATH=str(other))
                self.assert_refused(result, "did not validate the staged settings file")
                self.assertEqual(self.settings.read_bytes(), before)

    def test_overlapping_adds_use_install_lock_and_list_remains_unlocked(self):
        marker = self.f.root / "validating"
        release = marker.with_suffix(".release")
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.model, "add", FAMILY, ALIAS, STUB_READER_PAUSE=str(marker))
            try:
                deadline = time.monotonic() + 5
                while not marker.exists() and not first.done() and time.monotonic() < deadline:
                    time.sleep(0.02)
                if first.done():
                    first.result()
                self.assertTrue(marker.exists(), "the first add did not reach candidate validation")
                self.assertTrue((self.f.root / ".install-lock").is_dir())
                for op, alias in (("add", "another"), ("remove", ALIAS)):
                    overlap = self.model(op, FAMILY, alias, success=False)
                    self.assertNotEqual(overlap.returncode, 0, overlap.stdout)
                    self.assertIn("[install_busy]", overlap.stderr)
                self.assertIn("No model aliases configured", self.model("list").stdout)
                self.assertFalse(self.settings.exists())
            finally:
                release.touch()
            first.result()
        self.model("add", FAMILY, "another")
        self.assertEqual([entry["alias"] for entry in json.loads(self.settings.read_text())["models"]],
                         [ALIAS, "another"])
        self.assert_no_staged_files()

    def test_each_refusal_leaves_the_old_file_byte_identical(self):
        self.write_settings([{"family": FAMILY, "alias": ALIAS}])
        before = self.settings.read_bytes()
        cases = [
            (("add", "no-such-family", "x1"), "not a worker family this bundle knows"),
            (("add", FAMILY, "default"), "already a built-in model alias"),
            (("add", FAMILY, ALIAS), "already configured"),
            (("add", FAMILY, "other", "--effort", "bogus"), 'effort "bogus"'),
            (("add", FAMILY, "bad@alias"), "not an allowed model alias"),
            (("add", FAMILY, "other", "--model", "m"), "Unknown option"),
            (("add", FAMILY, "other", "--model=m"), "Unknown option"),
            (("add", FAMILY, "other", "--enable"), "Unknown option"),
            (("add", FAMILY, "other", "--effort="), "--effort needs a value"),
            (("remove", FAMILY, "never-added"), "not a configured model alias"),
        ]
        for args, needle in cases:
            with self.subTest(args=args):
                self.assert_refused(self.model(*args, success=False), needle)
                self.assertEqual(self.settings.read_bytes(), before)
                self.assertEqual(modes(self.settings), 0o600)

    def test_refused_first_add_creates_no_file(self):
        out = self.model("add", FAMILY, "other", "--effort=bogus", success=False)
        self.assert_refused(out, 'effort "bogus"')
        self.assertFalse(self.settings.exists())

    def test_unreadable_existing_file_is_never_overwritten(self):
        self.settings.write_text("{not json")
        self.settings.chmod(0o600)
        self.assert_refused(self.model("add", FAMILY, ALIAS, success=False), "not valid JSON")
        self.assertEqual(self.settings.read_text(), "{not json")

    def test_unknown_key_in_existing_settings_is_refused(self):
        self.write_settings([{"family": FAMILY, "alias": ALIAS, "model": "old-format"}])
        before = self.settings.read_bytes()
        for args in (("list",), ("add", FAMILY, "another"), ("remove", FAMILY, ALIAS)):
            with self.subTest(args=args):
                self.assert_refused(self.model(*args, success=False), 'unknown key "model"')
                self.assertEqual(self.settings.read_bytes(), before)

    def test_remove_of_an_enabled_alias_is_refused_with_a_hint(self):
        self.model("add", FAMILY, ALIAS)
        self.f.run("add", f"{FAMILY}@{ALIAS}")
        self.assertIn(f"{FAMILY}@{ALIAS}", self.f.ids())
        before = self.settings.read_bytes()
        result = self.model("remove", FAMILY, ALIAS, success=False)
        self.assert_refused(result, "is enabled", f"datacore worker remove {FAMILY}@{ALIAS}")
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertIn(f"{FAMILY}@{ALIAS}", self.f.ids())
        self.f.run("remove", f"{FAMILY}@{ALIAS}")
        self.model("remove", FAMILY, ALIAS)
        self.assertEqual(json.loads(self.settings.read_text())["models"], [])

    def test_missing_reader_is_a_clear_error_and_writes_nothing(self):
        self.reader.unlink()
        for args in (("add", FAMILY, ALIAS), ("list",)):
            with self.subTest(args=args):
                self.assert_refused(self.model(*args, success=False), "no worker model settings reader")
                self.assertFalse(self.settings.exists())
        self.write_settings([{"family": FAMILY, "alias": ALIAS}])
        before = self.settings.read_bytes()
        self.assert_refused(self.model("remove", FAMILY, ALIAS, success=False), "no worker model settings reader")
        self.assertEqual(self.settings.read_bytes(), before)

    def test_usage_errors(self):
        for args in ((), ("frobnicate",), ("remove", FAMILY), ("list", "extra")):
            with self.subTest(args=args):
                result = self.model(*args, success=False)
                self.assertEqual(result.returncode, 2)
                self.assertIn("Usage: datacore worker model", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
