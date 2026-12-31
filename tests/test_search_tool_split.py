from __future__ import annotations
from tests.support.model_config import scheduled_task_service

import os
import subprocess

import pytest
from jsonschema import Draft202012Validator

from pulsara_agent.capability.builtin_catalog import builtin_tool_catalog_entry
from pulsara_agent.hooks.matcher import tool_matcher_subject
from pulsara_agent.message import ToolResultState
from pulsara_agent.ports.tool_execution import ToolCall
from pulsara_agent.ripgrep import RipgrepUnavailable, private_ripgrep
from pulsara_agent.terminal_process.environment import TerminalEnvironmentOwner, TerminalEnvConfig
from pulsara_agent.tools.builtins.filesystem import FindFilesTool, SearchContentTool


def invoke(tool, **arguments):
    from pulsara_agent.tools.builtins.filesystem_contracts import file_tool_result_schema
    from pulsara_agent.conversation_kernel.tool_runtime_results import _kernel_tool_state
    from tests.support.tool_result_schemas import validate_business_result

    result = tool.execute(ToolCall('search-test', tool.name, arguments))
    validate_business_result(file_tool_result_schema(tool.name,
        output_mode=arguments.get('output_mode', 'content')), result.business_value,
        _kernel_tool_state(result.status))
    return result


def values(result, kind):
    return [part.value for part in result.business_value.content if part.type == kind]


def text(result):
    return ''.join(values(result, 'text'))


def assert_invalid_expression(result, expression):
    validation = subprocess.run(
        [private_ripgrep(), '--no-config', '--color', 'never', '-e', expression, '--', '-'],
        input=b'', capture_output=True,
    )
    assert validation.returncode == 2 and validation.stderr
    assert result.status is ToolResultState.ERROR
    assert not values(result, 'object') and not values(result, 'target')
    assert validation.stderr.decode() in text(result)


@pytest.fixture
def tree(tmp_path):
    for name in ['A.py', 'z.py', 'src/a.py', 'src/deep/a.py', 'colon:name.py', 'new\nline.py', 'other.txt']:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('needle needle\n-needle\nabsent\n')
    return tmp_path


@pytest.mark.parametrize(('pattern', 'expected'), [
    ('a.py', ['src/a.py', 'src/deep/a.py']),
    ('src/*.py', ['src/a.py']),
    ('src/**/*.py', ['src/a.py', 'src/deep/a.py']),
    ('**/*.py', ['A.py', 'colon:name.py', 'new\nline.py', 'src/a.py', 'src/deep/a.py', 'z.py']),
    ('*name*', ['colon:name.py']),
    ('name', []),
])
def test_relative_glob_and_exact_basename(tree, pattern, expected):
    assert [item["path"] for item in values(invoke(FindFilesTool(tree), glob=pattern), "target")] == expected


def test_all_content_modes_are_complete_with_odd_names(tree):
    tool = SearchContentTool(tree)
    result = invoke(tool, pattern='needle')
    assert result.status is ToolResultState.SUCCESS
    matches = values(result, 'object')
    assert len(matches) == 14
    assert matches[0] == {'target': {'kind': 'PATH', 'path': 'A.py'}, 'line': 1, 'text': 'needle needle\n'}
    assert matches[1]['line'] == 2
    files = invoke(tool, pattern='needle', output_mode='files_only')
    assert [item['path'] for item in values(files, 'target')] == sorted(['A.py', 'z.py', 'src/a.py', 'src/deep/a.py', 'colon:name.py', 'new\nline.py', 'other.txt'])
    counts = values(invoke(tool, pattern='needle', output_mode='count'), 'object')
    assert len(counts) == 7
    assert {item['target']['path'] for item in counts} == {item['path'] for item in values(files, 'target')}
    assert all(item['count'] == 3 for item in counts)
    assert sum(item['count'] for item in counts) == 21


def test_single_file_filter_leading_option_and_invalid_regex(tree):
    tool = SearchContentTool(tree)
    assert len(values(invoke(tool, pattern='-needle', target={'kind':'PATH','path':'colon:name.py'}), 'object')) == 1
    absent = invoke(tool, pattern='needle', target={'kind':'PATH','path':'colon:name.py'}, file_glob='other.py')
    assert absent.status is ToolResultState.SUCCESS and text(absent)
    assert len(values(invoke(tool, pattern='needle', target={'kind':'PATH','path':'src'}, file_glob='*.py'), 'object')) == 4
    assert [item['path'] for item in values(invoke(FindFilesTool(tree), glob='*.py', target={'kind':'PATH','path':'colon:name.py'}), 'target')] == ['colon:name.py']
    invalid = invoke(tool, pattern='(', file_glob='no-match')
    assert_invalid_expression(invalid, '(')


@pytest.mark.parametrize('tool_type,arguments', [
    (SearchContentTool, {'pattern': ''}), (FindFilesTool, {'glob': ''}),
    (SearchContentTool, {'pattern': 1}), (FindFilesTool, {'glob': '*.py', 'pattern': 'x'}),
    (SearchContentTool, {'pattern': 'x', 'target': 'content'}),
    (SearchContentTool, {'pattern': 'x', 'glob': '*.py'}),
    (SearchContentTool, {'pattern': 'x', 'file_glob': ''}),
    (SearchContentTool, {'pattern': 'x', 'offset': -1}),
    (SearchContentTool, {'pattern': 'x', 'limit': True}),
    (SearchContentTool, {'pattern': 'x', 'limit': '50'}),
    (SearchContentTool, {'pattern': 'x', 'limit': 1001}),
    (FindFilesTool, {'glob': '*', 'output_mode': 'count'}),
    (FindFilesTool, {'glob': '*', "target": {"kind": "PATH", "path": ''}}),
])
def test_closed_schema_and_runtime(tree, tool_type, arguments):
    tool = tool_type(tree)
    schema = builtin_tool_catalog_entry(tool.name).descriptor.input_schema
    assert list(Draft202012Validator(schema).iter_errors(arguments))
    if arguments.get('file_glob') == '':
        assert invoke(tool, **arguments).status is ToolResultState.ERROR
    else:
        with pytest.raises(ValueError):
            invoke(tool, **arguments)


def test_private_backend_config_ignore_hidden_binary_symlink(tree, monkeypatch):
    fake = tree / 'bin'
    fake.mkdir()
    (fake / 'rg').write_text('#!/bin/sh\nexit 99\n')
    (fake / 'rg').chmod(0o755)
    monkeypatch.setenv('PATH', str(fake))
    config = tree / 'rgconfig'
    config.write_text('--hidden\n--files\n')
    monkeypatch.setenv('RIPGREP_CONFIG_PATH', str(config))
    (tree / '.ignore').write_text('z.py\nrgconfig\nbin/\n')
    (tree / '.hidden.py').write_text('needle')
    (tree / 'binary.bin').write_bytes(b'\0needle\n')
    (tree / 'link.py').symlink_to(tree / 'A.py')
    files = [item["path"] for item in values(invoke(FindFilesTool(tree), glob='*.py'), 'target')]
    assert files == ['A.py', 'colon:name.py', 'new\nline.py', 'src/a.py', 'src/deep/a.py']
    tool = SearchContentTool(tree)
    for mode in ['content', 'files_only', 'count']:
        result = invoke(tool, pattern='needle', output_mode=mode)
        assert result.status is ToolResultState.SUCCESS
        actual = len(values(result, 'target')) if mode == 'files_only' else sum(item['count'] for item in values(result, 'object')) if mode == 'count' else len(values(result, 'object'))
        assert actual == (6 if mode == 'files_only' else 18 if mode == 'count' else 12)
    invalid = invoke(tool, pattern='(?=needle)')
    assert_invalid_expression(invalid, '(?=needle)')


@pytest.mark.parametrize('snapshot', [False, True])
def test_terminal_private_path_venv_child_and_dependency_failure(tree, monkeypatch, snapshot):
    venv = tree / '.venv/bin'
    venv.mkdir(parents=True)
    (venv / 'rg').write_text('#!/bin/sh\necho fake\n')
    (venv / 'rg').chmod(0o755)
    owner = TerminalEnvironmentOwner(tree, config=TerminalEnvConfig(enable_shell_snapshot=snapshot), parent_env={'PATH': '/usr/bin:/bin', 'SHELL': '/bin/sh', 'HOME': str(tree)})
    try:
        environment = owner.build(cwd=tree)
        assert environment.values['PATH'].split(os.pathsep)[0] == str(private_ripgrep().parent)
        assert subprocess.check_output(['/bin/sh', '-c', 'cd src; /bin/sh -c "rg --version"'], env=environment.values, cwd=tree) == subprocess.check_output([private_ripgrep(), '--version'])
        monkeypatch.setattr('pulsara_agent.terminal_process.environment.private_ripgrep', lambda: (_ for _ in ()).throw(RipgrepUnavailable('test unavailable')))
        fallback = owner.build(cwd=tree)
        assert fallback.diagnostic['ripgrep_error'] == 'test unavailable'
        assert fallback.values['PATH'].split(os.pathsep)[0] == str(venv)
        assert subprocess.check_output(['/bin/sh', '-c', 'printf working'], env=fallback.values) == b'working'
    finally:
        owner.close(timeout_seconds=2)


def test_closed_aliases_and_complete_repeat_observation(tree):
    assert tool_matcher_subject('search_file_content').candidates == ('search_file_content', 'Grep')
    assert tool_matcher_subject('find_files').candidates == ('find_files', 'Glob')
    assert tool_matcher_subject('read_file').candidates == ('read_file', 'Read')
    for tool, arguments, kind, count in [
        (FindFilesTool(tree), {'glob': '*.py'}, 'target', 6),
        (SearchContentTool(tree), {'pattern': 'needle'}, 'object', 14),
    ]:
        first = invoke(tool, **arguments)
        assert first.status is ToolResultState.SUCCESS and len(values(first, kind)) == count
        assert invoke(tool, **arguments).business_value == first.business_value


@pytest.mark.parametrize('condition', ['missing', 'nonexecutable', 'wrong-version', 'not-an-executable'])
def test_private_dependency_visible_error_without_path_fallback(tmp_path, monkeypatch, condition):
    from pulsara_agent import ripgrep
    root = tmp_path / 'package with spaces'
    executable = root / '_vendor/ripgrep/rg'
    executable.parent.mkdir(parents=True)
    monkeypatch.setattr(ripgrep, '__file__', str(root / 'ripgrep.py'))
    if condition != 'missing':
        executable.write_bytes(b'not an executable' if condition == 'not-an-executable' else b'#!/bin/sh\nprintf "ripgrep 1.0\\n"\n')
        executable.chmod(0o644 if condition == 'nonexecutable' else 0o755)
    with pytest.raises(RipgrepUnavailable) as caught:
        private_ripgrep()
    assert isinstance(caught.value.__cause__, ValueError if condition == 'wrong-version' else OSError)


def test_find_files_external_scope_and_edit_uses_ordinary_file_permission(tmp_path, monkeypatch):
    from pulsara_agent.tools.builtins.filesystem import EditFileTool
    workspace = tmp_path / 'workspace'
    external = tmp_path / 'external'
    workspace.mkdir()
    external.mkdir()
    path = external / 'sample.py'
    path.write_text('needle\n')
    found = invoke(FindFilesTool(workspace), glob='*.py', target={'kind':'PATH','path':'../external'})
    assert [item['path'] for item in values(found, 'target')] == [str(path)]
    with monkeypatch.context() as context:
        context.setattr('pulsara_agent.tools.builtins.filesystem_search.private_ripgrep',
                        lambda: pytest.fail('broad root must be rejected before enumeration'))
        broad = invoke(FindFilesTool(workspace), glob='*', target={'kind':'PATH','path':'/'})
    assert broad.status is ToolResultState.ERROR and not values(broad, 'target')
    assert broad.business_value.public_fields['target'] == {'kind': 'PATH', 'path': '/'}
    (workspace / 'sample.py').write_text('needle\n')
    assert [item['path'] for item in values(invoke(FindFilesTool(workspace), glob='*.py'), 'target')] == ['sample.py']
    result = invoke(EditFileTool(workspace), target={'kind':'PATH','path':'sample.py'}, old_text='needle', new_text='changed')
    assert result.status is ToolResultState.SUCCESS
    assert (workspace / 'sample.py').read_text() == 'changed\n'


def test_hook_review_observes_full_sealed_builtin_owner_composition(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from pulsara_agent.conversation_kernel.live import LiveAgentEventBus
    from pulsara_agent.conversation_kernel.tool_policy import DefaultToolDispatchAuthorizationPolicy
    from pulsara_agent.conversation_kernel.tool_runtime import DirectKernelToolPort
    from tests.support.round3 import prepare_test_direct_tool_surface
    async def exercise():
        port = DirectKernelToolPort(scheduled_tasks=scheduled_task_service(), workspace_root=tmp_path, host_owner_id='review-host', session_id='session:zazc4gzsyde7brlnkyse2hjvpm', live_bus=LiveAgentEventBus(), authorization_policy=DefaultToolDispatchAuthorizationPolicy())
        port.bind_subagent_port(SimpleNamespace(tool_names=('run_agent',)))
        port.bind_memory_port(SimpleNamespace(tool_names=('query_memory', 'remember')))
        try:
            prepare_test_direct_tool_surface(port)
            port._mcp_supervisor.inspect_discovery_catalog = lambda: SimpleNamespace(
                tools=(SimpleNamespace(semantic=SimpleNamespace(provider_tool_name="mcp__actual__read")),),
                catalog_snapshot=SimpleNamespace(servers=(SimpleNamespace(tool_surface_semantic_fingerprint=None),)))
            subjects, complete = port.observe_hook_review_tools()
            names = {subject.canonical_subject for subject in subjects}
            assert {'run_agent', 'query_memory', 'remember', 'find_files', 'search_file_content', 'mcp__actual__read'} <= names
            assert 'Agent' in next(subject.candidates for subject in subjects if subject.canonical_subject == 'run_agent')
            assert complete is False
        finally:
            await port.aclose()
    asyncio.run(exercise())
