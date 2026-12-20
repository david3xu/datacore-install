# Unreleased

## Worker model aliases

The installer CLI can list and enable aliases from the Local Edition bundle's worker model
settings. This requires `$ROOT/current/support/worker-models.js`. Use `datacore worker list` or
`datacore worker add` without a name to see configured aliases, then run
`datacore worker add <family>@<alias>`. The add command accepts one name per call, including a
CLI or family name. If the reader is missing or the settings are invalid, worker selection
falls back to built-in aliases. See the [CLI and models guide](../docs/CLI-AND-MODELS.md#enable-a-configured-model-alias).
