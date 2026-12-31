# Results, errors and images

A tool resolves after its complete successful business value is saved. Each
`content` item has `type` and `value`. Keep its order and use the declared fields.
JS gets the complete value without native display timestamps or NEXT.

Tool calls can throw a `ToolError` with `code` and `message`. When present,
`err.result` contains the available business value. Read its `meta.status` and
`content` for failure, cancellation or usable results. A save or delivery error
may carry a known `SUCCESS` value. Check the actual effects before retrying.

Each `console.log` adds one record. A top-level `return` adds the final value
unless it is `undefined`. Returning something you already logged shows it twice.
Pass typed image items as values, including inside an object or array.
A bare IMAGE_REF or a JSON string is delivered as text. A failed image lookup
leaves a text explanation and preserves the surrounding output.

```js
const result = await tools.view_image({target:{kind:"PATH",path:"chart.png"}});
return {comparison:{selected:result.content.filter(p=>p.type==="image")}};
```

Read ready output in `exec_cell.content`, even while running. `NEXT` continues
that result. Later output arrives separately, including all output with
`yield_time_ms:0`. Use sequential `await` when one call needs another's result or
effect. Use `Promise.all` for independent calls. If one rejects, the other
submitted calls still settle and may have effects.
