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

docker_desktop_probe_targets() (
  _home=$(CDPATH= cd -P "$HOME" && pwd -P) || _home=$HOME
  _user_socket="$_home/.docker/run/docker.sock"
  _container_socket="$_home/Library/Containers/com.docker.docker/Data/docker.sock"
  bun -e '
    const fs = require("node:fs");
    const { createHash } = require("node:crypto");
    const { dirname, isAbsolute, join, resolve } = require("node:path");
    const [home, physicalHome, app, config, marker, userSocket, containerSocket, systemSocket] =
      process.argv.slice(-8);
    const container = join(physicalHome, "Library/Containers/com.docker.docker");
    const names = ["desktop-linux", "desktop"];
    const hashes = names.map((name) => createHash("sha256").update(name).digest("hex"));
    const absent = (error) => error.code === "ENOENT" || error.code === "ENOTDIR";
    const entryAt = (path) => fs.lstatSync(path, { throwIfNoEntry: false });
    if (entryAt(marker)?.isFile()) process.exit(0);
    const sockets = new Set();
    let trace = false;
    let unverified = false;

    function resolveSocket(path) {
      try {
        fs.lstatSync(path);
      } catch (error) {
        // Only the starting path can be absent. Broken chains are unverified.
        if (error.code === "ENOENT") return;
        throw error;
      }

      let hops = 0;
      const activeLinks = new Set();
      function walk(directory, pathname) {
        let physical = isAbsolute(pathname) ? "/" : directory;
        let entry;
        // Resolve each link before applying any following parent components.
        for (const segment of pathname.split("/")) {
          if (entry && !entry.isDirectory()) throw new Error("Socket path component is not a directory");
          if (segment === "" || segment === ".") continue;
          if (segment === "..") {
            physical = dirname(physical);
            entry = undefined;
            continue;
          }
          const candidate = join(physical, segment);
          entry = fs.lstatSync(candidate);
          if (!entry.isSymbolicLink()) {
            physical = candidate;
            continue;
          }
          if (activeLinks.has(candidate) || ++hops > 40) throw new Error("Socket symlink loop or hop limit exceeded");
          activeLinks.add(candidate);
          ({ physical, entry } = walk(physical, fs.readlinkSync(candidate)));
          activeLinks.delete(candidate);
        }
        return { physical, entry };
      }

      const { physical, entry } = walk("/", path);
      if (entry?.isSocket()) return physical;
    }

    function addSocket(path) {
      try {
        const target = resolveSocket(path);
        if (target && (target === userSocket || target.startsWith(container + "/"))) {
          if (target.includes("\n")) unverified = true;
          else sockets.add(target);
        }
      } catch {
        unverified = true;
      }
    }

    function scanContexts(config) {
      const directory = join(config, "contexts/meta");
      let entries;
      try {
        entries = fs.readdirSync(directory, { withFileTypes: true });
      } catch (error) {
        if (!absent(error)) unverified = true;
        return;
      }
      for (const entry of entries) {
        if (!entry.isDirectory()) continue;
        const path = join(directory, entry.name, "meta.json");
        try {
          if (!entryAt(path)) continue;
          if (hashes.includes(entry.name)) trace = true;
          const context = JSON.parse(fs.readFileSync(path, "utf8"));
          if (names.includes(context?.Name)) trace = true;
          const endpoint = context?.Endpoints?.docker?.Host;
          if (typeof endpoint !== "string" || !endpoint.startsWith("unix://")) continue;
          const socket = endpoint.slice(7).replace(/^~(?=\/)/, () => home);
          if (isAbsolute(socket)) addSocket(socket);
        } catch (error) {
          if (!(error instanceof SyntaxError || absent(error))) unverified = true;
        }
      }
    }

    [userSocket, containerSocket, systemSocket].forEach(addSocket);
    if (!sockets.size) {
      try {
        trace = [app, join(home, "Applications/Docker.app"), container].some(entryAt);
      } catch (error) {
        if (!absent(error)) unverified = true;
      }
    }
    const configs = new Set([join(home, ".docker")]);
    if (config) configs.add(resolve(config));
    for (const directory of configs) scanContexts(directory);
    for (const socket of sockets) console.log("socket:" + socket);
    if (unverified) console.log("unverified");
    if (!sockets.size && trace) console.log("trace");
  ' -- "$HOME" "$_home" "$1" "${DOCKER_CONFIG:-}" "$3" "$_user_socket" "$_container_socket" "$2"
) 2>/dev/null

# curl exit 7 means it could not connect to the socket. Timeouts can happen after connecting.
desktop_api_connect_failed() { [ "$1" = 7 ]; }

desktop_api_check() (
  _socket=$1
  _project=$2
  _bundle=$3
  _settings=$(read_colima_bundle_project "$_bundle" desktop) || exit 2
  _response=$(env -i HOME="$HOME" PATH="$PATH" /usr/bin/curl \
    -q --fail --silent --max-time 5 --noproxy '*' --write-out '\n%{http_code}' \
    --unix-socket "$_socket" 'http://localhost/containers/json?all=1') || {
    if desktop_api_connect_failed "$?"; then exit 11; fi
    exit 2
  }
  printf '%s' "$_response" | bun -e '
    const fs = require("node:fs");
    const { join, resolve } = require("node:path");
    const [project, bundle, settings] = process.argv.slice(-3);
    const [installed, legacy, dataHome] = settings.split("\n");
    function physicalPath(path) {
      try { return fs.realpathSync(path); } catch { return path; }
    }
    try {
      // Keep unreadable bundle settings from being mistaken for an absent env file.
      fs.statSync(join(bundle, ".env"), { throwIfNoEntry: false });
      const response = fs.readFileSync(0, "utf8");
      if (!response.endsWith("\n200")) process.exit(2);
      const containers = JSON.parse(response.slice(0, -4));
      if (!Array.isArray(containers)) process.exit(2);
      const activeProject = installed || project;
      if (!/^[A-Za-z0-9_-]+$/.test(activeProject)) process.exit(2);
      const projects = new Set([activeProject, "datacore-local"]);
      if (legacy) projects.add(legacy);
      const postgres = dataHome && physicalPath(resolve(bundle, dataHome, "postgres"));
      const conflict = containers.some((container) => {
        if (typeof container?.Id !== "string" || typeof container.Image !== "string") throw new Error();
        const mountMatches = postgres && container.Mounts?.some(({ Source }) =>
          typeof Source === "string" &&
          physicalPath(Source.replace(/^\/(?:host_mnt|run\/desktop\/mnt\/host)(?=\/)/, "")) === postgres);
        return projects.has(container.Labels?.["com.docker.compose.project"]) ||
          /(?:^|\/)datacore-local-(?:runtime|coordinator|gateway)(?=[:@]|$)/.test(container.Image) || mountMatches;
      });
      process.exit(conflict ? 10 : 0);
    } catch {
      process.exit(2);
    }
  ' -- "$_project" "$_bundle" "$_settings" 2>/dev/null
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
  if _targets=$(docker_desktop_probe_targets /Applications/Docker.app /var/run/docker.sock "$_desktop_marker"); then
    [ -n "$_targets" ] || exit 0
    while IFS= read -r _target; do
      case "$_target" in
        trace) _desktop_offline=1 ;;
        socket:*)
          if desktop_api_check "${_target#socket:}" "$_project" "$_bundle"; then continue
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
    if [ "$_desktop_stack" = 1 ]; then
      die "[docker_desktop_unverified] [docker_desktop_stack_running] Docker Desktop has Datacore containers." \
        "Stop and remove that stack in Docker Desktop without deleting its data. Follow the README move guide: $_move_guide"
    fi
    if [ "$_desktop_unverified" = 0 ] &&
       { [ "$_desktop_offline" = 0 ] || [ "${INSTALLER_CONFIRMED_NO_DESKTOP_STACK:-0}" = 1 ]; }; then
      record_desktop_clearance "$_desktop_marker"
      exit $?
    fi
  fi
  die "[docker_desktop_unverified] Could not verify that Docker Desktop has zero Datacore containers." \
    "Open Docker Desktop so Datacore can verify the container list, then retry. Follow the README move guide: $_move_guide"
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
