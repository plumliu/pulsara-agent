# Results, errors and images

A tool resolves after its complete successful business value is saved. Each
`content` item has `type` and `value`. Keep its order and use the declared fields.
JS gets the complete value without native display timestamps or NEXT.

Tool calls can throw a `ToolError` with `code` and `message`. When present,
`err.result` contains the available business value. Read its `meta.status` and
`content` for failure, cancellation or usable results. A save or delivery error
may carry a known `SUCCESS` value. Check the actual effects before retrying.

Return the final value once. `undefined` produces no record. Each `console.log`
adds a progress record, even if you return the same value later.
Keep each image item intact, even inside objects or arrays. Put notes beside
the item. Adding fields turns it into ordinary JSON. A bare IMAGE_REF or a
JSON string stays text. A failed image lookup leaves an explanation in place.

```js
const notes = await tools.read_file({target:{kind:"PATH",path:"README.md"}});
const picture = await tools.view_image({target:{kind:"PATH",path:"chart.png"}});
return {content:[...notes.content, ...picture.content]};
```

Read ready output in `exec_cell.content`, even while running. `NEXT` continues
that result. Later output arrives separately, including all output with
`yield_time_ms:0`. Use sequential `await` when one call needs another's result or
effect. Use `Promise.all` for independent calls. If one rejects, the other
submitted calls still settle and may have effects.
