<h1 align="center">
  <img src="assets/banner.png" alt="Pulsara" width="100%">
</h1>

<p align="center">
  <strong>你自己的 Agent 团队。</strong><br>
  在桌面上打开项目，让 Agent 分工协作。你可以随时补充要求，在侧栏查看成果。
</p>

<p align="center">
  <a href="https://github.com/plumliu/pulsara-agent/releases/tag/v0.2.0-alpha.4"><strong>下载桌面版</strong></a> ·
  <a href="INSTALL.zh-CN.md">安装说明</a> ·
  <a href="#从草图到会转动的土星">演示</a> ·
  <a href="README.md">English</a>
</p>

## 从草图到会转动的土星

三个子代理把草图做成交互网页。再说一句「加个日落模式」，星环从冷蓝变成暖金。

[![播放 Pulsara 功能演示，左侧是土星草图和工具调用，右侧是可以拖动的土星网页](assets/demo-preview.jpg)](assets/Pulsara-demo.mp4?raw=true)

<p align="center">
  <sub><a href="assets/Pulsara-demo.mp4">《环行》演示动画</a> · 45 秒 · 1080p60 · 可选中文字幕</sub>
</p>

## 在工作台里试试

以下截图使用示例会话。点击可查看原图。

### 用一张照片做旅行网页

> 用这张图做旅行首页，附三日路线。

把照片拖进对话，展开「处理过程」查看思考摘要和工具调用。点开 `Lofoten.html`，在侧栏试用网页，也可以切换到源码。想调整手机上的布局，直接在对话里补充要求。

[![对话里展开了思考摘要、查看图片和写入文件，旁边是以峡湾照片为封面的罗弗敦旅行网页](assets/demo-img/web-preview.png)](assets/demo-img/web-preview.png)

### 让设计和开发并行，再独立审阅

> 把土星草图做成交互网页。让设计和开发同时开工，等两边完成后再请第三个子代理审阅。

点击「运行脚本」打开 Code Mode 的脚本源码，再切换到工作流图。图上两条线汇入「独立审阅」，点开节点还能查看对应子代理的对话。每个子代理有自己的上下文，可以按任务选用不同模型。

[![脚本源码、子代理和工作流图并列打开，视觉设计和交互开发已完成，独立审阅正在进行](assets/demo-img/agent-workflow.png)](assets/demo-img/agent-workflow.png)

### 把图和计算过程放在一起

> 画出三种采样方法的积分误差曲线，把绘图的 Python 脚本也给我。

对话里能看到公式和关键代码。右侧同时打开 `convergence.py` 和 `convergence.png`，切换标签就能对照脚本和曲线。要复现实验，可以展开「运行命令」查看执行的命令和输出。

[![左侧是均方根误差公式和 Python 代码，右侧是普通蒙特卡洛、分层采样和 Sobol 采样的误差曲线](assets/demo-img/research-chart-with-source.png)](assets/demo-img/research-chart-with-source.png)

### 给视频加批注，按时间回看

> 帮我标出脚本、协作图和日落模式出现的时间。

主 Agent 可以先看视频概览，再按时间顺序查看一小段连续画面。点击侧栏时间轴上的批注就能回看原片。选中回复里的「日落模式」，还可以直接追问「这里哪一帧适合做封面？」

[![Pulsara 播放演示片的日落镜头，时间轴下列出三条批注，对话里用户引用回复追问封面选帧](assets/demo-img/video-annotations.png)](assets/demo-img/video-annotations.png)

读取本地音视频的讲话内容时，Pulsara 优先使用内嵌文字字幕，再用已有转写补充。需要识别新片段时，可在设置中填写转写服务地址、模型 ID 和 API 密钥。**转写和连接测试都会上传音频，并可能产生费用。**

## 安装和开始使用

[下载 Pulsara 0.2.0-alpha.4 的 macOS 安装包](https://github.com/plumliu/pulsara-agent/releases/download/v0.2.0-alpha.4/Pulsara-0.2.0-alpha.4-macos-arm64.dmg) · macOS 15 或更高版本 · Apple Silicon

**从 alpha.3 或更早的发布版升级前，请先备份。** 新版需要重置旧版数据库，会永久删除本地配置、会话、附件和数据目录内的快速开始文件。详情见[安装说明](INSTALL.zh-CN.md)。

1. 打开 DMG，把 Pulsara 拖到「应用程序」，推出 DMG 后启动应用。
2. 进入「设置 → 模型连接 → 添加连接」，选择提供方、模型和 API 协议，按提示完成认证。
3. 选择「快速开始」并拖入文件，或从目录打开项目。告诉 Pulsara 你想得到什么、哪些文件可以改。

此桌面预览版仅提供 macOS DMG，内含 `pulsara` 命令行工具。在 Windows + WSL 或 Ubuntu 上运行请参阅[开发指南](DEVELOPMENT.zh-CN.md)。

## 继续手头的工作

- **接着上次的调查做。** 可以继续使用已有子代理，或让新子代理继承已有对话，分别尝试两种方案。耗时命令能在后台运行，关掉窗口后还能从会话列表找回记录。
- **安排重复工作。** 在「定时任务」里选好会话，写下「整理本周项目进展」，设置为每周五运行。也可以点「运行一次」先看看效果。
- **管理长对话。** 上下文压缩可以为后续任务腾出空间。Pulsara 会保持提示词前缀稳定，支持缓存的模型服务命中后可以减少输入费用和等待时间。
- **复用工具和提示词。** 输入 `/` 选择 Skill 或 MCP Prompt。MCP Prompt 支持先填参数、预览，再插入草稿。工具搜索默认按关键词匹配，配置 Embedding 后也能按语义查找，工具向量缓存在本地。
- **决定记住什么。** 在「记忆」页查看、修改或删除偏好和项目决策。「设置 → 记忆检索」里的历史会话检索默认关闭。需要回复后的追问建议，可以在「设置 → 通用 → 会话」开启「输入框建议」。

## 参与项目

欢迎在 [Issues](https://github.com/plumliu/pulsara-agent/issues) 分享作品、报告问题或提出需求。想贡献代码，可以先读[开发指南](DEVELOPMENT.zh-CN.md)，再看[正在评审的代码](https://github.com/plumliu/pulsara-agent/pulls)。
