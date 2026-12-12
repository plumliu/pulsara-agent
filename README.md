<h1 align="center"><img src="frontend/public/assets/pulsara-icon.png" width="36" height="36" align="top" alt=""> Pulsara</h1>
<p align="center"><strong>Your own team of agents. 🪐</strong></p>

<p align="center">
  <img src="assets/banner.png" alt="Pulsara — persistent sessions, auditable events, semantic memory" width="100%">
</p>
<p align="center">
  <a href="https://github.com/plumliu/pulsara-agent/releases/tag/v0.2.0-alpha.3"><img src="https://img.shields.io/github/v/release/plumliu/pulsara-agent?style=for-the-badge&color=b87b2d" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/Python-3.12%2B-111827?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/Electron-44-47848F?style=for-the-badge&logo=electron&logoColor=white" alt="Electron 44">
  <img src="https://img.shields.io/badge/React-19-149ECA?style=for-the-badge&logo=react&logoColor=white" alt="React 19">
  <img src="https://img.shields.io/badge/PostgreSQL-17-336791?style=for-the-badge&logo=postgresql&logoColor=white" alt="PostgreSQL 17">
</p>
<p align="center">
  <a href="https://github.com/plumliu/pulsara-agent/releases/tag/v0.2.0-alpha.3">Download</a> &nbsp; | &nbsp;
  <a href="#demo">Watch the demo</a> &nbsp; | &nbsp;
  <a href="INSTALL.md">Installation</a> &nbsp; | &nbsp;
  <a href="README.zh-CN.md">简体中文</a>
</p>

## Demo

https://github.com/user-attachments/assets/f78ec29d-f18f-4f9a-b98d-4ce3638ed35f

<table>
  <tr>
    <td width="50%" align="center"><strong>“Compare the errors of three methods across different sample sizes, and give me the Python plotting script.” 📊</strong></td>
    <td width="50%" align="center"><strong>“Design a knowledge base system, sketch its architecture, and outline each component's responsibilities.” 🏗️</strong></td>
  </tr>
  <tr>
    <td><a href="assets/demo-img/research-chart-with-source.png"><img src="assets/demo-img/research-chart-with-source.png" width="100%" alt="A research chart and its Python source side by side"></a></td>
    <td><a href="assets/demo-img/architecture-diagram-and-notes.png"><img src="assets/demo-img/architecture-diagram-and-notes.png" width="100%" alt="An architecture diagram beside its component responsibilities"></a></td>
  </tr>
  <tr>
    <td width="50%" align="center"><strong>“Draw a coffee journey infographic from origin to cup, covering growing, processing, roasting, grinding, and brewing.” ☕️</strong></td>
    <td width="50%" align="center"><strong>“Help me plan a portfolio website, with requirements and a sitemap.” 🗺️</strong></td>
  </tr>
  <tr>
    <td><a href="assets/demo-img/coffee-journey-svg.png"><img src="assets/demo-img/coffee-journey-svg.png" width="100%" alt="An SVG diagram of coffee growing through brewing"></a></td>
    <td><a href="assets/demo-img/project-plan-and-sitemap.png"><img src="assets/demo-img/project-plan-and-sitemap.png" width="100%" alt="Portfolio website requirements and sitemap"></a></td>
  </tr>
</table>

## Remember, you have a whole team

Have one agent investigate, another compare approaches, and bring in an independent reviewer. Pulsara lets you match models to tasks, and each subagent has its own context. Open Agents & Cells to inspect an agent's conversation, work, or running code.

A solid investigation is worth using again. Continue working with an existing agent, or start a new agent with inherited history. Implementation and review can start with the same findings and reach their own conclusions.

> Track down this bug and compare two fixes. Once we pick one, implement it, ask another agent to review it independently, and run the relevant tests.

## Add new requests anytime

Expand tool calls, background commands, and subagent progress to see what is happening. If a new idea comes to you, pass it to Pulsara right away.

Select part of a reply and annotate it directly. It beats repeatedly explaining which file you meant.

Skills and MCP prompts share the `/` menu. Select an MCP prompt, fill its parameters, preview the result, and insert it into your draft before sending.

Pulsara searches tools on your connected MCP servers by keyword. With an Embedding connection configured, semantic matches are included, so a request can find the right tool without using the tool's exact wording. Tool vectors are cached locally and reused across restarts.

New sessions can get a title from your first message. You can enable input suggestions in Settings → General → Conversation to see a follow-up question in the empty composer after an answer finishes. Suggestions stay in memory and clear when you send the next message.

## Pulsara keeps up as the work grows

Long commands can run in the background while agents move on to other work. Context compaction makes room as the conversation grows, and saved sessions keep a record for your next visit.

Pulsara also takes the cost of long conversations seriously. Stable prompt prefixes let compatible model services reuse input they have already processed. Cache hits can reduce costs and waiting time.

Save preferences, project constraints, and decisions in memory for later tasks to retrieve. You can inspect, edit, or delete them on the memory page. History search for recall is optional and defaults to off in Settings → Memory retrieval.

## Review local video and audio in a source build

Ask the main agent to open a local clip, find a particular screen or action, and leave a note at its timestamp. It can inspect a sparse overview, read clearer frames or replay a short sequence as ordered images. The sidebar plays the original file and shows time-stamped notes.

For spoken material, Pulsara reads embedded text subtitles first. In Settings, configure the optional speech transcription endpoint, model ID and API key to transcribe uncached audio. Transcription and connection tests upload audio and may incur charges. Each read can add up to three minutes of new transcription. Previously recognized ranges remain available across sessions.

## Install it and get to work

[Download Pulsara 0.2.0-alpha.3](https://github.com/plumliu/pulsara-agent/releases/tag/v0.2.0-alpha.3)

| Operating system | Quick download |
| --- | --- |
| macOS 15+ (Apple Silicon) | [Download DMG 🚀](https://github.com/plumliu/pulsara-agent/releases/download/v0.2.0-alpha.3/Pulsara-0.2.0-alpha.3-macos-arm64.dmg) |

This release provides the macOS Apple Silicon DMG. For Windows + WSL and Ubuntu source builds, see the [development guide](DEVELOPMENT.md).

1. Open the DMG, drag Pulsara into Applications, eject the DMG, and open the app.
2. Add a model connection in Settings. Choose the provider, model, and API protocol, then follow the prompts for authentication or custom settings.
3. Start a quick session and drop in files, or open a project directory. Give it the job.

This is a desktop preview. Earlier data is not automatically migrated; if it is incompatible, the startup page offers a full local reset. Read the [installation notes](INSTALL.md) before upgrading. The app also includes a `pulsara` command-line entry if you prefer a terminal.

## Get started in 30 seconds and hand off the busywork

Share what you made and how it went in [Issues](https://github.com/plumliu/pulsara-agent/issues). Feature requests and bug reports are welcome, too. To help build Pulsara, see the [development guide](DEVELOPMENT.md) and [pull requests](https://github.com/plumliu/pulsara-agent/pulls).

If Pulsara helps you, give it a star.
