"""Argument diagnostics use the existing validator's resolved schema and paths."""
from copy import deepcopy
from unittest.mock import Mock

import pytest
from jsonschema import ValidationError

from pulsara_agent.conversation_kernel import tool_runtime_schema
from pulsara_agent.conversation_kernel.mcp.schema import validate_mcp_arguments
from pulsara_agent.conversation_kernel.tool_runtime_schema import _tool_argument_error_message


def test_mcp_parameter_suggestion_uses_local_reference_and_nested_path():
    schema = {
        "$defs": {"item": {
            "type": "object", "properties": {"limit": {"type": "integer"}},
            "additionalProperties": False,
        }},
        "type": "object", "properties": {"items": {"type": "array", "items": {"$ref": "#/$defs/item"}}},
    }
    arguments = {"items": [{"limti": 3}]}
    original = deepcopy(arguments)
    with pytest.raises(ValidationError) as rejected:
        validate_mcp_arguments(schema, arguments)
    error = rejected.value
    assert error.validator == "additionalProperties"
    assert tuple(error.absolute_path) == ("items", 0)
    assert error.schema == schema["$defs"]["item"]
    message = _tool_argument_error_message(error)
    assert error.json_path in message and error.message in message
    assert "limti" in message and "limit" in message
    assert arguments == original
    validate_mcp_arguments(schema, {"items": [{"limit": 3}]})


def test_valid_pattern_property_does_not_receive_a_typo_suggestion(monkeypatch):
    schema = {
        "type": "object", "properties": {"limit": {"type": "integer"}},
        "patternProperties": {"^limits_": {"type": "integer"}}, "additionalProperties": False,
    }
    with pytest.raises(ValidationError) as rejected:
        validate_mcp_arguments(schema, {"limits_a": 3, "completely_unrelated": 4})
    suggest = Mock(wraps=tool_runtime_schema.suggest_name)
    monkeypatch.setattr(tool_runtime_schema, "suggest_name", suggest)
    message = _tool_argument_error_message(rejected.value)
    suggest.assert_called_once_with("completely_unrelated", schema["properties"])
    assert rejected.value.message in message
    validate_mcp_arguments(schema, {"limits_a": 3})


def test_type_error_keeps_validator_detail_and_parameter_location():
    schema = {"type": "object", "properties": {"limit": {"type": "integer"}}}
    with pytest.raises(ValidationError) as rejected:
        validate_mcp_arguments(schema, {"limit": "ten"})
    error = rejected.value
    assert (error.validator, error.validator_value) == ("type", "integer")
    assert tuple(error.absolute_path) == ("limit",)
    assert error.instance == "ten"
    message = _tool_argument_error_message(error)
    assert error.json_path in message and error.message in message
