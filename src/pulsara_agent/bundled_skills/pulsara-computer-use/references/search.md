# Find, wait, inspect pixels and export

[Computer Use](../SKILL.md) · [Types and result fields](types.md)

Use a unique locator directly in an action. Query when you need a list, a verified
reference or an explanation. Start with a [confirmed target](../SKILL.md).

```js
const result = await computer.find({role:"button", state:{enabled:true}})
if (!result.meta.complete) return result
return result.content[0].value.matches.map(node => node.name)
```

```ts
declare namespace PulsaraComputer {
  interface API {
    find(locator: Locator, options?: FindOptions): Promise<Search>
    elementAt(point: Point): Promise<HitResult>
    waitFor(condition: Condition, options: {timeoutMs: number}): Promise<WaitResult>
    pixels(observationId: ObservationId, crop?: Rect): Promise<PixelData>
  }
}
```

## Observation options

For `select` and `observe`, `maxDepth` (root is zero) and `maxElements` (includes root)
default to unrestricted. `includeMenus`, `details` and `screenshot` default to false.
In `tree:"nodes"`, an omitted `windowId` inherits the selected window. In text diffs,
`meta.base` refers to the complete tree ROOT received. Silent reads leave the base
unchanged. Ignore deleted rows.

Use `root` for a subtree and its visible crop, or `screenshot:{crop:{x,y,width,height}}`
in window units including the title bar. Choose one. Positive integer `maxWidth` and
`maxHeight` inside screenshot options shrink images. If capture is unavailable and
controls or menus cannot locate the target, report the blocker. Never guess coordinates.

## Search and wait

- Supply at least one condition. All conditions must hold. `role` uses a [standard
  role](types.md), `name` an exact accessible name, `contains` a literal substring
  in place of `name`. `value` matches its original type. `nativeRole`, `identifier`
  and `action` are exact native strings. Strings are case-sensitive. Use a nonempty
  `state` with known flags. No regex or fuzzy matching.
- `root` restricts the tree first. `within` selects strict descendants of a single
  ancestor inside that scope by index, Ref or match without another `within`.
  Depth, node count, menus and details use [observation defaults](#observation-options).
  `find` returns proven matches. Its `meta.complete` concerns this query, so
  unrelated missing fields are fine. With `unique:true`, ambiguous, incomplete
  or empty results throw. Narrow the scope and inspect candidates.
- `elementAt` takes a point on a live window and returns the deepest hit in
  `content[0].value.match` without moving the pointer. Only `null` with
  `meta.complete:true` establishes no hit. Use `{observationId,index}` for a
  specific node while the sample remains valid. Queries leave the default
  tree and image unchanged. An incomplete hit may include the other receiving
  window as a later object part. Reobserve stale geometry or refs.

```js
const ready = await computer.waitFor({
  element:{role:"button", name:"Export", state:{enabled:true}}, is:"unique"
}, {timeoutMs:8000})
if (!ready.meta.satisfied) return ready
return (await computer.observe({root:{role:"group", name:"Export options"}, screenshot:true})).content
```

- Supply an integer `timeoutMs` of zero or more. Zero checks once. Element and window
  conditions default to `is:"present"`. `absent` requires complete zero matches and
  `unique` complete one. Window filters take `title` and/or `modal`, default to the
  current instance and accept `app` even before selection. `{foreground:windowId}`
  only checks the foreground. Temporary read gaps and missing ancestors can
  resolve during the wait. Waiting leaves the current selection unchanged.
- Prefer a known final state, e.g. `{element:{role:"text",value:"Complete"}}`.
  `changed` also matches progress. Locate the same unique control by stable attributes.
  Keep the baseline `find` and wait in one Cell. A sample ID alone cannot restore it.
  Before waiting again, check that the new baseline is still pending.
- Inspect `meta.satisfied`, `complete` and `elapsedMs`. A false result with `reason`
  of `timeout` or `incomplete` leaves the condition unconfirmed. A timeout proves
  neither stability nor completion. Never repeat the original action on timeout.

```js
const pending = await computer.find({role:"text", name:"Result"}, {unique:true})
if (pending.content[0].value.matches[0].value !== "Working…") return pending
return await computer.waitFor({
  changed:{role:"text", name:"Result"}, field:"value", since:pending.meta.observationId
}, {timeoutMs:8000})
```

## Read the captured image

Use `pixels` for programmatic analysis, including when the model cannot see images.
No file export, shell command or second screenshot is required. Keep the capture,
analysis and any resulting click in the same Cell when possible.

- In the capturing Cell, use `[x,y]` or `{pixel:[x,y],observationId}` on the current
  observation. Both use the delivered image dimensions and origin, even for a crop.
- In a later Cell, a bare pair requires the original full observation and image to
  have reached the model at the same dimensions. A program can use an explicit ID
  with `pixels` after the original observation text arrived but the image was
  downgraded. Returning only a coordinate, ID or extracted part creates no such link.
- An explicit ID identifies the source. It never bypasses the current target,
  observation or geometry checks. After a new observation, window movement or
  compaction, read again before clicking. After a [takeover](handoff.md), select
  again on the next user turn. A saved PNG is for export.

```js
const shot = await computer.observe({tree:false, screenshot:{maxWidth:960}})
const {frame, observationId} = shot.meta
if (!frame) return shot.content
const x = Math.floor(frame.width / 2), y = Math.floor(frame.height / 2)
const tile = await computer.pixels(observationId, {x,y,width:1,height:1})
const rgba = Array.from(Uint8Array.fromBase64(tile.content[0].value.rgbaBase64))
const hit = await computer.elementAt({pixel:[x,y], observationId})
return {rgba, hit, content:shot.content}
```

`pixels` uses the same live image, by default all of it. Crop inside it using integer
pixels with positive width and height. Coordinates start at the top left of the final
image. `frame.region` is in window units. `meta.width` and `height` describe the returned
tile. Base64 decodes to unpremultiplied sRGB RGBA bytes, left to right and top to bottom.
Process large images in tiles. Return the required evidence and keep the raw bytes local.

## Save the exact PNG

Observation alone creates no workspace file. Give the image value to
[tools.write_file](../../pulsara-code-mode/references/tool-calling/api/write_file.md) with a new PATH and no other source.
The path is on the Kernel filesystem. Verify the destination after uncertain publication.

```js
const shot = await computer.observe({tree:false, screenshot:true})
const image = shot.content.find(p => p.type === "image")
if (!image || image.type !== "image") return shot.content
return await tools.write_file({target:{kind:"PATH", path:"draft.png"}, image_target:image.value})
```

An IMAGE_REF can identify a saved asset for export. Only a valid live observation
can establish coordinates for input.
