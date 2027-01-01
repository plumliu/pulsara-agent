---
name: pulsara-code-mode
description: Compose tool calls in JavaScript Cells. Available to ROOT in bypass-permissions mode.
---

# Pulsara Code Mode

Read the relevant [tools.* API](references/tool-calling/api/index.md) or [Computer Use](../pulsara-computer-use/SKILL.md) for desktop tasks.

Start with native `exec_cell({code})` or `exec_cell({target:{kind:"PATH",path}})`.
Each Cell has fresh JS variables and top-level `await`. No imports, Node modules, fetch or timers.

**Default to one return.** Use `console.log` for intermediate updates only. Each output
is delivered once. Keep original `{type,value}` content parts intact, including images.

`exec_cell` waits up to `yield_time_ms` (0–30000, default 2000). Read ready output in
`content` (native `NEXT` for more). Later output arrives separately.

- **CELL** — If queued or running, wait as needed with native `manage_cell({target,action:"wait"})`.
  Waiting never replays output. Use `action:"stop"` to stop or `query_cells` for status and source.
- **PROCESS** — A process can outlive its Cell. Return the whole result to keep its target and status.

```js
return await tools.exec_process({command:"git status --short"})
```

While `meta.process_status` is `"RUNNING"`, use the PROCESS target in
`return await tools.manage_process({target,action:"wait"})`. Recover targets via
`tools.query_processes({})`. Check `meta.exit_code` on exit. If stalled, check stdin
and, for desktop tasks, `computer.status()` before stopping or retrying.

[Results and errors](references/tool-calling/results-and-errors.md) · [MCP discovery](references/tool-calling/patterns.md) · [Agent coordination](references/agent-orchestration/coordination.md)
