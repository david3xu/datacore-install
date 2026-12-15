# Releasing

For maintainers. Users need nothing in this file.

Changing a helper in this checkout does not update an existing release asset. Stage and publish a
new release for the worker-choice and preflight fixes; do not claim the pinned release includes
them until its published assets actually carry them.

## Versioning

- Installer vX.Y.Z ships bundle X.Y.Z, and `make-release.sh` enforces it.
- A helper-only fix still requires cutting a bundle with the same number.
- 0.1.84–0.1.87 were skipped when the streams were aligned at 0.1.88.

## Releases with database migrations

Ship the database-aware installer with 0.1.97. Runtime 0.1.96 enforces the migration ledger, so it
cannot start on a database that has committed migrations 007 (run alarms) and 008 (bridge readiness).
When changing the bundle updater or its Compose commands, verify the installer still prevents the
bundle's internal rollback from restarting the previous stack before the database restore. The
stubbed install-flow suite covers the restore order and the failure path.

Use this text in the Datacore 0.1.97 release notes.

> Local Edition updates now save a pre-update backup of the database and Coordinator configuration.
> If startup fails, the installer restores that backup before restarting and verifying the previous
> release. This lets Runtime 0.1.96 start again even if 0.1.97 committed migrations 007 and 008. If
> the restore fails, the stack stays stopped and the installer prints the backup path and a manual
> restore command. The installer keeps the last three pre-update backups and skips the backup on a
> fresh install with no PostgreSQL data directory.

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
