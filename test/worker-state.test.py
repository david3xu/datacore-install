#!/usr/bin/env python3
"""Exercise worker choices through the shipped shell using disposable files and fake CLIs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "lib" / "worker.sh"
NODE = shutil.which("node")
FAMILIES = [
    ("codex-worker", "codex", ["default", "alternate"], True, ["implementation", "rework"]),
    ("codex-review", "codex", ["default", "alternate"], True, ["review"]),
    ("muse-worker", "muse", ["default", "alternate"], False, ["implementation", "rework"]),
    ("muse-review", "muse", ["default", "alternate"], False, ["review"]),
]


def worker(family, cli, alias, phases):
    return {"agent_id": f"{family}@{alias}", "cli": cli, "model_alias": alias,
            "phases": phases, "token": f"fixture-{family}-{alias}"}


DEFAULT = [worker(f, c, a[0], p) for f, c, a, default, p in FAMILIES if default]
OPT_IN = [worker(f, c, a[0], p) for f, c, a, default, p in FAMILIES if not default]
ALT = worker("muse-worker", "muse", "alternate", ["implementation", "rework"])


def save(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def config():
    # Match the minified bundle's family shape, with opt-in records immediately before defaults.
    # The extractor must never borrow the next family's default-profile flag or model alias.
    blocks = []
    for i, (family, cli, aliases, default, phases) in enumerate(sorted(FAMILIES, key=lambda f: f[3])):
        blocks.append(f'var M{i}={json.dumps(aliases, separators=(",", ":"))};' +
                      f'var F{i}={{agentFamily:"{family}",cli:"{cli}",modelAliases:M{i},' +
                      f'defaultModelAlias:"{aliases[0]}",inDefaultProfile:{str(default).lower()},' +
                      'phases:' + json.dumps(phases, separators=(",", ":")) + '};')
    return "\n".join(blocks)


class Fixture:
    def __init__(self, root):
        self.root = root
        self.home = root / "home"
        self.data = root / "data"
        self.state = self.data / "worker-state.json"
        self.transition = self.data / "worker-transition.json"
        self.mirror = self.data / "runtime" / "worker-registry.json"
        self.executors = self.data / "coordinator" / "executors.json"
        self.bin = root / "bin"
        self.bin.mkdir()
        self.home.mkdir()
        (root / "tmp").mkdir()
        (self.bin / "bun").symlink_to(NODE)
        docker = self.bin / "docker"
        self.mint_log = root / "minted-identities.txt"
        docker.write_text(f'#!{sys.executable}\n' + """import json, os, pathlib, sys
if "agent-create" in sys.argv:
    agent = sys.argv[sys.argv.index("--agent-id") + 1]
    log = pathlib.Path(os.environ["WORKER_TEST_MINT_LOG"])
    old = log.read_text().splitlines() if log.exists() else []
    log.write_text("\\n".join(old + [agent]) + "\\n")
    print(json.dumps({"token": "fixture-minted-" + agent + "-" + str(len(old) + 1)}))
else:
    print("fixture compose")
""")
        docker.chmod(0o755)
        self.set_clis("codex", "muse")

    def set_clis(self, *clis):
        for cli in ("codex", "muse"):
            path = self.bin / cli
            path.unlink(missing_ok=True)
            if cli in clis:
                path.write_text("#!/bin/sh\nexit 0\n")
                path.chmod(0o755)

    def version(self, name, workers=None):
        self.current = self.root / "versions" / name
        self.current.mkdir(parents=True)
        (self.current / "support").mkdir()
        (self.current / "support" / "install-config.js").write_text(config())
        link = self.root / "current"
        link.unlink(missing_ok=True)
        link.symlink_to(self.current, target_is_directory=True)
        self.registry = self.current / "generated" / "azure-worker-registry.json"
        self.catalogue = self.current / "generated" / "azure-worker-catalogue.json"
        save(self.registry, {"workers": DEFAULT if workers is None else workers})
        # Recreate the bundle-installer boundary: the new bundle replaces the live mirror.
        save(self.mirror, json.loads(self.registry.read_text()))

    def environment(self):
        env = {key: val for key, val in os.environ.items() if not key.startswith(("DATACORE_", "DC_"))}
        env.update(HOME=str(self.home), TMPDIR=str(self.root / "tmp"),
                   PATH=str(self.bin) + ":/usr/bin:/bin:/usr/sbin:/sbin",
                   DATACORE_INSTALL_ROOT=str(self.root), DATACORE_HOME=str(self.data),
                   WORKER_TEST_MINT_LOG=str(self.mint_log))
        return env

    def run(self, *args, success=True):
        result = subprocess.run(["/bin/sh", str(SCRIPT), *args], env=self.environment(), text=True,
                                capture_output=True, timeout=15)
        if success and result.returncode != 0:
            raise AssertionError(result.stdout + result.stderr)
        return result

    def entries(self):
        return json.loads(self.registry.read_text())["workers"]

    def ids(self):
        return {w["agent_id"] for w in self.entries()}

    def choices(self):
        return json.loads(self.state.read_text())

    def snapshot(self):
        return {str(p): p.read_bytes() for p in [self.registry, self.catalogue, self.mirror,
                                               self.executors, self.state] if p.exists()}


@unittest.skipUnless(NODE, "Node is required as the isolated Bun-compatible runner")
class WorkerStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="datacore-worker-test-")
        self.addCleanup(self.temp.cleanup)
        self.f = Fixture(Path(self.temp.name))
        self.f.version("old")

    def test_default_profile_flag_does_not_bleed_from_next_family(self):
        save(self.f.registry, {"workers": DEFAULT + OPT_IN})
        # No prior choices exist: opt-in credentials alone must not enable those families.
        self.f.run("prune")
        self.assertEqual(self.f.ids(), {w["agent_id"] for w in DEFAULT})
        self.assertEqual(self.f.choices()["chosen"], [])

    def test_first_provision_survives_prune(self):
        self.f.run("prune")
        self.f.run("add", "muse")
        self.assertEqual(set(self.f.choices()["chosen"]), {"muse-worker", "muse-review"})
        tokens = {w["agent_id"]: w["token"] for w in self.f.entries()}
        self.f.run("prune")
        self.assertEqual({w["agent_id"]: w["token"] for w in self.f.entries()}, tokens)

    def test_cli_add_provisions_missing_reviewer_without_reminting_worker(self):
        self.f.run("add", "muse-worker")
        first_token = next(w["token"] for w in self.f.entries() if w["agent_id"] == "muse-worker@default")
        self.f.run("add", "muse")
        muse = {w["agent_id"]: w["token"] for w in self.f.entries() if w["cli"] == "muse"}
        self.assertEqual(set(muse), {"muse-worker@default", "muse-review@default"})
        self.assertEqual(muse["muse-worker@default"], first_token)
        self.assertEqual(self.f.mint_log.read_text().splitlines(), ["muse-worker@default", "muse-review@default"])
        self.assertEqual(set(self.f.choices()["chosen"]), {"muse-worker", "muse-review"})
        self.f.run("prune")
        self.assertEqual({w["agent_id"]: w["token"] for w in self.f.entries() if w["cli"] == "muse"}, muse)

    def test_unknown_alias_fails_without_changing_intent_or_registry(self):
        self.f.run("add", "muse-worker")
        before = self.f.snapshot()
        result = self.f.run("add", "muse@unknown-model", success=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("has no model 'unknown-model'", result.stderr)
        self.assertEqual(self.f.snapshot(), before)

    def test_remove_clears_choice_while_cli_absent(self):
        self.f.run("add", "muse")
        self.f.set_clis("codex")
        self.f.run("prune")
        self.assertFalse(any(x.startswith("muse") for x in self.f.ids()))
        self.f.run("remove", "muse")
        self.assertFalse(any(x.startswith("muse") for x in self.f.choices()["chosen"]))
        self.f.set_clis("codex", "muse")
        self.f.run("prune")
        self.assertFalse(any(x.startswith("muse") for x in self.f.ids()))

    def test_two_upgrade_boundaries_and_cli_return_keep_intent_and_tokens(self):
        save(self.f.registry, {"workers": DEFAULT + OPT_IN})
        save(self.f.catalogue, {"workers": DEFAULT + OPT_IN})
        self.f.version("new")
        self.f.run("prune")
        self.assertEqual(self.f.ids(), {w["agent_id"] for w in DEFAULT + OPT_IN})
        self.f.version("future")
        self.f.run("prune")
        self.assertEqual({w["agent_id"]: w["token"] for w in self.f.entries()},
                         {w["agent_id"]: w["token"] for w in DEFAULT + OPT_IN})
        self.f.set_clis()
        self.f.run("prune")
        self.assertEqual(self.f.ids(), set())
        self.assertEqual(set(self.f.choices()["chosen"]), {"muse-worker", "muse-review"})
        self.f.set_clis("codex", "muse")
        self.f.run("prune")
        self.f.run("remove", "muse")
        self.f.version("after-removal")
        self.f.run("prune")
        self.assertFalse(any(x.startswith("muse") for x in self.f.ids()))

    def test_default_removal_stays_disabled_until_explicit_add(self):
        self.f.run("prune")
        self.f.run("remove", "codex")
        self.assertEqual(self.f.ids(), set())
        self.assertEqual(set(self.f.choices()["disabled"]), {"codex-worker", "codex-review"})
        self.f.version("future")
        self.f.run("prune")
        self.assertEqual(self.f.ids(), set())
        self.f.run("add", "codex")
        self.assertEqual(self.f.choices()["disabled"], [])
        self.f.run("prune")
        self.assertEqual(self.f.ids(), {w["agent_id"] for w in DEFAULT})

    def test_remove_default_family_while_cli_absent_stays_removed(self):
        self.f.run("prune")
        self.f.set_clis("muse")
        self.f.run("prune")
        self.assertEqual(self.f.ids(), set())
        self.f.run("remove", "codex")
        self.f.set_clis("codex", "muse")
        self.f.run("prune")
        self.assertEqual(self.f.ids(), set())
        self.assertEqual(set(self.f.choices()["disabled"]), {"codex-worker", "codex-review"})

    def test_removing_unselected_alias_does_not_clear_saved_model(self):
        save(self.f.registry, {"workers": DEFAULT + OPT_IN + [ALT]})
        self.f.run("add", "muse-worker@alternate")
        self.f.set_clis("codex")
        self.f.run("prune")
        result = self.f.run("remove", "muse-worker@default", success=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.f.choices()["selected"]["muse-worker"], ALT["agent_id"])
        self.f.set_clis("codex", "muse")
        self.f.run("prune")
        self.assertIn(ALT["agent_id"], self.f.ids())

    def test_explicit_model_replaces_family_and_survives_prune_upgrade(self):
        save(self.f.registry, {"workers": DEFAULT + OPT_IN + [ALT]})
        self.f.run("add", "muse-worker@alternate")
        self.assertEqual({x for x in self.f.ids() if x.startswith("muse-worker@")}, {ALT["agent_id"]})
        self.f.run("prune")
        self.f.version("future")
        self.f.run("prune")
        self.assertIn(ALT["agent_id"], self.f.ids())
        self.assertNotIn("muse-worker@default", self.f.ids())
        self.f.run("add", "muse-worker")
        self.assertIn("muse-worker@default", self.f.ids())
        self.assertNotIn(ALT["agent_id"], self.f.ids())
        self.assertNotIn("muse-worker", self.f.choices()["selected"])

    def test_current_registry_token_wins_over_older_catalogue(self):
        self.f.run("prune")
        current = {"workers": self.f.entries()}
        current["workers"][0]["token"] = "fixture-current-token"
        target = current["workers"][0]["agent_id"]
        save(self.f.registry, current)
        save(self.f.mirror, current)
        self.f.run("prune")
        self.assertEqual(next(w["token"] for w in self.f.entries() if w["agent_id"] == target),
                         "fixture-current-token")
        self.assertEqual(next(w["token"] for w in self.f.choices()["identities"] if w["agent_id"] == target),
                         "fixture-current-token")

    def test_corrupt_existing_state_fails_without_changing_files(self):
        self.f.run("add", "muse")
        secret = "fixture-secret-that-must-not-appear"
        self.f.state.write_text('{"token":"' + secret + '"')
        before = self.f.snapshot()
        result = self.f.run("prune", success=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot read worker choices", result.stderr)
        self.assertNotIn(secret, result.stderr)
        self.assertEqual(self.f.snapshot(), before)

    def test_state_write_failure_leaves_registry_and_intent_unchanged(self):
        self.f.run("add", "muse")
        before = self.f.snapshot()
        # The atomic writer must create its temporary file alongside the state file.
        self.f.data.chmod(0o500)
        try:
            result = self.f.run("remove", "muse", success=False)
        finally:
            self.f.data.chmod(0o700)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not save worker choices", result.stderr)
        self.assertEqual(self.f.snapshot(), before)

    def test_atomic_replace_is_private_and_leaves_no_temporary_files(self):
        self.f.run("add", "muse")
        inode = self.f.state.stat().st_ino
        self.f.run("remove", "muse")
        self.assertNotEqual(self.f.state.stat().st_ino, inode)
        self.assertEqual(self.f.state.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.f.data.glob("worker-state.json.tmp.*")), [])
        self.f.run("prune")
        self.assertFalse(any(x.startswith("muse") for x in self.f.ids()))

    def test_d19_upgrade_same_worker_set_prints_no_warning_block(self):
        save(self.f.registry, {"workers": DEFAULT})
        self.f.version("new")
        result = self.f.run("prune")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("this update changed which workers are enabled:", result.stdout)

    def test_d19_upgrade_removed_worker_shows_warning_block(self):
        save(self.f.registry, {"workers": DEFAULT + [OPT_IN[0]]})
        self.f.set_clis("codex")
        self.f.version("new")
        result = self.f.run("prune")
        self.assertEqual(result.returncode, 0)
        self.assertIn("  ! this update changed which workers are enabled:", result.stdout)
        self.assertIn(f"      - {OPT_IN[0]['agent_id']}   (was enabled; now off: the CLI is not on PATH)", result.stdout)
        self.assertIn("    keep a worker off for good: datacore worker remove <family>; turn one back on: datacore worker add <id>", result.stdout)

    def test_d19_upgrade_added_worker_shows_warning_block(self):
        save(self.f.registry, {"workers": DEFAULT})
        save(self.f.state, {"version": 1, "chosen": ["muse-worker"], "disabled": [], "identities": [OPT_IN[0]]})
        self.f.set_clis("codex", "muse")
        self.f.version("new", workers=DEFAULT + OPT_IN)
        result = self.f.run("prune")
        self.assertEqual(result.returncode, 0)
        self.assertIn("  ! this update changed which workers are enabled:", result.stdout)
        self.assertIn(f"      + {OPT_IN[0]['agent_id']}   (enabled now; was off)", result.stdout)
        self.assertIn("    keep a worker off for good: datacore worker remove <family>; turn one back on: datacore worker add <id>", result.stdout)

    def test_d19_fresh_install_prints_no_warning_block(self):
        fresh_root = Path(self.temp.name) / "fresh-test"
        fresh_root.mkdir()
        fresh = Fixture(fresh_root)
        fresh.version("fresh")
        result = fresh.run("prune")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("this update changed which workers are enabled:", result.stdout)
        self.assertFalse(fresh.transition.exists())

    def test_d19_consecutive_prunes_report_transition_only_once(self):
        save(self.f.registry, {"workers": DEFAULT + [OPT_IN[0]]})
        self.f.set_clis("codex")
        self.f.version("new")
        res1 = self.f.run("prune")
        self.assertEqual(res1.returncode, 0)
        self.assertIn("  ! this update changed which workers are enabled:", res1.stdout)
        self.assertIn(f"      - {OPT_IN[0]['agent_id']}   (was enabled; now off: the CLI is not on PATH)", res1.stdout)
        self.assertTrue(self.f.transition.exists())
        self.assertEqual(self.f.transition.stat().st_mode & 0o777, 0o600)
        marker = json.loads(self.f.transition.read_text())
        self.assertEqual(marker["version"], 1)
        self.assertEqual(marker["prior"], str((self.f.root / "versions" / "old").resolve()))
        self.assertEqual(marker["current"], str((self.f.root / "versions" / "new").resolve()))

        res2 = self.f.run("prune")
        self.assertEqual(res2.returncode, 0)
        self.assertNotIn("this update changed which workers are enabled:", res2.stdout)

    def test_d19_new_transition_reports_change_again(self):
        save(self.f.registry, {"workers": DEFAULT + [OPT_IN[0]]})
        self.f.set_clis("codex")
        self.f.version("new")
        res1 = self.f.run("prune")
        self.assertIn("  ! this update changed which workers are enabled:", res1.stdout)

        res2 = self.f.run("prune")
        self.assertNotIn("this update changed which workers are enabled:", res2.stdout)

        self.f.set_clis()
        self.f.version("newer")
        res3 = self.f.run("prune")
        self.assertEqual(res3.returncode, 0)
        self.assertIn("  ! this update changed which workers are enabled:", res3.stdout)
        self.assertIn(f"      - {DEFAULT[0]['agent_id']}   (was enabled; now off: the CLI is not on PATH)", res3.stdout)
        marker = json.loads(self.f.transition.read_text())
        self.assertEqual(marker["version"], 1)
        self.assertEqual(marker["prior"], str((self.f.root / "versions" / "new").resolve()))
        self.assertEqual(marker["current"], str((self.f.root / "versions" / "newer").resolve()))

        res4 = self.f.run("prune")
        self.assertEqual(res4.returncode, 0)
        self.assertNotIn("this update changed which workers are enabled:", res4.stdout)

    def test_d19_corrupt_marker_file_still_compares_and_does_not_crash(self):
        save(self.f.registry, {"workers": DEFAULT + [OPT_IN[0]]})
        self.f.set_clis("codex")
        self.f.version("new")
        self.f.transition.parent.mkdir(parents=True, exist_ok=True)
        self.f.transition.write_text("{corrupt json marker content---\n")
        res = self.f.run("prune")
        self.assertEqual(res.returncode, 0)
        self.assertIn("  ! this update changed which workers are enabled:", res.stdout)
        self.assertIn(f"      - {OPT_IN[0]['agent_id']}   (was enabled; now off: the CLI is not on PATH)", res.stdout)
        marker = json.loads(self.f.transition.read_text())
        self.assertEqual(marker["version"], 1)
        self.assertEqual(marker["prior"], str((self.f.root / "versions" / "old").resolve()))
        self.assertEqual(marker["current"], str((self.f.root / "versions" / "new").resolve()))


@unittest.skipUnless(NODE, "Node is required as the isolated Bun-compatible runner")
class BridgeLaneTests(unittest.TestCase):
    """An in-bridge lane (cli `openai-api`, no binary) is kept by prune only when it is enabled."""
    API = worker("openai-api-worker", "openai-api", "default", ["implementation", "rework"])
    SECRET = "sk-fixture-bridge-lane-secret"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="datacore-worker-test-")
        self.addCleanup(self.temp.cleanup)
        self.f = Fixture(Path(self.temp.name))
        self.f.version("old", workers=DEFAULT + [self.API])
        self.use_catalogue(self.f.current)

    # The upstream catalogue's shape for this family (ai-worker-catalog/workers.ts): cli
    # `openai-api`, NOT in the default profile. A fixture that says inDefaultProfile:true hides the
    # production case, where only the key and the enable flag opt the lane in.
    BLOCK = ('var MA=["default"];var FA={agentFamily:"openai-api-worker",cli:"openai-api",'
             'modelAliases:MA,defaultModelAlias:"default",inDefaultProfile:false,'
             'phases:["implementation","rework"]};')

    def use_catalogue(self, version_dir, alias="default"):
        block = self.BLOCK.replace('"default"', f'"{alias}"')
        (version_dir / "support" / "install-config.js").write_text(config() + "\n" + block)

    def env(self, *lines):
        (self.f.current / ".env").write_text("".join(line + "\n" for line in lines))

    def enabled_env(self):
        self.env(f"DATACORE_OPENAI_API_KEY={self.SECRET}", "DATACORE_OPENAI_API_WORKER_ENABLED=1")

    def persist(self, chosen=(), disabled=()):
        """Write the choices file an earlier install left behind."""
        save(self.f.state, {"version": 1, "chosen": list(chosen), "disabled": list(disabled),
                            "selected": {}, "identities": []})

    def in_all_registries(self):
        mirror = {w["agent_id"] for w in json.loads(self.f.mirror.read_text())["workers"]}
        return self.API["agent_id"] in self.f.ids() and self.API["agent_id"] in mirror

    def prune(self):
        result = self.f.run("prune")
        self.assertNotIn(self.SECRET, result.stdout + result.stderr)
        return result

    def test_enabled_lane_with_key_survives_prune_without_leaking_the_key(self):
        self.env(f"DATACORE_OPENAI_API_KEY={self.SECRET}", "DATACORE_OPENAI_API_WORKER_ENABLED=1")
        self.prune()
        self.assertIn(self.API["agent_id"], self.f.ids())
        written = "".join(p.read_text() for p in self.f.data.rglob("*") if p.is_file())
        self.assertNotIn(self.SECRET, written)

    def test_lane_is_pruned_without_the_enable_flag(self):
        self.env(f"DATACORE_OPENAI_API_KEY={self.SECRET}")
        self.prune()
        self.assertNotIn(self.API["agent_id"], self.f.ids())

    def test_lane_is_pruned_when_the_flag_is_not_exactly_one(self):
        self.env(f"DATACORE_OPENAI_API_KEY={self.SECRET}", "DATACORE_OPENAI_API_WORKER_ENABLED=0")
        self.prune()
        self.assertNotIn(self.API["agent_id"], self.f.ids())

    def test_lane_is_pruned_when_the_key_is_empty(self):
        self.env("DATACORE_OPENAI_API_KEY=", "DATACORE_OPENAI_API_WORKER_ENABLED=1")
        self.prune()
        self.assertNotIn(self.API["agent_id"], self.f.ids())

    def test_lane_is_pruned_when_the_key_is_absent(self):
        self.env("DATACORE_OPENAI_API_WORKER_ENABLED=1")
        self.prune()
        self.assertNotIn(self.API["agent_id"], self.f.ids())

    def test_lane_is_pruned_when_the_key_name_is_misspelled(self):
        self.env(f"DATACORE_OPENAI_KEY={self.SECRET}", "DATACORE_OPENAI_API_WORKER_ENABLED=1")
        self.prune()
        self.assertNotIn(self.API["agent_id"], self.f.ids())

    # --- the production case: non-default family, persisted choices that do not name it ---------

    def test_opt_in_survives_with_an_empty_persisted_choice_list(self):
        self.persist(chosen=[])
        self.enabled_env()
        self.prune()
        self.assertTrue(self.in_all_registries())
        self.assertNotIn("openai-api-worker", self.f.choices()["chosen"])  # env opt-in is not recorded

    def test_opt_in_survives_with_a_matching_explicit_choice(self):
        self.persist(chosen=["openai-api-worker"])
        self.enabled_env()
        self.prune()
        self.assertTrue(self.in_all_registries())

    def test_opt_in_survives_an_upgrade_onto_a_remade_bundle(self):
        self.persist(chosen=[])
        self.f.version("new", workers=DEFAULT + [self.API])
        self.use_catalogue(self.f.current)
        self.enabled_env()
        self.prune()
        self.assertTrue(self.in_all_registries())
        self.f.version("newer", workers=DEFAULT + [self.API])  # and again on the next one
        self.use_catalogue(self.f.current)
        self.enabled_env()
        self.prune()
        self.assertTrue(self.in_all_registries())

    def test_opt_in_without_a_choices_file_survives_migration(self):
        self.enabled_env()
        self.prune()
        self.assertTrue(self.in_all_registries())

    def test_explicit_disable_beats_the_env_opt_in(self):
        self.persist(chosen=[], disabled=["openai-api-worker"])
        self.enabled_env()
        self.prune()
        self.assertNotIn(self.API["agent_id"], self.f.ids())

    def test_removing_the_opt_in_turns_the_lane_off_again(self):
        self.persist(chosen=[])
        self.enabled_env()
        self.prune()
        self.assertTrue(self.in_all_registries())
        self.env(f"DATACORE_OPENAI_API_KEY={self.SECRET}")
        self.f.version("new", workers=DEFAULT + [self.API])
        self.use_catalogue(self.f.current)
        self.env(f"DATACORE_OPENAI_API_KEY={self.SECRET}")
        self.prune()
        self.assertNotIn(self.API["agent_id"], self.f.ids())

    # --- the .env is read the way the bundle reads it ------------------------------------------

    def test_env_forms_the_bundle_accepts_are_accepted(self):
        for lines in (
            (f"export DATACORE_OPENAI_API_KEY={self.SECRET}", "DATACORE_OPENAI_API_WORKER_ENABLED=1"),
            (f"DATACORE_OPENAI_API_KEY={self.SECRET}", 'DATACORE_OPENAI_API_WORKER_ENABLED="1"'),
            (f"DATACORE_OPENAI_API_KEY='{self.SECRET}'", "DATACORE_OPENAI_API_WORKER_ENABLED='1' # on"),
            (f'DATACORE_OPENAI_API_KEY="{self.SECRET}"', "export DATACORE_OPENAI_API_WORKER_ENABLED=1"),
            ("DATACORE_OPENAI_API_WORKER_ENABLED=0", f"DATACORE_OPENAI_API_KEY={self.SECRET}",
             "DATACORE_OPENAI_API_WORKER_ENABLED=1"),  # last assignment wins
            (f"DATACORE_OPENAI_API_KEY={self.SECRET}", 'DATACORE_OPENAI_API_WORKER_ENABLED=" 1 "'),
            (f"DATACORE_OPENAI_API_KEY={self.SECRET}", "DATACORE_OPENAI_API_WORKER_ENABLED=' 1 '"),
        ):
            with self.subTest(lines=[l.replace(self.SECRET, "<key>") for l in lines]):
                self.persist(chosen=[])
                self.f.version(f"v{abs(hash(lines))}", workers=DEFAULT + [self.API])
                self.use_catalogue(self.f.current)
                self.env(*lines)
                self.prune()
                self.assertTrue(self.in_all_registries())

    def test_env_forms_the_bundle_rejects_are_rejected(self):
        for lines in (
            ('DATACORE_OPENAI_API_KEY=""', "DATACORE_OPENAI_API_WORKER_ENABLED=1"),
            ("DATACORE_OPENAI_API_KEY=''", "DATACORE_OPENAI_API_WORKER_ENABLED=1"),
            ("DATACORE_OPENAI_API_KEY=   ", "DATACORE_OPENAI_API_WORKER_ENABLED=1"),
            ("DATACORE_OPENAI_API_KEY=sk-has space", "DATACORE_OPENAI_API_WORKER_ENABLED=1"),
            (f"DATACORE_OPENAI_API_KEY={self.SECRET}", 'DATACORE_OPENAI_API_WORKER_ENABLED=""'),
            (f"DATACORE_OPENAI_API_KEY={self.SECRET}", 'DATACORE_OPENAI_API_WORKER_ENABLED="0"'),
            (f"# DATACORE_OPENAI_API_KEY={self.SECRET}", "DATACORE_OPENAI_API_WORKER_ENABLED=1"),
        ):
            with self.subTest(lines=[l.replace(self.SECRET, "<key>") for l in lines]):
                self.persist(chosen=[])
                self.f.version(f"v{abs(hash(lines))}", workers=DEFAULT + [self.API])
                self.use_catalogue(self.f.current)
                self.env(*lines)
                self.prune()
                self.assertNotIn(self.API["agent_id"], self.f.ids())

    def test_quoted_empty_key_does_not_keep_a_worker_recovered_from_the_previous_bundle(self):
        self.persist(chosen=["openai-api-worker"])  # explicit choice and an old registry that has it
        self.f.version("new", workers=DEFAULT + [self.API])
        self.use_catalogue(self.f.current)
        self.env('DATACORE_OPENAI_API_KEY=""', "DATACORE_OPENAI_API_WORKER_ENABLED=1")
        self.prune()
        self.assertNotIn(self.API["agent_id"], self.f.ids())
        self.assertNotIn(self.API["agent_id"],
                         {w["agent_id"] for w in json.loads(self.f.mirror.read_text())["workers"]})

    def test_losing_the_opt_in_names_the_env_cause_not_a_missing_cli(self):
        self.persist(chosen=[])
        self.f.version("new", workers=DEFAULT + [self.API])
        self.use_catalogue(self.f.current)
        self.env(f"DATACORE_OPENAI_API_KEY={self.SECRET}")  # flag removed since the last install
        result = self.prune()
        self.assertNotIn(self.API["agent_id"], self.f.ids())
        out = result.stdout
        self.assertIn("  ! this update changed which workers are enabled:", out)
        self.assertIn(
            f"      - {self.API['agent_id']}   (was enabled; now off: its bundle .env opt-in is missing "
            "(DATACORE_OPENAI_API_WORKER_ENABLED and a valid DATACORE_OPENAI_API_KEY); "
            "see docs/CLI-AND-MODELS.md)", out)
        self.assertNotIn("the CLI is not on PATH", out)
        self.assertNotIn("worker add", out)  # it cannot turn a bridge lane back on
        self.assertIn("datacore worker remove <family>", out)
        self.assertNotIn(self.SECRET, out)

    def test_an_alias_change_with_the_opt_in_active_is_not_blamed_on_the_env(self):
        renamed = worker("openai-api-worker", "openai-api", "gpt-next", ["implementation", "rework"])
        self.persist(chosen=[])
        self.f.version("new", workers=DEFAULT + [renamed])
        self.use_catalogue(self.f.current, alias="gpt-next")
        self.enabled_env()  # the opt-in is still satisfied; only the model alias moved
        out = self.prune().stdout
        self.assertIn(renamed["agent_id"], self.f.ids())  # the replacement is kept
        self.assertNotIn(self.API["agent_id"], self.f.ids())
        self.assertIn(f"      + {renamed['agent_id']}   (enabled now; was off)", out)
        self.assertIn(f"      - {self.API['agent_id']}   (was enabled; now off)", out)
        self.assertNotIn("opt-in", out)
        self.assertNotIn(".env", out)
        self.assertNotIn("the CLI is not on PATH", out)
        self.assertIn("turn one back on: datacore worker add <id>", out)

    def test_a_missing_cli_still_gets_the_cli_wording_beside_a_lane(self):
        self.persist(chosen=[])
        self.f.version("new", workers=DEFAULT + [self.API])
        self.use_catalogue(self.f.current)
        self.f.set_clis("muse")  # codex disappears from PATH as well
        self.env(f"DATACORE_OPENAI_API_KEY={self.SECRET}")
        out = self.prune().stdout
        self.assertIn("(was enabled; now off: the CLI is not on PATH)", out)
        self.assertIn("its bundle .env opt-in is missing", out)
        self.assertIn("turn one back on: datacore worker add <id>", out)

    def test_enabled_lane_does_not_disturb_cli_families(self):
        self.env(f"DATACORE_OPENAI_API_KEY={self.SECRET}", "DATACORE_OPENAI_API_WORKER_ENABLED=1")
        self.prune()
        self.assertTrue({w["agent_id"] for w in DEFAULT} <= self.f.ids())


if __name__ == "__main__":
    unittest.main()
