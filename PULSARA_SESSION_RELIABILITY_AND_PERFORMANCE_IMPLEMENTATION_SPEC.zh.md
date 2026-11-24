# Pulsara 会话可靠性与性能实施方案

实施基线为 Pulsara `820ac881e`。本方案依据 2026 年 11 月 24 日的连接与前端故障注入、隔离 PostgreSQL 对照和观察压力实验。报告区分生产路径、替身和实验候选。下文的延迟是指定样本上的测量值，实施验收以正确性和实测节省的工作量为准。 [实验总报告](output/session-review-experiments-20261124/RESULTS.zh-CN.md)

| 优先级 | 交付内容 |
| --- | --- |
| P0 | 修连接清理和 gate 锁回收，随后修两种输入草稿对账竞态 |
| P1 | 删除两个重复索引。列表先做创建响应按 ID 读取及归档列表精确过滤，再合并普通列表的可归档提示读取 |
| P2 | 恢复重连前的历史阅读位置 |
| 按条件立项 | 队列刷新减法、正文有界批读、观察查库减法，以及其他经现场测量确认的读和渲染热点 |

P0 和 P1 的改动分别验收。连接生命周期修复可以先交付，数据库减法按现有 clean-v0 流程单独验证。后续性能对照在连接回收正常的基线上运行，以免把资源泄漏修复的收益记到其他改动上。

## P0.1 主会话连接清理和 gate 锁回收

### 连接清理

`RendererBridge.connect` 登记连接和 controller 后，退出 `_session_gate` 时仍有一个可取消的等待点。实测在此取消会留下登记和预览，两条协议连接均未收到关闭调用。登记后构造响应失败时，物理连接虽然关闭，登记仍在。按确切连接 ID 清理的候选通过了这两类故障，以及重复取消和迟到清理。 [连接实验](output/session-review-experiments-20261124/availability/bridge-results.json)

1. 让失败清理覆盖整个 `connect`，包括 session gate 的退出。在持有注册表锁、登记连接的同一段代码中记录本次发布的确切连接 ID。登记前由 `BrowserRuntimeConnection.open` 和当前的未发布连接路径关闭候选。登记后统一由 `disconnect` 按本次 ID 撤掉归属并关闭物理连接。 [RendererBridge](src/pulsara_agent/desktop_app/renderer_bridge.py)
2. 复用 Agent reader 的清理方式。退出 gate 后，以受保护的任务等待本次连接的清理结算，再传递原失败或取消。controller 映射只有仍指向本次连接 ID 时才清除。已接纳的任务按原 Host 和协议的结算路径继续。 [协议关闭](src/pulsara_agent/desktop_app/protocol_client.py)
3. HTTP `_connect` 在返回 `201` 前复用 `_sidebar_reader` 的 transport 检查。transport 已知关闭或不存在时，清理本次 live 响应中的连接 ID。纯历史响应没有 attachment。检查只使用返回前可观察的 transport 状态，响应送达未知时继续由现有浏览器实例重连处理。 [HTTP 入口](src/pulsara_agent/desktop_app/http_server.py)

### Gate 锁回收

普通 open/disconnect 循环覆盖 4,096 个不同会话。连接、controller 和 gate 使用者都归零后，基线仍留有 4,096 把锁，候选为零。重复打开同一会话也验证了回收以实际使用者为准。 [循环脚本](output/session-review-experiments-20261124/availability/bridge_experiment.py) · [原始结果](output/session-review-experiments-20261124/availability/bridge-results.json)

在现有 bridge 注册表锁下维护 `_session_gate_users` 和 `_session_locks`。持有者与等待者都从进入 gate 前计数。最后一个使用者退出时同步移除计数和对应锁。已登记 attachment 的寿命由连接注册表和协议关闭路径管理。由此，同一 session 的新调用只能加入仍有使用者的锁，或在已经没有使用者时创建新锁。 [Gate 所有者](src/pulsara_agent/desktop_app/renderer_bridge.py)

### 验收

- 用确定性屏障停在登记完成后的 gate 退出处，分别覆盖 controller 和 observer。覆盖登记前失败、登记后响应构造失败、清理中再次取消，以及旧清理晚于新连接登记。确认原失败被传递，旧登记和预览撤销，两条旧 attachment 和观察订阅在已接纳的在途请求结算后退出。新 controller 仍有控制权，原 Host 和活动 turn 仍有效。
- 单独验证 HTTP transport 不存在、正在关闭和正常三种状态。前两者只清理本次已发布的连接，纯历史响应没有 detach，正常请求返回原 `201` payload。
- 同一浏览器在响应失败后立即重试时，原 controller 的撤销与新连接的接管按会话 gate 串行。若另一调用已经撤下原连接，失败的打开请求仍等待原连接的物理关闭。其他会话可以独立打开。
- 同会话有并发持有者、等待者和取消等待者时，验证临界区仍串行且同一时刻只用一把锁。新连接与最后使用者退出交错时同样成立。复跑不同会话和同一会话的循环，排空后 gate 表归零。
- 把确定性复现纳入现有 bridge 和协议测试，并验证标签关闭及重新接管。 [Bridge 回归](tests/test_desktop_renderer_bridge.py) · [Agent reader 的取消屏障](tests/test_sidebar_cell_read.py) · [标签关闭](tests/test_session_tab_close.py) · [协议 attachment](tests/test_stage2_protocol_v3.py)

## P0.2 两种输入草稿对账竞态

### 发送流程先发起重连

真实 React 和 Tiptap 加替身连接的实验中，编辑器切换可编辑性时 `setEditable` 默认发出 `update`，未编辑的原草稿 revision 从 29 变为 31。原命令确认已接纳后，`clearIfSnapshot` 因 revision 不匹配拒绝清理，用户仍能用新命令 ID 再发一次原文。使用 `editor.setEditable(!editorDisabled, false)` 抑制这一次纯 UI 状态的更新。真实内容编辑继续由草稿 store 更新 revision。 [编辑器调用](frontend/components/prompt-composer.tsx) · [草稿快照检查](frontend/lib/prompt-draft.ts) · [A/B 日志](output/session-review-experiments-20261124/availability/vitest-experiment.log)

### 观察循环先换连接

旧 `submitPrompt` 报回执丢失时已经失去连接归属。即使抑制编辑器的纯状态更新，新连接从同 ID 的 canonical 队列或 `queryCommand` 确认接纳，两条分支仍未调用 `clearIfSnapshot`。当前会话的提交对账应持有该命令发送时冻结的原草稿快照，或持有等价的确切清理能力。 [工作台对账](frontend/app/session-workbench.tsx) · [前端复现](output/session-review-experiments-20261124/availability/frontend-experiment.test.tsx) · [A/B 日志](output/session-review-experiments-20261124/availability/vitest-experiment.log)

复用已有的本地提交记录，在发起 `submitPrompt` 前绑定 `session_id`、`command_id` 和原 `PromptDraftSnapshot`。直接回执和新连接对账都由该提交的接纳结算入口处理。使用现有回执判定、同一命令的 canonical 排队项或已消费输入确认接纳后，调用 `clearIfSnapshot` 校验原草稿 owner 和 revision。原提交记录按现有规则移除前须完成草稿结算，重复通知只消费一次清理能力。拒绝、结果未知和未准入保留原稿。旧连接只可传递已校验的确切回执，当前连接归属仍控制运行投影的发布。普通发送保留现有的输入框布局、焦点和队尾行为。 [原草稿发送流程](frontend/components/workbench-view.tsx) · [提交记录](frontend/lib/runtime-adapter.ts)

### 验收

- 分别用屏障实现「发送失败先发起重连」和「观察先换连接，旧发送随后失败」。第二种分别从同 ID 的 canonical 队列和原命令查询确认接纳。各已接纳分支恰好结算原草稿一次，未编辑的原稿清空，真正的新编辑和另一会话的草稿保留。
- 覆盖正常直接回执、重复确认、未准入、拒绝和结果未知。验证正常发送行为、空稿发送禁用、修改后可发送，以及没有以新命令 ID 自动重发。
- 每次点击发送时冻结本次请求的权限和先规划选择。迟到的接纳只结算原草稿及本次提交仍拥有的界面状态。验证用户修改权限或规划时即使正文未改，下一条提交仍使用点击发送时界面上的选择。保留结果未知的输入记录时，已关闭的 reader 和历史缓存可以回收。
- 复跑真实 PostgreSQL、HTTP 和 Unix 协议的两条回执用例。已写入后丢浏览器回执时，同一 Host 能按原 ID 对账且只产生一条用户消息。准入前断开时，原 ID 查无记录，直到明确重试才产生输入。旧 attachment 最终释放。数据库 COMMIT 确认未知属于独立的故障边界。 [回执注入脚本](output/session-review-experiments-20261124/availability/test_browser_ack_experiment.py) · [回执结果](output/session-review-experiments-20261124/availability/pytest-ack.log) · [前端专项复跑](output/session-review-experiments-20261124/availability/README.md)

## P1.1 删除 clean-v0 重复索引

在 [clean-v0 DDL](src/pulsara_agent/storage/migrations/sql/0000_conversation_kernel_baseline.sql) 删除以下两个显式非唯一 B-tree。它们与对应 `UNIQUE` 约束生成的索引具有相同键顺序和默认 B-tree 排序方式。

| 删除的索引 | 保留的查询和约束支撑 |
| --- | --- |
| `idx_pulsara_v3_entries_session_scope_sequence` | `transcript_entries UNIQUE (session_id, entry_sequence)` |
| `idx_pulsara_v3_events_session_sequence` | `agent_events UNIQUE (session_id, event_sequence)` |

使用已验证的本地隔离 PostgreSQL 实例，通过现有 [迁移 runner](src/pulsara_agent/storage/migrations/runner.py) 在空库安装修改后的 baseline。通过 [catalog verifier](src/pulsara_agent/storage/migrations/verifier.py) 的 `_observed_catalog_fingerprint` 从新库取得实际 catalog 摘要，使用与生产连接一致的 `search_path`，更新 [expected catalog](src/pulsara_agent/storage/migrations/resources/0000_conversation_kernel_expected_catalog_v1.json) 的 `observed_catalog_fingerprint`。SQL 资源校验由现有 registry 计算。现行 clean-v0 安装和 reset-required 分类负责基线不兼容的处理。

隔离 PostgreSQL 17.9 的候选已通过生产迁移和 deep verifier。样本中两条索引合计 **335,872 B**。长短会话的尾页、正反向分页和 committed 后缀结果、游标与读块一致，计划使用现有唯一约束的 backing index。25 对写入样本未证实稳定的写耗时或 WAL 收益。 [索引目录](output/session-review-experiments-20261124/database/index-catalog.json) · [真实执行计划](output/session-review-experiments-20261124/database/index-history-plans.json) · [洁净安装证据](output/session-review-experiments-20261124/database/fresh-candidate-install.json)

### 验收

- 从新库的 `pg_constraint.conindid` 和 `pg_index` 确认两个唯一约束的 backing index，验证重复序列拒绝且回滚不留下序列空洞。待处理队列仍由自己的部分索引支撑。
- 在同版本 PostgreSQL、相同数据分布的旧新隔离库上，运行实际的历史尾页、正反向分页与 committed 后缀查询。对比结果、游标和 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`。使用长会话和其他会话组成的代表性数据集，保留真实执行计划作为证据。小 fixture 的计划选择只作为诊断信息。记录 `pg_relation_size`，并用现有写入入口比较相同批次的追加耗时或 WAL 字节，区分索引体积减小与延迟收益。
- 跑 [clean migration](tests/test_stage5_clean_migration.py)、[schema 与事件 oracle](tests/test_stage2_conversation_kernel_postgres.py)、[历史分页](tests/test_browser_history_paging.py) 和生产 catalog 验证。检查 DDL 差异限于上述索引，catalog 资源差异限于现有摘要。关系、权限、事件和业务约束验收沿用现行 oracle。

## P1.2 列表精确读取

### 先缩小创建响应与归档列表的查询范围

1. `POST /api/sessions` 创建后使用返回的 `session_id` 读取该域内的一条摘要。将精确查询接到现有 `LocalSessionController` 和摘要构造路径，保留 workspace、模型绑定、subagent count 和 live、卸载及 `can_archive` 相关字段的原语义。实测 7,500 个根会话场景，创建后的响应读取由 6,937 条摘要降到 1 条，暖态中位数由 74.21 ms 降到 6.12 ms。该数值来自响应读取阶段。 [创建入口](src/pulsara_agent/desktop_app/http_server.py) · [精确读取样本](output/session-review-experiments-20261124/database/narrow-list-samples.json)
2. 归档列表在现有会话摘要 SQL 用 `ARCHIVED` 生命周期筛选同域根会话，Python 直接构造匹配项的响应。保留归档时间排序、同时间的 ID 决胜规则及 payload。在相同规模的 fixture 中，摘要由 7,500 条降到 563 条，暖态中位数由 27.62 ms 降到 7.84 ms。 [归档读取](src/pulsara_agent/desktop_app/session_controller.py) · [执行计划](output/session-review-experiments-20261124/database/narrow-list-plans.json)

### 再合并普通列表的可归档提示

将同域开放根会话的 canonical idle 判断与摘要查询合到同一个读切面，保留子 Agent 工作与 writer 租约的检查，以及 controller 对本地 Host、在途操作和卸载状态的判断。`can_archive` 仍是提示，真正归档由现有的持锁 owner 重检。候选对照的摘要和根级资格相同，每次物理连接 **2 → 1**、驱动 `execute` **14 → 7**。7,500 根会话的 20 次暖态中位数 **67.41 → 47.11 ms**。 [现有 SQL](src/pulsara_agent/conversation_kernel/host_management.py) · [普通列表样本](output/session-review-experiments-20261124/database/list-samples.json) · [归档动作对照](output/session-review-experiments-20261124/database/archive-action-results.json)

### 验收

- 通过实际 HTTP 入口逐字段对照 `201` 创建响应。SQL 只物化所创建的会话，覆盖 quick 和 project、模型绑定、其他域、并发创建和 Host 归属变化。创建成功但精确读取不到时沿用现有响应失败边界，核对没有重复创建。
- 归档列表只物化匹配的根会话。对照空列表、混合生命周期、子 Agent、同时间排序、归档后恢复及跨域范围的 payload 和顺序。
- 普通列表确认一次 inspector 事务产生相同的摘要和归档提示。覆盖本地与外部 writer、租约到期边界、运行和排队、子 Agent 工作、卸载与 Host 进出表。页面提示空闲后若又接纳了工作，持锁归档仍拒绝。
- 用相同数据重复查询，对比物理连接、摘要行数和暖态中位数。现有 120、1,500、7,500 根会话样本作为工作量对照，冷开单次数据仅作诊断。 [数据库专项](output/session-review-experiments-20261124/database/RESULTS.zh.md) · [排序回归](tests/test_desktop_session_order_postgres.py) · [归档回归](tests/test_session_archive.py) · [摘要回归](tests/test_desktop_session_summary.py)

## P2 恢复重连前的历史阅读位置

普通切换和最小化已经按 `session_id` 保留工作台。实际换连接时，工作台关闭旧 reader，并用新连接的尾页重新发布。实测新 reader 的尾页已有锚点时，定位额外请求为零。尾页外使用一份 window 和一份该页 context，引用正文另外读取。样本中的尾页与深锚点窗口条目不同。 [会话工作台](frontend/app/session-workbench.tsx) · [reader 实验](output/session-review-experiments-20261124/performance/reader-paths.jsonl)

### 实现

1. 开始同一会话的自动重连或手动重试时，保留当前已展示、已确认的有限历史窗口作为只读画面。使用现有 [ThreadFollowController](frontend/lib/thread-follow-controller.ts) 保存阅读模式，复制当前 `HistoryReadingAnchor`，包括稳定条目 ID、展示角色和偏移。保留范围遵守现有历史驻留预算。旧窗口仅用于渲染，`publishProjection` 用新连接的真实投影对账输入。临时输出、审批、权限、可执行控件和分页游标各自从当前 owner 读取。
2. 新连接准备好后立即开始观察，使用其 canonical cut 和 live-control 快照提供当前控制状态。历史阅读使用新 reader 的 `locateEntry`，保留已授权尾页命中的短路。需要远端窗口时用 `/history/window` 获取锚点及配对的 entry/event cut。待精确锚点及其展示角色可用，再按现有滚动逻辑替换画面和恢复位置。跟随尾部时直接展示新尾页。定位完成后从新 reader 取当下投影，以免定位响应覆盖更新的控制状态。
3. 使用既有打开尝试与导航取消机制。只接受仍属于当前工作台、会话和打开尝试的结果。新导航、切换会话、关闭或卸载取消旧定位。历史读取暂时失败时保留只读画面，通过现有历史重试或跳到最新继续。精确确认锚点不存在时结束定位并提供回到最新的入口。会话已删除或授权失效时撤下保留画面。普通 `404` 可能来自会话或授权检查，应按现有 owner 的确切结果判定。连接失败仍由现有重连入口处理。 [锚点错误实验](output/session-review-experiments-20261124/availability/vitest-experiment.log)

当前 `reopen_tab:false` 的 `connect` 仍可触发 Host 恢复或换主。自动连接继续采用现有单次重连行为。若后续确有连续自动重试需求，先定义服务端如何在任何恢复或关闭前核验目标仍是同一个可附着的 Host。现有 `retryable` 标记本身粒度宽于这个条件。

### 验收

- 分别验证锚点在新尾页内外。尾页命中时定位额外窗口请求为零。人为延迟深锚点读取，旧已确认画面可读，新观察持续推进，定位后恢复到同一条目。草稿和排队状态由 P0.2 的对账路径结算。
- 跟随尾部时，断线期间新增的已提交结果只出现一次。失效的审批和临时内容不会成为新连接的控制状态。
- 旧连接、旧历史游标和旧定位晚到时，不能覆盖新会话、新阅读选择或新 controller。锚点读取失败使用历史重试，连接失败使用连接重试。
- 查询到已消费输入时补读对应正文，阅读位置继续由显式导航和重连锚点恢复管理。旧画面保留期间，新 reader 仍按现有条目和字节预算回收已接纳的历史，保留尾页和在途读取所需的全部正文。同一工具消息的分段正文读取完成后，锚点可正常交接。跳到最新等待期间若尾页推进，已经完成配对上下文读取的新尾页可以接手。
- 用 [打开竞态](tests/frontend/session-open-attempt.test.tsx)、[历史连续性](tests/frontend/history-continuity.test.ts) 和 [历史分页回归](tests/frontend/history-paging-review.test.ts) 承载测试。已在线的 `LIVE_RING_OVERFLOW` 继续在原连接内处理，后端 Host 身份和 provider epoch 可用现有观测核验。

## 按实测条件立项的性能改动

### 基线与比较

改动前在当前基线采样，之后使用相同数据形态、机器、工作区和会话状态逐项对照。分别测冷开、已加载会话切换、长历史双向翻页和多个会话同时有活动的情况。包含短历史、超过首屏窗口的长历史、压缩边界与待审批场景。冷开区分新进程和进程已就绪但目标 Host 未加载。

记录点击到历史正文首次绘制、首次可提交输入、重连到锚点可读三个用户侧时间。分段记录 Host 恢复、协议连接、snapshot、历史上下文、浏览器渲染，以及真实数据库事务与驱动命令数。流式交互分开记录本地准入、provider 返回到首段绘制和完成态绘制。多窗口场景加测空闲与活动观察请求、物理连接、活跃命令延迟。用同版本重复测量确定波动范围。性能改动须改善目标路径，并保持同切面正文、游标、控制状态和错误行为一致。

### 队列刷新

生产工作台与 HTTP 替身的矩阵中，无关 committed 更新会使 0、2、52、155 条队列分别重读 1、1、2、4 页。健康纯 live 和无变化观察均触发零次。同计数、同预览的深处队列替换仍需要刷新。两次连续无关提交还会中止客户端当前页并从头重读，数据库是否已取消需要另测。 [队列请求矩阵](output/session-review-experiments-20261124/performance/queue-matrix.jsonl) · [前端专项](output/session-review-experiments-20261124/performance/README.zh.md)

**值得做的条件。** 在真实多页队列或多工作台上确认无关提交重扫造成可重复的 HTTP、SQL 工作量或交互延迟。当前已提交变化或控制事实还要足以区分所有会影响队列的操作。队列总数、首屏预览和笼统的 event sequence 单独都不足以推出队列没有变化。满足后，只调整当前 reader 的刷新触发条件。新连接、观察缺口和读取失败仍走现有刷新或重试。 [当前队列读取](frontend/app/session-workbench.tsx)

**验收。** 无关提交且队列读已成功时，保持原队列和在途页，避免额外队列重扫。覆盖 append、消费、拒绝、取消、转 steer、同计数深尾替换、缺项精确确认、分页中途更新和失败后的重试。对照实际尾部、完整项目集合和读次数，分别记录客户端中止和服务端查询结算。 [现有队列回归](tests/frontend/pulsara-app.test.tsx)

### 历史正文批读

读窗宽度 8 和 64 分别产生 8、64 次 `content_parts` 查询。64 条 inline 正文都能进入响应时，批读原型把正文查询 **64 → 1**，整体 `execute` **76 → 13**，暖态中位数 **13.86 → 11.75 ms**，结果和游标一致。4 KiB 预算只返回 3 条时，现行路径读 4 条即止，原型却预读 64 条且更慢。含外部 blob 时，整批回退多一次查询。 [批读样本](output/session-review-experiments-20261124/database/history-content-batch-samples.json) · [驱动命令](output/session-review-experiments-20261124/database/history-authorization-driver-commands.json)

**值得做的条件。** 代表性历史中，大部分正文能在当前页的原始载荷和响应预算内返回，逐条正文读取占可见成本。候选必须能按校验后的剩余预算有界批读，执行原有的逐项解码、预算判断和早停。小预算、外部正文和复杂内容的开销应与原路径同量级，并实测建立这一点。正文查询、授权及 cut 保持在现有 repeatable-read owner 内。 [历史 reader](src/pulsara_agent/terminal_protocol/canonical_v3.py)

**验收。** 对照普通 inline、4 KiB 小预算、外部 blob、图片、工具输出、分叉和导入历史。核对同切面的正文、顺序、游标、响应字节和首个越界或损坏条目的拒绝顺序。记录实际取出的正文行数、字节、驱动命令和耗时。允许进入响应的长窗应减少查询，小预算应保持早停，失败或回退路径的成本也要计入。 [历史分页回归](tests/test_browser_history_paging.py) · [快照预算回归](tests/test_session_snapshot_loading.py)

### 观察查库

用生产 `_observe`、canonical reader 和隔离 PostgreSQL 实测，208 个空观察打开了 **2,397 条物理连接**。四个并发的 2 秒观察每轮合计 **128–140 个读事务**。同一实验中的 48 次前台 canonical 写入在不同观察者数量下没有呈现稳定的延迟上升。另有 9 次未提供本地唤醒的独立提交，均被当前观察读到完整后缀。实验直接调用 gateway，桌面绘制和 HTTP 传输另测。 [观察原始样本](output/session-review-experiments-20261124/integration/observe-postgres.json) · [前台写入对照](output/session-review-experiments-20261124/integration/observe-pressure.json)

**值得做的条件。** 在代表性的长会话、多工作台和持续观察下确认重复物理连接造成明显的数据库或服务端资源占用，或影响前台提交及可见性尾延迟。候选可以利用现有提交通知和等待路径减少空查，通知只作为唤醒提示。canonical 读仍负责切面和提交后缀，缺少本地通知的提交也须及时可见。 [生产观察入口](src/pulsara_agent/terminal_protocol/v3_gateway.py)

**验收。** 对照 0、1、4 个观察者和多窗口压力，分别记录 HTTP 请求、物理 PostgreSQL 连接和用户侧提交到可见的时间。验证无本地唤醒、外部写入、同一 cut 的连续 committed 后缀、live/control gap、断开重连及审批。只有读量显著下降且现有可见性与隔离结果通过时才交付。

### 其他已测量的候选

- **合并历史授权。** 有效输入下，`history_window` 与 `history_context` 的前置授权合入现有读事务后，各少一次物理连接、七次 `execute` 和一次 commit，暖态中位节省约 3.6–4.6 ms。作为独立改动，验收原授权范围、cut、预算、精确 `uint64`，以及未授权和非法参数同时出现时的 `400` / `404` 优先级。`window` 的 cursor 容器检查在授权前，额度解析和其余检查在授权后。`context` 的边界 ID 容器及成对 cut 检查、解析在授权前，额度和 reader 集合检查在授权后。Agent sidebar 的作用域检查仍由原入口负责。优先合并授权，末条 SQL 到归还连接的成本按样本暂不另拆。 [授权样本](output/session-review-experiments-20261124/database/history-authorization-samples.json) · [HTTP 回归](tests/test_browser_history_http.py)
- **流式投影。** 960 个纯 live 样本每次都重建常驻已确认消息对象，排序约占投影中位数的 1.6%–2.4%。先在桌面 profile 中定位已确认行的构建、正文解析、发布或绘制成本，再在现有 reader 和行组件的边界复用未变化的值。验收同 ID 替换、驱逐回读、审批和实时正文逐步可见。 [投影样本](output/session-review-experiments-20261124/performance/reader-paths.jsonl)
- **冷开先显示历史。** 实际测到 Host 恢复等待占据首次可读时间时，在现有只读历史入口和 `_ResumeInFlight` 上拆分可读与可提交两个就绪点，复用 P2 的交接规则。比较真实首帧、SQL、传输量和可提交时间，覆盖长历史、快速切换、删除、权限变化与恢复失败。若慢挂载造成共享事件循环阻塞，单独将同步工作目录探测交给现有有界 I/O owner，保留执行路径身份校验。 [只读历史入口](src/pulsara_agent/desktop_app/session_controller.py) · [工作目录探测](src/pulsara_agent/workspace_identity.py)

## 所有权与交付约束

- `ConversationKernelRepository` 持有 PostgreSQL 写入权，Host 持有运行时和 provider 输入，bridge 持有 attachment，renderer 负责阅读、草稿和投影。持久事实由业务行和选定的已提交事件表达。本方案使用现有 ID、cut 和队列，并以现有事件、subject、guard、业务关系和 job oracle 校验持久范围。草稿结算属于工作台进程内状态。
- 同一个健康 Host 的重连沿用原 epoch。冷 epoch 和明确采纳的 compaction successor 是 provider 根重建边界。epoch 内 `SYSTEM` 与 provider `tools` 字节一致，`messages` 只追加。旧写者的处理沿用现有接管和中断规则。用 [provider prefix 回归](tests/test_round3_1_provider_input_prefix_continuity.py) 检查这一边界。
- Agent 消息已经由成功提交后的 tap 唤醒接收方。发送方在应用层等结果时取消不等于数据库 COMMIT 确认丢失。后者目前留作待验证的独立故障，确认生产复现后再决定是否修改。空闲线程能否因消息启动是另一个产品决策。
- 实施时使用仓库 `.venv` 与现有测试入口。各阶段分别记录通过的场景和失败细节。数据库验证使用已核明的本地隔离目标。最终桌面验收覆盖打开长历史、断开并恢复同一运行中的会话、后台完成后返回、关闭与再次打开。涉及真实模型时，通过仓库已有入口读入只读生产设置，并使用隔离数据环境。

## 实施核验

- 真实 HTTP、Unix 协议和隔离 PostgreSQL 回归覆盖连接登记后取消、响应丢失、两条 attachment 退出，以及新连接接管同一个仍在运行的 Host。两个丢回执分支都按原命令核对 canonical 状态。前端回归分别控制发送先重连和观察先换主的时序，并覆盖后续编辑及其他会话的草稿。 [连接回归](tests/test_session_tab_close.py) · [草稿回归](tests/frontend/prompt-draft-settlement.test.tsx)
- 洁净库迁移与深度目录校验通过。两条唯一约束仍拒绝重复写入。创建响应和归档目录通过真实 HTTP 核对查询范围，普通列表在同库、相同数据下逐行一致。120、1,500、7,500 根会话各测 30 对暖态样本，每次列表读取的物理连接为 2 → 1，驱动 `execute` 为 14 → 7。7,500 根会话的中位数为 73.836 → 52.095 ms。 [迁移回归](tests/test_stage5_clean_migration.py) · [目录回归](tests/test_desktop_session_catalog.py) · [生产 SQL 对照和执行计划](output/session-review-experiments-20261124/integration/catalog/RESULTS.zh.md)
- 历史读窗及上下文各在一个 `REPEATABLE READ` 事务完成授权和读取。真实 HTTP 回归验证事务数、切面、预算及跨域请求的 400 / 404 优先级。 [历史 HTTP 回归](tests/test_browser_history_http.py)
- Chromium 加载桌面构建产物、连接真实本地服务和隔离数据库，以脚本模型写入 138 轮会话。阻塞深历史锚点请求时，新连接的观察已返回，原可见条目的顶部偏移在阻塞前、阻塞中和恢复后均为 `-8.375px`。跟随尾部时重连无需额外锚点窗口，后台追加的消息只出现一次，关闭再打开后仍只出现一次。活动 turn 与 provider prefix 另由真实协议和隔离数据库回归验证。 [重连回归](tests/frontend/session-open-attempt.test.tsx) · [provider prefix 回归](tests/test_round3_1_provider_input_prefix_continuity.py)
- 后端回归 353 项通过。前端完整套件以两个 worker 运行，1,735 项全部通过，TypeScript 检查及工作台、启动页构建通过。默认并行度的两次运行各有一项既有界面测试在标题出现后立即检查时失败，分别涉及推理选项和输入正文，专项及双 worker 全量复跑通过。 [应用回归](tests/frontend/pulsara-app.test.tsx)
- 主会话队列按已观察到的排队、消费、取消和拒绝 occurrence 刷新，沿用新连接和缺口恢复、计数及预览变化、失败重试及遗漏项精确读取。132 轮会话、120 条待处理输入、三工作台的 A/B 中，每轮每窗的无关提交重扫由 18 页降为零，同计数深尾替换和转 steer 等回归通过。正文批读在大回复下放大正文读取，观察候选延迟了无本地通知的外部提交，两项均保留现行路径。 [多窗口对照及交付结果](output/session-performance-validation-20261124/RESULTS.zh-CN.md)
