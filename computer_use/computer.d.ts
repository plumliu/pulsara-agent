// Pulsara Code Mode 的 computer 接口。SDK 从本声明生成主题页。
declare const computer: Readonly<PulsaraComputer.API>

declare namespace PulsaraComputer {
  type Scalar = string | number | boolean
  type Json = Scalar | null | Json[] | { [key: string]: Json }
  // 前缀只用于静态区分。运行时必须由共享 identity 层完整校验。
  type AppId = `desktop-app:${string}`
  type InstanceId = `desktop-instance:${string}`
  type WindowId = `desktop-window:${string}`
  type ObservationId = `observation:${string}`
  type ImageRef = {kind: "IMAGE_REF", image_ref: `image:${string}`}
  type TextPart = {type: "text", value: string}
  type ImagePart = {type: "image", value: ImageRef}
  type Rect = {x: number, y: number, width: number, height: number}
  type Pair = [number, number]
  type Platform = "macos" | "windows" | "linux"
  type Scope = "app" | "window"
  type Route = "direct" | "system"
  type Button = "left" | "right" | "middle"
  type Modifier = "primary" | "cmd" | "ctrl" | "alt" | "shift" | "win" | "fn"
  type Grant = "granted" | "required" | "unknown" | "unavailable"
  type Dispatch = "none" | "sent" | "partial" | "unknown"
  type AppTarget = {kind: "DESKTOP_APP", instanceId: InstanceId}
  type WindowTarget = {kind: "DESKTOP_WINDOW", instanceId: InstanceId, windowId: WindowId}
  type Target = AppTarget | WindowTarget
  interface Instance {target: AppTarget, pid: number | null}
  interface App {
    appId: AppId
    name: string
    platformId: string | null
    path: string | null
    instances: Instance[]
  }
  interface WindowInfo {
    target: WindowTarget
    title: string
    bounds: Rect | null
    unit: "point" | "physicalPixel" | "logicalPixel" | null
    visible: boolean | null
    minimized: boolean | null
    onCurrentDesktop: boolean | null
    foreground: boolean | null
    modal: boolean | null
    parentId: WindowId | null
  }
  type AppSelector = string | AppTarget | {appId: AppId} | {instanceId: InstanceId}
    | {platformId: string} | {path: string}
  type WindowFilter = {title?: string, modal?: boolean}
  type Selector = string | Target | {windowId: WindowId}
    | {app: AppSelector, scope: "app"}
    | {app: AppSelector, scope?: "window", window?: WindowFilter}
  type Key = {key: string, button?: never}
  type Mouse = {button: Button, key?: never}
  type Held = {target: Target, route: Route, uncertain: boolean} &
    (Key | Mouse)
  type Interference = "user" | "otherSession" | "focus" | "geometry" | "unknown"
  type ObjectPart<T extends object> = {type: "object", value: T}
  type Part = TextPart | ImagePart | ObjectPart<object>
  type Meta = {held?: Held[], interference?: Interference[], systemDialog?: true}
  type Result<M extends object, C extends Part[], T extends Target | undefined = undefined> =
    {meta: Meta & {status: "SUCCESS"} & M, content: C} &
    ([T] extends [undefined] ? {target?: never}
      : undefined extends T ? {target?: Exclude<T, undefined>} : {target: T})
  type Complete = {complete: boolean}
  type Listing<T extends object> = Result<Complete, (ObjectPart<T> | TextPart)[]>
  interface Effect {
    dispatch: Dispatch
    via: "accessibility" | "direct" | "system" | "application" | "clipboard" | "control"
    foregroundChanged: boolean | null
    pointerMoved: boolean | null
    systemMotionRequested?: boolean
    path?: string
    deliveredTo?: Scope
    clipboard?: "unchanged" | "restored" | "replaced" | "changedExternally" | "unknown"
    consumed?: boolean | null
    valueMatches?: boolean | null
    released?: Held[]
  }
  type Action = Result<{effect: Effect}, TextPart[], Target | undefined>
  type LaunchResult = Result<{effect: Effect,
    outcome: "started" | "reused" | "pending" | "unknown"}, (TextPart | ObjectPart<Instance>)[], AppTarget | undefined>
  type ShowResult = Result<{effect: Effect, restored: boolean | null},
    (TextPart | ObjectPart<WindowInfo>)[], Target>
  type Method = keyof API
  type GrantName = "accessibility" | "capture"
  type RoutePair = {scope: Scope, route: "direct"} | {scope: "window", route: "system"}
  type Plain = {route?: never, branch?: never}
  // 每项描述一个真实操作分支。up 使用原持有记录，不允许传入路线。
  type FeatureCase =
    | ({method: "down", branch: "key"} & RoutePair)
    | {method: "down", branch: "button", scope: "window", route: Route}
    | {method: "up", branch: "key" | "button", scope: "held", route?: never}
    | ({method: "typeText" | "paste" | "pressKey", branch?: never} & RoutePair)
    | {method: "move", branch: "absolute" | "relative", scope: "window", route: Route}
    | {method: "click" | "scroll" | "drag", scope: "window", route: Route, branch?: never}
    | {method: "select" | "observe", scope: Scope, branch: "tree", route?: never}
    | {method: "select" | "observe", scope: "window", branch: "screenshot", route?: never}
    | {method: "select", scope: Scope, branch: "bind", route?: never}
    | {method: "waitFor", scope: Scope, branch: "element" | "changed", route?: never}
    | {method: "waitFor", scope: "desktop", branch: "window" | "foreground", route?: never}
    | ({method: "pixels" | "elementAt", scope: "window"} & Plain)
    | ({method: "show" | "activate" | "find" | "actions" | "perform" | "invoke"
        | "setValue" | "selectText", scope: Scope} & Plain)
    | ({method: "status" | "apps" | "windows" | "launch" | "actionSchema"
        | "releaseAll" | "handoff", scope: "desktop"} & Plain)
  type Feature = FeatureCase & {
    supported: boolean | null
    grants: GrantName[]
    available: boolean | null
    reason?: string
  }
  type Status = Result<{
    platform: Platform | null, connected: boolean, locked: boolean | null
    control: "agent" | "user" | "unknown"
    selectionConfirmed: boolean, observationId?: ObservationId
    held: Held[], grants: Record<GrantName, Grant>
    keys?: string[], modifiers?: Modifier[]
  }, (TextPart | ObjectPart<Feature>)[], Target | undefined>

  type Role = "application" | "window" | "dialog" | "button" | "link" | "text"
    | "textField" | "textArea" | "checkBox" | "radioButton" | "switch" | "comboBox"
    | "list" | "listItem" | "table" | "row" | "cell" | "tree" | "treeItem"
    | "menuBar" | "menu" | "menuItem" | "tab" | "tabGroup" | "slider"
    | "scrollArea" | "toolBar" | "group" | "image" | "other"
  type Flag = "focused" | "enabled" | "visible" | "selected" | "checked"
    | "expanded" | "editable" | "secure" | "busy"
  type Flags = Partial<Record<Flag, boolean | null>>
  type Ref = {observationId: ObservationId, index: number}
  type Node = {
    index: number, parent: number | null, windowId?: WindowId | null,
    role: Role, name: string | null, value?: Scalar | null, state: Flags, bounds: Rect | null,
    nativeRole?: string, identifier?: string, nativeBounds?: Rect, nativeUnit?: WindowInfo["unit"], actions?: string[],
    description?: string, subrole?: string, placeholder?: string, help?: string, url?: string
    selectionWritable?: boolean | null, selectedText?: string
    selection?: {location: number, length: number} | null
  }
  type Nonempty<T> = {[K in keyof T]-?: T & Required<Pick<T, K>>}[keyof T]
  type Match = Nonempty<{role?: Role, name?: string, contains?: string, value?: Scalar,
    identifier?: string, nativeRole?: string, state?: Nonempty<Partial<Record<Flag, boolean>>>,
    action?: string}> & ({name?: never} | {contains?: never})
  type Locator = Match & {within?: Ref | number | Match}
  type Element = number | Ref | Locator
  type Pixel = Pair | {pixel: Pair, observationId: ObservationId}
  type Point = Pixel | {normalized: Pair, observationId?: ObservationId}
  type Hit = Element | Point
  type TreeOptions = {root?: Element, maxDepth?: number, maxElements?: number,
    includeMenus?: boolean, details?: boolean}
  type Capture = {crop?: Rect, maxWidth?: number, maxHeight?: number}
  type Region = {root: Element, screenshot?: boolean | Omit<Capture, "crop"> & {crop?: never}}
    | {root?: never, screenshot?: boolean | Capture}
  type SelectOptions = TreeOptions & Region & {tree?: "auto" | "full" | "nodes" | false}
  type ObserveOptions = SelectOptions & (
    {tree?: "auto" | "full" | "nodes"} | {tree: false, screenshot: true | Capture})
  type FindOptions = TreeOptions & {unique?: boolean}
  interface Frame {
    width: number
    height: number
    region: Rect
  }
  type Sample = Complete & {observationId: ObservationId}
  type Observation = Result<Sample & {
    focusedWindowId: WindowId | null, focusedIndex: number | null, frame?: Frame
    requiredGrant?: GrantName
  } & ({tree: "diff", base: ObservationId}
    | {tree: "full" | "nodes" | "unavailable" | "omitted", base?: never}),
    [TextPart, ...(ObjectPart<Node | WindowInfo> | TextPart | ImagePart)[]], Target>
  type Search = Result<Sample, [ObjectPart<{matches: Node[]}>, ...TextPart[]], Target>
  type HitResult = Result<Sample, [ObjectPart<{match: Node | null}>,
    ...(TextPart | ObjectPart<WindowInfo>)[]], WindowTarget>
  type Condition =
    | {element: Locator, is?: "present" | "absent" | "unique"}
    | {window: WindowFilter & {app?: AppSelector}, is?: "present" | "absent" | "unique"}
    | {changed: Locator, field: "value" | "name" | Flag, since: ObservationId}
    | {foreground: WindowId}
  type WaitResult = Result<Complete & {elapsedMs: number, observationId?: ObservationId} &
    ({satisfied: true, reason?: never} | {satisfied: false, reason: "timeout" | "incomplete"}),
    (TextPart | ObjectPart<{matches: Node[]}> | ObjectPart<WindowInfo>)[], Target | undefined>
  type PixelData = Result<{width: number, height: number},
    [ObjectPart<{rgbaBase64: string}>], WindowTarget>
  type ActionList = Result<Complete, [ObjectPart<{actions: string[]}>, ...TextPart[]], Target>
  type ActionSchema = Result<object, [ObjectPart<{[key: string]: Json}>]>
  type WritableValue = Scalar | {x: number, y: number} | {width: number, height: number}
    | {location: number, length: number}
  type Routing = {route?: Route}
  type Keyboard = Routing & {expectFocus?: Element}
  type Gesture = Routing & {button?: Button, modifiers?: Modifier[]}
  type Click = Gesture & {holdMs?: number} & ({count?: 1} | {button?: "left", count: 2})
  type Failure = {
    target?: Target
    meta: Meta & {status: "ERROR" | "CANCELLED", effect?: Effect, complete?: boolean,
      observationId?: ObservationId, requiredGrant?: GrantName}
    content: [TextPart, ...(TextPart | ObjectPart<App | WindowInfo | Node>)[]]
  }
  // 普通失败可能没有业务值。保存或交付失败也可能携带已成功的完整值。
  interface ToolError<T> extends Error {
    code: string
    result?: Failure | T
  }

  interface API {
    status(options?: {keys?: boolean, features?: boolean}): Promise<Status>
    apps(options?: {query?: string, running?: boolean}): Promise<Listing<App>>
    windows(app?: AppSelector): Promise<Listing<WindowInfo>>
    launch(app: AppSelector): Promise<LaunchResult>
    select(target: Selector, options?: SelectOptions): Promise<Observation>
    show(): Promise<ShowResult>
    activate(): Promise<Action>

    observe(options?: ObserveOptions): Promise<Observation>
    pixels(observationId: ObservationId, crop?: Rect): Promise<PixelData>
    find(locator: Locator, options?: FindOptions): Promise<Search>
    elementAt(point: Point): Promise<HitResult>
    waitFor(condition: Condition, options: {timeoutMs: number}): Promise<WaitResult>

    actions(element: Element): Promise<ActionList>
    actionSchema(name: string): Promise<ActionSchema>
    perform(element: Element, name: string, argument?: Json): Promise<Action>
    invoke(element: Element): Promise<Action>
    setValue(element: Element, value: WritableValue): Promise<Action>
    selectText(element: Element, text: string, options?: {
      prefix?: string, suffix?: string, mode?: "text" | "before" | "after"
    }): Promise<Action>

    move(to: Hit | {by: Pair}, options?: Routing): Promise<Action>
    click(at: Hit, options?: Click): Promise<Action>
    scroll(at: Hit, delta: Nonempty<{x?: number, y?: number}>, options?: Routing): Promise<Action>
    drag(from: Hit, to: Hit, options?: Gesture & {durationMs?: number}): Promise<Action>
    typeText(text: string, options?: Keyboard): Promise<Action>
    paste(text: string, options?: Keyboard & {format?: "text" | "html" | "md"}): Promise<Action>
    pressKey(chord: string, options?: Keyboard & {holdMs?: number}): Promise<Action>
    down(...args: [input: Key, options?: Keyboard & {repeat?: boolean}]
      | [input: Mouse, options?: Routing & {repeat?: never, expectFocus?: never}]): Promise<Action>
    up(input: Key | Mouse): Promise<Action>
    releaseAll(): Promise<Action>
    handoff(reason: string): Promise<Action>
  }
}

// Code Mode QuickJS 已提供的静态方法，供尚未收录此标准方法的 TS 库检查 Cell 示例。
interface Uint8ArrayConstructor {
  fromBase64(input: string): Uint8Array
}
