# Inspect actions and select text

[Computer Use](../SKILL.md) · [Types and result fields](types.md)

Use [invoke or setValue](../SKILL.md) for ordinary actions. For a platform-specific
operation on a confirmed target, inspect the actual control first.

For a combo box, check `value` or a child's `state.selected`. If neither is
known, verify visually. The control's `name` alone cannot confirm the choice.

```js
return await computer.actions({role:"treeItem", name:"Reports"})
```

```ts
declare namespace PulsaraComputer {
  interface API {
    actions(element: Element): Promise<ActionList>
    actionSchema(name: string): Promise<ActionSchema>
    perform(element: Element, name: string, argument?: Json): Promise<Action>
    selectText(element: Element, text: string, options?: {
      prefix?: string, suffix?: string, mode?: "text" | "before" | "after"
    }): Promise<Action>
  }
}
```

- `actions` accepts a current row, `{observationId,index}` or a unique
  [locator](search.md). Read `content[0].value.actions`. Only a complete empty list
  means no exposed actions. Querying leaves the current tree and image intact.
- `actionSchema` needs only an exact platform name. The object at
  `content[0].value` is the JSON Schema for an object with
  optional or required `argument`. Read the schema before constructing that argument.
- `perform` takes the exact nonempty name and the argument **value** directly.
  Omit it or pass null for a parameterless operation. A control must still expose
  the action and satisfy writability, type, OS permission and dynamic range checks.
  Inspect the app after dispatch. Never substitute a second action for a possible success.

For example, the macOS text-field setter describes an object like
`{argument:"Spring plan"}` in its schema. The third argument of `perform` is the
string `"Spring plan"`. Passing `{argument:"Spring plan"}` there would supply
an object to a string setter.

```js
const name = "AXTextField.AXValue.Set"
const actions = await computer.actions({role:"textField", name:"Title"})
if (!actions.meta.complete || !actions.content[0].value.actions.includes(name)) return actions
return await computer.actionSchema(name)
```

After verifying availability, the string schema and the target, write once and read back.

```js
await computer.perform({role:"textField", name:"Title"}, "AXTextField.AXValue.Set", "Spring plan")
return (await computer.observe()).content
```

If a Windows UIA control exposes this exact operation, inspect its schema.

```js
return (await computer.actionSchema("ExpandCollapse.Expand")).content
```

To expand the item, recheck availability and execute once.

```js
const item = await computer.find({role:"treeItem", name:"Reports"}, {unique:true})
const ref = {observationId:item.meta.observationId, index:item.content[0].value.matches[0].index}
const list = await computer.actions(ref)
const name = "ExpandCollapse.Expand"
if (!list.content[0].value.actions.includes(name)) return list
await computer.perform(ref, name)
return (await computer.observe()).content
```

Windows uses `Pattern.Method`. After `VirtualizedItem.Realize` query again.
On macOS native AX actions have no argument. Writable operations use
`<AXRole>.<AXAttribute>.Set`. Use the reported types, including global system points,
positive sizes, and nonnegative UTF-16 `{location,length}` ranges. Setting AXFocused
requires true. Never guess a platform action or use it to bypass OS protections.

## Select literal text or place a caret

```js
await computer.selectText({role:"textArea", name:"Notes"}, "ready", {prefix:"Status: ", mode:"after"})
return (await computer.observe({details:true})).content
```

`text` must be nonempty and uniquely located. Optional `prefix` and `suffix` must be
immediately adjacent. Default `mode:"text"` selects only the literal text.
`"before"` and `"after"` place a caret. Avoid splitting line breaks, combining
characters or emoji. Success verifies the selection against the original text
at readback. Recheck focus and selection before typing. If selection verification
fails, inspect `error.result` and the control. Never type automatically after failure.
