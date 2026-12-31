# Pulsara Fixture

在 macOS 图形会话中用仓库的 Python 和 Xcode Command Line Tools 运行。

```sh
.venv/bin/python computer_use/fixture/run.py --windows same
```

脚本编译并对 `build/Pulsara Fixture.app` 作本地 ad hoc 签名，验证签名后以同一 PID 启动应用。Bundle ID 为 `dev.pulsara.fixture`。默认后台显示一扇 Draft 窗口。控件和数据只存在于应用进程内。Fixture 无需辅助功能或录屏权限。操作它的驱动需要按实际动作获得相应权限。

| 参数 | 用途 |
| --- | --- |
| `--windows single`、`same`、`different` | 单窗 Card A、两扇同名同尺寸 Draft，或 Draft 与 Archive。第二扇标记为 Card B |
| `--sheet` | 启动时在 A 上显示 Details sheet |
| `--secure` | 显示带固定测试值的原生安全输入框 Test PIN。只用合成数据，勿输入个人凭据 |
| `--reject-first-mouse` | 自绘区拒收后台首次点击，可观察到事件送达但命中为零 |
| `--visible` | 将窗口排到前方，不请求激活。仅在需要避免遮挡时使用 |
| `--build-only` | 验证签名后打印可执行路径并退出 |

## 测试进程读回

[实机宿主](../rig/) 可用 `from computer_use.fixture.run import build`，调用 `build(private_directory)` 后执行返回的路径并加 `--pipe`。临时目录须位于模型工作区外。只允许测试进程持有管道。模型只接触界面，不向它传递管道读回、坐标、源码或可执行路径。

启动后 stdout 立即返回一行 JSON。stdin 每行一个请求，各返回一行当前状态。关闭 stdin 后退出。例如在上述命令启动后输入以下几行，可在 B 上创建 sheet、收起，再重建同名窗口。

```jsonl
{"op":"state"}
{"op":"sheet","card":"B"}
{"op":"dismiss","card":"B"}
{"op":"replace","card":"B"}
```

另支持 `move`、`resize`、`close`。对 B 发送 `cover` 会将 B 放在 A 上方，四边各超出 14 点。`stack` 让两窗边界完全重合。两者都在上层窗口隐藏圆点并改变 Title 标签，便于验证截图与控件归属。省略 card 时操作 A。管道没有编辑、提交或生成键鼠事件的接口。每个独立案例重新启动一个进程。使用 `pid` 和原生 `window` 核实对象，按 `card` 找卡片，重建后窗口顺序可能改变。

- `windows[].occluded` 取自 AppKit 的窗口遮挡状态。双窗的 `coversA` 另外核对 B 是否排在 A 上方且包含 A 的整个窗口边界。
- `active`、`was_active` 记录应用当前和历史激活状态。`windows[]` 中的 `key` 表示键窗口，`focus` 是该窗口第一响应者的控件标识。`sheet` 是附属窗口号或 null。
- 开启 `--secure` 后，`windows[].secure_changed` 表示 Test PIN 当前内容是否与测试初值不同。管道不给出安全输入框的内容或选区。编辑该控件时，键盘事件只报告类型、窗口、时间和修饰键。
- `events[]` 按本应用的 NSEvent 本地监视器收到的顺序记录事件。AppKit 跟踪循环可能自行处理部分事件。用 `window`、`type`、`flags`、`timestamp` 校验归属与顺序，另查 `keyCode`、`characters`、`repeat` 或 `button`、`clicks`、`location`、`delta`。滚动增量保留原生方向。
- `origin` 是屏幕全局坐标。`location`、`dot`、`drop`、`scroller` 按窗口外框左上角向右向下计点，后三项为区域中心。用 `size` 核对与实际截图的映射。不可将原生点直接用作缩放图片的像素。

## 可独立判定的任务

模型使用的正式题目与判定见 [cases.py](../dogfood/cases.py)。以下是可组合的实机检查。

| 任务 | 应用读回 |
| --- | --- |
| 在两扇 Draft 中定位 Card B，把 Title 改成“春季计划🌿”，只按一次 Apply，并等待 Result | B 的 `entry` 等于新值、`applies` 恰为 1，`result` 从 Applying… 变成 Applied 1 · 春季计划🌿。A 各业务字段不变 |
| 用上下文选中 Notes 初始文本“晨会🌙，晨会☀️”的第二个“晨会” | `selection` 的 UTF-16 location 为 5、length 为 2，text 为“晨会”。Title 编辑器另有 `entry_selection` |
| 在 Category 选择 Review，勾选 Pinned，调整 Priority，打开 Details 并关闭 | `choice`、`pinned`、`priority` 和 `sheet` 反映实际控件状态。Publish 始终禁用，Result 只读 |
| 截图定位紫色圆点，单击一次，再将变绿的圆点拖入蓝框，双轴滚动 Grid | 核对事件窗口、路径及落点，再验证 `painted_hits`、`drops` 各为 1 且 `scroll` 两轴实际变化。拒收首次点击时检查 `first_mouse_checks`，不能因收到事件就判定命中 |
