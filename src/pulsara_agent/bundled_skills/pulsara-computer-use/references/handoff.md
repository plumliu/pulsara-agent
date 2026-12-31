# Hold, release and hand control to the user

[Computer Use](../SKILL.md) · [Types and result fields](types.md)

Prefer whole gestures. For a multi-step gesture in a confirmed window,
pair every explicit press with its release. Await dependent calls sequentially.

```js
await computer.down({key:"shift"})
try {
  await computer.click({role:"listItem", name:"Second"})
} finally {
  await computer.up({key:"shift"})
}
return (await computer.observe()).content
```

```ts
declare namespace PulsaraComputer {
  interface API {
    down(...args: [input: Key, options?: Keyboard & {repeat?: boolean}]
      | [input: Mouse, options?: Routing & {repeat?: never, expectFocus?: never}]): Promise<Action>
    up(input: Key | Mouse): Promise<Action>
    releaseAll(): Promise<Action>
    handoff(reason: string): Promise<Action>
  }
}
```

- `down` requires exactly one key or button. Default `route:"direct"` targets the
  selected app or window as supported. `"system"` requires a confirmed foreground
  window. A button (`left`, `middle` or `right`) presses at
  the verified pointer or capture location without moving. It takes only a route.
- A single key may be a modifier. `expectFocus` checks a control. `repeat` defaults
  to false. True repeats an already held repeatable key once on the same route.
  macOS direct delivery sends a second key-down on the same hold. Only one key-up
  is required. Check the receiver when an app depends on hardware auto-repeat.
  Use `pressKey` for a chord such as `"primary+f"`. Join unique modifiers before a
  single main key with `+`. ASCII key names ignore case. `primary` maps to `cmd` on
  macOS and `ctrl` on Windows/Linux. `alt` is Option on macOS. Avoid duplicate
  modifiers after mapping. Check `status({keys:true})` for platform spellings.
  Use `typeText` for characters when keyboard layout matters. It accepts tabs and
  line breaks. Empty text does nothing. Input to a selected window requires focus
  there. If it changes mid-gesture, check for partial input before proceeding.
- `up` releases a key or button on its original route. `releaseAll()` releases
  this ROOT's inputs in reverse order. Both are safe when no matching hold
  remains. Inspect `meta.effect.released`
  and `meta.held` for remaining or uncertain inputs.

Explicit holds can survive successful Cells and turns. Avoid switching targets or
routes while holding. Check `status()` if input conflicts. Release before
compaction or handing over. After cancellation, a lost connection or an uncertain
release, check actual device state with the user before sending any more input.

```js
return await computer.releaseAll()
```

## Manual step

For credentials, secure input or OS authorization, use a short user-readable reason.

```js
return await computer.handoff("Please sign in to the application, then send me a message.")
```

The 桌面控制 menu and menu bar icon show the handoff reason. Explain the manual
step in chat, ask the user to message when done and stop desktop work for this turn.

Handoff and 我来接管 (Take Over) pause actions and capture,
release held inputs and invalidate the selection and observations. While
`meta.control` is `"user"`, only status and input cleanup remain available.
Waiting, retrying or starting a new Cell cannot restore control.

Control resumes automatically when a user message starts the next ROOT turn.
Resolve any uncertain input release first. [Select again](../SKILL.md) and inspect
the current state before continuing. Never replay interrupted actions.
