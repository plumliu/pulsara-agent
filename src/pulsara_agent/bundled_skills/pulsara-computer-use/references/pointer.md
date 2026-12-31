# Move, scroll, drag and paste

[Computer Use](../SKILL.md) · [Types and result fields](types.md)

Use a [confirmed window](../SKILL.md). These actions default to `route:"direct"`.
An ordinary window can fully cover the direct target. User input does not pause background work.
Explicit `"system"` input uses the real pointer or keyboard and requires the target in front
with the pointer destination unobstructed. Check [available routes](windows.md) if delivery fails.

```js
await computer.scroll({role:"scrollArea", name:"Results"}, {y:3})
return (await computer.observe()).content
```

```ts
declare namespace PulsaraComputer {
  interface API {
    move(to: Hit | {by: Pair}, options?: Routing): Promise<Action>
    scroll(at: Hit, delta: Nonempty<{x?: number, y?: number}>, options?: Routing): Promise<Action>
    drag(from: Hit, to: Hit, options?: Gesture & {durationMs?: number}): Promise<Action>
    paste(text: string, options?: Keyboard & {format?: "text" | "html" | "md"}): Promise<Action>
  }
}
```

- `click` defaults to one left click. Only left accepts `count:2`. Right and middle
  click once. Optional `modifiers` and a nonnegative integer `holdMs` apply to the gesture.
- An absolute Hit is a control, an image pixel `[x,y]` or `{pixel:[x,y],observationId}`,
  or a whole-window `{normalized:[u,v]}` with optional `observationId`. Use integers
  within the delivered image or 0–999 per normalized axis. Right and down are positive.
  Reobserve after moving, resizing or changing windows. Select separate
  sheets and popup windows explicitly.
- `move` to a Hit requests a move or hover. `{by:[dx,dy]}` instead requests signed
  32-bit native motion. This requires a selected window and verified receiver,
  with no prerequisite tree, screenshot or cursor position. Check `meta.effect.path`,
  `systemMotionRequested` and `pointerMoved`. A captured pointer can stay still.
  Check the app for the actual effect.
- `scroll` uses signed integer lines. Positive `x` and `y` reveal content to the
  right and below. Omitted axes default to zero. At least one must be nonzero.
- `drag` uses two Hits in one window with the same geometry. The default is one
  continuous left-button gesture with no modifiers and platform timing.
  Optional `button` also accepts `middle` or `right`. Supply `modifiers` as a list
  and `durationMs` as a positive integer if needed. Inspect the drop before continuing.

For a board that supports drag and drop, use two uniquely named controls.

```js
await computer.drag({role:"listItem", name:"Draft"}, {role:"group", name:"Review"})
return (await computer.observe()).content
```

For relative motion without a first observation, bind the known unique window in this Cell.

```js
await computer.select({app:"Pulsara Fixture", window:{title:"Canvas"}}, {tree:false})
return await computer.move({by:[12,-6]})
```

## Clipboard

Prefer [typeText](../SKILL.md) for direct text entry. `paste` replaces the system
clipboard and requires nonempty text and a verified receiving focus.
`expectFocus` can require a specific control. The default `format:"text"` pastes plain
text. `"html"` supplies HTML and a text representation. `"md"` pastes Markdown source.

```js
return await computer.paste("<b>April</b>", {
  format:"html", expectFocus:{role:"textArea", name:"Notes"}
})
```

Restoration is best effort. `meta.effect.clipboard` describes the clipboard, even on error.
After dispatch, only `meta.effect.consumed === true` confirms target receipt. Otherwise inspect
the target with `computer.observe()` or a read-only check, even on `SUCCESS`. Never paste again
automatically or overwrite the clipboard to verify.
