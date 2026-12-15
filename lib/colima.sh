#!/bin/sh
# Select the default Colima profile and check for a competing macOS stack.

select_colima_context() {
  unset DOCKER_HOST
  DOCKER_CONTEXT=colima
  export DOCKER_CONTEXT
}

colima_context_matches() {
  _colima_endpoint=$(docker context inspect colima --format '{{.Endpoints.docker.Host}}' 2>/dev/null) &&
    [ "$_colima_endpoint" = "unix://$HOME/.colima/default/docker.sock" ]
}

colima_reachable() {
  colima_context_matches && docker info >/dev/null 2>&1
}

colima_unavailable() {
  die "[colima_unavailable] Datacore could not reach the default Colima Docker profile." \
    "Install Colima and the Docker CLI with 'brew install colima docker' if needed." \
    'Run: env -u COLIMA_HOME colima start --profile default --activate=false'
}

require_no_desktop_stack() (
  # Docker Desktop for Mac exposes this per-user socket independently of the
  # active context. Skip Docker entirely when there is no Desktop socket.
  _desktop_socket="$HOME/.docker/run/docker.sock"
  [ -e "$_desktop_socket" ] || exit 0
  unset DOCKER_HOST DOCKER_CONTEXT
  if _desktop_running=$(docker --host "unix://$_desktop_socket" ps -q \
    --filter "label=com.docker.compose.project=$1" 2>/dev/null); then
    [ -z "$_desktop_running" ] ||
      die "[docker_desktop_stack_running] Docker Desktop is running Datacore Compose project '$1'." \
        "Stop and remove that stack in Docker Desktop without deleting its data. Disable any startup job that can recreate it." \
        "Keep the existing install and data directories, run 'env -u COLIMA_HOME colima start --profile default --activate=false', then retry."
  elif docker --host "unix://$_desktop_socket" info >/dev/null 2>&1; then
    die "[docker_desktop_stack_check_failed] Could not list Datacore containers in Docker Desktop." \
      "Stop and remove the Datacore stack without deleting its data, then quit Docker Desktop and retry."
  fi
)

ensure_colima_runtime() {
  select_colima_context
  command -v docker >/dev/null 2>&1 || colima_unavailable
  require_no_desktop_stack "$1" || exit 1
  if colima_reachable; then return 0; fi
  # The login agent and every other caller must start the same Colima profile.
  printf '%s\n' 'Starting Colima (this can take a minute).'
  env -u COLIMA_HOME colima start --profile default --activate=false >/dev/null 2>&1 &&
    colima_reachable || colima_unavailable
  require_no_desktop_stack "$1" || exit 1
}

require_colima_runtime() {
  select_colima_context
  colima_reachable || colima_unavailable
  require_no_desktop_stack "$1" || exit 1
}
