#!/bin/sh
# Select the default Colima profile and check for a competing macOS stack.

select_colima_target() {
  # Darwin's id -P returns the invoking user's password database record.
  _colima_home=$(id -P 2>/dev/null | cut -d: -f9)
  case "$_colima_home" in /*) ;; *) colima_unavailable ;; esac
  _colima_socket="$_colima_home/.colima/default/docker.sock"
  _colima_host="unix://$_colima_socket"
  if [ "${DOCKER_HOST+x}" = x ] && [ "$DOCKER_HOST" != "$_colima_host" ]; then
    die '[docker_host_override] DOCKER_HOST conflicts with the default Colima Docker profile.' \
      'Unset DOCKER_HOST, then retry.'
  fi
  unset DOCKER_CONTEXT
  DOCKER_HOST=$_colima_host
  export DOCKER_HOST
}

read_colima_bundle_project() (
  [ -n "$1" ] || exit 0
  _env=$1/.env
  [ -e "$_env" ] || [ -L "$_env" ] || exit 0
  # Validate before a bundle or Compose can interpret the file. Only return
  # the project identity on success, and never include values in diagnostics.
  # BSD awk truncates records at NUL, so turn it into a detectable control byte.
  if [ ! -f "$_env" ] || ! _result=$(
    {
      { LC_ALL=C tr '\000' '\001' || printf '\001\n'; } | LC_ALL=C awk '
    # UTF-8 whitespace other than ASCII space, controls and line separators.
    BEGIN { unicode_space = "\302\240|\341\232\200|\342\200[\200-\212\257]|\342\201\237|\343\200\200|\357\273\277" }
    function invalid() { error = "line:" NR; exit }
    /[[:cntrl:]]|\302[\200-\237]|\342\200[\250\251]|\357\277\275/ { invalid() }
    /^$/ || /^ *#/ { next }
    {
      if (!match($0, /^(export )?[A-Z_][A-Z0-9_]*=/)) invalid()
      value = substr($0, RLENGTH + 1)
      key = substr($0, 1, RLENGTH - 1)
      sub(/^export /, "", key)
      if (value ~ ("^( |" unicode_space ")")) invalid()
      if (value ~ /^["\047]/) {
        if (!match(value, /^("([^"\\]|\\.)*"|\047[^\047]*\047)/) ||
            substr(value, RLENGTH + 1) !~ /^( +#.*| *)$/) invalid()
        value = substr(value, 2, RLENGTH - 2)
      } else {
        sub(/ +#.*/, "", value)
        if (value ~ unicode_space || value ~ / +[A-Za-z_][A-Za-z0-9_]* *=/) invalid()
        sub(/ *$/, "", value)
      }
      if (key == "HOME" || key ~ /^DOCKER_/ || (key ~ /^COMPOSE_/ && key != "COMPOSE_PROJECT_NAME")) {
        error = "key:" key
        exit
      }
      if (key == "COMPOSE_PROJECT_NAME" || key == "DATACORE_LOCAL_COMPOSE_PROJECT") project[key] = value
    }
    END {
      if (error != "") print error
      else if (project["COMPOSE_PROJECT_NAME"] != "") print "project:" project["COMPOSE_PROJECT_NAME"]
      else print "project:" project["DATACORE_LOCAL_COMPOSE_PROJECT"]
    }
      '
    } 2>/dev/null < "$_env"
  ); then
    die "[bundle_docker_target_override] Could not inspect $_env." \
      "Make the bundle's .env a readable file, then retry."
  fi
  case "$_result" in
    line:*) die "[bundle_env_unparseable] Bundle .env line ${_result#line:}." ;;
    key:*) _key=${_result#key:}
      die "[bundle_docker_target_override] $_key in $_env can override the Colima target." \
        "Remove the $_key assignment from that file, then retry." ;;
    project:*) printf '%s\n' "${_result#project:}" ;;
  esac
)

export_colima_project() {
  COMPOSE_PROJECT_NAME=$1
  DATACORE_LOCAL_COMPOSE_PROJECT=$1
  export COMPOSE_PROJECT_NAME DATACORE_LOCAL_COMPOSE_PROJECT
}

prepare_colima_bundle() {
  for _colima_bundle do
    read_colima_bundle_project "$_colima_bundle" >/dev/null || exit 1
  done
  select_colima_target
}

launcher_supports_colima() {
  grep -Fxq 'launcher-colima-pinned' "$1/bundle-capabilities.txt" 2>/dev/null
}

colima_login_off() {
  printf '%s\n' "Automatic login start is off until a Colima-pinned bundle is installed. Start manually with: datacore start"
}

colima_reachable() {
  env test -S "$_colima_socket" && docker info >/dev/null 2>&1
}

colima_unavailable() {
  die "[colima_unavailable] Datacore could not reach the default Colima Docker profile." \
    "Install Colima and the Docker CLI with 'brew install colima docker' if needed." \
    'Run: env -u COLIMA_HOME colima start --profile default --activate=false'
}

desktop_path_exists() { [ -e "$1" ] || [ -L "$1" ]; }

is_desktop_socket_path() {
  case "$1" in
    "$_desktop_socket"|"$_desktop_data/Data/docker.sock"|"$_desktop_data/Data/docker.raw.sock") return 0 ;;
    *) return 1 ;;
  esac
}

has_desktop_context_metadata() {
  for _name in desktop-linux desktop; do
    _hash=$(printf '%s' "$_name" | shasum -a 256 2>/dev/null) || return 1
    if desktop_path_exists "$HOME/.docker/contexts/meta/${_hash%% *}/meta.json"; then return 0; fi
  done
  return 1
}

docker_desktop_socket() (
  _system_app=$1
  _system_socket=$2
  _desktop_socket="$HOME/.docker/run/docker.sock"
  _desktop_data="$HOME/Library/Containers/com.docker.docker"
  if desktop_path_exists "$_desktop_socket"; then
    printf '%s\n' "$_desktop_socket"
    exit 0
  fi
  if _link=$(readlink "$_system_socket" 2>/dev/null); then
    case "$_link" in /*) ;; *) _link="${_system_socket%/*}/$_link" ;; esac
    if ! is_desktop_socket_path "$_link" && _parent=$(cd -P "${_link%/*}" 2>/dev/null && pwd -P); then
      _link="$_parent/${_link##*/}"
    fi
    if is_desktop_socket_path "$_link"; then
      printf '%s\n' "$_link"
      exit 0
    fi
  fi

  _named_context=0
  _contexts=$(docker context ls --format '{{.Name}}|{{.DockerEndpoint}}' 2>/dev/null) || _contexts=''
  while IFS='|' read -r _name _endpoint; do
    case "$_name" in desktop-linux|desktop) _named_context=1 ;; esac
    case "$_endpoint" in
      unix://*)
        _path=${_endpoint#unix://}
        if is_desktop_socket_path "$_path"; then
          printf '%s\n' "$_path"
          exit 0
        fi ;;
    esac
  done <<EOF
$_contexts
EOF
  # A Desktop context can be retargeted. Its name is evidence of installation,
  # but only a Desktop socket can provide clearance.
  if [ "$_named_context" = 1 ] || has_desktop_context_metadata ||
     desktop_path_exists "$_system_app" || desktop_path_exists "$HOME/Applications/Docker.app" ||
     desktop_path_exists "$_desktop_data"; then
    printf '%s\n' "$_desktop_socket"
  else
    exit 1
  fi
)

desktop_clearance_recorded() { [ ! -L "$1" ] && [ -f "$1" ]; }

record_desktop_clearance() (
  _marker=$1
  if desktop_clearance_recorded "$_marker"; then exit 0; fi
  if [ -L "$_marker" ] || [ ! -d "$_marker" ]; then
    if _temp=$(mktemp "$_marker.XXXXXXXX"); then
      trap 'rm -f "$_temp"' EXIT
      # Use the platform's no-follow rename so a symlink to a directory is replaced.
      if mv -fh "$_temp" "$_marker" 2>/dev/null || mv -fT "$_temp" "$_marker"; then exit 0; fi
    fi
  fi
  die "[docker_desktop_clearance_failed] Could not record Docker Desktop clearance at $_marker."
)

require_no_desktop_stack() (
  _project=$1
  _desktop_marker=${2:-${INSTALL_ROOT:-$DATACORE_INSTALL_ROOT}}/.docker-desktop-cleared
  select_colima_target
  HOME=$_colima_home
  DOCKER_CONFIG="$HOME/.docker"
  export HOME DOCKER_CONFIG
  _desktop_socket=$(docker_desktop_socket /Applications/Docker.app /var/run/docker.sock) || exit 0
  set -- --host "unix://$_desktop_socket"
  _move_guide="https://github.com/david3xu/datacore-install#move-an-existing-macos-install-from-docker-desktop-to-colima"
  if _desktop_containers=$(docker "$@" ps -a -q \
    --filter "label=com.docker.compose.project=$_project" 2>/dev/null); then
    [ -z "$_desktop_containers" ] ||
      die "[docker_desktop_stack_running] Docker Desktop has Datacore containers for Compose project '$_project'." \
        "Stop and remove that stack in Docker Desktop without deleting its data. Follow the README move guide: $_move_guide"
    record_desktop_clearance "$_desktop_marker"
  elif docker "$@" info >/dev/null 2>&1; then
    die "[docker_desktop_stack_check_failed] Could not list Datacore containers in Docker Desktop." \
      "Restore access to the container list and retry. Follow the README move guide: $_move_guide"
  elif desktop_clearance_recorded "$_desktop_marker"; then
    exit 0
  elif [ "${CONFIRM_NO_DOCKER_DESKTOP_STACK:-0}" = 1 ]; then
    record_desktop_clearance "$_desktop_marker"
  else
    die "[docker_desktop_unverified] Docker Desktop is installed or configured, but its daemon is unreachable." \
      "Open Docker Desktop once so Datacore can verify there are no Datacore containers. If present, remove them without deleting data. Follow the README move guide: $_move_guide" \
      "If you already removed the Datacore containers from Docker Desktop or uninstalled Docker Desktop, re-run with --confirm-no-docker-desktop-stack."
  fi
)

ensure_colima_runtime() {
  select_colima_target
  command -v docker >/dev/null 2>&1 || colima_unavailable
  if colima_reachable; then return 0; fi
  # The login agent and every other caller must start the same Colima profile.
  printf '%s\n' 'Starting Colima (this can take a minute).'
  HOME="$_colima_home" env -u COLIMA_HOME colima start --profile default --activate=false >/dev/null 2>&1 &&
    colima_reachable || colima_unavailable
}

require_colima_runtime() {
  select_colima_target
  colima_reachable || colima_unavailable
}
