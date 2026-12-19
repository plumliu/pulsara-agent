<h1 align="center">
  <img src="assets/banner.png" alt="Pulsara" width="100%">
</h1>

<p align="center">
  <strong>Your own team of agents.</strong><br>
  Open a project on your desktop, give AI agents different jobs, and review their work right beside the conversation.
</p>

<p align="center">
  <a href="https://github.com/plumliu/pulsara-agent/releases/tag/v0.2.0-alpha.3"><strong>Download</strong></a> ·
  <a href="INSTALL.md">Install</a> ·
  <a href="#from-sketch-to-saturn">Demo</a> ·
  <a href="README.zh-CN.md">简体中文</a>
</p>

## From sketch to Saturn

In this animation, three agents turn a pencil sketch into a website where you can spin Saturn. One follow-up request turns the rings from icy blue to sunset gold.

[![Play the Pulsara walkthrough, from a sketch and tool calls on the left to an interactive Saturn website on the right](assets/demo-preview.jpg)](assets/Pulsara-demo.mp4?raw=true)

<p align="center">
  <sub><a href="assets/Pulsara-demo.mp4">Orbit</a> · 45 s · 1080p60 · Chinese captions</sub>
</p>

## Try it in the workbench

These screenshots use sample conversations in a current source build. Select any image to see it at full size.

### Build a website from a photo

> Use this photo for a travel homepage and include a three-day itinerary.

Drop the photo into the chat. Expand the steps to see the model’s reasoning summary, the image it opened, and the file it created. Open `Lofoten.html` in the sidebar to try the page or read its source. Ask for a mobile layout in the same thread.

[![The chat shows a photo attachment, a reasoning summary and two tool calls beside a preview of a Lofoten travel site](assets/demo-img/web-preview.png)](assets/demo-img/web-preview.png)

### Run two tasks in parallel, then bring in a reviewer

> Turn my Saturn sketch into an interactive page. Have design and development work in parallel, then ask a third agent to review the result.

Open the Code Mode script from the tool call and switch to the workflow graph. Two paths lead to the reviewer. Select a node to read the conversation behind that task. Each subagent has its own context, and you can choose a different model for each job.

[![The sidebar has tabs for script source, subagents and a workflow graph. Design and interaction are complete, and independent review is running](assets/demo-img/agent-workflow.png)](assets/demo-img/agent-workflow.png)

### Check a plot against the code that produced it

> Compare integration error across three sampling methods. Give me the chart and the Python script that draws it.

The reply shows the formula and the calculation. Switch between `convergence.py` and `convergence.png` in the sidebar to compare the script with the curves. Expand the command in the conversation to see how to reproduce the plot and check the output.

[![The root mean square error calculation in Python appears beside a chart comparing Monte Carlo, stratified and Sobol sampling](assets/demo-img/research-chart-with-source.png)](assets/demo-img/research-chart-with-source.png)

### Jump from a note to a video frame

> Mark the moments when the script, the workflow graph and sunset mode appear.

The main agent can scan a video overview and inspect a short sequence of frames in order. Click a note on the sidebar timeline to revisit that part of the original clip. Select “sunset mode” in the reply and ask which frame would make a good cover.

[![The demo is paused on the sunset scene with three notes on the timeline. The user quotes the reply to ask for a cover frame](assets/demo-img/video-annotations.png)](assets/demo-img/video-annotations.png)

For speech in local video and audio files, Pulsara checks embedded text subtitles first and reuses cached transcripts. To transcribe new material, add a transcription endpoint, model ID and API key in Settings. **Transcription and connection tests upload audio and may incur charges.**

## Install and get started

[Download Pulsara 0.2.0-alpha.3 for macOS](https://github.com/plumliu/pulsara-agent/releases/download/v0.2.0-alpha.3/Pulsara-0.2.0-alpha.3-macos-arm64.dmg) · macOS 15 or later · Apple Silicon

1. Open the DMG, drag Pulsara into Applications, eject the DMG, then launch the app.
2. Go to Settings → Model connections → Add connection. Choose a provider, model and API protocol, then follow the authentication prompts.
3. Drop files into a quick session or open a project folder. Describe what you need and which files the agents may change.

This is a desktop preview. Back up important data and read the [installation notes](INSTALL.md) before upgrading. Earlier data does not migrate automatically, and incompatible data may require a local reset. The app also includes a `pulsara` command-line entry.

This release ships only the macOS DMG. For the audio and video features shown above, or to run on Windows with WSL or Ubuntu, follow the [source build guide](DEVELOPMENT.md).

## Pick up where you left off

- **Reuse an investigation.** Continue with an existing subagent or let a new one inherit the conversation to try a second approach. Long commands can run in the background. Reopen a saved session to review its history.
- **Schedule recurring work.** Pick a session in Scheduled tasks, enter “Summarize this week’s project progress,” and set it to run every Friday. Use Run once to try it immediately.
- **Manage long conversations.** Context compaction makes room for more work. Pulsara keeps prompt prefixes stable so compatible providers can reuse cached input, which can reduce cost and latency.
- **Bring your own tools.** Type `/` to choose a Skill or an MCP prompt. Fill in the parameters and preview the prompt before adding it to your draft. MCP tool search supports keywords by default. An Embedding connection adds semantic search with locally cached tool vectors.
- **Choose what to remember.** Inspect, edit or delete preferences and project decisions on the Memory page. History search is off by default under Settings → Memory retrieval. To see suggested follow-up questions, enable input suggestions under Settings → General → Conversation.

## Contribute

Share your work, report a bug or request a feature in [Issues](https://github.com/plumliu/pulsara-agent/issues). To contribute code, read the [development guide](DEVELOPMENT.md) and browse [open pull requests](https://github.com/plumliu/pulsara-agent/pulls).
