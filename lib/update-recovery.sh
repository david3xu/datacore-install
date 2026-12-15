#!/bin/sh
# Recover or hold an interrupted installer update under the install lock.

update_env_value() {
  _value=$(sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$2[[:space:]]*=[[:space:]]*//p" "$1" |
    tail -1 | sed 's/[[:space:]]#.*$//;s/[[:space:]]*$//')
  case "$_value" in
    \"*\"|\'*\') _value=${_value#?}; _value=${_value%?} ;;
  esac
  printf '%s\n' "$_value"
}

update_bundle_data_home() {
  _configured_home=$(update_env_value "$1/.env" DATACORE_HOME) || return 1
  case "$_configured_home" in
    /*) printf '%s\n' "$_configured_home" ;;
    ''|change-me-*) return 1 ;;
    *) printf '%s/%s\n' "$1" "$_configured_home" ;;
  esac
}

sync_recovery_path() {
  # Runtime preparation can fail before the installer fetches its private Bun copy.
  case "${UPDATE_PHASE:-}" in
    runtime-pending|preparing) if ! command -v bun >/dev/null 2>&1; then sync; return; fi ;;
  esac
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
  {
    printf '%s\n' "$1" "$PREVIOUS_DIR" "$BUNDLE_DIR" "$DATA_HOME" "$COMPOSE_PROJECT" \
      "$PRE_UPDATE_BACKUP" "$BACKUP_DIGEST" update-runtime-v2 "$PLATFORM_OS" &&
    if [ "$PLATFORM_OS" = linux ]; then
      printf '%s\n' "$UPDATE_DOCKER_CONTEXT" "$UPDATE_DOCKER_ENDPOINT" "$UPDATE_DOCKER_ID"
    fi
  } > "$state_tmp" &&
    sync_recovery_path "$state_tmp" && mv -f "$state_tmp" "$UPDATE_STATE" &&
    sync_recovery_path "$INSTALL_ROOT"
)

update_pending() { [ -e "$UPDATE_STATE" ] || [ -L "$UPDATE_STATE" ]; }

read_update_state() {
  [ ! -L "$UPDATE_STATE" ] && {
    IFS= read -r UPDATE_PHASE &&
    IFS= read -r PREVIOUS_DIR &&
    IFS= read -r BUNDLE_DIR &&
    IFS= read -r DATA_HOME &&
    IFS= read -r COMPOSE_PROJECT &&
    IFS= read -r PRE_UPDATE_BACKUP &&
    IFS= read -r BACKUP_DIGEST &&
    IFS= read -r _state_format && [ "$_state_format" = update-runtime-v2 ] &&
    IFS= read -r _state_platform && [ "$_state_platform" = "$PLATFORM_OS" ] &&
    if [ "$PLATFORM_OS" = linux ]; then
      IFS= read -r UPDATE_DOCKER_CONTEXT &&
      IFS= read -r UPDATE_DOCKER_ENDPOINT &&
      IFS= read -r UPDATE_DOCKER_ID
    fi &&
    # Reject unexpected fields, including a Docker endpoint in a macOS marker.
    ! IFS= read -r _extra && [ -z "$_extra" ]
  } < "$UPDATE_STATE" || return 1
  case "$UPDATE_PHASE" in
    runtime-pending|preparing|backup-taken|candidate-launching|candidate-ready|restoring|previous-starting|previous-unhealthy|previous-restored) ;;
    *) return 1 ;;
  esac
  case "$DATA_HOME" in /?*) ;; *) return 1 ;; esac
  [ -n "$PREVIOUS_DIR" ] && [ -n "$BUNDLE_DIR" ] && [ -n "$COMPOSE_PROJECT" ] || return 1
  if [ "$UPDATE_PHASE" = runtime-pending ]; then
    [ "$PLATFORM_OS" = linux ] &&
      [ -z "$UPDATE_DOCKER_ID$UPDATE_DOCKER_CONTEXT$UPDATE_DOCKER_ENDPOINT$PRE_UPDATE_BACKUP$BACKUP_DIGEST" ]
  elif [ "$PLATFORM_OS" = linux ]; then
    [ -n "$UPDATE_DOCKER_CONTEXT" ] && [ -n "$UPDATE_DOCKER_ENDPOINT" ] && [ -n "$UPDATE_DOCKER_ID" ]
  fi
}

invalid_update_state() {
  die "[rollback_state_invalid] Could not use the recovery state at $UPDATE_STATE." \
    "Keep the recovery marker and the pre-update archive. Leave the Datacore stack stopped." \
    "Open an issue in this repository and include the recovery marker path: $UPDATE_STATE"
}

prepare_colima_update_targets() {
  prepare_colima_bundle "${PREVIOUS_DIR:-}" "${BUNDLE_DIR:-}"
}

activate_update_runtime() {
  if [ "$PLATFORM_OS" = macos ]; then
    [ -f "$COLIMA_LIB" ] || die "[update_recovery_unavailable] The Colima helper is missing. Re-run the installer to restore it."
    . "$COLIMA_LIB"
    prepare_colima_update_targets
    export_colima_project "$COMPOSE_PROJECT"
    case "${UPDATE_PHASE:-}" in
      candidate-launching|candidate-ready|restoring) ;;
      *) require_no_desktop_stack "$COMPOSE_PROJECT" || exit 1 ;;
    esac
    ensure_colima_runtime
  elif [ "$UPDATE_PHASE" != runtime-pending ]; then
    # Pin the native Docker endpoint during recovery even if the active context changed.
    unset DOCKER_HOST DOCKER_CONTEXT
    if [ "$UPDATE_DOCKER_CONTEXT" = default ]; then
      DOCKER_HOST=$UPDATE_DOCKER_ENDPOINT; export DOCKER_HOST
    else
      DOCKER_CONTEXT=$UPDATE_DOCKER_CONTEXT; export DOCKER_CONTEXT
    fi
    require_update_runtime
  fi
}

require_update_state_v2() {
  read_update_state || invalid_update_state
  if [ "$PLATFORM_OS" = linux ] && [ -f "$COLIMA_LIB" ]; then
    . "$COLIMA_LIB"
    if command -v require_consistent_bundle_env >/dev/null 2>&1; then
      require_consistent_bundle_env "$PREVIOUS_DIR/.env"
      require_consistent_bundle_env "$BUNDLE_DIR/.env"
    fi
  fi
  DATACORE_LOCAL_COMPOSE_PROJECT="$COMPOSE_PROJECT"; export DATACORE_LOCAL_COMPOSE_PROJECT
  activate_update_runtime
}

update_docker_endpoint() {
  if [ "$1" = default ] && [ -n "${DOCKER_HOST:-}" ]; then
    printf '%s\n' "$DOCKER_HOST"
  else
    docker context inspect "$1" --format '{{.Endpoints.docker.Host}}' 2>/dev/null
  fi
}

require_update_runtime() {
  if [ "$PLATFORM_OS" = macos ]; then
    require_colima_runtime
    return
  fi
  if _endpoint=$(update_docker_endpoint "$UPDATE_DOCKER_CONTEXT") && [ "$_endpoint" = "$UPDATE_DOCKER_ENDPOINT" ] &&
    _daemon_id=$(docker info --format '{{.ID}}' 2>/dev/null) && [ "$_daemon_id" = "$UPDATE_DOCKER_ID" ]; then
    return 0
  fi
  case "${UPDATE_PHASE:-}" in
    preparing) _runtime_retry='datacore update' ;;
    *) _runtime_retry="datacore recover${RECOVERY_OPTION:+ $RECOVERY_OPTION}" ;;
  esac
  die "[update_runtime_unavailable] The recorded Docker Engine for context '$UPDATE_DOCKER_CONTEXT' is unavailable." \
    "Start Docker Engine, restore the recorded endpoint if it changed, then run: $_runtime_retry"
}

require_update_launch_runtime() {
  if [ "$PLATFORM_OS" = macos ]; then require_no_desktop_stack "$COMPOSE_PROJECT" || exit 1; fi
  require_update_runtime
}

candidate_promotion_complete() {
  _bundle_current="$(dirname "$BUNDLE_DIR")/current"
  [ -L "$_bundle_current" ] && [ "$(cd "$_bundle_current" && pwd -P)" = "$BUNDLE_DIR" ] &&
    [ "$(cat "$DATA_HOME/.last-good-bundle")" = "$BUNDLE_DIR" ]
}

recovery_failed() {
  _recovery_retry="Retry with: datacore recover${RECOVERY_OPTION:+ $RECOVERY_OPTION}"
  if [ "${UPDATE_PHASE:-}" = preparing ]; then
    _recovery_retry="Fix the reported problem, then run: datacore update"
  fi
  die "[$1] $2" \
    "Pre-update backup: ${PRE_UPDATE_BACKUP:-not yet recorded}" \
    "Full output: $RECOVERY_LOG" "$_recovery_retry"
}

stop_update_stack() (
  if [ "$PLATFORM_OS" = macos ]; then prepare_colima_bundle "$1"; fi
  cd "$1" && COMPOSE_PROFILES=litellm ./stop-datacore-local.sh >> "$RECOVERY_LOG" 2>&1
)

list_running_update_containers() {
  require_update_runtime
  _listed=0
  _running=$(docker ps -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" 2>> "$RECOVERY_LOG") || _listed=$?
  require_update_runtime
  return "$_listed"
}

stop_recovery_stack() {
  # The bundle stops host helpers and runs Compose stop. A failed upgrade may
  # have reverted its .env. Check the recorded project directly for survivors.
  require_update_runtime
  stop_update_stack "$1" ||
    warn "The stop helper for ${1##*/} failed. See $RECOVERY_LOG."
  list_running_update_containers || return 1
  if [ -n "$_running" ]; then
    printf '%s\n' "$_running" | while IFS= read -r _container; do
      docker stop "$_container" >> "$RECOVERY_LOG" 2>&1 || exit 1
    done || { require_update_runtime; return 1; }
    list_running_update_containers || return 1
  fi
  [ -z "$_running" ]
}

hold_update_stack() {
  # Attempt both: an agent error must not prevent stopping the containers.
  _hold_error=''
  suspend_update_login_agent || _hold_error="Could not disarm the login agent."
  stop_recovery_stack "$BUNDLE_DIR" || _hold_error="$_hold_error Could not confirm that the candidate containers stopped."
  [ -z "$_hold_error" ]
}

update_failed_after_start() {
  _message="The candidate may have migrated the database. Datacore is stopped and recovery is pending."
  if ! hold_update_stack; then
    _message="The candidate may have migrated the database. Recovery is pending. $_hold_error"
  fi
  _restore_advice="Restoring this backup requires a newer installer or bundle with a compatible restore helper."
  if restore_destination_matches && supports_installer_restore; then
    _restore_advice="Go back using the backup with: datacore recover --restore-backup"
  fi
  die "[update_failed_after_start] $_message" \
    "Your data and the pre-update backup archive are kept." \
    "Pre-update backup: $PRE_UPDATE_BACKUP" \
    "Retry the update with: datacore update" \
    "$_restore_advice" \
    "Full output: $RECOVERY_LOG"
}

restore_destination_matches() {
  _restore_home=$(update_bundle_data_home "$PREVIOUS_DIR" 2>/dev/null) &&
    [ "$(cd -P "$_restore_home" 2>/dev/null && pwd -P)" = "$DATA_HOME" ]
}

require_restore_destination() {
  restore_destination_matches ||
    recovery_failed update_restore_destination_mismatch \
      "The previous bundle's data directory changed or cannot be resolved. Set DATACORE_HOME in $PREVIOUS_DIR/.env or repair its symlink so it resolves to the recorded directory: $DATA_HOME."
}

supports_installer_restore() (
  if [ "$PLATFORM_OS" = macos ]; then prepare_colima_bundle "$PREVIOUS_DIR"; fi
  cd "$PREVIOUS_DIR" && ./restore-datacore-local.sh --supports-installer-restore-v2 >> "$RECOVERY_LOG" 2>&1
)

restore_pending() {
  die "[update_restore_pending] A restore was interrupted or could have changed live data." \
    "Keep the recovery marker and the pre-update archive: $PRE_UPDATE_BACKUP" \
    "To finish restoring that archive, run: datacore recover --restore-backup"
}

restore_previous_backup() {
  RECOVERY_OPTION=--restore-backup
  hold_update_stack ||
    recovery_failed rollback_stop_failed "$_hold_error"
  require_restore_destination
  [ -n "$BACKUP_DIGEST" ] && [ -f "$PRE_UPDATE_BACKUP" ] &&
    [ "$(sha256_of "$PRE_UPDATE_BACKUP")" = "$BACKUP_DIGEST" ] ||
    recovery_failed rollback_restore_failed "The recorded pre-update archive is missing or failed checksum verification."
  # This is a bundle capability check. Legacy restore helpers can delete data
  # before extraction, overwrite dispatch state or extract PGDATA as the host user.
  if ! supports_installer_restore; then
    die "[update_restore_unsupported] The previous bundle has no compatible recovery restore." \
      "Keep the pre-update backup: $PRE_UPDATE_BACKUP" \
      "Retry the update with: datacore update" \
      "Restoring this backup requires a newer installer or bundle with a compatible restore helper." \
      "Full output: $RECOVERY_LOG"
  fi
  require_update_launch_runtime
  if [ "$PLATFORM_OS" = macos ]; then prepare_colima_bundle "$PREVIOUS_DIR"; fi
  write_update_phase restoring ||
    recovery_failed rollback_state_failed "Could not record the requested restore."
  if (cd "$PREVIOUS_DIR" && ./restore-datacore-local.sh --installer-restore "$PRE_UPDATE_BACKUP" "$DATA_HOME") >> "$RECOVERY_LOG" 2>&1; then
    write_update_phase previous-restored ||
      recovery_failed rollback_state_failed "Could not record the completed restore."
  else
    _restore_status=$?
    # A failed retry cannot rule out changes from an earlier interrupted attempt.
    if [ "$_restore_status" -eq 75 ] && [ "$UPDATE_PHASE" = candidate-launching ]; then
      write_update_phase candidate-launching ||
        recovery_failed rollback_state_failed "Could not return the update to its recovery hold."
      die "[rollback_restore_failed] The restore failed before changing data. The update is back on hold." \
        "Pre-update backup: $PRE_UPDATE_BACKUP" \
        "Full output: $RECOVERY_LOG" \
        "Retry with: datacore update or datacore recover --restore-backup"
    fi
    stop_recovery_stack "$PREVIOUS_DIR" || warn "Could not stop the previous stack."
    recovery_failed rollback_restore_failed "The restore did not complete and live data may have changed."
  fi
}

try_start_previous_version() {
  require_update_runtime
  _previous_failure=rollback_start_failed
  _previous_problem="Could not load the previous version's images."
  for _image in "$PREVIOUS_DIR"/images/*.tar; do
    [ -f "$_image" ] || continue
    docker load -i "$_image" >> "$RECOVERY_LOG" 2>&1 || return 1
  done
  require_update_launch_runtime
  if [ "$PLATFORM_OS" = macos ]; then prepare_colima_bundle "$PREVIOUS_DIR"; fi
  _previous_problem="The previous version could not start."
  (
    cd "$PREVIOUS_DIR" || exit 1
    if grep -Eq '^DATACORE_LOCAL_ENABLE_LITELLM=["'"'"']?1["'"'"']?$' .env; then
      COMPOSE_PROFILES="${COMPOSE_PROFILES:+$COMPOSE_PROFILES,}litellm"
      export COMPOSE_PROFILES
    fi
    DATACORE_LOCAL_EDITION_SKIP_DOCTOR_GATE=1 ./start-datacore-local.sh
  ) >> "$RECOVERY_LOG" 2>&1 || return 1
  _previous_failure=rollback_readiness_failed
  _previous_problem="The previous version failed readiness checks."
  (cd "$PREVIOUS_DIR" && BUNDLE_DIR="$PREVIOUS_DIR" check_startup) >> "$RECOVERY_LOG" 2>&1
}

start_previous_version() {
  if ! try_start_previous_version; then
    stop_recovery_stack "$PREVIOUS_DIR" || warn "Could not stop the previous stack."
    if [ "$UPDATE_PHASE" = previous-starting ]; then
      write_update_phase previous-unhealthy ||
        recovery_failed rollback_state_failed "Could not record that the previous version is unhealthy."
      if [ "${1:-}" = update ]; then
        warn "$_previous_problem Continuing the update. Full output: $RECOVERY_LOG"
        return
      fi
      die "[update_previous_unhealthy] $_previous_problem The candidate never launched." \
        "Retry the update with: datacore update" "Full output: $RECOVERY_LOG"
    fi
    recovery_failed "$_previous_failure" "$_previous_problem"
  fi
  require_update_runtime
  (point_current_at "$PREVIOUS_DIR") ||
    recovery_failed rollback_state_failed "Could not select the previous version."
  _last_good=$(mktemp "$DATA_HOME/.last-good-bundle.XXXXXXXX") &&
    printf '%s\n' "$PREVIOUS_DIR" > "$_last_good" && sync_recovery_path "$_last_good" &&
    mv -f "$_last_good" "$DATA_HOME/.last-good-bundle" && sync_recovery_path "$DATA_HOME" ||
    recovery_failed rollback_state_failed "Could not record the previous version as last good."
  finish_update_recovery
}

start_restored_version() {
  require_restore_destination
  start_previous_version
  ok "The previous version passed readiness after restoring $PRE_UPDATE_BACKUP."
}

resume_update() {
  case "$UPDATE_PHASE" in
    runtime-pending)
      die "[update_runtime_unavailable] Docker Engine for Compose project '$COMPOSE_PROJECT' is unavailable." \
        "Start Docker Engine, then run: datacore update"
      ;;
    preparing)
      die "[update_backup_failed] The pre-update backup and shutdown have not been verified." \
        "Confirm PostgreSQL shut down cleanly and check the reported backup error. Then run: datacore update"
      ;;
    backup-taken|previous-starting|previous-unhealthy)
      [ -z "${RECOVERY_OPTION:-}" ] ||
        die "[update_restore_not_needed] The candidate never launched. Run datacore recover or datacore update."
      if [ "$UPDATE_PHASE" = previous-unhealthy ] && [ "${1:-}" = update ]; then
        warn "The previous version failed to start or pass readiness checks. Continuing the update."
        return
      fi
      suspend_update_login_agent ||
        recovery_failed update_login_agent_failed "Could not disarm the macOS login agent."
      info "The candidate never launched. Starting the previous version with its existing data."
      write_update_phase previous-starting ||
        recovery_failed rollback_state_failed "Could not record that the previous version can start."
      UPDATE_PHASE=previous-starting
      start_previous_version "${1:-}"
      if ! update_pending; then ok "The previous version passed readiness. Its data was left in place."; fi
      ;;
    candidate-ready)
      if ! candidate_promotion_complete ||
        [ "$(cd "$INSTALL_ROOT/current" && pwd -P)" != "$BUNDLE_DIR" ]; then
        write_update_phase candidate-launching ||
          recovery_failed rollback_state_failed "Could not record the incomplete promotion."
        update_failed_after_start
      fi
      finish_update_recovery
      ok "The candidate passed readiness and remains current. Run datacore start if it is stopped."
      ;;
    candidate-launching|restoring)
      if [ "${RECOVERY_OPTION:-}" != --restore-backup ]; then
        if [ "$UPDATE_PHASE" = candidate-launching ]; then update_failed_after_start; fi
        restore_pending
      fi
      restore_previous_backup
      # Fall through to previous-restored on the next recover if startup fails.
      start_restored_version
      ;;
    previous-restored)
      start_restored_version
      ;;
  esac
}

login_agent_paths() {
  LOGIN_LABEL=com.datacore.local-edition
  LOGIN_PLIST="$HOME/Library/LaunchAgents/$LOGIN_LABEL.plist"
  SUSPENDED_PLIST="$INSTALL_ROOT/.update-suspended-login-agent.plist"
  LOGIN_DOMAIN="gui/$(id -u)"
}

login_agent_loaded() {
  launchctl print "$LOGIN_DOMAIN/$LOGIN_LABEL" >/dev/null 2>&1 ||
    launchctl list 2>/dev/null | grep -qF "$LOGIN_LABEL"
}

suspend_update_login_agent() {
  [ "${PLATFORM_OS:-}" = macos ] || return 0
  login_agent_paths
  # Removing the on-disk registration prevents a fresh login from loading it.
  if [ -f "$LOGIN_PLIST" ]; then
    [ ! -e "$SUSPENDED_PLIST" ] && mv "$LOGIN_PLIST" "$SUSPENDED_PLIST" || return 1
  fi
  if login_agent_loaded; then
    launchctl bootout "$LOGIN_DOMAIN/$LOGIN_LABEL" >/dev/null 2>&1 ||
      launchctl unload "$SUSPENDED_PLIST" >/dev/null 2>&1 || return 1
    if login_agent_loaded; then return 1; fi
  fi
  if [ -f "$SUSPENDED_PLIST" ]; then
    sync_recovery_path "$SUSPENDED_PLIST" && sync_recovery_path "$INSTALL_ROOT" &&
      sync_recovery_path "$(dirname "$LOGIN_PLIST")" || return 1
  fi
}

resume_update_login_agent() {
  [ "${PLATFORM_OS:-}" = macos ] || return 0
  if [ "${DATACORE_SKIP_LOGIN_AGENT:-0}" = 1 ] ||
     ! launcher_supports_colima "$INSTALL_ROOT/current"; then
    suspend_update_login_agent
    return
  fi
  login_agent_paths
  if [ -f "$SUSPENDED_PLIST" ]; then
    [ ! -e "$LOGIN_PLIST" ] || return 1
    _rearm_plist=$SUSPENDED_PLIST
  else
    [ -f "$LOGIN_PLIST" ] && ! login_agent_loaded || return 0
    _rearm_plist=$LOGIN_PLIST
  fi
  # A saved plist can refer to a different version. Start the selected bundle
  # through the wrapper, which takes the install lock and checks the hold.
  [ -x "$BIN_DIR/datacore" ] &&
    plutil -replace ProgramArguments.0 -string "$BIN_DIR/datacore" "$_rearm_plist" &&
    { plutil -replace ProgramArguments.1 -string start "$_rearm_plist" 2>/dev/null ||
      plutil -insert ProgramArguments.1 -string start "$_rearm_plist"; } || return 1
  if [ "$_rearm_plist" = "$SUSPENDED_PLIST" ]; then
    mv "$SUSPENDED_PLIST" "$LOGIN_PLIST" || return 1
  fi
  sync_recovery_path "$LOGIN_PLIST" && sync_recovery_path "$(dirname "$LOGIN_PLIST")" &&
    sync_recovery_path "$INSTALL_ROOT" &&
    launchctl bootstrap "$LOGIN_DOMAIN" "$LOGIN_PLIST" >/dev/null 2>&1 && login_agent_loaded
}

repair_update_login_agent() {
  resume_update_login_agent ||
    die "[update_login_agent_failed] Could not reload the macOS login agent." \
      "Retry with: datacore recover"
}

finish_update_recovery() {
  # If interrupted after clearing the hold, recover can repair the saved or unloaded plist.
  sync_recovery_path "$INSTALL_ROOT" && rm -f "$UPDATE_STATE" ||
    recovery_failed rollback_state_failed "Could not clear the recovery marker."
  repair_update_login_agent
  sync_recovery_path "$INSTALL_ROOT" ||
    recovery_failed rollback_state_failed "Could not sync the cleared recovery marker."
  if [ "$PLATFORM_OS" = macos ] && [ "${DATACORE_SKIP_LOGIN_AGENT:-0}" != 1 ] &&
     ! launcher_supports_colima "$INSTALL_ROOT/current"; then
    colima_login_off
  fi
}

recover_main() {
  set -eu
  RECOVERY_OPTION=''
  _legacy_confirmation=0
  for _recover_arg do
    case "$_recover_arg:$RECOVERY_OPTION:$_legacy_confirmation" in
      --restore-backup::*) RECOVERY_OPTION=--restore-backup ;;
      --confirm-no-docker-desktop-stack:*:0) _legacy_confirmation=1 ;;
      *) printf 'Usage: datacore recover [--restore-backup]\n' >&2; exit 2 ;;
    esac
  done
  INSTALL_ROOT=$DATACORE_INSTALL_ROOT
  BIN_DIR="$INSTALL_ROOT/bin"
  COLIMA_LIB="$BIN_DIR/lib/colima.sh"
  UPDATE_STATE="$INSTALL_ROOT/.pre-update-backup"
  B='' D='' R=''
  die() { printf '%s\n' "$@" >&2; exit 1; }
  PLATFORM_OS=linux
  if [ "$(uname -s)" = Darwin ]; then PLATFORM_OS=macos; fi
  if ! update_pending; then
    if [ "$PLATFORM_OS" = macos ]; then
      . "$COLIMA_LIB"
      login_agent_paths
      if [ "${DATACORE_SKIP_LOGIN_AGENT:-0}" != 1 ] && launcher_supports_colima "$INSTALL_ROOT/current" &&
         { [ -f "$SUSPENDED_PLIST" ] || { [ -f "$LOGIN_PLIST" ] && ! login_agent_loaded; }; }; then
        COMPOSE_PROJECT=${DATACORE_LOCAL_COMPOSE_PROJECT:-datacore-local}
        prepare_colima_bundle "$INSTALL_ROOT/current"
        activate_update_runtime
      fi
    fi
    repair_update_login_agent
    printf 'No update recovery is pending.\n'
    return
  fi
  require_update_state_v2
  case "$UPDATE_PHASE" in runtime-pending|preparing) resume_update ;; esac
  . "$BIN_DIR/lib/update-startup.sh"
  RECOVERY_LOG=$(mktemp "$INSTALL_ROOT/.recovery-log.XXXXXXXX") || die "Could not create a recovery log."
  resume_update
}

case "${0##*/}" in update-recovery.sh) recover_main "$@" ;; esac
