<h1 align="center"><img src="frontend/public/assets/pulsara-icon.png" width="36" height="36" align="top" alt=""> Pulsara</h1>
<p align="center"><strong>你自己的 Agent 团队。🪐</strong></p>

<p align="center">
  <img src="assets/banner.png" alt="Pulsara — 持久会话、可审阅的工作记录、语义记忆" width="100%">
</p>
<p align="center">
  <a href="https://github.com/plumliu/pulsara-agent/releases/tag/v0.2.0-alpha.3"><img src="https://img.shields.io/github/v/release/plumliu/pulsara-agent?style=for-the-badge&color=b87b2d" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/Python-3.12%2B-111827?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/Electron-44-47848F?style=for-the-badge&logo=electron&logoColor=white" alt="Electron 44">
  <img src="https://img.shields.io/badge/React-19-149ECA?style=for-the-badge&logo=react&logoColor=white" alt="React 19">
  <img src="https://img.shields.io/badge/PostgreSQL-17-336791?style=for-the-badge&logo=postgresql&logoColor=white" alt="PostgreSQL 17">
</p>
<p align="center">
  <a href="https://github.com/plumliu/pulsara-agent/releases/tag/v0.2.0-alpha.3">下载桌面版</a> &nbsp; | &nbsp;
  <a href="#demo">观看演示</a> &nbsp; | &nbsp;
  <a href="INSTALL.zh-CN.md">安装说明</a> &nbsp; | &nbsp;
  <a href="README.md">English</a>
</p>

## Demo

https://github.com/user-attachments/assets/f78ec29d-f18f-4f9a-b98d-4ce3638ed35f

<table>
  <tr>
    <td width="50%" align="center"><strong>“比较三种方法在不同样本下的误差，给我 Python 绘图脚本。” 📊</strong></td>
    <td width="50%" align="center"><strong>“设计一个知识库系统，画个架构图并整理下组件职责给我。” 🏗️</strong></td>
  </tr>
  <tr>
    <td><a href="assets/demo-img/research-chart-with-source.png"><img src="assets/demo-img/research-chart-with-source.png" width="100%" alt="科研图表与 Python 源码并排展示"></a></td>
    <td><a href="assets/demo-img/architecture-diagram-and-notes.png"><img src="assets/demo-img/architecture-diagram-and-notes.png" width="100%" alt="架构图与组件职责文档并排展示"></a></td>
  </tr>
  <tr>
    <td width="50%" align="center"><strong>“画一张‘咖啡从产地到杯子’的流程信息图，包含种植、处理、烘焙、研磨和萃取。” ☕️</strong></td>
    <td width="50%" align="center"><strong>“帮我规划作品集网站，整理需求和站点地图。” 🗺️</strong></td>
  </tr>
  <tr>
    <td><a href="assets/demo-img/coffee-journey-svg.png"><img src="assets/demo-img/coffee-journey-svg.png" width="100%" alt="咖啡从种植到萃取的 SVG 流程图"></a></td>
    <td><a href="assets/demo-img/project-plan-and-sitemap.png"><img src="assets/demo-img/project-plan-and-sitemap.png" width="100%" alt="作品集网站需求与站点地图"></a></td>
  </tr>
</table>

## 别忘了你有一整支团队

让一个 Agent 追查问题，另一个比较方案，再安排独立审阅。Pulsara 可以按任务搭配模型，每个 Subagent 都有自己的上下文；在代理与 Cell 面板中，可以查看代理对话、工作进展和运行中的代码。

一份扎实的调查还可以接着用。继续与已有代理协作，或创建继承历史的新代理，让实现与审阅从同一份发现出发，各自判断。

> 追一下这个 Bug，比较两种修法。选定后帮我改好，让另一个 Agent 独立审阅，再跑相关测试。

## 随时都能提需求

工具调用、后台命令和子代理进度都能展开看。临时想起一个新想法，就能把那条消息及时告诉 Pulsara。

你也能选中回复针对它做批注，比反复讲“刚才那个文件”省心多了。

Skill 和 MCP Prompt 共用 `/` 菜单。选中 MCP Prompt 后，填写参数、查看预览，再插入草稿并发送。

Pulsara 可以按关键词查找已连接的 MCP 工具。配置 Embedding 后也会匹配语义相近的工具，换一种说法也可能找到对应接口。工具向量缓存在本机，重启后可以复用。

## 工作再繁杂 Pulsara 也跟得上

新会话会尝试根据第一份用户输入生成标题。在“设置 → 通用 → 会话”开启输入框建议后，回答结束时，空输入框可能显示一句追问建议。建议只缓存在内存中，发送下一条消息时清除。

耗时命令可以放到后台，Agent 继续推进别的工作。对话变长后可以压缩上下文，保存的会话让你下次回来仍有记录可查。

Pulsara 也认真对待长上下文的开销。稳定的提示词前缀让支持缓存的模型服务复用已经处理过的输入，命中时能省下费用、缩短等待。

你的偏好、项目约束和已有决策可以存进记忆，留给后续任务检索。在记忆页里能直接查看、修改或删除。“设置 → 记忆检索”里的“检索历史会话”默认关闭，可以按需开启。

## 在源码构建中审看本地音视频

可以让主模型查看本地视频，找到指定界面或动作，在对应时间段留下批注。模型能先看稀疏概览，再取清晰帧或按时间顺序回看短片段。侧栏可播放原文件，并按时间展示批注。

读取讲话内容时优先使用内嵌文字字幕。需要转写时，在设置中填写独立的转写请求地址、模型 ID 和 API key。转写和连接测试会上传音频并可能计费。每次读取最多新增三分钟有效范围的识别；其他会话仍可复用已有转写块。

## 装好就能开工

[下载 Pulsara 0.2.0-alpha.3](https://github.com/plumliu/pulsara-agent/releases/tag/v0.2.0-alpha.3)

| 操作系统 | 快捷通道 |
| --- | --- |
| macOS 15+ (Apple Silicon) | [下载 DMG 🚀](https://github.com/plumliu/pulsara-agent/releases/download/v0.2.0-alpha.3/Pulsara-0.2.0-alpha.3-macos-arm64.dmg) |

本版仅提供 macOS Apple Silicon DMG。Windows + WSL 和 Ubuntu 的源码构建方式见[开发指南](DEVELOPMENT.zh-CN.md)。

1. 打开 DMG，将 Pulsara 拖入“应用程序”，推出 DMG，再打开应用。
2. 在“设置 → 模型连接”中点击“添加连接”，选择提供方、模型和 API 协议，再填写认证信息。
3. 开一个快速开始会话，拖进文件，或者直接打开项目目录。把任务交给它。

当前是桌面预览版。旧数据不会自动迁移；如遇不兼容，可在启动页重置本地数据。升级前请阅读[安装说明](INSTALL.zh-CN.md)。偏爱终端的话，应用也带了 `pulsara` 命令行入口。

## 30 秒上手，把脏活累活交出去

欢迎把作品和使用体验带到 [Issues](https://github.com/plumliu/pulsara-agent/issues)，也欢迎提需求、报 Bug。想一起做 Pulsara，可以看[开发指南](DEVELOPMENT.zh-CN.md)和 [Pull requests](https://github.com/plumliu/pulsara-agent/pulls)。

如果它对你有帮助，给 Pulsara 点个 Star吧。
