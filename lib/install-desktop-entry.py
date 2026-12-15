#!/usr/bin/env python3
"""Merge this install's Claude Desktop MCP entry into the user's config.

The bundle's write-claude-desktop-config.sh exits 0 having written only a snippet inside the
bundle; nothing ever merged it, so a Mac user who ran the installer never got Claude Desktop
connected and the installer could only report that it had failed. This does the merge.

The file belongs to the user: it holds every other MCP server they have. So the only key touched
is the one the snippet names, the rewrite is atomic -- a sibling temp file renamed over the
original, never a truncate-then-write -- and an existing entry is replaced rather than merged
field-by-field, because a stale entry from an older install must not keep half its old wiring.

Exit codes form a contract with install.sh, which supplies the operator messages.
"""
from contextlib import suppress
import json
import os
import sys
import tempfile

# Leave 1 and 2 for Python's own failures, such as a traceback or a missing script.
# Keep these codes in sync with register_clients and claude_desktop_merge_diagnostic in install.sh.
MERGED = 0
NOTHING = 10
USAGE = 11
SNIPPET_READ_FAILED = 12
CONFIG_READ_FAILED = 13
CONFIG_NOT_OBJECT = 14
SERVERS_NOT_OBJECT = 15
CONFIG_WRITE_FAILED = 16
CONFIG_READBACK_FAILED = 17
SAVED_SERVERS_NOT_OBJECT = 18
SAVED_ENTRY_MISMATCH = 19
SAVED_SERVER_MISSING = 20


def main(config_path: str, snippet_path: str) -> int:
    try:
        with open(snippet_path) as handle:
            snippet = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return SNIPPET_READ_FAILED

    incoming = snippet.get("mcpServers") if isinstance(snippet, dict) else None
    if not isinstance(incoming, dict) or not incoming:
        return NOTHING

    # A config that does not exist yet is not an error: a fresh Claude Desktop install has the
    # directory and no file. Start from an empty object rather than refusing.
    config: dict = {}
    if os.path.exists(config_path):
        try:
            with open(config_path) as handle:
                config = json.load(handle)
        except (OSError, ValueError, RecursionError):
            return CONFIG_READ_FAILED
        if not isinstance(config, dict):
            return CONFIG_NOT_OBJECT

    servers = config.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        return SERVERS_NOT_OBJECT

    before = set(servers)
    for name, entry in incoming.items():
        servers[name] = entry

    directory = os.path.dirname(os.path.abspath(config_path)) or "."
    tmp_path = None
    try:
        mode = os.stat(config_path).st_mode & 0o777 if os.path.exists(config_path) else 0o600
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".datacore-mcp-")
        with os.fdopen(fd, "w") as handle:
            json.dump(config, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, config_path)
    except (OSError, ValueError, RecursionError):
        if tmp_path:
            with suppress(OSError):
                os.unlink(tmp_path)
        return CONFIG_WRITE_FAILED

    # Read it back. Reporting a merge that is not in the file is the failure this whole change
    # exists to stop.
    try:
        with open(config_path) as handle:
            written = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return CONFIG_READBACK_FAILED
    final = written.get("mcpServers") if isinstance(written, dict) else None
    if not isinstance(final, dict):
        return SAVED_SERVERS_NOT_OBJECT
    for name, entry in incoming.items():
        if final.get(name) != entry:
            return SAVED_ENTRY_MISMATCH
    if before - final.keys():
        return SAVED_SERVER_MISSING
    return MERGED


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(USAGE)
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
