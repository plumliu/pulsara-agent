"""Offline smoke test of the actual Host, Cell VM, scope restrictions and SQL evidence."""

from __future__ import annotations

import json
from unittest.mock import patch

from pulsara_agent.identity import random_id
from pulsara_agent.llm.adapters.openai.chat_completions import (
    OpenAIChatCompletionsTransport,
)

from computer_use.dogfood.isolation import SKILL_DIRS

CODE = """
try { await tools.exec_process({command:"echo unexpected"}); }
catch (error) { console.log({code:error.code,message:error.message}); }
const skills = await Promise.all(SKILL_PATHS.map(path => tools.read_file({target:{kind:"PATH",path}})));
const status = await computer.status();
try { await computer.select("Pulsara Fixture"); }
catch (error) {
  return {skills:skills.map(s => s.meta.status), connected:status.meta.connected,
          code:error.code, message:error.message};
}
throw new Error("Unexpected desktop access without a host");
""".replace("SKILL_PATHS", json.dumps([str(d / "SKILL.md") for d in SKILL_DIRS]))


def offline_provider():
    original = OpenAIChatCompletionsTransport.stream
    launched = False

    async def stream(adapter, *, call, context):
        nonlocal launched
        if launched or call.fact.purpose.value != "agent_model_loop":
            delta, finish = {"content": "Offline smoke"}, "stop"
        else:
            launched = True
            delta = {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": random_id("call"),
                        "type": "function",
                        "function": {
                            "name": "exec_cell",
                            # Exercise the two typed late records inspected by check_run.
                            "arguments": json.dumps({"code": CODE, "yield_time_ms": 0}),
                        },
                    }
                ]
            }
            finish = "tool_calls"
        adapter._mock_chunks = [
            {"choices": [{"index": 0, "delta": delta}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        ]
        async for event in original(adapter, call=call, context=context):
            yield event

    return patch.object(OpenAIChatCompletionsTransport, "stream", stream)
