# Datacore — install

Datacore gives your AI coding tools a shared memory: tasks, decisions, evidence and search that
persist across sessions and across tools. It runs entirely on your own machine.

This repository holds the installer and documentation. **It contains no Datacore source code.**

## Install

```bash
curl -fsSLO https://raw.githubusercontent.com/david3xu/datacore-install/v0.1.106/install.sh &&
sh install.sh
```

Downloading first lets the installer ask you to accept the licence in your terminal. You can
inspect it with `less install.sh` before running it.

The URL pins the Datacore installer and bundle. Host tools are versioned separately.
Set `DATACORE_VERSION=latest` when running the installer to track the newest Datacore release.

For unattended installation, read the [licence terms](EULA.md) first. If you accept them, set the
acceptance explicitly before piping the installer:

```bash
export DATACORE_ACCEPT_EULA=1
curl -fsSL https://raw.githubusercontent.com/david3xu/datacore-install/v0.1.106/install.sh | sh
```

## What's new in 0.1.106

This release adds `datacore worker model list` and `datacore worker model add`
for managing configured worker model aliases, lets `datacore worker` list and
enable those aliases, keeps an enabled `openai-api-worker` lane during installs
and updates, and accepts build-id bundle names during fix-forward update retries.
To upgrade from 0.1.105, run `datacore update`.
See the [v0.1.106 release notes](RELEASES/v0.1.106.md).

### Changes introduced in 0.1.98

This fix release restores Codex worker startup on macOS. To upgrade from 0.1.97, run
`datacore update`. See the [v0.1.98 release notes](RELEASES/v0.1.98.md).

### Changes introduced in 0.1.97

On macOS, Local Edition runs on Colima only. Startup and updates check other detected Docker
daemons for Datacore containers, including stopped containers and containers that mount any part
of the Datacore PostgreSQL data directory. The macOS bundle preserves the saved Compose project
name and enforces [strict `.env` rules](#macos-bundle-configuration).

Updates take a verified snapshot before launching the candidate. If the candidate may have started
before an update fails, the installer holds starts and lets you fix forward with the existing
database. Runtime adds durable run alarms and scopes worker context to the worker's launch.
See the [v0.1.97 release notes](RELEASES/v0.1.97.md) for the installer changes.

## Upgrade from 0.1.96

On macOS, use the default Colima profile. If Docker Desktop still has Datacore containers,
including stopped ones, remove them while preserving your data and backups. Keep Desktop reachable
so the installer can verify clearance. Follow the [Docker Desktop move guide](#move-an-existing-macos-install-from-docker-desktop-to-colima).

Once 0.1.106 is published, run `datacore update`. If Docker Desktop is stopped and you have
already verified that it has no Datacore containers, pass the clearance flag directly to the
0.1.106 installer for this first update. The 0.1.96 CLI rejects the flag. Use the same
`DATACORE_INSTALL_ROOT` if you set a custom install root.

```sh
curl -fsSL https://raw.githubusercontent.com/david3xu/datacore-install/v0.1.106/install.sh -o install.sh &&
sh install.sh --confirm-no-docker-desktop-stack
```

With the updated CLI installed, use `datacore update --confirm-no-docker-desktop-stack` if you
need the flag again.

### Upgrade from 0.1.95

Follow the same update procedure and keep the existing install root. On macOS, first set
`install_root` to the absolute path of that installation, enter the bundle with
`cd -P "$install_root/current"`, run `./stop-host-worker-bridge.sh`, and confirm the bridge
listener has stopped. The stock 0.1.95 backup command omits Coordinator configuration. The 0.1.106
installer includes it in the pre-update snapshot.

### Retry Claude Desktop registration

If the Claude Desktop config merge fails after promotion, the installer reports the error and the
promoted version. The new version stays running with dispatch held.

After fixing the reported error, set `install_root` to the absolute path of
the install you updated and run its retry command.

```sh
"$install_root/bin/retry-claude-desktop-registration"
```

The command uses the current bundle's generated snippet and reports the
result from the helper's exit code. Restart Claude Desktop after the merge succeeds.

## Update and recovery

The 0.1.106 installer checks free space, stops the previous stack, and snapshots its database and
Coordinator configuration before launching the candidate. Same-version reinstalls use the same
backup path. A fresh install with no data skips the backup. The installer keeps the three most
recent pre-update archives under `<install-root>/backups/`, including the archive in use.

If the installer cannot verify runtime access, shutdown, or the backup, it holds starts and
reports what to fix before running `datacore update` again. On Colima, an empty list of running
project containers counts as stopped, including after `docker compose down`. After a verified
backup, a failure before the candidate launches can restart the previous version with its existing
data. After a crash, `datacore recover` uses the recorded phase to restart the previous version,
finish a committed update, or stop an uncommitted candidate. The installer considers an update
committed once readiness passes, the bundle promotes `current`, and the candidate is recorded as
the last good version.

If the candidate may have started, `[update_failed_after_start]` names the retained pre-update
archive. The installer stops the candidate, keeps its data, and blocks ordinary start commands
and the macOS login agent until recovery succeeds. Runtime 0.1.96 cannot start against a database
that has committed the 0.1.97 migrations.

- `datacore update` retries with the same release or a newer one, using the existing database and
  keeping the original backup.
- If the previous bundle has a compatible restore helper, `datacore recover --restore-backup`
  goes back to the snapshot, replacing changes made since it was taken. The helper checks the
  recorded physical data directory, preserves the current dispatch state, and restores PostgreSQL
  with its container ownership. The installer starts the previous version, checks readiness,
  and then lifts the recovery hold. The archive is kept.

Stock 0.1.95 and 0.1.96 lack the compatible restore helper. If you came from either stock release,
keep the archive and retry with `datacore update`.

After SIGKILL or power loss, the candidate can continue serving its migrated database until
`datacore recover` or `datacore update` completes the update or puts it on hold. Writes accepted
in the meantime are kept unless you explicitly restore the pre-update backup.

Run `datacore recover` again if the macOS login agent needs to be reloaded. If a hard crash left
`<install-root>/.install-lock` behind, confirm the installer and its helpers have exited, remove the
empty lock directory with `rmdir`, then run `datacore recover`.

## What you need first

On **macOS**, Datacore Local Edition requires the Docker CLI and the default Docker profile of
[Colima](https://github.com/abiosoft/colima). Docker Desktop is unsupported.

```sh
brew install colima docker
env -u COLIMA_HOME colima start --profile default --activate=false
```

The installer and `datacore start` select the default Colima Docker socket under your
account's home directory. If the socket is missing, run the Colima start command above.
They ignore `DOCKER_CONTEXT` and reject a `DOCKER_HOST` pointing elsewhere. On **Linux**,
use native Docker Engine.

You do **not** need Node, Bun, Python, or any AI CLI installed to get started. Datacore's own
scripts run on Bun. If your machine has none, the installer puts a private copy in
`~/.datacore/bin`.

### macOS bundle configuration

Use LF line endings in the bundle `.env` and one assignment per line. Use an uppercase ASCII
key directly followed by `=`, with an optional `export ` prefix. If `[bundle_env_unparseable]`
appears, fix the reported line.

Remove `HOME`, all `DOCKER_*` assignments, and all `COMPOSE_*` assignments except
`COMPOSE_PROJECT_NAME`. The installer reports forbidden keys as `[bundle_docker_target_override]`.
Keep each key once to resolve `[bundle_env_duplicate_key]`. If `[bundle_env_project_conflict]`
appears, make the values of `COMPOSE_PROJECT_NAME`, `DATACORE_LOCAL_COMPOSE_PROJECT`, and
`DATACORE_COMPOSE_PROJECT` agree where those keys are set. Keep the saved `COMPOSE_PROJECT_NAME`
so Compose continues to address the same stack. Find the name with `docker compose ls` on Colima
or in the container's `com.docker.compose.project` label.

### Move an existing macOS install from Docker Desktop to Colima

1. While Docker Desktop is running, stop the Datacore stack there and remove its containers.
   You can use the Docker Desktop UI or run `docker --context desktop-linux compose down` from
   the installed bundle directory. Keep the existing data directory and any backups. Leave
   volume deletion disabled and disable any old startup job that could recreate the Desktop
   stack. Do this even if Docker Desktop is currently shut down, before starting with Colima.
2. Leave Docker Desktop reachable and run the updated installer against the same install
   root. The installer keeps the existing Datacore data directory and checks every detected
   competing socket for containers, including stopped ones. If it reports `[colima_unavailable]`,
   start the default Colima profile and retry.
3. Quit Docker Desktop after the installer records clearance.

`[docker_desktop_stack_present]` means another Docker daemon has Datacore containers,
including stopped containers. Complete step 1 before retrying. If you see
`[docker_desktop_unverified]`, open Docker Desktop or start the other daemon so the
installer can verify its container list. A successful verification records clearance in
`<install-root>/.docker-desktop-cleared`.

If the other daemon is stopped and you have already verified that it has no Datacore
containers, pass `--confirm-no-docker-desktop-stack` to record clearance and continue.
The installer checks reachable sockets on every invocation, even with the marker or flag.
A socket or probe error still blocks clearance.

For the [first update from 0.1.96](#upgrade-from-0196), pass the flag directly to the installer.

### Docker Desktop clearance on macOS

Both the installer and the bundle check for competing Docker daemons on every
call. They follow links when inspecting the default Colima socket at
`<OS-account-home>/.colima/default/docker.sock` and identify it by device and
inode. If the Colima socket is missing, the check reports `[colima_unavailable]`.

- Inspect `/var/run/docker.sock`, `~/.docker/run/docker.sock`,
  `~/.docker/desktop/docker.sock`,
  `~/Library/Containers/com.docker.docker/Data/docker.sock`,
  `~/Library/Containers/com.docker.docker/Data/docker.raw.sock`,
  `~/Library/Containers/com.docker.docker/Data/docker-cli.sock`, and every
  `unix://` endpoint in Docker context metadata under both `~/.docker` and
  `DOCKER_CONFIG` when set. Here `~` is the OS account home. Follow links,
  skip absent paths (`ENOENT`, `ENOTDIR`, or a dangling link), and skip sockets
  with Colima's device and inode. Any other stat error causes
  `[docker_desktop_unverified]`.
- Query each other socket at `/containers/json?all=1` for containers from
  every project, including stopped containers. A container causes
  `[docker_desktop_stack_present]` if any of these conditions apply.
  - Its `com.docker.compose.project` label matches the installed Compose
    project, `datacore-local`, or the bundle's legacy project if set.
  - Its image is `datacore-local-runtime`, `datacore-local-coordinator`, or
    `datacore-local-gateway`, including repository prefixes, tags, and digests.
  - A mount source overlaps `DATACORE_HOME/postgres` after resolving both
    paths, regardless of the mount destination. Strip a leading `/host_mnt`
    or `/run/desktop/mnt/host` from the source before resolving links.
    Equal paths, ancestors, and descendants overlap on path-component
    boundaries. Compare paths case-insensitively on macOS and case-sensitively
    on Linux.

  A refused connection means the daemon is stopped. An HTTP 200 response
  with no matching containers clears that daemon.
  A timeout, HTTP `000` after a connection, malformed response, or other
  transport or HTTP error causes `[docker_desktop_unverified]`.
- A stopped daemon requires a regular `<install-root>/.docker-desktop-cleared`
  marker. The same rule applies when no other daemon is reachable and an
  entry exists at `/Applications/Docker.app`, `~/Applications/Docker.app`,
  or `~/Library/Containers/com.docker.docker`. Bring the other daemon online,
  remove any Datacore containers while preserving their data, and retry the
  installer to verify clearance. If the daemon is stopped and you have already
  verified that it has no Datacore containers, run
  `datacore update --confirm-no-docker-desktop-stack` or pass the same flag
  to `install.sh`. The installer records clearance after successful
  verification or explicit confirmation of this stopped-daemon case.
- A marker or confirmation cannot override a Datacore container, a stat
  error, or a failed probe. A Colima-only Mac with no Docker Desktop traces
  passes without a marker.

## Platforms

Each release carries one archive per CPU architecture, because the bundle ships container images;
the installer picks by `uname -m`.

| | |
|---|---|
| macOS, Apple silicon | tested |
| Linux, x86_64 | tested on Ubuntu 24.04 |
| Linux, arm64 | same archive as Apple silicon; not yet tested on a Linux arm64 host |
| macOS, Intel | should work, untested |
| Windows | not supported |

On Linux, Docker must be usable by your own user. If `docker info` reports *permission denied*,
run Docker's post-install step — the installer tells you the command.

## What the installer does

1. Detects your platform and refuses clearly if it is unsupported
2. Starts your container runtime, or tells you exactly how to install one
3. Downloads the release archive and **verifies its SHA-256 before extracting**
4. Installs to `~/.datacore/versions/<version>` and points `current` at it, with your data in
   `~/.datacore/data` — set `DATACORE_HOME` to put it elsewhere, or to point a new install at data
   that already exists
5. Shows the licence terms and records your acceptance
6. Has Datacore generate its own configuration and service identities
7. Writes a stand-in worker project map, so nothing is dispatched into a directory you did not
   choose — you name the real repository yourself with `datacore project link`
8. Starts Datacore and waits until it reports healthy
9. Trims the worker registry to the CLIs you actually have, keeping the rest in a catalogue
10. Registers Datacore with every AI client it finds, and **verifies the connection works**
11. On macOS, sets Datacore to **start automatically at login** when the bundle declares Colima support
12. Prints the next steps in the order they matter, starting with whatever still blocks dispatch

Nothing is hand-edited. You will not be asked to open a file in an editor.

## After installing

```
✓ Datacore 0.1.106 is running

  Runtime    http://127.0.0.1:43123
  MCP        Claude Code
  Workers    2 enabled
  Projects   none mapped — nothing can be dispatched yet
  Gateway    off

  Next:  datacore project link <project> <path-to-repo>    (until then, nothing is dispatched)
  Then:  restart Claude Code, then ask it "what tasks do I have?"
  Later: datacore worker list    (see them), datacore worker add <name>    (enable more)
```

A minimal install is a complete product: memory, tasks and search inside your AI client. Model
execution is opt-in and configured later, only if you want it.

### Your first worker, start to finish

This is the whole path on a machine with no AI CLI yet, which is the usual starting point. The
output below is measured, not sketched.

**1. Install.** On a clean machine the summary ends like this:

```
  Runtime    http://127.0.0.1:43123
  MCP        not registered
  Workers    none — no worker CLI installed (claude, codex, agy)
  Projects   none mapped — nothing can be dispatched yet
```

That is a working install. Memory, tasks and search are already usable from an AI client; workers
are the opt-in part.

**2. Check it.** `datacore doctor` reports **no failures** on that machine:

```
summary: 18 ok, 0 fail, 0 warn, 6 skip (24 total)
  · SKIP bridge_dispatch:launcher:claude
  · SKIP bridge_dispatch:launcher:codex
  · SKIP bridge_dispatch:launcher:agy
```

The launcher checks are **skipped, not failed** — deliberately, because a machine without an AI CLI
is not a broken machine, and a diagnostic that shouts about a choice you have not made yet is
useless. A skip here means "no worker of this kind is enabled, so there is nothing to check".

**3. Install and log into an AI CLI.** Datacore dispatches to the CLI you already use — it does not
ship one. Install `claude` or `codex`, then **run it once yourself** and confirm it answers.
Datacore can only check that the command exists; it cannot tell an authenticated CLI from one that
will refuse on first use.

**4. Enable it.**

```bash
datacore worker add claude     # or: codex
datacore worker list           # confirm
datacore doctor                # bridge_dispatch:launcher:claude moves from SKIP to OK
```

Nothing needs reinstalling. `worker add` regenerates the Coordinator's executor profiles and
restarts the worker bridge for you — the two steps that would otherwise leave a worker enabled and
never dispatched to.

**5. Map a project.** Nothing is dispatched until the task's project points at a repository:

```bash
datacore project link my-project ~/Developer/my-repo
datacore project list
```

**6. Register your AI client.** If the CLI was not installed when Datacore was, no MCP entry was
written and the install says so (`MCP  not registered`). Re-run the installer — it is idempotent,
reuses the installed bundle and registers every AI client it now finds:

```bash
curl -fsSL https://raw.githubusercontent.com/david3xu/datacore-install/v0.1.106/install.sh | sh
```

Then restart the client and ask it *"what tasks do I have?"*. If it answers, the client connection
works. Complete one small task to verify worker dispatch and its result.

`datacore report` combines the configuration checks and the next command for any blocked check.
Its `ready` verdict is a preflight result: it does not test model login or run a task.

If something still does not dispatch, the three gates in [Workers](#workers) are the things to
check, in that order — and all three fail quietly, which is why they are listed there explicitly.

### Projects

A worker is dispatched **into a git repository**, and which one is decided by the task's project
name. Nothing is dispatched until that project is mapped:

```bash
datacore project list                                  # what is mapped, and whether it is usable
datacore project link my-project ~/Developer/my-repo   # map a project to its repository
datacore project unlink my-project                     # remove a mapping
```

The name is **yours to choose** — it is whatever you call the project when you create tasks, so you
can map it before a single task exists, and that is the right time to do it. What matters is that
the two agree afterwards: matching is **exact**, with no `default` entry and no wildcard, so a task
whose project is `my-project` needs a mapping spelled `my-project`. A mismatch fails with
`No worker workspace configured for project: <name>`, and `datacore project list` shows you the
spelling you actually have.

A fresh install has nothing to map yet, so it reports `none mapped` and says so in its summary
rather than looking ready. Earlier installs left `{"default":"<your home directory>"}` in the
bundle `.env` to satisfy a pre-flight check that rejects an empty map. That entry matched no real
project, so every dispatch failed — and had it matched, it would have handed a worker your whole
home directory. `datacore project link` clears it, and `datacore project list` calls it out if it
is still there.

### Workers

> **Per-CLI detail, and which models to put behind them:**
> [docs/CLI-AND-MODELS.md](docs/CLI-AND-MODELS.md) — what each CLI can and cannot do, how to run an
> open-weight model locally, and measured throughput for a 30 B model on Apple Silicon.

A worker is an AI coding CLI that Datacore dispatches work to. Datacore knows 29 combinations of
CLI × model × role, which is far more than anyone wants enabled — and far more credentials than
anyone wants minted. So the installer mints a token only for the lean set it enables: **one
implementation worker and one reviewer per CLI you actually have installed**, and only for the
families in Datacore's default profile. A stock install ends up with about five.

The other combinations are listed but have no credential yet. `datacore worker add` mints the one
it needs, on the spot, by asking the Runtime — so **the Runtime has to be running** to enable a
worker that was never provisioned. `datacore worker list` marks which families are in that state.

```bash
datacore worker list                       # what will be dispatched to
datacore worker add codex                  # enable a CLI (one worker, one reviewer)
datacore worker add codex-review@gpt-6-sol # or one exact model
datacore worker remove agy                 # disable
datacore worker model list                 # list configured model IDs (docs/CLI-AND-MODELS.md)
datacore worker model add codex-worker my-model --effort high
datacore worker prune                      # refresh available workers; keep your choices
```

Your enabled and disabled families, including an exact model selection, are kept across prune and
upgrades. A temporarily missing CLI makes its workers unavailable without forgetting the choice.
`worker remove` clears that choice even while the CLI is unavailable; `worker add` enables it again.

```bash
datacore worker sync                       # regenerate executor profiles from the registry
```

**Installed an AI CLI after Datacore?** That is the common order — Datacore has no workers to
enable until a CLI exists on `PATH`, so a first install on a clean machine reports
`Workers  none — no worker CLI installed`. Install the CLI, log into it, then:

```bash
datacore worker add claude                 # or: codex
datacore worker list                       # confirm it is there
```

There is nothing else to do and no need to reinstall. `worker add` regenerates the Coordinator's
executor profiles and restarts the worker bridge itself, which are the two steps that would
otherwise leave a worker enabled but never dispatched to.

Three things gate dispatch besides the registry, and all three fail quietly:

1. **The worker's CLI has to resolve on `PATH`.** `datacore doctor` checks this.
2. **That CLI has to be logged in.** Datacore only checks that the command exists — it cannot tell
   an authenticated CLI from one that will refuse on first use. Run the CLI once yourself and
   confirm it answers before expecting Datacore to dispatch to it.
3. **The task's project has to be mapped to a repository.** `datacore project list` shows the
   mapping and `datacore project link` sets it — see [Projects](#projects) below.

A fourth used to fail quietly and no longer does: the Coordinator dispatches from executor
profiles, which the installer now generates from your registry on every install. If they are ever
missing, `datacore doctor` reports `executor_config:file_present` and `datacore worker sync`
rebuilds them.

### Front doors: any AI client, any model

A *front door* is the AI client you talk to. It reads the briefing, shapes tasks and wakes workers.
The installer connects Claude Code and Claude Desktop for you. Any other client that runs MCP
servers can be one too — Muse, Codex, Cursor, a local model's chat app — with whatever model it runs:

```bash
datacore connect muse --model muse-wonder-1.0 --write
muse-front-door
```

That gives the client its own identity (`muse-front-door`), so everything it does is attributed to it
and not to Claude, and writes a small launcher, `muse-front-door`, that starts Muse with the front
door attached to that one session. Plain `muse` stays an ordinary session.

Muse gets a launcher rather than an entry in its settings because Datacore also runs Muse as a
worker, and a worker run loads every server in those settings. An entry there would hand each
autonomous worker the front door's identity, and Muse refuses the worker's own Datacore server when
a server of that name is already defined, so no Muse worker could run at all. Earlier versions of
this command wrote that entry; running it again takes the entry back out.

For a client Datacore does *not* run as a worker, `--write=<path to settings.json>` adds the entry to
its `mcpServers` settings, or leave `--write` off to have the entry printed.

The entry names a command, never a secret. The client's token stays in a private file
(`$DATACORE_HOME/front-doors.json`, mode 600) outside the versioned install, so upgrades keep it.

`--model` is a label for `datacore connect list` and nothing more. Datacore never launches a front
door, so it has no model to check and accepts any. A front door has exactly the same credential
scopes as a worker. What makes it a front door is the tool bundle its name routes to.

A front door directs workers but does not configure them. It can list workers and wake one for a
task. Adding, removing or changing a worker's model is `datacore worker`, on the machine itself.

`datacore connect list` shows what is connected; `datacore connect remove <name>` disconnects a
client and revokes its credential.

### Starting at login

On macOS the installer registers a login agent when the installed bundle declares support for
starting on Colima. Older bundles leave automatic login start off. Run `datacore start` manually
before opening your AI client.

```bash
DATACORE_SKIP_LOGIN_AGENT=1 ...   # install without it
datacore stop / datacore start    # control it by hand at any time
```

`datacore uninstall` removes the agent. On Linux no agent is installed; run `datacore start`
yourself, or add it to your own session startup.

### A second install on the same machine

Two installs must not share a Compose project, or the second one reconciles the first one's running
containers to its own configuration. Give each its own install root, data directory, project name
and port:

```bash
DATACORE_INSTALL_ROOT="$HOME/.datacore-staging" \
DATACORE_HOME="$HOME/.datacore-staging/data" \
DATACORE_COMPOSE_PROJECT=datacore-staging \
  sh install.sh
```

Each install's generated secrets live under its own data directory, and `datacore` reads the
project name back from the install it was run from, so `stop`, `start`, `doctor` and `update` all
act on the right stack.

## Commands

| | |
|---|---|
| `datacore status` | is it running, and what is enabled |
| `datacore doctor` | diagnose problems, with remediation |
| `datacore logs` | tail component logs |
| `datacore stop` / `start` | stop and start the stack |
| `datacore provider add <name>` | configure a model API key |
| `datacore project list` | the repository each project's workers are dispatched into |
| `datacore project link <project> <path>` | map a project to its repository |
| `datacore worker list` | the workers the runtime will dispatch to |
| `datacore worker add <name>` | enable a worker CLI, family, or one exact model |
| `datacore connect <name> [--model M]` | make any AI client a front door, with any model |
| `datacore connect list` | the front doors connected, and the model each was given |
| `datacore update [--confirm-no-docker-desktop-stack]` | upgrade in place or [fix forward](#update-and-recovery) after a failed update |
| `datacore recover [--restore-backup]` | recover an interrupted update or explicitly restore the pre-update backup |
| `datacore uninstall` | remove the containers, client entries, login agent and install |

## Giving Datacore model access

Two routes, and you can use either or both.

**An API key** — Datacore stores it in your system keychain and calls the provider itself:

```bash
datacore provider add meta
```

**An AI CLI you already pay for** — Datacore runs it as a worker, using your own login for that
tool:

```bash
datacore worker add codex
```

> **Datacore never stores your CLI credentials.** Your Claude or Codex login stays inside that
> tool, under your own account. Installing Datacore does not give it access to those accounts.

Either way, nothing is accepted until a real round trip succeeds. A key or CLI that cannot
actually answer is reported as a failure, not saved as configuration.

**A provider is not a worker.** `provider add` stores a key Datacore calls itself; `worker add`
enables a CLI Datacore dispatches tasks to. Adding a provider leaves `worker list` unchanged, and
work is only ever dispatched to workers. See
[docs/CLI-AND-MODELS.md](docs/CLI-AND-MODELS.md) for the full comparison, a third route (running an
open-weight model locally behind `provider add local`), and which model suits which role.

## Uninstalling

```bash
datacore uninstall
```

Removes the containers, the MCP entry this install added to your AI clients, the macOS login
agent, and the install itself. **Your data is kept** — the path is printed so you can keep or
remove it yourself.

```bash
datacore uninstall --purge-data     # also delete the data directory, after a y/N confirmation
datacore uninstall --purge-images   # also delete the three Datacore images (~1.5GB)
```

Add `--yes` to skip the confirmation in a script. Only a client entry pointing at *this* install is
removed, so a second install on another port keeps working.

Two deliberate refusals, because both directions of a wrong guess here are destructive:

- If this install's `.env` is gone, the uninstaller does not know which data directory is its own
  and will not guess at a shared default. It reports the data as unknown, and `--purge-data`
  stops rather than deleting someone else's. Name it explicitly to proceed:
  `DATACORE_HOME=/path datacore uninstall --purge-data`.
- `--purge-data` refuses any path that does not look like a Datacore data directory, so a
  mistyped `DATACORE_HOME` is rejected instead of erased.

Your previous Claude Desktop configuration is copied to
`claude_desktop_config.json.datacore-uninstall-backup` before the entry is removed, and kept. It
holds your other MCP servers, so it is yours to delete once you have checked the result.

## Support

Open an issue in this repository, and paste the output of `datacore doctor`. It prints one line
per check with the reason and the remediation, and never prints a key or a token — but it does
name local paths and ports, so read it before you post it.

## Releasing

For maintainers: [RELEASING.md](./RELEASING.md).

## Licence

See [EULA.md](./EULA.md). Datacore is distributed as a binary bundle. The source is not public.
