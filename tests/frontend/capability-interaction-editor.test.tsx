import {act, cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import {mcpAuthLabels} from '../../frontend/components/mcp-editor';
import {CapabilityInteractionEditor} from '../../frontend/components/capability-interaction-editor';
import type {RuntimeInteractionResolution} from '../../frontend/lib/runtime-adapter';

afterEach(cleanup);

it('uses the shared connection editor and submits private values once, separately from the public candidate', async () => {
  const resolve = vi.fn<(value: RuntimeInteractionResolution) => Promise<boolean>>(async () => true);
  render(<CapabilityInteractionEditor onResolve={resolve} form={{action: 'ADD_LOCAL_MCP', scope: 'USER',
    prefill: {target: {kind: 'MCP_CONNECTION', scope: 'USER', source_kind: 'LOCAL', server_id: 'docs'}, config: {transport: {type: 'streamable_http', endpoint: 'https://example.org/mcp'}}},
    credential_owner: {kind: 'local', scope_key: 'user', server_id: 'docs', plugin_id: null}}} />);
  expect((screen.getByLabelText('服务 ID') as HTMLInputElement).disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('认证方式'), {target: {value: 'bearer'}});
  fireEvent.change(screen.getByLabelText('Token'), {target: {value: 'form-private-fixture'}});
  fireEvent.click(screen.getByRole('button', {name: '保存并继续'}));
  await waitFor(() => expect(resolve).toHaveBeenCalledTimes(1));
  const resolution = resolve.mock.calls[0][0];
  expect(resolution.kind).toBe('capability');
  if (resolution.kind !== 'capability') throw new Error('wrong form resolution');
  expect(resolution.decision).toBe('SUBMIT');
  expect(JSON.stringify(resolution.submission?.config)).not.toContain('form-private-fixture');
  expect(JSON.stringify(resolution.submission?.secret_changes)).toContain('form-private-fixture');
  expect(document.body.textContent).not.toContain('form-private-fixture');
});

it('does not turn a shared editor post-save close into a second CANCEL', async () => {
  let complete!: (value: boolean) => void;
  const resolve = vi.fn(() => new Promise<boolean>(done => { complete = done; }));
  render(<CapabilityInteractionEditor onResolve={resolve} form={{action: 'ADD_LOCAL_MCP', scope: 'USER',
    prefill: {target: {kind: 'MCP_CONNECTION', scope: 'USER', source_kind: 'LOCAL', server_id: 'docs'}, config: {transport: {type: 'streamable_http', endpoint: 'https://example.org/mcp'}}},
    credential_owner: {kind: 'local', scope_key: 'user', server_id: 'docs', plugin_id: null}}} />);
  fireEvent.click(screen.getByRole('button', {name: '保存并继续'}));
  expect(resolve).toHaveBeenCalledTimes(1);
  await act(async () => { complete(true); });
  expect(resolve).toHaveBeenCalledTimes(1);
  expect(resolve.mock.calls[0]).toEqual([expect.objectContaining({decision: 'SUBMIT'})]);
});

it('shows normalized Plugin components and requires an explicit review before enable', async () => {
  const resolve = vi.fn(async () => true);
  render(<CapabilityInteractionEditor onResolve={resolve} form={{action: 'SET_PLUGIN_ENABLED', scope: 'USER',
    prefill: {target: {kind: 'PLUGIN', scope: 'USER', plugin_id: 'example'}, enabled: true}, plugin: {skills: [{name: 'research', description: 'Investigate sources'}],
      mcp: [{server_id: 'docs', config: {transport: {type: 'streamable_http', endpoint: 'https://example.org/mcp'}, auth: {type: 'bearer'}}, credentials: [{name: 'bearer', present: true}]}], hooks: [{event: 'SessionStart', command: 'node hooks/start.js'}]}}} />);
  const confirm = screen.getByRole('button', {name: '启用插件'}) as HTMLButtonElement;
  expect(confirm.disabled).toBe(true);
  expect(screen.getByText(/Investigate sources/)).toBeTruthy();
  expect(screen.getByText('docs')).toBeTruthy();
  expect(screen.getByText('https://example.org/mcp')).toBeTruthy();
  expect(screen.getByText(mcpAuthLabels.bearer, {exact:false})).toBeTruthy();
  expect(document.querySelector('.capability-credential-ready')?.textContent).toContain('bearer');
  expect(screen.getByText('node hooks/start.js')).toBeTruthy();
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.click(confirm);
  await waitFor(() => expect(resolve).toHaveBeenCalledWith({kind: 'capability', decision: 'SUBMIT', submission: {enable_review_accepted: true}}));
});

it('cancels without a boolean ALLOW and without submitting a draft', async () => {
  const resolve = vi.fn(async () => true);
  render(<CapabilityInteractionEditor onResolve={resolve} form={{action: 'REMOVE_LOCAL_MCP', scope: 'USER', prefill: {target: {kind: 'MCP_CONNECTION', scope: 'USER', source_kind: 'LOCAL', server_id: 'docs'}}}} />);
  fireEvent.click(screen.getByRole('button', {name: '取消'}));
  await waitFor(() => expect(resolve).toHaveBeenCalledWith({kind: 'capability', decision: 'CANCEL'}));
});


it('requires a full Hook source review and submits only private user acceptance', async () => {
  const resolve = vi.fn().mockResolvedValue(true);
  const review = (complete: boolean) => <CapabilityInteractionEditor form={{action: 'TRUST_HOOK_SOURCE', scope: 'WORKSPACE',
    prefill: {hook_source: {path: '/project/.pulsara/hooks.json', source_disposition: 'COMPLETE', trust_disposition: 'UNTRUSTED',
      workspace_path: '/project', enabled: true, tool_inventory_complete: complete, declaration_environment: {PLUGIN_ROOT: '/package'}, definitions: [{event: 'PreToolUse', matcher: 'read_file',
        is_tool_event: true, matched_operations: ['读取文件', '搜索内容'], matching_aliases: [{tool_name: 'read_file', aliases: ['Read']}], command: "printf 'original  bytes'", commandWindows: 'Write-Output original', timeout: 7, async: false,
        statusMessage: 'status text', additionalContextLimit: 300}]}}}} onResolve={resolve} />;
  const view = render(review(true));
  const complete = view.container.querySelector('.capability-form-review')!.textContent;
  view.rerender(review(false));
  expect(view.container.querySelector('.capability-form-review')!.textContent).not.toBe(complete);
  expect(screen.getByText("printf 'original  bytes'", {normalizer: value => value})).toBeTruthy();
  expect(screen.getByText('Write-Output original')).toBeTruthy();
  expect(screen.getByText('读取文件', {exact:false}).textContent).toContain('搜索内容');
  expect(screen.getByText('/project/.pulsara/hooks.json')).toBeTruthy();
  expect(screen.getByText('300', {exact:false})).toBeTruthy();
  expect(screen.getByText(/PLUGIN_ROOT/)).toBeTruthy();
  const submit = screen.getByRole('button', {name: '信任并继续'});
  expect(submit.hasAttribute('disabled')).toBe(true);
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.click(submit);
  await waitFor(() => expect(resolve).toHaveBeenCalledWith({kind: 'capability', decision: 'SUBMIT',
    submission: {hook_review_accepted: true}}));
});
