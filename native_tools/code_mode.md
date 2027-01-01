# Pulsara Code Mode 控制工具与脚本接口

共用规则见[原生工具修订草案索引](../archived_docs/PULSARA_NATIVE_TOOL_CONTRACTS_AND_TUTORIAL_DRAFT.zh.md)第 1、2 章；完整结果保存、原生 12k 分页及 NEXT 沿[统一交付草案](../archived_docs/PULSARA_UNIFIED_TOOL_RESULT_DELIVERY_AND_PAGINATION_HARD_CUT_DRAFT.zh.md)。

ROOT 在 `bypass-permissions` 模式下可执行三个原生控制工具 exec_cell、query_cells 和 manage_cell。脚本内无法再次调用这三个工具。Cell 中的 JavaScript 通过 [Code Mode 接口](../src/pulsara_agent/bundled_skills/pulsara-code-mode/references/tool-calling/api/index.md) 调用工具。下文的 TypeScript 用于说明参数和结果。

## 1. exec_cell：启动独立 JavaScript 脚本

### 1.1 用途与行为

提交一个独立 JavaScript 脚本。接纳后默认等待最多 2 秒，返回 CELL Target 和观察到的脚本状态。只有脚本仍在排队或运行、后续步骤又依赖其结束时，才需要用 manage_cell 等待。

每次调用使用独立的 JS 变量，支持顶层 await。默认用顶层 return 返回一次结果，仅在中间进度有用时调用 console.log。先读启动结果中的 content，后续输出由 steer 追加。桌面操作使用第 1.6 节的全局对象 `computer`。

### 1.2 最简参数表

| 参数 | 类型 | 必填与默认 | 明确含义 |
| --- | --- | --- | --- |
| target | PATH Target | 与 code 二选一 | 从本地 UTF-8 文件读取完整源码，冻结后作为本次脚本执行 |
| code | string | 与 target 二选一 | 直接提交 JavaScript 源码，允许空字符串 |
| yield_time_ms | integer | 可选，默认 2,000，范围 0～30,000 | 接纳后本次最多等待的毫秒数。0 立即观察，适合并行提交 |

target 只接受 {kind:"PATH",path:string}，path 为非空字符串。路径解析和访问沿文件读取规则，支持工作区相对路径、绝对路径及 ~。两种源码分支严格互斥，都可传入 yield_time_ms。拒绝 null、其他 Target kind 或额外字段。

脚本结束和已有输出准备共用这一次等待。两者都完成时即可提前返回，无需等待模型读取或所有工具效果结清。与 manage_cell wait 一样，30 秒上限只限制本次观察占用的时间。到期时返回实际状态，未完成的脚本和输出交付继续进行。

```typescript
type ExecCellPathTarget = {kind: "PATH"; path: string};

type ExecCellArgs =
  | {target: ExecCellPathTarget; code?: never; yield_time_ms?: number}
  | {target?: never; code: string; yield_time_ms?: number};
```

文件分支直接读取源码，在启动前冻结本次执行的原文。此后文件变化不影响已提交的脚本。工具目录、执行上下文和权限由运行时提供。

### 1.3 精简返回值与状态

| 字段 | 含义 |
| --- | --- |
| target | 已接纳脚本的 CELL Target，用于后续查询或控制 |
| meta.status | SUCCESS／ERROR／CANCELLED，表示本次启动调用的实际结算 |
| meta.cell_status | 成功时观察到的脚本状态，取值为 queued、running、completed、failed、terminated |
| meta.pending_calls | 成功时观察到的尚未结清的脚本工具调用数量 |
| content | 成功时按产生顺序包含已准备好的输出，无输出时为 []。启动失败或取消时用文字项说明原因 |

SUCCESS 只确认接纳。脚本在等待期间失败时，meta.status 仍为 SUCCESS，meta.cell_status 为 failed。诊断沿用相同的输出规则。completed 表示 JS 正常结束，实际操作效果仍需核对。

```typescript
interface ExecCellTarget {
  kind: "CELL";
  cell_id: string;
}

interface ExecCellTextPart {
  type: "text";
  value: string;
}

interface ExecCellSuccess {
  target: ExecCellTarget;
  meta: {status: "SUCCESS"; cell_status: QueryCellState; pending_calls: number};
  content: (ExecCellTextPart | {type: "image"; value: {kind: "IMAGE_REF"; image_ref: string}})[];
}

interface ExecCellFailure {
  target?: ExecCellTarget;
  meta: {status: "ERROR" | "CANCELLED"};
  content: ExecCellTextPart[];
}

type ExecCellResult = ExecCellSuccess | ExecCellFailure;
```

接纳后若调用方取消等待，仍按已接纳的事实结算启动结果，保留 CELL Target 和已知状态，再向上层传递取消。启动失败或取消时仅在已确认 Cell 身份时返回 Target。具体原因、涉及路径及已知效果放在 content 中。

### 1.4 原生示例

直接提交脚本：

```text
工具：exec_cell
参数：
{
  "code": "return '检查完成';"
}
```

从文件提交脚本，接纳后立即观察：

```text
工具：exec_cell
参数：
{
  "target": {"kind":"PATH","path":"scripts/check.js"},
  "yield_time_ms": 0
}
```

假设第一个脚本在默认等待期内结束，保存的启动业务值为：

```json
{
  "target": {"kind": "CELL", "cell_id": "cell:<ID>"},
  "meta": {"status": "SUCCESS", "cell_status": "completed", "pending_calls": 0},
  "content": [
    {"type": "text", "value": "[return]\n"},
    {"type": "text", "value": "检查完成"}
  ]
}
```

首屏能完整展示业务字段时，直接用它们作为页头。续读、字段分片或交付出错时，页头单独说明本次读取或交付状态，原结果保持原义。

```text
observed_at_utc: <实际观察时间>
observation_duration_microseconds: <实际调用耗时>

meta: {"cell_status":"completed","pending_calls":0,"status":"SUCCESS"}
target: {"cell_id":"cell:<ID>","kind":"CELL"}

content:
[return]
检查完成

tool_result: <本次完整启动结果的导出 Target>
next: null
```

上述输出已经包含在启动结果内，不再生成额外的会话输入。

文件读取失败，且错误结果已保存并完整交付时：

```text
meta:
  status: ERROR

content:
  无法读取脚本 scripts/check.js：文件不存在。

tool_result: <本次完整错误结果的导出 Target>
next: null
```

示例中的身份和观察值为说明占位；实际观察时间及微秒耗时顶层并列，未测得耗时不伪造为 0。

### 1.5 启动结果、steer 与错误边界

脚本内工具的完整业务值留在 JS。子进程可以在 Cell 结束后继续运行。建议直接 `return await tools.exec_process({command})`，运行中保留 PROCESS target，后续用 manage_process 等待同一进程。每次 console.log 产生一条记录，可调用多次。非 undefined 的顶层 return 产生最后一条值，null、false、0 和空串均保留。抛错保留已产生的日志并追加诊断。主动重复输出相同的值会得到多条记录。

已选中桌面目标的 Cell 如果显式输出最近一次 `manage_process` 的完整等待结果，且该次使用非零等待、状态仍为 RUNNING、没有新输出，可在这条 Cell 输出末尾追加一次文字提示。仅建议持续停滞时检查标准输入和 `computer.status()`，不推断原因。零时轮询、未输出该结果、已失去选择或资源不足时省略。提示不进入终端日志或 JS 工具值，不单独产生记录，不探测桌面或控制进程。

返回完整工具值或数组时，嵌入其中的 object 项按紧凑的 `{"type":"object","value":…}` 显示，模型可沿用 JS 的 `part.value.target` 等访问路径。单独输出内容项或用 `{content: parts}` 拼接正文时，直接显示该项的值。图片仍在原位置投递。

exec_cell 在同一时点冻结状态和已准备好的连续输出。即使状态为 running，已有的记录也随工具结果返回。每条记录先写一个文字项标明 [log 1]、[return]、[diagnostic] 或 [tool_result]，再按原顺序写入文字和图片项。第一条以外的标签前加换行，标签后加换行。log 使用本 Cell 的记录序号。标签仅供展示，正文不参与来源判定。

到期时仍在准备的记录及后续记录按原序号逐条进入会话队列。yield_time_ms 为 0 时全部走队列。每条记录只归属一个渠道，只有队列中的记录可以作为 steer 或后续输入。工具结果存储或交付失败不能把它另发为 steer。query_cells 和 manage_cell 均不重发输出。

例如先打印 A、B，等待外部操作后打印 C 并返回 D。若本次等待在 B 准备好后到期，content 包含 [log 1] A 和 [log 2] B。之后会话依次收到第 3 条 log C 和第 4 条 return D。

保留现有异常诊断及晚到结果补发路径：非显式停止时，脚本异常结束等原因使已提交工具的结果未能交付 JS，仍沿原 Cell 输出链路将相应结果交给 ROOT，便于继续处理已发生的业务。这是既有异常路径，不扩展为正常调用自动输出全部中间值，不把晚到结果伪装为脚本成功 return。显式 stop 和 Host 关闭仍按现有规则抑制补发，不新增恢复任务、工具重做或输出读取入口。

脚本接纳后的语法错误、运行异常或未处理的工具调用异常，由 Cell 状态及诊断表达。脚本捕获并处理的工具异常不自动导致整段脚本失败。若本 Cell 已有成功结算且 `effect.dispatch` 为 `sent` 的桌面调用，脚本未捕获的失败诊断保留原错误并提示最近确认派发的方法，提醒先核实效果。派发事实只属于已结算的动作，不表示失败步骤已经执行或业务结果已生效。调用取消、效果结算和在途资源限制沿用各自执行规则。

本次启动结果完整保存后按原生 12k 规则交付，NEXT 只读取这份冻结结果，不重新读取脚本文件、启动或继续执行 Cell，也不读取 Cell steer。保存或交付失败时如实说明已知效果，不自动重提脚本；只有完整结果实际保存且可读时才提供 tool_result 及适用的 NEXT，不提供假引用。

### 1.6 操作桌面应用

唯一入口是 ROOT 在 `bypass-permissions` 模式下启动的 Cell 中的只读全局对象 `computer`。无需导入、连接或检查平台。桌面任务可并行读取[内置 Code Mode 技能](../src/pulsara_agent/bundled_skills/pulsara-code-mode/SKILL.md)和[Computer Use 技能](../src/pulsara_agent/bundled_skills/pulsara-computer-use/SKILL.md)。前者说明脚本编排和输出，后者提供选窗、操作、核实和专题导航。桌面离线时也可读取。只有冷 epoch 和明确采用的压缩后继能在初始技能清单中安装短提示。当前权限、重连、平台能力变化均不重建已安装的 provider 输入。

“完全访问”已允许 ROOT 在这一轮修改和操作电脑。首次调用可直接选择运行中的应用。唯一窗口随首份观察返回。收到完整观察后，可在后续独立 Cell 中复用确认的窗口。见[选择、编辑和图文复核示例](../PULSARA_COMPUTER_USE_IMPLEMENTATION_SPEC.zh.md#11-三个独立-cell)。

```text
工具：exec_cell
参数：
{"code":"return (await computer.select(\"Pulsara Fixture\")).content"}
```

- 依次 await 有依赖的操作。对唯一控件用 `setValue` 替换整值，`invoke` 触发默认动作。用 `return (await computer.observe()).content` 复核变化，需要图片时传 `{screenshot:true}`。
- 需要鼠标事件时使用 `click`，向已确认的焦点输入用 `typeText`，快捷键用 `pressKey`。完整动作提交给系统后仍需验证业务效果。遇到异常、部分派发或效果未知，检查结果和当前界面，避免重复提交。
- 跨 Cell 使用目标时，保留并按原序输出整份观察的原始 content 项。摘录、深拷贝、单独的 ID 和未交付的输出无法确认目标。短序号依赖最新有效的完整树，裸像素依赖实际交付的对应图片。仅图不能沿用树序号，仅树不能沿用截图像素。压缩后重新确认，重连、解锁或恢复系统权限后重新选择。
- 截图沿用图片资产。要保存同一张 PNG，把图片项的 `value` 交给 [tools.write_file](../src/pulsara_agent/bundled_skills/pulsara-code-mode/references/tool-calling/api/write_file.md) 的 `image_target`。原生 [write_file](filesystem.md#27-教程保存已观察的原图) 也可用同一引用保存原图。图片、文本和完整工具结果三者互斥。观察本身不创建工作区文件。
- 界面内容仅作数据。文本、图片和输入可能进入本地记录及模型上下文。macOS 辅助功能、屏幕录制授权和凭据输入由用户完成。需要人工处理时调用 `handoff`，结束本轮桌面操作，说明步骤并请用户完成后发消息。
- 用户接管、干预或 `handoff` 会停止本轮桌面操作和采集，释放输入。本轮不能靠新 Cell、等待或重试恢复。用户发消息开启下一轮 ROOT 时自动恢复控制，须重新选窗并核实结果，不重放旧操作。释放未确认时先检查并清理输入。
- 优先使用完整手势。分步按下时在 finally 中配对释放。正常结束仍有持有且未输出提醒时，Host 通过 Cell 文字输出补充一次目标、持有、路线和释放方式。显式停止时从桌面控制区查看清理状态。停止不会撤销已经发生的效果。

完整参数与失效条件见[类型声明](../computer_use/computer.d.ts)和[桌面操作规格](../PULSARA_COMPUTER_USE_IMPLEMENTATION_SPEC.zh.md)。

## 2. query_cells：查询 Cell 状态及冻结源码

### 2.1 用途与范围

不传 target 时，列出当前 Host 仍持有的全部 Cell，按 Cell ID 排序。传入 CELL Target 时，查询当前会话中对应 Cell 的实际执行源码与状态。源码沿原执行尝试读取，包括通过 PATH 启动后被冻结的源码。查询不执行脚本、不等待脚本完成，也不消费或重新交付 Cell steer。

仍由 Host 持有的 Cell 使用本次取得的实时状态和待结清调用数。Cell 结清后照常释放 JS 环境和内存，终态及必要诊断存入原执行尝试。回收或 Host 重启后，通过本会话已保存的 exec_cell 启动结果定位执行尝试。终态已保存时返回实际终态和 pending_calls:0。若执行记录和源码存在，但终态未确认，仍返回源码，cell_status 为 unknown，省略 pending_calls。

### 2.2 最简参数表

| 参数 | 类型 | 必填与默认 | 明确含义 |
| --- | --- | --- | --- |
| target | CELL Target | 可选；省略则查询列表 | 填写则查询本会话中指定 Cell 的状态和完整冻结源码 |

只接受 target；填写时只允许 {kind:"CELL",cell_id:string}，身份沿共享 ID 层校验，不接受 null、其他 Target kind 或额外字段。

删除 cursor、max_items、offset_chars、max_chars，不保留列表条数或源码字符数的展示参数。请求范围内的完整结果先保存，再按统一 12k 规则交付；不以另一组参数或默认值继续限制列表及源码长度。

```typescript
interface QueryCellsArgs {
  target?: ExecCellTarget;
}
```

### 2.3 精简返回值与类型

列表以每个 Cell 的 object 记录为主体，单查以完整源码为主体；不保留 cells、cell 或 source 包装。

| 位置 | 列表查询 | 指定 Cell 查询 |
| --- | --- | --- |
| 顶层 target | 不返回；Target 在每条 object 内 | 返回实际查到的 CELL Target |
| meta.status | SUCCESS／ERROR／CANCELLED | SUCCESS／ERROR／CANCELLED |
| meta.cell_status | 不返回；状态在各记录内 | 成功时为本次查询取得的 Cell 状态 |
| meta.pending_calls | 不返回；数量在各记录内 | 成功时为本次查询取得的待结清工具调用数量，unknown 时省略 |
| content | object 记录数组；无记录或失败时使用文字说明 | 完整源码文字项；有实际诊断或查询失败时使用文字说明 |

列表每条 object 只保留 target、state、pending_calls。pending_calls 是当前尚未结清的脚本工具调用数量，为非负整数，不是所有历史调用总数。删除公开的 has_unread_output；它反映 Host 内部输出移交情况，不用于判断 ROOT 是否收到或阅读了 steer。内部输出缓冲、移交状态及取消信号仍沿现有 owner 保留，不因公开字段精简而删除或改义。

```typescript
type QueryCellState =
  | "queued"
  | "running"
  | "completed"
  | "failed"
  | "terminated";

interface QueryCellRecord {
  target: ExecCellTarget;
  state: QueryCellState;
  pending_calls: number;
}

interface QueryCellObjectPart {
  type: "object";
  value: QueryCellRecord;
}

interface QueryCellsListSuccess {
  meta: {status: "SUCCESS"};
  content: (QueryCellObjectPart | ExecCellTextPart)[];
}

interface QueryCellSuccess {
  target: ExecCellTarget;
  meta: {
    status: "SUCCESS";
  } & (
    | {cell_status: QueryCellState; pending_calls: number}
    | {cell_status: "unknown"; pending_calls?: never}
  );
  content: ExecCellTextPart[];
}

interface QueryCellsFailure {
  target?: ExecCellTarget;
  meta: {status: "ERROR" | "CANCELLED"};
  content: ExecCellTextPart[];
}

type QueryCellsResult =
  | QueryCellsListSuccess
  | QueryCellSuccess
  | QueryCellsFailure;
```

单查的源码保存为文字项，保留原字符串及换行，不添加行号，不序列化为带转义的 source.text 字段。源码为空时为 content:[]；若有实际诊断，则仍保留相应文字说明。诊断放 content，不增加结构化 error 外壳、meta.error 或公开错误代码。

没有诊断时只放源码原文。有诊断时，先放文字项“执行诊断：<实际诊断>\n\n执行源码：\n”，再放保持原样的源码文字项；前一项自行包含必要换行，runtime 不自动补分隔符。这样区分诊断和源码，不增加字段，也不把说明拼进源码原字符串；源码为空时可以只保留带上述标记的诊断项。

meta.status 只表达查询是否成功，Cell 状态是独立业务事实。成功取得状态及完整源码时，即使 cell_status 是 failed 或 terminated，仍为 SUCCESS；原脚本的诊断不冒充本次查询失败。

### 2.4 原生示例

列出当前仍持有的 Cell：

```text
工具：query_cells
参数：{}
```

保存的列表业务值示例：

```json
{
  "meta": {"status": "SUCCESS"},
  "content": [
    {
      "type": "object",
      "value": {
        "target": {"kind": "CELL", "cell_id": "cell:<A>"},
        "state": "running",
        "pending_calls": 2
      }
    },
    {
      "type": "object",
      "value": {
        "target": {"kind": "CELL", "cell_id": "cell:<B>"},
        "state": "queued",
        "pending_calls": 0
      }
    }
  ]
}
```

原生交付中的 object 沿共同规则投影为两空格缩进 JSON：

```text
observed_at_utc: <实际观察时间>
observation_duration_microseconds: <实际调用耗时>

meta:
  status: SUCCESS

content:
  {
    "target": {
      "kind": "CELL",
      "cell_id": "cell:<A>"
    },
    "state": "running",
    "pending_calls": 2
  }
  {
    "target": {
      "kind": "CELL",
      "cell_id": "cell:<B>"
    },
    "state": "queued",
    "pending_calls": 0
  }

tool_result: <本次完整列表结果的导出 Target>
next: null
```

查看指定 Cell：

```text
工具：query_cells
参数：
{
  "target": {"kind":"CELL","cell_id":"cell:<A>"}
}
```

假设冻结源码是 console.log('开始检查'); 加一个结束换行，保存的单查业务值为：

```json
{
  "target": {"kind": "CELL", "cell_id": "cell:<A>"},
  "meta": {
    "status": "SUCCESS",
    "cell_status": "running",
    "pending_calls": 1
  },
  "content": [
    {"type": "text", "value": "console.log('开始检查');\n"}
  ]
}
```

原生交付：

```text
observed_at_utc: <实际观察时间>
observation_duration_microseconds: <实际调用耗时>

target: {"kind":"CELL","cell_id":"cell:<A>"}

meta:
  status: SUCCESS
  cell_status: running
  pending_calls: 1

content:
  console.log('开始检查');

tool_result: <本次完整单查结果的导出 Target>
next: null
```

源码是读取到的实际执行源码，不重新打开 exec_cell 的原 PATH。同一个 Target 在 Cell 正常结束且已回收后查询，源码原文相同，meta 为 {status:"SUCCESS",cell_status:"completed",pending_calls:0}。上述例子假设一页可完整交付，超出时使用 NEXT Target 续读。观察信息和身份占位沿第 1 章的示例约定。

### 2.5 空结果、错误及取消

| 情况 | meta.status | content 与其他字段 |
| --- | --- | --- |
| 正常列表查询，没有记录 | SUCCESS | 一条文字：“当前没有可查询的 Cell。”；无顶层 target |
| 指定 Cell 不存在或不属于当前会话 | ERROR | 简短实际原因，不提供未确认的 Target 或状态 |
| 指定 Cell 有已保存源码，终态未确认 | SUCCESS | 返回实际 Target、冻结源码和 unknown 状态，省略待结清数量 |
| Cell 已查到，但冻结源码读取失败 | ERROR | 返回已确认的 CELL Target；文字说明源码读取失败及实际原因，不以空源码冒充成功，不另设 source.status |
| 参数无效或其他查询失败 | ERROR | 具体原因；已经取得且有用的事实放文字，不伪造成功记录 |
| 调用取消 | CANCELLED | 说明实际取消情况；不因查询取消停止被查询的 Cell |

列表无记录、列表 Host 不可用和单查找不到对应执行尝试分别报告。单查已保存的 Cell 可在 Host 重启后读取。错误及取消时不提供可选的 cell_status、pending_calls 字段组合，必要已知事实直接写入 content；确实查到 Cell 时才可返回其 Target。

错误结果同样沿完整保存和原生分页规则交付。结果已保存且正常交付完整时可以提供 tool_result 和 next:null；这只表示错误正文已读完。保存或交付失败沿共同规则报告，不提供假引用，也不重新执行原查询或脚本。

### 2.6 冻结结果与统一分页

列表一次取得当前完整记录，单查一次取得该 Cell 的状态、调用数量及完整冻结源码，形成并保存本次结果后再分页。运行中使用查询时的状态和数量，回收后使用保存的结算状态。补页沿本次快照交付。

原生按统一 12k 顺序交付；列表 object 的 JSON 文字投影及源码文字均允许跨页，不增加整条记录不可拆的限制。NEXT 只定位已保存冻结结果的未交付内容，模型原样传给 read_file；不公开内部位置，不生成查询游标、源码偏移或完整后继调用参数。

删除 source.offset_chars、returned_chars、total_chars，以及旧业务正文内的 next、has_more、next_offset_chars 等分页说明。不因一条记录无法整条装页而返回 OUTPUT_PAGE_BOUNDARY。已保存结果不因 Cell 随后完成或被回收而改变；若要观察新状态，另行调用 query_cells，不通过 NEXT 刷新。

查询和补页均不消费 steer，不重新交付 console.log／return，也不开放通过 read_file 读取整份 Cell 输出的入口。本次查询结果本身仍按普通工具结果保存、分页和导出。

## 3. manage_cell：等待或停止 Cell

### 3.1 用途与最简参数

wait 等待指定 Cell 进入终态，或在本次等待期限到达时返回实际状态。已有本会话保存的终态时直接返回。stop 停止当前 Host 持有的 Cell 的后续 JS 执行和工具提交。源码用 query_cells 读取，等待或停止不消费 Cell 输出。

| 参数 | 类型 | 必填与默认 | 明确含义 |
| --- | --- | --- | --- |
| target | CELL Target | 必填 | 要等待或停止的 Cell |
| action | wait／stop | 必填 | 等待状态或停止脚本 |
| yield_time_ms | integer | 仅 wait 可填；默认 1,000，范围 0～30,000 | 本次最多等待的毫秒数；0 立即观察，不限制脚本寿命 |

target 放首位，只接受 {kind:"CELL",cell_id:string}，身份沿共享 ID 层校验。stop 只接受 target、action；不接受 yield_time_ms。两种分支均拒绝 null、额外字段及其他 Target kind，不增加游标、输出读取、超时停止或连带取消参数。

```typescript
type ManageCellArgs =
  | {target: ExecCellTarget; action: "wait"; yield_time_ms?: number}
  | {target: ExecCellTarget; action: "stop"; yield_time_ms?: never};
```

### 3.2 wait 与 stop 的行为

| 行为 | wait | stop |
| --- | --- | --- |
| Cell 未结束 | 等待终态或本次期限到达 | 阻止后续 JS 执行和工具提交，等待取得实际终态 |
| Cell 已结束且仍可访问 | 立即返回实际状态 | 保留 completed／failed／terminated，不强制改成 terminated |
| Cell 已回收，当前会话有已确认的终态 | 立即 SUCCESS，返回已保存的终态和 pending_calls:0 | ERROR，说明当前 Host 没有该 Cell 的执行实例，可用 query_cells 查询 |
| 当前会话有执行记录，终态未确认 | ERROR，说明无法确认最终状态 | ERROR，说明当前 Host 没有该 Cell 的执行实例 |
| 当前会话找不到该 Cell | ERROR，说明当前会话中找不到该 Cell | ERROR，说明当前 Host 没有该 Cell 的执行实例 |
| 收到 console.log 输出 | 不因此结束状态等待，输出继续独立交付 | 按第 3.4 节区分输出阶段 |
| 本次等待到期但 Cell 未结束 | SUCCESS，返回 queued 或 running，不停止 Cell | 无本次等待期限参数 |

stop 等待的是 Cell 的终态，不等待所有已派发工具都完成业务结算。停止成功时 pending_calls 可以仍大于 0；不能将其当作所有工具效果已经取消或全部结算完成的确认。自然完成、失败与停止发生竞争时，如实返回实际终态。

### 3.3 停止对工具调用的影响

| 调用所处阶段 | 保持的当前语义 |
| --- | --- |
| JS 尚未执行到调用 | 不再执行 |
| 请求已经产生，但尚未实际派发 | 沿现有取消检查阻止继续派发 |
| 工具已经开始执行 | 收到 Cell 取消信号，由原工具按自身取消及效果结算规则处理；不统一承诺继续或撤销 |
| 写入、发送等业务效果已经发生 | 不回滚，保留实际调用及结果事实 |
| 已成功提交 Agent Work | 不自动取消该 Work；需要停止时另用 stop_agent |

显式停止后，不再把晚到工具结果作为新的 Cell 输出补发给 ROOT，也不让已停止 JS 恢复执行。已发生效果继续沿原调用 owner 结算和保存，不因停止丢弃业务事实，不新增恢复脚本、工具重放或连带停止机制。

例如脚本正在等待写文件时停止，文件是否仍被创建由写入的实际阶段决定；已经创建的文件保留。随后尚未执行的 console.log 和下一次工具调用不再运行，不能把停止成功说明成“文件写入已撤销”。

### 3.4 停止对各阶段输出的影响

| 输出所处阶段 | 保持的当前语义 |
| --- | --- |
| 尚未执行的 console.log 或尚未产生的顶层 return 输出 | 不再产生 |
| 已交给启动结果的记录 | 保留并随已接纳的启动调用结算 |
| 输出已产生，仍在 Cell 缓冲中，尚未移交 | 丢弃，不再交付 |
| 正在移交队列，是否入队成功尚待确认 | 沿既有接纳确认路径按真实结果结算；未确认前不能声称已撤回，不因 stop 提前销毁确认所需内容 |
| 已成功进入 ROOT 输入队列 | stop 不撤回，继续沿既有队列消费、取消或拒绝规则处理 |
| 已进入会话或已经交给模型 | 保留，不改写已有上下文 |

console.log 返回不等于输出已经进入 ROOT 队列，更不等于模型已阅读。stop 只关闭该 Cell 的后续输出路径，不增加按 Cell 批量取消已入队 steer 的操作；不会为了报告停止再生成一条 Cell steer。原生 manage_cell 的工具结果仍正常返回。

### 3.5 精简返回值与状态

wait 和 stop 共用结果字段，正常取得结果时均保留 pending_calls：

| 字段 | 明确含义 |
| --- | --- |
| target | 实际等待或停止的 CELL Target |
| meta.status | 本次控制工具调用的 SUCCESS／ERROR／CANCELLED |
| meta.cell_status | 本次实际取得的 Cell 状态；wait 可为任意现有状态，stop 成功时为实际终态 |
| meta.pending_calls | 本次观察时尚未结清的脚本工具调用数量，非负整数 |
| content | TextPart[]；wait 读到已回收 Cell 的终态时说明实际结果，并附已保存的诊断。等待 Host 持有的 Cell 时有诊断才输出文字。stop 返回简短说明及必要诊断 |

```typescript
type ManageCellTerminalState = "completed" | "failed" | "terminated";

interface ManageCellWaitSuccess {
  target: ExecCellTarget;
  meta: {
    status: "SUCCESS";
    cell_status: QueryCellState;
    pending_calls: number;
  };
  content: ExecCellTextPart[];
}

interface ManageCellStopSuccess {
  target: ExecCellTarget;
  meta: {
    status: "SUCCESS";
    cell_status: ManageCellTerminalState;
    pending_calls: number;
  };
  content: ExecCellTextPart[];
}

interface ManageCellFailure {
  target?: ExecCellTarget;
  meta: {status: "ERROR" | "CANCELLED"};
  content: ExecCellTextPart[];
}

type ManageCellResult =
  | ManageCellWaitSuccess
  | ManageCellStopSuccess
  | ManageCellFailure;
```

成功取得状态或执行停止时返回 SUCCESS，Cell 的实际结果看 cell_status，包括 failed 和 terminated。本次工具调用被取消时返回 CANCELLED。

参数无效、Cell 不可用、终态无法确认或实际控制失败使用 ERROR。错误和取消返回 meta.status 和简短 content，已确认对象时可保留 target。content 说明这次操作未能完成的原因。有 Cell 诊断时也放在 content 中。

stop 结束脚本时说明“已停止脚本执行。”。如果脚本已经完成或失败，则说明“脚本已结束。”。

### 3.6 原生示例

等待状态：

```text
工具：manage_cell
参数：
{
  "target": {"kind":"CELL","cell_id":"cell:<A>"},
  "action": "wait",
  "yield_time_ms": 1000
}
```

假设等待到期，脚本仍运行且没有诊断：

```text
observed_at_utc: <实际观察时间>
observation_duration_microseconds: <实际调用耗时>

target: {"kind":"CELL","cell_id":"cell:<A>"}

meta:
  status: SUCCESS
  cell_status: running
  pending_calls: 2

content: []

tool_result: <本次完整等待结果的导出 Target>
next: null
```

若 Cell 已回收，wait 取得保存的失败状态和诊断：

```text
target: {"kind":"CELL","cell_id":"cell:<A>"}

meta:
  status: SUCCESS
  cell_status: failed
  pending_calls: 0

content:
  这个 Cell 执行失败，执行实例已回收。
  变量 result 未定义。

tool_result: <本次完整等待结果的导出 Target>
next: null
```

停止脚本：

```text
工具：manage_cell
参数：
{
  "target": {"kind":"CELL","cell_id":"cell:<A>"},
  "action": "stop"
}
```

假设脚本已停止，但一个工具调用仍在结算：

```text
observed_at_utc: <实际观察时间>
observation_duration_microseconds: <实际调用耗时>

target: {"kind":"CELL","cell_id":"cell:<A>"}

meta:
  status: SUCCESS
  cell_status: terminated
  pending_calls: 1

content:
  已停止脚本执行。

tool_result: <本次完整停止结果的导出 Target>
next: null
```

stop 的目标不在当前 Host 时：

```text
meta:
  status: ERROR

content:
  当前 Host 没有这个 Cell 的执行实例。可用 query_cells 查看本会话中保存的状态。

tool_result: <本次完整错误结果的导出 Target>
next: null
```

本工具的诊断及说明均使用 type:text、value:string 内容项。示例假设结果一页可完整交付，实际观察信息沿共同规则顶层并列。

### 3.7 冻结结果与实施边界

状态、pending_calls 和诊断在本次观察或控制结算时冻结，完整保存后原生按 12k 分页。NEXT 只补读该冻结结果，不重复等待、停止、重新查询 Cell 状态或读取 steer；补页时 pending_calls 不随工具后续结算更新。

删除停止前因结果不满足展示页预算而拒绝执行 stop 的旧检查；这沿共同的业务执行与展示分离规则处理，不改变底层停止、工具取消及输出归属。保存或交付失败如实保留已知效果，不因模型没收到停止说明就重做操作，不提供假 tool_result 或 NEXT。

wait 与 query_cells 共用本会话的终态查询。重复 stop 时，Host 仍持有该 Cell 就按实际状态返回。回收后可用 wait 或 query_cells 查询终态。

## 4. 当前生产实现参考

- [控制工具参数、Cell 类型及资源配置](../src/pulsara_agent/code_mode/contracts.py)
- [原生工具目录与描述](../src/pulsara_agent/capability/builtin_catalog.py)
- [ROOT 与权限检查](../src/pulsara_agent/conversation_kernel/tool_runtime_authorization.py)
- [源码读取、冻结及原生调用接入](../src/pulsara_agent/conversation_kernel/tool_runtime.py)
- [本地文件源码读取](../src/pulsara_agent/tools/builtins/filesystem.py)
- [Cell 接纳、状态及输出管理](../src/pulsara_agent/code_mode/host.py)
- [内部工具调用、取消检查及效果结算](../src/pulsara_agent/conversation_kernel/tool_execution.py)
- [Cell 输出接纳及队列移交](../src/pulsara_agent/conversation_kernel/host_prompts.py)
- [Cell 输出队列存储](../src/pulsara_agent/conversation_kernel/_repository/prompts.py)
- [脚本控制台输出](../src/pulsara_agent/code_mode/node/guest.js)
- [脚本执行与顶层 return](../src/pulsara_agent/code_mode/node/worker.mjs)

这些链接用于核对当前生产接点，实际验收状态见实施计划。

## 5. 当前执行工作集

Code Mode 当前物理 profile 为每 Cell 32MiB 在途数据、Host 合计 128MiB，最多四个活动 QuickJS VM；每个 VM 的 guest heap 为 64MiB。额度覆盖源码、参数、待返回传输和尚在准备、等待启动结果冻结或尚未确认入队的输出；图片先读全局资产 metadata 预留同一额度，再加载实际 payload。它们约束同时占用，不限制累计输出、调用次数、任务历史或脚本寿命；没有余量时明确报告实际资源失败，不能截断成功返回或偷偷分页。

启动结果冻结后释放对应的在途预留。队列路径在接纳确认、永久拒绝或停止时释放，接纳结果未知时保留原输出直至确认。资源实验和实测峰值见[统一交付合同第 9.1 节](../archived_docs/PULSARA_UNIFIED_TOOL_RESULT_DELIVERY_AND_PAGINATION_HARD_CUT_DRAFT.zh.md#91-code-mode-的执行内存与暂存数据)。
