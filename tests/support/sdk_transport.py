"""Inject the existing SDK HTTP transport without importing domain test modules."""

import json

import httpx2

from pulsara_agent.model_input.contracts import ContextSourceKind
from pulsara_agent.llm.adapters.openai import client as openai_client
from pulsara_agent.process_credential_boundary import ProcessCredentialBoundHttpx2Client


def install_transport(monkeypatch, response):
    observed = []

    def respond(request):
        observed.append(request)
        return (
            response(request)
            if callable(response)
            else httpx2.Response(200, json=response)
        )

    def injected(**kwargs):
        return ProcessCredentialBoundHttpx2Client(
            **kwargs, transport=httpx2.MockTransport(respond), trust_env=False
        )

    monkeypatch.setattr(openai_client, "ProcessCredentialBoundHttpx2Client", injected)
    return observed


def document_messages(document):
    messages = document.get("messages", document.get("input"))
    assert isinstance(messages, list)
    result = []
    for message in messages:
        content = message.get("content") or ""
        text = (
            content
            if isinstance(content, str)
            else "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        )
        result.append((message.get("role"), text))
    return result


def user_action_batches(document):
    """Read the user-action suffix in Chat or Responses input, in delivery order."""
    batches = []
    for role, text in document_messages(document):
        if role != "user":
            continue
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(value, dict):
            continue
        observation = value.get("pulsara_runtime_observation")
        if (
            not isinstance(observation, dict)
            or observation.get("source") != ContextSourceKind.USER_ACTIONS.value
        ):
            continue
        batch = observation["body"]
        assert isinstance(batch, list) and batch
        assert all(
            isinstance(item["text"], str) and item["text"].strip() for item in batch
        )
        batches.append(batch)
    return batches
