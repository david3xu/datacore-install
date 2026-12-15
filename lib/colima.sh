#!/bin/sh
# Select the default Colima profile and check for a competing macOS stack.

select_colima_context() {
  unset DOCKER_HOST
  DOCKER_CONTEXT=colima
  export DOCKER_CONTEXT
}

require_colima_bundle_env() (
  [ -n "$1" ] || exit 0
  _env=$1/.env
  [ -e "$_env" ] || [ -L "$_env" ] || exit 0
  # Stock bundles overlay dotenv assignments verbatim after removing paired quotes.
  # Inspect every assignment without sourcing the file or emitting any value.
  if [ ! -f "$_env" ] || ! _key=$(LC_ALL=C awk '
    # Stock dotenv accepts Unicode leading whitespace. Treat non-ASCII
    # leading bytes conservatively so they cannot hide a target assignment.
    { sub(/\r$/, ""); sub(/^[[:space:]\200-\377]+/, "") }
    match($0, /^(export[[:blank:]]+)?[A-Za-z_][A-Za-z0-9_]*[[:blank:]]*[:=]/) {
      key = substr($0, 1, RLENGTH - 1)
      sub(/^export[[:blank:]]+/, "", key)
      sub(/[[:blank:]]+$/, "", key)
      if (key == "DOCKER_CONTEXT") {
        value = substr($0, RLENGTH + 1)
        quote = sprintf("%c", 39)
        if (substr($0, RLENGTH, 1) == "=" &&
            (value == "colima" || value == "\"colima\"" || value == quote "colima" quote)) next
      } else if (key !~ /^(DOCKER_HOST|DOCKER_CONFIG|COMPOSE_(CONTEXT|DOCKER_CONTEXT|DOCKER_HOST|FILE|ENV_FILES|DISABLE_ENV_FILE|PATH_SEPARATOR))$/) {
        next
      }
      print key
      exit
    }
  ' "$_env" 2>/dev/null); then
    die "[bundle_docker_target_override] Could not inspect $_env." \
      "Make the bundle's .env a readable file, then retry."
  fi
  [ -z "$_key" ] || die "[bundle_docker_target_override] $_key in $_env can override the Colima target." \
    "Remove the $_key assignment from that file, then retry."
)

prepare_colima_bundle() {
  for _colima_bundle do
    require_colima_bundle_env "$_colima_bundle" || exit 1
  done
  select_colima_context
}

launcher_supports_colima() {
  grep -Fxq 'launcher-colima-pinned' "$1/bundle-capabilities.txt" 2>/dev/null
}

colima_login_off() {
  printf '%s\n' "Automatic login start is off until a Colima-pinned bundle is installed. Start manually with: datacore start"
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
  _project=$1
  _desktop_socket="$HOME/.docker/run/docker.sock"
  unset DOCKER_HOST DOCKER_CONTEXT
  # When the app or its socket is present, probe Desktop's own socket even
  # if the user has retargeted the desktop-linux context.
  if [ -e "$_desktop_socket" ] || [ -L "$_desktop_socket" ] ||
     [ -d /Applications/Docker.app ] || [ -d "$HOME/Applications/Docker.app" ]; then
    set -- --host "unix://$_desktop_socket"
  elif docker context inspect desktop-linux >/dev/null 2>&1; then
    set -- --context desktop-linux
  else
    exit 0
  fi
  _move_guide="https://github.com/david3xu/datacore-install#move-an-existing-macos-install-from-docker-desktop-to-colima"
  if _desktop_containers=$(docker "$@" ps -a -q \
    --filter "label=com.docker.compose.project=$_project" 2>/dev/null); then
    [ -z "$_desktop_containers" ] ||
      die "[docker_desktop_stack_running] Docker Desktop has Datacore containers for Compose project '$_project'." \
        "Stop and remove that stack in Docker Desktop without deleting its data. Follow the README move guide: $_move_guide"
  elif docker "$@" info >/dev/null 2>&1; then
    die "[docker_desktop_stack_check_failed] Could not list Datacore containers in Docker Desktop." \
      "Restore access to the container list and retry. Follow the README move guide: $_move_guide"
  elif [ "${CONFIRM_NO_DOCKER_DESKTOP_STACK:-0}" != 1 ]; then
    die "[docker_desktop_unverified] Docker Desktop is installed or configured, but its daemon is unreachable." \
      "Open Docker Desktop once so Datacore can verify there are no Datacore containers. If present, remove them without deleting data. Follow the README move guide: $_move_guide" \
      "If you already removed the Datacore containers from Docker Desktop or uninstalled Docker Desktop, re-run with --confirm-no-docker-desktop-stack."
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
  require_no_desktop_stack "$1" || exit 1
  colima_reachable || colima_unavailable
}
