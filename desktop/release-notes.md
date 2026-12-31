# Pulsara {{version}}

## 本次更新

- macOS 主会话选择“完全访问”后，Agent 可在这一轮直接通过 Code Mode 选窗、读取界面、截图、操作控件和发送键鼠输入。选窗不会切换焦点。辅助功能和屏幕录制仍由 macOS 授权。Windows 和 Linux 暂不支持桌面操作。
- “桌面控制”菜单和操作时的菜单栏图标显示当前控制权和接管原因。选择“我来接管”可立即停止操作和采集，释放键鼠。处理完后，在主会话发消息开始下一轮，Agent 即可自动恢复控制并重新选窗。
- 原生工具和 Code Mode 都能通过 `write_file` 将已保存的图片导出为文件。导出仍需文件写入权限。
- 修复部分工具结果包含特殊字符时的入库失败，改进任务停止时的输入释放和本地服务的代理处理。

## 下载

{{downloads}}

安装时请选择对应平台的安装包。GitHub 的 Source code 压缩包仅包含源码。

## 安装与升级

更新前请完全退出旧版。应用不会自动迁移不兼容的数据库。若启动页提示数据不兼容，需要保留数据时请退出应用。确认重置会永久删除 Pulsara 数据目录内的设置、凭证、会话、附件和快速开始文件。

在 macOS 15 或更高版本的 Apple Silicon 设备上，打开 DMG，将 Pulsara 拖入“应用程序”，推出 DMG，再启动应用。macOS 包使用 ad-hoc 签名，未使用 Apple Developer ID 分发签名，也未经过 Apple 公证。

详见[安装指南](https://github.com/plumliu/pulsara-agent/blob/v{{version}}/INSTALL.zh-CN.md)和[开发指南](https://github.com/plumliu/pulsara-agent/blob/v{{version}}/DEVELOPMENT.zh-CN.md)。

在 [GitHub Issues](https://github.com/plumliu/pulsara-agent/issues) 反馈时请注明版本、系统和复现步骤，避免附带 API Key 或 OAuth 令牌。
