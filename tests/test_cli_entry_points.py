from __future__ import annotations


import pytest
import asyncio
from types import SimpleNamespace

from pulsara_agent import cli


def test_config_check_keeps_database_readiness_shape_through_desktop_diagnostics(monkeypatch):
    from pulsara_agent import desktop_runtime
    from pulsara_agent.settings import LocalSettings

    async def refresh():
        pass

    monkeypatch.setattr(cli, "_runtime_services", lambda: (
        SimpleNamespace(read=LocalSettings), SimpleNamespace(refresh=refresh), object(),
    ))
    monkeypatch.setattr(desktop_runtime, "request_database_diagnostic", lambda **_: {
        "status": "verified", "database_name": "pulsara", "runtime_role": "pulsara_runtime",
    })
    assert asyncio.run(cli._config_check())["database"] == {
        "status": "ready", "database_name": "pulsara", "runtime_role": "pulsara_runtime",
    }


@pytest.mark.parametrize(
    "arguments",
    [
        ["host"],
        ["host", "run", "hello"],
        ["host", "repl"],
    ],
)
def test_removed_host_commands_are_rejected_before_runtime_start(
    arguments,
    monkeypatch,
):
    def unexpected_runtime_start():
        raise AssertionError("removed CLI commands must not start the runtime")

    monkeypatch.setattr(cli, "_runtime_services", unexpected_runtime_start)
    monkeypatch.setattr("sys.argv", ["pulsara", *arguments])
    with pytest.raises(SystemExit) as rejected:
        cli.main()
    assert rejected.value.code == 2


def test_public_cli_recognizes_app_and_administration_commands():
    parser = cli.build_parser()
    commands, = (action.choices for action in parser._actions if action.dest == "command")
    assert set(commands) == {"app", "skills", "plugins", "mcp", "hooks", "db", "config-check"}
    for command in commands:
        assert parser.parse_args([command]).command == command


def test_app_command_dispatches_to_installed_desktop(monkeypatch):
    from unittest.mock import Mock
    launch = Mock()
    monkeypatch.setattr("pulsara_agent.desktop_launcher.launch_desktop", launch)
    monkeypatch.setattr("sys.argv", ["pulsara", "app"])
    cli.main()
    launch.assert_called_once_with()


@pytest.mark.parametrize("arguments", [
    ["app", "--port", "8765"], ["app", "--no-open"],
    ["app", "--static-root", "/tmp"], ["app", "--permission-mode", "full"],
    ["app", "--trust-workspace-mcp"], ["app", "--skill", "x"],
    ["app", "--memory-domain-id", "other"], ["db", "migrate"],
])
def test_removed_desktop_arguments_are_explicitly_rejected(arguments):
    with pytest.raises(SystemExit) as rejected:
        cli.build_parser().parse_args(arguments)
    assert rejected.value.code == 2


@pytest.mark.parametrize(
    "arguments",
    [
        ["skills", "install", "--scope", "workspace", "/absent/source"],
        ["plugins", "add", "--scope", "workspace", "/absent/source"],
        ["plugins", "disable", "--scope", "workspace", "example"],
        ["hooks", "disable", "--scope", "workspace"],
    ],
)
def test_project_admin_write_requires_explicit_directory_before_effects(
    arguments, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    args = cli.build_parser().parse_args(arguments)
    handler, failure = {
        "skills": (cli._skills_command, cli._SkillCliUsageError),
        "plugins": (cli._plugins_command, cli._PluginCliUsageError),
        "hooks": (cli._hooks_command, ValueError),
    }[arguments[0]]
    assert args.scope == "workspace" and args.workspace is None
    monkeypatch.setattr(cli, "_resolved_skill_workspace", lambda _: pytest.fail("workspace lookup"))
    with pytest.raises(failure):
        handler(args)
    assert not (tmp_path / ".pulsara").exists()


def test_admin_query_workspace_is_absent_without_explicit_target(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli._resolved_skill_workspace(None) is None
    assert cli._resolved_skill_workspace(str(tmp_path)) == tmp_path


@pytest.mark.parametrize(
    "arguments",
    [
        ["mcp", "reconnect", "example"],
        [
            "mcp",
            "add",
            "example",
            "--url",
            "https://example.org/mcp",
            "--scope",
            "ROOT_ONLY",
        ],
    ],
)
def test_removed_mcp_cli_contract_is_not_an_alias(arguments):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(arguments)


def test_mcp_tool_visibility_preserves_invocation_policy():
    args = cli.build_parser().parse_args(
        [
            "mcp",
            "add",
            "example",
            "--url",
            "https://example.org/mcp",
            "--tool-visibility",
            "ROOT_AND_SUBAGENTS",
        ]
    )
    assert args.tool_visibility == "ROOT_AND_SUBAGENTS" and not hasattr(args, "scope")
