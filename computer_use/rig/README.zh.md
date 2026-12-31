# macOS 原生验收

在已解锁的 macOS 图形桌面上运行。准备仓库的 `.venv` 与 `desktop/node_modules`。下面的命令只对仓库内开发依赖 Electron.app 做临时签名。原生 helper 会在启动时验证父进程的签名标识和路径。系统要求的辅助功能和截屏权限需用户本人决定，测试不申请系统授权。

```sh
cd desktop
npm run prepare:computer
npm run build
cd ..
node --test computer_use/rig/policy.test.cjs
.venv/bin/python -m computer_use.rig --case inspect --output /tmp/pulsara-inspect.json
.venv/bin/python -m computer_use.rig --output /tmp/pulsara-driver.json
```

`--case` 可重复传入。省略时执行所有常规用例。每项都启动新编译的签名 Pulsara Fixture 和无窗口的 Electron 主进程。测试脚本通过生产 DesktopComputerHost、ComputerTransport、ComputerController 和随包 helper 派发。Fixture 自己的管道提供业务状态和事件记录，测试结束关闭两条管道并回收临时目录。报告保留请求、原始响应、测试主进程的事件（`rig_events`）、独立读回、耗时和失败堆栈。请使用独立输出文件保存每次验收。同一路径的两个原生助手同时截屏时，macOS 的 replayd 可能反复断连。分开运行测试台与模型验收。

连接后控制权默认为 `agent`，测试主进程可直接发送首个请求。`handoff` 和 `held_handoff` 检查接管后控制权变为 `user`、本轮后续采集被阻止和已按下的输入得到释放。无窗口测试主进程记录接管请求，`handoff` 还验证新用户轮次通知使桌面恢复可用。安装版菜单及聊天触发的恢复见[实测记录](../REVIEW.zh.md)。

测试台按 PID、进程起始时间、真实路径和文件身份限制操作对象。`fixture_scope` 检查错误的进程起始时间会在派发前被拦截，随后仍能读取原窗口。常规用例禁止启动、激活、系统输入、剪贴板和系统菜单展开。模型任务不开放键盘快捷键，驱动用例仅用限定的定向按键。截屏点击和拖动用例会临时在前方显示测试窗口，不请求激活。

`covered`、`sibling`、`stacked` 分别由另一进程、同进程较大窗口、同进程同位置同大小窗口盖住目标。核对目标截图、像素点击、拖放、滚动、`elementAt` 和按控件点击。目标应保持后台，被遮挡的窗口命中一次、拖放一次，遮挡窗口不接收操作。`windows` 另测同名同位置同尺寸且归属不明时拒绝派发。

显式传入 `--case lifecycle` 才会测试本次临时安装的启动和该测试窗口的显示、恢复与激活。它会短暂改变前台，验证新实例与原应用的独立进程读回，再由原测试进程关闭同一路径下的测试副本。

显式传入 `--case system_input` 会激活 Fixture，向已核验焦点的测试输入框发送系统左方向键，把真实指针移动到圆点，再用定向方式跨 Cell 按下和释放鼠标左键。请在桌面空闲时运行。测试应用退出时，若检测不到用户移动且指针仍在圆点上，会尝试恢复原指针位置。默认测试和模型任务均不能使用这条路线。所有测试均禁止访问系统剪贴板。
