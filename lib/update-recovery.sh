#!/bin/sh
# Installer-owned recovery for an interrupted update.

update_env_value() {
  _value=$(sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$2[[:space:]]*=[[:space:]]*//p" "$1" |
    tail -1 | sed 's/[[:space:]]#.*$//;s/[[:space:]]*$//')
  case "$_value" in
    \"*\"|\'*\') _value=${_value#?}; _value=${_value%?} ;;
  esac
  printf '%s\n' "$_value"
}

sync_recovery_path() {
  DATACORE_SYNC_PATH="$1" DATACORE_SYNC_RECURSIVE="${2:-}" bun -e '
    const fs = require("node:fs");
    const { join } = require("node:path");
    function flush(path) {
      const stat = fs.lstatSync(path);
      if (stat.isDirectory() && process.env.DATACORE_SYNC_RECURSIVE) {
        for (const entry of fs.readdirSync(path)) flush(join(path, entry));
      }
      if (stat.isDirectory() || stat.isFile()) {
        const fd = fs.openSync(path, "r");
        try { fs.fsyncSync(fd); } finally { fs.closeSync(fd); }
      }
    }
    flush(process.env.DATACORE_SYNC_PATH);
  '
}

write_update_phase() (
  umask 077
  state_tmp=$(mktemp "$UPDATE_STATE.XXXXXXXX") || exit 1
  trap 'rm -f "$state_tmp"' EXIT
  printf '%s\n' "$1" "$PREVIOUS_DIR" "$BUNDLE_DIR" "$DATA_HOME" "$COMPOSE_PROJECT" \
    "$PRE_UPDATE_BACKUP" "$BACKUP_DIGEST" "$BACKUP_LAYOUT" "$RESTORE_DIR" > "$state_tmp" &&
    sync_recovery_path "$state_tmp" && mv -f "$state_tmp" "$UPDATE_STATE" &&
    sync_recovery_path "$INSTALL_ROOT"
)

read_update_state() {
  [ ! -L "$UPDATE_STATE" ] && {
    IFS= read -r UPDATE_PHASE &&
    IFS= read -r PREVIOUS_DIR &&
    IFS= read -r BUNDLE_DIR &&
    IFS= read -r DATA_HOME &&
    IFS= read -r COMPOSE_PROJECT &&
    IFS= read -r PRE_UPDATE_BACKUP &&
    IFS= read -r BACKUP_DIGEST &&
    IFS= read -r BACKUP_LAYOUT &&
    IFS= read -r RESTORE_DIR
  } < "$UPDATE_STATE" || return 1
  case "$UPDATE_PHASE" in
    preparing|backup-taken|candidate-launching|candidate-ready|restore-staged|previous-starting) ;;
    *) return 1 ;;
  esac
  case "$DATA_HOME" in /?*) ;; *) return 1 ;; esac
  [ -n "$PREVIOUS_DIR" ] && [ -n "$BUNDLE_DIR" ] && [ -n "$COMPOSE_PROJECT" ]
}

recovery_failed() {
  die "[$1] $2" \
    "Pre-update backup: ${PRE_UPDATE_BACKUP:-not yet recorded}" \
    "Full output: $RECOVERY_LOG" "Retry with: datacore recover"
}

stop_update_stack() (
  cd "$1" && COMPOSE_PROFILES=litellm ./stop-datacore-local.sh
)

stage_update_restore() {
  # The checksum is from the installer snapshot, published before any candidate start.
  [ -n "$BACKUP_DIGEST" ] && [ -f "$PRE_UPDATE_BACKUP" ] &&
    [ "$(sha256_of "$PRE_UPDATE_BACKUP")" = "$BACKUP_DIGEST" ] || return 1
  RESTORE_DIR=$(mktemp -d "$DATA_HOME.recovery-XXXXXXXX") || return 1
  _incoming="$RESTORE_DIR/incoming"
  if ! mkdir "$_incoming" || ! tar -xpzf "$PRE_UPDATE_BACKUP" -C "$_incoming" ||
    ! verify_snapshot_layout "$_incoming" || ! sync_recovery_path "$_incoming" recursive ||
    ! sync_recovery_path "$RESTORE_DIR" || ! sync_recovery_path "$(dirname "$DATA_HOME")"; then
    rm -rf "$RESTORE_DIR"
    return 1
  fi
  # All extraction, validation and staging writes precede the first live rename.
  write_update_phase restore-staged
}

verify_snapshot_layout() {
  [ -d "$1" ] && [ ! -L "$1" ] || return 1
  case "$BACKUP_LAYOUT" in
    database)
      [ -d "$1/postgres" ] && [ ! -L "$1/postgres" ] &&
        [ ! -e "$1/postgres/postmaster.pid" ] && [ ! -L "$1/postgres/postmaster.pid" ] &&
        [ ! -L "$1/coordinator" ] && [ ! -L "$1/coordinator/executors.json" ] &&
        [ -f "$1/coordinator/executors.json" ] && [ -s "$1/coordinator/executors.json" ]
      ;;
    files) [ ! -e "$1/postgres" ] && [ ! -L "$1/postgres" ] ;;
    *) return 1 ;;
  esac
}

rename_data_directory() {
  # mv can fall back to copy-and-delete across devices. A mounted data directory
  # must fail here with its contents intact when rename(2) is unavailable.
  DATACORE_RENAME_SOURCE="$1" DATACORE_RENAME_DESTINATION="$2" bun -e '
    require("node:fs").renameSync(process.env.DATACORE_RENAME_SOURCE, process.env.DATACORE_RENAME_DESTINATION);
  '
}

swap_update_restore() {
  case "$RESTORE_DIR" in "$DATA_HOME".recovery-????????) ;; *) return 1 ;; esac
  [ -d "$RESTORE_DIR" ] && [ ! -L "$RESTORE_DIR" ] || return 1
  _incoming="$RESTORE_DIR/incoming"
  _displaced="$RESTORE_DIR/displaced"
  printf 'Displaced live data: %s\n' "$_displaced"
  # The marker precedes both renames. The three paths show which rename completed
  # if the installer was interrupted. Never extract again once the swap has begun.
  if [ -d "$_incoming" ]; then
    verify_snapshot_layout "$_incoming" || return 1
    if [ ! -e "$_displaced" ]; then
      [ -d "$DATA_HOME" ] && [ ! -L "$DATA_HOME" ] &&
        rename_data_directory "$DATA_HOME" "$_displaced" &&
        sync_recovery_path "$RESTORE_DIR" && sync_recovery_path "$(dirname "$DATA_HOME")" || return 1
    fi
    [ -d "$_displaced" ] && [ ! -e "$DATA_HOME" ] && [ ! -L "$DATA_HOME" ] || return 1
    if ! rename_data_directory "$_incoming" "$DATA_HOME"; then
      # Restore the original name when possible. The staged backup remains available.
      [ -e "$DATA_HOME" ] || rename_data_directory "$_displaced" "$DATA_HOME" || true
      return 1
    fi
  fi
  [ -d "$_displaced" ] && verify_snapshot_layout "$DATA_HOME" &&
    sync_recovery_path "$RESTORE_DIR" && sync_recovery_path "$(dirname "$DATA_HOME")" &&
    write_update_phase previous-starting
}

resume_update() {
  read_update_state || die "[rollback_state_invalid] Could not read $UPDATE_STATE." \
    "Keep the marker and archives. Determine which version last reached readiness before restoring any data."
  DATACORE_LOCAL_COMPOSE_PROJECT="$COMPOSE_PROJECT"; export DATACORE_LOCAL_COMPOSE_PROJECT
  case "$UPDATE_PHASE" in
    preparing|backup-taken)
      info "The candidate never launched. Starting the previous version with its existing data."
      write_update_phase previous-starting ||
        recovery_failed rollback_state_failed "Could not record that the previous version can start."
      ;;
    candidate-ready)
      point_current_at "$BUNDLE_DIR"
      # The bundle normally records last-good immediately after the readiness callback.
      _last_good=$(mktemp "$DATA_HOME/.last-good-bundle.XXXXXXXX") &&
        printf '%s\n' "$BUNDLE_DIR" > "$_last_good" &&
        sync_recovery_path "$_last_good" &&
        sync_recovery_path "$(dirname "$BUNDLE_DIR")" &&
        mv -f "$_last_good" "$DATA_HOME/.last-good-bundle" ||
        recovery_failed rollback_state_failed "The candidate passed readiness. Could not record it as last good."
      sync_recovery_path "$DATA_HOME" ||
        recovery_failed rollback_state_failed "The candidate passed readiness. Could not sync its last-good record."
      finish_update_recovery
      resume_update_login_agent "$BUNDLE_DIR"
      ok "The candidate passed readiness and remains current. Run datacore start if it is stopped."
      return 0
      ;;
    candidate-launching)
      info "The candidate may have migrated the data and did not reach readiness. Restoring the pre-update snapshot."
      point_current_at "$BUNDLE_DIR"
      stop_update_stack "$BUNDLE_DIR" >> "$RECOVERY_LOG" 2>&1 ||
        recovery_failed rollback_stop_failed "Could not stop the candidate for database rollback."
      if [ -e "$DATA_HOME/postgres/postmaster.pid" ]; then
        recovery_failed rollback_stop_failed "The candidate still has a PostgreSQL postmaster.pid after stopping. Verify that PostgreSQL stopped cleanly."
      fi
      stage_update_restore >> "$RECOVERY_LOG" 2>&1 ||
        recovery_failed rollback_restore_failed "Could not extract and verify the backup. The stack is stopped and live data is intact."
      swap_update_restore ||
        recovery_failed rollback_restore_failed "Could not finish the verified data swap. Keep both recovery directories."
      ;;
    restore-staged)
      swap_update_restore ||
        recovery_failed rollback_restore_failed "Could not finish the verified data swap. Keep both recovery directories."
      ;;
  esac

  point_current_at "$PREVIOUS_DIR"
  for _image in "$PREVIOUS_DIR"/images/*.tar; do
    [ -f "$_image" ] || continue
    docker load -i "$_image" >> "$RECOVERY_LOG" 2>&1 ||
      recovery_failed rollback_start_failed "Could not load the previous version's images."
  done
  if ! (
    cd "$PREVIOUS_DIR" || exit 1
    if grep -Eq '^DATACORE_LOCAL_ENABLE_LITELLM=["'"'"']?1["'"'"']?$' .env; then
      COMPOSE_PROFILES="${COMPOSE_PROFILES:+$COMPOSE_PROFILES,}litellm"
      export COMPOSE_PROFILES
    fi
    DATACORE_LOCAL_EDITION_SKIP_DOCTOR_GATE=1 ./start-datacore-local.sh
  ) >> "$RECOVERY_LOG" 2>&1; then
    stop_update_stack "$PREVIOUS_DIR" >> "$RECOVERY_LOG" 2>&1 || warn "Could not stop the previous stack."
    recovery_failed rollback_start_failed "The previous version could not start."
  fi
  if ! (cd "$PREVIOUS_DIR" && BUNDLE_DIR="$PREVIOUS_DIR" check_startup) >> "$RECOVERY_LOG" 2>&1; then
    stop_update_stack "$PREVIOUS_DIR" >> "$RECOVERY_LOG" 2>&1 || warn "Could not stop the previous stack."
    recovery_failed rollback_readiness_failed "The previous version failed readiness checks."
  fi
  finish_update_recovery
  resume_update_login_agent
  if [ -n "$RESTORE_DIR" ]; then
    ok "Rollback restored the database and verified $(basename "$PREVIOUS_DIR") is ready."
    info "Displaced live data retained at $RESTORE_DIR/displaced"
  else
    ok "The previous version passed readiness. Its data was left in place."
  fi
}

login_agent_paths() {
  LOGIN_LABEL=com.datacore.local-edition
  LOGIN_PLIST="$HOME/Library/LaunchAgents/$LOGIN_LABEL.plist"
  SUSPENDED_PLIST="$INSTALL_ROOT/.update-suspended-login-agent.plist"
  LOGIN_DOMAIN="gui/$(id -u)"
}

suspend_update_login_agent() {
  [ "${PLATFORM_OS:-}" = macos ] || return 0
  login_agent_paths
  if [ -f "$LOGIN_PLIST" ]; then
    [ ! -e "$SUSPENDED_PLIST" ] && mv "$LOGIN_PLIST" "$SUSPENDED_PLIST" || return 1
  fi
  # Remove the on-disk registration first so logging out and back in cannot reload it.
  if ! launchctl bootout "$LOGIN_DOMAIN/$LOGIN_LABEL" >/dev/null 2>&1 &&
    [ -f "$SUSPENDED_PLIST" ]; then
    launchctl unload "$SUSPENDED_PLIST" >/dev/null 2>&1 || true
    _loaded_agents=$(launchctl list 2>/dev/null) || return 1
    if printf '%s\n' "$_loaded_agents" | grep -qF "$LOGIN_LABEL"; then return 1; fi
  fi
  if launchctl print "$LOGIN_DOMAIN/$LOGIN_LABEL" >/dev/null 2>&1 ||
    launchctl list 2>/dev/null | grep -qF "$LOGIN_LABEL"; then
    return 1
  fi
  if [ -f "$SUSPENDED_PLIST" ]; then
    sync_recovery_path "$SUSPENDED_PLIST" && sync_recovery_path "$INSTALL_ROOT" &&
      sync_recovery_path "$(dirname "$LOGIN_PLIST")"
  fi
}

resume_update_login_agent() {
  login_agent_paths
  [ -f "$SUSPENDED_PLIST" ] || return 0
  if [ "$#" -gt 0 ]; then
    _launcher="$INSTALL_ROOT/current/support/launchd/start-datacore-local-login.sh"
    if [ ! -x "$_launcher" ] ||
      ! plutil -replace ProgramArguments.0 -string "$_launcher" "$SUSPENDED_PLIST"; then
      warn "Could not retarget the login agent to $1. Saved plist: $SUSPENDED_PLIST"
      return 0
    fi
  fi
  if [ -e "$LOGIN_PLIST" ] || ! mv "$SUSPENDED_PLIST" "$LOGIN_PLIST"; then
    warn "Could not put back the login agent at $LOGIN_PLIST. Saved plist: $SUSPENDED_PLIST"
    return 0
  fi
  launchctl bootstrap "$LOGIN_DOMAIN" "$LOGIN_PLIST" >/dev/null 2>&1 ||
    warn "Could not reload the login agent. It can load at your next login."
}

finish_update_recovery() {
  # Sync the selected bundle, restored data and readiness before unblocking start paths.
  sync_recovery_path "$INSTALL_ROOT" && rm -f "$UPDATE_STATE" && sync_recovery_path "$INSTALL_ROOT" ||
    recovery_failed rollback_state_failed "Could not clear the recovery marker."
}

recover_main() {
  set -eu
  [ "$#" -eq 0 ] || { printf 'Usage: datacore recover\n' >&2; exit 2; }
  INSTALL_ROOT=$DATACORE_INSTALL_ROOT
  BIN_DIR="$INSTALL_ROOT/bin"
  UPDATE_STATE="$INSTALL_ROOT/.pre-update-backup"
  [ -e "$UPDATE_STATE" ] || [ -L "$UPDATE_STATE" ] ||
    { printf 'No update recovery is pending.\n'; exit 0; }
  B='' D='' R=''
  . "$BIN_DIR/lib/update-startup.sh"
  RECOVERY_LOG=$(mktemp "$INSTALL_ROOT/.recovery-log.XXXXXXXX") || die "Could not create a recovery log."
  resume_update
}

case "${0##*/}" in update-recovery.sh) recover_main "$@" ;; esac
