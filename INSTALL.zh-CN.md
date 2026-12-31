# 安装 Pulsara

[English](INSTALL.md) · [从源码构建](DEVELOPMENT.zh-CN.md)

## 下载

在[发布页](https://github.com/plumliu/pulsara-agent/releases)选择适用于 macOS 15 或更高版本、Apple Silicon 的 DMG。安装包版本以发布页为准。要构建当前源码（0.3.0）、Windows + WSL 或 Ubuntu 版本，请参阅[开发指南](DEVELOPMENT.zh-CN.md)。

## macOS

1. 打开 DMG，将 Pulsara 拖入“应用程序”。
2. 推出 DMG，从“应用程序”打开 Pulsara。
3. 若被系统拦截，确认下载来源后，进入“系统设置 → 隐私与安全性 → 仍要打开”。此预览版使用覆盖应用与随包资源的 ad-hoc 签名，没有 Apple Developer ID 分发签名，也未经过 Apple 公证；ad-hoc 签名有效不代表 Gatekeeper 会自动信任。[Apple 说明](https://support.apple.com/zh-cn/102445)

若系统提示应用已损坏，请重新下载当前 DMG。若仍失败，请在反馈中附上 `codesign --verify --deep --strict --verbose=2 /Applications/Pulsara.app` 的输出。

桌面、文稿等目录由 macOS 单独授权，可在“系统设置 → 隐私与安全性 → 文件与文件夹”中按需要开启。[Apple 文件授权说明](https://support.apple.com/guide/mac-help/mchld5a35146/mac)。重新签名后，既有“完全磁盘访问”授权可能与新程序不匹配；若系统日志报告签名要求不匹配，需由用户移除旧条目、重新添加当前 Pulsara。“完全磁盘访问”允许访问整盘，请按实际需要选择授权范围。

### 在 macOS 上使用桌面控制

主会话选择“完全访问”即允许 Agent 在这一轮通过 Code Mode 修改文件和操作电脑。首次进入工作台时可跳过系统权限引导。随时可在「设置 → 通用 → 系统权限」检查和申请辅助功能（操作控件、键鼠）与屏幕录制（截取目标窗口）。界面文字、截图和输入可能进入本地记录和模型上下文。

在 macOS「系统设置 → 隐私与安全」中启用 Pulsara。若列表中没有它，可用加号添加「应用程序」中的 Pulsara。返回工作台会重新检查。若系统要求退出，请保存工作后完整退出并重开 Pulsara。文件夹访问由系统单独管理。

从“桌面控制”菜单或操作时的菜单栏图标可查看谁在控制桌面及接管原因。选择“我来接管”会立即停止操作和采集，释放 Agent 按住的键和鼠标按钮。若菜单提示输入释放未确认，请先检查键鼠状态。处理完后，在主会话发消息开始下一轮，Agent 会自动恢复控制，并在继续操作前重新选窗。

## Windows + WSL2

以下步骤适用于从源码构建的 Windows 安装包。

1. 尚未安装时，先按 [Microsoft 说明](https://learn.microsoft.com/zh-cn/windows/wsl/install)安装 WSL2 和 Ubuntu。按提示重启，首次打开 Ubuntu 并完成 Linux 用户创建。
2. 运行 EXE 安装包，再从开始菜单打开 Pulsara。安装包尚未签名，Windows 可能提示未知发布者。
3. 首次启动时，选择已有的 WSL2 Ubuntu 并连接。Pulsara 使用默认非 root 用户，安装随包 Linux 应用资源，保留 interop、自动挂载和发行版中的其他工作。

工程目录从 Linux 用户家目录下选择。“浏览…”也可以打开定位到该家目录的 Windows 目录窗口；Windows 磁盘和 Linux 家目录之外的路径不能作为工程目录。Windows 附件可通过选择文件或拖放导入输入框。

## 配置模型

在设置中添加模型连接，再创建快速开始会话或打开工程目录。应用自带 Python、PostgreSQL、Chromium 和搜索工具，无需另装 uv、Docker 或数据库。

MCP 工具搜索开箱即用，默认按 BM25 匹配关键词。在“设置 → 记忆检索 → 语义检索”配好 Embedding 连接后，Pulsara 会将搜索词、可见工具的公开名称和描述发送到该端点做语义搜索，并把工具向量存在本地数据库。输入框建议和历史会话检索默认关闭，可分别在“设置 → 通用”和“设置 → 记忆检索”中开启。

## 数据与更新

| 数据 | 位置 |
| --- | --- |
| 配置、会话与数据库 | `~/.pulsara`，或配置的 `PULSARA_HOME` |
| 快速开始目录 | `<Pulsara 家目录>/workspaces/quick-*` |
| Windows 应用的 Linux 资源 | 所选 WSL 用户的 `~/.local/share/pulsara/runtime/<版本>` |

Windows 版的上述数据路径均属于 Linux 用户。Windows 应用数据目录保存宿主设置和日志；在 Windows 中设置 `PULSARA_HOME` 不会切换 Linux 数据目录。

更新前请完全退出 Pulsara；只关闭窗口仍会在后台运行。macOS 替换“应用程序”中的旧应用，Windows 运行新版安装包。升级安装时，任务或数据库维护尚未结束，安装器会拒绝继续。

**应用不会自动迁移不兼容的数据库。** 需要保留数据时请先退出应用，避免确认重置。

Windows 卸载器只有两个选项，两者都会删除应用和 WSL 运行资源：

- **保留个人数据**（默认）：保留配置、会话和文件。
- **彻底卸载**：同时删除配置、会话、数据库和快速开始文件。

Ubuntu 和 Pulsara 数据目录之外的工程文件会保留。显式卸载会先请求 Pulsara 正常退出；不响应时结束已确认归属的应用进程，停止专用数据库后再清理。卸载可能中断未完成工作，不会终止整个 WSL 发行版。无法确认进程已退出或清理失败时，卸载会停止并显示错误，可处理后重试。

**升级遇到本地数据不兼容：**启动页会显示“本地数据与当前版本不兼容”。勾选按钮上方的永久删除确认框，再点击“重置并重新开始”。应用停止专用数据库后清空当前 Pulsara 数据，创建新版数据库并重新进入工作台；不迁移旧数据。模型连接、API Key、授权信息、会话、记忆、技能/插件配置、附件及数据目录内的快速开始文件都会删除，需重新配置模型；数据目录外的项目文件保留。请在确认前自行保存需要保留的文件。普通网络、权限或数据库占用错误不会提供此重置入口。

开发版与安装版默认共用数据目录，打开另一份前先退出当前应用。当前采用手动更新。

## 命令行

macOS 首次启动注册 `~/.local/bin/pulsara`，原生 Ubuntu deb 管理 `/usr/bin/pulsara`。在“设置 → 本地服务 → 命令行入口”查看入口；已有同名命令不会自动覆盖，PATH 也不会自动修改。

Windows 版请在 WSL 终端使用设置页显示的命令路径；桌面窗口从 Windows 启动。

```sh
pulsara --version
pulsara --help
```

反馈问题时，请提供系统、版本与复现步骤：[GitHub Issues](https://github.com/plumliu/pulsara-agent/issues)。不要附带 API Key 或 OAuth 令牌。
