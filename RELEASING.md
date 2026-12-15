# Releasing

For maintainers. Users need nothing in this file.

Changing a helper in this checkout does not update an existing release asset. Stage and publish a
new release for the worker-choice and preflight fixes; do not claim the pinned release includes
them until its published assets actually carry them.

## Versioning

- Installer vX.Y.Z ships bundle X.Y.Z, and `make-release.sh` enforces it.
- In the release-cut PR, the release manager updates `PINNED_RELEASE` and the README's tagged
  install URLs, then stages the matching bundle and installer assets. For this cut, update them
  together to v0.1.97.
- A helper-only fix still requires cutting a bundle with the same number.
- 0.1.84–0.1.87 were skipped when the streams were aligned at 0.1.88.

## Releases with database migrations

Ship the database-aware installer with 0.1.97. Runtime 0.1.96 enforces the migration ledger, so it
cannot start on a database that has committed migrations 007 (run alarms) and 008 (bridge readiness).
When changing the bundle updater or its Compose commands, verify the installer still prevents the
bundle's internal rollback from restarting the previous stack after candidate launch. Publish
the updated `datacore`, `update-recovery.sh`, and `colima.sh` assets together with the 0.1.97 bundle.
The installer requires compatible wrapper and recovery scripts for an update with existing data
and the Colima helper on macOS.

Use this text in the Datacore 0.1.97 release notes.

> Local Edition updates and same-version reinstalls now snapshot the database and Coordinator
> configuration with the old stack stopped, including when updating from 0.1.95. A fresh install
> with no data skips the snapshot. Local Edition on macOS requires Colima. An update refuses
> if Docker Desktop still has Datacore containers, including stopped ones. If Docker Desktop is
> installed or configured but unreachable, the installer requires explicit confirmation that
> the containers were removed or Docker Desktop was uninstalled. If the installer cannot verify
> runtime access, shutdown, or the backup,
> it holds starts and prints how to retry. After a verified backup, an early failure can restart
> the previous release with its existing data. Once the candidate may have started, a failed
> update stops the stack and prints the backup path. Retry with `datacore update` to keep the
> existing database. If the previous bundle has a compatible restore helper, the installer also
> offers `datacore recover --restore-backup` to go back to the snapshot. The restore preserves the
> destination dispatch state, keeps the archive, and lifts the start hold once the previous
> version passes readiness. The command
> wrapper and macOS login agent block starts while recovery is pending. The installer retains
> the three most recent pre-update archives.

### Datacore 0.1.97 bundle handoff

Run the Startup callback before promoting the bundle's `current` link and writing
`.last-good-bundle`. Return an error if either commit step fails. The installer verifies both
after the bundle returns and then publishes its own `current` link and records the completed phase.

Explicit recovery invokes `restore-datacore-local.sh --installer-restore <archive> <physical-data-directory>`
from the previous bundle. The installer supplies the physical path recorded at backup time. The
helper must verify that this path still resolves to itself and that the bundle's current
`DATACORE_HOME`, resolved physically, matches it before replacing data. It must use the supplied
destination for the restore.

The helper must accept the stopped installer snapshot, a gzip tar archive rooted at the data
directory with no bundle manifest. It must preserve the destination dispatch state, handle
PostgreSQL ownership inside the container environment, return with services stopped, and retain
the archive. Exit `0` on success and `75` only when the attempt failed before changing live data.
Exit `75` returns a first attempt to the update hold. After an interrupted attempt, recovery
still requires a completed explicit restore. The helper must support rerunning the same explicit
restore after an interruption, including after partial replacement.

Advertise this contract with a side-effect-free `restore-datacore-local.sh --supports-installer-restore-v2`
probe that exits zero, including before any Docker setup. Stock 0.1.95 and 0.1.96 lack this
contract. Test against an installer archive with Coordinator config, a destination dispatch hold
set after the snapshot, and container-owned PostgreSQL data.

### macOS login launcher

Ship `bundle-capabilities.txt` at the root of each extracted release bundle, alongside
`install-macos-login-agent.sh`. The installer looks for the exact, case-sensitive line
`launcher-colima-pinned` in that file. Write one capability per line with LF line endings and
no leading or trailing spaces. Add this line to both architecture archives only after the
launcher meets the Colima and recovery requirements below. The installer checks the bundle
selected by `<install-root>/current` before registering the login agent or rearming a saved one.
Without the line, automatic login start stays off and users can run `datacore start` manually.

The installer, wrapper and bundle use the same Docker target on macOS. Resolve `REAL_HOME` from
the invoking user's password database record, for example with `id -P`. Set
`DOCKER_HOST=unix://$REAL_HOME/.colima/default/docker.sock` and unset `DOCKER_CONTEXT` in every
Docker and Compose child's environment. Accept an inherited `DOCKER_HOST` only when it exactly
matches that value. Ignore any inherited `DOCKER_CONTEXT`. A `HOME` override leaves the target
unchanged. Verify that the path is a socket and that `docker info` succeeds through that endpoint
before using it. When startup can bring up Colima, run
`env -u COLIMA_HOME colima start --profile default --activate=false` with `HOME` set to `REAL_HOME`.
If the socket remains unavailable, return exit code 1 with `[colima_unavailable]` and the start
command. Linux uses native Docker.

In `deploy/local-edition/support/launchd/start-datacore-local-login.ts`, resolve the install root
from `env.DATACORE_INSTALL_ROOT` when supplied. Otherwise derive it from the lexical bundle path.
For `<root>/current` or a bundle directly under `<root>`, use its parent. For
`<root>/versions/<bundle>`, use the parent of `versions`. Preserve the lexical `current`
component when determining the root so symlinked version directories work.

Before resolving Docker or starting Colima, use
`lstatSync(join(root, ".pre-update-backup"), { throwIfNoEntry: false })`. A returned stat,
including a dangling symlink or a marker in the `candidate-ready` phase, must log the message
below and return exit code 1. Let other filesystem errors abort startup.

```text
[rollback_recovery_pending] An interrupted Datacore update requires recovery.
Run: datacore recover
```

Repeat the check after `waitForDocker` and immediately before launching. For installer-managed
installs, run `<root>/bin/datacore start` with `DATACORE_INSTALL_ROOT` set to that root before
starting Colima. The wrapper takes the install lock, checks the marker again, and checks for a
competing Desktop stack before it starts Colima. Use the direct bundle start only for standalone
bundles that have neither an installer wrapper nor an explicit installer root. Before starting
Colima or launching a standalone bundle, issue a read-only `ps -a` against Docker Desktop's
`desktop-linux` context or macOS user socket to check for containers with the same Compose
project label. If any exist, return `[docker_desktop_stack_running]` and direct the user to remove
the containers using the README move guide. If the app or context exists and the daemon is
unreachable, keep automatic startup off. Use explicit CLI flags for these read-only Desktop
probes. Once a candidate may have launched, stop it on Colima during failure cleanup regardless
of Desktop's state. When an explicit installer root lacks its wrapper,
ask the user to repair the installed command and return an error.

Reject saved `HOME`, `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG`, `DOCKER_CERT_PATH`,
`DOCKER_TLS_VERIFY`, and Compose keys that select a project, file or daemon in macOS bundle `.env`
files. These include `COMPOSE_PROJECT_NAME`, `COMPOSE_FILE`, `COMPOSE_ENV_FILES`,
`COMPOSE_DISABLE_ENV_FILE`, `COMPOSE_PATH_SEPARATOR`, `COMPOSE_CONTEXT`, `COMPOSE_DOCKER_CONTEXT`
and `COMPOSE_DOCKER_HOST`. Match keys case-sensitively after trimming whitespace and an optional
`export` prefix. Return `[bundle_docker_target_override]` with the key and filename and omit the
assignment value. Preserve the Colima environment through bundle env loading. For installer-managed
macOS environments, save the project as `DATACORE_LOCAL_COMPOSE_PROJECT`. If an older installer
wrote `COMPOSE_PROJECT_NAME`, rename the key and keep its value to retain the existing project.

In `support/launchd/install-macos-login-agent.ts`, pass the resolved installer root into the plist
when it invokes the launcher. Add optional `installRoot` to `LaunchAgentOptions` and emit the
XML-escaped `DATACORE_INSTALL_ROOT` beside `PATH` in
`support/clients/config-files.ts`. The installer already supplies the correct root to the agent
installation command. In bundle tests, verify a pending marker causes zero Docker, Colima, and
start calls, a marker created during the Docker wait prevents the final start, and a custom
installer root uses its own wrapper and marker. Verify the active context is ignored, a conflicting
`DOCKER_HOST` is rejected, and running or stopped Desktop containers block startup.

## Why it is a script

`v0.1.79` was assembled by hand and shipped 7 of the 9 files it needed. `lib/project.sh` and
`lib/install-desktop-entry.py` were named in `install.sh`'s `CLI_FILES` and present in neither the
release assets nor `SHA256SUMS`.

Nothing failed loudly. `install.sh` correctly refuses to put an unverified file on PATH, so it
deleted both and printed one `not installed:` warning. The visible consequence was that
`datacore project` did not exist — the command the install summary names as the **first** next
step, and the one thing that has to be done before any work can be dispatched.

The same release listed `datacore-local-edition-arm64.tar.gz` in `SHA256SUMS` without attaching it,
so macOS on Apple Silicon — the only platform marked *tested* — could not install at all. And it was
left as a **draft**, which leaves its tag unpushed, so the `curl` command in the README returned
`404` for every user.

So the asset set is not written down twice. `make-release.sh` derives it from `install.sh`'s own
`CLI_FILES` and refuses to finish if the manifest does not cover every file.

## Steps

Build both architectures first. A release with one architecture 404s for everyone on the other.
Run these commands from the installer checkout and keep the same shell for the remaining steps.

```bash
VERSION=$(sed -n 's/^PINNED_RELEASE="\(.*\)"$/\1/p' install.sh)
sh make-release.sh "$VERSION" /path/to/bundle/latest/download
```

It stages into `dist/<version>/`, writes `SHA256SUMS`, verifies its own output, and prints the
upload commands. It refuses to:

- stage a version `install.sh` does not pin — users would fetch a different `install.sh` than the
  assets they get
- stage without both `amd64` and `arm64`
- stage when `CLI_FILES` names a file the repo does not have
- ship a bundle whose manifest version differs from the installer version, or has no readable manifest

It does not upload and does not publish. Both are deliberate.

```bash
REPO=david3xu/datacore-install
gh release upload "$VERSION" --repo "$REPO" "dist/$VERSION/"* --clobber
gh api "repos/$REPO/releases/tags/$VERSION" --jq '.assets[] | [.name, .state] | @tsv'
```

Before publishing, every staged asset must be present and have state `uploaded`. A failed upload
entry is not an attached file; retry it before making the release public.

```bash
gh release edit "$VERSION" --repo "$REPO" --draft=false --latest
```

## The last step is the one that is easy to forget

`--draft=false` publishes the release; `--latest` also makes the update command find it. Until
publication the tagged installer —

```bash
curl -fsSL "https://raw.githubusercontent.com/$REPO/$VERSION/install.sh"
```

— returns `404`. A draft release is fully visible to you and invisible to everyone else, which is
why this is worth checking from a logged-out client rather than from your own `gh`.

Verify after publishing:

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  "https://raw.githubusercontent.com/$REPO/$VERSION/install.sh"  # expect 200
test "$(gh api "repos/$REPO/releases/latest" --jq .tag_name)" = "$VERSION"
```

CI covers all of this in two jobs: *the pinned release is stated the same way everywhere* checks the
published release is reachable, not a draft, complete against `CLI_FILES`, and internally
consistent; *a release cannot ship without the files install.sh needs* checks `make-release.sh`
itself.
