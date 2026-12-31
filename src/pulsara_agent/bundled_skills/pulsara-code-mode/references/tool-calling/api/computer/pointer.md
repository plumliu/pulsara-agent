# Move, scroll, drag and paste

[Desktop topics](../index.md#desktop-applications) · [Types and result fields](types.md) · [Errors](../../results-and-errors.md)

Use a [confirmed window](start.md). These actions default to `route:"direct"`.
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

Prefer [typeText](start.md) for direct text entry. `paste` replaces the system
clipboard and requires nonempty text and a verified receiving focus.
`expectFocus` can require a specific control. The default `format:"text"` pastes plain
text. `"html"` supplies HTML and a text representation. `"md"` pastes Markdown source.

```js
const result = await computer.paste("<b>April</b>", {
  format:"html", expectFocus:{role:"textArea", name:"Notes"}
})
return {effect:result.meta.effect, content:(await computer.observe()).content}
```

macOS can attempt restoration while it owns the write. Windows may leave the new content in place.
Check `meta.effect.clipboard` and `consumed`. A failed paste can change the clipboard.
If consumption is unknown, inspect the target before deciding what to do. Never automatically
paste again. Avoid copy shortcuts or shell clipboard writes for verification, as they replace user data.
