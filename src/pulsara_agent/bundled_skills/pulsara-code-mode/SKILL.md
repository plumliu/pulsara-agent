---
name: pulsara-code-mode
description: Compose tool calls in JavaScript Cells. Available to ROOT in bypass-permissions mode.
---

# Pulsara Code Mode

For `tools.*`, read the relevant [JS API](references/tool-calling/api/index.md).
For desktop apps, use [Computer Use](../pulsara-computer-use/SKILL.md) in the same Cell environment.

`exec_cell`, `manage_cell` and `query_cells` are native calls outside the script.
Start with `exec_cell({code})` or `exec_cell({target:{kind:"PATH",path}})`.
Each Cell has fresh variables and top-level `await`. No imports, Node modules, fetch or timers.

**Default to one return.** Use `console.log` only for useful intermediate updates.
Logging and returning the same value delivers it twice. JS `content` parts are
`{type,value}`. Keep image parts intact.

`exec_cell` waits up to `yield_time_ms` (0–30000, default 2000). Read ready output
in `content` (native `NEXT` for more). Later output arrives separately.
If `meta.cell_status` is `queued` or `running` and you need completion,
use `manage_cell({target,action:"wait"})` with the CELL target. Waiting never replays output.
Use `query_cells` for source and status or `manage_cell` with `action:"stop"` to stop a Cell.

**A process can outlive its Cell.** Return the full result to keep its PROCESS target.

```js
return await tools.exec_process({command:"git status --short"})
```

For `meta.process_status === "RUNNING"`, reuse that target in
`tools.manage_process({target,action:"wait"})`. Recover lost targets via `tools.query_processes({})`.
Check `meta.exit_code` on exit. If progress stalls, check for input or a system dialog before retrying.

[Results and errors](references/tool-calling/results-and-errors.md) · [MCP discovery](references/tool-calling/patterns.md) · [Agent coordination](references/agent-orchestration/coordination.md)
