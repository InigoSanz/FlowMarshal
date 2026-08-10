# Agent output fixtures

What the suite uses instead of a real agent. **No test in this repository ever
launches `claude`, `codex`, `agent`, `cursor-agent` or `agy`.**

| File | What it is |
| --- | --- |
| `claude-help.txt` | Trimmed `claude --help`: only the flags FlowMarshal detects |
| `codex-exec-help.txt` | Trimmed `codex exec --help`, same idea |
| `claude-stream.jsonl` | **Synthetic** `--output-format stream-json` output |
| `codex-events.jsonl` | **Synthetic** `codex exec --json` output, `msg`-wrapped shape |
| `codex-events-flat.jsonl` | **Synthetic** output in the flatter shape some builds emit |

The two help files are trimmed copies of what the installed CLIs print. They
contain no paths, no account details and no session identifiers - just flag
documentation, which is the same on every machine.

The three `.jsonl` files are **written by hand** to match the documented event
shapes. They are not transcripts of a real session: session ids are obvious
placeholders (`11111111-…`), the file paths are invented, and nothing in them
came from anyone's repository.

They deliberately include the awkward cases: unknown fields (`unknown_future_field`,
`future_field`), a tool call that fails and is recovered from, an `error` event
that is *not* fatal, and two different envelope shapes for the same provider.
