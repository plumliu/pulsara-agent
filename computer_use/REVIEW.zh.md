# Computer Use 实现与验证

[实现规格](../PULSARA_COMPUTER_USE_IMPLEMENTATION_SPEC.zh.md) · [类型声明](computer.d.ts) · [模型入门](../src/pulsara_agent/bundled_skills/pulsara-code-mode/references/tool-calling/api/computer/start.md)

## 使用边界

主会话选择“完全访问”（`bypass-permissions`）即允许这一轮修改和操作电脑。只有 ROOT 的 `exec_cell` 能直接使用只读全局对象 `computer`。辅助功能和屏幕录制由 macOS 授权。每个 Cell 的 JS 变量独立，已确认的窗口、有效观察和实际按住的键鼠由会话管理。跨 Cell 使用时先返回选窗结果，让模型看到目标。

```js
return (await computer.select("Editor")).content
```

下一次可以直接调用 `computer.observe()`、查找或编辑。“桌面控制”菜单和操作时的菜单栏图标显示控制权和接管原因。“我来接管”立即停止操作和采集，释放键鼠。接管持续到用户发消息开启下一轮。恢复控制后模型须重新选窗。

保存截图可在原生或 Code Mode 的 `write_file` 中指定 `target` 和 `image_target`，使用已保存的同一张图片，独立检查文件权限。

| 责任 | 实现 |
| --- | --- |
| 29 个方法、参数校验、目标与观察的有效性、按实际交付确认树和图片 | [Kernel](../src/pulsara_agent/computer_use/) 和现有 Code Mode |
| 控制权、取消、应用身份、桌面平台与能力发现 | [Electron 主进程](../desktop/src/computer-controller.ts) 和[平台接口](../desktop/src/computer-platform.ts) |
| macOS 原生观察与操作、原路释放输入 | [Swift helper](../desktop/native/computer-use/) 使用 AppKit、辅助功能、ScreenCaptureKit 和 Quartz |

[覆盖表](../PULSARA_COMPUTER_USE_IMPLEMENTATION_SPEC.zh.md#12-覆盖与验收)将 DeepSeek Harness 的 25 项操作映射到同一套 API。Windows 和 Linux 共享调用协议与能力发现，尚无原生驱动。平台取决于运行 Electron 的桌面，后端运行在 WSL 中也遵循这条规则。

## macOS 实机验证

[原生测试台](rig/README.zh.md)使用独立签名的 AppKit 测试应用，通过单独的管道核对窗口、事件和业务字段。17 项常规场景全部通过，应用生命周期和系统输入单独验收。范围涵盖同名窗口、受保护字段、Unicode 选区与输入、截图、定向键鼠、真实指针、拒绝、取消、竞争和用户接管。首次点击被控件拒收时，应用收到按下事件，命中和提交仍为零。

原生记录在本机 `output/computer-use/covered-isolated.json` 和 `macos-system.json`。从 wheel 解压后启动真实 Kernel、Node 和临时数据库的离线记录为 `wheel-offline.json`。另有[任务停止](../tests/test_pr03_user_controls.py)和[按键归属](../tests/test_computer_use_runtime.py)回归覆盖两个时序，旧任务晚到的清理不影响新任务，派发前读到空状态也能清理在途按键。

在 Apple Silicon Mac 上构建并安装了本地签名的 0.3.0。应用和助手均通过签名验证。使用安装包的 Electron 主程序和随包代码启动助手，实测能查询状态、列出按键并关闭会话。安装时对本机数据库单独执行了事务迁移，逐表行数及全部会话历史读回一致。应用本身不提供旧库自动迁移。

剪贴板以独立命名的 NSPasteboard 验证，未改动通用剪贴板。混合缩放多屏、真实锁屏与系统权限撤销、卸载、Developer ID 签名和公证仍需在相应环境验证。测试应用的结果不能保证所有第三方应用都接受后台事件。

## 后台并行操作

在未激活的 AppKit 测试窗口中定向按住和释放按键，另测一次长按。两个采样段内系统 HID 计数分别增加 2,033 和 447，未采集用户输入内容。持有状态和按键配对正确，控制权保持 `agent`，后续定向编辑成功。原始记录在本机 `output/computer-use/background-input.json`。

跨应用覆盖、同应用较大窗口覆盖、同应用同位置同尺寸覆盖均验证了后台截屏、点击、拖放、滚动和控件命中。仅系统指针路线要求落点能从桌面直接命中目标。同应用窗口边界完全重合且无法唯一确认身份时，拒绝定向输入。

DeepSeek Flash high 通过 Code Mode 从 Draft 独立截图分析紫色圆点，只点击一次，读回 Hits 1。AppKit 记录的按下和抬起均位于 Draft 的 (70.5, 369.5)，操作前后 Archive 都完整遮住 Draft，应用未激活。两轮模型记录在本机 `output/computer-use/covered-region.json` 和 `covered-region-final.json`。

## 安装版接管实测

在已安装的 Pulsara 0.3.0 中新建“完全访问”会话，使用本机配置的 DeepSeek Flash high。4 轮共 25 次模型请求、19 次 `computer` 调用，均经 Code Mode。独立测试进程通过辅助功能操作 Pulsara 菜单和测试窗口，直接从测试应用读回业务状态。699 次窗口采样未发现额外窗口或模态表单。记录在本机 `output/computer-use/installed-0.3.0.json`。

- 首次编辑后模型发起接管。测试进程改写标题，聊天只说明已改好并要求继续。下一轮自动恢复，模型重新选窗，读出新标题，仅提交一次。
- 在 30 秒的 `waitFor` 期间选择“我来接管”，等待立即取消并报告用户干预。测试进程再次改写标题。下一轮模型重新选窗，分别读出新标题和上一次的提交结果。没有恢复等待或再次提交。

该轮使用已获辅助功能权限的后台测试窗口，未申请屏幕录制权限，未操作系统剪贴板。

## DeepSeek Flash high

[模型验收](dogfood/README.zh.md)只读加载本地配置，使用独立 PostgreSQL 和工作区。每项均启动真实测试应用，独立读取最终状态。复盘追问禁用工具并检查现场未变化。报告含模型实际输入、回复、Cell 和现场数据，仅保存在本机 `output/computer-use/`。

| 报告 | 任务 | 通过 | ROOT 模型请求 | Cell |
| --- | --- | ---: | ---: | ---: |
| `live-edit`、`live-first` | 7 项基础任务 | 7/7 | 77 | 29 |
| `tutorial` | 基础任务及教程反馈 | 7/7 | 63 | 22 |
| `after` | 基础任务复测 | 7/7 | 65 | 22 |
| `semantics` | 基础任务及情境追问 | 7/7 | 66 | 25 |
| `ambiguity` | 字段提取、首次点击拒收、同名窗口、等待 | 4/4 | 43 | 18 |

合计 9 种任务、32 次执行，均通过现场校验，未发现误改其他窗口或重复提交。请求数不含复盘。另一次模型目录网络预检失败，未启动任务，保留在 `understanding.json`。这些是重复的小样本，不能推断通用任务成功率。

任务完成后，模型在情境追问中仍会混淆树的表示、焦点和派发结果。入门页集中说明三处区别，以下是针对性复测结果。

- `tree:"full"` 提供完整文本。脚本提取字段用 `tree:"nodes"`，读对象分段的 `part.value`。实测正确返回五个字段，保留空值、数值和表情字符。
- 选中 B 窗口不改变键盘焦点。焦点仍在 A 时，`typeText` 会被拒绝，可对 B 的可写控件使用 `setValue`。实测仅 B 发生变化。
- `meta.effect.dispatch` 仅说明派发。点击未命中时，模型核对后停止。异步提交时，只点击一次并等到应用显示最终结果。
