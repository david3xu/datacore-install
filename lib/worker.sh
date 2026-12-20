#!/bin/sh
# Datacore worker management — enable, list and disable the AI workers the runtime dispatches to.
#
# Usage: datacore worker add [name] | list | remove <name> | prune | model list|add|remove
#
# A worker here is an entry in the bundle's generated worker registry. That registry is the only
# list the host worker bridge reads, so enabling a worker means putting it there and disabling one
# means taking it out. Earlier versions of this command wrote its own JSON under
# $DATACORE_HOME/workers, which nothing in the bundle ever read: `worker add` reported success and
# changed nothing. It now edits the registry.
#
# DATACORE_HOME   runtime data directory (default: ~/.datacore-local)

set -eu

ROOT="${DATACORE_INSTALL_ROOT:-$HOME/.datacore}"

# Prefer the data directory this install actually uses. The old fixed default is shared between
# installs, so reading it blind reports another install's state as if it were this one's.
DATA_HOME="${DATACORE_HOME:-}"
if [ -z "$DATA_HOME" ] && [ -f "$ROOT/current/.env" ]; then
  DATA_HOME=$(grep '^DATACORE_HOME=' "$ROOT/current/.env" 2>/dev/null | head -1 | cut -d= -f2- || true)
fi
[ -n "$DATA_HOME" ] || DATA_HOME="$HOME/.datacore-local"
PROVIDERS_DIR="$DATA_HOME/providers"

GEN="$ROOT/current/generated"
REGISTRY="$GEN/azure-worker-registry.json"
CATALOGUE="$GEN/azure-worker-catalogue.json"
BUNDLE_CONFIG="$ROOT/current/support/install-config.js"

# The registry this command edits is the bundle's generated copy, and it is not the only copy.
#
#   $DATA_HOME/runtime/worker-registry.json        the host worker bridge reads this one, and only
#                                                  this one — DATACORE_WORKER_REGISTRY_PATH in its
#                                                  environment points here
#   compose-workspaces/<project>/generated/...     the copy `datacore doctor` compares against the
#                                                  bundle's; when they differ doctor reports a
#                                                  failure, which the installer treats as blocking
#
# Writing one copy and not the others is the whole defect this command was written to fix: it
# printed a new worker list while the bridge kept dispatching from the old one. So every write goes
# to all of them. Copies are mirrored only where they already exist — this never creates one.
RUNTIME_REGISTRY="${DATACORE_WORKER_REGISTRY_PATH:-$DATA_HOME/runtime/worker-registry.json}"
# Deliberately NOT under $DATA_HOME/runtime: the bundle's own installer regenerates that directory
# during an install, which is what makes the registry mirror useless as a record of a choice.
WORKER_STATE="${DATACORE_WORKER_STATE_PATH:-$DATA_HOME/worker-state.json}"
WORKER_TRANSITION="${DATACORE_WORKER_TRANSITION_PATH:-$DATA_HOME/worker-transition.json}"
MIRRORS="$RUNTIME_REGISTRY"

# The compose project names the workspace directory. The datacore dispatcher exports it after
# reading COMPOSE_PROJECT_NAME out of the install's .env; resolve it again here so running this
# script directly finds the same workspace the bundle's own scripts use.
COMPOSE_PROJECT="${DATACORE_LOCAL_COMPOSE_PROJECT:-}"
if [ -z "$COMPOSE_PROJECT" ] && [ -f "$ROOT/current/.env" ]; then
  COMPOSE_PROJECT=$(grep '^COMPOSE_PROJECT_NAME=' "$ROOT/current/.env" 2>/dev/null | head -1 | cut -d= -f2- || true)
fi
[ -n "$COMPOSE_PROJECT" ] || COMPOSE_PROJECT="datacore-local"
WORKSPACE_REGISTRY="$DATA_HOME/compose-workspaces/$COMPOSE_PROJECT/generated/azure-worker-registry.json"
if [ -f "$WORKSPACE_REGISTRY" ]; then
  MIRRORS="$MIRRORS
$WORKSPACE_REGISTRY"
fi

export DC_REGISTRY_MIRRORS="$MIRRORS"
export DC_RUNTIME_REGISTRY="$RUNTIME_REGISTRY"

# Enabling a worker the install never provisioned needs a Runtime credential, and only the Runtime
# can mint one. It is reachable through the bundle's compose file, so hand the JS the bundle
# directory and the compose project; without a running stack it falls back to telling the user to
# re-run the installer.
export DC_BUNDLE_DIR="$ROOT/current"
export DC_COMPOSE_PROJECT="$COMPOSE_PROJECT"

# The model alias settings file the bundle's reader loads: DATACORE_WORKER_MODELS_PATH (environment,
# else the bundle .env, as DATA_HOME is found above), otherwise worker-models.json in the data dir.
WORKER_MODELS="${DATACORE_WORKER_MODELS_PATH:-}"
if [ -z "$WORKER_MODELS" ] && [ -f "$ROOT/current/.env" ]; then
  WORKER_MODELS=$(grep '^DATACORE_WORKER_MODELS_PATH=' "$ROOT/current/.env" 2>/dev/null | head -1 | cut -d= -f2- | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/" || true)
fi
[ -n "$WORKER_MODELS" ] || WORKER_MODELS="$DATA_HOME/worker-models.json"
export DC_WORKER_MODELS_PATH="$WORKER_MODELS"
export DC_DATA_HOME="$DATA_HOME"

# A worker in the registry is not yet a worker the Coordinator will dispatch to: dispatch is gated
# on an *executor profile* matching the task's target agent, and the bundle ships a curated example
# list that names claude and codex identities only. Enabling agy therefore produced a worker the
# Runtime reported as live and every dispatch refused with "no executor profile ... matches this
# task". The profiles are uniform apart from the agent they name, so generate them from the registry
# instead of asking the user to hand-write JSON. $DATACORE_HOME/coordinator is already bind-mounted
# into the Coordinator at /var/lib/datacore/coordinator, so the file needs no compose change.
EXECUTORS="$DATA_HOME/coordinator/executors.json"
EXECUTORS_IN_CONTAINER="/var/lib/datacore/coordinator/executors.json"
COORDINATOR_ENV="$GEN/coordinator.env"
export DC_EXECUTORS_PATH="$EXECUTORS"

# ---------------------------------------------------------------- helpers

# Prints every argument, one per line: a die() that printed only "$1" silently dropped the
# explanation lines its callers pass, leaving the user a bare refusal and no remedy.
die()  { while [ $# -gt 0 ]; do printf '%s\n' "$1" >&2; shift; done; exit 1; }
say()  { printf '%s\n' "$*"; }
ok()   { printf '  ✓ %s\n' "$*"; }
warn() { printf '  ! %s\n' "$*" >&2; }

read_field() {
  grep "\"$2\"" "$1" | sed 's/.*"'"$2"'"[[:space:]]*:[[:space:]]*"\{0,1\}\([^",}]*\)"\{0,1\}.*/\1/' | sed 's/[[:space:]]*$//'
}

# The bundle's own scripts run on bun, so the installer always places one. Prefer a bun on PATH,
# then the private copy the installer fetched.
find_bun() {
  if command -v bun >/dev/null 2>&1; then command -v bun; return 0; fi
  [ -x "$ROOT/bin/bun" ] && { printf '%s\n' "$ROOT/bin/bun"; return 0; }
  return 1
}

# Which worker CLIs are installed, named the way the bundle's catalogue names them (`cli:`), not the
# way the binary is named — the claude-code families dispatch the `claude` binary.
installed_clis() {
  command -v claude >/dev/null 2>&1 && printf 'claude-code\n'
  command -v codex  >/dev/null 2>&1 && printf 'codex\n'
  command -v agy    >/dev/null 2>&1 && printf 'agy\n'
  command -v muse   >/dev/null 2>&1 && printf 'muse\n'
  return 0
}

# Lanes that run inside the host worker bridge have no binary to find on PATH (`openai-api-worker`,
# catalogue `cli: openai-api`, is the one today), so installed_clis can never report them. Whether
# one is enabled is decided inside prune (bridgeLanes in the JS below), from the bundle's .env with
# the bundle's own env-file semantics. This only names the file: the one the bridge starts from.
# Kept apart from installed_clis on purpose: that list feeds the "CLIs installed on this machine"
# message, and an API lane is not a CLI the user installed.
bridge_env_file() {
  printf '%s\n' "${DATACORE_BRIDGE_ENV_FILE:-$ROOT/current/.env}"
}

# The bridge reads the registry when it starts, so a change while it is running is invisible until
# it restarts. On a minimal install it is not running and there is nothing to do.
# generated/ exists twice for the same reason the registry does: the install mirrors it into the
# compose workspace, and `datacore doctor` compares the two and fails when they differ. Anything
# this script changes under generated/ therefore has to be mirrored, or enabling a worker leaves a
# blocking doctor failure behind.
mirror_generated_file() {
  _name=$1
  _copy="$DATA_HOME/compose-workspaces/$COMPOSE_PROJECT/generated/$_name"
  [ -f "$_copy" ] || return 0
  cp "$GEN/$_name" "$_copy" 2>/dev/null || { warn "could not mirror $_name into the compose workspace"; return 0; }
  chmod 600 "$_copy" 2>/dev/null || true
}

# The Coordinator reads its executor profiles from DATACORE_EXECUTOR_CONFIG_PATH, which the bundle
# points at an example file baked into the image. Repoint it at the generated one, but only while it
# still names that example: an operator who has curated their own list keeps it.
point_coordinator_at_generated_executors() {
  [ -f "$COORDINATOR_ENV" ] || return 0
  # Repointing at a file with no profiles in it is worse than leaving the bundle example in
  # place: the Coordinator loads zero executors and doctor fails executor_config:has_entries,
  # on an install whose only fault is that no worker is enabled yet. Wait until there is at
  # least one profile to point at; enabling a worker comes back through here.
  grep -q '"executor_id"' "$EXECUTORS" 2>/dev/null || return 0
  _cur=$(grep '^DATACORE_EXECUTOR_CONFIG_PATH=' "$COORDINATOR_ENV" 2>/dev/null | head -1 | cut -d= -f2-)
  case "$_cur" in
    "$EXECUTORS_IN_CONTAINER") return 0 ;;                      # already ours
    *executors.host-bridge.example.json|"") ;;                  # the bundle default, or unset
    *) warn "leaving DATACORE_EXECUTOR_CONFIG_PATH at $_cur (not the bundle default)"; return 0 ;;
  esac
  _tmp="$COORDINATOR_ENV.tmp.$$"
  if [ -n "$_cur" ]; then
    sed "s|^DATACORE_EXECUTOR_CONFIG_PATH=.*|DATACORE_EXECUTOR_CONFIG_PATH=$EXECUTORS_IN_CONTAINER|" "$COORDINATOR_ENV" > "$_tmp"
  else
    cat "$COORDINATOR_ENV" > "$_tmp"
    printf 'DATACORE_EXECUTOR_CONFIG_PATH=%s\n' "$EXECUTORS_IN_CONTAINER" >> "$_tmp"
  fi
  # coordinator.env holds the Runtime bearer token, so keep the private mode across the swap.
  chmod 600 "$_tmp" 2>/dev/null || true
  mv "$_tmp" "$COORDINATOR_ENV"
  mirror_generated_file coordinator.env
  COORDINATOR_ENV_REPOINTED=1
}

# Executor profiles are read when the Coordinator starts, so a change is invisible until it does.
# An env_file change needs a recreate rather than a restart, which is why both paths exist.
restart_coordinator_if_needed() {
  [ -f "$EXECUTORS.changed" ] || [ "${COORDINATOR_ENV_REPOINTED:-0}" = 1 ] || return 0
  rm -f "$EXECUTORS.changed"
  _compose=''
  if docker compose version >/dev/null 2>&1; then _compose='docker compose'
  elif docker-compose version >/dev/null 2>&1; then _compose='docker-compose'
  else
    warn "executor profiles written, but no docker compose to restart the Coordinator — run: datacore restart"
    return 0
  fi
  if [ "${COORDINATOR_ENV_REPOINTED:-0}" = 1 ]; then
    _action='up -d coordinator'          # env_file changed: recreate so it is re-read
  else
    _action='restart coordinator'        # only the profiles changed
  fi
  if ! (cd "$ROOT/current" && $_compose -p "$COMPOSE_PROJECT" -f docker-compose.yml $_action >/dev/null 2>&1); then
    warn "could not restart the Coordinator — run: datacore restart"
    return 0
  fi
  # Restarting is not the same as succeeding. If the profiles were never written -- the
  # directory is a bind-mount target and can be root-owned -- the Coordinator silently falls
  # back to the example list in the image, and claiming success here hides that completely.
  if [ -f "$EXECUTORS" ] && grep -q '"executor_id"' "$EXECUTORS" 2>/dev/null; then
    ok "updated the Coordinator's executor profiles so these workers can be dispatched to"
  else
    warn "the Coordinator restarted, but no executor profiles reached $EXECUTORS"
    warn "it is still dispatching from the example list in the image; enabled workers outside that list will not be reached"
  fi
}

restart_bridge_if_running() {
  _stop="$ROOT/current/stop-host-worker-bridge.sh"
  _start="$ROOT/current/start-host-worker-bridge.sh"
  [ -x "$_stop" ] && [ -x "$_start" ] || return 0
  pgrep -f 'host-worker-bridge' >/dev/null 2>&1 || return 0
  # Remember which bridge processes exist now. "A bridge is running" afterwards is not proof of a
  # restart: a stale bridge the stop script failed to kill -- including one from an older version
  # -- would satisfy it while the new one never came up with the change we just wrote.
  _pids_before=$(pgrep -f 'host-worker-bridge' 2>/dev/null | tr '\n' ' ')
  if ! (cd "$ROOT/current" && "$_stop" >/dev/null 2>&1 && "$_start" >/dev/null 2>&1); then
    warn "could not restart the worker bridge — run: datacore restart"
    return 0
  fi
  # The start script backgrounds the bridge and returns 0 before it is up, so ask the process
  # table instead. A bridge that exits on a bad config would otherwise be reported as restarted.
  _waited=0
  while [ "$_waited" -lt 10 ]; do
    for _pid in $(pgrep -f 'host-worker-bridge' 2>/dev/null); do
      case " $_pids_before " in
        *" $_pid "*) ;;                 # one of the old ones, still around
        *) ok "restarted the worker bridge so it picks up the change"; return 0 ;;
      esac
    done
    sleep 1
    _waited=$((_waited + 1))
  done
  warn "the worker bridge did not come back after 10s"
  if pgrep -f 'host-worker-bridge' >/dev/null 2>&1; then
    warn "an older bridge process is still running and did not pick up the change"
  fi
  warn "check it with: datacore doctor    then: datacore restart"
}

# ---------------------------------------------------------------- the registry program
#
# JSON surgery in POSIX sh is not worth attempting, and python3 is not guaranteed on a user's
# machine, so this runs on the bun the installer always places. The program is embedded rather than
# shipped as a separate lib/ file because the lib/ files are fetched from a release: a new file is
# missing from every release cut before it existed, and `worker add` must not break for that.

registry_tool() {
  _bun=$(find_bun) || die "bun is not installed. Re-run the installer, or: datacore doctor"
  [ -f "$REGISTRY" ] || die "No worker registry at $REGISTRY.
  It is written when Datacore is installed; re-run the installer if it is missing."
  _js="${TMPDIR:-/tmp}/datacore-worker-registry.$$.js"
  cat > "$_js" <<'DATACORE_REGISTRY_JS'
// Datacore worker registry surgery. Invoked by `datacore worker` and by install.sh.
//
// Two files, one directory:
//   azure-worker-registry.json   the ENABLED workers — the only list the runtime dispatches to
//   azure-worker-catalogue.json  every worker the bundle minted a token for
//
// The bundle writes the registry as the full cartesian product of CLI x model alias x role: 29
// entries on a stock install, 14 of them for a CLI (agy) its own catalogue flags as out of the
// default profile. Nobody needs 29. This keeps the full set in the catalogue, which is where
// `enable` takes tokens from, and leaves the registry holding only what was asked for.
const { readFileSync, writeFileSync, existsSync, chmodSync, readdirSync, statSync, realpathSync } = require("fs");
const { spawnSync } = require("child_process");
const { mkdirSync, renameSync, unlinkSync } = require("fs");
const { dirname, join } = require("path");

const [cmd, registryPath, cataloguePath, configPath, ...rest] = process.argv.slice(2);

const read = (p) => JSON.parse(readFileSync(p, "utf8"));
const write = (p, doc) => {
  writeFileSync(p, JSON.stringify(doc, null, 2) + "\n", "utf8");
  try { chmodSync(p, 0o600); } catch {}
};

// The copies of the registry that have to move together with the one being edited: the runtime copy
// the bridge dispatches from, and the compose workspace copy doctor compares. The shell works out
// which of them exist; writing only the bundle's copy is the failure mode this command exists to
// fix, because it reports success and changes nothing that dispatches.
const RUNTIME = process.env.DC_RUNTIME_REGISTRY || "";
const MIRRORS = (process.env.DC_REGISTRY_MIRRORS || "")
  .split("\n")
  .map((p) => p.trim())
  .filter((p) => p && p !== registryPath && existsSync(p));

// ---- in-bridge lanes ---------------------------------------------------------------------------
//
// A family whose catalogue `cli` runs inside the host worker bridge has no binary on PATH, and the
// catalogue keeps it out of the default profile (`openai-api-worker`: inDefaultProfile:false). The
// bundle enables it from its .env: a valid key AND an explicit enable flag. That opt-in is the
// user's choice, so prune honours it as it honours `chosen` -- without recording it in the choices
// file, so unsetting the variables turns the lane off again. An explicit `disabled` entry still
// wins; that check runs before this one.
//
// The .env is read the way the bundle reads it (packages/workspace-tooling env-file/parser.ts):
// optional `export `, an unquoted ` #` comment dropped, one matching pair of surrounding quotes
// removed, the last assignment winning. The key is valid under validateCodexApiKey: non-empty after
// trimming, no whitespace or control characters. The enable flag is trimmed after quote removal, so
// a padded quoted value such as " 1 " counts as 1, as the bundle's worker-registry-config.ts does.
// Its value stays inside bridgeLanes: it is never printed, logged or returned.
const BRIDGE_LANES = [
  { cli: "openai-api", keyVar: "DATACORE_OPENAI_API_KEY", flagVar: "DATACORE_OPENAI_API_WORKER_ENABLED" },
];

function parseEnvLogical(text) {
  const values = {};
  for (const line of text.split(/\r?\n/)) {
    const m = /^\s*(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)[ \t]*=/u.exec(line);
    if (!m) continue;
    let value = line.slice(m[0].length);
    let quote = null, afterWs = false;
    for (let i = 0; i < value.length; i++) {
      const c = value[i];
      if (c === "\\" && quote !== "'") { i++; }
      else if (quote) { if (c === quote) quote = null; }
      else if (c === "'" || c === '"') { quote = c; }
      else if (c === "#" && afterWs) { value = value.slice(0, i); break; }
      else if (c === " " || c === "\t") { afterWs = true; continue; }
      afterWs = false;
    }
    values[m[1]] = value.trim().replace(/^(['"])(.*)\1$/u, "$2");
  }
  return values;
}

function bridgeLanes() {
  const lanes = new Set();
  const file = process.env.DC_BRIDGE_ENV_FILE || "";
  if (!file || !existsSync(file)) return lanes;
  let env;
  try { env = parseEnvLogical(readFileSync(file, "utf8")); } catch { return lanes; }
  for (const lane of BRIDGE_LANES) {
    const key = (env[lane.keyVar] || "").trim();
    if (key && !/[\s\p{Cc}]/u.test(key) && (env[lane.flagVar] || "").trim() === "1") lanes.add(lane.cli);
  }
  return lanes;
}

// ---- the choices file --------------------------------------------------------------------------
//
// Everything else worker state could be read from is rewritten by an install. The registry and
// catalogue live in $ROOT/current/generated, inside the versioned bundle directory, so an upgrade
// starts with whatever the new bundle minted. The mirror under $DATACORE_HOME/runtime is outside
// the bundle but the bundle's own installer regenerates it, so by the time prune runs it no longer
// says what the user had chosen -- measured on a real 0.1.79 -> 0.1.80 upgrade.
//
// This file lives outside the bundle and keeps intent separate from provisioned identities:
//
//   chosen      families the user enabled
//   disabled    families the user removed, including defaults
//   selected    exact model choices, when the user supplied an alias
//   identities  provisioned workers and their tokens, independent of intent
//
// Conflating them is the bug in both directions. Reading choices from a list of identities
// enables every family whose CLI happens to be installed; losing the identities means a worker
// that survives as a choice has no token to dispatch with.
const STATE_PATH = process.env.DATACORE_WORKER_STATE || "";

function readState() {
  if (!STATE_PATH || !existsSync(STATE_PATH)) return null;
  try {
    const doc = read(STATE_PATH);
    if (!doc || !Array.isArray(doc.chosen) || doc.chosen.some((f) => typeof f !== "string") ||
        (doc.disabled !== undefined && (!Array.isArray(doc.disabled) || doc.disabled.some((f) => typeof f !== "string"))) ||
        (doc.identities !== undefined && !Array.isArray(doc.identities)) ||
        (doc.selected !== undefined && (!doc.selected || Array.isArray(doc.selected) || typeof doc.selected !== "object" ||
          Object.values(doc.selected).some((id) => typeof id !== "string")))) {
      throw new Error("invalid choices format");
    }
    return doc;
  } catch (err) {
    const reason = err.code || "invalid choices format";
    die(`Cannot read worker choices at ${STATE_PATH}: ${reason}.\n` +
        "The file was left unchanged. Restore a valid copy before changing workers; older registries will not override it.");
  }
}

// `chosen` records what the user asked for, so only `worker add` and `worker remove` may change
// it. prune must never derive it from the registry it just wrote: prune drops families whose CLI
// does not resolve, so a single install run with the binary off $PATH would turn "enabled, not
// currently runnable" into "never asked for" and the choice would be gone for good. Hence the
// union below, and `forget` as the one way to take a family out.
function writeState(opts) {
  if (!STATE_PATH) return;
  const prev = readState();
  const dropped = new Set((opts && opts.forget) || []);
  // Intent is never inferred from the registry that was just written. prune drops families whose
  // CLI does not currently resolve, so deriving intent from the result would turn "enabled, not
  // runnable right now" into "never asked for" after a single install with the binary off $PATH.
  // Only an explicit `choose` adds, and only an explicit `forget` removes.
  const chosen = [...new Set([...((prev && prev.chosen) || []), ...((opts && opts.choose) || [])])]
    .filter((f) => !dropped.has(f))
    .sort();
  const enabled = new Set((opts && opts.choose) || []);
  const disabled = [...new Set([...((prev && prev.disabled) || []), ...dropped])]
    .filter((f) => !enabled.has(f)).sort();
  // Model pins and disabled families are optional in v1 state.
  const selected = { ...((prev && prev.selected) || {}) };
  for (const fam of [...dropped, ...((opts && opts.choose) || [])]) delete selected[fam];
  Object.assign(selected, (opts && opts.selected) || {});
  const identities = (catalogue.workers || []).filter((w) => !isInfra(w));
  const tmp = `${STATE_PATH}.tmp.${process.pid}`;
  try {
    mkdirSync(dirname(STATE_PATH), { recursive: true });
    writeFileSync(tmp, JSON.stringify({ version: 1, chosen, disabled, selected, identities }, null, 2) + "\n",
                  { encoding: "utf8", mode: 0o600, flag: "wx" });
    renameSync(tmp, STATE_PATH);
  } catch (err) {
    try { unlinkSync(tmp); } catch {}
    die(`Could not save worker choices at ${STATE_PATH}: ${err.message}.\n` +
        "Worker registry was not changed. Check that the choices directory is writable and try again.");
  }
}

function writeRegistry(doc, opts) {
  // Save intent first. Never advertise a registry change that the next prune would undo.
  writeState(opts);
  write(registryPath, doc);
  for (const p of MIRRORS) write(p, doc);
  writeExecutors(doc);
}

// ---- worker transition marker -------------------------------------------------------------------
//
// Records which bundle-to-bundle transition prune last compared and reported, so each transition
// is announced at most once. Subsequent prunes on the same version, same-version reinstalls, and
// `datacore update` re-runs skip the comparison when the marker matches.
const TRANSITION_PATH = process.env.DATACORE_WORKER_TRANSITION ||
  (STATE_PATH ? join(dirname(STATE_PATH), "worker-transition.json") : "");

function readTransition() {
  if (!TRANSITION_PATH || !existsSync(TRANSITION_PATH)) return null;
  try {
    const doc = read(TRANSITION_PATH);
    if (!doc || typeof doc !== "object" || Array.isArray(doc)) return null;
    if (doc.version !== 1) return null;
    if (typeof doc.prior !== "string" || !doc.prior) return null;
    if (typeof doc.current !== "string" || !doc.current) return null;
    return doc;
  } catch {
    return null;
  }
}

function writeTransition(prior, current) {
  if (!TRANSITION_PATH || !prior || !current) return;
  const tmp = `${TRANSITION_PATH}.tmp.${process.pid}`;
  try {
    mkdirSync(dirname(TRANSITION_PATH), { recursive: true });
    writeFileSync(tmp, JSON.stringify({ version: 1, prior, current }, null, 2) + "\n",
                  { encoding: "utf8", mode: 0o600 });
    try { chmodSync(tmp, 0o600); } catch {}
    renameSync(tmp, TRANSITION_PATH);
  } catch {
    try { unlinkSync(tmp); } catch {}
  }
}

// ---- executor profiles --------------------------------------------------------------------------
//
// The Coordinator refuses to dispatch a task unless an executor profile matches its target agent,
// and the bundle ships a curated example list naming claude and codex identities only. A worker
// enabled outside that list is live in the Runtime and undispatchable in practice:
//
//   "reason": "no executor profile in the current capability projection matches this task"
//
// The profiles are identical apart from the agent they name, the phases they serve and the MCP tool
// bundle that follows from those phases, so derive them from the registry. Everything else is
// copied from the bundle's own example, including the pull dispatch mode that makes the host bridge
// claim the intent rather than the Coordinator running a command itself.
const EXECUTORS_PATH = process.env.DC_EXECUTORS_PATH || "";
const HOST_BRIDGE_COMMAND = ["/bin/sh", "/opt/datacore-platform/deploy/workers/ai-team/dispatch-via-host-bridge.sh"];
const EXECUTOR_ENV_ALLOWLIST = [
  "DATACORE_RUNTIME_BEARER_TOKEN",
  "DATACORE_WORKER_BRIDGE_TOKEN",
  "DATACORE_WORKER_BRIDGE_URL",
  "WORKER_RUNTIME_TOKEN",
  "WORKER_RUNTIME_URL",
];

function writeExecutors(doc) {
  if (!EXECUTORS_PATH) return;
  const workers = (doc.workers || []).filter((w) => !isInfra(w));
  // assertReviewerIsolation rejects one agent serving both sides, so review and implementation
  // stay separate profiles — which they already are, being separate families.
  const isReview = (w) => (w.phases || []).every((p) => p === "review");
  let defaultImpl = true;
  let defaultReview = true;
  const profiles = workers.map((w) => {
    const review = isReview(w);
    const profile = {
      executor_id: String(w.agent_id).replace("@", "-"),
      mode: "cli",
      target_agent: w.agent_id,
      dispatch_mode: "pull",
      mcp_tool_bundles: [review ? "review_worker" : "implementation_worker"],
      phases: [...(w.phases || [])],
      command: [...HOST_BRIDGE_COMMAND],
      env_allowlist: [...EXECUTOR_ENV_ALLOWLIST],
      timeout_seconds: 30,
      retry_budget: 1,
      max_parallelism: 1,
      working_directory: ".",
    };
    // One default per side, so a task that names no target still has somewhere to go. First wins,
    // and the registry order is the bundle's own family order.
    if (review && defaultReview) { profile.is_default = true; defaultReview = false; }
    if (!review && defaultImpl) { profile.is_default = true; defaultImpl = false; }
    return profile;
  });
  try {
    mkdirSync(dirname(EXECUTORS_PATH), { recursive: true });
    const next = JSON.stringify(profiles, null, 2) + "\n";
    const prev = existsSync(EXECUTORS_PATH) ? readFileSync(EXECUTORS_PATH, "utf8") : "";
    if (prev === next) return;
    writeFileSync(EXECUTORS_PATH, next, "utf8");
    // A stamp rather than a printed marker: the shell reads it to decide whether the Coordinator
    // needs restarting, and a marker on stdout would have to be filtered back out of the output the
    // user sees. The shell removes it either way, so it never accumulates.
    writeFileSync(`${EXECUTORS_PATH}.changed`, "", "utf8");
  } catch (err) {
    // Docker creates a missing bind-mount source as root, so on an install that started
    // containers before this directory existed, nothing running as the user can write here.
    // Say what to do about it: a silent failure here means the Coordinator keeps dispatching
    // from the example list in the image and every worker outside it is quietly unreachable.
    const msg = err instanceof Error ? err.message : String(err);
    console.error(`  ! could not write executor profiles to ${EXECUTORS_PATH}: ${msg}`);
    if (/EACCES|EPERM/.test(msg)) {
      console.error(`  ! ${dirname(EXECUTORS_PATH)} is not writable by you — Docker created it as root.`);
      console.error(`  ! fix it with:  sudo chown -R "$(id -u):$(id -g)" ${dirname(EXECUTORS_PATH)}`);
      console.error("  ! then run:     datacore worker sync");
    }
    console.error("  ! until then the Coordinator dispatches from the example list in the image,");
    console.error("  ! and enabled workers outside that list will not be reached.");
  }
}

// ---- provisioning a worker the install never minted a credential for --------------------------
//
// The install generates the registry from the default profile only, so a family the bundle flags
// `inDefaultProfile: false` (agy) has no token and cannot be enabled. The old answer was "re-run
// the whole installer with DATACORE_LOCAL_FULL_WORKER_REGISTRY=1", which re-mints every catalogued
// identity — 29 of them — to use one. The Runtime can mint a single credential on request, so ask
// it: `agent-create` through the bundle's compose file, the same call the installer makes.
const WORKER_SCOPES = "events:read,events:write,facts:read,tasks:read,tasks:write";
const BUNDLE_DIR = process.env.DC_BUNDLE_DIR || "";
const COMPOSE_PROJECT = process.env.DC_COMPOSE_PROJECT || "datacore-local";

function composeRunner() {
  // `docker compose` on anything current, `docker-compose` on older installs. The bundle has a
  // third path for machines with neither, but it is for bringing a stack up, not for talking to
  // one that is already running, so a missing binary here means "cannot mint", not "try harder".
  for (const [bin, lead] of [["docker", ["compose"]], ["docker-compose", []]]) {
    const probe = spawnSync(bin, [...lead, "version"], { stdio: "ignore" });
    if (probe.status === 0) return (args) => spawnSync(bin, [...lead, "-p", COMPOSE_PROJECT, "-f", "docker-compose.yml", ...args], { cwd: BUNDLE_DIR, encoding: "utf8" });
  }
  return null;
}

function runtimeCli(run, args) {
  return run(["exec", "-T", "runtime", "/app/datacore", ...args]);
}

function mintToken(run, agentId) {
  // The Runtime CLI prints its JSON to stdout on success and to stderr on a refusal, so read both
  // rather than guessing: "already exists" is a refusal this function has to recognise and handle.
  const parse = (res) => {
    for (const text of [`${res.stdout || ""}`, `${res.stderr || ""}`]) {
      const start = text.indexOf("{");
      if (start < 0) continue;
      try { return JSON.parse(text.slice(start)); } catch { /* try the other stream */ }
    }
    return null;
  };
  let doc = parse(runtimeCli(run, ["agent-create", "--agent-id", agentId, "--scopes", WORKER_SCOPES]));
  // An identity left behind by an earlier install still exists in the Runtime but its token was
  // never written here, and a token cannot be read back — only reissued. This is the installer's
  // own behaviour for the same case.
  if (doc?.error && /already exists/i.test(doc.error.message || "")) {
    runtimeCli(run, ["agent-revoke", "--agent-id", agentId]);
    doc = parse(runtimeCli(run, ["agent-create", "--agent-id", agentId, "--scopes", WORKER_SCOPES]));
  }
  if (doc?.error) throw new Error(doc.error.message || "agent-create failed");
  if (!doc?.token) throw new Error("the Runtime returned no token");
  return doc.token;
}

// The entry the bundle would have written for this family, had the family been in the default
// profile. agy has no defaultModelAlias — the hosted manifest does not name one — so fall back to
// the first alias the bundle lists, which is what the full registry used to enable.
function provisionEntries(run, known, selAlias) {
  const made = [];
  for (const [fam, meta] of known) {
    const alias = selAlias || meta.defaultAlias || meta.aliases[0];
    if (!alias) throw new Error(`${fam} lists no model alias to enable`);
    if (selAlias && !meta.aliases.includes(selAlias)) {
      throw new Error(`${fam} has no model '${selAlias}'. It lists: ${meta.aliases.join(", ")}`);
    }
    const agentId = `${fam}@${alias}`;
    made.push({ cli: meta.cli, model_alias: alias, agent_id: agentId, phases: [...meta.phases], token: mintToken(run, agentId) });
  }
  return made;
}
// The bridge dispatches by phase, so an entry with no phases is an identity rather than a dispatch
// target: the MCP operator is one, and it carries cli:"claude-code" like any worker, so testing the
// cli field would drop it and take the client's MCP token with it. Phases are the real distinction.
// Identities are never candidates for enable/disable and are never pruned.
const isInfra = (w) => !(w.phases || []).length;
const familyOf = (w) => String(w.agent_id || "").split("@")[0];
const die = (...m) => { console.error(m.join("\n")); process.exit(1); };

// The bundle's own catalogue of worker families, read out of its minified config. This is the
// source of truth for which families are in the default profile and which alias each one defaults
// to; hardcoding either here would drift from the bundle on every release.
function families(path) {
  const out = new Map();
  if (!path || !existsSync(path)) return out;
  const s = readFileSync(path, "utf8");
  // The alias list for a family is a reference to a shared array, so collect those first. The file
  // is minified, which makes the names meaningless but the shape stable: `X=["opus","sonnet",...]`,
  // several per `var` statement.
  const arrays = new Map();
  for (const m of s.matchAll(/(\w+)=\[((?:"[^"]*",?)+)\]/g)) {
    arrays.set(m[1], m[2].split(",").map((x) => x.replace(/^"|"$/g, "")).filter(Boolean));
  }
  for (const m of s.matchAll(/agentFamily:"([^"]+)"/g)) {
    const next = s.indexOf('agentFamily:"', m.index + m[0].length);
    const seg = s.slice(m.index, next < 0 ? m.index + 2000 : Math.min(next, m.index + 2000));
    const pick = (re) => (seg.match(re) || [])[1];
    const aliasRef = pick(/modelAliases:(\w+)/);
    const phaseList = (seg.match(/phases:\[([^\]]*)\]/) || [])[1];
    out.set(m[1], {
      cli: pick(/cli:"([^"]+)"/),
      defaultAlias: pick(/defaultModelAlias:"([^"]+)"/),
      inDefault: /inDefaultProfile:(?:!0|true)/.test(seg),
      aliases: (aliasRef && arrays.get(aliasRef)) || [],
      // Needed to build a registry entry for a family the install never provisioned: the bridge
      // dispatches by phase, and an entry with no phases is read as an identity, not a worker.
      phases: phaseList ? phaseList.split(",").map((x) => x.replace(/^"|"$/g, "")).filter(Boolean) : [],
    });
  }
  return out;
}

// Ask the bundle to resolve and validate the settings just as the host worker bridge does.
function mergeModelAliases(fams) {
  const reader = join(BUNDLE_DIR, "support", "worker-models.js");
  const builtInsOnly = (reason) => console.error(`  ! Built-in model aliases only: ${reason}`);
  if (!existsSync(reader)) {
    builtInsOnly(`the bundle has no worker model settings reader at ${reader}.`);
    return;
  }

  const result = spawnSync(process.execPath, [reader, "--json"], {
    encoding: "utf8",
    env: { ...process.env, DATACORE_LOCAL_BUNDLE_DIR: BUNDLE_DIR },
  });
  let report;
  try {
    report = JSON.parse(result.stdout || "null");
    if (report?.status === "invalid" && typeof report.error === "string") {
      console.error(`  ! ${report.error}`);
      return;
    }
    if (result.status !== 0 || !["loaded", "absent"].includes(report?.status) ||
        !Array.isArray(report.additions) || !report.additions.every((entry) =>
          typeof entry?.family === "string" && typeof entry?.alias === "string")) {
      throw new Error("the bundle worker model settings reader returned an unexpected result.");
    }
  } catch (error) {
    builtInsOnly(result.error?.message || result.stderr?.trim() || error.message);
    return;
  }
  if (report.status === "absent") return;

  const added = [];
  for (const { family, alias } of report.additions) {
    const meta = fams.get(family);
    if (!meta || meta.aliases.includes(alias)) continue;
    // The minified configuration can reference one built-in array from several families.
    meta.aliases = [...meta.aliases, alias];
    added.push(`${family}@${alias}`);
  }
  return { path: report.path, added };
}

// Families the bundle knows about that this install has no token for. The registry generator writes
// the default profile only, so these exist in the catalog but were never provisioned — enabling one
// needs a token, which only the installer mints.
function unprovisioned(fams, catalogue) {
  const have = new Set(catalogue.filter((w) => w.token).map((w) => familyOf(w)));
  const out = [];
  for (const [fam, meta] of fams) if (!have.has(fam)) out.push([fam, meta]);
  return out;
}

// Pick one entry per family: the family's default alias when the catalogue names one and that
// alias exists, else the first entry the bundle listed for the family.
function onePerFamily(workers, fams, wantCli, selected = {}) {
  const chosen = [];
  const seen = new Set();
  for (const w of workers) {
    const fam = familyOf(w);
    if (seen.has(fam)) continue;
    const meta = fams.get(fam) || {};
    if (wantCli && !wantCli(w, meta, fam)) continue;
    const pinned = selected[fam] && workers.find((x) => x.agent_id === selected[fam]);
    const want = meta.defaultAlias;
    const pick = pinned || (want && workers.find((x) => familyOf(x) === fam && x.model_alias === want)) || w;
    seen.add(fam);
    chosen.push(pick);
  }
  return chosen;
}

const summarise = (ws) => {
  const dispatch = ws.filter((w) => !isInfra(w));
  for (const w of dispatch) console.log(`    ${w.agent_id}  [${(w.phases || []).join(", ")}]`);
  return dispatch.length;
};

if (!cmd || !registryPath) die("usage: worker-registry <prune|enable|disable|list> <registry> <catalogue> <config> [args]");
if (!existsSync(registryPath)) die(`no worker registry at ${registryPath}`);

const registry = read(registryPath);
registry.workers = registry.workers || [];
// An existing choices file is authoritative, even when damaged: never silently re-migrate it.
readState();

// Where the previous install's worker state can still be read from. Two kinds, deliberately kept
// apart: a *registry* lists the workers that were enabled, so it is evidence of a choice; a
// *catalogue* lists everything ever minted or provisioned, so it is only evidence of an identity
// (and its token). Reading choices out of a catalogue would silently enable every family whose CLI
// happens to be installed -- the opposite error from the one being fixed here.
const priorRegistries = [];
const priorCatalogues = [];
let priorVersionDir = null;
let priorReal = null;
let currentReal = null;
{
  const mirror = process.env.DATACORE_WORKER_PRIOR_REGISTRY || "";
  if (mirror) priorRegistries.push(mirror);

  const versionsDir = process.env.DATACORE_WORKER_VERSIONS_DIR || "";
  let currentBundle = process.env.DATACORE_WORKER_CURRENT_BUNDLE || "";
  if (!currentBundle && registryPath) {
    try { currentBundle = dirname(dirname(registryPath)); } catch {}
  }
  if (currentBundle) {
    try { currentReal = realpathSync(currentBundle); } catch { currentReal = currentBundle; }
  }
  if (versionsDir && existsSync(versionsDir)) {
    try {
      // Resolved, not compared as written. $ROOT/versions holds a `current` symlink alongside the
      // version directories, so the new bundle appears twice under two names; comparing the
      // unresolved path let it through as "the most recent prior version", and prune then
      // recovered the new bundle's own minted set from itself -- measured in CI run 40887743810,
      // where the prior source came back as versions/current/generated and found no agy at all.
      const seen = new Set();
      const prior = readdirSync(versionsDir)
        .map((name) => {
          try { return realpathSync(join(versionsDir, name)); } catch { return ""; }
        })
        .filter((dir) => {
          if (!dir || dir === currentBundle || dir === currentReal || seen.has(dir)) return false;
          seen.add(dir);
          try { return statSync(dir).isDirectory(); } catch { return false; }
        })
        .map((dir) => ({ dir, at: statSync(dir).mtimeMs }))
        .sort((a, b) => b.at - a.at)
        .slice(0, 1);
      if (prior.length > 0) {
        priorVersionDir = prior[0].dir;
        try { priorReal = realpathSync(priorVersionDir); } catch { priorReal = priorVersionDir; }
      }
      for (const { dir } of prior) {
        priorCatalogues.push(join(dir, "generated", "azure-worker-catalogue.json"));
        priorRegistries.push(join(dir, "generated", "azure-worker-registry.json"));
      }
    } catch {
      // No readable versions directory: fall back to the mirror alone.
    }
  }
}

// The catalogue is seeded from the registry the first time, before anything is pruned away, so the
// full minted set survives. Later runs keep whichever is larger: an upgrade rewrites the registry
// with all 29 again, and that must not shrink a catalogue, nor lose a token the registry alone has.
let catalogue = existsSync(cataloguePath) ? read(cataloguePath) : { ...registry, workers: [] };
catalogue.workers = catalogue.workers || [];
{
  const byId = new Map(catalogue.workers.map((w) => [w.agent_id, w]));
  // Current registry entries carry the bundle's latest tokens; the catalogue retains other IDs.
  for (const w of registry.workers) byId.set(w.agent_id, w);

  // And whatever the previous install had. Both the registry and the catalogue live in
  // $ROOT/current/generated, which belongs to the *versioned* bundle directory, so an upgrade
  // starts with neither: the catalogue is reseeded from the new bundle's minted set alone.
  //
  // That set is small. The bundle mints claude-code and codex only; `worker add agy` and
  // `worker add muse` PROVISION an identity, token and all, that no later bundle re-mints. So
  // after an upgrade those identities existed nowhere the code looked, and `prune` -- which
  // iterates the catalogue -- could not keep a family that was no longer in it. Measured on a
  // real 0.1.79 -> 0.1.80 upgrade: the catalogue came back with 5 entries, none of them agy,
  // and the agy worker the user had enabled was dropped whatever the predicate said.
  //
  // The mirror under $DATACORE_HOME is outside the bundle and carries the full entry, including
  // the token, so it is the one place a provisioned identity survives. Merge it back in.
  // Two sources, because neither alone is enough.
  //
  // The mirror works for a direct `datacore worker prune`, and NOT during an install: measured on
  // a real upgrade, the mirror still held both provisioned identities immediately before
  // install.sh ran, prune saw none of them, and running prune by hand against the same restored
  // mirror recovered them. The install regenerates the runtime registry from the new bundle's
  // minted set before it trims, so by the time prune reads the mirror it has already been
  // overwritten. Anything inside $DATACORE_HOME/runtime is therefore not a safe carrier here.
  //
  // The previous version's own directory is. $ROOT/current is a symlink into $ROOT/versions, and
  // an upgrade adds a directory rather than replacing one, so the outgoing version's registry and
  // catalogue are still on disk with their provisioned identities and tokens intact.
  //
  // Only the most recent prior version is consulted. Going further back would resurrect workers
  // somebody disabled two versions ago, which is the opposite of honouring a choice.
  let recovered = 0;
  {
    // The choices file first: it is the only source an install does not rewrite.
    const st = readState();
    for (const w of (st && st.identities) || []) {
      if (!w || !w.agent_id || byId.has(w.agent_id)) continue;
      byId.set(w.agent_id, w);
      recovered += 1;
    }
  }
  for (const src of [...priorCatalogues, ...priorRegistries]) {
    if (!src || !existsSync(src)) continue;
    try {
      for (const w of read(src).workers || []) {
        if (!w || !w.agent_id || byId.has(w.agent_id)) continue;
        byId.set(w.agent_id, w);
        recovered += 1;
      }
    } catch {
      // Unreadable source: skip it rather than fail an install.
    }
  }
  if (recovered) console.log(`  recovered ${recovered} worker identity/identities from the previous install`);

  catalogue.workers = [...byId.values()];
  if (cataloguePath) write(cataloguePath, catalogue);
}

const fams = families(configPath);

// ---- model alias settings: `datacore worker model add|remove|list` -----------------------------
//
// The settings file (worker-models.json) belongs to the bundle's reader, which is the only judge of
// what is valid; this block never re-implements its rules. It builds the whole candidate file, hands
// it to the reader at a temporary path in the same directory, and renames it over the real file only
// when the reader accepts it. A refusal at any point unlinks the temporary file and leaves the real
// one byte-identical. The checks made here first (unknown family, built-in alias, duplicate, alias
// or model spelling) exist only to give a plainer message than the reader's.
if (cmd === "model") {
  const [op, mFamily, mAlias, mModel, mEffort] = rest;
  const target = process.env.DC_WORKER_MODELS_PATH || "";
  const reader = join(BUNDLE_DIR, "support", "worker-models.js");
  const SAFE = /^[A-Za-z0-9][A-Za-z0-9._:+\/-]*$/;
  if (!target) die("Cannot tell where the worker model settings file lives (no data directory).");
  if (!BUNDLE_DIR || !existsSync(reader)) {
    die(`This bundle has no worker model settings reader at ${reader}.`,
      "  Model aliases need a Local Edition bundle that ships it, so nothing was written.",
      "  Update Datacore (datacore update), then try again.");
  }

  const askReader = (path) => {
    const res = spawnSync(process.execPath, [reader, "--json"], {
      encoding: "utf8",
      env: { ...process.env, DATACORE_LOCAL_BUNDLE_DIR: BUNDLE_DIR, DATACORE_WORKER_MODELS_PATH: path,
             DATACORE_HOME: process.env.DC_DATA_HOME || process.env.DATACORE_HOME || "" },
    });
    let report = null;
    try { report = JSON.parse(res.stdout || "null"); } catch { /* handled below */ }
    if (report?.status === "invalid") return { error: typeof report.error === "string" ? report.error : "the settings were rejected" };
    if (res.status !== 0 || !["loaded", "absent"].includes(report?.status) || !Array.isArray(report.additions) ||
        !report.additions.every((e) => typeof e?.family === "string" && typeof e?.alias === "string")) {
      return { error: res.error?.message || res.stderr?.trim() || "the bundle worker model settings reader returned an unexpected result." };
    }
    return { report };
  };

  // Current file: absent is an empty list; a file this command cannot parse is never overwritten.
  let doc = { version: 1, models: [] };
  const fileExists = existsSync(target);
  if (fileExists) {
    try {
      doc = read(target);
      if (!doc || Array.isArray(doc) || typeof doc !== "object" || !Array.isArray(doc.models)) throw new Error("not a settings document");
    } catch {
      die(`Cannot read worker model settings at ${target}: it is not a valid settings file.`,
        "  The file was left unchanged. Fix or remove it, then try again.");
    }
  }
  const entryName = (e) => `${e?.family}@${e?.alias}`;

  if (op === "list") {
    const got = askReader(target);
    if (got.error) die(`Worker model settings at ${target} are not usable:`, `  ${got.error}`);
    const adds = got.report.additions;
    if (got.report.status === "absent" || !adds.length) {
      console.log(`  No model aliases configured (${got.report.path || target}).`);
      console.log("  Add one:  datacore worker model add <family> <alias> --model <id>");
      process.exit(0);
    }
    // Only these four fields are ever printed, whatever else an entry or the file carries.
    const fromFile = new Map((doc.models || []).map((e) => [entryName(e), e]));
    const cell = (v) => (typeof v === "string" && v ? v : "-");
    const rows = adds.map((e) => {
      const f = fromFile.get(entryName(e)) || {};
      return [e.family, e.alias, cell(e.model ?? f.model), cell(e.effort ?? f.effort)];
    });
    const head = ["FAMILY", "ALIAS", "MODEL", "EFFORT"];
    const w = head.map((h, i) => Math.max(h.length, ...rows.map((r) => r[i].length)));
    const line = (r) => "  " + r.map((c, i) => c.padEnd(w[i])).join("  ").trimEnd();
    console.log(`Model aliases from ${got.report.path || target}:`);
    console.log(line(head));
    for (const r of rows) console.log(line(r));
    process.exit(0);
  }

  if (op !== "add" && op !== "remove") die("usage: datacore worker model add|remove|list");
  if (!mFamily || !mAlias) {
    die(`usage: datacore worker model ${op} <family> <alias>${op === "add" ? " --model <id> [--effort <value>] [--enable]" : ""}`);
  }
  const meta = fams.get(mFamily);
  if (op === "add") {
    if (!meta) {
      die(`'${mFamily}' is not a worker family this bundle knows.`,
        `  Known families: ${[...fams.keys()].join(", ") || "(none)"}`);
    }
    if (!SAFE.test(mAlias) || mAlias.length > 120) die(`'${mAlias}' is not a usable alias name: use letters, digits and . _ - only.`);
    if (meta.aliases.includes(mAlias)) die(`'${mAlias}' is already a built-in model alias of ${mFamily}.`, "  Choose a different alias name.");
    if (!mModel) die("Missing --model <id>: say which model this alias runs.");
    if (!SAFE.test(mModel) || mModel.length > 200) die(`'${mModel}' is not a usable model id.`);
    if (mEffort && !SAFE.test(mEffort)) die(`'${mEffort}' is not a usable effort value.`);
    if (doc.models.some((e) => e?.family === mFamily && e?.alias === mAlias)) {
      die(`${mFamily}@${mAlias} is already configured.`, `  Remove it first: datacore worker model remove ${mFamily} ${mAlias}`);
    }
    const entry = { family: mFamily, alias: mAlias, model: mModel };
    if (mEffort) entry.effort = mEffort;
    doc.models = [...doc.models, entry];
  } else {
    if (!doc.models.some((e) => e?.family === mFamily && e?.alias === mAlias)) {
      die(`${mFamily}@${mAlias} is not a configured model alias.`, "  See: datacore worker model list");
    }
    const id = `${mFamily}@${mAlias}`;
    const state = readState();
    const enabled = registry.workers.some((w) => w.agent_id === id) || (state?.selected || {})[mFamily] === id;
    if (enabled) {
      die(`${id} is enabled. Disable it first, then remove the alias:`,
        `  datacore worker remove ${id}`, `  datacore worker model remove ${mFamily} ${mAlias}`);
    }
    doc.models = doc.models.filter((e) => !(e?.family === mFamily && e?.alias === mAlias));
  }

  // Candidate beside the real file (same directory, so the rename is atomic), private from the first
  // byte, judged by the bundle's reader, then renamed over the real file.
  const tmp = `${target}.tmp-${process.pid}`;
  // process.exit() skips finally blocks, so every refusal goes through bail() to drop the candidate.
  const bail = (...m) => { try { unlinkSync(tmp); } catch { /* never created */ } die(...m); };
  try {
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(tmp, JSON.stringify(doc, null, 2) + "\n", { encoding: "utf8", mode: 0o600 });
    chmodSync(tmp, 0o600);
  } catch (err) {
    bail(`Could not stage the new settings next to ${target}: ${err.message}`, "  Nothing was changed.");
  }
  const got = askReader(tmp);
  if (got.error) {
    bail("The bundle rejected this change, so nothing was written:", `  ${got.error}`,
      `  ${fileExists ? "The existing settings file was left unchanged." : "No settings file was created."}`);
  }
  const names = new Set(got.report.additions.map(entryName));
  if (names.has(`${mFamily}@${mAlias}`) !== (op === "add")) {
    bail(`The bundle reader did not ${op === "add" ? "accept" : "drop"} ${mFamily}@${mAlias}, so nothing was written.`);
  }
  try {
    renameSync(tmp, target);
  } catch (err) {
    bail(`Could not replace ${target}: ${err.message}`, "  The existing settings file was left unchanged.");
  }
  console.log(`  ${op === "add" ? "added" : "removed"} model alias ${mFamily}@${mAlias} (${target})`);
  process.exit(0);
}

const modelSettings = cmd === "enable" || cmd === "list" ? mergeModelAliases(fams) : undefined;

if (cmd === "sync") {
  // Executor profiles are a pure function of the registry, but they used to be written only as a
  // side effect of writeRegistry() -- so an install whose registry came from the bundle's own
  // generator produced none at all, the Coordinator fell back to the example list baked into the
  // image, and every worker outside that list was undispatchable. Regenerating them from whatever
  // the registry currently says makes the two consistent no matter how the registry got there.
  writeExecutors(registry);
  const n = (registry.workers || []).filter((w) => !isInfra(w)).length;
  console.log(`  executor profiles synced for ${n} worker(s)`);
  process.exit(0);
}

if (cmd === "list") {
  // Report against the copy the bridge actually reads. A mismatch between the two means something
  // wrote one without the other — the bundle regenerating its copy on upgrade, or an older version
  // of this command — and it shows up as workers that are listed but never dispatched to.
  const ids = (ws) => new Set(ws.filter((w) => !isInfra(w)).map((w) => w.agent_id));
  const mine = ids(registry.workers);
  const stale = MIRRORS.filter((p) => {
    try {
      const theirs = ids(read(p).workers || []);
      return theirs.size !== mine.size || [...mine].some((x) => !theirs.has(x));
    } catch { return false; }
  });
  if (stale.length) {
    console.log("  ! another copy of the registry disagrees with this one:");
    for (const p of stale) console.log(`    ${p}${p === RUNTIME ? "   (the bridge dispatches from this one)" : ""}`);
    console.log("    Run: datacore worker prune   (rewrites every copy)");
  }
  const enabled = summarise(registry.workers);
  const avail = catalogue.workers.filter((w) => !isInfra(w) && w.token).length - enabled;
  console.log(`  ${enabled} enabled, ${avail} more available (datacore worker add <name>)`);
  const missing = unprovisioned(fams, catalogue.workers);
  if (missing.length) {
    console.log(`  ${missing.length} family/families this install has no token for:`);
    for (const [fam, meta] of missing) {
      const aliases = meta.aliases.length ? `${meta.aliases.length} model(s)` : "no models listed";
      console.log(`    ${fam}  (${meta.cli || "unknown cli"}, ${aliases})`);
    }
    console.log("  `datacore worker add <name>` provisions one of these for you.");
  }
  if (modelSettings?.added.length) {
    console.log(`  Model aliases from ${modelSettings.path || "worker-models.json"}:`);
    for (const name of modelSettings.added) console.log(`    ${name}`);
  }
  process.exit(0);
}

if (cmd === "prune") {
  // rest = CLI binaries that resolve on this machine, as the family `cli` names them.
  const present = new Set(rest.filter(Boolean));
  const lanes = bridgeLanes();

  let beforeIds = null;
  const prevWorkersMap = new Map();
  if (priorVersionDir) {
    const prevRegPath = join(priorVersionDir, "generated", "azure-worker-registry.json");
    if (existsSync(prevRegPath)) {
      try {
        const prevDoc = read(prevRegPath);
        for (const w of (prevDoc && prevDoc.workers) || []) {
          if (w && w.agent_id && !isInfra(w)) {
            prevWorkersMap.set(w.agent_id, w);
          }
        }
        beforeIds = new Set(prevWorkersMap.keys());
      } catch {}
    }
  }

  // Families the user went out of their way to enable. install.sh runs `prune` on EVERY install,
  // upgrades included, and an upgrade re-mints the registry with the full set -- so a prune that
  // keeps only default-profile families deleted, on every upgrade, exactly the workers somebody
  // had chosen. All four opt-in families were affected (agy, agy-review, muse-worker,
  // muse-review): `datacore worker add muse` worked, dispatched, and was gone after the next
  // install with nothing printed. A success message for work later undone.
  //
  // A choice is read from the previous install's REGISTRY -- the mirror under $DATA_HOME for a
  // direct `datacore worker prune`, and the outgoing version directory during an install, where
  // the mirror has already been overwritten by the time prune runs (see priorRegistries). An
  // entry with no phases is an identity rather than a dispatch target, so it is not a choice. A
  // fresh install has neither source and this set is empty, exactly the old behaviour.
  // Three diagnoses of this bug were wrong because the install path was inferred from a local
  // replay rather than measured. DATACORE_WORKER_DEBUG=1 makes prune state what it resolved, so
  // the next wrong guess costs one CI run instead of a release. The CI upgrade job sets it.
  const debug = process.env.DATACORE_WORKER_DEBUG === "1";
  if (debug) {
    console.log("  [debug] registryPath   :", registryPath);
    console.log("  [debug] cataloguePath  :", cataloguePath, existsSync(cataloguePath) ? "(exists)" : "(absent)");
    console.log("  [debug] versions dir   :", process.env.DATACORE_WORKER_VERSIONS_DIR || "<unset>",
                existsSync(process.env.DATACORE_WORKER_VERSIONS_DIR || "") ? "(exists)" : "(absent)");
    console.log("  [debug] current bundle :", process.env.DATACORE_WORKER_CURRENT_BUNDLE || "<unset>");
    try {
      const vd = process.env.DATACORE_WORKER_VERSIONS_DIR || "";
      if (vd && existsSync(vd)) for (const n of readdirSync(vd)) {
        console.log("  [debug]   version dir :", n, new Date(statSync(join(vd, n)).mtimeMs).toISOString());
      }
    } catch (e) { console.log("  [debug]   version dir listing failed:", e.message); }
    for (const src of priorCatalogues) console.log("  [debug] prior catalogue:", src, existsSync(src) ? "(exists)" : "(absent)");
    for (const src of priorRegistries) console.log("  [debug] prior registry :", src, existsSync(src) ? "(exists)" : "(absent)");
    console.log("  [debug] CLIs present   :", [...present].join(", ") || "<none>");
    console.log("  [debug] catalogue has  :", catalogue.workers.filter((w) => !isInfra(w)).map((w) => w.agent_id).join(", ") || "<none>");
  }

  // The choices file, when there is one, is the whole answer -- including when it says the user
  // enabled nothing. Falling back to the version directories as well would undo every removal,
  // because the outgoing version's registry still lists what was enabled before it.
  const chosen = new Set();
  const state = readState();
  if (state) {
    for (const fam of state.chosen) if (fam) chosen.add(String(fam));
    if (debug) console.log("  [debug] choices file   :", STATE_PATH, "(authoritative)");
  } else {
    // No choices file: an install that predates it. Migrate once, from the previous version's
    // REGISTRY -- what was enabled -- and never from its catalogue, which lists everything minted.
    // prune writes the choices file below, so this runs at most once per install root.
    if (debug) console.log("  [debug] choices file   :", STATE_PATH || "<unset>", "(absent - migrating)");
    for (const priorPath of priorRegistries) {
      if (!priorPath || !existsSync(priorPath)) continue;
      try {
        for (const w of read(priorPath).workers || []) {
          if (isInfra(w) || !(w.phases || []).length) continue;
          const fam = String(w.agent_id || "").split("@")[0];
          if (fam) chosen.add(fam);
        }
      } catch {
        // An unreadable source must not stop an install. Skipping it leaves `chosen` smaller, at
        // worst empty, which prunes to the default profile -- what it did before any of this.
      }
    }
  }

  if (debug) console.log("  [debug] chosen families:", [...chosen].join(", ") || "<none>");

  // What the migration learned has to be persisted as intent, not just whatever ends up enabled.
  // Measured in CI run 40889424187: the migration derived six families and the choices file came
  // back with only the two whose CLI was installed on the runner, so a family chosen on the old
  // version but temporarily absent from $PATH would have been forgotten for good. Families in the
  // bundle's default profile are left out: they need no record, and recording them would resist a
  // later release that intentionally drops one from the default set.
  const migrated = state ? [] : [...chosen].filter((f) => {
    const meta = fams.get(f);
    return meta ? !meta.inDefault : true;
  });

  const disabled = new Set((state && state.disabled) || []);
  const keep = onePerFamily(catalogue.workers, fams, (w, meta, fam) => {
    if (isInfra(w) || disabled.has(fam)) return false;
    const cli = meta.cli || w.cli;
    // The default profile, an explicit choice, or an enabled in-bridge lane. A choice outranks the
    // default: the user asked. A lane's key and flag in the bundle .env are the same kind of ask.
    if (!meta.inDefault && !chosen.has(fam) && !lanes.has(cli)) return false;
    return present.has(cli) || lanes.has(cli);      // and the CLI (or the enabled lane) is there
  }, (state && state.selected) || {});
  registry.workers = [...catalogue.workers.filter(isInfra), ...keep];
  writeRegistry(registry, { choose: migrated });
  const n = summarise(registry.workers);
  console.log(`  ${n} worker(s) enabled of ${catalogue.workers.filter((w) => !isInfra(w)).length} the bundle minted`);

  if (beforeIds !== null && priorReal && currentReal) {
    const marker = readTransition();
    const skipComparison = Boolean(marker && marker.prior === priorReal && marker.current === currentReal);
    if (!skipComparison) {
      const afterIds = new Set(keep.map((w) => w.agent_id));
      const added = [...afterIds].filter((id) => !beforeIds.has(id)).sort();
      const removed = [...beforeIds].filter((id) => !afterIds.has(id)).sort();
      if (added.length > 0 || removed.length > 0) {
        console.log("  ! this update changed which workers are enabled:");
        for (const id of added) {
          console.log(`      + ${id}   (enabled now; was off)`);
        }
        const laneOnly = new Set();
        for (const id of removed) {
          const prevW = prevWorkersMap.get(id);
          const fam = (prevW && familyOf(prevW)) || id.split("@")[0];
          const meta = fams.get(fam) || {};
          const inCat = catalogue.workers.some((w) => w.agent_id === id);
          let reason = "";
          if (!inCat || !fams.has(fam)) {
            reason = "the identity is missing from the new bundle";
          } else if (disabled.has(fam)) {
            reason = "the family is in disabled";
          } else {
            const cli = meta.cli || (prevW && prevW.cli) || ((catalogue.workers.find((w) => w.agent_id === id) || {}).cli);
            const lane = BRIDGE_LANES.find((l) => l.cli === cli);
            if (lane && !lanes.has(cli)) {
              // An in-bridge lane has no CLI to be missing from PATH: it is off because its .env
              // opt-in is not (or no longer) satisfied. Names the variables, never their values.
              // A lane whose opt-in is still active was not turned off by it: the identity changed
              // (a new model alias), and it reports like any other family.
              reason = `its bundle .env opt-in is missing (${lane.flagVar} and a valid ${lane.keyVar}); see docs/CLI-AND-MODELS.md`;
              laneOnly.add(id);
            } else if (cli && !lane && !present.has(cli)) {
              reason = "the CLI is not on PATH";
            }
          }
          const suffix = reason ? `: ${reason}` : "";
          console.log(`      - ${id}   (was enabled; now off${suffix})`);
        }
        // `worker add` cannot turn an in-bridge lane back on, so it is not offered for one.
        const onlyLanes = removed.length > 0 && removed.every((id) => laneOnly.has(id));
        console.log("    keep a worker off for good: datacore worker remove <family>" +
          (onlyLanes ? "" : "; turn one back on: datacore worker add <id>"));
      }
      writeTransition(priorReal, currentReal);
    }
  }

  process.exit(0);
}

if (cmd === "enable" || cmd === "disable") {
  const sel = rest[0];
  if (!sel) die(`usage: datacore worker ${cmd === "enable" ? "add" : "remove"} <cli|family|family@alias>`);
  const [selName, selAlias] = sel.split("@");
  // The catalogue calls Claude Code's CLI `claude-code`, but every surface a user reads calls it
  // `claude`: the install summary says "no worker CLI installed (claude, codex, agy)", doctor
  // reports bridge_dispatch:launcher:claude, and `claude` is what they typed to install it. So
  // `datacore worker add claude` has to work, and before this map it died with
  // "No worker matches 'claude'" while `add codex` worked -- because codex's binary and catalogue
  // name happen to be the same string. This is the twin of the `case` that resolves _bin in the
  // shell half of this file; the CI job "the worker selector accepts the names users are shown"
  // asserts the two agree.
  const CLI_BIN = { "claude-code": "claude", codex: "codex", agy: "agy", muse: "muse" };
  // A selector names a CLI (codex, claude), a family (codex-review) or one exact worker
  // (codex-review@gpt-6-luna).
  const matches = (w) => {
    const fam = familyOf(w);
    const meta = fams.get(fam) || {};
    const cli = meta.cli || w.cli;
    const hit = fam === selName || cli === selName || w.cli === selName || CLI_BIN[cli] === selName;
    return hit && (!selAlias || w.model_alias === selAlias);
  };

  if (cmd === "disable") {
    const before = registry.workers.length;
    // Taken before the filter: these are the families to forget, the only ones a choices-file
    // write is allowed to drop.
    const state = readState();
    const chosen = new Set((state && state.chosen) || []);
    const saved = onePerFamily(catalogue.workers, fams,
      (w, meta, fam) => chosen.has(fam) || meta.inDefault, (state && state.selected) || {});
    const removable = [...registry.workers, ...saved];
    const forget = [...new Set(removable
      .filter((w) => !isInfra(w) && matches(w))
      .map((w) => String(w.agent_id || "").split("@")[0])
      .filter(Boolean))];
    registry.workers = registry.workers.filter((w) => isInfra(w) || !matches(w));
    if (registry.workers.length === before && !forget.length) die(`Nothing enabled matches '${sel}'. Run: datacore worker list`);
    writeRegistry(registry, { forget });
    console.log(`  disabled ${forget.length} worker family/families (${before - registry.workers.length} worker(s) were enabled)`);
    summarise(registry.workers);
    process.exit(0);
  }

  const known = [...fams].filter(([fam, meta]) =>
    fam === selName || meta.cli === selName || CLI_BIN[meta.cli] === selName);
  // Reject the whole request before minting anything if an exact alias is unknown.
  for (const [fam, meta] of known) {
    if (selAlias && !meta.aliases.includes(selAlias)) {
      die(`${fam} has no model '${selAlias}'. It lists: ${meta.aliases.join(", ")}`);
    }
  }
  // Keep cached credentials. Known families can only enable aliases accepted by the bundle and settings.
  const pool = catalogue.workers.filter((w) => {
    const meta = fams.get(familyOf(w));
    return !isInfra(w) && matches(w) && w.token && (!meta || meta.aliases.includes(w.model_alias));
  });
  const missing = known.filter(([fam]) => !pool.some((w) => familyOf(w) === fam));
  let made = [];
  if (missing.length) {
    // Provision only the requested families that lack credentials. A CLI request may include
    // both an existing implementation worker and a reviewer that has never been provisioned.
    const aliasNote = missing
      .map(([fam, meta]) => `${fam} (${meta.aliases.join(", ") || "no models listed"})`)
      .join("\n    ");
    const run = BUNDLE_DIR ? composeRunner() : null;
    if (!run) {
      die(
        `'${sel}' is a worker Datacore knows, but this install has no credential for it,\n` +
          `  and the Runtime is not reachable to mint one (no docker compose on PATH).\n\n` +
          `  Start the stack and try again:  datacore start\n\n  Matched:\n    ${aliasNote}`,
      );
    }
    try {
      made = provisionEntries(run, missing, selAlias);
    } catch (err) {
      die(
        `Could not provision '${sel}': ${err instanceof Error ? err.message : String(err)}\n\n` +
          `  The Runtime has to be running to mint a worker credential. Check: datacore status\n` +
          `  Start it and retry: datacore start\n\n  Matched:\n    ${aliasNote}`,
      );
    }
    // Retain the identities even if a later choice write fails, so retrying does not mint again.
    const byId = new Map(catalogue.workers.map((w) => [w.agent_id, w]));
    for (const w of made) byId.set(w.agent_id, w);
    catalogue.workers = [...byId.values()];
    write(cataloguePath, catalogue);
    pool.push(...made);
  }
  if (!pool.length) {
    const live = catalogue.workers.filter((w) => !isInfra(w));
    const names = [...new Set(live.map((w) => familyOf(w)))];
    const clis = [...new Set(live.flatMap((w) => {
      const cli = (fams.get(familyOf(w)) || {}).cli || w.cli;
      return [cli, CLI_BIN[cli]].filter(Boolean);
    }))];
    die(
      `No worker matches '${sel}'.\n` +
        `  By CLI:    ${clis.join(", ")}\n` +
        `  By family: ${names.join(", ")}\n` +
        `  Or one exact model, e.g. ${names[0]}@<model>  (see: datacore worker list)`,
    );
  }
  // Without an explicit alias, take one worker per family rather than every alias of it — the
  // whole point of this file is that `add codex` must not put eight more workers in the registry.
  const add = selAlias ? pool : onePerFamily(pool, fams);
  const have = new Set(registry.workers.map((w) => w.agent_id));
  const fresh = add.filter((w) => !have.has(w.agent_id));
  // The families the user just asked for, recorded whether or not anything changed in the
  // registry. An install predating the choices file can have a worker enabled and unrecorded, and
  // `worker add` on it reports "already enabled" and returns -- so without this the explicit ask
  // would never reach the file, and the next upgrade would treat it as a default-profile accident.
  const choose = [...new Set(add.map((w) => String(w.agent_id || "").split("@")[0]).filter(Boolean))];
  const selected = selAlias ? Object.fromEntries(add.map((w) => [familyOf(w), w.agent_id])) : {};
  const replacing = registry.workers.some((w) => choose.includes(familyOf(w)) && !add.some((x) => x.agent_id === w.agent_id));
  if (!fresh.length && !replacing && !made.length) {
    writeState({ choose, selected });
    console.log(`  already enabled: ${add.map((w) => w.agent_id).join(", ")}`);
    process.exit(0);
  }
  // One selected model per family, whether the user asks for an alias or the family default.
  registry.workers = [...registry.workers.filter((w) => !choose.includes(familyOf(w))), ...add];
  writeRegistry(registry, { choose, selected });
  console.log(`  ${made.length ? `provisioned ${made.length} credential(s) and ` : ""}enabled ${fresh.length} worker(s)`);
  summarise(registry.workers);
  process.exit(0);
}

die(`unknown command '${cmd}'`);
DATACORE_REGISTRY_JS
  # Variadic on purpose: `prune` takes one argument per installed CLI, and on a machine with none
  # it takes zero. Positional "$2" "$3" "$4" would trip `set -u` in exactly that case.
  _cmd="$1"; shift
  _rc=0
  # Choices live outside the bundle; old registries are migration input only when no choices
  # file exists. Pass paths by environment because prune's remaining arguments name CLIs.
  DATACORE_WORKER_STATE="$WORKER_STATE" \
  DATACORE_WORKER_TRANSITION="$WORKER_TRANSITION" \
  DATACORE_WORKER_PRIOR_REGISTRY="$RUNTIME_REGISTRY" \
  DATACORE_WORKER_VERSIONS_DIR="$ROOT/versions" \
  DATACORE_WORKER_CURRENT_BUNDLE="$(cd "$ROOT/current" 2>/dev/null && pwd -P || true)" \
  "$_bun" "$_js" "$_cmd" "$REGISTRY" "$CATALOGUE" "$BUNDLE_CONFIG" "$@" || _rc=$?
  rm -f "$_js"
  return $_rc
}

# ---------------------------------------------------------------- subcommand: add

cmd_add() {
  sel="${1:-}"

  if [ -z "$sel" ]; then
    say "Enabled now:"
    registry_tool list
    say ""
    _found=$(installed_clis | tr '\n' ' ')
    if [ -n "$_found" ]; then
      say "Worker CLIs installed on this machine: $_found"
      say "  Enable one:  datacore worker add codex"
    else
      say "No worker CLI found on this machine (looked for: claude, codex, agy, muse)."
      say "  Install one, then: datacore worker add <name>"
    fi
    say "  One model API:  datacore provider add meta"
    return 0
  fi

  # Enabling a worker whose CLI is absent is allowed — a machine can be prepared before the tool is
  # installed — but it will not dispatch until the binary resolves, so say so rather than imply
  # the worker is ready.
  _cli=$(printf '%s' "$sel" | cut -d@ -f1)
  case "$_cli" in
    claude-code|claude-worker|claude-review) _bin=claude ;;
    codex|codex-worker|codex-review)         _bin=codex ;;
    agy|agy-review)                          _bin=agy ;;
    muse|muse-worker|muse-review)            _bin=muse ;;
    *)                                       _bin='' ;;
  esac

  registry_tool enable "$sel" || exit $?
  if [ -n "$_bin" ] && ! command -v "$_bin" >/dev/null 2>&1; then
    warn "the '$_bin' command is not on PATH, so nothing will be dispatched to it yet"
  fi
  point_coordinator_at_generated_executors
  restart_coordinator_if_needed
  restart_bridge_if_running
  say "  Run: datacore worker list"
}

# ---------------------------------------------------------------- subcommand: list

cmd_list() {
  say "Workers the runtime will dispatch to:"
  registry_tool list

  if [ -d "$PROVIDERS_DIR" ]; then
    _any=0
    for _c in "$PROVIDERS_DIR"/*.json; do
      [ -f "$_c" ] || continue
      [ "$_any" = 0 ] && { say ""; say "Model API providers:"; _any=1; }
      printf '    %-18s model=%s\n' "$(read_field "$_c" name)" "$(read_field "$_c" model)"
    done
  fi

  # Two things gate dispatch besides the registry, and both are quiet failures, so name them here
  # rather than let the user discover an enabled worker that never picks anything up.
  say ""
  say "  Before anything is dispatched: the worker's CLI must resolve on PATH"
  say "  (check: datacore doctor), and the task's project must be mapped to a repository"
  say "  (check: datacore project list, map: datacore project link <project> <path>)."
}

# ---------------------------------------------------------------- subcommand: remove

cmd_remove() {
  _name="${1:-}"
  [ -n "$_name" ] || { say "Usage: datacore worker remove <name>" >&2; exit 2; }
  registry_tool disable "$_name" || exit $?
  point_coordinator_at_generated_executors
  restart_coordinator_if_needed
  restart_bridge_if_running
  say "  Run: datacore worker list"
}

# ---------------------------------------------------------------- subcommand: model

# Manage the model aliases in the bundle's worker model settings file. A new alias is not enabled
# until `worker add family@alias`; removing one never disables anything on its own.
model_usage() {
  cat >&2 <<'EOF'
Usage: datacore worker model <subcommand>

  list                                   show configured model aliases
  add <family> <alias> --model <id> [--effort <value>] [--enable]
                                         configure an alias; --enable also runs
                                         `datacore worker add <family>@<alias>`
  remove <family> <alias>                delete an alias that is not enabled
EOF
  exit 2
}

cmd_model() {
  _op="${1:-}"; [ $# -gt 0 ] && shift || true
  case "$_op" in
    list)
      [ $# -eq 0 ] || model_usage
      registry_tool model list ;;
    add)
      _fam=''; _alias=''; _model=''; _effort=''; _enable=0
      while [ $# -gt 0 ]; do
        case "$1" in
          --model)    [ $# -ge 2 ] || die "--model needs a value"; _model=$2; shift 2 ;;
          --model=*)  _model=${1#--model=}; shift ;;
          --effort)   [ $# -ge 2 ] || die "--effort needs a value"; _effort=$2; shift 2 ;;
          --effort=*) _effort=${1#--effort=}; shift ;;
          --enable)   _enable=1; shift ;;
          -*)         die "Unknown option for worker model add: $1" ;;
          *)
            if [ -z "$_fam" ]; then _fam=$1
            elif [ -z "$_alias" ]; then _alias=$1
            else die "worker model add takes one family and one alias; got extra argument: $1"
            fi
            shift ;;
        esac
      done
      [ -n "$_fam" ] && [ -n "$_alias" ] || model_usage
      registry_tool model add "$_fam" "$_alias" "$_model" "$_effort" || exit $?
      if [ "$_enable" = 1 ]; then
        # One name, through the normal enable path, reading the file this command just wrote.
        DATACORE_WORKER_MODELS_PATH="$WORKER_MODELS"; export DATACORE_WORKER_MODELS_PATH
        cmd_add "$_fam@$_alias"
      else
        say "  Enable it:  datacore worker add $_fam@$_alias"
      fi ;;
    remove)
      [ $# -eq 2 ] || model_usage
      registry_tool model remove "$1" "$2" ;;
    *) model_usage ;;
  esac
}

# ---------------------------------------------------------------- subcommand: prune

# Reset the registry to the lean default: one worker per family the bundle flags as in its default
# profile, for CLIs that are actually installed. The installer calls this; it is also the way back
# from having enabled too much.
cmd_prune() {
  # shellcheck disable=SC2046  # deliberate word splitting: one argument per installed CLI
  DC_BRIDGE_ENV_FILE=$(bridge_env_file)
  export DC_BRIDGE_ENV_FILE
  registry_tool prune $(installed_clis | tr '\n' ' ') || exit $?
  point_coordinator_at_generated_executors
  restart_coordinator_if_needed
  restart_bridge_if_running
}

# ---------------------------------------------------------------- usage

usage() {
  cat <<'EOF'
Usage: datacore worker <subcommand> [args...]

Subcommands:
  add [name]       enable a worker: a CLI (codex), a family (codex-review),
                   or one exact worker (codex-review@gpt-6-luna).
                   With no name, show what is enabled and what is available.
  list             show the workers the runtime will dispatch to
  remove <name>    disable a worker, including a saved choice whose CLI is absent
  prune            refresh the lean default plus your explicit choices, preserving
                   selected models; only installed CLIs are enabled. The
                   openai-api lane runs in the bridge and stays on while its
                   .env opt-in is set (see docs/CLI-AND-MODELS.md)
  model list|add|remove
                   manage model aliases in the bundle's worker model settings:
                     model list
                     model add <family> <alias> --model <id> [--effort <v>] [--enable]
                     model remove <family> <alias>
                   An added alias is enabled with `worker add <family>@<alias>`
                   (or --enable); remove refuses while it is enabled
  sync             regenerate the Coordinator's executor profiles from the
                   registry. The installer runs this for you; run it yourself
                   if `datacore doctor` reports executor_config:file_present

The catalogue keeps provisioned identities, so disabling a worker does not destroy its credential.
Enabling a worker not provisioned yet asks the running Runtime for its credential.
An exact model selection replaces that family's model and survives prune and upgrades.
Remove stays removed across prune and upgrades, including default-profile workers.
Add the family again to enable it; a temporarily missing CLI does not change your choices.

Datacore stores no credential for a worker CLI — it uses your own login for that tool. A model API
provider (datacore provider add) is the other kind, and there Datacore does hold the key.
EOF
  exit 0
}

# Regenerate executor profiles from the registry and make the Coordinator read them. Safe to run
# at any time and on every install: it rewrites only when the content actually changes.
cmd_sync() {
  registry_tool sync || exit $?
  point_coordinator_at_generated_executors
  restart_coordinator_if_needed
}

# ---------------------------------------------------------------- dispatch

subcmd="${1:-}"; [ $# -gt 0 ] && shift || true
case "$subcmd" in
  ''|-h|--help) usage ;;
  add)    cmd_add    "$@" ;;
  list)   cmd_list   "$@" ;;
  remove) cmd_remove "$@" ;;
  prune)  cmd_prune  "$@" ;;
  model)  cmd_model  "$@" ;;
  sync)   cmd_sync   "$@" ;;
  *) printf 'Unknown subcommand: %s\nRun: datacore worker --help\n' "$subcmd" >&2; exit 2 ;;
esac
