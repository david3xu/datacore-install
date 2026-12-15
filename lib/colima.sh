#!/bin/sh
# Select the default Colima profile and check for a competing macOS stack.

select_colima_target() {
  # Darwin's id -P returns the invoking user's password database record.
  _colima_account=$(id -P 2>/dev/null) || _colima_account=''
  _colima_home=$(printf '%s\n' "$_colima_account" | cut -s -d: -f9)
  case "$_colima_home" in
    /*) ;;
    *) die "[colima_unavailable] Could not determine the current account's home directory for the default Colima profile." \
        "Retry from the macOS account that runs Colima." ;;
  esac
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

# Keep in sync with install.sh, which runs this check before staging helpers.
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

read_colima_bundle_project() (
  [ -n "$1" ] || exit 0
  _env=$1/.env
  [ -e "$_env" ] || [ -L "$_env" ] || exit 0
  require_consistent_bundle_env "$_env" || exit 1
  # Validate before a bundle or Compose can interpret the file. Only return
  # the requested settings on success, and never include values in diagnostics.
  # BSD awk truncates records at NUL, so turn it into a detectable control byte.
  if [ ! -f "$_env" ] || ! _result=$(
    {
      { LC_ALL=C tr '\000' '\001' || printf '\001\n'; } | LC_ALL=C awk -v mode="${2:-}" '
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
      if (override == "" &&
          (key == "HOME" || key ~ /^DOCKER_/ || (key ~ /^COMPOSE_/ && key != "COMPOSE_PROJECT_NAME"))) override = key
      if (key == "COMPOSE_PROJECT_NAME" || key == "DATACORE_LOCAL_COMPOSE_PROJECT" ||
          key == "DATACORE_COMPOSE_PROJECT" || key == "DATACORE_HOME") settings[key] = value
    }
    END {
      if (error != "") print error
      else if (override != "") print "key:" override
      else {
        project = settings["COMPOSE_PROJECT_NAME"]
        if (project == "") project = settings["DATACORE_LOCAL_COMPOSE_PROJECT"]
        if (mode == "desktop")
          print "settings:" project "\n" settings["DATACORE_COMPOSE_PROJECT"] "\n" settings["DATACORE_HOME"]
        else print "settings:" project
      }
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
    settings:*) printf '%s\n' "${_result#settings:}" ;;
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

desktop_stat_format() (
  # GNU stat treats -f as a filesystem query. Require a device:inode result
  # before using a format, regardless of the platform running the guard.
  for _format in -f -c; do
    _sample=$(LC_ALL=C stat -L "$_format" '%d:%i' / 2>/dev/null) || continue
    if printf '%s\n' "$_sample" | LC_ALL=C grep -qx '[0-9][0-9]*:[0-9][0-9]*'; then
      printf '%s\n' "$_format"
      exit 0
    fi
  done
  exit 2
)

desktop_socket_identity() (
  if _identity=$(LC_ALL=C stat -L "$1" '%d:%i' "$2" 2>&1); then
    # BSD stat can report the link itself when its target is missing.
    env test -S "$2" || exit 1
    printf '%s\n' "$_identity"
  else
    case "$_identity" in
      *': No such file or directory'|*': Not a directory') exit 1 ;;
      *) exit 2 ;;
    esac
  fi
)

docker_desktop_probe_targets() (
  bun -e '
    const fs = require("node:fs");
    const [home, app, systemSocket, config] = process.argv.slice(-4);
    const container = home + "/Library/Containers/com.docker.docker";
    const absent = (error) => error.code === "ENOENT" || error.code === "ENOTDIR";
    const sockets = new Set([
      systemSocket,
      home + "/.docker/run/docker.sock",
      home + "/.docker/desktop/docker.sock",
      container + "/Data/docker.sock",
      container + "/Data/docker.raw.sock",
      container + "/Data/docker-cli.sock",
    ]);
    let unverified = false;
    let trace;

    function scanContexts(config) {
      const directory = config + "/contexts/meta";
      let entries;
      try {
        entries = fs.readdirSync(directory);
      } catch (error) {
        if (!absent(error)) unverified = true;
        return;
      }
      for (const entry of entries) {
        try {
          const context = JSON.parse(fs.readFileSync(directory + "/" + entry + "/meta.json", "utf8"));
          const endpoint = context?.Endpoints?.docker?.Host;
          if (typeof endpoint !== "string" || !endpoint.startsWith("unix://")) continue;
          const socket = endpoint.slice(7).replace(/^~(?=\/)/, () => home);
          if (socket.startsWith("/")) sockets.add(socket);
        } catch (error) {
          if (!(error instanceof SyntaxError || absent(error))) unverified = true;
        }
      }
    }

    const configs = new Set([home + "/.docker"]);
    if (config) configs.add(config);
    for (const directory of configs) scanContexts(directory);
    for (const path of [app, home + "/Applications/Docker.app", container]) {
      try {
        fs.lstatSync(path);
        trace = "trace";
        break;
      } catch (error) {
        if (absent(error)) continue;
        trace = "trace-unverified";
        break;
      }
    }
    for (const socket of sockets) {
      if (socket.includes("\0")) unverified = true;
      else if (/[\r\n]/.test(socket)) console.log("encoded:" + JSON.stringify(socket));
      else console.log("socket:" + socket);
    }
    if (unverified) console.log("unverified");
    if (trace) console.log(trace);
  ' -- "$HOME" "$1" "$2" "${DOCKER_CONFIG:-}"
) 2>/dev/null

# Curl exit 7 also covers errors such as a socket disappearing or access being denied.
desktop_api_connect_failed() {
  [ "$1" = 7 ] &&
    LC_ALL=C grep -Eq '^\* (Immediate connect fail for .*|connect to .* failed): Connection refused$' "$2"
}

desktop_api_check() (
  _socket=$1
  _probe=$(mktemp -d "${TMPDIR:-/tmp}/datacore-desktop-api.XXXXXXXX") || exit 2
  trap 'rm -f "$_probe/response" "$_probe/error"; rmdir "$_probe"' EXIT
  env -i HOME="$HOME" PATH="$PATH" LC_ALL=C /usr/bin/curl \
    -q --fail --silent --verbose --max-time 5 --noproxy '*' --write-out '\n%{http_code}' \
    --unix-socket "$_socket" 'http://localhost/containers/json?all=1' >"$_probe/response" 2>"$_probe/error" || {
    if desktop_api_connect_failed "$?" "$_probe/error" && [ "$2" = socket ]; then exit 11; fi
    exit 2
  }
  bun -e '
    const { readFileSync, realpathSync } = require("node:fs");
    const { dirname, isAbsolute } = require("node:path");
    const [project, bundle, settings, fallbackDataHome] = process.argv.slice(-4);
    const [installed, legacy, savedDataHome] = settings.split("\n");
    const active = installed || project;
    if (!/^[A-Za-z0-9_-]+$/.test(active)) process.exit(2);
    const projects = new Set(["datacore-local", active, legacy].filter(Boolean));
    const dataHome = savedDataHome || fallbackDataHome;

    function physicalPath(path) {
      try {
        // Bun normalizes parent components before following links in the input path.
        const [first, ...parents] = path.split(/\/\.\.(?=\/|$)/);
        let physical = first || "/";
        for (const suffix of parents) physical = dirname(realpathSync(physical)) + suffix;
        return realpathSync(physical);
      } catch {
        return path;
      }
    }

    function mountOverlapsPostgres(source, postgres, platform) {
      if (!isAbsolute(source)) return false;
      const mount = physicalPath(source.replace(/^\/(?:host_mnt|run\/desktop\/mnt\/host)(?=\/)/, ""));
      const prefix = (path) => (platform === "darwin" ? path.toLowerCase() : path).replace(/\/+$/, "") + "/";
      const mountPrefix = prefix(mount);
      const postgresPrefix = prefix(postgres);
      return mountPrefix.startsWith(postgresPrefix) || postgresPrefix.startsWith(mountPrefix);
    }

    try {
      const response = readFileSync(0, "utf8");
      if (!response.endsWith("\n200")) process.exit(2);
      const containers = JSON.parse(response.slice(0, -4));
      if (!Array.isArray(containers) ||
          containers.some((container) => typeof container?.Id !== "string" || typeof container.Image !== "string")) {
        process.exit(2);
      }
      const postgres = dataHome && physicalPath((isAbsolute(dataHome) ? dataHome : bundle + "/" + dataHome) + "/postgres");
      const conflict = containers.some((container) =>
        projects.has(container.Labels?.["com.docker.compose.project"]) ||
        /(?:^|\/)datacore-local-(?:runtime|coordinator|gateway)(?=[:@]|$)/.test(container.Image) ||
        (postgres && container.Mounts?.some(({ Source }) =>
          typeof Source === "string" && mountOverlapsPostgres(Source, postgres, process.platform))));
      process.exit(conflict ? 10 : 0);
    } catch {
      process.exit(2);
    }
  ' -- "$3" "$4" "$5" "$6" <"$_probe/response" 2>/dev/null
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
  _root=${2:-${INSTALL_ROOT:-$DATACORE_INSTALL_ROOT}}
  _bundle=${3:-$_root/current}
  _desktop_marker=$_root/.docker-desktop-cleared
  select_colima_target
  HOME=$_colima_home
  export HOME
  _move_guide="https://github.com/david3xu/datacore-install#move-an-existing-macos-install-from-docker-desktop-to-colima"
  _desktop_offline=0
  _desktop_unverified=0
  _desktop_stack=0
  _desktop_trace=0
  _desktop_reachable=0
  _settings=$(read_colima_bundle_project "$_bundle" desktop) || exit 1

  _stat_format=$(desktop_stat_format) || _desktop_unverified=1
  if [ "$_desktop_unverified" = 0 ]; then
    _colima_identity=$(desktop_socket_identity "$_stat_format" "$_colima_socket") || colima_unavailable
  fi

  if [ "$_desktop_unverified" = 0 ] &&
     _targets=$(docker_desktop_probe_targets /Applications/Docker.app /var/run/docker.sock); then
    while IFS= read -r _target; do
      case "$_target" in
        trace) _desktop_trace=1 ;;
        trace-unverified) _desktop_trace=2 ;;
        socket:*|encoded:*)
          _socket=${_target#*:}
          _path_format=${_target%%:*}
          if [ "$_path_format" = encoded ]; then
            # Keep a suffix through command substitution so trailing newlines survive.
            _socket=$(bun -e 'process.stdout.write(JSON.parse(process.argv.at(-1)) + ".")' -- "$_socket" 2>/dev/null) || {
              _desktop_unverified=1
              continue
            }
            _socket=${_socket%.}
          fi
          _identity=$(desktop_socket_identity "$_stat_format" "$_socket") || {
            if [ "$?" != 1 ]; then _desktop_unverified=1; fi
            continue
          }
          [ "$_identity" != "$_colima_identity" ] || continue
          if desktop_api_check "$_socket" "$_path_format" "$_project" "$_bundle" "$_settings" \
            "${DATA_HOME:-${DATACORE_HOME:-}}"; then
            _desktop_reachable=1
          else
            case "$?" in
              10) _desktop_stack=1 ;;
              11) _desktop_offline=1 ;;
              *) _desktop_unverified=1 ;;
            esac
          fi ;;
        *) _desktop_unverified=1 ;;
      esac
    done <<EOF
$_targets
EOF
  else
    _desktop_unverified=1
  fi

  if [ "$_desktop_stack" = 1 ]; then
    die "[docker_desktop_stack_present] Another Docker daemon has Datacore containers." \
      "Stop and remove that stack on the other daemon without deleting its data. Follow the README move guide: $_move_guide"
  fi
  if [ "$_desktop_unverified" = 1 ] ||
     { [ "$_desktop_trace" = 2 ] && [ "$_desktop_reachable" = 0 ] && [ "$_desktop_offline" = 0 ]; }; then
    die "[docker_desktop_unverified] Could not verify another Docker daemon or socket." \
      "Check that the socket is accessible and the daemon responds, then retry. Follow the README move guide: $_move_guide"
  fi
  if [ "$_desktop_offline" = 1 ] || { [ "$_desktop_trace" = 1 ] && [ "$_desktop_reachable" = 0 ]; }; then
    if desktop_clearance_recorded "$_desktop_marker"; then exit 0; fi
    if [ "${INSTALLER_CONFIRMED_NO_DESKTOP_STACK:-0}" != 1 ]; then
      die "[docker_desktop_unverified] Another Docker daemon is stopped or Docker Desktop traces remain." \
        "Open Docker Desktop or start the other daemon so Datacore can check its containers, then retry." \
        "If you already verified that it has no Datacore containers, retry the installer with --confirm-no-docker-desktop-stack." \
        "Follow the README move guide: $_move_guide"
    fi
    record_desktop_clearance "$_desktop_marker"
  elif [ "$_desktop_reachable" = 1 ]; then
    record_desktop_clearance "$_desktop_marker"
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
