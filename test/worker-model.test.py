#!/usr/bin/env python3
"""Exercise `datacore worker model add|remove|list` through the shipped shell.

Everything runs against disposable files under $TMPDIR. The bundle's settings reader is replaced by
a stub that follows the reader contract the installer relies on (`--json`, status loaded/absent/
invalid, additions list), so these tests prove what the installer does with the reader's verdict,
not what the real reader accepts.
"""
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("worker_state_fixture", HERE / "worker-state.test.py")
state = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(state)

FAMILY = "codex-worker"
ALIAS = "custom-one"
STUB_READER = r"""
const fs = require("node:fs");
const { join } = require("node:path");
if (process.argv.slice(2).join(" ") !== "--json" ||
    !fs.existsSync(join(process.env.DATACORE_LOCAL_BUNDLE_DIR, "support/worker-models.js"))) {
  throw new Error("worker model settings reader received the wrong arguments");
}
const path = process.env.DATACORE_WORKER_MODELS_PATH || join(process.env.DATACORE_HOME, "worker-models.json");
if (process.env.STUB_READER_LOG) fs.appendFileSync(process.env.STUB_READER_LOG, path + "\n");
const report = { status: "absent", path, additions: [], ignored: [] };
const invalid = (error) => { report.status = "invalid"; report.error = error; report.additions = []; process.exitCode = 1; };
if (fs.existsSync(path)) {
  const doc = JSON.parse(fs.readFileSync(path, "utf8"));
  report.status = "loaded";
  const seen = new Set();
  for (const e of doc.models) {
    const name = `${e.family}@${e.alias}`;
    if (fs.statSync(path).mode & 0o022) invalid(`Worker model settings file ${path} is group- or world-writable.`);
    else if (seen.has(name)) invalid(`${name} is listed twice.`);
    else if (e.effort !== undefined && !["low", "medium", "high"].includes(e.effort)) invalid(`${name}: effort '${e.effort}' is not one of low, medium, high.`);
    else if (e.model === "reject-me") invalid(`${name}: the model 'reject-me' is not available.`);
    seen.add(name);
    if (report.status === "invalid") break;
    report.additions.push({ family: e.family, alias: e.alias, model: e.model, effort: e.effort, secret: "must-not-print" });
  }
}
console.log(JSON.stringify(report));
"""


def modes(path):
    return stat.S_IMODE(path.stat().st_mode)


class WorkerModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="datacore-worker-model-test-")
        self.addCleanup(self.temp.cleanup)
        self.f = state.Fixture(Path(self.temp.name))
        self.f.version("current")
        self.settings = self.f.data / "worker-models.json"
        self.reader = self.f.current / "support" / "worker-models.js"
        self.reader.write_text(STUB_READER)
        self.log = Path(self.temp.name) / "reader-paths.txt"
        os.environ["STUB_READER_LOG"] = str(self.log)
        self.addCleanup(os.environ.pop, "STUB_READER_LOG", None)
        self.f.data.mkdir(parents=True, exist_ok=True)

    def model(self, *args, success=True):
        return self.f.run("model", *args, success=success)

    def write_settings(self, models, mode=0o600):
        self.settings.write_text(json.dumps({"version": 1, "models": models}))
        self.settings.chmod(mode)

    def stray_files(self):
        return [p.name for p in self.f.data.iterdir() if ".tmp" in p.name]

    def assert_refused(self, result, *needles):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        for needle in needles:
            self.assertIn(needle, result.stderr)
        self.assertEqual(self.stray_files(), [])

    def test_add_writes_a_private_file_validated_before_it_is_in_place(self):
        out = self.model("add", FAMILY, ALIAS, "--model", "vendor-model-9", "--effort", "high")
        self.assertIn(f"datacore worker add {FAMILY}@{ALIAS}", out.stdout)
        self.assertEqual(modes(self.settings), 0o600)
        doc = json.loads(self.settings.read_text())
        self.assertEqual(doc["models"], [{"family": FAMILY, "alias": ALIAS, "model": "vendor-model-9", "effort": "high"}])
        self.assertEqual(self.stray_files(), [])
        # The reader judged a candidate beside the real file, never the real file itself.
        asked = self.log.read_text().split()
        self.assertTrue(asked and all(p != str(self.settings) and p.startswith(str(self.settings) + ".tmp-") for p in asked), asked)
        # Adding did not enable anything.
        self.assertNotIn(f"{FAMILY}@{ALIAS}", self.f.ids())

    def test_add_narrows_a_looser_existing_file_to_600_and_keeps_other_entries(self):
        self.write_settings([{"family": "codex-review", "alias": "older", "model": "m-old"}], mode=0o640)
        self.model("add", FAMILY, ALIAS, "--model", "m-new")
        self.assertEqual(modes(self.settings), 0o600)
        names = [(e["family"], e["alias"]) for e in json.loads(self.settings.read_text())["models"]]
        self.assertEqual(names, [("codex-review", "older"), (FAMILY, ALIAS)])

    def test_list_shows_family_alias_model_and_effort_and_never_a_secret(self):
        self.write_settings([{"family": FAMILY, "alias": ALIAS, "model": "vendor-model-9", "effort": "low"},
                             {"family": "codex-review", "alias": "plain", "model": "m-2"}])
        out = self.model("list").stdout
        for word in ("FAMILY", "ALIAS", "MODEL", "EFFORT", FAMILY, ALIAS, "vendor-model-9", "low", "codex-review", "plain", "m-2"):
            self.assertIn(word, out)
        self.assertNotIn("must-not-print", out)

    def test_list_with_no_file_says_so(self):
        out = self.model("list")
        self.assertIn("No model aliases configured", out.stdout)

    def test_remove_deletes_one_alias_atomically(self):
        self.write_settings([{"family": FAMILY, "alias": ALIAS, "model": "m"},
                             {"family": "codex-review", "alias": "keep", "model": "m2"}])
        self.model("remove", FAMILY, ALIAS)
        self.assertEqual(modes(self.settings), 0o600)
        names = [(e["family"], e["alias"]) for e in json.loads(self.settings.read_text())["models"]]
        self.assertEqual(names, [("codex-review", "keep")])
        self.assertEqual(self.stray_files(), [])

    def test_each_refusal_leaves_the_old_file_byte_identical(self):
        self.write_settings([{"family": FAMILY, "alias": ALIAS, "model": "m"}])
        before = self.settings.read_bytes()
        cases = [
            (("add", "no-such-family", "x1", "--model", "m"), "not a worker family this bundle knows"),
            (("add", FAMILY, "default", "--model", "m"), "already a built-in model alias"),
            (("add", FAMILY, ALIAS, "--model", "m2"), "already configured"),
            (("add", FAMILY, "other", "--model", "m", "--effort", "bogus"), "effort 'bogus'"),
            (("add", FAMILY, "other", "--model", "reject-me"), "not available"),
            (("add", FAMILY, "other"), "Missing --model"),
            (("add", FAMILY, "bad@alias", "--model", "m"), "not a usable alias"),
            (("add", FAMILY, "other", "--model", "m", "--bogus"), "Unknown option"),
            (("remove", FAMILY, "never-added"), "not a configured model alias"),
        ]
        for args, needle in cases:
            with self.subTest(args=args):
                self.assert_refused(self.model(*args, success=False), needle)
                self.assertEqual(self.settings.read_bytes(), before)
                self.assertEqual(modes(self.settings), 0o600)

    def test_refused_first_add_creates_no_file(self):
        self.assert_refused(self.model("add", FAMILY, "other", "--model", "m", "--effort", "bogus", success=False), "effort 'bogus'")
        self.assertFalse(self.settings.exists())

    def test_unreadable_existing_file_is_never_overwritten(self):
        self.settings.write_text("{not json")
        self.settings.chmod(0o600)
        self.assert_refused(self.model("add", FAMILY, ALIAS, "--model", "m", success=False), "not a valid settings file")
        self.assertEqual(self.settings.read_text(), "{not json")

    def test_remove_of_an_enabled_alias_is_refused_with_a_hint(self):
        self.model("add", FAMILY, ALIAS, "--model", "m")
        self.f.run("add", f"{FAMILY}@{ALIAS}")
        self.assertIn(f"{FAMILY}@{ALIAS}", self.f.ids())
        before = self.settings.read_bytes()
        result = self.model("remove", FAMILY, ALIAS, success=False)
        self.assert_refused(result, "is enabled", f"datacore worker remove {FAMILY}@{ALIAS}")
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertIn(f"{FAMILY}@{ALIAS}", self.f.ids())
        # After the explicit disable, remove goes through.
        self.f.run("remove", f"{FAMILY}@{ALIAS}")
        self.model("remove", FAMILY, ALIAS)
        self.assertEqual(json.loads(self.settings.read_text())["models"], [])

    def test_missing_reader_is_a_clear_error_and_writes_nothing(self):
        self.reader.unlink()
        for args in (("add", FAMILY, ALIAS, "--model", "m"), ("list",)):
            with self.subTest(args=args):
                self.assert_refused(self.model(*args, success=False), "no worker model settings reader")
                self.assertFalse(self.settings.exists())
        self.write_settings([{"family": FAMILY, "alias": ALIAS, "model": "m"}])
        before = self.settings.read_bytes()
        self.assert_refused(self.model("remove", FAMILY, ALIAS, success=False), "no worker model settings reader")
        self.assertEqual(self.settings.read_bytes(), before)

    def test_enable_runs_the_normal_add_path_for_exactly_one_name(self):
        out = self.model("add", FAMILY, ALIAS, "--model", "m", "--enable")
        self.assertIn("enabled 1 worker(s)", out.stdout)
        self.assertNotIn("Enable it:", out.stdout)
        self.assertIn(f"{FAMILY}@{ALIAS}", self.f.ids())
        self.assertEqual(self.f.mint_log.read_text().split(), [f"{FAMILY}@{ALIAS}"])
        self.assertEqual(self.f.choices()["selected"].get(FAMILY), f"{FAMILY}@{ALIAS}")

    def test_refused_add_with_enable_enables_nothing(self):
        before = (self.f.ids(), self.f.registry.read_bytes(), self.f.mirror.read_bytes())
        self.assert_refused(self.model("add", FAMILY, ALIAS, "--model", "m", "--effort", "bogus", "--enable", success=False), "effort 'bogus'")
        self.assertEqual((self.f.ids(), self.f.registry.read_bytes(), self.f.mirror.read_bytes()), before)
        self.assertFalse(self.f.mint_log.exists())
        self.assertFalse(self.f.state.exists())

    def test_usage_errors(self):
        for args in ((), ("frobnicate",), ("remove", FAMILY), ("list", "extra")):
            with self.subTest(args=args):
                result = self.model(*args, success=False)
                self.assertEqual(result.returncode, 2)
                self.assertIn("Usage: datacore worker model", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
