# Langfuse Observability Plugin for Claude Code

Claude Code plugin that sends [Claude Code](https://claude.com/claude-code)
session telemetry to [Langfuse](https://langfuse.com). It traces user prompts,
agent turns, model generations with their token usage and cost, thinking blocks,
tool calls, skills, subagents, and pasted or returned images.

Langfuse also documents this integration on the
[Claude Code integration page](https://langfuse.com/integrations/developer-tools/claude-code).

## Quick Start

Add the marketplace and install the plugin:

```bash
claude plugin marketplace add langfuse/Claude-Observability-Plugin
claude plugin install langfuse-observability@langfuse-observability
```

Restart Claude Code after installing, so that it loads the hook.

Tracing covers the `claude` CLI and the desktop app in **Code** mode. Claude
Desktop **Chat** mode runs no Claude Code hooks and is not traced.

## Prerequisites

The plugin needs [uv](https://docs.astral.sh/uv/) on `PATH`. The hook runs as a
uv script and installs the Langfuse SDK from its own inline script metadata.
Machines without uv fall back to Python 3.10+ as `python3` with
`langfuse>=4.7,<5` installed.

Without a usable runtime the hook writes the reason to its log and exits. It
never blocks or slows Claude Code.

## Langfuse Credentials

Configure the plugin from inside a Claude Code session. This is a Claude Code
slash command, not a shell command:

```text
/plugin configure langfuse-observability@langfuse-observability
```

You can also pass the values during install:

```bash
claude plugin install langfuse-observability@langfuse-observability \
  --config LANGFUSE_PUBLIC_KEY=pk-lf-... \
  --config LANGFUSE_SECRET_KEY=sk-lf-... \
  --config LANGFUSE_BASE_URL=https://cloud.langfuse.com
```

Only `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are required. Without
`LANGFUSE_BASE_URL` the plugin uses `https://cloud.langfuse.com` (EU region).
Get the keys from the API Keys page in your Langfuse project settings. The
secret key is held in your OS keychain, not in a file.

`/plugin configure` also lists the optional settings, such as the user ID,
debug logging, and image capture, with their defaults.

## Updating

Automatic updates are off for marketplaces outside Anthropic's, so you run the
update yourself.

```bash
claude plugin marketplace update langfuse-observability
claude plugin update langfuse-observability@langfuse-observability
```

Restart Claude Code afterwards. `claude plugin list` shows the installed
version.

## Troubleshooting

The hook explains nearly every failure in
`~/.claude/state/langfuse_hook.log`. Send one message, then read the newest
lines. Turn on `CC_LANGFUSE_DEBUG` for verbose logging.

A log with no new lines means that the hook never started. Either the plugin is
disabled, or no usable runtime was found. Run `claude plugin list` from the
directory you work in, and put uv on the `PATH` of the app that starts Claude
Code.

## State and memory (GCH fork)

Each session keeps its own small state file in `~/.claude/state/sessions/`.
An old `langfuse_state.json` stays in place while sessions started on an older
hook still write it: a session with no file of its own takes its entry from it
once. After 24 hours with no writes it is split into per-session files and
cut down to each session's position (offset, counters), so an old hook that
wakes later carries on instead of resending its transcript. Settings:

- `CC_LANGFUSE_STALE_HOURS` (default 6): a session that has not saved for this
  long loses its held rows (the turn it was still waiting on). Its offset stays.
- `CC_LANGFUSE_MAX_READ_BYTES` (default 64 MB): the most transcript bytes one
  read takes; a bigger backlog is processed in rounds.
- `CC_LANGFUSE_RUN_BUDGET_S` (default 60): a Stop run's catch-up stops
  between rounds after this long; the next run continues. SessionEnd reads on
  to the end, since no run follows it. The hooks' `timeout` in
  `hooks/hooks.json` is 120 s, so Claude Code never cuts a round in half.
  SessionEnd hooks share a 1.5 s budget that plugin timeouts cannot raise; set
  `CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS` to give them more.
- `CC_LANGFUSE_HISTORY_BYTES` (default 32 MB): generation history is rebuilt
  from this much of the transcript's end. Older turns drop out of the history.

Held rows keep text only up to `CC_LANGFUSE_MAX_CHARS`, since emission cuts
text there anyway.

## Contributing

See the [contributing guide](./CONTRIBUTING.md).

## License

[MIT](./LICENSE)
