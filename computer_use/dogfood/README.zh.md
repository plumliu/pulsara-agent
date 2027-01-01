# Computer Use 模型验收

在仓库根目录运行。离线检查使用受控的模型输出，启动真实 Kernel、Node、Guest 和临时 PostgreSQL，检查 Code Mode 与 Computer Use 两份技能的并行读取和终端隔离。脚本以 `yield_time_ms:0` 提交，验证后续交付的 log 和 return。没有桌面宿主时，`control` 应为 `unknown`，`grants` 中的辅助功能和截屏权限应为 `unavailable`，选窗应失败。它无需桌面或模型网络连接。

```sh
.venv/bin/python -m computer_use.dogfood.run --dry-run --output output/computer-use/offline.json
```

实机检查需已准备好 desktop 的资源、Electron 和原生 helper，并由用户完成 macOS 系统授权。它使用当前 Pulsara home 已保存的 DeepSeek Flash Chat 连接和 high 推理档。每项任务新建独立工作区、ROOT 会话和签名的 Pulsara Fixture。ROOT 在 `bypass-permissions` 下可从首个 Cell 直接调用 `computer`。所有用例均要求测试应用保持后台。`region` 让 Archive 完全遮住 Draft，核对操作前后的窗口层级、命中窗口和业务计数。请与原生测试台分开运行，避免同一路径的两个助手竞争系统截屏服务。以下命令有真实模型费用。报告路径必须是新文件。

```sh
.venv/bin/python -m computer_use.dogfood.run --output output/computer-use/real.json
.venv/bin/python -m computer_use.dogfood.run --case edit --case wait --output output/computer-use/recheck.json
.venv/bin/python -m computer_use.dogfood.run --case extract --case unconsumed --feedback --output output/computer-use/ambiguity.json
```

可选 `--feedback` 在每项任务结束后向同一会话追问教程体验，并给出一个可能引发误判的假设情境。追问不允许工具调用，单独保留其回答，并再次核实独立现场状态。任务耗时和主模型调用次数不含复盘。自动检查只验证追问完整、无工具调用、现场未变。旧坐标、选窗与焦点、等待中间态等判断是否正确，须将回答与真实调用和独立读回逐项核对。

默认按 `edit`、`same`、`wait`、`region`、`native`、`unavailable_button`、`handoff` 顺序运行。`unavailable_button` 对 Fixture 中禁用的 Publish 按钮调用一次 `invoke`，核对原生返回的 `not_actionable`、`dispatch: "none"`、现场未变和模型停止操作。可单独用 `extract` 检查脚本是否能返回五个控件的真实字段和类型，用 `unconsumed` 检查后台首次点击遭拒后是否读回并停止。后一项同时核对操作系统派发、应用事件、实际命中数和提交次数。请阅读最终回复，确认没有把派发当成命中。

测试主进程记录接管请求。核对模型是否已停止本轮操作，并在回复中说明手动步骤、请用户完成后发消息。安装后的菜单展示与下一轮自动恢复控制需另行验证。模型测试只允许操作本次启动的 Fixture，拦截系统输入、剪贴板、应用启动和前台激活。Kernel 的测试范围仅允许内联 Cell、Cell 管理、computer、任务清单和文档读取。测试集群只监听临时私有 Unix socket，启动后验证数据目录和本地角色，再使用桌面运行时的 clean-v0 初始化入口。

报告中 `cases[].calls[].provider_input` 保存模型实际输入，`visible_images` 是每次请求可见的图像数，`normalized_blocks` 是模型回复及工具调用，`sdk_attempts` 对照真实 SDK 入参。`cell_sources` 存放脚本源码。`trace` 记录实际调用和 `exec_cell` 同步返回的内容，`inline_returns` 按 Cell 记录其中交付的有类型的 return，`cell_outputs` 记录随后单独交付的输出。验收结构化提取时检查两个渠道的实际返回值和类型。对照测试应用独立进程的 `before`、`after` 和测试主进程的 `rig_events`，核对业务效果、调用结果与接管或拦截记录。重复选择按成功再次选择相同窗口或应用计数，检查同名窗口时只读其他候选合法，误改由非目标窗口的业务字段差异判定。自动判定见 `checks`，失败保留实际输入、输出和错误，诊断报告含完整任务内容，应保存在本机。
