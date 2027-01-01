# Discover apps, windows and permissions

[Computer Use](../SKILL.md) · [Types and result fields](types.md)

Select a unique verified match. Never guess from foreground or list order.
Read the title and target from `part.value`. Independent popups can be absent
from the parent image. Check candidate windows in the observation or `windows()`
before repeating an action. Use `select(part.value.target, {screenshot:true})`
to inspect one. A closed popup never switches the selection back to its parent.

`select` accepts a returned target, an exact running app name for one window,
`{app:"Editor",window:{title:"Draft"}}`, `{windowId}`, or `{app:"Editor",scope:"app"}`
on supported hosts. To bind without reading, pass `{tree:false}` alone to `select`.
After a silent switch or compaction, select explicitly or return a fresh observation
for the next Cell. Reselect after reconnecting, unlocking or restoring OS permissions.

```js
const list = await computer.windows("Pulsara Fixture")
const drafts = list.content.flatMap(p =>
  p.type === "object" && p.value.title === "Draft" && p.value.modal === false ? [p.value] : [])
if (!list.meta.complete || drafts.length !== 1) return list
return (await computer.select(drafts[0].target)).content
```

```ts
declare namespace PulsaraComputer {
  interface API {
    status(options?: {keys?: boolean, features?: boolean}): Promise<Status>
    apps(options?: {query?: string, running?: boolean}): Promise<Listing<App>>
    windows(app?: AppSelector): Promise<Listing<WindowInfo>>
    launch(app: AppSelector): Promise<LaunchResult>
    show(): Promise<ShowResult>
    activate(): Promise<Action>
  }
}
```

### When two windows share a title

Inspect candidate IDs and identify the document by its contents. Ask the user
when the evidence is insufficient.

```js
const listing = await computer.windows("Editor")
if (!listing.meta.complete) return listing
const candidates = []
for (const part of listing.content) {
  if (part.type !== "object" || part.value.title !== "Draft") continue
  const view = await computer.select(part.value.target)
  candidates.push(view.content)
}
return candidates
```

Only the last selection is current. Select a different match by ID. Mixed
observations cannot supply bare row or pixel references in a later Cell.
If you selected B and `focusedWindowId` is A, `setValue` can target a control in B.
Window-scoped typing is refused while A has focus. Within B use `expectFocus` to
guard against typing into the wrong control. On a verified conflict, check
`err.result.content` for the receiving window. Your selection stays unchanged.

## Inspect without taking action

```js
return await computer.status({features:true, keys:true})
```

- `status()` works offline. It reports `meta.connected`, `platform`, `locked`, `control`,
  `grants`, `held` and `selectionConfirmed`. The reported target alone cannot confirm a
  selection. Both options default to false. `features:true` includes one object per
  known combination of method, branch, scope and route. Check `supported`, `available`,
  `grants` and `reason` together. Unknown support or availability is `null`.
  Omitted combinations provide no evidence of support. `keys:true` lists key names
  and modifiers.
- `meta.grants` covers only accessibility and capture. Folder access is separate.
  `meta.systemDialog:true` signals a possible system prompt. It cannot identify the
  requester or prove what blocked a command. If blocked, [hand off](handoff.md).
- `meta.control` defaults to `"agent"` on a connected, interactive desktop. With `"user"`
  only status and input cleanup remain available. [Control resumes automatically](handoff.md)
  on the next user turn. Select again. With `"unknown"`, check the desktop connection.
- `apps()` lists running apps. `query` is a case-insensitive literal substring of a
  name, platform ID or path. It includes installations and running apps by default,
  with `""` matching all. An explicit `running` filters to running or stopped apps.
  Pass an instance’s `target` directly to `windows` or `select` for app scope.
- `windows()` defaults to the selected instance. Pass an exact name, `{appId}`,
  `{instanceId}`, `{platformId}` or absolute host `{path}` to query explicitly.
  Use `select(part.value.target)` for a specific window. Each window object
  describes one window including modal and minimized state when known. Visible
  windows can be covered. Check `meta.complete` and read text for the actual
  search scope before inferring uniqueness or absence. Copy IDs intact.

## Launch, restore or bring forward

```js
const found = await computer.apps({query:"Pulsara Fixture"})
const apps = found.content.flatMap(p =>
  p.type === "object" && p.value.name === "Pulsara Fixture" ? [p.value] : [])
if (!found.meta.complete || apps.length !== 1 || apps[0].instances.length) return found
return await computer.launch({appId:apps[0].appId})
```

- `launch` requests one installation, including the installation of an explicit instance.
  Pass no commands, URLs or arguments. Check `meta.outcome` for `started`, `reused`,
  `pending` or `unknown`. A unique instance has `target`, multiple candidates appear
  in `content`. If uncertain, [wait for
  the window](search.md) before selecting it. Avoid launching twice.
- `show` asks to restore the selected window or reopen a window in the selected app.
  If `meta.restored` is null, check `windows()` before repeating. In app scope,
  explicitly select a returned window’s `target`.
- `activate` requests foreground placement of the current app or exact window.
  Check `meta.effect.foregroundChanged` and actual focus. A null change is unknown.
  All three actions can change focus.

Use the connected desktop's capabilities, including when the Kernel runs in WSL.
