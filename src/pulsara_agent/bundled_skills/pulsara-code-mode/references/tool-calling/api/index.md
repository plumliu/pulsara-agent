# Code Mode API reference

Read the tool's inputs and result before writing a call. The declarations are TypeScript for reference; write JavaScript in the Cell. See [shared output and error rules](../results-and-errors.md).

## Desktop applications

In ROOT bypass-permissions Cells use `computer` directly. Start with `return (await computer.select("App Name")).content` for one running window.

- [Select, edit and verify](computer/start.md) — `select`, `observe`, `invoke`, `setValue`, `click`, `typeText`, `pressKey`
- [Discover apps, windows and permissions](computer/windows.md) — `status`, `apps`, `windows`, `launch`, `show`, `activate`
- [Find, wait, inspect pixels and export](computer/search.md) — `find`, `elementAt`, `waitFor`, `pixels`
- [Inspect actions and select text](computer/controls.md) — `actions`, `actionSchema`, `perform`, `selectText`
- [Move, scroll, drag and paste](computer/pointer.md) — `move`, `scroll`, `drag`, `paste`
- [Hold, release and hand control to the user](computer/handoff.md) — `down`, `up`, `releaseAll`, `handoff`
- [Shared types and result fields](computer/types.md)

## agents

- [tools.query_agents](query_agents.md)
- [tools.run_agent](run_agent.md)
- [tools.send_agent_message](send_agent_message.md)
- [tools.stop_agent](stop_agent.md)
- [tools.wait_agent](wait_agent.md)

## decision

- [tools.decide](decide.md)

## files

- [tools.edit_file](edit_file.md)
- [tools.find_files](find_files.md)
- [tools.read_file](read_file.md)
- [tools.search_file_content](search_file_content.md)
- [tools.write_file](write_file.md)

## history

- [tools.read_session_content](read_session_content.md)
- [tools.search_session_content](search_session_content.md)
- [tools.search_sessions](search_sessions.md)

## mcp

- [tools.call_mcp_tool](call_mcp_tool.md)
- [tools.query_capabilities](query_capabilities.md)
- [tools.read_mcp_resource](read_mcp_resource.md)

## media

- [tools.read_transcript](read_transcript.md)
- [tools.read_video_frames](read_video_frames.md)
- [tools.view_image](view_image.md)

## terminal

- [tools.exec_process](exec_process.md)
- [tools.manage_process](manage_process.md)
- [tools.query_processes](query_processes.md)

## web

- [tools.web_fetch](web_fetch.md)
- [tools.web_search](web_search.md)
