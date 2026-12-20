# Unreleased

## Worker model aliases

The installer CLI can list and enable aliases from the Local Edition bundle's worker model
settings. This requires `$ROOT/current/support/worker-models.js`. Use `datacore worker list` or
`datacore worker add` without a name to see configured aliases, then run
`datacore worker add <family>@<alias>`. The add command accepts one name per call, including a
CLI or family name. If the reader is missing or the settings are invalid, worker selection
falls back to built-in aliases. See the [CLI and models guide](../docs/CLI-AND-MODELS.md#enable-a-configured-model-alias).

## Worker prune keeps the openai-api lane

`datacore install` and `datacore update` no longer drop `openai-api-worker` when it is enabled in the
bundle `.env` (`DATACORE_OPENAI_API_WORKER_ENABLED=1` plus a valid `DATACORE_OPENAI_API_KEY`). The
`.env` is parsed like the bundle parses it and the key value is never read out; with the opt-in unset
the lane is still pruned. When that opt-in is later removed, the update summary says the lane's bundle
`.env` opt-in is missing instead of "the CLI is not on PATH", and no longer suggests
`datacore worker add` for it. That wording is used only when the opt-in is actually missing: if the
opt-in is still set and an update just changes the lane's model alias, the summary reports the
replacement like any other family.
