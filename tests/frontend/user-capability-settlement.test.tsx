import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import PulsaraApp from '../../frontend/app/pulsara-app';
import { LocalHttpRuntimeAdapter } from '../../frontend/lib/runtime-adapter';
import type { UserCapabilitySnapshot } from '../../frontend/lib/pulsara-types';
import { deferred, FakeAdapter, userCapabilitySnapshot } from './pulsara-app-fixture';

afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

async function openCapabilities(adapter: FakeAdapter) {
  adapter.sessions = [];
  render(<PulsaraApp adapter={adapter} />);
  fireEvent.click(await within(screen.getByRole('navigation', { name: '主要功能' })).findByRole('button', { name: '能力' }));
  await waitFor(() => expect(adapter.inspectUserCapabilities).toHaveBeenCalled());
  await waitFor(() => expect((screen.getByRole('button', { name: '刷新能力' }) as HTMLButtonElement).disabled).toBe(false));
}

it.each([650, 30_000])('serializes a slow inventory GET across the %ims cadence and a subsequent toolbar refresh', async cadence => {
  const adapter = new FakeAdapter();
  adapter.inspectUserCapabilities.mockResolvedValue({ ...userCapabilitySnapshot, mcp: {
    ...userCapabilitySnapshot.mcp,
    servers: userCapabilitySnapshot.mcp.servers.map(server => ({ ...server, status: cadence === 650 ? 'connecting' : 'ready' })),
  } });
  await openCapabilities(adapter);
  vi.useFakeTimers();
  await act(async () => fireEvent.focus(window));
  const before = adapter.inspectUserCapabilities.mock.calls.length;
  const pending = deferred<UserCapabilitySnapshot>();
  let inFlight = 0; let maxInFlight = 0;
  const observe = async (value: Promise<UserCapabilitySnapshot>) => {
    inFlight += 1; maxInFlight = Math.max(maxInFlight, inFlight);
    try { return await value; } finally { inFlight -= 1; }
  };
  adapter.inspectUserCapabilities.mockImplementation(() => observe(Promise.resolve(userCapabilitySnapshot)))
    .mockImplementationOnce(() => observe(pending.promise));
  await act(async () => fireEvent.click(screen.getByRole('button', { name: '刷新能力' })));
  expect(adapter.inspectUserCapabilities).toHaveBeenCalledTimes(before + 1);
  await act(async () => vi.advanceTimersByTimeAsync(cadence * 2));
  const refresh = screen.getByRole('button', {name:'刷新能力'});
  expect(refresh.hasAttribute('disabled')).toBe(true);
  fireEvent.click(refresh);
  expect(adapter.inspectUserCapabilities).toHaveBeenCalledTimes(before + 1);
  await act(async () => pending.resolve(userCapabilitySnapshot));
  expect(refresh.hasAttribute('disabled')).toBe(false);
  // The cadence expired while the toolbar GET was pending: exactly one
  // periodic GET must drain through the same admission lane after it settles.
  expect(adapter.inspectUserCapabilities).toHaveBeenCalledTimes(before + 2);
  const settled = adapter.inspectUserCapabilities.mock.calls.length;
  await act(async () => fireEvent.click(refresh));
  expect(adapter.inspectUserCapabilities).toHaveBeenCalledTimes(settled + 1);
  expect(maxInFlight).toBe(1);
  expect(adapter.refreshUserCapabilities).not.toHaveBeenCalled();
  expect(adapter.connectCalls).toHaveLength(0);
});

it('aborts a real HTTP inventory GET on navigation and reads fresh user inventory on return without POST or connection headers', async () => {
  const http = new LocalHttpRuntimeAdapter();
  const wire = { roots: [], skills: { status: 'ready', items: [], issues: [], roots: [] },
    plugins: { status: 'ready', items: [], details: [] }, mcp: { servers: [] } };
  const aborted = deferred<void>(); let slowNext = false; let slowSignal: AbortSignal | undefined;
  const fetcher = vi.fn<typeof fetch>(async (path, init) => {
    expect(String(path)).toBe('/api/capabilities');
    expect(init?.method ?? 'GET').toBe('GET');
    expect(init?.signal).toBeInstanceOf(AbortSignal);
    expect(new Headers(init?.headers).get('X-Pulsara-Connection-Id')).toBeNull();
    if (slowNext) {
      slowNext = false; slowSignal = init!.signal!;
      return new Promise<Response>((_resolve, reject) => init!.signal!.addEventListener('abort', () => {
        aborted.resolve(); reject(init!.signal!.reason);
      }, {once:true}));
    }
    return new Response(JSON.stringify(wire), { status: 200 });
  });
  vi.stubGlobal('fetch', fetcher);
  const adapter = new FakeAdapter();
  adapter.inspectUserCapabilities.mockImplementation((signal?: AbortSignal) => http.inspectUserCapabilities(signal));
  await openCapabilities(adapter);
  vi.useFakeTimers();
  const before = fetcher.mock.calls.length; slowNext = true;
  await act(async () => fireEvent.click(screen.getByRole('button', {name:'刷新能力'})));
  expect(fetcher).toHaveBeenCalledTimes(before + 1);
  expect(slowSignal).toBeInstanceOf(AbortSignal);
  expect(screen.getByRole('button', {name:'刷新能力'}).hasAttribute('disabled')).toBe(true);
  await act(async () => { fireEvent.click(screen.getByRole('button', {name:'会话'})); await aborted.promise; });
  expect(slowSignal?.aborted).toBe(true);
  await act(async () => {
    fireEvent.click(within(screen.getByRole('navigation', { name: '主要功能' })).getByRole('button', { name: '能力' }));
    await vi.advanceTimersByTimeAsync(20);
  });
  expect(fetcher).toHaveBeenCalledTimes(before + 2);
  expect(screen.getByRole('button', {name:'刷新能力'}).hasAttribute('disabled')).toBe(false);
  expect(adapter.refreshUserCapabilities).not.toHaveBeenCalled();
  expect(adapter.connectCalls).toHaveLength(0);
});

it('does not roll back an intervening user mutation when an earlier toolbar GET settles', async () => {
  const adapter = new FakeAdapter();
  await openCapabilities(adapter);
  const pending = deferred<UserCapabilitySnapshot>();
  adapter.inspectUserCapabilities.mockReturnValueOnce(pending.promise);
  const before = adapter.inspectUserCapabilities.mock.calls.length;
  fireEvent.click(screen.getByRole('button', {name:'刷新能力'}));
  await waitFor(() => expect(adapter.inspectUserCapabilities).toHaveBeenCalledTimes(before + 1));
  adapter.inspectUserCapabilities.mockResolvedValue({...userCapabilitySnapshot, skills:{...userCapabilitySnapshot.skills,
    items:userCapabilitySnapshot.skills.items.map(skill=>({...skill,enabled:false}))}});
  fireEvent.click(screen.getByRole('tab', {name:/技能/}));
  fireEvent.click(screen.getByRole('switch', {name:'关闭 personal-pdf'}));
  await screen.findByRole('switch', {name:'开启 personal-pdf'});
  await act(async () => pending.resolve(userCapabilitySnapshot));
  expect(screen.getByRole('switch', {name:'开启 personal-pdf'})).toBeTruthy();
  expect(adapter.refreshUserCapabilities).not.toHaveBeenCalled();
  expect(adapter.connectCalls).toHaveLength(0);
});

it('reports a real HTTP MCP mutation once in the existing toast without keeping a page banner', async () => {
  const http = new LocalHttpRuntimeAdapter();
  const pendingSessions = 2;
  const fetcher = vi.fn<typeof fetch>(async (path, init) => {
    expect(String(path)).toBe('/api/capabilities/mcp/personal-docs');
    expect(init?.method).toBe('PUT');
    expect(JSON.parse(init!.body as string)).toEqual(expect.objectContaining({
      expected_identity: 'current-personal-docs', config: expect.objectContaining({ enabled: false }),
    }));
    return new Response(JSON.stringify({
      operation: { status: 'UPDATED', success: true, message: 'MCP 配置已保存。' },
      capabilities: { roots: [], skills: { status: 'ready', items: [], issues: [], roots: [] },
        plugins: { status: 'ready', items: [], details: [] }, mcp: { servers: [] } },
      adoption: { updated_sessions: 0, pending_sessions: pendingSessions, attention_sessions: 0 },
    }), { status: 200 });
  });
  vi.stubGlobal('fetch', fetcher);
  const adapter = new FakeAdapter();
  adapter.updateUserMcp.mockImplementation((input, expected) => http.updateUserMcp(input, expected));
  const connect = vi.spyOn(adapter, 'connect');
  await openCapabilities(adapter);
  fireEvent.click(screen.getByRole('tab', { name: /MCP/ }));
  vi.useFakeTimers();
  await act(async () => fireEvent.click(screen.getByRole('switch', { name: '关闭 个人文档' })));
  const toast = document.querySelector('button.toast')!;
  expect(toast.querySelector('small')?.textContent?.match(/[0-9]+/g)?.map(Number)).toEqual([pendingSessions]);
  expect(document.querySelectorAll('.toast')).toHaveLength(1);
  expect(document.querySelector('.capability-page-notice')).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(fetcher.mock.calls[0][1]?.headers).not.toHaveProperty('X-Pulsara-Connection-Id');
  expect(connect).not.toHaveBeenCalled();
  await act(async () => vi.advanceTimersByTimeAsync(4200));
  expect(document.querySelector('.toast')).toBeNull();
  await act(async () => fireEvent.click(screen.getByRole('button', { name: '刷新能力' })));
  await act(async () => fireEvent.click(screen.getByRole('button', { name: '会话' })));
  await act(async () => fireEvent.click(within(screen.getByRole('navigation', { name: '主要功能' })).getByRole('button', { name: '能力' })));
  await act(async () => fireEvent.focus(window));
  expect(document.querySelector('.capability-page-notice')).toBeNull();
  expect(document.querySelector('.toast')).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it('shows a failed inventory GET on the page and clears it after the next successful GET without a reload toast or POST', async () => {
  const adapter = new FakeAdapter();
  await openCapabilities(adapter);
  vi.useFakeTimers();
  const before = adapter.inspectUserCapabilities.mock.calls.length;
  adapter.inspectUserCapabilities.mockRejectedValueOnce(new Error('目录暂时读取失败。'));
  await act(async () => fireEvent.click(screen.getByRole('button', {name:'刷新能力'})));
  const error = screen.getByText('目录暂时读取失败。');
  expect(error.closest('.capability-page-notice')).toBeTruthy();
  expect(error.closest('.toast')).toBeNull();
  expect(adapter.inspectUserCapabilities).toHaveBeenCalledTimes(before + 1);
  await act(async () => fireEvent.click(screen.getByRole('button', {name:'刷新能力'})));
  expect(adapter.inspectUserCapabilities).toHaveBeenCalledTimes(before + 2);
  expect(screen.queryByText('目录暂时读取失败。')).toBeNull();
  expect(document.querySelector('.toast')).toBeNull();
  expect(adapter.refreshUserCapabilities).not.toHaveBeenCalled();
  expect(adapter.connectCalls).toHaveLength(0);
});

it('cancels an active toolbar GET on hide and releases loading after returning', async () => {
  const adapter = new FakeAdapter();
  await openCapabilities(adapter);
  const cancelled = deferred<void>();
  adapter.inspectUserCapabilities.mockImplementationOnce((signal?: AbortSignal) => new Promise((_resolve, reject) => {
    signal!.addEventListener('abort', () => { cancelled.resolve(); reject(signal!.reason); }, { once: true });
  }));
  fireEvent.click(screen.getByRole('button', { name: '刷新能力' }));
  await waitFor(() => expect(adapter.inspectUserCapabilities).toHaveBeenCalledTimes(2));
  const visibility = vi.spyOn(document, 'visibilityState', 'get');
  visibility.mockReturnValue('hidden');
  await act(async () => { fireEvent(document, new Event('visibilitychange')); await cancelled.promise; });
  visibility.mockReturnValue('visible');
  await act(async () => fireEvent(document, new Event('visibilitychange')));
  expect((screen.getByRole('button', { name: '刷新能力' }) as HTMLButtonElement).disabled).toBe(false);
  expect(adapter.inspectUserCapabilities).toHaveBeenCalledTimes(3);
});

function pluginInventory(): UserCapabilitySnapshot {
  const auth = { type: 'oauth', redirect_uri: 'http://127.0.0.1:12345/callback' };
  const connection = { serverId: 'docs', credentialOwner: { kind: 'plugin' as const, scope_key: 'user', plugin_id: 'personal-tools', server_id: 'docs' },
    config: { transport: { type: 'streamable_http', endpoint: 'https://same.example/mcp' }, auth },
    defaults: { transport: { type: 'streamable_http', endpoint: 'https://same.example/mcp' }, auth }, overlay: null };
  return { ...userCapabilitySnapshot, plugins: { ...userCapabilitySnapshot.plugins,
    items: userCapabilitySnapshot.plugins.items.map(plugin => ({ ...plugin, mcpConnections: [connection] })),
  } };
}

it.each(['same', 'changed', 'removed'] as const)('uses the last complete plugin observation after an attention gap: %s', async outcome => {
  const adapter = new FakeAdapter();
  const initial = pluginInventory();
  adapter.inspectUserCapabilities.mockResolvedValue(initial);
  adapter.pluginMcpAuthorization.mockResolvedValueOnce({ state: 'awaiting_user', error: null })
    .mockResolvedValue({ state: 'authorized', error: null });
  await openCapabilities(adapter);
  fireEvent.click(screen.getByRole('button', { name: '查看 Personal Tools' }));
  fireEvent.click(screen.getByRole('button', { name: '配置连接' }));
  vi.useFakeTimers();
  await act(async () => fireEvent.click(screen.getByRole('button', { name: '登录授权' })));
  expect(within(screen.getByRole('dialog', { name: '编辑 MCP 服务' })).getByRole('status').getAttribute('data-state')).toBe('awaiting_user');
  fireEvent.click(screen.getByRole('button', { name: '取消', exact: true }));
  adapter.inspectUserCapabilities.mockResolvedValue({ ...initial, plugins: {
    status: 'attention', items: [], details: ['Temporary plugin inspection timeout'],
  } });
  await act(async () => fireEvent.focus(window));
  expect(screen.queryByText('Personal Tools')).toBeNull();
  const recovered: UserCapabilitySnapshot = outcome === 'same' ? initial : { ...initial, plugins: {
    ...initial.plugins,
    items: outcome === 'removed' ? [] : initial.plugins.items.map(plugin => ({ ...plugin,
      mcpConnections: plugin.mcpConnections!.map(connection => ({ ...connection,
        config: { ...connection.config, transport: { type: 'streamable_http', endpoint: 'https://changed.example/mcp' } },
      })),
    })),
  } };
  adapter.inspectUserCapabilities.mockResolvedValue(recovered);
  await act(async () => fireEvent.focus(window));
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(adapter.pluginMcpAuthorization).toHaveBeenCalledTimes(outcome === 'same' ? 2 : 1);
  if (outcome !== 'removed') {
    fireEvent.click(screen.getByRole('button', { name: '配置连接' }));
    const dialog = within(screen.getByRole('dialog', { name: '编辑 MCP 服务' }));
    if (outcome === 'same') expect(dialog.getByRole('status').getAttribute('data-state')).toBe('authorized');
    else expect(dialog.queryByRole('status')).toBeNull();
  } else {
    expect(document.querySelector('.capability-page-empty')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '查看 Personal Tools' })).toBeNull();
  }
});
