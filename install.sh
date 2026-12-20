#!/bin/sh
# Datacore installer.
#
# Usage:  curl -fsSL https://raw.githubusercontent.com/david3xu/datacore-install/main/install.sh | sh
#         (a pinned tag URL also works: .../<tag>/install.sh)
#
# Environment overrides:
#   DATACORE_VERSION        version to install (default: the release this installer ships with,
#                           printed below as PINNED_RELEASE; pass `latest` to track the newest)
#   DATACORE_RELEASE_BASE   base URL for release artifacts
#   DATACORE_INSTALL_ROOT   where versions are kept (default: ~/.datacore)
#   DATACORE_HOME           runtime data directory (default: ~/.datacore-local)
#   DATACORE_ACCEPT_EULA=1  skip the interactive licence prompt (CI)
#   DATACORE_COMPOSE_PROJECT         Compose project for this install (default: datacore-local).
#                                    Give a second install on the same machine its own, or it
#                                    reconciles the first install's containers to its own config.
#   DATACORE_SKIP_CLIENT_REGISTRATION=1  do not touch AI client config (proof runs)
#   DATACORE_SKIP_START=1   install and configure, but start no containers (proof runs)
#

set -eu

# The release this installer was cut with. Defaulting to `latest` made the install
# irreproducible by construction: the same command run on two days installed different
# software, and nothing recorded which. An installer fetched at a tag now installs the
# bundle from that same tag, so a command that worked once works the same way forever.
# Release tooling rewrites this line; `latest` remains available on request.
PINNED_RELEASE="v0.1.105"
VERSION="${DATACORE_VERSION:-$PINNED_RELEASE}"
RELEASE_BASE="${DATACORE_RELEASE_BASE:-https://github.com/david3xu/datacore-install/releases}"
INSTALL_ROOT="${DATACORE_INSTALL_ROOT:-$HOME/.datacore}"
case "$INSTALL_ROOT" in /*) ;; *) INSTALL_ROOT="$PWD/$INSTALL_ROOT" ;; esac
# Data lives under the install root by default, not in a fixed $HOME/.datacore-local. That shared
# path is what both the bundle's generator and this installer used to default to, so a second
# install silently adopted the first one's database. Set DATACORE_HOME explicitly to point a new
# install at existing data on purpose.
DATA_HOME="${DATACORE_HOME:-$INSTALL_ROOT/data}"
# The compose project is what names the containers, so two installs sharing one name share their
# containers: the second install's `up` adopts, recreates and stops the first install's runtime.
# Install root and data directory are already per-install; this was still a fixed constant, which
# left the isolation incomplete in the one place that decides what Docker actually operates on.
#
# Derived from the install root, with two deliberate exceptions. An install at the default root
# keeps the historical name, so upgrading the ordinary single install does not orphan the
# containers it already has. And an install whose .env already names a project keeps that name,
# for the same reason -- the value in .env is the one its running containers were created under.
compose_project_for_root() {
  if [ "$1" = "$HOME/.datacore" ]; then printf 'datacore-local'; return; fi
  _h=$(printf '%s' "$1" | { shasum -a 256 2>/dev/null || sha256sum 2>/dev/null; } | cut -c1-8)
  # Printed directly rather than through die(): this runs while the script is still setting up
  # its variables, before the helpers below are defined.
  if [ -n "$_h" ]; then printf 'datacore-local-%s' "$_h"
  else
    printf 'Neither shasum nor sha256sum is available, so a compose project name cannot be\n' >&2
    printf 'derived for an install at %s. Set DATACORE_COMPOSE_PROJECT to a name of your own.\n' "$1" >&2
    exit 1
  fi
}
COMPOSE_PROJECT="${DATACORE_COMPOSE_PROJECT:-}"
if [ -z "$COMPOSE_PROJECT" ] && [ -f "$INSTALL_ROOT/current/.env" ]; then
  COMPOSE_PROJECT=$(grep -E '^(DATACORE_LOCAL_COMPOSE_PROJECT|COMPOSE_PROJECT_NAME)=' "$INSTALL_ROOT/current/.env" 2>/dev/null \
                    | head -1 | cut -d= -f2- || true)
fi
[ -n "$COMPOSE_PROJECT" ] || COMPOSE_PROJECT=$(compose_project_for_root "$INSTALL_ROOT")
# The bundle's scripts resolve their compose project and workspace from this, so it has to be set
# before any of them run, not only when .env is written.
DATACORE_LOCAL_COMPOSE_PROJECT="$COMPOSE_PROJECT"; export DATACORE_LOCAL_COMPOSE_PROJECT
BIN_DIR="$INSTALL_ROOT/bin"
COLIMA_LIB="$BIN_DIR/lib/colima.sh"

# The bundle's own scripts run on bun, so a machine with only Docker cannot start Datacore.
# The installer provisions a private copy rather than asking the user to install a toolchain.
# Keep these in step with the bun the bundle's JavaScript was built with.
BUN_IMAGE="${DATACORE_BUN_IMAGE:-oven/bun:1.3}"
BUN_VERSION="${DATACORE_BUN_VERSION:-1.3.13}"

# Resolve our own directory before anything cd's: $0 may be relative, and later steps change
# the working directory. BUNDLE_DIR is the real versioned path; never drive the bundle through
# the 'current' symlink, because its own tooling re-points that symlink from basename($PWD).
SELF_DIR=""
[ -f "$0" ] && SELF_DIR=$(cd "$(dirname "$0")" 2>/dev/null && pwd) || true
BUNDLE_DIR=""
SUMS_FILE=""
PREVIOUS_DIR=""
PRE_UPDATE_BACKUP=""
BACKUP_DIGEST=""
UPDATE_STATE="$INSTALL_ROOT/.pre-update-backup"
INSTALL_LOCK=""
INSTALL_TMP_CREATED=0
CLI_STAGE=""
UPDATE_ACTIVE=0
UPDATE_RETRY_FLOOR=""
SNAPSHOT_IMAGE=""
TARGET_SUPPORTS_STARTUP_GATE=0
WORKERS_SUMMARY="left as generated"
CURL_RETRY_CHECKED=""
CURL_RETRY_FLAGS=""
# Declared here with the other install-wide state: the summary reads both, and under `set -u` an
# install that somehow reached it without prepare_env would abort on the unset name instead.
PROJECTS_MAPPED=0
PROJECTS_SUMMARY="not configured"

# ---------------------------------------------------------------- output helpers

if [ -t 1 ]; then B=$(printf '\033[1m'); D=$(printf '\033[2m'); R=$(printf '\033[0m'); else B=''; D=''; R=''; fi
say()  { printf '%s\n' "$*"; }
step() { printf '\n%s%s%s\n' "$B" "$*" "$R"; }

# ---------------------------------------------------------------- 1. platform

detect_platform() {
  os=$(uname -s); arch=$(uname -m)
  case "$os" in
    Darwin) PLATFORM_OS=macos ;;
    Linux)  PLATFORM_OS=linux ;;
    *) die "Unsupported operating system: $os" "Datacore supports macOS, and Linux where noted. See the README for current platform support." ;;
  esac
  case "$arch" in
    arm64|aarch64) PLATFORM_ARCH=arm64 ;;
    x86_64|amd64)  PLATFORM_ARCH=amd64 ;;
    *) die "Unsupported architecture: $arch" ;;
  esac
  ok "$PLATFORM_OS/$PLATFORM_ARCH"
}

# ---------------------------------------------------------------- 2. bun

# Linux: take the binary out of the official bun image. Docker is already required, the image
# carries a glibc build for the host architecture, and this needs no unzip and no package manager.
bun_from_docker() {
  _log=$(mktemp) || return 1
  if ! docker pull -q "$BUN_IMAGE" >"$_log" 2>&1; then
    BUN_FETCH_ERR="docker pull $BUN_IMAGE: $(tail -2 "$_log")"; rm -f "$_log"; return 1
  fi
  if ! _cid=$(docker create "$BUN_IMAGE" 2>"$_log"); then
    BUN_FETCH_ERR="docker create $BUN_IMAGE: $(tail -2 "$_log")"; rm -f "$_log"; return 1
  fi
  if ! docker cp "$_cid:/usr/local/bin/bun" "$BIN_DIR/bun.new" >"$_log" 2>&1; then
    BUN_FETCH_ERR="docker cp: $(tail -2 "$_log")"
    docker rm -f "$_cid" >/dev/null 2>&1 || true
    rm -f "$_log"; return 1
  fi
  docker rm -f "$_cid" >/dev/null 2>&1 || true
  rm -f "$_log"
}

# macOS: the official zip. unzip ships with macOS, so nothing has to be installed first.
bun_from_release() {
  case "$PLATFORM_ARCH" in
    arm64) _zip=bun-darwin-aarch64 ;;
    amd64) _zip=bun-darwin-x64 ;;
    *) BUN_FETCH_ERR="no bun build for $PLATFORM_OS/$PLATFORM_ARCH"; return 1 ;;
  esac
  _tmp=$(mktemp -d) || return 1
  _url="https://github.com/oven-sh/bun/releases/download/bun-v$BUN_VERSION/$_zip.zip"
  if ! fetch "$_url" "$_tmp/bun.zip" 2>"$_tmp/err"; then
    BUN_FETCH_ERR="download $_url: $(tail -2 "$_tmp/err")"; rm -rf "$_tmp"; return 1
  fi
  if ! unzip -q -o -j "$_tmp/bun.zip" "$_zip/bun" -d "$_tmp" 2>"$_tmp/err"; then
    BUN_FETCH_ERR="unzip: $(tail -2 "$_tmp/err")"; rm -rf "$_tmp"; return 1
  fi
  mv "$_tmp/bun" "$BIN_DIR/bun.new" || { rm -rf "$_tmp"; return 1; }
  rm -rf "$_tmp"
}

ensure_bun() {
  if command -v bun >/dev/null 2>&1; then ok "bun $(bun --version 2>/dev/null)"; return; fi

  mkdir -p "$BIN_DIR"
  if [ -x "$BIN_DIR/bun" ] && "$BIN_DIR/bun" --version >/dev/null 2>&1; then
    PATH="$BIN_DIR:$PATH"; export PATH
    ok "bun $("$BIN_DIR/bun" --version) (private copy from an earlier install)"
    return
  fi

  info "bun is not installed — fetching a private copy into $BIN_DIR (nothing system-wide)"
  BUN_FETCH_ERR=""
  if [ "$PLATFORM_OS" = linux ]; then _got_bun=bun_from_docker; else _got_bun=bun_from_release; fi
  if ! $_got_bun; then
    die "Could not obtain bun." "${BUN_FETCH_ERR:-no further detail}

Datacore's own scripts run on bun. Retry, or install it yourself and run this installer again:

  curl -fsSL https://bun.sh/install | bash"
  fi

  chmod +x "$BIN_DIR/bun.new"
  mv -f "$BIN_DIR/bun.new" "$BIN_DIR/bun"
  PATH="$BIN_DIR:$PATH"; export PATH
  _ver=$("$BIN_DIR/bun" --version 2>&1) || die "The bun copy we fetched does not run on this machine." \
    "$BIN_DIR/bun --version said:
     $_ver"
  ok "bun $_ver (private copy, $BIN_DIR)"
}

# ---------------------------------------------------------------- 3. download + verify

fetch() {
  if [ -z "${CURL_RETRY_CHECKED:-}" ]; then
    CURL_RETRY_CHECKED=1
    CURL_RETRY_FLAGS=""
    if curl --help all 2>/dev/null | grep -q -- --retry-all-errors; then
      CURL_RETRY_FLAGS="--retry-all-errors"
    fi
  fi
  if [ -n "$CURL_RETRY_FLAGS" ]; then
    curl -fsSL --retry 5 --retry-delay 3 "$CURL_RETRY_FLAGS" -o "$2" "$1"
  else
    curl -fsSL --retry 5 --retry-delay 3 -o "$2" "$1"
  fi
}

# Keep in sync with lib/colima.sh. The standalone installer must check before
# staging any helper or invoking a bundle, including when upgrading an old CLI.
require_consistent_bundle_env() (
  _env=$1
  [ -f "$_env" ] || exit 0
  _issue=$(LC_ALL=C awk '
    match($0, /^[[:blank:]]*(export[[:blank:]]+)?[A-Za-z_][A-Za-z0-9_]*[[:blank:]]*=/) {
      value = substr($0, RLENGTH + 1)
      key = substr($0, 1, RLENGTH - 1)
      sub(/^[[:blank:]]*(export[[:blank:]]+)?/, "", key)
      sub(/[[:blank:]]+$/, "", key)
      if (key in first_line) {
        duplicate = key " on lines " first_line[key] " and " NR
        exit
      }
      first_line[key] = NR
      if (key !~ /^(COMPOSE_PROJECT_NAME|DATACORE_LOCAL_COMPOSE_PROJECT|DATACORE_COMPOSE_PROJECT)$/) next
      sub(/^[[:blank:]]+/, "", value)
      if (match(value, /^("([^"\\]|\\.)*"|\047[^\047]*\047)/) &&
          substr(value, RLENGTH + 1) ~ /^([[:blank:]]+#.*|[[:space:]]*)$/) {
        value = substr(value, 2, RLENGTH - 2)
      } else {
        sub(/[[:blank:]]+#.*/, "", value)
        sub(/[[:space:]]+$/, "", value)
      }
      # A prefix keeps awk from comparing numeric project names as numbers.
      value = "project:" value
      if (keys == "") first_project = value
      if (first_project != value) conflict = 1
      keys = keys (keys == "" ? "" : ", ") key " on line " NR
    }
    END {
      if (duplicate != "") print "duplicate:" duplicate
      else if (conflict) print "conflict:" keys
    }
  ' < "$_env" 2>/dev/null) || die "Could not inspect ${2:-$_env}."
  case "$_issue" in
    duplicate:*) die "[bundle_env_duplicate_key] ${2:-$_env} assigns ${_issue#duplicate:}." \
      "Keep exactly one assignment for each key. Keep the Compose project name the running stack uses." \
      "Find the name with 'docker compose ls' on Colima or the container's 'com.docker.compose.project' label." ;;
    conflict:*) die "[bundle_env_project_conflict] ${2:-$_env} has conflicting project assignments: ${_issue#conflict:}." \
      "Make the assignments agree with the Compose project name the running stack uses." ;;
  esac
)

require_consistent_pending_bundle_envs() (
  [ -f "$UPDATE_STATE" ] && [ ! -L "$UPDATE_STATE" ] || exit 0
  # The recovery helper may need replacing. Check both recorded bundles before
  # publishing its replacement or letting it act on the interrupted update.
  if { IFS= read -r _phase && IFS= read -r _previous && IFS= read -r _candidate; } < "$UPDATE_STATE"; then
    for _bundle in "$_previous" "$_candidate"; do
      case "$_bundle" in /*) require_consistent_bundle_env "$_bundle/.env" ;; esac
    done
  fi
)

download_and_verify() {
  # Use the physical temp directory for the startup guard and logs,
  # so they stay reachable if the original TMPDIR symlink changes during the update.
  TMPDIR=$(CDPATH= cd -P "${TMPDIR:-/tmp}" && pwd -P) || die "Could not resolve the temporary directory."
  export TMPDIR
  TMP=$(mktemp -d) || die "Could not create a temporary directory."
  INSTALL_TMP_CREATED=1
  trap cleanup_install EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if [ "$VERSION" = latest ]; then rel="$RELEASE_BASE/latest/download"; else rel="$RELEASE_BASE/download/$VERSION"; fi

  # One release carries one archive per architecture: the bundle ships Docker images, and an
  # arm64 image cannot run on an x86_64 host. detect_platform set PLATFORM_ARCH.
  archive="datacore-local-edition-${PLATFORM_ARCH}.tar.gz"
  info "downloading $VERSION ($PLATFORM_ARCH)"
  # A release can be published carrying only one architecture. The user on the other one sees a
  # download failure and has no way to tell it apart from a network problem, so name the release
  # and the architecture rather than leaving them to guess.
  fetch "$rel/$archive" "$TMP/$archive" || die \
    "Could not download $archive from $VERSION." \
    "Either the network is unavailable, or this release does not carry a build for $PLATFORM_ARCH." \
    "Check which architectures it has: $RELEASE_BASE/tag/$VERSION"
  fetch "$rel/SHA256SUMS" "$TMP/SHA256SUMS" || die "Could not download SHA256SUMS. Refusing to install an unverified archive."
  SUMS_FILE="$TMP/SHA256SUMS"

  want=$(grep " $archive\$" "$TMP/SHA256SUMS" | cut -d' ' -f1 || true)
  [ -n "$want" ] || die "SHA256SUMS does not list $archive." \
       "This release has no $PLATFORM_ARCH build. Published archives:
$(sed -n 's/^[0-9a-f]* \{1,2\}/       /p' "$TMP/SHA256SUMS")"
  got=$(sha256_of "$TMP/$archive")
  [ "$want" = "$got" ] || die "Checksum mismatch — refusing to install." "expected $want
     actual $got"
  ok "archive verified (sha256 ${got%"${got#??????????}"}…)"

  # Take the bundle directory from the archive itself. Scanning versions/ and keeping the
  # lexically-last name picks the wrong install as soon as a second version is present — and
  # 0.1.9 sorts after 0.1.10 — so an upgrade, or a deliberate DATACORE_VERSION downgrade, would
  # configure and start a directory this run never unpacked.
  _members=$(tar -tzf "$TMP/$archive") || die "Could not list the bundle archive."
  _name=$(printf '%s\n' "$_members" | sed -n 's|^\(datacore-local-edition-[^/]*\)/.*|\1|p' | head -1)
  [ -n "$_name" ] || die "The archive did not contain a bundle directory."
  BUNDLE_DIR="$INSTALL_ROOT/versions/$_name"

  # The update wrapper advertises the callback shared by install and update.
  # Read its flag from the verified archive. A legacy wrapper could run an
  # update if invoked with a flag it does not recognize.
  if tar -xOzf "$TMP/$archive" "$_name/update-datacore-local.sh" 2>/dev/null |
    grep -qF ' = "--supports-startup-gate"'; then
    TARGET_SUPPORTS_STARTUP_GATE=1
  fi
  require_startup_gate

  if printf '%s\n' "$_members" | grep -Fxq "$_name/.env"; then
    _archive_env="$TMP/bundle.env"
    tar -xOzf "$TMP/$archive" "$_name/.env" > "$_archive_env" || die "Could not inspect the bundle archive's .env."
    require_consistent_bundle_env "$_archive_env" "$BUNDLE_DIR/.env"
    rm -f "$_archive_env"
  fi
}

# Extract X.Y.Z from a bundle directory basename (bare, W2a build id, legacy
# 8-character staged reinstall suffix, or a W2a name with a staged suffix).
bundle_release_version() {
  case "${1:-}" in
    */*|*'
'*) return 0 ;;
  esac
  printf '%s\n' "${1:-}" |
    LC_ALL=C sed -nE 's/^datacore-local-edition-([0-9]+\.[0-9]+\.[0-9]+)(-[0-9a-f]{12}-[0-9]{8}T[0-9]{6}Z)?(-[[:alnum:]]{8})?$/\1/p'
}

require_startup_gate() {
  if [ "$TARGET_SUPPORTS_STARTUP_GATE" = 0 ]; then
    _target_name=${BUNDLE_DIR##*/}
    _target_release=$(bundle_release_version "$_target_name")
    [ -n "$_target_release" ] || _target_release=${_target_name#datacore-local-edition-}
    die "Cannot install $_target_name: the target bundle does not support the Startup callback." \
        "Use the installer from the matching release tag (v$_target_release)."
  fi
}

cleanup_install() {
  _exit_status=$?
  trap - EXIT
  if [ "$_exit_status" -ne 0 ] && [ "$UPDATE_ACTIVE" = 1 ] && update_pending; then
    (
      read_update_state || invalid_update_state
      # No restart is safe before shutdown and the snapshot are verified.
      case "$UPDATE_PHASE" in runtime-pending|preparing) exit 0 ;; esac
      require_update_runtime
      resume_update
    ) || true
  fi
  if [ -n "$CLI_STAGE" ]; then rm -rf "$CLI_STAGE"; fi
  if [ "$INSTALL_TMP_CREATED" = 1 ]; then rm -rf "$TMP"; fi
  if [ -n "$INSTALL_LOCK" ]; then rmdir "$INSTALL_LOCK"; fi
  exit "$_exit_status"
}

lock_install() {
  mkdir -p "$INSTALL_ROOT"
  mkdir "$INSTALL_ROOT/.install-lock" 2>/dev/null || die "[install_busy] Another command is using $INSTALL_ROOT." \
    "If an interrupted installer left the lock behind, remove $INSTALL_ROOT/.install-lock after it exits."
  INSTALL_LOCK="$INSTALL_ROOT/.install-lock"
  trap cleanup_install EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
}

check_recovery_pending() {
  if [ -e "$UPDATE_STATE" ] || [ -L "$UPDATE_STATE" ]; then
    die "[rollback_recovery_pending] An interrupted update is recorded at $UPDATE_STATE." \
      "Run: datacore recover"
  fi
}

resolve_previous_bundle() {
  # Resolve the prior bundle under the installer lock, before extracting or moving current.
  _prior="$INSTALL_ROOT/current"
  if [ -e "$_prior" ] && [ ! -L "$_prior" ]; then
    die "$_prior is not an installer symlink."
  fi
  if [ ! -f "$_prior/.env" ] && [ -f "$DATA_HOME/.last-good-bundle" ]; then
    IFS= read -r _prior < "$DATA_HOME/.last-good-bundle" || true
  fi
  if [ -z "$PREVIOUS_DIR" ] && [ -f "$_prior/.env" ]; then PREVIOUS_DIR=$(cd "$_prior" && pwd -P); fi
}

stage_bundle() {
  mkdir -p "$INSTALL_ROOT/versions"
  # Reinstalling or returning to a previously staged version must preserve the prior bundle.
  _stage=$(mktemp -d "$INSTALL_ROOT/versions/.stage-XXXXXXXX")
  tar -xzf "$TMP/$archive" -C "$_stage"
  _bundle_name=${BUNDLE_DIR##*/}
  if [ -e "$BUNDLE_DIR" ] || [ -L "$BUNDLE_DIR" ]; then
    BUNDLE_DIR="$BUNDLE_DIR-${_stage##*.stage-}"
  fi
  mv "$_stage/$_bundle_name" "$BUNDLE_DIR"
  rmdir "$_stage"
  [ -d "$BUNDLE_DIR" ] || die "The archive did not unpack to $BUNDLE_DIR."
  BUNDLE_DIR=$(cd "$BUNDLE_DIR" && pwd -P)
  if [ -n "$PREVIOUS_DIR" ]; then
    ok "installed $(basename "$BUNDLE_DIR") (upgrade from $(basename "$PREVIOUS_DIR"))"
  else
    ok "installed $(basename "$BUNDLE_DIR")"
  fi
}

# ---------------------------------------------------------------- pre-update database backup

prepare_pending_update() {
  [ -e "$UPDATE_STATE" ] || [ -L "$UPDATE_STATE" ] || return 0
  RECOVERY_LIB="$BIN_DIR/lib/update-recovery.sh"
  [ -f "$RECOVERY_LIB" ] || check_recovery_pending
  . "$RECOVERY_LIB"
  if ! command -v require_update_state_v2 >/dev/null 2>&1; then
    if command -v invalid_update_state >/dev/null 2>&1; then invalid_update_state; fi
    die "[rollback_state_invalid] Could not use the recovery state at $UPDATE_STATE." \
      "Keep the recovery marker and the pre-update archive. Leave the Datacore stack stopped." \
      "Open an issue in this repository and include the recovery marker path: $UPDATE_STATE"
  fi
  require_update_state_v2
  case "$UPDATE_PHASE" in runtime-pending|preparing) return 0 ;; esac
  RECOVERY_LOG=$(mktemp "$INSTALL_ROOT/.recovery-log.XXXXXXXX") || die "Could not create a recovery log."
  case "$UPDATE_PHASE" in
    candidate-launching)
      if [ "${DATACORE_SKIP_START:-0}" = 1 ] || ! hold_update_stack; then
        update_failed_after_start
      fi
      UPDATE_RETRY_FLOOR=$BUNDLE_DIR
      UPDATE_ACTIVE=1
      ;;
    restoring)
      if command -v restore_pending >/dev/null 2>&1; then restore_pending; fi
      die "[update_restore_pending] Finish the selected restore with: datacore recover --restore-backup"
      ;;
    *)
      resume_update update
      if ! update_pending; then PREVIOUS_DIR=''; fi
      PRE_UPDATE_BACKUP=''
      BACKUP_DIGEST=''
      ;;
  esac
}

require_fix_forward_version() {
  [ -n "$UPDATE_RETRY_FLOOR" ] || return 0
  _floor=$(bundle_release_version "${UPDATE_RETRY_FLOOR##*/}")
  _retry=$(bundle_release_version "${BUNDLE_DIR##*/}")
  [ -n "$_floor" ] && [ -n "$_retry" ] &&
    awk -v floor="$_floor" -v retry="$_retry" 'BEGIN {
      split(floor, old, "."); split(retry, new, ".");
      for (i = 1; i <= 3; i++) {
        if (new[i]+0 != old[i]+0) exit !(new[i]+0 > old[i]+0)
      }
    }' ||
    die "[update_requires_fix_forward] Use a release at least as new as ${UPDATE_RETRY_FLOOR##*/}."
}

prepare_native_update_runtime() {
  if UPDATE_DOCKER_CONTEXT=$(docker context show 2>/dev/null) && [ -n "$UPDATE_DOCKER_CONTEXT" ] &&
    UPDATE_DOCKER_ENDPOINT=$(update_docker_endpoint "$UPDATE_DOCKER_CONTEXT") && [ -n "$UPDATE_DOCKER_ENDPOINT" ] &&
    UPDATE_DOCKER_ID=$(docker info --format '{{.ID}}' 2>/dev/null) && [ -n "$UPDATE_DOCKER_ID" ]; then
    return
  fi
  UPDATE_PHASE=runtime-pending
  UPDATE_DOCKER_CONTEXT='' UPDATE_DOCKER_ENDPOINT='' UPDATE_DOCKER_ID=''
  write_update_phase "$UPDATE_PHASE" ||
    die "[rollback_state_failed] Could not record the runtime hold at $UPDATE_STATE. Repair access to the marker path, then run: datacore update"
  die "[update_runtime_unavailable] Could not reach Docker Engine for Compose project '$COMPOSE_PROJECT'." \
    "Datacore startup is on hold at $UPDATE_STATE. Start Docker Engine, then run: datacore update"
}

prepare_previous_runtime() {
  if [ "$PLATFORM_OS" = macos ]; then
    prepare_colima_bundle "$PREVIOUS_DIR" "$BUNDLE_DIR"
  fi
  if [ -n "$UPDATE_RETRY_FLOOR" ]; then
    require_update_runtime
    return
  fi
  if update_pending && [ "$UPDATE_PHASE" = preparing ]; then
    require_update_runtime
    begin_update_preparation
    return
  fi
  DATA_HOME=$(update_bundle_data_home "$PREVIOUS_DIR") ||
    die "[update_backup_failed] The previous bundle has no usable DATACORE_HOME. Repair $PREVIOUS_DIR/.env, then run: datacore update"
  if [ "$PLATFORM_OS" = macos ]; then
    _old_project=$(read_colima_bundle_project "$PREVIOUS_DIR") || exit 1
  else
    _old_project=$(update_env_value "$PREVIOUS_DIR/.env" COMPOSE_PROJECT_NAME)
  fi
  _old_project=${_old_project:-datacore-local}
  if [ -n "${DATACORE_COMPOSE_PROJECT:-}" ] && [ "$COMPOSE_PROJECT" != "$_old_project" ]; then
    die "[update_backup_failed] The previous stack uses Compose project $_old_project." \
      "Use that project when updating this install so its writers can be stopped."
  fi
  COMPOSE_PROJECT=$_old_project
  DATACORE_LOCAL_COMPOSE_PROJECT="$COMPOSE_PROJECT"; export DATACORE_LOCAL_COMPOSE_PROJECT

  if [ "$PLATFORM_OS" = macos ]; then
    require_no_desktop_stack "$COMPOSE_PROJECT" || exit 1
  else
    prepare_native_update_runtime
  fi
  mkdir -p "$DATA_HOME" || die "[update_backup_failed] Could not prepare $DATA_HOME. Repair access, then run: datacore update"
  DATA_HOME=$(cd -P "$DATA_HOME" && pwd -P) ||
    die "[update_backup_failed] Could not resolve the data directory. Repair DATACORE_HOME in $PREVIOUS_DIR/.env, then run: datacore update"
  begin_update_preparation
  activate_update_runtime
  report_container_host
}

begin_update_preparation() {
  RECOVERY_LOG=$(mktemp "$INSTALL_ROOT/.recovery-log.XXXXXXXX") || die "Could not create a recovery log."
  UPDATE_PHASE=preparing
  write_update_phase "$UPDATE_PHASE" || recovery_failed rollback_state_failed "Could not record update preparation."
  suspend_update_login_agent ||
    recovery_failed update_login_agent_failed "Could not disarm the macOS login agent. Disable the Datacore login agent."
}

snapshot_command() {
  if [ -z "$SNAPSHOT_IMAGE" ]; then
    "$@"
  else
    _snapshot_command=$1
    shift
    # Rootful Linux can have container-owned, mode 0700 PGDATA. Use the
    # previous bundle's local Postgres image to read it without a writer.
    docker run --rm --pull=never --network none --user 0 \
      -v "$DATA_HOME:$DATA_HOME:ro" \
      --entrypoint "$_snapshot_command" "$SNAPSHOT_IMAGE" "$@"
  fi
}

archive_stopped_data() {
  if [ -n "$SNAPSHOT_IMAGE" ]; then
    snapshot_command tar -czf - -C "$DATA_HOME" . > "$1"
  else
    tar -czf "$1" -C "$DATA_HOME" .
  fi
}

prune_pre_update_backups() {
  # Archive directory names are generated by mktemp. Always count the active backup first.
  _backup_count=1
  LC_ALL=C ls -1t "$1" | while IFS= read -r _backup_name; do
    case "$_backup_name" in pre-update-????????) ;; *) continue ;; esac
    _old_archive="$1/$_backup_name/backup.tar.gz"
    [ "$_old_archive" != "$PRE_UPDATE_BACKUP" ] && [ -f "$_old_archive" ] \
      && [ ! -L "$1/$_backup_name" ] || continue
    _backup_count=$((_backup_count + 1))
    if [ "$_backup_count" -gt 3 ]; then
      if ! rm -f "$_old_archive" || ! rmdir "$1/$_backup_name"; then
        warn "Could not prune pre-update backup $_old_archive."
      fi
    fi
  done
}

backup_before_update() {
  if [ -n "$UPDATE_RETRY_FLOOR" ]; then
    require_update_runtime
    info "Retrying with existing data. Pre-update backup: $PRE_UPDATE_BACKUP"
    return 0
  fi
  if [ -z "$PREVIOUS_DIR" ]; then
    if [ -d "$DATA_HOME" ]; then
      _data_entry=$(find "$DATA_HOME/" -mindepth 1 -maxdepth 1 -print -quit) ||
        die "[update_backup_failed] Could not inspect $DATA_HOME."
    elif [ -e "$DATA_HOME" ] || [ -L "$DATA_HOME" ]; then
      die "[update_backup_failed] The data directory is invalid: $DATA_HOME."
    else
      _data_entry=''
    fi
    [ -z "$_data_entry" ] || die "[update_backup_failed] There is existing data at $DATA_HOME but no previous bundle." \
      "Restore the previous installation's current link before updating this data."
    info "Skipping the pre-update backup because the install has no existing data."
    return 0
  fi

  require_update_runtime
  _backup_root="$INSTALL_ROOT/backups"
  restore_destination_matches || die "[update_backup_failed] The previous bundle's data path changed. Restore DATACORE_HOME in $PREVIOUS_DIR/.env to $DATA_HOME, then run: datacore update"
  _physical_root=$(cd -P "$INSTALL_ROOT" && pwd -P)
  case "$_physical_root/" in
    "$DATA_HOME/"*)
      die "[update_backup_failed] The data directory must be separate from the installer and its backups: $DATA_HOME." ;;
  esac
  [ "$DATA_HOME" != / ] || die "[update_backup_failed] The filesystem root cannot be used as the data directory."
  mkdir -p "$_backup_root" || die "[update_backup_failed] Could not create $_backup_root."
  _backup_root=$(cd "$_backup_root" && pwd -P)
  case "$_backup_root/" in "$DATA_HOME/"*) die "[update_backup_failed] Backups must be outside $DATA_HOME." ;; esac
  if ! _data_size=$(du -sk "$DATA_HOME" 2>/dev/null); then
    SNAPSHOT_IMAGE=$(update_env_value "$PREVIOUS_DIR/.env" POSTGRES_IMAGE)
    [ -n "$SNAPSHOT_IMAGE" ] || die "[update_backup_failed] The previous bundle has no POSTGRES_IMAGE for the backup reader."
    if ! docker image inspect "$SNAPSHOT_IMAGE" >/dev/null 2>&1; then
      _postgres_archive="$PREVIOUS_DIR/images/postgres.tar"
      [ -f "$_postgres_archive" ] && docker load -i "$_postgres_archive" >/dev/null &&
        docker image inspect "$SNAPSHOT_IMAGE" >/dev/null 2>&1 ||
        die "[update_backup_image_unavailable] Could not load $SNAPSHOT_IMAGE for the pre-update backup from $_postgres_archive." \
          "The update stopped before shutting down the previous stack. Restore the bundled image archive or load the image locally, then retry with datacore update."
    fi
    _data_size=$(snapshot_command du -sk "$DATA_HOME") ||
      die "[update_backup_failed] Could not measure data at $DATA_HOME."
  fi
  _needed_kib=$(printf '%s\n' "$_data_size" | awk '{printf "%.0f\n", $1 + 1024}')
  _backup_space=$(df -Pk "$_backup_root") || die "[update_backup_failed] Could not check free space at $_backup_root."
  _free_kib=$(printf '%s\n' "$_backup_space" | awk 'NR == 2 {print $4}')
  [ -n "$_free_kib" ] || die "[update_backup_failed] Could not check free space at $_backup_root."
  [ "$_free_kib" -ge "$_needed_kib" ] || die \
    "[update_backup_insufficient_space] Not enough disk space for the pre-update backup at $_backup_root." \
    "Need at least $_needed_kib KiB, have $_free_kib KiB. Free space and rerun the update."

  UPDATE_ACTIVE=1
  require_update_runtime
  if ! stop_update_stack "$PREVIOUS_DIR"; then
    require_update_runtime
    [ "$PLATFORM_OS" = macos ] ||
      recovery_failed update_backup_failed "Could not stop the previous stack. Stop Compose project '$COMPOSE_PROJECT' on the recorded Docker daemon."
    warn "The stop helper failed. Checking for running project containers on Colima. See $RECOVERY_LOG."
  fi
  list_running_update_containers && [ -z "$_running" ] ||
    recovery_failed update_backup_failed "Could not confirm shutdown. Verify that all containers in Compose project '$COMPOSE_PROJECT' are stopped on the recorded Docker daemon."
  _has_database=0
  if [ -e "$DATA_HOME/postgres" ] || [ -L "$DATA_HOME/postgres" ]; then
    _has_database=1
    [ -d "$DATA_HOME/postgres" ] && [ ! -L "$DATA_HOME/postgres" ] &&
      [ ! -L "$DATA_HOME/coordinator" ] && [ ! -L "$DATA_HOME/coordinator/executors.json" ] &&
      [ -f "$DATA_HOME/coordinator/executors.json" ] && [ -s "$DATA_HOME/coordinator/executors.json" ] ||
      recovery_failed update_backup_failed "PostgreSQL and its Coordinator configuration must be local to the data directory."
    _unsafe_pg=$(snapshot_command find "$DATA_HOME/postgres" \( -type l -o -name postmaster.pid \) -print) ||
      recovery_failed update_backup_failed "Could not inspect PostgreSQL data at $DATA_HOME/postgres."
    [ -z "$_unsafe_pg" ] || recovery_failed update_backup_failed \
      "Could not confirm stopped, local PostgreSQL data at $DATA_HOME/postgres. Stop any PostgreSQL writer cleanly, verify postmaster.pid is gone, and check for symlinks."
  fi

  _backup_dir=$(mktemp -d "$_backup_root/pre-update-XXXXXXXX") ||
    recovery_failed update_backup_failed "Could not reserve a backup path in $_backup_root."
  PRE_UPDATE_BACKUP="$_backup_dir/backup.tar.gz"
  # Keep the complete stopped snapshot, including the Coordinator executors
  # configuration omitted by the 0.1.95 backup helper.
  if ! archive_stopped_data "$_backup_dir/backup.partial" >> "$RECOVERY_LOG" 2>&1 ||
    ! gzip -t "$_backup_dir/backup.partial" >> "$RECOVERY_LOG" 2>&1 ||
    ! tar -tzf "$_backup_dir/backup.partial" > "$TMP/pre-update-members" 2>> "$RECOVERY_LOG" ||
    { [ "$_has_database" = 1 ] &&
      { ! grep -Fxq './coordinator/executors.json' "$TMP/pre-update-members" ||
        grep -Fxq './postgres/postmaster.pid' "$TMP/pre-update-members"; }; } ||
    ! mv "$_backup_dir/backup.partial" "$PRE_UPDATE_BACKUP"; then
    rm -f "$_backup_dir/backup.partial"
    rmdir "$_backup_dir"
    PRE_UPDATE_BACKUP=''
    recovery_failed update_backup_failed "Could not back up $DATA_HOME before the update. The candidate never launched."
  fi
  list_running_update_containers && [ -z "$_running" ] ||
    recovery_failed update_backup_failed "Could not confirm the previous stack stayed stopped during backup. Verify shutdown on the recorded Docker daemon."
  BACKUP_DIGEST=$(sha256_of "$PRE_UPDATE_BACKUP") &&
    [ -n "$BACKUP_DIGEST" ] && sync_recovery_path "$PRE_UPDATE_BACKUP" &&
    sync_recovery_path "$_backup_dir" && sync_recovery_path "$_backup_root" &&
    write_update_phase backup-taken ||
    recovery_failed rollback_state_failed "Could not record the verified backup. The candidate never launched."
  UPDATE_PHASE=backup-taken
  ok "Saved pre-update backup at $PRE_UPDATE_BACKUP"
  prune_pre_update_backups "$_backup_root"
}

# ---------------------------------------------------------------- 4. licence

# Record acceptance however it was given. Accepting through the environment used to leave no
# record, so a later `datacore update` — which sets no variables and has no terminal to prompt on
# — stopped with "cannot prompt for licence acceptance when piped".
record_eula_acceptance() {
  mkdir -p "$INSTALL_ROOT"
  printf '%s accepted-via=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" > "$INSTALL_ROOT/.eula-accepted"
}

accept_eula() {
  [ -f "$INSTALL_ROOT/.eula-accepted" ] && { ok "licence already accepted"; return; }
  if [ "${DATACORE_ACCEPT_EULA:-0}" = 1 ]; then
    record_eula_acceptance environment
    ok "licence accepted (DATACORE_ACCEPT_EULA)"
    return
  fi
  eula="$BUNDLE_DIR/EULA.md"
  [ -f "$eula" ] && say "" && cat "$eula"
  [ -t 0 ] || die "Cannot prompt for licence acceptance when piped." "Re-run with DATACORE_ACCEPT_EULA=1 once you have read $eula"
  printf '\nAccept these terms? [y/N] '
  read -r reply
  case "$reply" in y|Y|yes|YES) : ;; *) die "Licence not accepted." ;; esac
  record_eula_acceptance prompt
  ok "licence accepted"
}

# ---------------------------------------------------------------- 5. configure + start

prepare_env() {
  cd "$BUNDLE_DIR"
  if [ -n "$PREVIOUS_DIR" ]; then
    # The new bundle's update step merges its own template with the previous install's real values.
    # Touching .env here would make that step treat it as hand-edited and skip the merge.
    info "upgrade: configuration will be inherited from $(basename "$PREVIOUS_DIR")"
    return
  fi
  # Let the bundle write its own .env. It mints the six required identities
  # (DATACORE_{COORDINATOR,LOCAL_WORKER,GATEWAY,GATEWAY_CALLER,CLAUDE_DESKTOP,CLAUDE_CODE}_AGENT_ID)
  # along with its secrets, and only when .env is absent. Copying .env.example over it — which this
  # installer used to do — left all six empty, and the bundle's own preflight then refused to start
  # with "Missing DATACORE_COORDINATOR_AGENT_ID in bundle .env". That broke every install on a
  # genuinely clean machine.
  #
  # The generating run stops at preflight because the worker project map is not set yet, which is
  # the next thing this function does. Preflight runs before any docker work, so that first pass
  # costs nothing and leaves a complete .env behind; start_stack runs the same script again once the
  # map is in place.
  if [ ! -f .env ]; then
    if [ "${PLATFORM_OS:-}" = macos ]; then
      prepare_colima_bundle "$BUNDLE_DIR"
      require_colima_runtime
      export_colima_project "$COMPOSE_PROJECT"
    fi
    _envlog="${TMPDIR:-/tmp}/datacore-env.$$.log"
    DATACORE_HOME="$DATA_HOME" DATACORE_LOCAL_EDITION_SKIP_DOCTOR_GATE=1 \
      ./install-datacore-local.sh >"$_envlog" 2>&1 || true
    if [ ! -f .env ]; then
      die "The bundle did not write its configuration." "$(tail -12 "$_envlog")

Full output: $_envlog"
    fi
    rm -f "$_envlog"
    info "generated configuration and identities"
  fi

  # The installer owns DATACORE_HOME; the user never sees it. Set it unconditionally rather than only
  # replacing the .env.example placeholder: the bundle's own generator writes
  # DATACORE_HOME=$HOME/.datacore-local, which is a path another Datacore install may already own, so
  # honouring it would point a new install at an existing install's data.
  if grep -Eq '^(export )?DATACORE_HOME=' .env 2>/dev/null; then
    tmp_env=$(mktemp)
    sed -E "s|^(export )?DATACORE_HOME=.*|DATACORE_HOME=$DATA_HOME|" .env > "$tmp_env" && mv "$tmp_env" .env
  else
    printf 'DATACORE_HOME=%s\n' "$DATA_HOME" >> .env
  fi
  # Create the bind-mount targets before anything starts. Docker creates a missing bind
  # source itself, as root, and then nothing running as the user can write into it -- which
  # is why generated executor profiles failed with EACCES on a fresh install while the
  # Coordinator quietly fell back to the example list baked into the image.
  mkdir -p "$DATA_HOME" "$DATA_HOME/coordinator" "$DATA_HOME/runtime"

  # The bundle's pre-flight rejects a worker project map that is missing, empty, or an empty
  # object -- "the host-worker-bridge throws on empty" -- so an install has to leave something
  # there even though it has no project to map yet. What it leaves matters:
  #
  # This used to be {"default":"$HOME"}. The bridge resolves a workspace by exact project name
  # with no "default" key and no wildcard, so that entry matched no real project and every
  # dispatch failed with "No worker workspace configured for project"; in the one case it did
  # match, it handed a worker the user's entire home directory. A stand-in that cannot be
  # mistaken for a working mapping, and cannot reach anything the user cares about, is better on
  # both counts: an empty directory inside the install, under a reserved name.
  #
  # The key is rewritten to appear exactly once. A value carried forward from an earlier install
  # left the live .env holding two copies, and which one applies then depends on whether the
  # reader takes the first or the last.
  # >>> worker-project-map (the CI job extracts everything to the matching <<< marker and runs it
  # against .env fixtures, so the test exercises the shipped code instead of a copy of it)
  # Keep this name in one place: `datacore project` recognises the same reserved key, and a
  # stand-in the two spell differently is one neither of them would clear.
  _ws_placeholder_key=_unconfigured
  _ws_placeholder_dir="$INSTALL_ROOT/workspaces/$_ws_placeholder_key"
  _ws_keep=''
  _ws_count=0
  # Read the copies a line at a time. The first version of this fed a `for` loop from
  # `... | tr -d " \t"`, to stop word splitting from breaking a value into pieces -- and that
  # deleted the spaces inside the value too, so a user whose repository path contains a space
  # ("/Users/me/My Repo") had their own mapping silently rewritten to a path that does not exist.
  # A `while read` loop needs no such trick. It is fed by a here-document rather than a pipe so it
  # runs in this shell: through a pipe, the two variables it sets would be lost with the subshell.
  while IFS= read -r _ws_line; do
    [ -n "$_ws_line" ] || continue
    _ws_count=$((_ws_count + 1))
    _ws_val=${_ws_line#*=}
    # Trim only the edges, never the inside.
    _ws_val=$(printf '%s' "$_ws_val" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    # Strip one layer of surrounding quotes, the three forms a .env value can take.
    case "$_ws_val" in
      \'*\') _ws_val=$(printf '%s' "$_ws_val" | sed "s/^'//; s/'\$//") ;;
      '"'*'"') _ws_val=$(printf '%s' "$_ws_val" | sed 's/^"//; s/"$//') ;;
    esac
    # Anything that is not a stand-in is the user's own mapping and is kept as it is.
    case "$_ws_val" in
      ''|'{}') ;;
      *'"'"$_ws_placeholder_key"'"'*) ;;
      *'"default":"'"$HOME"'"'*) ;;
      *) _ws_keep="$_ws_val" ;;
    esac
  done <<WS_COPIES
$(grep -E '^(export )?DATACORE_WORKER_PROJECT_WORKSPACES=' .env 2>/dev/null || true)
WS_COPIES

  if [ -z "$_ws_keep" ]; then
    mkdir -p "$_ws_placeholder_dir"
    _ws_keep="{\"$_ws_placeholder_key\":\"$_ws_placeholder_dir\"}"
    _ws_fresh=1
  else
    _ws_fresh=0
  fi

  # Rewrite in place: the first copy of the key becomes the canonical line, every later copy is
  # dropped, and a file that never had the key gets it appended.
  _ws_tmp=$(mktemp) || die "Could not create a temporary file."
  WS_LINE="DATACORE_WORKER_PROJECT_WORKSPACES='$_ws_keep'" awk '
    /^(export )?DATACORE_WORKER_PROJECT_WORKSPACES=/ {
      if (!done) { print ENVIRON["WS_LINE"]; done = 1 }
      next
    }
    { print }
    END { if (!done) print ENVIRON["WS_LINE"] }
  ' .env > "$_ws_tmp" && mv "$_ws_tmp" .env || { rm -f "$_ws_tmp"; die "Could not update .env"; }
  chmod 600 .env 2>/dev/null || true

  if [ "$_ws_fresh" = 1 ]; then
    PROJECTS_MAPPED=0
    PROJECTS_SUMMARY="none mapped — nothing can be dispatched yet"
    info "no project mapped yet — map one with: datacore project link <project> <path-to-repo>"
  else
    PROJECTS_MAPPED=1
    PROJECTS_SUMMARY="mapped (see: datacore project list)"
    if [ "$_ws_count" -gt 1 ]; then
      info "collapsed $_ws_count copies of DATACORE_WORKER_PROJECT_WORKSPACES into one"
    fi
  fi
  # <<< worker-project-map

  # Keep the saved project when opening an existing bundle on Colima.
  if [ "$PLATFORM_OS" = macos ]; then
    _saved_project=$(read_colima_bundle_project "$BUNDLE_DIR") || exit 1
    COMPOSE_PROJECT=${_saved_project:-$COMPOSE_PROJECT}
    grep -Eq '^(export )?COMPOSE_PROJECT_NAME=' .env || printf 'COMPOSE_PROJECT_NAME=%s\n' "$COMPOSE_PROJECT" >> .env
    export_colima_project "$COMPOSE_PROJECT"
  else
    grep -q '^COMPOSE_PROJECT_NAME=' .env || printf 'COMPOSE_PROJECT_NAME=%s\n' "$COMPOSE_PROJECT" >> .env
  fi
  DATACORE_LOCAL_COMPOSE_PROJECT="$COMPOSE_PROJECT"; export DATACORE_LOCAL_COMPOSE_PROJECT
  ok "configuration prepared (nothing for you to edit)"
}

# The shipped bundle rolls back its installer files and tries an image-only restart. Guard its
# Compose calls for the duration of the upgrade so only the candidate can start.
prepare_upgrade_guard() {
  UPDATE_DOCKER=$(command -v docker) || die "Could not locate Docker for the update."
  UPDATE_DOCKER_COMPOSE=$(command -v docker-compose || true)
  UPDATE_CANDIDATE="$BUNDLE_DIR"
  mkdir "$TMP/update-bin"
  # A bundle can filter its Docker child's environment. Keep the update
  # guard's inputs beside its executable in the installer's private temp dir.
  printf '%s\n' "$UPDATE_DOCKER" "$UPDATE_DOCKER_COMPOSE" "$UPDATE_CANDIDATE" \
    "$INSTALL_ROOT" "$RECOVERY_LIB" "$UPDATE_STATE" "$PLATFORM_OS" "$COLIMA_LIB" \
    "$COMPOSE_PROJECT" "${DOCKER_HOST:-}" "${DOCKER_CONTEXT:-}" \
    > "$TMP/update-bin/config"
  cat > "$TMP/update-bin/docker" <<'GUARD'
#!/bin/sh
set -eu

die() { printf '%s\n' "$@" >&2; exit 1; }

{
  IFS= read -r UPDATE_DOCKER &&
  IFS= read -r UPDATE_DOCKER_COMPOSE &&
  IFS= read -r UPDATE_CANDIDATE &&
  IFS= read -r INSTALL_ROOT &&
  IFS= read -r RECOVERY_LIB &&
  IFS= read -r UPDATE_STATE &&
  IFS= read -r PLATFORM_OS &&
  IFS= read -r COLIMA_LIB &&
  IFS= read -r UPDATE_PROJECT &&
  IFS= read -r UPDATE_HOST &&
  IFS= read -r UPDATE_CONTEXT
} < "$(dirname "$0")/config" || die 'Could not read the Docker update guard configuration.'

# Runtime checks can call the real CLI without entering this guard again.
docker() { "$UPDATE_DOCKER" "$@"; }
if [ "$PLATFORM_OS" = macos ]; then
  . "$COLIMA_LIB"
  export_colima_project "$UPDATE_PROJECT"
  require_colima_runtime
else
  unset DOCKER_HOST DOCKER_CONTEXT
  if [ -n "$UPDATE_HOST" ]; then DOCKER_HOST=$UPDATE_HOST; export DOCKER_HOST; fi
  if [ -n "$UPDATE_CONTEXT" ]; then DOCKER_CONTEXT=$UPDATE_CONTEXT; export DOCKER_CONTEXT; fi
fi

guard_start() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -p|--project-name|-f|--file|--profile|--project-directory|--env-file) shift 2 ;;
      -*) shift ;;
      up|start|restart|run) break ;;
      *) return 0 ;;
    esac
  done
  [ "$#" -gt 0 ] || return 0
  if [ "$PLATFORM_OS" = macos ]; then prepare_colima_bundle "$UPDATE_CANDIDATE"; fi
  if [ "$(pwd -P)" != "$UPDATE_CANDIDATE" ] ||
    { [ -n "$workspace_env" ] && ! cmp -s "$workspace_env" "$UPDATE_CANDIDATE/.env"; }; then
    echo 'Previous stack restart blocked during the update.' >&2
    exit 1
  fi
  # The containerized Compose fallback runs in the caller's directory. The bundle's
  # rollback uses --remove-orphans even if the mirrored .env matches the candidate's.
  for arg do
    if [ -n "$workspace_env" ] && [ "$arg" = --remove-orphans ]; then
      echo 'Previous stack restart blocked during the update.' >&2
      exit 1
    fi
  done
  . "$RECOVERY_LIB"
  read_update_state || invalid_update_state
  require_update_runtime
  _candidate_home=$(update_env_value "$UPDATE_CANDIDATE/.env" DATACORE_HOME)
  case "$_candidate_home" in
    /*) ;;
    *) die 'Candidate DATACORE_HOME must be an absolute path before the update can start.' ;;
  esac
  if [ "$(cd -P "$_candidate_home" && pwd -P)" != "$DATA_HOME" ]; then
    echo 'Candidate DATACORE_HOME does not match the stopped pre-update snapshot.' >&2
    exit 1
  fi
  case "$UPDATE_PHASE" in
    backup-taken|candidate-launching)
      if [ "$UPDATE_PHASE" = backup-taken ] || [ "$BUNDLE_DIR" != "$UPDATE_CANDIDATE" ]; then
        if [ "$PLATFORM_OS" = macos ]; then require_no_desktop_stack "$COMPOSE_PROJECT" || exit 1; fi
        BUNDLE_DIR="$UPDATE_CANDIDATE" write_update_phase candidate-launching ||
          die 'Could not record that the update candidate is starting.'
      fi ;;
    *) die "Candidate startup is blocked during update phase '$UPDATE_PHASE'." ;;
  esac
}

workspace_env=''
case "${0##*/}:${1:-}" in
  docker-compose:*) guard_start "$@"; exec "$UPDATE_DOCKER_COMPOSE" "$@" ;;
  docker:compose) ( shift; guard_start "$@" ) || exit 1 ;;
  docker:load)
    case "${3:-}" in
      "$UPDATE_CANDIDATE"/images/*.tar) ;;
      *) die 'Docker image loads are limited to the candidate bundle during an update.' ;;
    esac ;;
  docker:run)
    # Local Edition's Compose-in-Docker fallback mounts a mirrored bundle at /workspace.
    if [ "$#" -ge 11 ] && [ "$4" = /docker-compose ] && [ "${8%:/workspace}" != "$8" ]; then
      workspace_env="${8%:/workspace}/.env"
      ( shift 11; guard_start "$@" ) || exit 1
    fi ;;
esac
exec "$UPDATE_DOCKER" "$@"
GUARD
  chmod +x "$TMP/update-bin/docker"
  if [ -n "$UPDATE_DOCKER_COMPOSE" ]; then
    ln -s docker "$TMP/update-bin/docker-compose"
  fi
}

startup_failed() {
  _failed_log=$1
  if [ -n "$PREVIOUS_DIR" ]; then
    die "Candidate startup failed." "Full output: $_failed_log"
  fi
  die "Datacore failed to start." "$(tail -12 "$_failed_log")" \
    "Full output: $_failed_log" "Diagnose: $BIN_DIR/datacore doctor"
}

start_stack() {
  require_startup_gate
  if [ "${PLATFORM_OS:-}" = macos ]; then prepare_colima_bundle "$BUNDLE_DIR" "$PREVIOUS_DIR"; fi
  cd "$BUNDLE_DIR" || die "Could not enter the bundle at $BUNDLE_DIR."
  if [ -n "$PREVIOUS_DIR" ]; then
    _cmd=./update-datacore-local.sh; set -- "$PREVIOUS_DIR"
  elif [ -f "$DATA_HOME/.last-good-bundle" ]; then
    _cmd=./start-datacore-local.sh; set --
  else
    _cmd=./install-datacore-local.sh; set --
  fi

  _log=$(mktemp "${TMPDIR:-/tmp}/datacore-start.XXXXXX") || die "Could not create a Startup log."
  _gate_log="$TMP/startup-gate.log"
  _gate_passed="$TMP/startup-gate-passed"
  _start_path=$PATH
  if [ -n "$PREVIOUS_DIR" ]; then
    require_update_launch_runtime
    prepare_upgrade_guard
    _start_path="$TMP/update-bin:$PATH"
  else
    if [ "${PLATFORM_OS:-}" = macos ]; then
      require_no_desktop_stack "$COMPOSE_PROJECT" "$INSTALL_ROOT" "$BUNDLE_DIR" || exit 1
      require_colima_runtime
    fi
    point_current_at "$BUNDLE_DIR"
  fi
  if [ "$_cmd" != ./start-datacore-local.sh ]; then
    # The callback runs before promotion. Record its result in this run's temp
    # directory and publish candidate-ready only after the bundle commits.
    _gate_script="$TMP/startup-gate.sh"
    export PLATFORM_OS COLIMA_LIB
    startup_gate_functions >"$_gate_script"
    cat >>"$_gate_script" <<'RUN_STARTUP_GATE'
B='' D='' R=''
BUNDLE_DIR=$PWD
BIN_DIR=$DATACORE_STARTUP_BIN_DIR
check_startup >"$DATACORE_STARTUP_GATE_LOG" 2>&1
: > "$DATACORE_STARTUP_GATE_PASSED"
RUN_STARTUP_GATE
    _stderr="$TMP/startup-helper.stderr"
    if ! PATH="$_start_path" DATACORE_LOCAL_EDITION_STARTUP_GATE="$_gate_script" DATACORE_STARTUP_BIN_DIR="$BIN_DIR" \
      DATACORE_STARTUP_GATE_PASSED="$_gate_passed" DATACORE_STARTUP_GATE_LOG="$_gate_log" \
      "$_cmd" "$@" >"$_log" 2>"$_stderr"; then
      if [ -f "$_gate_log" ]; then cat "$_gate_log" >&2; fi
      cat "$_stderr" >>"$_log"
      startup_failed "$_log"
    fi
    # Keep post-commit warnings, including instructions for superseded credentials.
    cat "$_stderr" >&2
    if [ -n "$PREVIOUS_DIR" ]; then
      # The bundle owns the current link in the version directory. Publish the
      # wrapper's current link after verifying the bundle's promotion and last-good.
      if ! { [ -f "$_gate_passed" ] && [ "$(sed -n '1p' "$UPDATE_STATE")" = candidate-launching ] &&
        [ "$(sed -n '3p' "$UPDATE_STATE")" = "$BUNDLE_DIR" ] &&
        candidate_promotion_complete &&
        (point_current_at "$BUNDLE_DIR") &&
        sync_recovery_path "$(dirname "$BUNDLE_DIR")" &&
        sync_recovery_path "$DATA_HOME/.last-good-bundle" && sync_recovery_path "$DATA_HOME" &&
        write_update_phase candidate-ready; } >> "$_log" 2>&1; then
        printf 'The candidate did not complete readiness and promotion.\n' >> "$_log"
        startup_failed "$_log"
      fi
      finish_update_recovery
    fi
    [ -f "$_gate_passed" ] || startup_failed "$_log"
  else
    # Check Startup here when restarting an installed bundle, which writes no last-good record.
    if ! DATACORE_LOCAL_EDITION_SKIP_DOCTOR_GATE=1 ./start-datacore-local.sh >"$_log" 2>&1; then
      startup_failed "$_log"
    fi
    if ! (check_startup) >"$_gate_log" 2>&1; then
      cat "$_gate_log" >>"$_log"
      startup_failed "$_log"
    fi
  fi
  cat "$_gate_log"
  rm -f "$_log"
  set_runtime_url
}

# ---------------------------------------------------------------- 5b. trim the worker registry
#
# The bundle writes its worker registry as the full cartesian product of worker CLI x model alias x
# role: 29 entries, every one with a live token, on a machine that may have none of those CLIs
# installed. Fourteen of them are for a CLI the bundle's own catalogue flags as outside the default
# profile. That is not a configuration anybody chose, and it is the first thing a new user sees when
# they ask what workers they have.
#
# `datacore worker prune` keeps one worker per default-profile family, for the CLIs actually
# installed here, and moves the rest to a catalogue file beside the registry so `datacore worker
# add` can enable any of them later without minting anything.
lean_workers() {
  if [ "${PLATFORM_OS:-}" = macos ]; then
    prepare_colima_bundle "$INSTALL_ROOT/current"
    require_colima_runtime
  fi
  _w="$BIN_DIR/lib/worker.sh"
  if [ ! -f "$_w" ]; then
    die "The worker helper is missing at $_w. Re-run the installer to restore it."
  fi
  if ! _out=$(DATACORE_INSTALL_ROOT="$INSTALL_ROOT" DATACORE_HOME="$DATA_HOME" sh "$_w" prune 2>&1); then
    die "Could not apply your worker choices. The install is not ready." "$_out" \
      "Fix the reported problem, then run the installer again."
  fi
  printf '%s\n' "$_out"
  # Executor profiles are what the Coordinator dispatches from, and they used to be written only
  # as a side effect of enabling a worker through this helper. An install whose registry came
  # from the bundle's generator produced none, so the Coordinator silently fell back to the
  # example list in the image and workers outside it were undispatchable. Sync unconditionally:
  # it is idempotent, and it makes the profiles agree with the registry however the registry
  # was produced. A failure must stop the install: unsynced profiles may route to other workers.
  if ! _sync=$(DATACORE_INSTALL_ROOT="$INSTALL_ROOT" DATACORE_HOME="$DATA_HOME" sh "$_w" sync 2>&1); then
    die "Could not sync the worker configuration. The install is not ready." "$_sync" \
      "Fix the reported problem, then run the installer again."
  fi
  [ -z "$_sync" ] || printf '%s\n' "$_sync"
  _n=$(printf '%s\n' "$_out" | sed -n 's/^  \([0-9]\{1,\}\) worker(s) enabled.*/\1/p' | tail -1)
  if [ "${_n:-0}" = 0 ]; then
    if command -v claude >/dev/null 2>&1 || command -v codex >/dev/null 2>&1 \
       || command -v agy >/dev/null 2>&1 || command -v muse >/dev/null 2>&1; then
      WORKERS_SUMMARY="none enabled — run: datacore worker add <name>"
    else
      WORKERS_SUMMARY="none — no worker CLI installed (claude, codex, agy, muse)"
    fi
  else
    WORKERS_SUMMARY="$_n enabled"
  fi
}

# Keep the Startup functions together so the streamed installer can also pass
# them to a bundle as a standalone shell gate.
startup_gate_functions() {
  cat <<'STARTUP_GATE_FUNCTIONS'
ok()   { printf '  %s✓%s %s\n' "$B" "$R" "$*"; }
info() { printf '  %s·%s %s\n' "$D" "$R" "$*"; }
warn() { printf '  %s!%s %s\n' "$B" "$R" "$*"; }
die()  {
  printf '\n%sInstall stopped.%s %s\n\n' "$B" "$R" "$1" >&2
  shift
  while [ $# -gt 0 ]; do printf '%s\n' "$1" >&2; shift; done
  printf '\n' >&2
  exit 1
}

sha256_of() {
  if command -v shasum >/dev/null 2>&1; then _digest_line=$(shasum -a 256 "$1") || return 1
  elif command -v sha256sum >/dev/null 2>&1; then _digest_line=$(sha256sum "$1") || return 1
  else die "Neither shasum nor sha256sum is available; cannot verify the download."; fi
  printf '%s\n' "${_digest_line%% *}"
}

# Replace the version pointer atomically, including when it targets a directory.
point_current_at() {
  _target=$1
  _current="$INSTALL_ROOT/current"
  _expected=$(cd "$_target" && pwd -P) || die "Could not resolve $_target."
  if [ -e "$_current" ] && [ ! -L "$_current" ]; then
    die "$_current is not an installer symlink."
  fi
  ln -sfn "$_target" "$INSTALL_ROOT/current.new" &&
    { mv -h "$INSTALL_ROOT/current.new" "$_current" 2>/dev/null ||
      mv -T "$INSTALL_ROOT/current.new" "$_current"; } ||
    die "Could not replace $_current with a link to $_target."
  _resolved=$(cd "$_current" && pwd -P) && [ "$_resolved" = "$_expected" ] ||
    die "$_current does not resolve to $_target."
}

container_host_desc() {
  if [ "$PLATFORM_OS" = macos ]; then
    _chd_ctx=colima
  else
    _chd_ctx=$(docker context show 2>/dev/null) || _chd_ctx=""
  fi
  _chd_os=$(docker info --format '{{.OperatingSystem}}/{{.Architecture}}' 2>/dev/null) || _chd_os=""
  if [ -n "$_chd_ctx" ] && [ -n "$_chd_os" ]; then printf "'%s' (%s)" "$_chd_ctx" "$_chd_os"
  elif [ -n "$_chd_os" ]; then printf '%s' "$_chd_os"
  else printf 'unknown'; fi
}

report_container_host() {
  _rch=$(container_host_desc)
  [ "$_rch" = unknown ] || ok "containers run in $_rch"
}

ensure_container_runtime() {
  if [ "$PLATFORM_OS" = macos ]; then
    . "$COLIMA_LIB"
    require_no_desktop_stack "$COMPOSE_PROJECT" "$INSTALL_ROOT" "$BUNDLE_DIR" || exit 1
    ensure_colima_runtime
    ok "Colima is running"
    report_container_host
    return
  fi

  command -v docker >/dev/null 2>&1 ||
    die "No container runtime found." "Install Docker Engine, then retry: https://docs.docker.com/engine/install/"
  if docker info >/dev/null 2>&1; then ok "container runtime is running"; report_container_host; return; fi

  # A fresh Docker Engine install leaves the socket root-owned, so the daemon is running and the
  # user still cannot talk to it. Saying "install Docker" here sends people down the wrong path.
  case "$(docker info 2>&1 || true)" in
    *"permission denied"*)
      die "Docker is running, but your user is not allowed to use it." \
          "Add yourself to the docker group, then start a new shell and run this installer again:

  sudo usermod -aG docker \"$(id -un)\"

(Docker's own post-install step: https://docs.docker.com/engine/install/linux-postinstall/)" ;;
  esac
  die "Docker is installed but its daemon is not reachable." "Run 'sudo systemctl start docker', then retry."
}

# Who else is listening on this port, in the words of whatever tool the machine has.
port_owner() {
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$1" -sTCP:LISTEN 2>/dev/null | sed -n '2,6p' | sed 's/^/    /'
  elif command -v ss >/dev/null 2>&1; then
    ss -ltnp 2>/dev/null | grep ":$1 " | sed -n '1,5p' | sed 's/^/    /'
  fi
}

# A healthy /health proves a runtime is listening on the port. It does not prove it is THIS
# install's runtime. On macOS a colima/lima profile forwards VM ports to the host, so a second
# profile's Datacore -- or any earlier install still running -- answers just as happily on the
# port this install picked. Every token minted a moment ago then comes back 401 from a database
# that never saw it, and the only symptom is three token failures whose stated remediation
# ("re-mint") cannot ever fix them. So ask the runtime who it thinks we are: the bearer token
# this install wrote must resolve to the agent id this install wrote.
assert_runtime_is_ours() {
  _port="$1"
  # First value wins. A key repeated by a hand edit or a merge would otherwise make these
  # multi-line, and a two-line agent id can never equal the one the runtime resolves.
  _aid=$(grep '^DATACORE_WORKER_BRIDGE_AGENT_ID=' .env | head -1 | cut -d= -f2-)
  _tok_present=$(grep -c '^DATACORE_RUNTIME_BEARER_TOKEN=.' .env || true)
  if [ -z "$_aid" ] && [ "$_tok_present" = 0 ]; then
    info "runtime identity not verified (no bridge identity in .env)"
    return 0
  fi
  # Half an identity is not an install without one: it is a broken install, and skipping the
  # check here is how a stranger's runtime would get reported as ours.
  if [ -z "$_aid" ] || [ "$_tok_present" = 0 ]; then
    die "This install's bridge identity is incomplete." \
"$PWD/.env has $([ -z "$_aid" ] && echo 'a runtime token but no DATACORE_WORKER_BRIDGE_AGENT_ID' \
                                 || echo 'a bridge agent id but no DATACORE_RUNTIME_BEARER_TOKEN').
Without both, nothing can establish that the runtime on this port is this install's.

Re-run the installer to regenerate the identities."
  fi

  # The token goes through a curl config file, never argv: argv is readable by every process.
  # mktemp, not a PID-named path: $$ is predictable, and > would follow a file or symlink
  # another process planted there first. The trap matters because the curl below can wait ten
  # seconds, and a Ctrl-C in that window would otherwise leave the token on disk.
  _cfg=$(mktemp "${TMPDIR:-/tmp}/datacore-authcheck.XXXXXX")
  _cfgbody=$(mktemp "${TMPDIR:-/tmp}/datacore-authcheck.XXXXXX")
  trap 'rm -f "$_cfg" "$_cfgbody"' EXIT INT TERM
  printf 'header = "Authorization: Bearer %s"\n' \
    "$(grep '^DATACORE_RUNTIME_BEARER_TOKEN=' .env | head -1 | cut -d= -f2-)" >"$_cfg"
  _code=$(curl -s -m 10 -o "$_cfgbody" -w '%{http_code}' -K "$_cfg" \
            "$RUNTIME_URL/api/v1/auth/resolve" 2>/dev/null) || _code=000
  _body=$(cat "$_cfgbody" 2>/dev/null || true)
  rm -f "$_cfg" "$_cfgbody"
  trap - EXIT INT TERM

  case "$_code" in
    200)
      # Read the id out of the body rather than matching a substring of it: the
      # separator spacing in that JSON is not ours to depend on.
      _got=$(printf '%s' "$_body" \
        | sed -n 's/.*"authenticated_agent_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
      if [ "$_got" = "$_aid" ]; then
        ok "runtime is this install's (resolved as $_aid)"
        return 0
      fi
      die "The runtime on $RUNTIME_URL belongs to a different install." \
"It accepted this install's token but calls the caller '${_got:-unknown}', not '$_aid'.

$(runtime_port_diagnosis)" ;;
    401|403)
      # Do not overclaim. A stranger's runtime and our own runtime holding a token minted for
      # some other identity are indistinguishable from here; both answer /health and refuse
      # this token. Name both, or the user frees a port that was already theirs.
      die "The runtime on $RUNTIME_URL does not accept this install's identity." \
"It answers /health, but it rejects the token this install just minted (HTTP $_code).
Two things look exactly like this from here:
  - another Datacore owns port $_port, and this install is talking to it;
  - this runtime is ours, but its database never saw this token -- the identities in
    .env belong to a different install root or a wiped database.

$(runtime_port_diagnosis)" ;;
    000)
      die "The runtime on $RUNTIME_URL stopped answering." \
"It passed the health check, then /api/v1/auth/resolve could not be reached.

Diagnose: $BIN_DIR/datacore doctor" ;;
    *)
      die "The runtime on $RUNTIME_URL returned HTTP $_code for /api/v1/auth/resolve." \
"$(printf '%s' "$_body" | head -c 200)

Diagnose: $BIN_DIR/datacore doctor" ;;
  esac
}

runtime_port_diagnosis() {
  printf '  this install put its containers in : %s\n' "$(container_host_desc)"
  _po=$(port_owner "$_port")
  if [ -n "$_po" ]; then
    printf '  what holds port %s on this host:\n%s\n' "$_port" "$_po"
  fi
  printf '\nFix it either way:\n'
  printf '  - stop whatever else owns the port (another container runtime profile, an older\n'
  printf '    Datacore), then: %s/datacore start\n' "$BIN_DIR"
  printf '  - or give this install its own port: set DATACORE_HTTP_PORT in %s/.env,\n' "$PWD"
  printf '    then: %s/datacore start\n' "$BIN_DIR"
}

# A crash, an empty report, or a truncated report is a failed health check too. Kept as a
# standalone function so CI validates its doctor output with the same rule as the installer.
doctor_report_ok() {
  awk -v status="$2" -v allow_launchers="${3:-0}" '
    NF { last = NR }
    /^[^[:space:]]+[[:space:]]+(OK|FAIL|WARN|SKIP)[[:space:]]+[^[:space:]]+[[:space:]]*$/ {
      counts[$2]++
      if ($2 == "FAIL" && $3 !~ /^bridge_dispatch:launcher:/) blocking++
    }
    /^summary: [0-9]+ ok, [0-9]+ fail, [0-9]+ skip \([0-9]+ total\)$/ {
      summaries++; summary_line = NR
      ok = $2; fail = $4; warn = 0; skip = $6; total = $8; sub(/^\(/, "", total)
    }
    /^summary: [0-9]+ ok, [0-9]+ fail, [0-9]+ warn, [0-9]+ skip \([0-9]+ total\)$/ {
      summaries++; summary_line = NR
      ok = $2; fail = $4; warn = $6; skip = $8; total = $10; sub(/^\(/, "", total)
    }
    END {
      if (summaries != 1 || summary_line != last || total < 1 ||
          counts["OK"] != ok || counts["FAIL"] != fail || counts["WARN"] != warn || counts["SKIP"] != skip ||
          ok + fail + warn + skip != total) exit 1
      if (fail == 0) exit (status != 0)
      exit !(status == 1 && allow_launchers == 1 && blocking == 0)
    }
  ' "$1"
}

gate_on_doctor() {
  if [ "${PLATFORM_OS:-}" = macos ]; then
    . "$COLIMA_LIB"
    prepare_colima_bundle "$BUNDLE_DIR"
    require_colima_runtime
  fi
  _dlog="${TMPDIR:-/tmp}/datacore-doctor.$$.log"
  _doctor_status=0
  "$BUNDLE_DIR/doctor.sh" >"$_dlog" 2>&1 || _doctor_status=$?
  if ! doctor_report_ok "$_dlog" "$_doctor_status" 1; then
    die "Datacore started, but its health checks did not pass (doctor exit $_doctor_status)." \
      "The report must finish with a complete summary and no blocking failures.

Full report: $_dlog
Re-run:      $BIN_DIR/datacore doctor"
  fi
  _workers=$(grep ' FAIL ' "$_dlog" | grep -c 'bridge_dispatch:launcher:' || true)
  _warned=$(awk '/^[^[:space:]]+[[:space:]]+WARN[[:space:]]+[^[:space:]]+[[:space:]]*$/ { printf "%s%s", (n++ ? ", " : ""), $3 }' "$_dlog")
  rm -f "$_dlog"
  if [ "${_workers:-0}" -gt 0 ]; then
    ok "doctor: no blocking failures ($_workers optional worker CLI not installed)"
  else
    ok "doctor: no blocking failures"
  fi
  if [ -n "$_warned" ]; then
    warn "doctor: $_warned — run: datacore doctor"
  fi
}
set_runtime_url() {
  port=$(grep '^DATACORE_HTTP_PORT=' .env | head -1 | cut -d= -f2)
  RUNTIME_URL="http://127.0.0.1:${port:-53123}"
}

check_startup() {
  set_runtime_url
  i=0
  while [ "$i" -lt 60 ]; do
    curl -fsS -m 3 "$RUNTIME_URL/health" >/dev/null 2>&1 && break
    i=$((i + 1)); sleep 1
  done
  [ "$i" -lt 60 ] || die "Datacore started but never reported healthy." "Run: $BIN_DIR/datacore doctor"
  ok "runtime answers at $RUNTIME_URL"
  assert_runtime_is_ours "$port"
  gate_on_doctor
}

STARTUP_GATE_FUNCTIONS
}

eval "$(startup_gate_functions)"

# ---------------------------------------------------------------- 6. register AI clients

# Probe (token, bundle) with a real JSON-RPC initialize. Which tool bundle a minted token may use
# depends on the identity it authenticates as, which varies between installs, so never assume:
# try the richest bundle first and register only what a real handshake accepts.
mcp_bundle_works() {
  # The token goes in a curl config file, not on the command line: argv is readable by every
  # process on the machine for as long as the call runs.
  _mcfg="${TMPDIR:-/tmp}/datacore-mcpprobe.$$"
  ( umask 077
    printf 'header = "Authorization: Bearer %s"\nheader = "X-Datacore-MCP-Tool-Bundle: %s"\n' \
      "$1" "$2" >"$_mcfg" )
  if curl -fsS -m 10 -X POST "$RUNTIME_URL/mcp" -K "$_mcfg" \
       -H 'Content-Type: application/json' \
       -H 'Accept: application/json, text/event-stream' \
       -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"datacore-install","version":"1"}}}' \
       2>/dev/null | grep -q '"result"'; then
    _mrc=0
  else
    _mrc=1
  fi
  rm -f "$_mcfg"
  return $_mrc
}

# An identity resolves to exactly ONE MCP tool bundle, so the Claude Code slot cannot be both the
# interactive front door and the lifecycle recovery operator. The bundle names it for recovery on
# purpose -- without that, nothing holds lifecycle_operator and a stuck review has no actor
# permitted to give it a verdict -- which left the interactive client refused every front_door
# planning tool.
#
# The bundle now mints a second, front-door identity for the slot, but only when it writes its
# configuration, and it writes that only when .env is absent. Reinstalling the SAME version reuses
# the existing bundle directory, so .env is already there, the config step is skipped, and the new
# identity never appears. This fills that gap, which is the installer's job anyway: it already owns
# DATACORE_HOME and the worker project map for the same reason.
#
# Derivation matches the platform's: drop the recovery segment. An id that carries none already
# resolves to front_door, so there is nothing to derive and nothing to do.
ensure_front_door_identity() {
  _cc=$(grep '^DATACORE_CLAUDE_CODE_AGENT_ID=' "$BUNDLE_DIR/.env" 2>/dev/null | head -1 | cut -d= -f2-)
  [ -n "$_cc" ] || return 0
  _fd=$(grep '^DATACORE_CLAUDE_CODE_FRONT_DOOR_AGENT_ID=' "$BUNDLE_DIR/.env" 2>/dev/null | head -1 | cut -d= -f2-)
  if [ -z "$_fd" ]; then
    _fd=$(printf '%s' "$_cc" | sed -E 's/(^|-)(lifecycle|recovery)-operator-/\1/g')
    [ "$_fd" != "$_cc" ] || return 0
    printf 'DATACORE_CLAUDE_CODE_FRONT_DOOR_AGENT_ID=%s\n' "$_fd" >> "$BUNDLE_DIR/.env"
    info "added a front-door identity for Claude Code: $_fd"
  fi

  grep -q '^CLAUDE_CODE_FRONT_DOOR_TOKEN=' "$tokens" 2>/dev/null && return 0

  # Mint it through the Runtime CLI in the running stack, the same call and scopes the bundle uses.
  # The value is piped straight into the tokens file: putting a bearer token in a shell variable or
  # on a command line is how it ends up in a process listing or a shell history.
  _mint="${TMPDIR:-/tmp}/datacore-mint.$$"
  if [ "${PLATFORM_OS:-}" = macos ]; then
    prepare_colima_bundle "$BUNDLE_DIR"
    require_colima_runtime
  fi
  if ! (cd "$BUNDLE_DIR" && docker compose -p "$COMPOSE_PROJECT" -f docker-compose.yml exec -T runtime \
          /app/datacore agent-create --agent-id "$_fd" \
          --scopes 'events:read,events:write,facts:read,tasks:read,tasks:write') >"$_mint" 2>&1; then
    info "could not mint the front-door token; Claude Code keeps the recovery bundle"
    rm -f "$_mint"; return 0
  fi
  sed -n 's/.*"token"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/CLAUDE_CODE_FRONT_DOOR_TOKEN=\1/p' \
    "$_mint" >> "$tokens"
  rm -f "$_mint"
  if grep -q '^CLAUDE_CODE_FRONT_DOOR_TOKEN=' "$tokens"; then
    printf 'CLAUDE_CODE_FRONT_DOOR_AGENT_ID=%s\n' "$_fd" >> "$tokens"
    chmod 600 "$tokens" 2>/dev/null || true
    ok "minted a front_door identity for Claude Code"
  else
    info "the Runtime CLI returned no token; Claude Code keeps the recovery bundle"
  fi
}

# Write the command from this installer so it also works with older release assets.
write_desktop_registration_command() {
  cat > "$BIN_DIR/retry-claude-desktop-registration" <<'DESKTOP_REGISTRATION'
#!/bin/sh
set -eu

install_root=$(CDPATH='' cd -L "$(dirname "$0")/.." && pwd)
helper="$install_root/bin/lib/install-desktop-entry.py"
# The installer passes the bundle it just staged. A manual retry uses current.
bundle=${1:-"$install_root/current"}
config="$HOME/Library/Application Support/Claude/claude_desktop_config.json"

status=0
if [ -f "$helper" ]; then
  python3 -I "$helper" "$config" "$bundle/generated/claude-desktop.mcp.json" >/dev/null 2>&1 || status=$?
else
  status=127
fi

# Keep these codes in sync with lib/install-desktop-entry.py.
case "$status" in
  0) printf '%s\n' 'registered with Claude Desktop'; exit 0 ;;
  1)
    diagnostic='the generated Claude Desktop entry named no server; skipped'
    if [ "$#" -eq 0 ]; then printf '%s\n' "$diagnostic"; exit 0; fi
    ;;
  2) diagnostic='The Claude Desktop merge helper received incorrect arguments.' ;;
  3) diagnostic='The Claude Desktop merge helper could not read or write a required file.' ;;
  14) diagnostic='claude_desktop_config.json is not a JSON object' ;;
  15) diagnostic='claude_desktop_config.json has a non-object "mcpServers"' ;;
  18) diagnostic='claude_desktop_config.json has no "mcpServers" object after writing' ;;
  19) diagnostic='the generated entry does not match the saved Claude Desktop config' ;;
  20) diagnostic='an existing MCP server is missing from the saved Claude Desktop config' ;;
  *) diagnostic='The Claude Desktop merge helper failed unexpectedly.' ;;
esac
printf '%s\n' "$diagnostic" >&2
exit "$status"
DESKTOP_REGISTRATION
  chmod +x "$BIN_DIR/retry-claude-desktop-registration"
}

register_clients() {
  if [ "${DATACORE_SKIP_CLIENT_REGISTRATION:-0}" = 1 ]; then
    info "skipping client registration (DATACORE_SKIP_CLIENT_REGISTRATION)"
    return
  fi
  tokens="$BUNDLE_DIR/generated/client-tokens.env"
  [ -f "$tokens" ] || { info "no client tokens generated; skipping client registration"; return; }

  ensure_front_door_identity

  # shellcheck disable=SC1090
  set -a; . "$tokens"; set +a

  # The token comes out of a generated file, so treat it as data rather than a given: under
  # `set -u` a file that exists without this key aborts the whole install here, after the stack
  # is already running, with nothing but "CLAUDE_CODE_TOKEN: unbound variable".
  if [ -z "${CLAUDE_CODE_TOKEN:-}" ]; then
    info "no Claude Code token in $tokens; skipping client registration"
    return
  fi

  # front_door first. It is the bundle meant for an interactive AI client -- planning, briefing,
  # shaping and worker wakeup -- while lifecycle_operator is described by the platform as
  # "trusted lifecycle recovery operator tools for stuck review, wake, and closure repair".
  # Trying the recovery bundle first registered the client with it whenever it was permitted,
  # and the planning tools then came back "not granted" with no hint why.
  # Prefer the front-door identity's token when one was minted; it is the only one that can be
  # granted front_door. CLAUDE_CODE_TOKEN belongs to the recovery identity.
  CC_TOKEN="${CLAUDE_CODE_FRONT_DOOR_TOKEN:-$CLAUDE_CODE_TOKEN}"

  BUNDLE=''
  for candidate in front_door lifecycle_operator; do
    if mcp_bundle_works "$CC_TOKEN" "$candidate"; then BUNDLE="$candidate"; break; fi
  done
  [ -n "$BUNDLE" ] && ok "verified MCP access (bundle: $BUNDLE)" \
                   || { info "no tool bundle this identity may use; skipping registration"; return; }

  # An identity gets exactly one tool bundle: the platform resolves it from the agent id by
  # substring with Array.find, and every caller takes the first element. The Claude Code slot is
  # deliberately named "claude-code-lifecycle-operator-local-<date>" so that *something* holds
  # lifecycle_operator -- without it, a stuck review has no actor permitted to give it a verdict.
  # The cost is that the same identity is also the interactive client, and it cannot also hold
  # front_door. So the planning tools are refused, and the only honest thing this installer can do
  # is say which half the user got. Fixing it needs two identities, which is a platform change.
  if [ "$BUNDLE" = lifecycle_operator ]; then
    info "this identity holds the recovery bundle, so front_door is not available to it"
    info "  refused: create_planning_ledger, shape_task_for_execution, wake_worker, front_door_briefing"
    info "  cause: one identity resolves to one bundle, and this slot is the lifecycle-operator one"
    info "  available: get_tasks, log_event, search, and the review/closure recovery tools"
  fi

  if command -v claude >/dev/null 2>&1; then
    claude mcp remove datacore -s user >/dev/null 2>&1 || true
    # This one token does reach argv: `claude mcp add` accepts the header only as an argument.
    if claude mcp add --transport http --scope user datacore "$RUNTIME_URL/mcp" \
         --header "Authorization: Bearer $CC_TOKEN" \
         --header "X-Datacore-MCP-Tool-Bundle: $BUNDLE" >/dev/null 2>&1 &&
       # `mcp add` exiting 0 is not the same as an entry existing: it is scope- and
       # cwd-sensitive, so read it back rather than trusting the exit status.
       claude mcp get datacore >/dev/null 2>&1; then
      ok "registered with Claude Code"; REGISTERED='Claude Code'
    else
      info "could not register with Claude Code"
    fi
  else
    # Do not name `datacore connect` here: it is not implemented, and the bundle's own
    # connect-claude-code.sh writes a *project-scoped* entry keyed to the current directory,
    # which only works inside whatever folder the user happened to be standing in. Re-running
    # the installer registers at user scope, which is what the entry has to be.
    info "Claude Code not found — install it, then re-run this installer to register it"
  fi

  if [ -d "$HOME/Library/Application Support/Claude" ] && [ -x "$BUNDLE_DIR/write-claude-desktop-config.sh" ]; then
    if [ "${PLATFORM_OS:-}" = macos ]; then prepare_colima_bundle "$BUNDLE_DIR"; fi
    _dcfg="$HOME/Library/Application Support/Claude/claude_desktop_config.json"
    # The bundle's writer exits 0 having written a snippet *inside the bundle*; it never merges
    # into the user's config. So generate the snippet, then merge it here, then read it back.
    # Before this, a Mac user who ran the installer was simply told registration had failed.
    _dsnip="$BUNDLE_DIR/generated/claude-desktop.mcp.json"
    if ! "$BUNDLE_DIR/write-claude-desktop-config.sh" >/dev/null 2>&1 || [ ! -f "$_dsnip" ]; then
      info "could not generate the Claude Desktop entry"
    elif ! command -v python3 >/dev/null 2>&1; then
      info "python3 not available; merge $_dsnip into $_dcfg yourself"
    else
      _dmexit=0
      _dmmessage=$("$BIN_DIR/retry-claude-desktop-registration" "$BUNDLE_DIR" 2>&1) || _dmexit=$?
      if [ "$_dmexit" -eq 0 ]; then
        ok "$_dmmessage"
        REGISTERED="${REGISTERED:+$REGISTERED, }Claude Desktop"
      elif [ "$_dmexit" -eq 1 ]; then
        info "$_dmmessage"
      else
        _dmstatus="Claude Desktop registration failed."
        if [ "${DATACORE_SKIP_START:-0}" != 1 ]; then
          _dmversion=${BUNDLE_DIR##*/}
          _dmstatus="Datacore ${_dmversion#datacore-local-edition-} was promoted. $_dmstatus"
        fi
        die "$_dmstatus" "$_dmmessage" \
          'Set install_root to the absolute path of the install you updated, then run this command.' \
          '  "$install_root/bin/retry-claude-desktop-registration"'
      fi
    fi
  fi
}

# ---------------------------------------------------------------- 7. front-door command

# The front door is three files: the `datacore` dispatcher and the two lib scripts it execs for
# `provider` and `worker`. Installing only the dispatcher leaves those verbs dead, so place all
# three. Prefer siblings of this script (local run / dev); otherwise take them from the release.
CLI_FILES="datacore lib/provider.sh lib/worker.sh lib/project.sh lib/report.sh lib/connect.sh lib/uninstall.sh lib/uninstall-desktop-entry.py lib/install-desktop-entry.py lib/update-recovery.sh lib/colima.sh"

install_command() {
  mkdir -p "$BIN_DIR/lib"
  # A failed fix-forward download must leave the installed recovery command usable.
  CLI_STAGE=$(mktemp -d "$BIN_DIR/.cli-XXXXXXXX")
  mkdir "$CLI_STAGE/lib"
  if [ "$VERSION" = latest ]; then _rel="$RELEASE_BASE/latest/download"
  else _rel="$RELEASE_BASE/download/$VERSION"; fi

  # A helper listed in SHA256SUMS is required: a download failure or checksum mismatch stops the
  # install at this step with a clear reason. An unlisted helper stays optional: older releases
  # that do not carry a newer helper are skipped without fetching (avoiding retries on 404) and
  # warned at the end of this step. Installer-executed helpers (worker.sh, install-desktop-entry.py,
  # and datacore itself) are always required; if absent from SHA256SUMS, die early.
  _downloaded=0
  _missing=''
  for _f in $CLI_FILES; do
    # Under `curl | sh` there is no script file: $0 is "sh", so dirname gives the user's CWD and a
    # stray file of the same name there would be installed. Only trust a sibling when $0 is a file.
    if [ -n "$SELF_DIR" ] && [ -f "$SELF_DIR/$_f" ]; then
      cp "$SELF_DIR/$_f" "$CLI_STAGE/$_f"
      continue
    fi
    _name=$(basename "$_f")
    _url="$_rel/$_name"
    _want=$(grep " $_name\$" "${SUMS_FILE:-/dev/null}" 2>/dev/null | head -1 | cut -d' ' -f1 || true)
    if [ -z "$_want" ]; then
      case "$_name:${PLATFORM_OS:-}" in
        datacore:*|worker.sh:*|install-desktop-entry.py:*|colima.sh:macos)
          die "this release does not include $_name, which the installer needs"
          ;;
      esac
      _missing="${_missing:+$_missing, }$_name"
      continue
    fi
    if ! fetch "$_url" "$CLI_STAGE/$_f"; then
      die "Could not download $_name from $_url." \
          "This release carries it, so the download failed: check your network or try again in a few minutes."
    fi
    _got=$(sha256_of "$CLI_STAGE/$_f")
    if [ "$_want" != "$_got" ]; then
      die "Checksum mismatch on $_name — refusing to install." \
          "expected $_want" \
          "actual   $_got"
    fi
    _downloaded=1
  done
  chmod +x "$CLI_STAGE/datacore"
  if [ "${PLATFORM_OS:-}" = macos ]; then
    ( . "$CLI_STAGE/lib/colima.sh" && command -v docker_desktop_probe_targets >/dev/null 2>&1 &&
      command -v desktop_socket_identity >/dev/null 2>&1 ) ||
      die "[update_recovery_unavailable] This release must ship the current Colima helper."
  fi
  if [ -e "${UPDATE_STATE:-}" ] || [ -L "${UPDATE_STATE:-}" ] ||
     { [ -n "${PREVIOUS_DIR:-}" ] && [ "${DATACORE_SKIP_START:-0}" != 1 ]; }; then
    [ -f "$CLI_STAGE/lib/update-recovery.sh" ] &&
      ( . "$CLI_STAGE/lib/update-recovery.sh" && command -v require_update_state_v2 >/dev/null 2>&1 &&
        { [ "${PLATFORM_OS:-}" != macos ] || command -v require_update_launch_runtime >/dev/null 2>&1; } ) &&
      DATACORE_INSTALL_ROOT="$INSTALL_ROOT" "$CLI_STAGE/datacore" recover --help 2>/dev/null |
        grep -qF '[--restore-backup]' ||
      die "[update_recovery_unavailable] This release must ship a compatible recovery helper and its datacore command before updating existing data."
  fi
  for _f in $CLI_FILES; do
    if [ -f "$CLI_STAGE/$_f" ]; then mv -f "$CLI_STAGE/$_f" "$BIN_DIR/$_f"; fi
  done
  rmdir "$CLI_STAGE/lib" "$CLI_STAGE"
  CLI_STAGE=''
  write_desktop_registration_command

  if [ "$_downloaded" = 1 ]; then info "downloaded the datacore command from the release"; fi
  [ -x "$BIN_DIR/datacore" ] || die "The datacore command did not land at $BIN_DIR/datacore." \
      "Check that $BIN_DIR is writable, then re-run the installer."
  "$BIN_DIR/datacore" --help >/dev/null 2>&1 \
    || die "$BIN_DIR/datacore was installed but will not run." \
           "Run it directly to see why:  $BIN_DIR/datacore --help"
  ok "installed the datacore command to $BIN_DIR"
  if [ -n "$_missing" ]; then
    warn "not installed: $_missing — the matching 'datacore' subcommand will say it is unavailable"
  fi
  case ":$PATH:" in *":$BIN_DIR:"*) ;; *) info "add to PATH:  export PATH=\"$BIN_DIR:\$PATH\"" ;; esac
}

# ---------------------------------------------------------------- 7. autostart at login
#
# The bundle ships a launchd agent, but its plist hardcodes a PATH of homebrew and system
# directories. Every bundle script is `exec bun`, and a machine that had no bun got a private copy
# in $BIN_DIR, which is on none of those paths — so the agent would fail at every login with
# "exec: bun: not found". Install it, then prepend the directories that actually hold bun and the
# worker CLIs.
install_login_agent() {
  check_recovery_pending
  [ "${DATACORE_SKIP_LOGIN_AGENT:-0}" = 1 ] && { info "autostart skipped (DATACORE_SKIP_LOGIN_AGENT)"; return 0; }
  if [ "$PLATFORM_OS" != macos ]; then
    info "autostart at login is macOS-only here; start it yourself with: datacore start"
    return 0
  fi
  _installed_bundle=$(CDPATH= cd -P "$INSTALL_ROOT/current" && pwd -P) ||
    die "Could not resolve the installed bundle through $INSTALL_ROOT/current."
  if ! launcher_supports_colima "$_installed_bundle"; then
    # Update completion has already reported why its saved agent stayed off.
    if [ -z "${PREVIOUS_DIR:-}" ]; then colima_login_off; fi
    return 0
  fi
  prepare_colima_bundle "$_installed_bundle"
  _agent="$_installed_bundle/install-macos-login-agent.sh"
  [ -x "$_agent" ] || { info "this bundle ships no login agent; start with: datacore start"; return 0; }

  _plist="$HOME/Library/LaunchAgents/com.datacore.local-edition.plist"
  _alog="${TMPDIR:-/tmp}/datacore-login-agent.$$.log"
  if ! (cd "$_installed_bundle" && DATACORE_INSTALL_ROOT="$INSTALL_ROOT" "$_agent") >"$_alog" 2>&1; then
    warn "could not install the login agent; start Datacore yourself with: datacore start"
    info "$(tail -2 "$_alog" | tr '\n' ' ')"
    rm -f "$_alog"; return 0
  fi
  rm -f "$_alog"

  if [ -f "$_plist" ] && command -v plutil >/dev/null 2>&1; then
    _bun=$(command -v bun 2>/dev/null || true)
    [ -n "$_bun" ] && _bundir=$(dirname "$_bun") || _bundir="$BIN_DIR"
    _oldpath=$(plutil -extract EnvironmentVariables.PATH raw "$_plist" 2>/dev/null || true)
    [ -n "$_oldpath" ] || _oldpath="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    case ":$_oldpath:" in
      *":$_bundir:"*) ;;
      *)
        if plutil -replace EnvironmentVariables.PATH -string "$_bundir:$HOME/.local/bin:$_oldpath" "$_plist" 2>/dev/null; then
          # bootout unloads the agent; if the bootstrap that reloads it then fails, autostart has
          # been removed rather than fixed. Say so instead of letting the success line below imply
          # the agent is still there.
          _uid=$(id -u)
          launchctl bootout "gui/$_uid" "$_plist" >/dev/null 2>&1 || true
          if ! launchctl bootstrap "gui/$_uid" "$_plist" >/dev/null 2>&1; then
            warn "could not reload the login agent after updating its PATH"
            warn "start Datacore yourself with: datacore start, or re-run the installer"
            return 0
          fi
        else
          warn "could not add $_bundir to the login agent PATH; it may fail to start at login"
        fi
        ;;
    esac
  fi
  # Claim autostart only after reading back that the agent is actually registered. Everything
  # above can succeed command-by-command and still leave nothing loaded.
  _uid=$(id -u)
  if launchctl print "gui/$_uid/com.datacore.local-edition" >/dev/null 2>&1 ||
     launchctl list 2>/dev/null | grep -q 'com\.datacore\.local-edition'; then
    rm -f "$INSTALL_ROOT/.update-suspended-login-agent.plist"
    ok "starts automatically at login (remove it with: datacore uninstall)"
  else
    warn "the login agent is not registered, so Datacore will not start at login"
    warn "start it yourself with: datacore start"
  fi
}

# ---------------------------------------------------------------- summary

summarise_projects() {
  _ws_env="${BUNDLE_DIR:-}/.env"
  [ -n "${BUNDLE_DIR:-}" ] && [ -f "$_ws_env" ] || return 0
  _ws_placeholder_key=_unconfigured
  _ws_found=''
  while IFS= read -r _ws_line; do
    [ -n "$_ws_line" ] || continue
    _ws_val=${_ws_line#*=}
    _ws_val=$(printf '%s' "$_ws_val" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    case "$_ws_val" in
      \'*\') _ws_val=$(printf '%s' "$_ws_val" | sed "s/^'//; s/'\$//") ;;
      '"'*'"') _ws_val=$(printf '%s' "$_ws_val" | sed 's/^"//; s/"$//') ;;
    esac
    case "$_ws_val" in
      ''|'{}') ;;
      *'"'"$_ws_placeholder_key"'"'*) ;;
      *'"default":"'"$HOME"'"'*) ;;
      *) _ws_found="$_ws_val" ;;
    esac
  done <<WS_COPIES
$(grep '^DATACORE_WORKER_PROJECT_WORKSPACES=' "$_ws_env" 2>/dev/null || true)
WS_COPIES

  if [ -n "$_ws_found" ]; then
    PROJECTS_MAPPED=1
    PROJECTS_SUMMARY="mapped (see: datacore project list)"
  else
    PROJECTS_MAPPED=0
    PROJECTS_SUMMARY="none mapped — nothing can be dispatched yet"
  fi
}

print_summary() {
  ver=$(basename "$BUNDLE_DIR" | sed 's/^datacore-local-edition-//')

  # A worker is dispatched into the repository its project is mapped to, and an unmapped project
  # fails at that point no matter how healthy everything else is. So when nothing is mapped, that
  # is the next step -- ahead of restarting the client, which cannot help until it is done.
  if [ "${PROJECTS_MAPPED:-0}" = 0 ]; then
    _next="datacore project link <project> <path-to-repo>    (until then, nothing is dispatched)"
    _then="restart ${REGISTERED:-your AI client}, then ask it \"what tasks do I have?\""
  else
    _next="restart ${REGISTERED:-your AI client}, then ask it \"what tasks do I have?\""
    _then="datacore project list    (check the repository each project maps to)"
  fi

  cat <<EOF

${B}✓ Datacore $ver is running${R}

  Runtime    $RUNTIME_URL
  MCP        ${REGISTERED:-not registered}
  Workers    ${WORKERS_SUMMARY}
  Projects   ${PROJECTS_SUMMARY}
  Gateway    off

  Next:  $_next
  Then:  $_then
  Later: datacore worker list    (see them), datacore worker add <name>    (enable more)

EOF
}

# ---------------------------------------------------------------- main

main() {
  INSTALLER_CONFIRMED_NO_DESKTOP_STACK=0
  case "$#:${1:-}" in
    0:) ;;
    1:--confirm-no-docker-desktop-stack) INSTALLER_CONFIRMED_NO_DESKTOP_STACK=1 ;;
    *) die "Usage: sh install.sh [--confirm-no-docker-desktop-stack]" ;;
  esac
  say ""; say "${B}Installing Datacore${R}"
  step "Checking your machine";      detect_platform
  _requested_bundle=''
  _mac_bun_ready=0
  if [ -e "$UPDATE_STATE" ] || [ -L "$UPDATE_STATE" ]; then
    lock_install
    require_consistent_bundle_env "$INSTALL_ROOT/current/.env"
    require_consistent_pending_bundle_envs
    # A pending transaction may have been created by a helper without the
    # Desktop, dotenv and launcher checks. Upgrade it before invoking any bundle.
    if [ "${PLATFORM_OS:-}" = macos ] && ! (
      [ -f "$COLIMA_LIB" ] && . "$COLIMA_LIB" && command -v select_colima_target >/dev/null 2>&1 &&
        command -v docker_desktop_probe_targets >/dev/null 2>&1 &&
        command -v desktop_socket_identity >/dev/null 2>&1 &&
        [ -f "$BIN_DIR/lib/update-recovery.sh" ] && . "$BIN_DIR/lib/update-recovery.sh" &&
        command -v require_update_launch_runtime >/dev/null 2>&1
    ); then
      step "Downloading";             download_and_verify
      _requested_bundle=$BUNDLE_DIR
      step "Installing the command";  install_command
    fi
    if [ "$PLATFORM_OS" = macos ]; then
      ensure_bun
      _mac_bun_ready=1
    fi
    step "Checking the update runtime"
    prepare_pending_update
  fi
  if [ -z "$_requested_bundle" ]; then
    step "Downloading";              download_and_verify
  else
    BUNDLE_DIR=$_requested_bundle
  fi
  if [ -z "$INSTALL_LOCK" ]; then
    lock_install
    check_recovery_pending
  fi
  resolve_previous_bundle
  if [ -n "$PREVIOUS_DIR" ]; then require_consistent_bundle_env "$PREVIOUS_DIR/.env"; fi
  require_fix_forward_version
  if [ -z "$PREVIOUS_DIR" ]; then
    backup_before_update
    if [ "$PLATFORM_OS" != macos ]; then
      step "Preparing the runtime";   ensure_container_runtime
      ensure_bun
    fi
  fi
  step "Staging";                    stage_bundle
  require_consistent_bundle_env "$BUNDLE_DIR/.env"
  step "Licence";                    accept_eula
  if [ -z "$_requested_bundle" ]; then
    step "Installing the command";   install_command
  fi
  if [ "${PLATFORM_OS:-}" = macos ]; then . "$COLIMA_LIB"; fi
  if [ -n "$PREVIOUS_DIR" ] && [ "${DATACORE_SKIP_START:-0}" = 1 ]; then
    info "Staged $BUNDLE_DIR. The previous version remains selected. Run datacore update to activate a new bundle."
    return
  fi
  if [ "$PLATFORM_OS" = macos ] && [ "$_mac_bun_ready" = 0 ]; then ensure_bun; fi
  if [ -z "$PREVIOUS_DIR" ] && [ "$PLATFORM_OS" = macos ]; then
    prepare_colima_bundle "$BUNDLE_DIR"
    step "Preparing the runtime";     ensure_container_runtime
  fi
  if [ -n "$PREVIOUS_DIR" ]; then
    RECOVERY_LIB="$BIN_DIR/lib/update-recovery.sh"
    [ -f "$RECOVERY_LIB" ] || die "[update_recovery_unavailable] The recovery helper is missing."
    . "$RECOVERY_LIB"
    command -v require_update_state_v2 >/dev/null 2>&1 ||
      die "[update_recovery_unavailable] This release ships an incompatible recovery helper."
    step "Checking the previous stack's runtime"
    prepare_previous_runtime
    if [ "$PLATFORM_OS" != macos ]; then ensure_bun; fi
    _startup_support=$(mktemp "$BIN_DIR/lib/.update-startup.XXXXXXXX")
    startup_gate_functions > "$_startup_support" &&
      mv -f "$_startup_support" "$BIN_DIR/lib/update-startup.sh" ||
      die "Could not install the update readiness checks."
    sync_recovery_path "$BIN_DIR" recursive &&
      sync_recovery_path "$BUNDLE_DIR" recursive &&
      sync_recovery_path "$(dirname "$BUNDLE_DIR")" ||
      die "Could not sync the staged bundle and recovery command."
    backup_before_update
  fi
  step "Configuring";                prepare_env
  if [ "${DATACORE_SKIP_START:-0}" = 1 ]; then
    point_current_at "$BUNDLE_DIR"
    step "Starting"; info "skipped (DATACORE_SKIP_START)"; RUNTIME_URL="(not started)"
  else
    step "Starting"; start_stack
  fi
  if [ "${DATACORE_SKIP_START:-0}" != 1 ]; then
    step "Finishing";                install_login_agent
    step "Workers";                  lean_workers
  fi
  step "Connecting your AI clients"; register_clients

  summarise_projects
  print_summary
}

main "$@"
