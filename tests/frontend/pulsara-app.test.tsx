import { uiPreferences } from '../../frontend/lib/ui-preferences';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { LocalScheduledTasksApi } from '../../frontend/lib/scheduled-tasks-api';
import { deriveIdentity, isCanonicalIdentity } from '../../frontend/lib/identity';
import { promptContentTextProjection } from '../../frontend/lib/prompt-content';
import { RuntimeApiError } from '../../frontend/lib/runtime-adapter';
import type { CommandReceipt, LocalPromptSubmission, RuntimeAdapter, RuntimeBootstrap, RuntimeConnection, RuntimeProjection, WorkspaceAvailability } from '../../frontend/lib/runtime-adapter';
import type { CapabilitySnapshot, ProjectCapabilityMutationResult, SessionSummary, UserCapabilitySnapshot } from '../../frontend/lib/pulsara-types';

import PulsaraApp from '../../frontend/app/pulsara-app';
import { PROMPT_QUEUE_TRANSITION_MS } from '../../frontend/components/animated-prompt-queue';
import { PromptDraftStore } from '../../frontend/lib/prompt-draft';

import { focusedPane, isWelcomeHeading, deferred, textPrompt, stubClipboard, typeComposer, composerIsDisabled, bootstrap, initialSession, SOURCE_FIDELITY_MARKDOWN, SOURCE_FIDELITY_USER_TEXT, capabilitySnapshot, userCapabilitySnapshot, projection, FakeConnection, FakeAdapter, renderWorkbench, sessionItemName, sessionMenuClipping } from './pulsara-app-fixture';

function activeToast(tone: 'neutral' | 'success' | 'warning', previous?: HTMLElement) {
  const notices = document.querySelectorAll<HTMLElement>(`.toast-stack[aria-live="polite"] .toast--${tone}:not(.is-exiting)`);
  return Array.from(notices).find(notice => notice !== previous) ?? null;
}

function findToast(tone: Parameters<typeof activeToast>[0], previous?: HTMLElement) {
  return waitFor(() => {
    const toast = activeToast(tone, previous);
    expect(toast).not.toBeNull();
    return toast!;
  });
}

async function openSessionWorkspace() {
  const toggle = await waitFor(() => focusedPane().getByRole('button', { name: '切换检查器' }));
  if (toggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(toggle);
  const owner = toggle.closest<HTMLElement>('.session-canvas-window')!;
  return within(owner).getByRole('complementary', { name: '会话标签工作区' });
}

async function sidebarMenuTrigger(title = initialSession.title) {
  const trigger = await screen.findByLabelText(`${title} 更多操作`);
  if (trigger.closest('aside')?.hasAttribute('inert')) {
    fireEvent.click(screen.getByRole('button', { name: '切换会话侧栏' }));
  }
  return trigger;
}

describe('PulsaraApp', () => {
  it('recovers a lost writer through the existing reconnect without submitting input', async () => {
    const adapter = new FakeAdapter();
    const connect = adapter.connect.bind(adapter);
    let disconnect!: (error: Error) => void;
    vi.spyOn(adapter, 'connect').mockImplementationOnce(async (...args) => {
      const connection = await connect(...args);
      vi.spyOn(connection, 'observe').mockImplementationOnce(() => new Promise((_resolve, reject) => { disconnect = reject; }));
      return connection;
    });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('发送给 Pulsara');
    const old = adapter.lastConnection!;
    await act(async () => disconnect(new RuntimeApiError('SESSION_WRITER_UNAVAILABLE', '连接已中断。', true)));
    await waitFor(() => expect(document.querySelector('.runtime-banner--reconnecting [role="status"]')).not.toBeNull());
    await waitFor(() => expect(adapter.connectCalls).toHaveLength(2));
    expect(adapter.connectCalls[1]).toMatchObject({reopenTab: false});
    await waitFor(() => expect(adapter.lastConnection).not.toBe(old));
    expect(old.closed).toBe(true);
    expect(old.submitPrompt).not.toHaveBeenCalled();
    expect(adapter.lastConnection!.submitPrompt).not.toHaveBeenCalled();
    await waitFor(() => expect(document.querySelector('.runtime-banner')).toBeNull());
  });

  it('shows friendly recovery failure and keeps the original API error in collapsed details', async () => {
    const adapter = new FakeAdapter();
    const message = '连接恢复未完成。';
    const diagnostic = 'OSError: scope join failed';
    const failure = new RuntimeApiError('SESSION_RECOVERY_CLOSE_FAILED', `${message}\n${diagnostic}`, false);
    const connecting = vi.spyOn(adapter, 'connect').mockRejectedValue(failure);
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByRole('heading')).toBeTruthy();
    expect(alert.textContent).toContain(message);
    expect(alert.textContent).not.toContain(failure.code);
    const details = screen.getByRole('region', {name: '会话加载页'}).querySelector('details')!;
    expect(details.open).toBe(false);
    expect(details.textContent).toContain(failure.code);
    expect(details.textContent).toContain(diagnostic);
    expect(screen.queryByRole('button', {name:'重新连接'})).toBeNull();
    expect(screen.queryByRole('button', {name:'重试'})).toBeNull();
    expect(connecting).toHaveBeenCalledTimes(1);
    expect(adapter.createSession).not.toHaveBeenCalled();
  });

  it('keeps the original stop error when its command result is unavailable, without resending', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(), hostSessionId: 'host:stop-error',
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('发送给 Pulsara');
    const active = adapter.lastConnection!;
    const failure = new RuntimeApiError('BAD_REQUEST', '请求内容不正确。', false);
    const stop = vi.spyOn(active, 'stopActiveTurn').mockRejectedValue(failure);
    const query = vi.spyOn(active, 'queryControlCommand');
    fireEvent.click(screen.getByRole('button', { name: '停止本轮运行' }));
    await waitFor(() => expect(query).toHaveBeenCalled());
    const retry = await screen.findByRole('button', {name:'再次请求停止'});
    expect(retry.closest('[role="status"]')?.textContent).toContain(failure.message);
    fireEvent.click(screen.getByRole('button', {name:'结束结果观察'}));
    expect(retry.isConnected).toBe(false);
    expect(stop).toHaveBeenCalledTimes(1);
    expect(query).toHaveBeenCalledTimes(1);
    expect(query).toHaveBeenCalledWith(stop.mock.calls[0][0]);
  });

  const archivedTargets = (count: number): SessionSummary[] => Array.from({length: count}, (_, index) => ({
    ...initialSession, id: `archived-${index + 1}`, title: `归档批次 ${index + 1}`, lifecycle: 'ARCHIVED', live: false,
  }));
  function archiveProgress(processed: number, total: number) {
    return waitFor(() => {
      const notice = activeToast('neutral');
      expect(notice?.textContent).toContain(`${processed} / ${total}`);
      return notice!;
    });
  }
  async function openArchived(adapter: FakeAdapter) {
    const view = renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('发送给 Pulsara');
    fireEvent.click(screen.getByRole('button', {name: '设置'}));
    fireEvent.click(screen.getByRole('button', {name: '已归档会话', exact: true}));
    await screen.findByText('归档批次 1');
    return view;
  }

  it('bulk deletes every frozen page with three requests, keeps progress during navigation, and excludes new archives', async () => {
    const adapter = new FakeAdapter();
    adapter.archived = archivedTargets(12);
    const held = new Map(adapter.archived.map(session => [session.id, deferred<Awaited<ReturnType<RuntimeAdapter['deleteArchivedSession']>>>()]));
    adapter.deleteArchivedSession.mockImplementation(async id => {
      const result = await held.get(id)!.promise;
      adapter.archived = adapter.archived.filter(session => session.id !== id);
      return result;
    });
    await openArchived(adapter);
    fireEvent.click(screen.getByRole('button', {name: '删除全部'}));
    expect(within(screen.getByRole('dialog')).getByRole('heading').textContent).toContain(String(held.size));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: '取消'}));
    expect(adapter.deleteArchivedSession).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: '删除全部'}));
    adapter.archived = [...adapter.archived, {...initialSession, id: 'new-archive', title: '后来归档', lifecycle: 'ARCHIVED', live: false}];
    const confirm = within(screen.getByRole('dialog')).getByRole('button', {name: '永久删除'});
    fireEvent.click(confirm); fireEvent.click(confirm);
    expect(adapter.deleteArchivedSession).toHaveBeenCalledTimes(3);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.querySelector<HTMLElement>('main.pulsara-shell')?.inert).toBeFalsy();
    await act(async () => held.get('archived-1')!.resolve({status: 'DELETED', session_id: 'archived-1', cleanup_warning: null}));
    await waitFor(() => expect(adapter.deleteArchivedSession).toHaveBeenCalledTimes(4));
    fireEvent.click(screen.getByRole('button', {name: '会话', exact: true}));
    await archiveProgress(1, held.size);
    fireEvent.click(screen.getByRole('button', {name: '设置'}));
    fireEvent.click(screen.getByRole('button', {name: '已归档会话', exact: true}));
    expect(screen.getByRole('button', {name: '删除全部'})).toHaveProperty('disabled', true);
    await act(async () => { for (const [id, pending] of held) pending.resolve({status: 'DELETED', session_id: id, cleanup_warning: null}); });
    const resultToast = await archiveProgress(held.size, held.size);
    expect(adapter.deleteArchivedSession.mock.calls.map(([id]) => id)).toEqual([...held.keys()]);
    expect(adapter.deleteSession).not.toHaveBeenCalled();
    await screen.findByText('后来归档');
    expect(screen.queryByRole('navigation', {name: '已归档会话分页'})).toBeNull();
    fireEvent.click(resultToast);
    expect(within(screen.getByRole('list', {name: '归档删除结果'})).getAllByRole('listitem')).toHaveLength(5);
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe(String(held.size));
    expect(screen.getByRole('dialog').querySelector('footer')).toBeNull();
    expect(screen.queryByRole('button', {name: '重试未完成项…'})).toBeNull();
    fireEvent.click(within(screen.getByRole('navigation', {name: '归档删除结果分页'})).getByRole('button', {name: '下一页'}));
    expect(screen.getByText('归档批次 6')).toBeTruthy();
    expect(activeToast('neutral')).toBeNull();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: '关闭删除结果', exact: true}));
    fireEvent.click(screen.getByRole('button', {name: '会话', exact: true}));
    expect(activeToast('neutral')).toBeNull();
  });

  it.each([false, true])('consumes completed results once viewed, including completion during viewing (close while running: %s)', async closeWhileRunning => {
    const adapter = new FakeAdapter();
    adapter.archived = archivedTargets(1);
    const pending = deferred<Awaited<ReturnType<RuntimeAdapter['deleteArchivedSession']>>>();
    adapter.deleteArchivedSession.mockImplementation(() => pending.promise);
    await openArchived(adapter);
    fireEvent.click(screen.getByRole('button', {name: '删除全部'}));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: '永久删除'}));
    const progress = await archiveProgress(0, 1);
    expect(progress.closest('.toast-stack')).not.toBeNull();
    fireEvent.click(progress);
    expect(activeToast('neutral')).toBeNull();
    if (closeWhileRunning) {
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: '关闭删除结果', exact: true}));
      await archiveProgress(0, 1);
    }
    await act(async () => pending.resolve({status: 'DELETED', session_id: 'archived-1', cleanup_warning: null}));
    if (closeWhileRunning) {
      fireEvent.click(await archiveProgress(1, 1));
    } else {
      await waitFor(() => expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('1'));
    }
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: '关闭删除结果', exact: true}));
    expect(activeToast('neutral')).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('keeps partial results and quarantine warnings, forgets only confirmed absence, and retries only incomplete targets', async () => {
    const adapter = new FakeAdapter();
    adapter.archived = archivedTargets(6);
    const forget = vi.spyOn(PromptDraftStore.prototype, 'removeSession');
    adapter.deleteArchivedSession.mockImplementation(async id => {
      if (id === 'archived-4') throw new RuntimeApiError('SESSION_DELETE_BUSY', '会话正忙', true);
      if (id === 'archived-6') throw new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', '网络断开', true);
      if (id === 'archived-3') return {status: 'NOT_ARCHIVED', session_id: id, cleanup_warning: {code: 'SESSION_DELETE_QUARANTINED', message: '本条已跳过，请重启 Pulsara'}};
      return {status: id === 'archived-2' ? 'ABSENT' : 'DELETED', session_id: id === 'archived-5' ? 'wrong-id' : id, cleanup_warning: null};
    });
    await openArchived(adapter);
    fireEvent.click(screen.getByRole('button', {name: '删除全部'}));
    adapter.listSessions.mockRejectedValueOnce(new Error('refresh failed'));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: '永久删除'}));
    const resultToast = await archiveProgress(6, 6);
    expect(forget.mock.calls.map(([id]) => id)).toEqual(['archived-1', 'archived-2']);
    fireEvent.click(resultToast);
    expect(screen.getByText('本条已跳过，请重启 Pulsara')).toBeTruthy();
    expect(screen.getByText('会话正忙')).toBeTruthy();
    expect(screen.getByRole('dialog').querySelector('.session-dialog-alert[role="alert"]')).not.toBeNull();
    const retry = screen.getByRole('button', {name: '重试未完成项…'});
    expect(retry.parentElement?.tagName).toBe('HEADER');
    expect(retry.nextElementSibling).toBe(screen.getByRole('button', {name: '关闭删除结果'}));
    expect(screen.getByRole('dialog').querySelector('footer')).toBeNull();
    const heldTargets = ['archived-4', 'archived-5', 'archived-6'];
    fireEvent.click(retry);
    expect(within(screen.getByRole('dialog')).getByRole('heading').textContent).toContain(String(heldTargets.length));
    adapter.deleteArchivedSession.mockImplementation(async id => ({status: 'DELETED', session_id: id, cleanup_warning: null}));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: '永久删除'}));
    await archiveProgress(heldTargets.length, heldTargets.length);
    expect(adapter.deleteArchivedSession.mock.calls.slice(6).map(([id]) => id)).toEqual(heldTargets);
    forget.mockRestore();
  });

  it('stops claiming unsent bulk targets on root unmount and never resumes them in a new app', async () => {
    const adapter = new FakeAdapter();
    adapter.archived = archivedTargets(8);
    const pending = deferred<Awaited<ReturnType<RuntimeAdapter['deleteArchivedSession']>>>();
    adapter.deleteArchivedSession.mockImplementation(() => pending.promise);
    const view = await openArchived(adapter);
    fireEvent.click(screen.getByRole('button', {name: '删除全部'}));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: '永久删除'}));
    expect(adapter.deleteArchivedSession).toHaveBeenCalledTimes(3);
    view.unmount();
    await act(async () => pending.resolve({status: 'DELETED', session_id: 'archived-1', cleanup_warning: null}));
    expect(adapter.deleteArchivedSession).toHaveBeenCalledTimes(3);
    await openArchived(adapter);
    expect(activeToast('neutral')).toBeNull();
    expect(adapter.deleteArchivedSession).toHaveBeenCalledTimes(3);
  });

  it('opens the saved session directly and presents its loading state before connection completes', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [{ ...initialSession, id: 'session:other', title: '最近的其他会话' }, { ...initialSession, live: true }];
    uiPreferences.setItem('pulsara-active-session', initialSession.id);
    const boot = deferred<RuntimeBootstrap>(), pending = deferred<void>();
    vi.spyOn(adapter, 'bootstrap').mockImplementation(() => boot.promise);
    const connect = adapter.connect.bind(adapter);
    vi.spyOn(adapter, 'connect').mockImplementation(async (...args) => { await pending.promise; return connect(...args); });
    const startup = vi.fn();
    render(<PulsaraApp adapter={adapter} onStartupSettled={startup} />);
    expect(screen.getByRole('button', { name: '会话', exact: true }).getAttribute('aria-current')).toBe('page');
    expect(startup).not.toHaveBeenCalled();
    await act(async () => boot.resolve(bootstrap));
    expect(adapter.connect).toHaveBeenCalledExactlyOnceWith(initialSession.id, false, true);
    expect(startup).toHaveBeenCalledOnce();
    expect(screen.getByRole('region', { name: '会话加载页' })).toHaveProperty('textContent', expect.stringContaining(initialSession.title));
    expect(screen.queryByRole('textbox', { name: '发送给 Pulsara' })).toBeNull();
    expect(screen.queryByRole('region', { name: '会话欢迎页' })).toBeNull();
    expect(adapter.createSession).not.toHaveBeenCalled();
    await act(async () => pending.resolve());
    expect(await screen.findByLabelText('发送给 Pulsara')).toBeTruthy();
    expect(screen.getByRole('heading', { name: initialSession.title })).toBeTruthy();
    expect(adapter.connect).toHaveBeenCalledTimes(1);
  });

  it('releases the startup cover into the conversation error state when initialization fails', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [];
    const onStartupSettled = vi.fn();
    vi.spyOn(adapter, 'bootstrap').mockResolvedValue(bootstrap)
      .mockRejectedValueOnce(new RuntimeApiError('START_FAILED', '本地服务启动失败', false));
    render(<PulsaraApp adapter={adapter} onStartupSettled={onStartupSettled} />);
    await screen.findByText('本地服务启动失败');
    expect(onStartupSettled).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', { name: '会话', exact: true }).getAttribute('aria-current')).toBe('page');
    const recovery = screen.getByRole('region', { name: '会话连接状态' });
    fireEvent.click(within(recovery).getByRole('button', { name: '重新连接' }));
    expect(await screen.findByRole('region', { name: '会话欢迎页' })).toBeTruthy();
    expect(adapter.connectCalls).toHaveLength(0);
  });

  it('does not override user navigation when startup completes', async () => {
    const adapter = new FakeAdapter();
    const pending = deferred<RuntimeBootstrap>();
    vi.spyOn(adapter, 'bootstrap').mockImplementation(() => pending.promise);
    render(<PulsaraApp adapter={adapter} />);
    fireEvent.click(screen.getByRole('button', { name: '设置', exact: true }));
    await act(async () => pending.resolve(bootstrap));
    await waitFor(() => expect(adapter.lastConnection).toBeDefined());
    expect(screen.getByRole('button', { name: '设置', exact: true }).getAttribute('aria-current')).toBe('page');
  });

  it('restores the selected session after remounting in the same browser', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions.push({ ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '历史会话' });
    const view = renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('发送给 Pulsara');
    fireEvent.click(screen.getByRole('button', { name: /历史会话.*可恢复/ }));
    await screen.findByRole('heading', { name: '历史会话' });
    expect(uiPreferences.getItem('pulsara-active-session')).toBe('session:hrluejkx3v2ajzf4ec6bb3ierm');
    view.unmount();

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '历史会话' });
    expect(adapter.connectCalls.map(call => call.sessionId)).toEqual([
      'session:bwpogagzox7onyn52iumyctnkq', 'session:hrluejkx3v2ajzf4ec6bb3ierm', 'session:hrluejkx3v2ajzf4ec6bb3ierm',
    ]);
  });

  it('keeps the current session webpage mounted while another session opens and after recalling it', async () => {
    const adapter = new FakeAdapter();
    const createBrowser = vi.fn(async ({ tabId }: { tabId: string }) => ({
      instanceId: `native:${tabId}`, tabId, url: '', pendingUrl: null, title: '', loading: false,
      canGoBack: false, canGoForward: false, error: null, crashed: false,
    }));
    const closeBrowser = vi.fn(async () => {});
    window.pulsaraDesktop = { browser: {
      create: createBrowser, close: closeBrowser, command: vi.fn(async () => {}), onEvent: () => () => {},
    } } as unknown as typeof window.pulsaraDesktop;
    const second = { ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '历史会话' };
    adapter.sessions.push(second);
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('发送给 Pulsara');
    fireEvent.click(screen.getByRole('button', { name: '切换检查器' }));
    fireEvent.click(screen.getByRole('button', { name: '网页', exact: true }));
    const address = await screen.findByRole('textbox', { name: '网页地址' });
    await waitFor(() => expect(createBrowser).toHaveBeenCalledTimes(1));
    const guest = address.closest('.browser-panel')!.querySelector('webview');
    const firstWindow = document.getElementById(initialSession.id)!;
    expect(guest).toBeTruthy();
    const closeConnection = vi.spyOn(adapter.lastConnection!, 'close');
    const opening = deferred<void>();
    const connect = adapter.connect.bind(adapter);
    const connectSpy = vi.spyOn(adapter, 'connect').mockImplementation(async (...args) => {
      await opening.promise;
      return connect(...args);
    });

    fireEvent.click(screen.getByRole('button', { name: /历史会话.*可恢复/ }));
    await waitFor(() => expect(connectSpy).toHaveBeenCalledTimes(1));
    expect(firstWindow.hidden).toBe(false);
    expect(screen.getByRole('textbox', { name: '发送给 Pulsara' })).toBeTruthy();
    expect(screen.getByRole('textbox', { name: '网页地址' })).toBe(address);
    expect(closeConnection).not.toHaveBeenCalled();
    expect(closeBrowser).not.toHaveBeenCalled();

    await act(async () => opening.resolve());
    await waitFor(() => expect(document.getElementById(second.id)?.hidden).toBe(false));
    expect(firstWindow.hidden).toBe(false);
    expect(within(firstWindow).getByRole('textbox', { name: '网页地址' })).toBe(address);
    expect(firstWindow.querySelector('webview')).toBe(guest);
    fireEvent.click(within(screen.getByRole('tablist', { name: '已载入会话' })).getByRole('tab', { name: /准备发布/ }));
    expect(firstWindow.hidden).toBe(false);
    expect(screen.getByRole('textbox', { name: '网页地址' })).toBe(address);
    expect(firstWindow.querySelector('webview')).toBe(guest);
    expect(createBrowser).toHaveBeenCalledTimes(1);
    expect(closeBrowser).not.toHaveBeenCalled();
  });

  it('reports a failed open on its sidebar row and retries without reconnecting the placed session', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions.push({ ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '历史会话' });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('发送给 Pulsara');
    const connectSpy = vi.spyOn(adapter, 'connect').mockRejectedValueOnce(new Error('暂时无法恢复会话'));
    fireEvent.click(screen.getByRole('button', { name: /历史会话.*可恢复/ }));
    const retry = await screen.findByRole('button', { name: /历史会话.*暂时无法恢复会话/ });
    expect(screen.getByRole('heading', { name: '准备发布' })).toBeTruthy();
    expect(screen.getByRole('textbox', { name: '发送给 Pulsara' })).toBeTruthy();
    fireEvent.click(retry);
    await screen.findByRole('heading', { name: '历史会话' });
    await focusedPane().findByRole('textbox', { name: '发送给 Pulsara' });
    expect(connectSpy.mock.calls.map(args => args[0])).toEqual(['session:hrluejkx3v2ajzf4ec6bb3ierm', 'session:hrluejkx3v2ajzf4ec6bb3ierm']);
    expect(screen.queryByRole('button', { name: /历史会话.*暂时无法恢复会话/ })).toBeNull();
  });

  it('opens the actual connection while independent workspace refresh is still pending', async () => {
    const adapter = new FakeAdapter();
    const refresh = deferred<WorkspaceAvailability>();
    adapter.workspaceAvailability.mockImplementation(() => refresh.promise);
    renderWorkbench(<PulsaraApp adapter={adapter} />);

    await screen.findByLabelText('发送给 Pulsara');
    expect(adapter.lastConnection?.closed).toBe(false);
    expect(screen.queryByRole('region', { name: '会话加载页' })).toBeNull();
    expect(screen.queryByRole('button', {name: '重新检查工作目录'})).toBeNull();
    await act(async () => refresh.resolve({path: '/tmp/project', outcome: 'MISSING', reason: 'missing'}));
    expect(await screen.findByRole('button', {name: '重新检查工作目录'})).toBeTruthy();
    expect(screen.queryByLabelText('发送给 Pulsara')).toBeNull();
  });

  it.each(['success', 'error-after-read'] as const)('ignores late %s after selecting a different session', async outcome => {
    const adapter = new FakeAdapter();
    adapter.sessions.push(
      { ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '历史会话' },
      { ...initialSession, id: 'session:agtwi5siitkjqcaje6pp3y6ixu', title: '另一会话' },
    );
    adapter.connectionValues.set('session:agtwi5siitkjqcaje6pp3y6ixu', projection('另一会话的正文'));
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('发送给 Pulsara');
    const opening = deferred<void>();
    const existence = deferred<SessionSummary | null>();
    const connect = adapter.connect.bind(adapter);
    let lateConnection: FakeConnection | undefined;
    vi.spyOn(adapter, 'connect').mockImplementationOnce(async (...args) => {
      await opening.promise;
      if (outcome === 'error-after-read') throw new Error('旧会话恢复失败');
      lateConnection = await connect(...args);
      return lateConnection;
    });
    if (outcome === 'error-after-read') adapter.readSession.mockImplementationOnce(() => existence.promise);
    fireEvent.click(screen.getByRole('button', { name: /历史会话.*可恢复/ }));
    if (outcome === 'error-after-read') {
      await act(async () => opening.resolve());
      expect(adapter.readSession).toHaveBeenCalledWith('session:hrluejkx3v2ajzf4ec6bb3ierm');
    } else {
      await act(async () => {});
    }
    fireEvent.click(screen.getByRole('button', { name: /另一会话.*可恢复/ }));
    await screen.findByText('另一会话的正文');
    await act(async () => {
      if (outcome === 'success') opening.resolve();
      else existence.resolve(adapter.sessions.find(session => session.id === 'session:hrluejkx3v2ajzf4ec6bb3ierm')!);
    });
    expect(screen.getByRole('heading', { name: '另一会话' })).toBeTruthy();
    expect(screen.queryByRole('region', { name: '会话加载页' })).toBeNull();
    expect(screen.queryByText('旧会话恢复失败')).toBeNull();
    expect(focusedPane().getByRole('textbox', { name: '发送给 Pulsara' }).getAttribute('contenteditable')).toBe('true');
    if (outcome === 'success') expect(lateConnection?.closed).toBe(true);
  });

  it('coalesces successive sidebar requests and keeps the previous loaded session alive', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions.push(
      { ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '历史会话' },
      { ...initialSession, id: 'session:agtwi5siitkjqcaje6pp3y6ixu', title: '另一会话' },
    );
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('发送给 Pulsara');
    const original = adapter.lastConnection!;
    act(() => {
      fireEvent.click(screen.getByRole('button', { name: /历史会话.*可恢复/ }));
      fireEvent.click(screen.getByRole('button', { name: /另一会话.*可恢复/ }));
    });
    await screen.findByRole('heading', { name: '另一会话' });
    expect(adapter.connectCalls.map(call => call.sessionId)).toEqual(['session:bwpogagzox7onyn52iumyctnkq', 'session:agtwi5siitkjqcaje6pp3y6ixu']);
    expect(original.closed).toBe(false);
    expect(screen.queryByRole('tab', { name: /历史会话/ })).toBeNull();
  });

  it.each(['missing', 'deleted'] as const)('exits loading when its target is %s', async outcome => {
    const adapter = new FakeAdapter();
    adapter.sessions.push({ ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '历史会话' });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('发送给 Pulsara');
    const opening = deferred<void>();
    const connect = adapter.connect.bind(adapter);
    let lateConnection: FakeConnection | undefined;
    vi.spyOn(adapter, 'connect').mockImplementationOnce(async (...args) => {
      await opening.promise;
      if (outcome === 'missing') throw new Error('会话已不存在');
      lateConnection = await connect(...args);
      return lateConnection;
    });
    fireEvent.click(screen.getByRole('button', { name: /历史会话.*可恢复/ }));
    await act(async () => {});
    if (outcome === 'missing') {
      adapter.readSession.mockResolvedValueOnce(null);
    } else {
      fireEvent.click(await sidebarMenuTrigger('历史会话'));
      fireEvent.click((await screen.findAllByRole('menuitem', { name: '删除会话…' })).at(-1)!);
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /^(停止并删除|永久删除)$/ }));
      await findToast('success');
    }
    await act(async () => opening.resolve());
    expect(screen.queryByRole('region', { name: '会话加载页' })).toBeNull();
    expect(screen.queryByLabelText('历史会话 更多操作')).toBeNull();
    expect(screen.getByRole('heading', { name: '准备发布' })).toBeTruthy();
    if (outcome === 'deleted') expect(lateConnection?.closed).toBe(true);
  });

  it('shows canonical ROOT interruption instead of treating idle as completed', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(), isRunning: false, activeTurnId: undefined,
      control: { latest_root_turn: {
        turn_id: 'turn-interrupted', status: 'INTERRUPTED',
        terminal_reason: 'FOREGROUND_EXECUTION_INTERRUPTED',
      } },
    };
    adapter.connectionValue.interruptionNotices = [{ownerKind: "EXECUTED_TURN", ownerId: "turn-interrupted", reason: "FOREGROUND_EXECUTION_INTERRUPTED", terminalAtUtc: "2026-10-05T00:00:00Z", displayAfterEntrySequence: 1, displayAfterMessageId: adapter.connectionValue.messages[0].id}];
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const notice = await screen.findByRole('button', {name:'查看中断详情'});
    expect(notice.closest('[data-interruption-owner]')?.getAttribute('data-interruption-owner')).toBe('EXECUTED_TURN:turn-interrupted');
    expect(notice.closest('.runtime-banner')).toBeNull();
    const workbench = screen.getByRole('region', { name: '会话工作台' });
    const titlebar = workbench.closest('.session-canvas-window')!.querySelector('header')!;
    expect(titlebar.querySelector('.live-badge--interrupted')).not.toBeNull();
    expect(within(workbench).queryByText('FOREGROUND_EXECUTION_INTERRUPTED')).toBeNull();
  });

  it('opens the real workbench state supplied by its adapter', async () => {
    renderWorkbench(<PulsaraApp adapter={new FakeAdapter()} />);
    expect(await screen.findByRole('heading', { name: '准备发布' })).toBeTruthy();
    expect(screen.getByLabelText('发送给 Pulsara')).toBeTruthy();
    const todo = await screen.findByLabelText('TODO清单');
    const items = within(todo).getAllByRole('listitem');
    expect(items.map(item => item.classList.contains('todo-dock__item--in-progress'))).toEqual([false, true]);
    expect(items[0].classList.contains('todo-dock__item--completed')).toBe(true);
    expect(screen.getByRole('button', {name:'收起TODO清单'}).getAttribute('aria-controls')).toBe(todo.id);
    expect(screen.getByText('检查实现')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '收起TODO清单' }));
    expect(screen.queryByLabelText('TODO清单')).toBeNull();
    expect(screen.getByRole('button', { name: '展开TODO清单' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '添加附件' })).toBeNull();
    expect(within(screen.getByRole('navigation', {name:'主要功能'})).getByRole('button', {name:'能力'})).toBeTruthy();
    expect(screen.getByRole('button', { name: '记忆' })).toBeTruthy();
  });

  it('keeps the full session catalog in the composer and user-owned capabilities on the first-class page', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);

    fireEvent.click(await screen.findByRole('button', { name: '添加文件、技能或规划' }));
    const skillButton = await screen.findByRole('button', { name: '选择技能' });
    fireEvent.click(skillButton);
    fireEvent.click(screen.getByRole('button', { name: /\/pdf/ }));
    expect((await screen.findByLabelText('技能：pdf')).getAttribute('data-skill-reference')).toBe('/pdf');
    expect(screen.getByLabelText('发送给 Pulsara').textContent).toBe('pdf ');

    fireEvent.click(within(screen.getByRole('navigation', {name:'主要功能'})).getByRole('button', {name:'能力'}));
    expect(await screen.findByRole('heading', { name: '能力' })).toBeTruthy();
    expect(await screen.findByText('Personal Tools')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '查看 Personal Tools' }));
    const stats = screen.getByText('Personal Tools').closest('article')!.querySelectorAll('.capability-detail-stats strong');
    const plugin = userCapabilitySnapshot.plugins.items[0]!;
    expect(Array.from(stats, item => Number(item.textContent))).toEqual([plugin.skillCount, plugin.mcpCount, plugin.hookCount]);
    expect(screen.getByRole('switch', { name: '关闭 Personal Tools' }).getAttribute('aria-checked')).toBe('true');
    expect(screen.queryByText('/Users/test/.pulsara/plugins/personal-tools')).toBeNull();
    fireEvent.click(screen.getByRole('tab', { name: /技能/ }));
    const skillSwitch = await screen.findByRole('switch', { name: '关闭 personal-pdf' });
    expect(skillSwitch.getAttribute('aria-checked')).toBe('true');
    fireEvent.click(skillSwitch);
    expect(adapter.setUserSkillEnabled).toHaveBeenCalledWith(
      '/Users/test/.agents/skills/personal-pdf/SKILL.md',
      false,
    );
    expect(await screen.findByRole('switch', { name: '开启 personal-pdf' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '用于下一轮' })).toBeNull();
    fireEvent.click(screen.getByRole('tab', { name: /MCP/ }));
    expect(await screen.findByText('个人文档')).toBeTruthy();
    expect(screen.queryByText('本地文档')).toBeNull();
    expect(adapter.inspectCapabilities).toHaveBeenCalledWith('session:bwpogagzox7onyn52iumyctnkq');
    expect(adapter.inspectUserCapabilities).toHaveBeenCalledWith(expect.any(AbortSignal));
  });

  it('manages directory capabilities in the session inspector and keeps inherited rows read-only', async () => {
    const adapter = new FakeAdapter();
    const projectSkill: CapabilitySnapshot['skills']['items'][number] = {
      id: 'pulsara:project-review',
      name: 'project-review',
      description: '检查当前项目。',
      location: '.pulsara/skills/project-review/SKILL.md',
      path: '/tmp/pulsara_agent/.pulsara/skills/project-review/SKILL.md',
      source: 'workspace',
      editable: true,
      enabled: true,
      effective: true,
      configured: false,
      authoringNotes: [],
    };
    const projectMcp: CapabilitySnapshot['mcp']['servers'][number] = {
      ...capabilitySnapshot.mcp.servers[0],
      id: 'project-docs',
      name: '项目文档',
      source: 'workspace',
      editable: true,
      configIdentity: 'project-config-v1',
      enabled: true,
      configuredEnabled: true,
      transport: { kind: 'http', summary: 'https://example.com/mcp', detail: 'https://example.com/mcp' },
    };
    const projectSnapshot: CapabilitySnapshot = {
      ...capabilitySnapshot,
      skills: {
        ...capabilitySnapshot.skills,
        items: [projectSkill, ...capabilitySnapshot.skills.items],
      },
      mcp: {
        ...capabilitySnapshot.mcp,
        servers: [projectMcp, ...capabilitySnapshot.mcp.servers],
      },
    };
    adapter.inspectCapabilities.mockResolvedValue(projectSnapshot);
    adapter.setProjectSkillEnabled.mockResolvedValue({
      operation: { status: 'DISABLED', success: true, message: '项目技能已关闭。', details: [] },
      adoption: { scope: 'workspace', pendingSessions: 1, when: 'next-provider-dispatch' },
      capabilities: {
        ...projectSnapshot,
        adoption: { scope: 'workspace', pending: true, when: 'next-provider-dispatch' },
        skills: {
          ...projectSnapshot.skills,
          items: projectSnapshot.skills.items.map((item) => (
            item.id === projectSkill.id ? { ...item, enabled: false } : item
          )),
        },
      },
    });

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    await waitFor(() => expect(adapter.inspectCapabilities).toHaveBeenCalledWith('session:bwpogagzox7onyn52iumyctnkq'));
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));

    const projectSwitch = await within(inspector).findByRole('switch', { name: '关闭 project-review' });
    fireEvent.click(projectSwitch);
    await waitFor(() => expect(adapter.setProjectSkillEnabled).toHaveBeenCalledWith(
      'session:bwpogagzox7onyn52iumyctnkq',
      'pulsara:project-review',
      false,
    ));
    await waitFor(() => expect(projectSwitch.getAttribute('aria-checked')).toBe('false'));
    expect(inspector.querySelector('.task-inventory-notice')).toBeNull();
    expect(within(inspector).queryByRole('switch', { name: /pdf/ })).toBeNull();

    fireEvent.click(within(inspector).getByRole('tab', { name: /MCP/ }));
    expect(await within(inspector).findByText('项目文档')).toBeTruthy();
    expect(within(inspector).getByRole('switch', { name: '关闭 项目文档' })).toBeTruthy();
    expect(within(inspector).queryByRole('switch', { name: /本地文档/ })).toBeNull();
  });

  it('keeps ordinary Skill overrides quiet and explains precedence on the info icon', async () => {
    const adapter = new FakeAdapter();
    const hiddenPath = '/Users/test/source/src/pulsara_agent/bundled_skills/pdf/SKILL.md';
    const hiddenWinner = '/Users/test/.pulsara/skills/pdf/SKILL.md';
    adapter.inspectCapabilities.mockResolvedValue({
      ...capabilitySnapshot,
      skills: {
        ...capabilitySnapshot.skills,
        issues: [{
          kind: 'shadowed',
          title: 'pdf 使用了优先级更高的版本',
          path: hiddenPath,
          details: [`当前使用：${hiddenWinner}`],
        }],
        details: ['internal producer unavailable'],
      },
    });

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));

    await waitFor(() => expect(adapter.inspectCapabilities).toHaveBeenCalled());
    expect(within(inspector).queryByText(/pdf 使用了优先级更高的版本/)).toBeNull();
    const rules = within(inspector).getByRole('button', { name: '技能覆盖规则' });
    expect(screen.queryByRole('tooltip')).toBeNull();
    fireEvent.mouseEnter(rules);
    const tooltip = screen.getByRole('tooltip');
    expect(tooltip.parentElement).toBe(document.body);
    expect(rules.getAttribute('aria-describedby')).toBe(tooltip.id);
    const tiers = within(tooltip).getAllByRole('listitem');
    expect(tiers[0].parentElement?.tagName).toBe('OL');
    expect(tiers[0].textContent).toContain('.pulsara/skills');
    expect(tiers[1].textContent).toContain('.agents/skills');
    expect(within(tiers[2]).getByRole('link').getAttribute('href')).toBe('#pulsara-home');
    expect(tiers[3].textContent).toContain('.agents/skills');
    expect(new Set(tiers.map(tier => tier.textContent)).size).toBe(7);
    fireEvent.mouseLeave(rules);
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
    fireEvent.focus(rules);
    expect(screen.getByRole('tooltip')).toBeTruthy();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('tooltip')).toBeNull();
    expect(inspector.querySelector('.task-inventory-notice--error')).not.toBeNull();
    expect(within(inspector).queryByText(hiddenPath, { exact: false })).toBeNull();
    expect(within(inspector).queryByText(hiddenWinner, { exact: false })).toBeNull();
    expect(within(inspector).queryByText(/internal producer unavailable/)).toBeNull();
    fireEvent.mouseEnter(rules);
    fireEvent.click(within(screen.getByRole('tooltip')).getByRole('link', { name: '用户级 Pulsara 目录' }));
    expect(screen.queryByRole('tooltip')).toBeNull();
    const homeSetting = screen.getByRole('region', { name: 'Pulsara 家目录' });
    expect(screen.getByRole('button', {name:'通用'}).classList.contains('is-active')).toBe(false);
    expect(screen.getByRole('button', { name: '本地服务', current: 'page' })).toBeTruthy();
    expect(homeSetting.classList.contains('is-highlighted')).toBe(true);
    expect(document.activeElement).toBe(homeSetting);
    const homePath = within(homeSetting).getByRole('textbox', { name: 'Pulsara 家目录' });
    expect(homePath).toHaveProperty('value', '/Users/test/custom-pulsara-home');
    expect(homePath).toHaveProperty('disabled', true);
    fireEvent.animationEnd(homeSetting);
    await waitFor(() => expect(homeSetting.classList.contains('is-highlighted')).toBe(false), { timeout: 3000 });
  });

  it('keeps disabled or shadowed skills out of the composer suggestions', async () => {
    const adapter = new FakeAdapter();
    adapter.inspectCapabilities.mockResolvedValue({
      ...capabilitySnapshot,
      skills: {
        ...capabilitySnapshot.skills,
        items: [{
          id: 'pulsara:disabled-review',
          name: 'disabled-review',
          description: '当前目录中已停用的技能。',
          location: '.pulsara/skills/disabled-review/SKILL.md',
          path: '/tmp/pulsara_agent/.pulsara/skills/disabled-review/SKILL.md',
          source: 'workspace',
          editable: true,
          enabled: false,
          effective: false,
          configured: false,
          authoringNotes: [],
        }],
      },
    });

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    await waitFor(() => expect(adapter.inspectCapabilities).toHaveBeenCalledWith('session:bwpogagzox7onyn52iumyctnkq'));
    await waitFor(() => expect(screen.queryByRole('button', { name: '选择技能' })).toBeNull());
  });

  it('renders the project capability dialog above the app and isolates its background', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    const addButton = await within(inspector).findByRole('button', { name: '添加' });
    addButton.focus();
    fireEvent.click(addButton);

    const dialog = await screen.findByRole('dialog', { name: '导入技能' });
    expect(inspector.contains(dialog)).toBe(false);
    const application = document.querySelector<HTMLElement>('main.pulsara-shell');
    expect(application?.inert).toBe(true);
    fireEvent.keyDown(window, {key: 'Escape'});
    expect(application?.inert).toBe(false);
    fireEvent.click(within(inspector).getByRole('tab', { name: /MCP/ }));
    fireEvent.click(addButton);
    const mcpDialog = await screen.findByRole('dialog', { name: '添加 MCP 服务' });
    expect(inspector.contains(mcpDialog)).toBe(false);
    expect((within(mcpDialog).getByRole('checkbox', { name: '也向委派 Agent 提供' }) as HTMLInputElement).checked).toBe(true);

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: '导入技能' })).toBeNull();
    expect(screen.queryByRole('dialog', { name: '添加 MCP 服务' })).toBeNull();
    expect(application?.inert).toBe(false);
    await waitFor(() => expect(document.activeElement).toBe(addButton));
  });

  it.each([
    ['skills', '添加', '导入技能', '技能'],
    ['mcp', '添加', '添加 MCP 服务', 'MCP'],
    ['mcp', '导入 MCP', '导入 MCP 配置', 'MCP'],
  ])('opens %s / %s with a scope notice linking to the matching user capability tab', async (kind, action, dialogName, label) => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    if (kind === 'mcp') fireEvent.click(await within(inspector).findByRole('tab', { name: /MCP/ }));
    fireEvent.click(await within(inspector).findByRole('button', { name: action, exact: true }));
    await screen.findByRole('dialog', { name: dialogName });
    const link = screen.getByRole('link', { name: '能力页' });
    expect(link.getAttribute('href')).toBe(`#capabilities/${kind}`);
    expect(link.closest('.toast-stack')).not.toBeNull();
    expect(link.closest('button')).toBeNull();
    fireEvent.click(link);
    await screen.findByRole('heading', { name: '能力' });
    const selected = screen.getByRole('tab', { name: new RegExp(`^${label} `) });
    expect(selected.getAttribute('aria-selected')).toBe('true');
    expect(screen.queryByRole('dialog', { name: dialogName })).toBeNull();
    expect(Boolean(document.querySelector<HTMLElement>('main.pulsara-shell')?.inert)).toBe(false);
    await waitFor(() => expect(adapter.inspectUserCapabilities).toHaveBeenCalled());
  });

  it('retargets the scope notice link after the user has already opened another capability tab', async () => {
    renderWorkbench(<PulsaraApp adapter={new FakeAdapter()} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(await within(inspector).findByRole('button', { name: '添加', exact: true }));
    await screen.findByRole('dialog', { name: '导入技能' });
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.click(within(screen.getByRole('navigation', {name:'主要功能'})).getByRole('button', {name:'能力', exact:true}));
    await screen.findByRole('heading', { name: '能力' });
    fireEvent.click(screen.getByRole('tab', { name: /^MCP / }));
    fireEvent.click(screen.getByRole('link', { name: '能力页' }));
    expect(screen.getByRole('tab', { name: /^技能 / }).getAttribute('aria-selected')).toBe('true');
  });

  it.each(['skill', 'mcp-import', 'mcp-create'] as const)(
    'submits %s from the sidebar to the selected directory, preserves rejected drafts, and permits retry', async entry => {
      const adapter = new FakeAdapter();
      const rejected = '同名能力已存在，请更换名称。';
      const skillCandidate = {sourcePath: '/tmp/sidebar-skill', name: 'sidebar-skill', description: '检查当前目录', valid: true, details: []};
      adapter.previewSkillImport.mockResolvedValue([skillCandidate]);
      vi.spyOn(adapter as RuntimeAdapter, 'previewMcpImport').mockResolvedValue([
        {server_id: 'sidebar-mcp', transport: 'stdio', fields: [], notices: [], issues: []},
      ]);
      const skillSuccess = await adapter.installSkill(initialSession.id, skillCandidate);
      adapter.installSkill.mockClear();
      adapter.installSkill.mockResolvedValueOnce({
        ...skillSuccess, installation: {...skillSuccess.installation, installed: false, message: rejected},
      }).mockResolvedValueOnce(skillSuccess);
      const mcpSuccess = {
        operation: {status: 'ADDED', success: true, message: '添加成功', details: []},
        adoption: {scope: 'workspace', pendingSessions: 1, when: 'next-provider-dispatch'},
        capabilities: capabilitySnapshot,
      } satisfies ProjectCapabilityMutationResult;
      const mcpFailure = {...mcpSuccess, operation: {...mcpSuccess.operation, success: false, message: rejected}};
      adapter.createProjectMcp.mockResolvedValueOnce(mcpFailure).mockResolvedValueOnce(mcpSuccess);
      adapter.importProjectMcp.mockResolvedValueOnce(mcpFailure).mockResolvedValueOnce(mcpSuccess);

      renderWorkbench(<PulsaraApp adapter={adapter} />);
      const inspector = await openSessionWorkspace();
      fireEvent.click(within(inspector).getByRole('button', {name: '能力'}));
      if (entry !== 'skill') fireEvent.click(await within(inspector).findByRole('tab', {name: /MCP/}));
      fireEvent.click(await within(inspector).findByRole('button', {name: entry === 'mcp-import' ? '导入 MCP' : '添加', exact: true}));
      const dialog = await screen.findByRole('dialog');
      let submit: HTMLElement;
      if (entry === 'skill') {
        adapter.pickWorkspaceDirectory.mockResolvedValueOnce(skillCandidate.sourcePath);
        fireEvent.click(within(dialog).getByRole('button', {name: '来源目录 选择目录'}));
        await within(dialog).findByRole('button', {name: `来源目录 ${skillCandidate.sourcePath}`});
        fireEvent.click(within(dialog).getByRole('button', {name: '读取预览'}));
        await within(dialog).findByLabelText('安装名称');
        submit = within(dialog).getByRole('button', {name: '安装所选技能'});
      } else if (entry === 'mcp-import') {
        fireEvent.change(within(dialog).getByLabelText('配置内容'), {target: {value: '{"mcpServers":{"sidebar-mcp":{"command":"fixture"}}}'}});
        fireEvent.click(within(dialog).getByRole('button', {name: '读取预览'}));
        await within(dialog).findByLabelText('选择服务（分别导入）');
        submit = within(dialog).getByRole('button', {name: '确认导入此服务'});
      } else {
        fireEvent.change(within(dialog).getByLabelText('服务 ID'), {target: {value: 'sidebar-mcp'}});
        fireEvent.change(within(dialog).getByLabelText('服务地址'), {target: {value: 'https://example.org/mcp'}});
        fireEvent.change(within(dialog).getByLabelText('认证方式'), {target: {value: 'bearer'}});
        fireEvent.change(within(dialog).getByLabelText('Token'), {target: {value: 'sidebar-test-secret'}});
        submit = within(dialog).getByRole('button', {name: '保存连接'});
      }
      fireEvent.click(submit);
      await screen.findByText(rejected);
      expect(screen.getByRole('dialog')).toBe(dialog);
      if (entry === 'skill') expect(within(dialog).getByLabelText('安装名称')).toHaveProperty('disabled', false);
      expect(within(dialog).queryByRole('button', {name: '已导入'})).toBeNull();
      await waitFor(() => expect(submit).toHaveProperty('disabled', false));
      fireEvent.click(submit);

      if (entry === 'skill') {
        await waitFor(() => expect(within(dialog).queryByLabelText('安装名称')).toBeNull());
        expect(within(dialog).getByRole('checkbox')).toHaveProperty('disabled', true);
        expect(adapter.previewSkillImport).toHaveBeenCalledExactlyOnceWith(skillCandidate.sourcePath);
        expect(adapter.installSkill).toHaveBeenLastCalledWith(initialSession.id, skillCandidate);
        expect(adapter.installSkill).toHaveBeenCalledTimes(2);
      } else if (entry === 'mcp-import') {
        expect(await within(dialog).findByRole('button', {name: '已导入'})).toHaveProperty('disabled', true);
        expect(adapter.importProjectMcp).toHaveBeenCalledTimes(2);
        expect(adapter.importProjectMcp).toHaveBeenLastCalledWith(initialSession.id, {
          content: '{"mcpServers":{"sidebar-mcp":{"command":"fixture"}}}', shape: 'auto',
          selected_server_id: 'sidebar-mcp', classifications: {}, values: {},
        });
      } else {
        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        expect(adapter.createProjectMcp).toHaveBeenCalledTimes(2);
        expect(adapter.createProjectMcp).toHaveBeenLastCalledWith(initialSession.id, expect.objectContaining({
          serverId: 'sidebar-mcp', config: expect.objectContaining({transport: expect.objectContaining({endpoint: 'https://example.org/mcp'})}),
          secretChanges: [{binding: {owner: {kind: 'local', scope_key: capabilitySnapshot.credentialScopeKey, server_id: 'sidebar-mcp', plugin_id: null}, name: 'bearer'}, value: 'sidebar-test-secret'}],
        }));
      }
      expect(adapter.installUserSkill).not.toHaveBeenCalled();
      expect(adapter.importUserMcp).not.toHaveBeenCalled();
      expect(adapter.createUserMcp).not.toHaveBeenCalled();
    },
  );

  it('keeps the project capability dialog open while its mutation is saving', async () => {
    const adapter = new FakeAdapter();
    adapter.previewSkillImport.mockResolvedValue([{sourcePath: '/tmp/market-skill', name: 'market-skill', description: 'A portable skill', valid: true, details: []}]);
    let finishInstallation!: (value: Awaited<ReturnType<FakeAdapter['installSkill']>>) => void;
    adapter.installSkill.mockImplementation(() => new Promise((resolve) => {
      finishInstallation = resolve;
    }));

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    const addButton = await within(inspector).findByRole('button', { name: '添加' });
    fireEvent.click(addButton);
    const dialog = await screen.findByRole('dialog', { name: '导入技能' });
    adapter.pickWorkspaceDirectory.mockResolvedValueOnce('/tmp/market-skill');
    fireEvent.click(within(dialog).getByRole('button', { name: '来源目录 选择目录' }));
    await within(dialog).findByRole('button', { name: '来源目录 /tmp/market-skill' });
    fireEvent.click(within(dialog).getByRole('button', { name: '读取预览' }));
    await within(dialog).findByLabelText('安装名称');
    fireEvent.click(within(dialog).getByRole('button', { name: '安装所选技能' }));

    await waitFor(() => expect(dialog.getAttribute('aria-busy')).toBe('true'));
    expect((addButton as HTMLButtonElement).disabled).toBe(true);
    for (const closeButton of within(dialog).getAllByRole('button', { name: '关闭' })) {
      expect((closeButton as HTMLButtonElement).disabled).toBe(true);
      fireEvent.click(closeButton);
    }
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.getByRole('dialog', { name: '导入技能' })).toBeTruthy();
    expect(adapter.installSkill).toHaveBeenCalledWith('session:bwpogagzox7onyn52iumyctnkq', {sourcePath: '/tmp/market-skill', name: 'market-skill', description: 'A portable skill', valid: true, details: []});

    await act(async () => finishInstallation({
      installation: {
        status: 'INSTALLED',
        installed: true,
        message: '技能已经安装。',
        sourcePath: '/tmp/market-skill',
        destinationPath: '/tmp/pulsara_agent/.pulsara/skills/market-skill',
        details: [],
      },
      adoption: { scope: 'workspace', pendingSessions: 1, when: 'next-provider-dispatch' },
      capabilities: capabilitySnapshot,
    }));
    expect(within(dialog).queryByLabelText('安装名称')).toBeNull();
    expect(within(dialog).getByRole('checkbox')).toHaveProperty('disabled', true);
    fireEvent.keyDown(window, {key: 'Escape'});
    expect(screen.queryByRole('dialog', { name: '导入技能' })).toBeNull();
  });

  it('refreshes project skills after model management settles without a cached pending adoption', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    await waitFor(() => expect(adapter.inspectCapabilities).toHaveBeenCalledWith('session:bwpogagzox7onyn52iumyctnkq'));
    expect(screen.queryByRole('switch', {name: '关闭 boundary-probe'})).toBeNull();
    adapter.inspectCapabilities.mockResolvedValue({
      ...capabilitySnapshot,
      skills: {...capabilitySnapshot.skills, items: [{
        ...capabilitySnapshot.skills.items[0]!,
        id: 'boundary-probe', name: 'boundary-probe', source: 'workspace',
        editable: true, path: '/tmp/pulsara_agent/.pulsara/skills/boundary-probe/SKILL.md',
      }]},
    });
    adapter.inspectCapabilities.mockClear();
    await act(async () => adapter.lastConnection?.emit({
      ...projection('Skill installed'), isRunning: false, eventSequence: 2,
      messages: [{id: 'managed-skill', role: 'assistant', time: '现在', body: 'Skill installed',
        status: 'completed', traces: [{id: 'install', kind: 'tool', toolName: 'manage_capability',
          title: '管理扩展能力', subtitle: '配置变更已应用', status: 'completed',
          resultText: '{"status":"APPLIED","adoption":{"status":"RELOADED"}}'}]}],
    }));
    expect(await within(inspector).findByRole('switch', {name: '关闭 boundary-probe'})).toBeTruthy();
    expect(adapter.inspectCapabilities).toHaveBeenCalledWith('session:bwpogagzox7onyn52iumyctnkq');
  });

  it('refreshes a stale MCP snapshot after a rejected project mutation', async () => {
    const adapter = new FakeAdapter();
    const projectMcp: CapabilitySnapshot['mcp']['servers'][number] = {
      ...capabilitySnapshot.mcp.servers[0]!,
      id: 'project-docs',
      name: '项目文档',
      source: 'workspace',
      editable: true,
      configIdentity: 'approval-v1',
      transport: { kind: 'http', summary: 'https://example.com/mcp', detail: 'https://example.com/mcp' },
    };
    const projectSnapshot = {
      ...capabilitySnapshot,
      mcp: { ...capabilitySnapshot.mcp, servers: [projectMcp] },
    };
    adapter.inspectCapabilities.mockResolvedValue(projectSnapshot);
    adapter.setProjectMcpEnabled.mockRejectedValueOnce(new Error('项目能力已经变化，正在读取最新状态。'));

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(await within(inspector).findByRole('tab', { name: /MCP/ }));
    adapter.inspectCapabilities.mockClear();
    fireEvent.click(await within(inspector).findByRole('switch', { name: '关闭 项目文档' }));

    await waitFor(() => expect(adapter.setProjectMcpEnabled).toHaveBeenCalled());
    await waitFor(() => expect(adapter.inspectCapabilities).toHaveBeenCalledWith('session:bwpogagzox7onyn52iumyctnkq'));
  });

  it('shows a durable adoption warning and the actual production MCP failure reasons', async () => {
    const adapter = new FakeAdapter();
    adapter.inspectCapabilities.mockResolvedValue({
      ...capabilitySnapshot,
      adoption: {
        ...capabilitySnapshot.adoption,
        attention: 'PROJECT_MCP_ADOPTION_INCOMPLETE',
      },
      mcp: {
        ...capabilitySnapshot.mcp,
        servers: [
          {
            ...capabilitySnapshot.mcp.servers[0]!,
            id: 'protocol-failure',
            name: '协议样本',
            source: 'workspace',
            editable: true,
            configIdentity: 'project-config-protocol',
            status: 'failed',
            hasFailure: true,
            failureCategory: 'McpProtocolConformanceError',
          },
          {
            ...capabilitySnapshot.mcp.servers[0]!,
            id: 'transport-failure',
            name: '连接样本',
            source: 'workspace',
            editable: true,
            configIdentity: 'project-config-transport',
            status: 'failed-retryable',
            hasFailure: true,
            failureCategory: 'McpTransportOperationError',
          },
        ],
      },
    });

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    await waitFor(() => expect(inspector.querySelector('.task-inventory-notice--error')?.textContent).toContain('MCP'));
    fireEvent.click(within(inspector).getByRole('tab', { name: /MCP/ }));
    const warnings = inspector.querySelectorAll('.task-inventory-notice--error');
    expect(warnings).toHaveLength(2);
    const diagnostics = warnings[1].querySelector('small')!.textContent!;
    expect(diagnostics).toContain('协议样本');
    expect(diagnostics).toContain('连接样本');
    expect(diagnostics).not.toContain('McpProtocolConformanceError');
    expect(diagnostics).not.toContain('McpTransportOperationError');
  });

  it('does not describe a general project capability adoption failure as an MCP-only problem', async () => {
    const adapter = new FakeAdapter();
    adapter.inspectCapabilities.mockResolvedValue({
      ...capabilitySnapshot,
      adoption: {
        ...capabilitySnapshot.adoption,
        attention: 'PROJECT_CAPABILITY_ADOPTION_FAILED',
      },
    });

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    await waitFor(() => expect(inspector.querySelector('.task-inventory-notice--error')).not.toBeNull());
    expect(inspector.querySelector('.task-inventory-notice--error')!.textContent).not.toContain('MCP');
  });

  it('does not let an older capability inspection overwrite a completed mutation', async () => {
    const adapter = new FakeAdapter();
    const projectMcp: CapabilitySnapshot['mcp']['servers'][number] = {
      ...capabilitySnapshot.mcp.servers[0]!,
      id: 'project-docs',
      name: '项目文档',
      source: 'workspace',
      editable: true,
      configIdentity: 'approval-v1',
      enabled: true,
      configuredEnabled: true,
      effective: true,
      status: 'connecting',
      transport: {
        kind: 'http',
        summary: 'https://example.com/mcp',
        detail: 'https://example.com/mcp',
      },
    };
    const inspectingSnapshot: CapabilitySnapshot = {
      ...capabilitySnapshot,
      mcp: { ...capabilitySnapshot.mcp, servers: [projectMcp] },
    };
    let resolveOlderInspection!: (snapshot: CapabilitySnapshot) => void;
    const olderInspection = new Promise<CapabilitySnapshot>((resolve) => {
      resolveOlderInspection = resolve;
    });
    adapter.inspectCapabilities
      .mockResolvedValueOnce(inspectingSnapshot)
      .mockReturnValue(olderInspection);
    adapter.setProjectMcpEnabled.mockResolvedValue({
      operation: { status: 'DISABLED', success: true, message: '项目 MCP 已关闭。', details: [] },
      adoption: { scope: 'workspace', pendingSessions: 1, when: 'next-provider-dispatch' },
      capabilities: {
        ...inspectingSnapshot,
        mcp: {
          ...inspectingSnapshot.mcp,
          servers: [{
            ...projectMcp,
            configIdentity: 'approval-v2',
            enabled: false,
            configuredEnabled: false,
            effective: false,
            status: 'disabled',
          }],
        },
      },
    });

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(await within(inspector).findByRole('tab', { name: /MCP/ }));
    expect((await within(inspector).findByRole('switch', {name:'关闭 项目文档'})).getAttribute('aria-checked')).toBe('true');
    await waitFor(
      () => expect(adapter.inspectCapabilities).toHaveBeenCalledTimes(2),
      { timeout: 1800 },
    );

    fireEvent.click(within(inspector).getByRole('switch', { name: '关闭 项目文档' }));
    expect(await within(inspector).findByRole('switch', { name: '开启 项目文档' })).toBeTruthy();
    await act(async () => resolveOlderInspection(inspectingSnapshot));
    expect(within(inspector).getByRole('switch', { name: '开启 项目文档' })).toBeTruthy();
  });

  it('does not paint a completed capability mutation onto a newly selected session', async () => {
    const adapter = new FakeAdapter();
    const secondSession: SessionSummary = {
      ...initialSession,
      id: 'session:hrluejkx3v2ajzf4ec6bb3ierm',
      title: '另一个会话',
      live: false,
      workspace: {
        id: 'workspace',
        name: 'pulsara_agent',
        path: '/tmp/pulsara_agent',
        kind: 'project',
      },
    };
    adapter.sessions = [initialSession, secondSession];
    const projectSkill: CapabilitySnapshot['skills']['items'][number] = {
      id: 'pulsara:project-review',
      name: 'project-review',
      description: '检查当前项目。',
      location: '.pulsara/skills/project-review/SKILL.md',
      path: '/tmp/pulsara_agent/.pulsara/skills/project-review/SKILL.md',
      source: 'workspace',
      editable: true,
      enabled: true,
      effective: true,
      configured: false,
      authoringNotes: [],
    };
    const firstSnapshot: CapabilitySnapshot = {
      ...capabilitySnapshot,
      sessionId: 'session:bwpogagzox7onyn52iumyctnkq',
      skills: { ...capabilitySnapshot.skills, items: [projectSkill] },
    };
    adapter.inspectCapabilities.mockImplementation(async (sessionId: string) => (
      sessionId === 'session:bwpogagzox7onyn52iumyctnkq'
        ? firstSnapshot
        : { ...capabilitySnapshot, sessionId: 'session:hrluejkx3v2ajzf4ec6bb3ierm' }
    ));
    let finishMutation!: (value: ProjectCapabilityMutationResult) => void;
    adapter.setProjectSkillEnabled.mockImplementation(() => (
      new Promise<ProjectCapabilityMutationResult>((resolve) => { finishMutation = resolve; })
    ));

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(await within(inspector).findByRole('switch', { name: '关闭 project-review' }));
    fireEvent.click(screen.getByRole('button', { name: sessionItemName(/另一个会话/) }));
    await screen.findByRole('heading', { name: '另一个会话' });

    await act(async () => {
      finishMutation({
        operation: { status: 'DISABLED', success: true, message: '项目技能已关闭。', details: [] },
        adoption: { scope: 'workspace', pendingSessions: 1, when: 'next-provider-dispatch' },
        capabilities: {
          ...firstSnapshot,
          skills: { ...firstSnapshot.skills, items: [{ ...projectSkill, enabled: false }] },
        },
      });
    });
    const secondInspector = await openSessionWorkspace();
    fireEvent.click(within(secondInspector).getByRole('button', { name: '能力' }));
    expect(within(secondInspector).queryByText('project-review')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /准备发布.*已载入/ }));
    expect(await within(inspector).findByRole('switch', { name: '开启 project-review' })).toBeTruthy();
  });

  it('does not let a rejected mutation from an old session retire the new session inspection', async () => {
    const adapter = new FakeAdapter();
    const secondSession: SessionSummary = {
      ...initialSession,
      id: 'session:hrluejkx3v2ajzf4ec6bb3ierm',
      title: '新的能力会话',
      live: false,
      workspace: {
        id: 'workspace',
        name: 'pulsara_agent',
        path: '/tmp/pulsara_agent',
        kind: 'project',
      },
    };
    adapter.sessions = [initialSession, secondSession];
    const projectMcp: CapabilitySnapshot['mcp']['servers'][number] = {
      ...capabilitySnapshot.mcp.servers[0]!,
      id: 'project-docs',
      name: '项目文档',
      source: 'workspace',
      editable: true,
      configIdentity: 'approval-v1',
      transport: { kind: 'http', summary: 'https://example.com/mcp', detail: 'https://example.com/mcp' },
    };
    const firstSnapshot: CapabilitySnapshot = {
      ...capabilitySnapshot,
      sessionId: 'session:bwpogagzox7onyn52iumyctnkq',
      mcp: { ...capabilitySnapshot.mcp, servers: [projectMcp] },
    };
    let finishSecondInspection!: (value: CapabilitySnapshot) => void;
    const secondInspection = new Promise<CapabilitySnapshot>((resolve) => {
      finishSecondInspection = resolve;
    });
    adapter.inspectCapabilities.mockImplementation((sessionId: string) => (
      sessionId === 'session:bwpogagzox7onyn52iumyctnkq' ? Promise.resolve(firstSnapshot) : secondInspection
    ));
    let rejectOldMutation!: (reason: Error) => void;
    adapter.setProjectMcpEnabled.mockImplementation(() => new Promise((_, reject) => {
      rejectOldMutation = reject;
    }));

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(await within(inspector).findByRole('tab', { name: /MCP/ }));
    fireEvent.click(await within(inspector).findByRole('switch', { name: '关闭 项目文档' }));
    await waitFor(() => expect(adapter.setProjectMcpEnabled).toHaveBeenCalled());

    fireEvent.click(screen.getByRole('button', { name: sessionItemName(/新的能力会话/) }));
    await screen.findByRole('heading', { name: '新的能力会话' });
    await waitFor(() => expect(adapter.inspectCapabilities).toHaveBeenCalledWith('session:hrluejkx3v2ajzf4ec6bb3ierm'));
    await act(async () => rejectOldMutation(new Error('项目能力已经变化。')));
    await act(async () => finishSecondInspection({
      ...capabilitySnapshot,
      sessionId: 'session:hrluejkx3v2ajzf4ec6bb3ierm',
    }));

    const secondInspector = await openSessionWorkspace();
    fireEvent.click(within(secondInspector).getByRole('button', { name: '能力' }));
    fireEvent.click(await within(secondInspector).findByRole('tab', { name: /MCP/ }));
    fireEvent.click(await within(secondInspector).findByRole('button', { name: /继承的能力/ }));
    expect(await within(secondInspector).findByText('本地文档')).toBeTruthy();
    await waitFor(() => expect(secondInspector.querySelector('.workspace-loading')).toBeNull());
    expect(adapter.inspectCapabilities.mock.calls.filter(([sessionId]) => sessionId === initialSession.id)).toHaveLength(2);
  });

  it('refreshes capability adoption after the next turn without a pending banner', async () => {
    const adapter = new FakeAdapter();
    adapter.inspectCapabilities
      .mockResolvedValueOnce({
        ...capabilitySnapshot,
        adoption: { ...capabilitySnapshot.adoption, pending: true },
      })
      .mockResolvedValue({
        ...capabilitySnapshot,
        adoption: { ...capabilitySnapshot.adoption, pending: false },
      });

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    await within(inspector).findByRole('button', { name: /继承的能力/ });
    expect(inspector.querySelector('.task-inventory-notice')).toBeNull();

    await act(async () => {
      adapter.lastConnection?.emit({
        ...projection('能力配置已采用。'),
        messages: [{
          id: 'assistant-settled',
          role: 'assistant',
          time: '现在',
          body: '能力配置已采用。',
          status: 'completed',
        }],
        isRunning: false,
        activeTurnId: undefined,
      });
    });

    await waitFor(() => expect(adapter.inspectCapabilities).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(inspector.querySelector('.task-inventory-notice')).toBeNull());
  });

  it('keeps refreshing a settling MCP connection until its status is final', async () => {
    const adapter = new FakeAdapter();
    let resolveReady!: (snapshot: CapabilitySnapshot) => void;
    const readySnapshot = new Promise<CapabilitySnapshot>((resolve) => {
      resolveReady = resolve;
    });
    adapter.inspectCapabilities
      .mockResolvedValueOnce({
        ...capabilitySnapshot,
        mcp: {
          ...capabilitySnapshot.mcp,
          servers: capabilitySnapshot.mcp.servers.map((server) => ({
            ...server,
            source: 'workspace' as const,
            editable: true,
            status: 'connecting' as const,
          })),
        },
      })
      .mockReturnValue(readySnapshot);

    const settledSnapshot: CapabilitySnapshot = {
        ...capabilitySnapshot,
        mcp: {
          ...capabilitySnapshot.mcp,
          servers: capabilitySnapshot.mcp.servers.map((server) => ({
            ...server,
            source: 'workspace' as const,
            editable: true,
            status: 'ready' as const,
          })),
        },
      };

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const inspector = await openSessionWorkspace();
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(within(inspector).getByRole('button', { name: '能力' }));
    fireEvent.click(within(inspector).getByRole('tab', { name: /MCP/ }));

    const server = await within(inspector).findByText(settledSnapshot.mcp.servers[0]!.name);
    const status = () => server.closest('article')!.querySelector('small')!.textContent;
    const connecting = status();
    await waitFor(
      () => expect(adapter.inspectCapabilities).toHaveBeenCalledTimes(2),
      { timeout: 1800 },
    );
    resolveReady(settledSnapshot);
    await waitFor(() => expect(status()).not.toBe(connecting));
  });

  it('keeps a second page stable as an observer until the user explicitly takes control', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionRole = 'observer';
    renderWorkbench(<PulsaraApp adapter={adapter} />);

    const takeover = await screen.findAllByRole('button', {name: '在此窗口继续'});
    expect(takeover[0].closest('.observer-dock--observer')).not.toBeNull();
    expect(screen.queryByLabelText('发送给 Pulsara')).toBeNull();
    expect(screen.queryByRole('button', { name: '压缩上下文' })).toBeNull();
    expect(adapter.connectCalls.every(call => !call.takeover)).toBe(true);

    fireEvent.click(takeover[0]);

    expect(await screen.findByLabelText('发送给 Pulsara')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '更多会话操作' }));
    expect(screen.getByRole('button', { name: '压缩上下文' })).toBeTruthy();
    expect(adapter.connectCalls).toContainEqual({ sessionId: 'session:bwpogagzox7onyn52iumyctnkq', takeover: true, reopenTab: false });
  });

  it('explains when manual context compaction cannot shrink the current context', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const more = await screen.findByRole('button', { name: '更多会话操作' });
    adapter.lastConnection!.compactContext = vi.fn(async (): Promise<CommandReceipt> => ({
      commandId: 'command-compact-not-needed',
      status: 'succeeded',
      publicCode: 'NOT_NEEDED',
      publicMessage: 'CONTEXT_ALREADY_COMPACT',
    }));

    fireEvent.click(more);
    fireEvent.click(screen.getByRole('button', { name: '压缩上下文' }));

    const feedback = await findToast('success');
    expect(adapter.lastConnection!.compactContext).toHaveBeenCalledOnce();
    expect(feedback.textContent).not.toContain('CONTEXT_ALREADY_COMPACT');
    expect(document.querySelector('.conversation-transcript [role="separator"]')).toBeNull();
  });

  it('places the adopted context boundary between old and successor messages', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(),
      messages: [{
        id: 'before-compaction',
        entrySequence: 1,
        role: 'user',
        time: '10:00',
        body: '压缩前的消息',
      }, {
        id: 'after-compaction',
        entrySequence: 2,
        role: 'user',
        time: '10:01',
        body: '压缩后的消息',
      }],
      history: { initialReady: true, hasOlder: false, loading: false, windows: [], compactions: [{
        eventId: 'adoption-1', turnId: 'turn-1', adoptedAfterEntrySequence: 1, displayAfterEntryId: 'before-compaction',
      }] },
      contextCompaction: {
        contextBindingRevisionId: 'revision-1',
        turnId: 'turn-1',
        sourceThroughSequence: 1,
        adoptedAfterEntrySequence: 1,
        acceptedAt: '2026-09-01T10:00:30Z',
      },
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);

    const before = await screen.findByText('压缩前的消息');
    const divider = within(before.closest<HTMLElement>('.conversation-transcript')!).getByRole('separator');
    const after = screen.getByText('压缩后的消息');

    expect(before.compareDocumentPosition(divider) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(divider.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(divider.getAttribute('aria-busy')).not.toBe('true');
  });

  it('shows a readable builtin name and keeps the command detail expandable', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'assistant-terminal', role: 'assistant', time: '18:11', body: '', status: 'completed',
        traces: [{
          id: 'trace-terminal', kind: 'terminal', toolName: 'exec_process', title: '运行命令',
          subtitle: '已完成', status: 'completed', command: 'printf "visible command"',
          resultText: 'visible command', meta: '操作完成',
        }],
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '展开处理过程' }));
    expect(screen.queryByText('exec_process')).toBeNull();
    expect(container.querySelector('.trace-node--completed .trace-summary-title strong')).not.toBeNull();
    expect(container.querySelector('.terminal-command')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /exec_process/ }));

    expect(container.querySelector('.terminal-command')?.textContent).toContain('printf "visible command"');
  });

  it('shows the exact typed edit diff in a bounded region with one copy action', async () => {
    const adapter = new FakeAdapter();
    const copy=vi.fn(async()=>undefined);
    stubClipboard(copy);
    const diff = ['@@ -1,40 +1,40 @@', '-old-001', '+new-001', ...Array.from(
      { length: 80 }, (_, index) => ` context-${String(index).padStart(3, '0')}`,
    )].join('\n');
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'assistant-edit-diff', role: 'assistant', time: '18:11', body: '', status: 'completed',
        traces: [{
          id: 'trace-edit-diff', kind: 'edit', toolName: 'edit_file', title: '更新文件',
          subtitle: '已完成', status: 'completed', meta: '操作完成',
          businessValue:{meta:{status:'SUCCESS'},target:{kind:'PATH',path:'file.txt'},content:[{type:'text',value:diff}]},
        }],
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '展开处理过程' }));
    fireEvent.click(await screen.findByRole('button', { name: /展开工具详情：edit_file/ }));

    const diffOutput = screen.getByLabelText('文件差异');
    expect(diffOutput.textContent).toBe(diff);
    expect(diffOutput.classList.contains('tool-result-diff')).toBe(true);
    expect(diffOutput.classList.contains('tool-output-scroll')).toBe(true);
    expect(within(diffOutput.closest('section')!).getAllByRole('button')).toHaveLength(1);
    fireEvent.click(screen.getByRole('button',{name:'复制文件差异'}));
    await waitFor(()=>expect(copy).toHaveBeenCalledExactlyOnceWith(diff));
    expect(container.querySelector('.tool-result-summary')).toBeNull();
    expect(screen.queryByRole('button', { name: '复制工具差异' })).toBeNull();
    expect(screen.queryByRole('button', { name: '复制工具展示结果' })).toBeNull();
    expect(container.querySelector('.tool-result-raw')).toBeNull();
  });

  it('does not render diff-shaped MCP data as a builtin file difference', async () => {
    const adapter = new FakeAdapter();
    const resultText = JSON.stringify({
      status: 'success', path: 'remote.txt', bytes_written: 42,
      diff: '@@ external report, not edit_file @@',
    });
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'assistant-mcp-diff', role: 'assistant', time: '18:11', body: '', status: 'completed',
        traces: [{
          id: 'trace-mcp-diff', kind: 'mcp', toolName: 'call_mcp_tool', title: '使用工具',
          subtitle: '已完成', status: 'completed', meta: '操作完成',
          resultText, resultSummary: '@@ external report, not edit_file @@',
        }],
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '展开处理过程' }));
    fireEvent.click(await screen.findByRole('button', { name: /展开工具详情：call_mcp_tool/ }));

    expect(screen.queryByLabelText('文件差异')).toBeNull();
    expect(screen.getByLabelText('工具展示结果').textContent).toContain(resultText);
  });

  it('collapses retained output content independently from the tool card', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'assistant-output', role: 'assistant', time: '18:03', body: '', status: 'completed',
        traces: [{
          id: 'trace-output', kind: 'mcp', toolName: 'call_mcp_tool', title: '搜索内容',
          subtitle: '已完成', status: 'completed', resultEntryId: 'result-1', resultText: '{"content":[]}',
          outputBody: { available: true, sourceCoverage: 'COMPLETE', omitted: false },
          meta: '操作完成',
        }],
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '展开处理过程' }));
    const expand = await screen.findByRole('button', { name: /展开工具详情/ });
    fireEvent.click(expand);

    const collapse = screen.getByRole('button', { name: /收起工具详情/ });
    expect(collapse.getAttribute('aria-expanded')).toBe('true');
    const outputTrigger = screen.getByRole('button', { name: '查看完整输出' });
    expect(outputTrigger.classList.contains('tool-output__trigger')).toBe(true);
    fireEvent.click(outputTrigger);

    const end = await screen.findByRole('status', { name: '完整输出读取状态' });
    expect(end.closest('.tool-output-page__footer')).not.toBeNull();
    expect(screen.queryByRole('button', {name:'读取下一页'})).toBeNull();
    expect(screen.getByLabelText('完整工具输出').classList.contains('is-open')).toBe(true);
    expect(screen.getByRole('button', { name: '复制当前工具输出页' })).toHaveProperty('disabled', false);

    fireEvent.click(screen.getByRole('button', { name: '收起完整输出' }));
    expect(screen.queryByRole('button', { name: '复制当前工具输出页' })).toBeNull();
    expect(screen.getByRole('button', { name: '查看完整输出' })).toBeTruthy();
    expect(screen.getByLabelText('工具展示结果')).toBeTruthy();

    fireEvent.click(collapse);
    expect(screen.queryByRole('region', { name: '工具展示结果' })).toBeNull();
    expect(screen.queryByLabelText('工具展示结果')).toBeNull();
  });

  it('invalidates an in-flight output page when the whole tool card is collapsed', async () => {
    const adapter = new FakeAdapter();
    const page = deferred<Awaited<ReturnType<RuntimeConnection['readToolOutput']>>>();
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'assistant-output-race', role: 'assistant', time: '18:03', body: '', status: 'completed',
        traces: [{
          id: 'trace-output-race', kind: 'mcp', toolName: 'call_mcp_tool',
          status: 'completed',
          title: '搜索内容', subtitle: '已完成', resultEntryId: 'result-race', resultText: '{}',
          outputBody: { available: true, sourceCoverage: 'COMPLETE', omitted: false },
          meta: '操作完成',
        }],
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '展开处理过程' }));
    const expand = await screen.findByRole('button', { name: /展开工具详情/ });
    const active = adapter.lastConnection!;
    active.readToolOutput.mockImplementationOnce(() => page.promise);
    fireEvent.click(expand);
    fireEvent.click(screen.getByRole('button', { name: '查看完整输出' }));
    await waitFor(() => expect(active.readToolOutput).toHaveBeenCalledWith('result-race', { line: 1, charOffset: 0 }));
    fireEvent.click(screen.getByRole('button', { name: /收起工具详情/ }));

    await act(async () => page.resolve({
      resultEntryId: 'result-race', text: '不应落回的迟到页', position: { line: 1, charOffset: 0 },

    }));
    fireEvent.click(screen.getByRole('button', { name: /展开工具详情/ }));

    expect(screen.queryByText('不应落回的迟到页')).toBeNull();
    expect(screen.getByRole('button', { name: '查看完整输出' })).toBeTruthy();
  });

  it('does not apply an old-session output page to a reused trace identity', async () => {
    const adapter = new FakeAdapter();
    const oldPage = deferred<Awaited<ReturnType<RuntimeConnection['readToolOutput']>>>();
    const secondSession: SessionSummary = {
      ...initialSession,
      id: 'session:hrluejkx3v2ajzf4ec6bb3ierm',
      title: '另一个会话',
      live: false,
    };
    adapter.sessions = [initialSession, secondSession];
    const outputProjection = (resultText: string): RuntimeProjection => ({
      ...projection(''),
      messages: [{
        id: 'assistant-shared', role: 'assistant', time: '18:03', body: '', status: 'completed',
        traces: [{
          id: 'trace-shared', kind: 'mcp', toolName: 'call_mcp_tool',
          status: 'completed',
          title: '搜索内容', subtitle: '已完成', resultEntryId: 'result-shared', resultText,
          outputBody: { available: true, sourceCoverage: 'COMPLETE', omitted: false },
          meta: '操作完成',
        }],
      }],
      isRunning: false,
      activeTurnId: undefined,
    });
    adapter.connectionValues.set('session:bwpogagzox7onyn52iumyctnkq', outputProjection('{"session":"A"}'));
    adapter.connectionValues.set('session:hrluejkx3v2ajzf4ec6bb3ierm', outputProjection('{"session":"B"}'));

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '展开处理过程' }));
    const expand = await screen.findByRole('button', { name: /展开工具详情/ });
    const first = adapter.lastConnection!;
    first.readToolOutput.mockImplementationOnce(() => oldPage.promise);
    fireEvent.click(expand);
    fireEvent.click(screen.getByRole('button', { name: '查看完整输出' }));
    await waitFor(() => expect(first.readToolOutput).toHaveBeenCalledWith('result-shared', { line: 1, charOffset: 0 }));

    fireEvent.click(screen.getByRole('button', { name: sessionItemName(/另一个会话/) }));
    await screen.findByRole('heading', { name: '另一个会话' });
    const processToggle = focusedPane().queryByRole('button', { name: '展开处理过程' });
    if (processToggle) fireEvent.click(processToggle);
    await act(async () => oldPage.resolve({
      resultEntryId: 'result-shared', text: '会话 A 的迟到 output', position: { line: 1, charOffset: 0 },

    }));
    const summary = focusedPane().getByRole('button', { name: /工具详情：call_mcp_tool/ });
    if (summary.getAttribute('aria-expanded') !== 'true') fireEvent.click(summary);

    const visibleWindow = document.getElementById(secondSession.id)!;
    expect(within(visibleWindow).queryByText('会话 A 的迟到 output')).toBeNull();
    expect(focusedPane().getByRole('button', { name: '查看完整输出' })).toBeTruthy();
    const originalWindow = document.getElementById(initialSession.id)!;
    expect(within(originalWindow).getByText('会话 A 的迟到 output')).toBeTruthy();
  });

  it.each([undefined, 'invalid JSON', '{"error":"SOURCE_OBSERVATION_UNAVAILABLE"}'])(
    'does not report an unavailable capability page as empty: %s', async (resultText) => {
      const adapter = new FakeAdapter();
      adapter.connectionValue = {
        ...projection(''), messages: [{
          id: 'assistant-query', role: 'assistant', time: '18:11', body: '', status: 'completed',
          traces: [{ id: 'query', kind: 'mcp', toolName: 'query_capabilities', title: '查看能力',
            subtitle: '查看能力', status: resultText === undefined ? 'running' : 'failed',
            argumentsJson: '{}', resultText, meta: '' }],
        }], isRunning: false, activeTurnId: undefined,
      };
      renderWorkbench(<PulsaraApp adapter={adapter} />);
      fireEvent.click(await screen.findByRole('button', { name: '展开处理过程' }));
      const state = resultText === undefined ? 'running' : 'failed';
      expect(document.querySelector(`.trace-node--${state} .trace-state--${state}`)).not.toBeNull();
      expect(document.querySelector('.trace-node--completed')).toBeNull();
    },
  );

  it('offers copy only for the terminal assistant response', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'assistant-intermediate', turnId: 'turn-copy', role: 'assistant', assistantKind: 'tool-request',
        time: '18:11', body: '我先检查文件，然后继续处理。', status: 'completed',
        traces: [{
          id: 'trace-intermediate', kind: 'read', toolName: 'read_file', title: '读取文件',
          subtitle: '已完成', status: 'completed', meta: '操作完成',
        }],
      }, {
        id: 'assistant-terminal-response', turnId: 'turn-copy', role: 'assistant', assistantKind: 'terminal',
        rootFinal: true, forkEligible: true, time: '18:12', body: '最终结果已经准备好。', status: 'completed',
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '展开处理过程' }));
    const intermediate = (await screen.findByText('我先检查文件，然后继续处理。')).closest('.assistant-copy');
    const terminal = screen.getByText('最终结果已经准备好。').closest('.assistant-copy');

    expect(intermediate).toBeTruthy();
    expect(terminal).toBeTruthy();
    expect(within(intermediate as HTMLElement).queryByRole('button', { name: '复制回复' })).toBeNull();
    expect(within(terminal as HTMLElement).getByRole('button', { name: '复制回复' })).toBeTruthy();
    expect(within(intermediate as HTMLElement).queryByText('18:11')).toBeNull();
    expect(within(terminal as HTMLElement).getByText('18:12', { selector: 'time' })).toBeTruthy();
    expect(screen.getAllByRole('button', { name: '复制回复' })).toHaveLength(1);
  });

  it('copies the exact source Markdown instead of rendered or normalized text', async () => {
    const writeText = vi.fn(async () => undefined);
    stubClipboard(writeText);
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'assistant-source', role: 'assistant', assistantKind: 'terminal',
        rootFinal: true, forkEligible: true, time: '18:12', body: SOURCE_FIDELITY_MARKDOWN, status: 'completed',
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '复制回复' }));

    await waitFor(() => expect(writeText).toHaveBeenCalledExactlyOnceWith(SOURCE_FIDELITY_MARKDOWN));
    expect((await findToast('neutral')).querySelector('small')).toBeNull();
  });

  it('copies one formula as LaTeX and reports through the shared toast stack', async () => {
    const writeText = vi.fn(async () => undefined);
    stubClipboard(writeText);
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'assistant-formula', role: 'assistant', assistantKind: 'terminal',
        rootFinal: true, forkEligible: true, time: '18:12', body: '能量关系为 $E=mc^2$。', status: 'completed',
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '复制 LaTeX 公式' }));

    await waitFor(() => expect(writeText).toHaveBeenCalledExactlyOnceWith('E=mc^2'));
    await findToast('success');
  });

  it('renders accepted user prompts and steers with source line breaks and safe long-token wrapping', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'user-source', role: 'user', userKind: 'prompt',
        time: '18:10', body: SOURCE_FIDELITY_USER_TEXT, status: 'completed',
      }, {
        id: 'user-steer-source', role: 'user', userKind: 'steer',
        time: '18:11', body: SOURCE_FIDELITY_USER_TEXT, status: 'completed',
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const bodies = [
      container.querySelector<HTMLElement>('.user-turn:not(.user-steer) .user-message > p'),
      container.querySelector<HTMLElement>('.user-steer .user-message > p'),
    ];
    expect(bodies[0]).not.toBe(bodies[1]);

    for (const body of bodies) {
      expect(body).toBeTruthy();
      expect(body?.textContent).toBe(SOURCE_FIDELITY_USER_TEXT);
      expect(body?.style.whiteSpace).toBe('pre-wrap');
      expect(body?.style.overflowWrap).toBe('anywhere');
      expect(body?.querySelector('script')).toBeNull();
    }
  });

  it('keeps the existing copy failure feedback when clipboard permission is denied', async () => {
    const writeText = vi.fn(async () => { throw new Error('denied'); });
    stubClipboard(writeText);
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'assistant-source', role: 'assistant', assistantKind: 'terminal',
        rootFinal: true, forkEligible: true, time: '18:12', body: SOURCE_FIDELITY_MARKDOWN, status: 'completed',
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '复制回复' }));

    const feedback = await findToast('neutral');
    expect(writeText).toHaveBeenCalledExactlyOnceWith(SOURCE_FIDELITY_MARKDOWN);
    expect(feedback.querySelector('small')).not.toBeNull();
    expect(activeToast('success')).toBeNull();
  });

  it('dismisses a session menu outside the menu and with Escape while preserving its actions', async () => {
    const user = userEvent.setup();
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const name = `${initialSession.title} 更多操作`;
    const trigger = await sidebarMenuTrigger();
    await user.click(trigger);
    const menu = await screen.findByRole('menu', { name });
    await user.click(menu);
    expect(screen.getByRole('menu', { name })).toBe(menu);
    await user.click(screen.getByRole('heading', { name: '准备发布' }));
    expect(screen.queryByRole('menu', { name })).toBeNull();
    await user.click(trigger);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu', { name })).toBeNull();
    expect(document.activeElement).toBe(trigger);
    await user.click(trigger);
    await user.click(screen.getByRole('menuitem', { name: '删除会话…' }));
    expect(screen.queryByRole('menu', { name })).toBeNull();
    expect(await screen.findByRole('dialog')).toBeTruthy();
  });

  it('closes the session menu when scrolling clips its anchor completely', async () => {
    renderWorkbench(<PulsaraApp adapter={new FakeAdapter()} />);
    const name = `${initialSession.title} 更多操作`;
    fireEvent.click(await sidebarMenuTrigger());
    await screen.findByRole('menu', { name });
    sessionMenuClipping.hidden = true;
    fireEvent.scroll(window);
    await waitFor(() => expect(screen.queryByRole('menu', { name })).toBeNull());
  });

  it.each([['n', '新建会话'], ['k', '搜索会话']])('closes the session menu when shortcut %s opens a modal', async (key, label) => {
    // jsdom does not reflect the inert property to its native HTML attribute.
    const inert = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'inert');
    Object.defineProperty(HTMLElement.prototype, 'inert', { configurable: true,
      get() { return this.hasAttribute('inert'); },
      set(value: boolean) { this.toggleAttribute('inert', value); },
    });
    try {
      renderWorkbench(<PulsaraApp adapter={new FakeAdapter()} />);
      const name = `${initialSession.title} 更多操作`;
      const trigger = await sidebarMenuTrigger();
      fireEvent.click(trigger);
      await screen.findByRole('menu', { name });
      trigger.focus();
      fireEvent.keyDown(trigger, { key, ctrlKey: true });
      const dialog = await screen.findByRole('dialog', { name: label });
      await waitFor(() => expect(screen.queryByRole('menu', { name })).toBeNull());
      fireEvent.keyDown(dialog.querySelector('input, button')!, { key: 'Escape' });
      await waitFor(() => expect(screen.queryByRole('dialog', { name: label })).toBeNull());
      expect(document.activeElement).toBe(trigger);
    } finally {
      if (inert) Object.defineProperty(HTMLElement.prototype, 'inert', inert);
      else Reflect.deleteProperty(HTMLElement.prototype, 'inert');
    }
  });

  it('shares the sidebar menu between right-click and the button, and deletes only the task bound to the target session', async () => {
    const adapter = new FakeAdapter();
    const other = { ...initialSession, id: deriveIdentity('session', 'sidebar-menu'), title: '定时任务会话' };
    adapter.sessions.push(other);
    const task = {
      id: deriveIdentity('schedule', 'sidebar-menu', 'target'), session_id: other.id, status: 'PAUSED' as const, revision: 2,
      name: '提醒', prompt: '检查进展', next_run_at: null, timezone: 'Asia/Shanghai',
      permission_mode: 'bypass-permissions' as const,
      schedule: { kind: 'daily' as const, start_date: '2026-10-13', time: '08:00' },
    };
    const list = vi.spyOn(LocalScheduledTasksApi.prototype, 'list').mockImplementation(async (_status, _cursor, _signal, id) => ({
      tasks: id === other.id ? [task, { ...task, id: deriveIdentity('schedule', 'sidebar-menu', 'foreign'), session_id: initialSession.id }] : [],
      next_cursor: null,
    }));
    const action = vi.spyOn(LocalScheduledTasksApi.prototype, 'action').mockResolvedValue({task: null});
    try {
      renderWorkbench(<PulsaraApp adapter={adapter} />);
      const name = `${other.title} 更多操作`;
      const trigger = await sidebarMenuTrigger(other.title);
      fireEvent.click(trigger);
      await screen.findByRole('menuitem', { name: '删除定时任务' });
      const actions = (menu: HTMLElement) => within(menu).getAllByRole('menuitem').map(item => item.textContent);
      const buttonActions = actions(screen.getByRole('menu', { name }));
      fireEvent.keyDown(screen.getByRole('menu', { name }), { key: 'Escape' });
      fireEvent.contextMenu(trigger.closest('.session-row')!, { clientX: 15, clientY: 25 });
      const removeTask = await screen.findByRole('menuitem', { name: '删除定时任务' });
      expect(actions(screen.getByRole('menu', { name }))).toEqual(buttonActions);
      expect(screen.getByRole('tab', { name: new RegExp(initialSession.title) }).getAttribute('aria-selected')).toBe('true');
      fireEvent.click(removeTask);
      expect(action).toHaveBeenCalledExactlyOnceWith(task, 'delete');
      expect((await findToast('success')).textContent).toContain(task.name);
      expect(adapter.archiveSession).not.toHaveBeenCalled();
      expect(adapter.deleteSession).not.toHaveBeenCalled();
    } finally {
      action.mockRestore();
      list.mockRestore();
    }
  });

  it('archives only eligible sessions, restores from settings without opening, and deletes there', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [{ ...initialSession, canArchive: false }];
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const trigger = await sidebarMenuTrigger();
    fireEvent.click(trigger);
    expect(((await screen.findByRole('menuitem', { name: '归档会话' })) as HTMLButtonElement).disabled).toBe(true);
    adapter.sessions = [{ ...initialSession, canArchive: true }];
    fireEvent.click(trigger);
    fireEvent.click(trigger);
    await waitFor(() => expect((screen.getByRole('menuitem', { name: '归档会话' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('menuitem', { name: '归档会话' }));
    await findToast('success');
    expect(adapter.archived.map(session => session.id)).toEqual([initialSession.id]);
    expect(adapter.archiveSession).toHaveBeenCalledExactlyOnceWith(initialSession.id);
    expect(adapter.createSession).not.toHaveBeenCalled();
    expect(adapter.lastConnection?.closed).toBe(true);
    expect(screen.queryByLabelText(`${initialSession.title} 更多操作`)).toBeNull();
    const connectionsBefore = adapter.connectCalls.length;
    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    fireEvent.click(screen.getByRole('button', { name: '已归档会话' }));
    fireEvent.click(await screen.findByRole('button', { name: '取消归档' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: '取消归档' })).toBeNull());
    expect(adapter.archived).toEqual([]);
    expect(adapter.unarchiveSession).toHaveBeenCalledExactlyOnceWith(initialSession.id);
    expect(adapter.connectCalls).toHaveLength(connectionsBefore);
    adapter.archived = [{ ...initialSession, lifecycle: 'ARCHIVED' }];
    adapter.sessions = [];
    fireEvent.click(screen.getByRole('button', { name: '刷新已归档会话' }));
    fireEvent.click(await screen.findByRole('button', { name: '永久删除…' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '永久删除' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(adapter.deleteSession).toHaveBeenCalledExactlyOnceWith(initialSession.id);
    await waitFor(() => expect(screen.queryByRole('button', {name: '永久删除…'})).toBeNull());
    expect(adapter.archived).toEqual([]);
  });

  it('permanently deletes the selected session without creating a replacement', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const menu = await sidebarMenuTrigger();
    fireEvent.click(menu);
    fireEvent.click(await screen.findByRole('menuitem', { name: '删除会话…' }));
    const dialog = screen.getByRole('dialog', { name: '删除这条会话？' });
    const description = dialog.getAttribute('aria-describedby')!;
    expect(document.getElementById(description)?.closest('[role="dialog"]')).toBe(dialog);
    expect(within(dialog).getByText(initialSession.title)).toBeTruthy();
    const preserved = within(dialog).getByRole('list', { name: '仍会保留的内容' });
    expect(within(preserved).getAllByRole('listitem').every(item => !item.querySelector('button, input'))).toBe(true);
    expect(within(dialog).getByRole('button', { name: /^(停止并删除|永久删除)$/ })).not.toBe(document.activeElement);
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
    expect(adapter.deleteSession).not.toHaveBeenCalled();
    fireEvent.click(menu);
    fireEvent.click(await screen.findByRole('menuitem', { name: '删除会话…' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /^(停止并删除|永久删除)$/ }));
    await findToast('success');
    expect(adapter.deleteSession).toHaveBeenCalledExactlyOnceWith(initialSession.id);
    expect(adapter.createSession).not.toHaveBeenCalled();
    expect(screen.queryByLabelText(`${initialSession.title} 更多操作`)).toBeNull();
    expect(adapter.lastConnection?.closed).toBe(true);
  });

  it('retains a session after an uncertain deletion and offers explicit confirmation retry', async () => {
    const adapter = new FakeAdapter();
    let reject!: (error: Error) => void;
    adapter.deleteSession.mockImplementationOnce(() => new Promise((_resolve, fail) => { reject = fail; }));
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await sidebarMenuTrigger());
    fireEvent.click(await screen.findByRole('menuitem', { name: '删除会话…' }));
    const button = within(screen.getByRole('dialog')).getByRole('button', { name: /^(停止并删除|永久删除)$/ });
    fireEvent.click(button); fireEvent.click(button);
    expect(adapter.deleteSession).toHaveBeenCalledTimes(1);
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect((within(screen.getByRole('dialog')).getByRole('button', { name: '取消' }) as HTMLButtonElement).disabled).toBe(true);
    reject(new Error('暂时无法确认删除结果'));
    await screen.findByRole('alert');
    expect(screen.getByLabelText(`${initialSession.title} 更多操作`)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '重试确认' }));
    await findToast('success');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(adapter.deleteSession).toHaveBeenCalledTimes(2);
  });

  it('deletes another session without clearing the current conversation', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions.push({ ...initialSession, id: 'session:other', title: '待删除会话' });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await sidebarMenuTrigger('待删除会话'));
    fireEvent.click((await screen.findAllByRole('menuitem', { name: '删除会话…' })).at(-1)!);
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /^(停止并删除|永久删除)$/ }));
    await findToast('success');
    expect(adapter.deleteSession).toHaveBeenCalledExactlyOnceWith('session:other');
    expect(adapter.lastConnection?.closed).toBe(false);
    expect(adapter.connectCalls.at(-1)?.sessionId).toBe(initialSession.id);
  });

  it('forks only server-eligible entries with a server-issued identity and leaves the parent running', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = { ...projection(''), isRunning: true, messages: [
      { id: 'old-intermediate', role: 'assistant', assistantKind: 'terminal', body: '中间正文', time: '18:10', status: 'completed', forkEligible: false },
      { id: 'canonical-anchor', role: 'assistant', assistantKind: 'terminal', body: '已结算最终回复', time: '18:12', status: 'completed', rootFinal: true, forkEligible: true },
    ] };
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    const child = 'session:server-generated-child';
    adapter.forkConversation.mockImplementationOnce(async () => {
      await gate;
      adapter.sessions = [{ ...initialSession, id: child }, ...adapter.sessions];
      return { outcome: 'CREATED_AND_OPENED', child_session_id: child };
    });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const button = await screen.findByRole('button', { name: '从此处分叉' });
    expect(screen.getAllByRole('button', { name: '从此处分叉' })).toHaveLength(1);
    fireEvent.click(button); fireEvent.click(button);
    expect(button.getAttribute('aria-busy')).toBe('true');
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(adapter.forkConversation).toHaveBeenCalledExactlyOnceWith(initialSession.id, 'canonical-anchor');
    release();
    await findToast('success');
    expect(adapter.connectCalls.at(-1)?.sessionId).toBe(child);
  });

  it('refreshes the list after a lost Fork response without replaying or claiming a known outcome', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = { ...projection(''), initialContextBase: { base_kind: 'SNAPSHOT', display_after_entry_sequence: 0 }, messages: [
      { id: 'imported-anchor', role: 'assistant', assistantKind: 'terminal', body: '继承的回复', time: '18:12', status: 'completed', rootFinal: true, forkEligible: true, entryOwnerKind: 'IMPORTED_HISTORY' },
    ] };
    adapter.forkConversation.mockImplementationOnce(async () => {
      const child = 'session:server-created-before-response-loss';
      adapter.sessions = [{ ...initialSession, id: child }, ...adapter.sessions];
      throw new Error('response lost');
    });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const button = await screen.findByRole('button', { name: '从此处分叉' });
    const inherited = screen.getByText('继承的回复');
    const boundary = within(inherited.closest<HTMLElement>('.conversation-transcript')!).getByRole('separator');
    expect(boundary.compareDocumentPosition(inherited) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(button);
    await findToast('warning');
    expect(adapter.forkConversation).toHaveBeenCalledTimes(1);
    expect(adapter.readSession).not.toHaveBeenCalled();
    expect(adapter.connectCalls.at(-1)?.sessionId).toBe(initialSession.id);
  });

  it('starts a Fork with empty draft and planning off while retaining the source draft', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = { ...projection(''), isRunning: false, messages: [
      { id: 'anchor', role: 'assistant', assistantKind: 'terminal', body: '可分叉回复', time: '18:12', status: 'completed', rootFinal: true, forkEligible: true },
    ] };
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const textbox = await screen.findByRole('textbox', { name: '发送给 Pulsara' });
    await userEvent.click(textbox);
    await userEvent.type(textbox, '父会话未发送草稿', { skipClick: true });
    fireEvent.click(screen.getByRole('button', { name: '添加文件、技能或规划' }));
    fireEvent.click(screen.getByRole('button', { name: '先规划' }));
    fireEvent.click(screen.getByRole('button', { name: '从此处分叉' }));
    await findToast('success');
    expect(focusedPane().getByRole('textbox', { name: '发送给 Pulsara' }).textContent).toBe('');
    fireEvent.click(focusedPane().getByRole('button', { name: '添加文件、技能或规划' }));
    expect(focusedPane().getByRole('button', { name: '先规划' }).getAttribute('aria-pressed')).toBe('false');
    const source = screen.getByRole('button', {name: sessionItemName(new RegExp(initialSession.title)), current:false});
    expect(source.querySelector('.session-presence--loaded')).not.toBeNull();
    fireEvent.click(source);
    expect(adapter.connectCalls.map(call => call.sessionId)).toEqual([
      initialSession.id, 'session:matqlubh75wb5jgabb4tqlneye',
    ]);
    expect(focusedPane().getByRole('textbox', { name: '发送给 Pulsara' }).textContent)
      .toBe('父会话未发送草稿');
    fireEvent.click(focusedPane().getByRole('button', { name: '添加文件、技能或规划' }));
    expect(focusedPane().getByRole('button', { name: '本轮先规划' }).getAttribute('aria-pressed')).toBe('true');
  });

  it.each(['CREATED_OPEN_DEFERRED', 'NOT_CREATED'] as const)('keeps the parent selected for %s', async (outcome) => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = { ...projection(''), messages: [
      { id: 'anchor', role: 'assistant', assistantKind: 'terminal', body: '保留父会话', time: '18:12', status: 'completed', rootFinal: true, forkEligible: true },
    ] };
    adapter.forkConversation.mockResolvedValueOnce({ outcome, child_session_id: 'child' });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const fork = await screen.findByRole('button', { name: '从此处分叉' });
    const reads = adapter.listSessions.mock.calls.length;
    fireEvent.click(fork);
    await findToast('warning');
    expect(adapter.listSessions).toHaveBeenCalledTimes(reads + (outcome === 'NOT_CREATED' ? 0 : 1));
    expect(adapter.connectCalls.at(-1)?.sessionId).toBe(initialSession.id);
    expect(adapter.forkConversation).toHaveBeenCalledTimes(1);
  });

  it('joins consecutive tool rails only when no visible content separates them', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''),
      messages: [{
        id: 'assistant-edit', role: 'assistant', assistantKind: 'tool-request', turnId: 'turn-rails', historyGroupId: 'group-rails', historyWindowId: 'page-rails',
        time: '18:11', body: '我先修正测试。', status: 'completed',
        traces: [{
          id: 'trace-edit', kind: 'edit', toolName: 'edit_file', title: '更新文件',
          subtitle: '已完成', status: 'completed', meta: '操作完成',
        }],
      }, {
        id: 'assistant-terminal', role: 'assistant', assistantKind: 'tool-request', turnId: 'turn-rails', historyGroupId: 'group-rails', historyWindowId: 'page-rails',
        time: '18:12', body: '', status: 'completed',
        traces: [{
          id: 'trace-terminal', kind: 'terminal', toolName: 'exec_process', title: '运行命令',
          subtitle: '已完成', status: 'completed', meta: '操作完成',
        }],
      }, {
        id: 'assistant-reasoning-boundary', role: 'assistant', assistantKind: 'tool-request', turnId: 'turn-rails', historyGroupId: 'group-rails', historyWindowId: 'page-rails',
        time: '18:13', body: '', status: 'completed',
        reasoning: [{ id: 'reasoning-boundary', kind: 'full', body: '我需要先分析结果。' }],
        traces: [{
          id: 'trace-after-reasoning', kind: 'terminal', toolName: 'exec_process', title: '运行命令',
          subtitle: '已完成', status: 'completed', meta: '操作完成',
        }],
      }],
      isRunning: false,
      activeTurnId: undefined,
    };

    const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', { name: '展开处理过程' }));
    await screen.findByText('我先修正测试。');
    const turns = container.querySelectorAll('.assistant-turn');

    expect(turns).toHaveLength(3);
    expect(turns[0].classList.contains('assistant-turn--tool-chain-after')).toBe(true);
    expect(turns[1].classList.contains('assistant-turn--tool-chain-before')).toBe(true);
    expect(turns[1].classList.contains('assistant-turn--tool-chain-after')).toBe(false);
    expect(turns[2].classList.contains('assistant-turn--tool-chain-before')).toBe(false);
  });

  it('defaults builtin raw results off and remembers the settings switch across reloads', async () => {
    try {
      let view = renderWorkbench(<PulsaraApp adapter={new FakeAdapter()} />);
      await screen.findByRole('heading', { name: '准备发布' });
      fireEvent.click(screen.getByRole('button', { name: '设置' }));
      fireEvent.click(screen.getByRole('button', { name: '通用' }));
      const toggle = screen.getByRole('switch', { name: '显示内置工具结果详情' });
      expect(toggle.getAttribute('aria-checked')).toBe('false');
      fireEvent.click(toggle);
      expect(toggle.getAttribute('aria-checked')).toBe('true');
      expect(uiPreferences.getItem('pulsara-show-builtin-tool-results')).toBe('true');
      view.unmount();

      view = renderWorkbench(<PulsaraApp adapter={new FakeAdapter()} />);
      await screen.findByRole('heading', { name: '准备发布' });
      fireEvent.click(screen.getByRole('button', { name: '设置' }));
      fireEvent.click(screen.getByRole('button', { name: '通用' }));
      const restored = screen.getByRole('switch', { name: '显示内置工具结果详情' });
      expect(restored.getAttribute('aria-checked')).toBe('true');
      fireEvent.click(restored);
      expect(uiPreferences.getItem('pulsara-show-builtin-tool-results')).toBe('false');
      view.unmount();
    } finally {
      cleanup();
      vi.unstubAllGlobals();
    }
  });

  it('navigates between the major product surfaces', async () => {
    renderWorkbench(<PulsaraApp adapter={new FakeAdapter()} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(within(screen.getByRole('navigation', { name: '主要功能' })).getByRole('button', { name: '能力' }));
    expect(screen.getByRole('heading', { name: '能力' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '返回 Pulsara 会话' }));
    expect(screen.getByRole('heading', { name: '准备发布' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    expect(screen.getByRole('heading', { name: '设置' })).toBeTruthy();
  });

  it('shows a standalone welcome when there are no loaded sessions', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [];
    render(<PulsaraApp adapter={adapter} />);

    await waitFor(() => expect((screen.getByRole('button', { name: /^新建会话/ }) as HTMLButtonElement).disabled).toBe(false));

    const welcome = screen.getByRole('region', { name: '会话欢迎页' });
    expect(within(welcome).getByRole('heading', { name: isWelcomeHeading })).toBeTruthy();
    expect(screen.queryByRole('region', { name: '会话工作台' })).toBeNull();
    expect(screen.queryByLabelText('发送给 Pulsara')).toBeNull();
    expect(screen.queryByRole('button', { name: '选择模型' })).toBeNull();
    expect(screen.queryByRole('button', { name: '先规划' })).toBeNull();
    expect(screen.queryByRole('button', { name: /完全访问/ })).toBeNull();

    expect(screen.queryByRole('complementary', { name: '会话标签工作区' })).toBeNull();
    expect(screen.queryByRole('button', { name: '切换检查器' })).toBeNull();
    expect(adapter.connectCalls).toHaveLength(0);

    fireEvent.click(within(welcome).getByRole('button', { name: '创建会话' }));
    expect(screen.getByRole('heading', { name: '新建会话' })).toBeTruthy();
  });

  it.each([false, true])('disables all creation entries after a bootstrap failure (retryable=%s)', async (retryable) => {
    const adapter = new FakeAdapter();
    vi.spyOn(adapter, 'bootstrap').mockRejectedValue(new RuntimeApiError('START_FAILED', '本地服务启动失败', retryable));
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByText('本地服务启动失败');
    expect((screen.getByRole('button', { name: /新建会话/ }) as HTMLButtonElement).disabled).toBe(true);
    for (const modifier of ['ctrlKey', 'metaKey']) {
      fireEvent.keyDown(window, { key: 'n', [modifier]: true });
      expect(screen.queryByRole('dialog', { name: '新建会话' })).toBeNull();
    }
    fireEvent.keyDown(window, { key: 'k', metaKey: true });
    expect(screen.getByRole('dialog', { name: '搜索会话' })).toBeTruthy();
    expect(adapter.searchSessions).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog', { name: '命令面板' })).toBeNull();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect((screen.getByRole('button', { name: /^新建会话/ }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: '记忆' }));
    expect(document.querySelector('.session-sidebar .connection-line')?.getAttribute('data-state')).toBe(retryable ? 'offline' : 'failed');
    expect(screen.getByRole('button', {name:'重新连接'}).closest('[role="status"]')).not.toBeNull();
    expect(adapter.createSession).not.toHaveBeenCalled();
  });

  it('keeps creation disabled until bootstrap and the initial session list are ready', async () => {
    const adapter = new FakeAdapter();
    const onStartupSettled = vi.fn();
    let finishBootstrap!: (value: RuntimeBootstrap) => void;
    let finishList!: (value: SessionSummary[]) => void;
    vi.spyOn(adapter, 'bootstrap').mockImplementation(() => new Promise(resolve => { finishBootstrap = resolve; }));
    vi.spyOn(adapter, 'listSessions').mockImplementation(() => new Promise(resolve => { finishList = resolve; }));
    render(<PulsaraApp adapter={adapter} onStartupSettled={onStartupSettled} />);
    expect(onStartupSettled).not.toHaveBeenCalled();
    expect((screen.getByRole('button', { name: /新建会话/ }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => finishBootstrap(bootstrap));
    expect(onStartupSettled).not.toHaveBeenCalled();
    expect((screen.getByRole('button', { name: /新建会话/ }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole('region', { name: '会话欢迎页' })).toBeTruthy();
    await act(async () => finishList([]));
    expect(onStartupSettled).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('region', { name: '会话欢迎页' })).toBeTruthy();
    expect((screen.getByRole('button', { name: /新建会话/ }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.keyDown(window, { key: 'n', metaKey: true });
    expect(screen.getByRole('dialog', { name: '新建会话' })).toBeTruthy();
  });

  it('releases the global startup cover while the saved session restores independently', async () => {
    const adapter = new FakeAdapter();
    const onStartupSettled = vi.fn();
    const pending = deferred<void>();
    const connect = adapter.connect.bind(adapter);
    vi.spyOn(adapter, 'connect').mockImplementation(async (...args) => {
      await pending.promise;
      return connect(...args);
    });
    render(<PulsaraApp adapter={adapter} onStartupSettled={onStartupSettled} />);
    await waitFor(() => expect(adapter.connect).toHaveBeenCalled());
    expect(onStartupSettled).toHaveBeenCalledTimes(1);
    expect((screen.getByRole('button', { name: /新建会话/ }) as HTMLButtonElement).disabled).toBe(false);
    await act(async () => pending.resolve());
    expect(onStartupSettled).toHaveBeenCalledTimes(1);
    expect((screen.getByRole('button', { name: /新建会话/ }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('releases the startup cover for database setup instead of waiting for readiness forever', async () => {
    const adapter = new FakeAdapter();
    const onStartupSettled = vi.fn();
    vi.spyOn(adapter, 'bootstrap').mockResolvedValue({ ...bootstrap, database_state: 'database_not_configured' });
    render(<PulsaraApp adapter={adapter} onStartupSettled={onStartupSettled} />);
    await waitFor(() => expect(onStartupSettled).toHaveBeenCalledTimes(1));
    expect(adapter.connectCalls).toHaveLength(0);
    expect(within(screen.getByLabelText('PostgreSQL 配置引导')).getByRole('heading')).toBeTruthy();
    expect(screen.getByRole('button', { name: /前往本地服务/ })).toBeTruthy();
  });

  it('keeps global session creation available while a selected session reconnects', async () => {
    const adapter = new FakeAdapter();
    const connect = adapter.connect.bind(adapter);
    let disconnect!: (error: Error) => void;
    let recover!: () => void;
    vi.spyOn(adapter, 'connect')
      .mockImplementationOnce(async (...args) => {
        const connection = await connect(...args);
        vi.spyOn(connection, 'observe').mockImplementation(() => new Promise((_resolve, reject) => { disconnect = reject; }));
        return connection;
      })
      .mockImplementationOnce(async (...args) => {
        await new Promise<void>(resolve => { recover = resolve; });
        return connect(...args);
      });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: /新建会话/ }));
    const dialog = screen.getByRole('dialog', { name: '新建会话' });
    await act(async () => disconnect(new Error('connection lost')));
    expect((within(dialog).getByRole('button', { name: /^创建会话/ }) as HTMLButtonElement).disabled).toBe(false);
    expect(adapter.createSession).not.toHaveBeenCalled();
    await waitFor(() => expect(recover).toBeTypeOf('function'));
    await act(async () => recover());
    expect((within(dialog).getByRole('button', { name: /^创建会话/ }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('blocks the workbench and guides setup without touching session data in zero configuration', async () => {
    class ZeroConfigAdapter extends FakeAdapter {
      override listSessions = vi.fn(async (): Promise<SessionSummary[]> => {
        throw new Error('session data plane must not be called');
      });

      override async bootstrap(): Promise<RuntimeBootstrap> {
        return {
          ...bootstrap,
          runtime: {
            ...bootstrap.runtime,
            database_state: 'database_not_configured',
          },
          database_state: 'database_not_configured',
          local_settings: {
            state: 'ready',
            postgres: null,
            memory_retrieval: { embedding: null, embedding_enabled: false, history_enabled: true, rerank: null, decision: null, ranking_mode: 'off' },
          },
          model_configurations: [],
        };
      }

      override async localSettings() {
        return {
          local_settings: {
            state: 'ready' as const,
            postgres: null,
            memory_retrieval: { embedding: null, embedding_enabled: false, history_enabled: true, rerank: null, decision: null, ranking_mode: 'off' },
          },
          model_configurations: [],
          database_state: 'database_not_configured' as const,
        };
      }
    }

    const adapter = new ZeroConfigAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);

    expect(within(await screen.findByLabelText('PostgreSQL 配置引导')).getByRole('heading')).toBeTruthy();
    expect(document.querySelector('.session-sidebar .session-group-empty')).not.toBeNull();
    expect(screen.queryByRole('button', { name: /新建会话/ })).toBeNull();
    expect(screen.queryByLabelText('发送给 Pulsara')).toBeNull();
    expect(adapter.listSessions).not.toHaveBeenCalled();

    fireEvent.keyDown(window, { key: 'n', metaKey: true });
    expect(screen.queryByRole('dialog', { name: '新建会话' })).toBeNull();
    fireEvent.keyDown(window, { key: 'k', metaKey: true });
    expect(screen.getByRole('dialog', { name: '搜索会话' })).toBeTruthy();
    expect(adapter.searchSessions).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: 'Escape' });

    fireEvent.click(screen.getByRole('button', { name: /前往本地服务/ }));
    expect(await screen.findByRole('region', { name: '本地服务' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '检查数据' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '本地服务', current: 'page' })).toBeTruthy();
  });

  it('shows PostgreSQL setup guidance on the conversation page without reading sessions', async () => {
    class UnavailableDatabaseAdapter extends FakeAdapter {
      override listSessions = vi.fn(async (): Promise<SessionSummary[]> => {
        throw new Error('session data plane must not be called');
      });

      override async bootstrap(): Promise<RuntimeBootstrap> {
        return {
          ...bootstrap,
          runtime: { ...bootstrap.runtime, database_state: 'database_unavailable' },
          database_state: 'database_unavailable',
        };
      }
    }

    const adapter = new UnavailableDatabaseAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('PostgreSQL 配置引导');
    fireEvent.click(screen.getByRole('button', { name: '会话' }));

    expect(within(screen.getByLabelText('PostgreSQL 配置引导')).getByRole('heading')).toBeTruthy();
    expect(screen.queryByRole('button', {name:'保存连接'})).toBeNull();
    expect(within(screen.getByLabelText('PostgreSQL 配置引导')).getByRole('button', {name:'前往本地服务'})).toHaveProperty('disabled', false);
    expect(adapter.listSessions).not.toHaveBeenCalled();
  });

  it('adds a catalog-backed model configuration without retaining the typed API key', async () => {
    const adapter = new FakeAdapter();
    const add = vi.spyOn(adapter, 'addModelConfiguration');
    const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
    fireEvent.click(screen.getByRole('button', { name: /添加连接/ }));

    await screen.findByRole('option', { name: 'Local Test' });
    fireEvent.change(screen.getByLabelText('提供方'), { target: { value: 'test' } });
    await screen.findByRole('option', { name: 'test-model' });
    fireEvent.change(screen.getByLabelText('模型'), { target: { value: 'test-model' } });
    const summary = screen.getByText('确认连接');
    expect(summary.closest('details')?.open).toBe(false);
    fireEvent.click(summary);
    expect(summary.closest('details')?.open).toBe(true);
    expect(screen.getByText('文字、图片、音频、视频、PDF')).toBeTruthy();
    expect(summary.closest('details')?.textContent).toContain('future-output');
    expect(summary.closest('details')?.textContent).toContain('models.dev');
    await screen.findByRole('option', { name: 'Responses（models.dev 建议）' });
    fireEvent.change(screen.getByLabelText('API 协议'), { target: { value: 'openai_responses' } });
    fireEvent.change(screen.getByLabelText('推理请求格式'), {
      target: { value: 'provider_default' },
    });
    const secret = 'front-end-secret-sentinel';
    fireEvent.change(screen.getByLabelText('API key'), { target: { value: secret } });
    expect(summary.closest('details')?.open).toBe(true);
    expect(Array.from((screen.getByLabelText('API 协议') as HTMLSelectElement).options, option => option.value).filter(Boolean))
      .toEqual(['openai_responses']);
    fireEvent.click(screen.getByRole('button', { name: '保存配置' }));

    await waitFor(() => expect(add).toHaveBeenCalledWith({
      source: 'models_dev',
      route_id: 'test',
      model_id: 'test-model',
      wire_api: 'openai_responses',
      reasoning_wire_profile: 'provider_default',
      api_key: secret,
      context_window_tokens: null,
    }));
    await waitFor(() => expect(screen.queryByLabelText('API key')).toBeNull());
    expect(container.textContent).not.toContain(secret);
  });

  it('deletes one model configuration without silently rebinding its sessions', async () => {
    const adapter = new FakeAdapter();
    const remove = vi.spyOn(adapter, 'deleteModelConfiguration');
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    fireEvent.click(screen.getByRole('button', { name: '模型连接' }));

    fireEvent.click(await screen.findByRole('button', { name: /^test-model Local Test Responses/ }));
    const deleteButton = await screen.findByRole('button', {
      name: /删除模型配置 test-model（Local Test）/,
    });
    fireEvent.click(deleteButton);
    expect(remove).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '确认删除' }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith(
      'model-connection:00000000000000000000000000000000',
    ));
    await waitFor(() => expect(screen.queryByRole('button', { name: /^test-model Local Test Responses/ })).toBeNull());

    fireEvent.click(screen.getByRole('button', { name: '会话' }));
    const model = await waitFor(() => {
      const warning = document.querySelector('.composer-note--attention');
      expect(warning).not.toBeNull();
      return document.querySelector<HTMLButtonElement>('.mode-chip.model-chip')!;
    });
      expect(model.disabled).toBe(false);
    expect(model.textContent).not.toContain('test-model');
    fireEvent.click(model);
    expect(model.getAttribute('aria-expanded')).toBe('true');
    expect(adapter.sessions[0].modelCallBinding?.connection_id).toBe(
      'model-connection:00000000000000000000000000000000',
    );
  });

  it('adds and independently tests a user-declared OpenAI-compatible model configuration', async () => {
    const adapter = new FakeAdapter();
    const add = vi.spyOn(adapter, 'addModelConfiguration');
    const test = vi.spyOn(adapter, 'testModelConfiguration');
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
    fireEvent.click(screen.getByRole('button', { name: /添加连接/ }));
    fireEvent.click(screen.getByRole('button', { name: '自定义服务' }));

    fireEvent.change(screen.getByLabelText('配置名称'), { target: { value: 'Local Gateway' } });
    fireEvent.change(screen.getByLabelText('Base URL'), { target: { value: 'http://127.0.0.1:9000/v1' } });
    fireEvent.change(screen.getByLabelText('Model ID'), { target: { value: 'local-model' } });
    fireEvent.change(screen.getByLabelText('API 协议'), { target: { value: 'openai_chat_completions' } });
    fireEvent.change(screen.getByLabelText('推理请求格式'), { target: { value: 'effort' } });
    fireEvent.change(screen.getByLabelText('Effort 列表'), { target: { value: 'low, high, high' } });
    const secret = 'custom-front-end-secret';
    fireEvent.change(screen.getByLabelText('API key'), { target: { value: secret } });

    const imageInput = screen.getByLabelText('支持图像输入') as HTMLInputElement;
    expect(imageInput.checked).toBe(false);
    const streaming = screen.getByLabelText('流式输出') as HTMLInputElement;
    expect(streaming.checked).toBe(true);
    fireEvent.click(streaming);
    fireEvent.click(imageInput);
    fireEvent.click(screen.getByRole('button', { name: '测试连接' }));
    await waitFor(() => expect(test).toHaveBeenCalledWith(expect.objectContaining({
      source: 'user_declared',
      configuration_name: 'Local Gateway',
      input_modalities: ['text', 'image'],
      base_url: 'http://127.0.0.1:9000/v1',
      model_id: 'local-model',
      wire_api: 'openai_chat_completions',
      authentication: 'bearer_api_key',
      api_key: secret,
      context_tokens: 256000,
      max_output_tokens: 8192,
      tool_call: true, streaming: false,
      reasoning: { kind: 'effort', values: ['low', 'high'] },
    })));
    expect(add).not.toHaveBeenCalled();

    const save = screen.getByRole('button', { name: '保存配置' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(add).toHaveBeenCalledWith(expect.objectContaining({
      source: 'user_declared',
      input_modalities: ['text', 'image'],
      api_key: secret,
    })));
  });

  it('shows only request profiles valid for the selected wire protocol', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
    fireEvent.click(screen.getByRole('button', { name: /添加连接/ }));
    fireEvent.click(screen.getByRole('button', { name: '自定义服务' }));

    const protocol = screen.getByLabelText('API 协议');
    const profile = screen.getByLabelText('推理请求格式') as unknown as HTMLSelectElement;
    fireEvent.change(protocol, { target: { value: 'openai_responses' } });
    expect([...profile.options].map((option) => option.value)).toEqual([
      'provider_default', 'effort', 'toggle',
    ]);

    fireEvent.change(protocol, { target: { value: 'openai_chat_completions' } });
    expect([...profile.options].map((option) => option.value)).toEqual([
      'provider_default', 'effort', 'toggle', 'enable_thinking',
      'thinking_type', 'thinking_effort', 'broad_compat',
    ]);
    const notices = new Set(document.querySelectorAll('.settings-fee'));
    fireEvent.change(profile, { target: { value: 'broad_compat' } });
    expect(Array.from(document.querySelectorAll('.settings-fee')).some(node => !notices.has(node))).toBe(true);
    expect(screen.getByLabelText('Effort 列表')).toBeTruthy();
  });

  it('allows a user-declared no-auth target without rendering an API key field', async () => {
    const adapter = new FakeAdapter();
    const add = vi.spyOn(adapter, 'addModelConfiguration');
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
    fireEvent.click(screen.getByRole('button', { name: /添加连接/ }));
    fireEvent.click(screen.getByRole('button', { name: '自定义服务' }));
    fireEvent.change(screen.getByLabelText('配置名称'), { target: { value: 'Local No Auth' } });
    fireEvent.change(screen.getByLabelText('Base URL'), { target: { value: 'http://127.0.0.1:11434/v1' } });
    fireEvent.change(screen.getByLabelText('Model ID'), { target: { value: 'local-model' } });
    fireEvent.change(screen.getByLabelText('API 协议'), { target: { value: 'openai_responses' } });
    fireEvent.change(screen.getByLabelText('认证方式'), { target: { value: 'none' } });

    expect(screen.queryByLabelText('API key')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(add).toHaveBeenCalledWith(expect.objectContaining({
      source: 'user_declared',
      input_modalities: ['text'],
      authentication: 'none',
      api_key: null,
      reasoning: { kind: 'provider_default' },
    })));
  });

  it('keeps saving available after an independent connection test fails', async () => {
    const adapter = new FakeAdapter();
    const test = vi.spyOn(adapter, 'testModelConfiguration').mockRejectedValue(new Error('endpoint rejected test'));
    const add = vi.spyOn(adapter, 'addModelConfiguration');
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
    fireEvent.click(screen.getByRole('button', { name: /添加连接/ }));
    fireEvent.click(screen.getByRole('button', { name: '自定义服务' }));
    fireEvent.change(screen.getByLabelText('配置名称'), { target: { value: 'Save Anyway' } });
    fireEvent.change(screen.getByLabelText('Base URL'), { target: { value: 'https://example.test/v1' } });
    fireEvent.change(screen.getByLabelText('Model ID'), { target: { value: 'future-model' } });
    fireEvent.change(screen.getByLabelText('API 协议'), { target: { value: 'openai_chat_completions' } });
    fireEvent.change(screen.getByLabelText('API key'), { target: { value: 'draft-key' } });

    fireEvent.click(screen.getByRole('button', { name: '测试连接' }));
    await waitFor(() => expect(test).toHaveBeenCalledOnce());
    const save = screen.getByRole('button', { name: '保存配置' });
    await waitFor(() => expect((save as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(add).toHaveBeenCalledWith(expect.objectContaining({
      source: 'user_declared',
      api_key: 'draft-key',
    })));
  });

  it('sorts provider names and model IDs alphabetically in their selectors', async () => {
    const adapter = new FakeAdapter();
    const originalCatalog = adapter.modelCatalog.bind(adapter);
    vi.spyOn(adapter, 'modelCatalog').mockImplementation(async () => {
      const catalog = await originalCatalog();
      const baseModel = catalog.routes[0].models[0];
      return {
        ...catalog,
        routes: [{
          route_id: 'zulu',
          display_name: 'Zulu Provider',
          models: [],
        }, {
          route_id: 'alpha',
          display_name: 'alpha Provider',
          models: [
            { ...baseModel, model_id: 'zeta-model', display_name: 'Zeta Model' },
            { ...baseModel, model_id: 'Alpha-model', display_name: 'Alpha Model' },
            { ...baseModel, model_id: 'middle-model', display_name: 'Middle Model' },
          ],
        }, {
          route_id: 'bravo',
          display_name: 'Bravo Provider',
          models: [],
        }],
      };
    });

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
    fireEvent.click(screen.getByRole('button', { name: /添加连接/ }));

    const providerSelect = await screen.findByLabelText('提供方') as unknown as HTMLSelectElement;
    expect([...providerSelect.options].slice(1).map((option) => option.value)).toEqual([
      'alpha', 'bravo', 'zulu',
    ]);

    fireEvent.change(providerSelect, { target: { value: 'alpha' } });
    const modelSelect = screen.getByLabelText('模型') as unknown as HTMLSelectElement;
    expect([...modelSelect.options].slice(1).map((option) => option.value)).toEqual([
      'Alpha-model', 'middle-model', 'zeta-model',
    ]);
  });

  it('keeps catalog routes visible when their wire adapters are not executable', async () => {
    const adapter = new FakeAdapter();
    const originalCatalog = adapter.modelCatalog.bind(adapter);
    vi.spyOn(adapter, 'modelCatalog').mockImplementation(async () => {
      const catalog = await originalCatalog();
      return {
        ...catalog,
        routes: [...catalog.routes, {
          route_id: 'catalog-only',
          display_name: 'Catalog Only Provider',
          models: [{
            model_id: 'catalog-only-model',
            display_name: 'Catalog Only Model',
            wire_dialect: 'provider_native' as const,
            context_tokens: 256000,
            input_tokens: 256000,
            output_tokens: 8192,
            tool_call: null,
            input_modalities: null,
            output_modalities: null,
            wire_shape_hint: null,
            wire_apis: [
              {
                wire_api: 'openai_chat_completions' as const,
                executable: false,
                reason: 'route_wire_adapter_unavailable',
                endpoint: null,
              },
              {
                wire_api: 'openai_responses' as const,
                executable: false,
                reason: 'route_wire_adapter_unavailable',
                endpoint: null,
              },
            ],
          }],
        }],
      };
    });

    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
    fireEvent.click(screen.getByRole('button', { name: /添加连接/ }));

    await screen.findByRole('option', { name: 'Catalog Only Provider' });
    fireEvent.change(screen.getByLabelText('提供方'), { target: { value: 'catalog-only' } });
    fireEvent.change(screen.getByLabelText('模型'), { target: { value: 'catalog-only-model' } });

    expect(document.querySelector('.settings-fee svg')).not.toBeNull();
    expect((screen.getByLabelText('API 协议') as unknown as HTMLSelectElement).disabled).toBe(true);
    expect(screen.getByRole('option', { name: 'Chat Completions（暂不支持）' })).toBeTruthy();
    expect(screen.getByRole('option', { name: 'Responses（暂不支持）' })).toBeTruthy();
  });

  it('keeps the inspector mounted and open when restoring the session to a floating window', async () => {
    renderWorkbench(<PulsaraApp adapter={new FakeAdapter()} />);
    const inspector = await openSessionWorkspace();
    const owner = inspector.closest<HTMLElement>('.session-canvas-window')!;
    fireEvent.click(within(owner).getByRole('button', { name: '还原会话窗口' }));
    expect(owner.dataset.mode).toBe('floating');
    expect(within(owner).getByRole('complementary', { name: '会话标签工作区' })).toBe(inspector);
    expect(inspector.classList.contains('is-open')).toBe(true);
    fireEvent.click(within(inspector).getByRole('button', { name: '收起工作区' }));
    expect(inspector.classList.contains('is-open')).toBe(false);
  });

  it('opens the models settings section from the picker gear and keeps the regular settings entry unchanged', async () => {
    renderWorkbench(<PulsaraApp adapter={new FakeAdapter()} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(await screen.findByRole('button', { name: 'test-model' }));
    expect(screen.queryByRole('button', { name: '管理模型配置' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '模型设置' }));
    expect(await screen.findByRole('heading', { name: '模型连接' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '模型连接' }).classList.contains('is-active')).toBe(true);
    expect(screen.queryByRole('heading', { name: '外观' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '会话' }));
    fireEvent.click(screen.getByRole('button', { name: '设置' }));
    expect(await screen.findByRole('heading', { name: '外观' })).toBeTruthy();
  });

  it('changes reasoning directly from the toolbar and dismisses its menu without resetting it', async () => {
    const adapter = new FakeAdapter();
    const update = vi.spyOn(adapter, 'updateModelCallBinding');
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: /推理 medium/ }));
    fireEvent.click(screen.getByRole('button', { name: 'high' }));
    const trigger = await screen.findByRole('button', { name: /推理 high/ });
    expect(update).toHaveBeenCalledTimes(1);
    fireEvent.click(trigger);
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(trigger);
    expect(screen.getAllByRole('button', { name: /推理 high/ })).toHaveLength(1);
    fireEvent.pointerDown(screen.getByRole('heading', { name: '准备发布' }));
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    const label = document.querySelector('.model-chip__label');
    expect(label?.textContent).toBe('test-model');
    for (const field of ['Local Test', 'test-model', 'Responses']) expect(label?.closest('button')?.title).toContain(field);
    expect(update).toHaveBeenCalledTimes(1);
  });

  it('keeps an exact reasoning selection until the user changes it again', async () => {
    const adapter = new FakeAdapter();
    const update = vi.spyOn(adapter, 'updateModelCallBinding');
    const first = renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });

    fireEvent.click(screen.getByRole('button', { name: /推理 medium/ }));
    expect(document.querySelector('.reasoning-budget')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'high' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith(
      'session:bwpogagzox7onyn52iumyctnkq',
      {
        connection_id: 'model-connection:00000000000000000000000000000000',
        reasoning: { kind: 'effort', value: 'high' },
      },
    ));
    expect(await screen.findByRole('button', { name: /推理 high/ })).toBeTruthy();

    first.unmount();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    expect(screen.getByRole('button', { name: /推理 high/ })).toBeTruthy();
    expect(update).toHaveBeenCalledTimes(1);
  });

  it('shows a warning and adopts the kernel default when a reasoning choice is stale', async () => {
    const adapter = new FakeAdapter();
    adapter.updateModelCallBinding = vi.fn(async (sessionId, binding) => {
      const accepted = {
        ...binding,
        reasoning: { kind: 'effort' as const, value: 'medium' },
      };
      adapter.sessions = adapter.sessions.map((session) => session.id === sessionId
        ? { ...session, modelCallBinding: accepted }
        : session);
      return { modelCallBinding: accepted, reasoningPreferenceReset: true };
    });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });

    fireEvent.click(screen.getByRole('button', { name: /推理 medium/ }));
    fireEvent.click(screen.getByRole('button', { name: 'high' }));

    await findToast('warning');
    expect(activeToast('success')).toBeNull();
    expect(screen.getByRole('button', { name: /推理 medium/ })).toBeTruthy();
  });





  it('refreshes loaded session facts and distinguishes the current page connection', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [
      initialSession,
      {
        id: 'session:rwuinpszanxoixj2vggg73xnqi',
        title: '继续检查',
        subtitle: '13 条记录',
        status: 'completed',
        updatedAt: '5 分钟前',
        live: false,
      },
    ];
    const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);

    await screen.findByRole('heading', { name: '准备发布' });
    expect(container.querySelector('.session-item.is-active')).toBe(screen.getByRole('button', {name: sessionItemName(/准备发布/)}));
    expect(container.querySelectorAll('.session-presence--current')).toHaveLength(1);
    expect(container.querySelectorAll('.session-presence--loaded')).toHaveLength(0);
    expect(container.querySelectorAll('.session-presence--resumable')).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: sessionItemName(/继续检查/) }));
    await screen.findByRole('heading', { name: '继续检查' });
    expect(container.querySelector('.session-item.is-active')).toBe(screen.getByRole('button', {name: sessionItemName(/继续检查/)}));
    expect(container.querySelectorAll('.session-presence--current')).toHaveLength(1);
    expect(container.querySelectorAll('.session-presence--loaded')).toHaveLength(1);
    expect(container.querySelectorAll('.session-presence--resumable')).toHaveLength(0);
    await waitFor(() => expect(adapter.listSessions).toHaveBeenCalledTimes(3));
  });

  it('groups sessions into collapsible project directories and a final quick-start section', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [{
      ...initialSession,
      workspace: { id: 'project-alpha', name: 'alpha', path: '/tmp/alpha', kind: 'project' },
    }, {
      id: 'session:gbfo5cwwh3xmufskza3dqhrvry', title: '继续 alpha', subtitle: '7 条记录', status: 'completed',
      updatedAt: '3 分钟前', live: false,
      workspace: { id: 'project-alpha', name: 'alpha', path: '/tmp/alpha', kind: 'project' },
    }, {
      id: 'session:2lgjrvv6npbfqodkifluiyaro4', title: '检查 beta', subtitle: '4 条记录', status: 'completed',
      updatedAt: '10 分钟前', live: false,
      workspace: { id: 'project-beta', name: 'beta', path: '/tmp/beta', kind: 'project' },
    }, {
      id: 'session:5hpvqyxq6idcedgszwpg2xfgvi', title: '快速排查', subtitle: '2 条记录', status: 'completed',
      updatedAt: '昨天', live: false,
      workspace: { id: 'quick-one', name: '快速开始', path: '/tmp/pulsara-quick', kind: 'quick' },
    }];

    const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const directoryTree = screen.getByRole('region', { name: '会话目录' });
    expect(container.querySelector('.workspace-heading')).toBeNull();
    expect(within(directoryTree).getByRole('button', { name: '从目录中打开' }).getAttribute('aria-expanded')).toBe('true');
    expect(within(directoryTree).getByRole('button', { name: '快速开始' }).getAttribute('aria-expanded')).toBe('true');
    const alphaGroup = within(directoryTree).getByRole('region', { name: 'alpha 会话' });
    expect(within(alphaGroup).getByText('准备发布')).toBeTruthy();
    expect(within(alphaGroup).getByText('继续 alpha')).toBeTruthy();
    expect(within(directoryTree).getByText('快速排查')).toBeTruthy();
    expect(within(directoryTree).queryByText('3 分钟前')).toBeNull();
    expect(within(directoryTree).queryByText('10 分钟前')).toBeNull();
    expect(within(directoryTree).queryByText('昨天')).toBeNull();
    expect(directoryTree.querySelector('.session-section:last-child')?.classList.contains('session-section--quick')).toBe(true);

    fireEvent.click(within(alphaGroup).getByRole('button', { name: 'alpha' }));
    expect(within(alphaGroup).queryByText('准备发布')).toBeNull();
    expect(within(alphaGroup).queryByText('继续 alpha')).toBeNull();

    fireEvent.click(within(directoryTree).getByRole('button', { name: '从目录中打开' }));
    fireEvent.click(within(directoryTree).getByRole('button', { name: '快速开始' }));
    expect(within(directoryTree).queryByRole('region', { name: 'alpha 会话' })).toBeNull();
    expect(within(directoryTree).queryByText('快速排查')).toBeNull();
    expect(within(directoryTree).getByRole('button', { name: '从目录中打开' })).toBeTruthy();
    expect(within(directoryTree).getByRole('button', { name: '快速开始' })).toBeTruthy();
  });

  it('creates a scheduled quick session with its selected model while retaining the current chat connection', async () => {
    const adapter = new FakeAdapter();
    vi.spyOn(LocalScheduledTasksApi.prototype, 'listSessions').mockResolvedValue({sessions:[],next_cursor:null});
  const list = vi.spyOn(LocalScheduledTasksApi.prototype, 'list').mockResolvedValue({tasks:[], next_cursor:null});
    const preview = vi.spyOn(LocalScheduledTasksApi.prototype, 'preview').mockResolvedValue({next_run_at:'2026-10-06T00:00:00Z', local_time_fold:null});
    const create = vi.spyOn(LocalScheduledTasksApi.prototype, 'create').mockImplementation(async (session_id, values) => ({...values, session_id, id:'scheduled:test', revision:1, status:'PAUSED', next_run_at:null}));
    try {
      renderWorkbench(<PulsaraApp adapter={adapter} />);
      await screen.findByRole('heading', {name:'准备发布'});
      const connection = adapter.lastConnection;
      const connectCount = adapter.connectCalls.length;
      fireEvent.click(screen.getByRole('button', {name:'定时任务'}));
      fireEvent.click(await screen.findByRole('button', {name:'新建任务'}));
      fireEvent.change(screen.getByRole('combobox', {name:'供应商 / 模型'}), {target:{value:bootstrap.model_configurations[0].id}});
      fireEvent.change(screen.getByRole('combobox', {name:'推理强度'}), {target:{value:JSON.stringify({kind:'effort', value:'high'})}});
      fireEvent.change(screen.getByRole('textbox', {name:'名称'}), {target:{value:'每日检查'}});
      fireEvent.change(screen.getByRole('textbox', {name:'提示词'}), {target:{value:'检查工作区并报告'}});
      fireEvent.click(screen.getByRole('button', {name:'保存任务'}));
      await waitFor(() => expect(create).toHaveBeenCalledOnce());
      expect(adapter.createSession).toHaveBeenCalledExactlyOnceWith({kind:'quick'}, {connection_id:bootstrap.model_configurations[0].id, reasoning:{kind:'effort', value:'high'}});
      expect(create).toHaveBeenCalledWith('session:hrluejkx3v2ajzf4ec6bb3ierm', expect.objectContaining({timezone:'Asia/Shanghai', permission_mode:'bypass-permissions'}));
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
      expect(screen.getByRole('heading', {name:'定时任务'})).toBeTruthy();
      expect(adapter.connectCalls).toHaveLength(connectCount);
      expect(adapter.lastConnection).toBe(connection);
    } finally {list.mockRestore(); preview.mockRestore(); create.mockRestore();}
  });

  it('creates a quick-start session before asking for the first task', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: /新建会话/ }));
    expect(screen.getByRole('heading', { name: '新建会话' })).toBeTruthy();
    expect(screen.getByRole('radio', { name: /快速开始/ })).toBeTruthy();
    expect(screen.getByRole('radio', { name: /指定目录/ })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /^创建会话/ }));
    await waitFor(() => expect(adapter.createSession).toHaveBeenCalledWith({ kind: 'quick' }));
    expect(await screen.findByRole('heading', { name: isWelcomeHeading })).toBeTruthy();
  });

  it('selects a directory from the sidebar and adds to its existing collapsed group', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [{ ...initialSession, workspace: {
      id: 'project-workspace', name: 'project', path: '/tmp/project', kind: 'project',
    } }];
    const picked = deferred<string | null>();
    adapter.pickWorkspaceDirectory.mockImplementationOnce(() => picked.promise);
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const tree = screen.getByRole('region', { name: '会话目录' });
    fireEvent.click(within(tree).getByRole('button', { name: 'project' }));
    fireEvent.click(within(tree).getByRole('button', { name: '从目录中打开' }));
    const add = within(tree).getByRole('button', { name: '选择目录并创建会话' });
    const connectionsBeforePicker = adapter.connectCalls.length;
    fireEvent.click(add);
    fireEvent.click(add);
    expect(adapter.pickWorkspaceDirectory).toHaveBeenCalledTimes(1);
    expect(adapter.pickWorkspaceDirectory).toHaveBeenCalledWith(expect.any(AbortSignal));
    expect(add.getAttribute('aria-busy')).toBe('false');
    expect(add).toHaveProperty('disabled', true);
    expect(adapter.connectCalls).toHaveLength(connectionsBeforePicker);
    expect(screen.getByRole('heading', { name: '准备发布' })).toBeTruthy();
    expect((within(tree).getByRole('button', { name: '创建快速开始会话' }) as HTMLButtonElement).disabled).toBe(true);
    expect(adapter.createSession).not.toHaveBeenCalled();
    await act(async () => picked.resolve('/tmp/project'));
    await waitFor(() => expect(adapter.createSession).toHaveBeenCalledExactlyOnceWith({ kind: 'project', path: '/tmp/project' }));
    const group = within(tree).getByRole('region', { name: 'project 会话' });
    expect(within(tree).getAllByRole('region', { name: 'project 会话' })).toHaveLength(1);
    expect(within(group).getByText('准备发布')).toBeTruthy();
    expect(within(group).getByText('新会话')).toBeTruthy();
    expect(within(group).getByRole('button', { name: 'project' }).getAttribute('aria-expanded')).toBe('true');
    expect(screen.queryByRole('dialog', { name: '新建会话' })).toBeNull();
    expect(adapter.connectCalls.at(-1)?.sessionId).toBe('session:hrluejkx3v2ajzf4ec6bb3ierm');
  });

  it.each(['project', 'quick'] as const)('creates a %s session directly from its sidebar plus', async kind => {
    const adapter = new FakeAdapter();
    adapter.sessions = [{ ...initialSession, workspace: {
      id: 'project-workspace', name: 'project', path: '/tmp/ project ', kind: 'project',
    } }];
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const tree = screen.getByRole('region', { name: '会话目录' });
    const toggleName = kind === 'quick' ? '快速开始' : 'project';
    fireEvent.click(within(tree).getByRole('button', { name: toggleName }));
    fireEvent.click(within(tree).getByRole('button', {
      name: kind === 'quick' ? '创建快速开始会话' : '在 project 中创建会话',
    }));
    await waitFor(() => expect(adapter.createSession).toHaveBeenCalledExactlyOnceWith(
      kind === 'quick' ? { kind: 'quick' } : { kind: 'project', path: '/tmp/ project ' },
    ));
    expect(adapter.pickWorkspaceDirectory).not.toHaveBeenCalled();
    expect(within(tree).getByRole('button', { name: toggleName }).getAttribute('aria-expanded')).toBe('true');
    expect(within(tree).getByText('新会话')).toBeTruthy();
    expect(screen.queryByRole('dialog', { name: '新建会话' })).toBeNull();
    expect(await screen.findByRole('heading', { name: isWelcomeHeading })).toBeTruthy();
  });

  it.each(['cancel', 'error'] as const)('keeps the current session when sidebar directory selection ends with %s', async outcome => {
    const adapter = new FakeAdapter();
    if (outcome === 'cancel') adapter.pickWorkspaceDirectory.mockResolvedValueOnce(null);
    else adapter.pickWorkspaceDirectory.mockRejectedValueOnce(new Error('无法打开系统目录窗口'));
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const add = screen.getByRole('button', { name: '选择目录并创建会话' }) as HTMLButtonElement;
    fireEvent.click(add);
    await waitFor(() => expect(add.disabled).toBe(false));
    expect(adapter.createSession).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: '准备发布' })).toBeTruthy();
    if (outcome === 'error') expect(screen.getByText('无法打开系统目录窗口')).toBeTruthy();
  });

  it('discards a late sidebar picker result after leaving the workbench', async () => {
    const adapter = new FakeAdapter();
    const picked = deferred<string | null>();
    adapter.pickWorkspaceDirectory.mockImplementationOnce(() => picked.promise);
    const view = renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: '选择目录并创建会话' }));
    const signal = (adapter.pickWorkspaceDirectory.mock.calls[0] as unknown as [AbortSignal])[0];
    view.unmount();
    expect(signal.aborted).toBe(true);
    await act(async () => picked.resolve('/tmp/project'));
    expect(adapter.createSession).not.toHaveBeenCalled();
  });

  it('blocks duplicate sidebar creates and restores the buttons after failure', async () => {
    const adapter = new FakeAdapter();
    const creation = deferred<SessionSummary>();
    adapter.createSession.mockImplementationOnce(() => creation.promise);
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const add = screen.getByRole('button', { name: '创建快速开始会话' }) as HTMLButtonElement;
    fireEvent.click(add);
    fireEvent.click(add);
    expect(adapter.createSession).toHaveBeenCalledTimes(1);
    expect(add.disabled).toBe(true);
    await act(async () => creation.reject(new Error('目录不可用')));
    await waitFor(() => expect(add.disabled).toBe(false));
    expect((await findToast('warning')).textContent).toContain('目录不可用');
    expect(screen.getByRole('heading', { name: '准备发布' })).toBeTruthy();
  });

  it('keeps a pending global directory selection when only the selected session disconnects', async () => {
    const adapter = new FakeAdapter();
    const picked = deferred<string | null>();
    const recovery = deferred<void>();
    const connect = adapter.connect.bind(adapter);
    let disconnect!: (error: Error) => void;
    adapter.pickWorkspaceDirectory.mockImplementationOnce(() => picked.promise);
    vi.spyOn(adapter, 'connect')
      .mockImplementationOnce(async (...args) => {
        const connection = await connect(...args);
        vi.spyOn(connection, 'observe').mockImplementation(() => new Promise((_resolve, reject) => { disconnect = reject; }));
        return connection;
      })
      .mockImplementationOnce(async (...args) => { await recovery.promise; return connect(...args); });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: '选择目录并创建会话' }));
    const signal = (adapter.pickWorkspaceDirectory.mock.calls[0] as unknown as [AbortSignal])[0];
    await act(async () => disconnect(new Error('connection lost')));
    expect(signal.aborted).toBe(false);
    expect(adapter.createSession).not.toHaveBeenCalled();
    await act(async () => picked.resolve('/tmp/project'));
    await waitFor(() => expect(adapter.createSession).toHaveBeenCalledWith({kind: 'project', path: '/tmp/project'}));
    await act(async () => recovery.resolve());
  });

  it('binds plan and permission choices to the next composer submission', async () => {
    const adapter = new FakeAdapter();
    const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: /新建会话/ }));
    fireEvent.click(screen.getByRole('button', { name: /^创建会话/ }));
    await screen.findByRole('heading', { name: isWelcomeHeading });

    fireEvent.click(screen.getByRole('button', { name: /选择模型/ }));
    fireEvent.click(screen.getByRole('button', { name: /Local Test · test-model/ }));
    await waitFor(() => expect(adapter.sessions[0].modelCallBinding?.connection_id).toBe(
      'model-connection:00000000000000000000000000000000',
    ));

    fireEvent.click(focusedPane().getByRole('button', { name: '添加文件、技能或规划' }));
    fireEvent.click(focusedPane().getByRole('button', { name: '先规划' }));
    const permissionTrigger = focusedPane().getByRole('button', { name: /完全访问/ });
    expect(permissionTrigger.classList.contains('is-danger')).toBe(true);
    fireEvent.click(permissionTrigger);
    const menu = within(container.querySelector<HTMLElement>('.permission-menu')!);
    const readOnly = menu.getByRole('button', {name: /只读/});
    const full = menu.getByRole('button', {name: /完全访问/});
    expect(menu.getAllByRole('button')).toEqual([
      readOnly, menu.getByRole('button', {name: /每次询问/}), menu.getByRole('button', {name: /接受编辑/}), full,
    ]);
    expect(full.classList.contains('is-selected')).toBe(true);
    expect(full.querySelector('.permission-warning-icon')).not.toBeNull();
    fireEvent.click(readOnly);
    await typeComposer('验证新的前端任务', focusedPane());
    fireEvent.click(focusedPane().getByRole('button', { name: '发送' }));

    expect(await screen.findByText('验证新的前端任务')).toBeTruthy();
    expect(adapter.lastConnection?.enterPlan).toHaveBeenCalledWith('read-only');
    expect(adapter.lastConnection?.submitPrompt).toHaveBeenCalledWith(
      expect.stringMatching(/^command:[a-z2-7]{25}[aeimquy4]$/), textPrompt('验证新的前端任务'), 'read-only',
    );
    expect(focusedPane().getByRole('button', { name: /完全访问/ })).toBeTruthy();
  });

  it('leaves Enter to the input method while the composer is composing text', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const composer = screen.getByLabelText('发送给 Pulsara');

    await userEvent.click(composer);
    fireEvent.compositionStart(composer);
    await userEvent.type(composer, 'biruzhey', { skipClick: true });
    expect(fireEvent.keyDown(
      composer,
      { key: 'Enter', code: 'Enter', isComposing: true },
    )).toBe(true);

    expect(adapter.lastConnection?.submitPrompt).not.toHaveBeenCalled();
    expect(composer.textContent).toBe('biruzhey');

    fireEvent.compositionEnd(composer);
    expect(fireEvent.keyDown(
      composer,
      { key: 'Enter', code: 'Enter', keyCode: 229 },
    )).toBe(true);
    expect(adapter.lastConnection?.submitPrompt).not.toHaveBeenCalled();
    expect(composer.textContent).toBe('biruzhey');

    expect(fireEvent.keyDown(composer, { key: 'Enter', code: 'Enter' })).toBe(false);
    await waitFor(() => expect(adapter.lastConnection?.submitPrompt).toHaveBeenCalledWith(
      expect.stringMatching(/^command:[a-z2-7]{25}[aeimquy4]$/), textPrompt('biruzhey'),
      'bypass-permissions',
    ));
  });

  it('creates a session for an explicitly selected directory', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    fireEvent.click(screen.getByRole('button', { name: /新建会话/ }));
    fireEvent.click(screen.getByRole('radio', { name: /指定目录/ }));
    const pathPreview = screen.getByRole('textbox', { name: '目录路径' }) as HTMLInputElement;
    expect(pathPreview.readOnly).toBe(true);
    expect(pathPreview.value).toBe('');
    expect((screen.getByRole('button', { name: /^创建会话/ }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: '选择目录' }));
    await waitFor(() => expect(pathPreview.value).toBe('/tmp/project'));
    expect(adapter.pickWorkspaceDirectory).toHaveBeenCalledWith(expect.any(AbortSignal));
    fireEvent.click(screen.getByRole('button', { name: /^创建会话/ }));
    await waitFor(() => expect(adapter.createSession).toHaveBeenCalledWith({ kind: 'project', path: '/tmp/project' }));
  });

  it('renders a plan draft as Markdown and resolves it through the real interaction surface', async () => {
    const adapter = new FakeAdapter();
    adapter.interactionContent = { kind: 'plan-draft', body: SOURCE_FIDELITY_MARKDOWN };
    adapter.connectionValue = {
      ...projection(''),
      messages: [],
      isRunning: false,
      activeTurnId: undefined,
      interaction: {
        id: 'plan-review-1',
        kind: 'plan-draft',
        workflowId: 'plan-1',
        workflowRevision: 2,
      },
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);

    expect(await screen.findByText(/保留/)).toBeTruthy();
    expect(screen.getAllByText('read_file').length).toBeGreaterThan(0);
    expect(screen.getByLabelText('python 代码块').textContent).toContain('ROOT = "read-only"');
    expect(screen.queryByLabelText('TODO清单')).toBeNull();
    expect(screen.getByRole('button', { name: '展开TODO清单' }).hasAttribute('disabled')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: /批准并继续/ }));

    await waitFor(() => expect(adapter.lastConnection?.resolveInteraction).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'plan-review-1', kind: 'plan-draft' }),
      { kind: 'plan-draft', decision: 'approve' },
    ));
    await findToast('success');
  });

  it.each([
    ['cancel', '取消本次审批', { kind: 'plan-draft', decision: 'cancel' }],
    ['revise', '提交修改意见', {
      kind: 'plan-draft', decision: 'revise', revisionPrompt: {parts: [{type: 'text', text: '保留 `read_file` 与 ROOT'}]},
    }],
  ] as const)('keeps source plan text and interaction identity when choosing %s', async (
    _name,
    action,
    resolution,
  ) => {
    const adapter = new FakeAdapter();
    adapter.interactionContent = { kind: 'plan-draft', body: SOURCE_FIDELITY_MARKDOWN };
    const interaction = {
      id: 'plan-review-source', kind: 'plan-draft' as const,
      workflowId: 'plan-source', workflowRevision: 11, expiresAtUtc: '2099-01-01T00:00:00Z',
    };
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: false, activeTurnId: undefined, interaction,
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);

    expect(await screen.findByText(/ROOT = "read-only"/)).toBeTruthy();
    if (_name === 'revise') {
      fireEvent.click(screen.getByRole('button', { name: '提出修改' }));
      fireEvent.change(screen.getByPlaceholderText('说说你想调整的地方…'), {
        target: { value: resolution.revisionPrompt.parts[0].text },
      });
    }
    fireEvent.click(screen.getByRole('button', { name: action }));

    await waitFor(() => expect(adapter.lastConnection?.resolveInteraction).toHaveBeenCalledWith(
      interaction,
      resolution,
    ));
    await findToast('success');
  });

  it('shows exact duplicate queued bodies in queue order to an observer', async () => {
    // Expansion is offered on measured overflow. Keep the observer's existing
    // expansion assertion meaningful when jsdom has no layout engine.
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function () {
      return this.classList.contains('prompt-content-body') ? 40 : 0;
    });
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function () {
      return this.classList.contains('prompt-content-body') ? 120 : 0;
    });
    const adapter = new FakeAdapter();
    adapter.connectionRole = 'observer';
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: true, queuedCount: 2,
      queuedPrompts: [{
        queueItemId: 'queue-1', sourceKind: 'command', commandId: 'command-1', sequence: '1', status: 'pending',
        deliveryMode: 'steer', targetTurnId: 'turn-1', content: textPrompt('相同\n正文'), permission: 'read-only',
      }, {
        queueItemId: 'queue-2', sourceKind: 'command', commandId: 'command-2', sequence: '2', status: 'pending',
        deliveryMode: 'new-turn', content: textPrompt('相同\n正文'),
      }],
    };
    const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);

    const queue = await screen.findByRole('region', { name: '等待处理的输入' });
    expect([...queue.querySelectorAll('.prompt-content-body')].map((item) => item.textContent))
      .toEqual(['相同\n正文']);
    const steer = screen.getByRole('article', { name: '引导' });
    expect(within(steer).getByText('相同 正文')).toBeTruthy();
    expect(steer.closest('[data-queue-item-id]')?.getAttribute('data-queue-item-id')).toBe('queue-1');
    expect([...queue.querySelectorAll('article')].map((item) => item.dataset.queueItemId))
      .toEqual(['queue-2']);
    expect(queue.closest('.composer-wrap')).toBeTruthy();
    for (const name of ['发送', '编辑', '删除']) {
      expect(within(queue).queryByRole('button', { name })).toBeNull();
    }
    expect(within(queue).getByRole('button', { name: '展开' })).toBeTruthy();
    expect(container.querySelectorAll('.user-turn:not(.user-steer)')).toHaveLength(0);
    expect(container.querySelectorAll('.user-turn.user-steer')).toHaveLength(1);
  });

  it('removes an observed cancelled queue item after exact reconciliation', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionRole = 'observer';
    adapter.queryCommandResult = {
      commandId: 'command-observed', status: 'rejected', publicCode: 'USER_CANCELLED',
      publicMessage: 'Observed queue item was cancelled.',
      promptDelivery: {
        queueItemId: 'queue-observed', queueStatus: 'CANCELLED', deliveryMode: 'steer',
      },
    };
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: true, activeTurnId: 'turn-observed', eventSequence: 1,
      queuedCount: 0,
      queuedPrompts: [{
        queueItemId: 'queue-observed', sourceKind: 'command', commandId: 'command-observed', sequence: '1',
        status: 'pending', deliveryMode: 'steer', targetTurnId: 'turn-observed',
        content: textPrompt('观察者看到的队列正文'), permission: 'ask-permissions',
      }],
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    expect(await screen.findByText('观察者看到的队列正文')).toBeTruthy();
    const active = adapter.lastConnection!;

    active.emit({
      ...projection(''), messages: [], isRunning: true, eventSequence: 2,
      queuedCount: 0, queuedPrompts: [],
    });

    await waitFor(() => expect(active.queryCommand).toHaveBeenCalledWith('command-observed'));
    await waitFor(()=>expect(screen.queryByText('观察者看到的队列正文')).toBeNull());
    expect(screen.queryByRole('region',{name:'等待处理的输入'})).toBeNull();
    expect(document.querySelector('[data-queue-item-id="queue-observed"]')).toBeNull();
    expect(document.body.textContent).not.toContain('turn-observed');
    await findToast('warning');
  });

  it('automatically reads ROOT queue pages to the actual tail and confirms an omitted item before removing it', async () => {
    const adapter = new FakeAdapter();
    const first = {queueItemId:'queue-page-1',sourceKind:'command' as const,commandId:'command-page-1',
      sequence: '1',status:'pending' as const,deliveryMode:'new-turn' as const,content:textPrompt('first page')};
    const second = {queueItemId:'queue-page-2',sourceKind:'command' as const,commandId:'command-page-2',
      sequence: '2',status:'pending' as const,deliveryMode:'new-turn' as const,content:textPrompt('second page')};
    adapter.connectionRole = 'observer';
    adapter.connectionValue = {...projection(''),messages:[],isRunning:true,queuedCount:2,queuedPrompts:[first],rootQueueReadCut:{eventSequence:'1'}};
    const connect = adapter.connect.bind(adapter);
    vi.spyOn(adapter, 'connect').mockImplementation(async (...args) => {
      const reader = await connect(...args);
      reader.readQueuePage.mockImplementation(async (cursor?:string) => cursor
        ? {items:[second],nextCursor:null} : {items:[first],nextCursor:'1'});
      reader.readQueueItem.mockImplementation(async (id:string) => id === second.queueItemId ? second : null);
      return reader;
    });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    expect(await screen.findByText('first page')).toBeTruthy();
    expect(await screen.findByText('second page')).toBeTruthy();
    expect(screen.queryByRole('button', {name:'加载更多排队任务'})).toBeNull();
    const active = adapter.lastConnection!;
    const reads = active.readQueuePage.mock.calls.length;
    await act(async () => active.emit({...active.current(),liveRevision:active.current().liveRevision + 1,
      queuedPrompts:[{...first}]}));
    expect(active.readQueuePage).toHaveBeenCalledTimes(reads);
    await act(async () => active.emit({...active.current(),eventSequence:8,control:{...active.current().control},
      queuedPrompts:[{...first}]}));
    expect(active.readQueuePage).toHaveBeenCalledTimes(reads);
    active.readQueuePage.mockImplementation(async () => ({items:[first],nextCursor:null}));
    active.readQueuePage.mockRejectedValueOnce(new Error('暂时无法读取'));
    await act(async () => active.emit({...active.current(),eventSequence:9,rootQueueReadCut:{eventSequence:'9'}}));
    expect(screen.getByText('second page')).toBeTruthy();
    await act(async () => active.emit({...active.current(),queuedPrompts:[{...first}]}));
    await waitFor(() => expect(active.readQueueItem).toHaveBeenCalledWith('queue-page-2',expect.any(AbortSignal)));
    expect(screen.getByText('second page')).toBeTruthy();
    active.readQueueItem.mockResolvedValue(null);
    act(() => active.emit({...active.current(),eventSequence:10,queuedPrompts:[first,second]}));
    await waitFor(() => expect(document.querySelector('[data-queue-item-id="queue-page-2"]')).toBeNull());
    act(() => active.emit({...active.current(),eventSequence:11,queuedPrompts:[first]}));
    await waitFor(() => expect(document.querySelector('[data-queue-item-id="queue-page-2"]')).toBeNull());
  });

  it('shows the real ROOT tail beyond the 50-item page and slides it for a newly accepted input', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionRole = 'observer';
    const make = (sequence: number) => ({queueItemId:`preview-${sequence}`,sourceKind:'command' as const,
      commandId:`preview-command-${sequence}`,sequence:String(sequence),status:'pending' as const,
      deliveryMode:'new-turn' as const,content:textPrompt(`排队正文 ${sequence}`)});
    let all = Array.from({length:51},(_,index)=>make(index+1));
    adapter.connectionValue = {...projection(''),messages:[],isRunning:true,queuedCount:51,queuedPrompts:all.slice(0,50)};
    const connect = adapter.connect.bind(adapter);
    vi.spyOn(adapter,'connect').mockImplementation(async (...args) => {
      const reader = await connect(...args);
      reader.readQueuePage.mockImplementation(async cursor => cursor
        ? {items:all.slice(50),nextCursor:null} : {items:all.slice(0,50),nextCursor:'50'});
      reader.readQueueItem.mockImplementation(async id => all.find(item=>item.queueItemId===id)??null);
      return reader;
    });
    renderWorkbench(<PulsaraApp adapter={adapter}/>);
    const queue = await screen.findByRole('region',{name:'等待处理的输入'});
    await waitFor(()=>expect([...queue.querySelectorAll('article')].map(item=>item.dataset.queueItemId))
      .toEqual(['preview-1','preview-2','preview-3','preview-50','preview-51']));
    const omitted = () => queue.querySelector('.composer-queue__omission')!.textContent;
    expect(omitted()).toContain(String(all.length - queue.querySelectorAll('article').length));
    all = [...all,make(52)];
    act(()=>adapter.lastConnection!.emit({...adapter.lastConnection!.current(),eventSequence:5,queuedCount:52}));
    await waitFor(()=>expect([...queue.querySelectorAll('article')].map(item=>item.dataset.queueItemId))
      .toEqual(['preview-1','preview-2','preview-3','preview-51','preview-52']));
    expect(omitted()).toContain(String(all.length - queue.querySelectorAll('article').length));
    expect(adapter.lastConnection!.readQueuePage).toHaveBeenCalledWith('50',expect.any(AbortSignal));
    expect(within(queue).queryByRole('button',{name:'加载更多排队任务'})).toBeNull();
  });

  it.each(['cancelled','rejected'] as const)('does not create a queue card for an initial-hydration %s terminal', async (
    status,
  ) => {
    const adapter = new FakeAdapter();
    const transition: LocalPromptSubmission = {
      sessionId: 'session:bwpogagzox7onyn52iumyctnkq', connectionGeneration: 1,
      commandId: `command-${status}`, queueItemId: `queue-${status}`,
      contentUnavailable: true,
      deliveryMode: 'steer', targetTurnId: 'turn-race', permission: 'read-only',
      status, detail: `Queue ${status} before hydration completed.`,
    };
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: true, queuedCount: 0, queuedPrompts: [],
      promptTransitions: [transition],
    };

    renderWorkbench(<PulsaraApp adapter={adapter} />);

    await screen.findByRole('heading',{name:'准备发布'});
    expect(screen.queryByRole('region',{name:'等待处理的输入'})).toBeNull();
    expect(document.querySelector('[data-queue-item-id], [data-pending-message]')).toBeNull();
    expect(document.body.textContent).not.toContain(transition.targetTurnId);
    expect(document.body.textContent).not.toContain(transition.detail);
  });

  it.each(['starts promptly', 'keeps waiting', 'another row is already waiting'] as const)('keeps an idle send inline until it %s', async (outcome) => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: false, activeTurnId: undefined,
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const active = adapter.lastConnection!;
    const receipt = deferred<CommandReceipt>();
    active.submitPrompt.mockImplementationOnce(() => receipt.promise);
    await typeComposer('空闲时直接显示的输入');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(active.submitPrompt).toHaveBeenCalledTimes(1));
    const commandId = active.submitPrompt.mock.calls[0]![0];
    const bubble = document.querySelector(`[data-pending-message="${commandId}"]`)!;
    expect(bubble.closest('.thread-column')).toBeTruthy();
    expect(bubble.textContent).toContain('空闲时直接显示的输入');
    expect(bubble.getAttribute('aria-busy')).toBe('true');
    expect(bubble.querySelector('[role="status"]')).not.toBeNull();
    expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
    const queued: RuntimeProjection['queuedPrompts'] = [{
      queueItemId: 'idle-queue', sourceKind: 'command', commandId, sequence: '2', status: 'pending',
      deliveryMode: 'new-turn', content: textPrompt('空闲时直接显示的输入'), permission: 'read-only',
    }];
    if (outcome === 'another row is already waiting') {
      queued.unshift({ ...queued[0], queueItemId: 'other-queue', commandId: 'other-command',
        sequence: '1', sourceKind: 'command', content: textPrompt('另一条等待处理的输入') });
    }
    vi.useFakeTimers();
    try {
      await act(async () => receipt.resolve({ commandId, status: 'pending', promptDelivery: {
        queueItemId: 'idle-queue', queueStatus: 'PENDING', deliveryMode: 'new-turn',
      } }));
      await act(async () => active.emit({ ...projection(''), messages: [], eventSequence: 2,
        queuedCount: queued.length, queuedPrompts: queued, isRunning: false, activeTurnId: undefined,
      }));
      if (outcome !== 'another row is already waiting') {
        expect(document.querySelector(`[data-pending-message="${commandId}"]`)).toBe(bubble);
        expect(within(screen.getByRole('article', {name:'Pulsara 处理状态'})).getByRole('status')).toBeTruthy();
        expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
        expect(document.querySelector('.queue-badge')).toBeNull();
      }
      if (outcome === 'keeps waiting') {
        await act(async () => vi.advanceTimersByTimeAsync(PROMPT_QUEUE_TRANSITION_MS));
      }
      if (outcome !== 'starts promptly') {
        expect(document.querySelector(`[data-pending-message="${commandId}"]`)).toBeNull();
        const queue = screen.getByRole('region', { name: '等待处理的输入' });
        const row = within(queue).getByText('空闲时直接显示的输入').closest('article')!;
        expect(within(row).getByRole('button', { name: '编辑' })).toBeTruthy();
        expect(within(row).getByRole('button', { name: '删除' })).toBeTruthy();
        expect(document.querySelector('.queue-badge')?.textContent).toContain(String(queued.length));
      }
      await act(async () => active.emit({ ...projection(''), eventSequence: 3, messages: [{
        id: 'idle-entry', role: 'user', userKind: 'prompt', turnId: 'turn-1', time: '现在',
        body: '空闲时直接显示的输入',
        inputSource: { identityKind: 'queue', sourceKind: 'command', commandId, queueItemId: 'idle-queue', deliveryMode: 'new-turn' },
      }] }));
      await act(async () => vi.advanceTimersByTimeAsync(PROMPT_QUEUE_TRANSITION_MS));
      expect(document.querySelector('[data-pending-message]')).toBeNull();
      expect(screen.getAllByText('空闲时直接显示的输入')).toHaveLength(1);
      expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
      expect(active.submitPrompt).toHaveBeenCalledTimes(1);
    } finally {
      cleanup();
      vi.useRealTimers();
    }
  });

  it.each(['USER_STOPPED', 'HOST_TAKEOVER'])('separates consumed input delivery from stopped execution with reason %s', async terminalReason => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: false, activeTurnId: undefined,
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    adapter.lastConnection?.submitPrompt.mockImplementationOnce(async commandId => ({
      commandId,
      status: 'rejected',
      publicCode: terminalReason,
      publicMessage: 'The turn was interrupted and will not be replayed.',
      promptDelivery: {
        queueItemId: 'queue-consumed', queueStatus: 'CONSUMED',
        consumedEntryId: 'entry-consumed', deliveryMode: 'new-turn',
        execution: { status: 'stopped', terminal_reason: terminalReason },
      },
    }));

    await typeComposer('已经被消费的输入');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    await findToast('warning');
    expect(screen.getByLabelText('发送给 Pulsara').textContent).toBe('');
    const bubble = document.querySelector('[data-pending-message]') as HTMLElement;
    expect(bubble.getAttribute('aria-busy')).toBe('false');
    expect(within(bubble).getByRole('status')).toBeTruthy();
    expect(within(bubble).getByText('已经被消费的输入')).toBeTruthy();
    expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
  });

  it('keeps and reconciles a queued submission when its canonical pending row disappears', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: true, queuedCount: 0, queuedPrompts: [],
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const active = adapter.lastConnection!;
    active.submitPrompt.mockImplementationOnce(async commandId => ({
      commandId, status: 'pending',
      promptDelivery: {
        queueItemId: 'queue-terminal', queueStatus: 'PENDING', deliveryMode: 'new-turn',
      },
    }));
    active.queryCommand.mockImplementation(async commandId => ({
      commandId, status: 'rejected', publicCode: 'USER_CANCELLED',
      publicMessage: 'The queued prompt was cancelled.',
      promptDelivery: {
        queueItemId: 'queue-terminal', queueStatus: 'CANCELLED', deliveryMode: 'new-turn',
      },
    }));

    await typeComposer('随后被取消的输入');
    fireEvent.click(screen.getByRole('button', { name: '排队发送' }));
    await waitFor(() => expect(active.submitPrompt).toHaveBeenCalledTimes(1));
    const commandId = active.submitPrompt.mock.calls[0]?.[0] as string;

    active.emit({
      ...projection(''), messages: [], isRunning: true, eventSequence: 2,
      queuedCount: 1,
      queuedPrompts: [{
        queueItemId: 'queue-terminal', sourceKind: 'command', commandId, sequence: '1', status: 'pending',
        deliveryMode: 'new-turn', content: textPrompt('随后被取消的输入'), permission: 'accept-edits',
      }],
    });
    await waitFor(() => expect(document.querySelector(
      '[data-queue-item-id="queue-terminal"] .prompt-content-body',
    )?.textContent).toBe('随后被取消的输入'));

    active.emit({
      ...projection(''), messages: [], isRunning: true, eventSequence: 3,
      queuedCount: 0, queuedPrompts: [],
    });

    await waitFor(() => expect(active.queryCommand).toHaveBeenCalledWith(commandId));
    await waitFor(()=>expect(screen.queryByRole('region',{name:'等待处理的输入'})).toBeNull());
    expect(document.querySelector('[data-pending-message]')).toBeNull();
    await findToast('warning');
  });

  it('retains an uncertain submission in the composer and queries its original identity without a queue card', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {...projection(''),messages:[],isRunning:true,queuedPrompts:[],queuedCount:0};
    renderWorkbench(<PulsaraApp adapter={adapter}/>);
    await screen.findByRole('heading',{name:'准备发布'});
    const original = adapter.lastConnection!;
    original.submitPrompt.mockRejectedValueOnce(new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE','连接断开。',true));
    await typeComposer('需要保留的未确认原文');
    fireEvent.click(screen.getByRole('button',{name:'排队发送'}));
    expect((await findToast('warning')).textContent).toContain('连接断开。');
    expect(screen.getByLabelText('发送给 Pulsara').textContent).toBe('需要保留的未确认原文');
    expect(screen.queryByRole('region',{name:'等待处理的输入'})).toBeNull();
    const commandId = original.submitPrompt.mock.calls[0][0];
    expect(original.submitPrompt).toHaveBeenCalledTimes(1);
    expect(adapter.lastConnection!.queryCommand).toHaveBeenCalledWith(commandId);
    expect(adapter.lastConnection!.submitPrompt).not.toHaveBeenCalled();
  });

  it('queries the original command on the replacement connection after transport failure', async () => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: false, activeTurnId: undefined,
    };
    adapter.queryCommandResult = {
      commandId: 'resolved-by-query', status: 'rejected', publicCode: 'HOST_TAKEOVER',
      promptDelivery: {
        queueItemId: 'queue-network', queueStatus: 'CONSUMED',
        consumedEntryId: 'entry-network', deliveryMode: 'new-turn',
        execution: { status: 'stopped', terminal_reason: 'HOST_TAKEOVER' },
      },
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const original = adapter.lastConnection!;
    original.submitPrompt.mockRejectedValueOnce(
      new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', '连接断开。', true),
    );

    await typeComposer('网络未知输入');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(original.submitPrompt).toHaveBeenCalledTimes(1));
    const commandId = original.submitPrompt.mock.calls[0]?.[0] as string;

    await waitFor(() => expect(adapter.connectCalls).toHaveLength(2));
    await waitFor(() => expect(adapter.lastConnection?.queryCommand).toHaveBeenCalledWith(commandId));
    expect(original.queryCommand).not.toHaveBeenCalled();
    expect(adapter.lastConnection?.submitPrompt).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByLabelText('发送给 Pulsara').textContent).toBe(''));
    expect(activeToast('warning')).not.toBeNull();
  });

  it.each([
    ['HTTP_413', false, 'HTTP 请求正文超过 8 MiB。'],
    ['PROTOCOL_FRAME_OUT_OF_BOUNDS', true, '这次请求包含的数据过多。'],
  ] as const)('keeps the exact draft after definite upload rejection %s', async (
    code,
    retryable,
    reason,
  ) => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: false, activeTurnId: undefined,
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const active = adapter.lastConnection!;
    active.submitPrompt.mockRejectedValueOnce(new RuntimeApiError(code, reason, retryable));

    await typeComposer('保留\\"草稿');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    expect((await findToast('warning')).textContent).toContain(reason);
    const pendingMessage = document.querySelector('[data-pending-message]') as HTMLElement;
    expect(pendingMessage.getAttribute('aria-busy')).toBe('false');
    expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
    expect(screen.getAllByText(reason).length).toBeGreaterThan(0);
    expect(screen.getByLabelText('发送给 Pulsara').textContent).toBe('保留\\"草稿');
    expect(active.submitPrompt).toHaveBeenCalledWith(
      expect.any(String),
      textPrompt('保留\\"草稿'),
      'bypass-permissions',
    );
    expect(active.queryCommand).not.toHaveBeenCalled();
    expect(adapter.connectCalls).toHaveLength(1);
    expect(activeToast('success')).toBeNull();
    expect(within(pendingMessage).getByRole('status').textContent).toContain(reason);
  });

  it('does not publish a late prompt receipt from an old session onto the new session', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [initialSession, { ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '另一个会话', live: false }];
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: false, activeTurnId: undefined,
    };
    const receipt = deferred<CommandReceipt>();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const first = adapter.lastConnection!;
    first.submitPrompt.mockImplementationOnce(() => receipt.promise);

    await typeComposer('会话 A 的延迟输入');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(first.submitPrompt).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: sessionItemName(/另一个会话/) }));
    await screen.findByRole('heading', { name: '另一个会话' });

    const commandId = first.submitPrompt.mock.calls[0]![0];
    await act(async () => receipt.resolve({
      commandId, status: 'succeeded',
      promptDelivery: {
        queueItemId: 'queue-old-success', queueStatus: 'PENDING', deliveryMode: 'new-turn',
      },
    }));

    expect(activeToast('success')).toBeNull();
    expect(within(document.getElementById('session:hrluejkx3v2ajzf4ec6bb3ierm')!).queryByText('会话 A 的延迟输入')).toBeNull();
    expect(adapter.connectCalls).toHaveLength(2);
  });

  it('reconnects only the original session when its prompt fails in the background', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [initialSession, { ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '另一个会话', live: false }];
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: false, activeTurnId: undefined,
    };
    const receipt = deferred<CommandReceipt>();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const first = adapter.lastConnection!;
    first.submitPrompt.mockImplementationOnce(() => receipt.promise);

    await typeComposer('会话 A 的失败输入');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(first.submitPrompt).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: sessionItemName(/另一个会话/) }));
    await screen.findByRole('heading', { name: '另一个会话' });

    await act(async () => receipt.reject(
      new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', '会话 A 连接断开。', true),
    ));

    expect(adapter.connectCalls.map(call => call.sessionId)).toEqual([
      initialSession.id, 'session:hrluejkx3v2ajzf4ec6bb3ierm', initialSession.id,
    ]);
    expect(screen.getByRole('heading', { name: '另一个会话' })).toBeTruthy();
    expect(activeToast('warning')).toBeNull();
    expect(screen.queryByText('会话 A 连接断开。')).toBeNull();
  });

  it('does not publish a late interaction decision from an old session', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [initialSession, { ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '另一个会话', live: false }];
    adapter.connectionValue = {
      ...projection(''), messages: [], isRunning: false, activeTurnId: undefined,
      interaction: {
        id: 'plan-old-session', kind: 'plan-draft', workflowId: 'workflow-old', workflowRevision: 1, expiresAtUtc: '2099-01-01T00:00:00Z',
      },
    };
    const decision = deferred<CommandReceipt>();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByText('检查契约');
    const first = adapter.lastConnection!;
    first.resolveInteraction.mockImplementationOnce(() => decision.promise);

    fireEvent.click(screen.getByRole('button', { name: '取消本次审批' }));
    await waitFor(() => expect(first.resolveInteraction).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: sessionItemName(/另一个会话/) }));
    await screen.findByRole('heading', { name: '另一个会话' });

    await act(async () => decision.resolve({
      commandId: 'command-old-decision', status: 'succeeded',
      planDraftDecision: 'cancel',
    }));

    expect(activeToast('success')).toBeNull();
    expect(adapter.connectCalls).toHaveLength(2);
  });

});

describe('PR04 atomic queue action ownership', () => {
  const source = {
    queueItemId: 'queue-source', sourceKind: 'command', commandId: 'source-command', sequence: '1', status: 'pending' as const,
    deliveryMode: 'new-turn' as const, content: textPrompt('  keep\n原文  '), permission: 'read-only' as const,
    requestedPermission: 'ask-permissions' as const,
  };
  async function setup() {
    const adapter = new FakeAdapter();
    adapter.connectionValue = { ...projection(''), messages: [], queuedCount: 1, queuedPrompts: [source],
      control: { active_turns: [{ turn_id: 'turn-1', scope_kind: 'ROOT', status: 'RUNNING' }] } };
    const view = renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('region', { name: '等待处理的输入' });
    return { adapter, active: adapter.lastConnection!, ...view };
  }
  const accepted = (commandId: string): CommandReceipt => ({
    commandId, status: 'pending', publicCode: 'PROMPT_STEER_QUEUED', promptDelivery: {
      queueItemId: 'replacement', queueStatus: 'PENDING', deliveryMode: 'steer',
    },
  });

  it('accepts queued Plan revision on the running original turn without a successor', async () => {
    const adapter = new FakeAdapter();
    const interaction = {id:'review-current',kind:'plan-draft' as const,
      workflowId:'plan-current',workflowRevision:2,expiresAtUtc:'2099-01-01T00:00:00Z'};
    adapter.connectionValue = {...projection(''),messages:[],isRunning:true,activeTurnId:'turn-origin',
      queuedCount:1,queuedPrompts:[source],interaction,
      control:{active_turns:[{turn_id:'turn-origin',scope_kind:'ROOT',status:'RUNNING'}]}};
    renderWorkbench(<PulsaraApp adapter={adapter}/>);
    const queue = await screen.findByRole('region',{name:'等待处理的输入'});
    const active = adapter.lastConnection!;
    const steer = vi.spyOn(active,'steerQueuedPrompt');
    active.resolveInteraction.mockImplementationOnce(async (_interaction,_resolution,commandId) => ({
      commandId:commandId!,status:'succeeded',planDraftDecision:'revise',
    }));
    fireEvent.click(within(queue).getByRole('button',{name:'发送'}));
    await waitFor(()=>expect(active.resolveInteraction).toHaveBeenCalledWith(interaction,
      {kind:'plan-draft',decision:'revise',sourceQueueItemId:source.queueItemId},
      expect.stringMatching(/^command:[a-z2-7]{25}[aeimquy4]$/)));
    await waitFor(()=>expect(screen.queryByRole('region',{name:'等待处理的输入'})).toBeNull());
    expect(activeToast('warning')).toBeNull();
    expect(steer).not.toHaveBeenCalled();
    expect(active.submitPrompt).not.toHaveBeenCalled();
  });

  it('sends one text-free action, waits for ACK, then exactly replaces the optimistic card', async () => {
    const { active, container } = await setup();
    const pending = deferred<CommandReceipt>();
    const steer = vi.spyOn(active, 'steerQueuedPrompt').mockReturnValue(pending.promise);
    const cancel = vi.spyOn(active, 'cancelQueuedPrompt');
    const send = within(screen.getByRole('region', { name: '等待处理的输入' })).getByRole('button', { name: '发送' });
    fireEvent.click(send);
    fireEvent.click(send);
    expect(steer).toHaveBeenCalledTimes(1);
    const commandId = steer.mock.calls[0][0];
    expect(steer).toHaveBeenCalledWith(commandId, source.queueItemId, 'turn-1');
    expect(cancel).not.toHaveBeenCalled();
    expect(active.submitPrompt).not.toHaveBeenCalled();
    expect(screen.queryByRole('article', { name: '引导' })).toBeNull();
    pending.resolve(accepted(commandId));
    await screen.findByRole('article', { name: '引导' });
    expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
    expect(container.querySelector('.user-steer .prompt-content-body')?.textContent).toBe(
      promptContentTextProjection(source.content),
    );
    active.emit({ ...projection(''), queuedCount: 0, queuedPrompts: [], eventSequence: 3,
      messages: [{ id: 'canonical-steer', role: 'user', userKind: 'steer', turnId: 'turn-1',
        time: 'now', body: promptContentTextProjection(source.content), status: 'completed',
        inputSource: { identityKind: 'queue', sourceKind: 'command', commandId, queueItemId: 'replacement', deliveryMode: 'steer' } }],
    });
    await waitFor(() => expect(container.querySelector('[data-action-command-id]')).toBeNull());
    expect(screen.getAllByRole('article', { name: '引导' })).toHaveLength(1);
  });

  it('recovers a lost action ACK by querying its original command on the new connection', async () => {
    const { active, adapter } = await setup();
    const steer = vi.spyOn(active, 'steerQueuedPrompt').mockImplementation(async commandId => {
      adapter.queryCommandResult = accepted(commandId);
      throw new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', 'ACK lost', true);
    });
    fireEvent.click(within(screen.getByRole('region', { name: '等待处理的输入' })).getByRole('button', { name: '发送' }));
    await screen.findByRole('article', { name: '引导' });
    expect(adapter.connectCalls).toHaveLength(2);
    expect(steer).toHaveBeenCalledTimes(1);
    expect(adapter.lastConnection!.queryCommand).toHaveBeenCalledWith(steer.mock.calls[0][0]);
    expect(adapter.lastConnection!.submitPrompt).not.toHaveBeenCalled();
  });

  it('freezes the current canonical ROOT after reload instead of a stale live snapshot ROOT', async () => {
    const { active } = await setup();
    const steer = vi.spyOn(active, 'steerQueuedPrompt').mockImplementation(async commandId => accepted(commandId));
    active.emit({ ...active.current(), activeTurnId: 'turn-old-snapshot',
      control: { active_turns: [{ turn_id: 'turn-successor', scope_kind: 'ROOT', status: 'RUNNING' }] },
      eventSequence: 9,
    });
    fireEvent.click(within(screen.getByRole('region', { name: '等待处理的输入' })).getByRole('button', { name: '发送' }));
    expect(steer).toHaveBeenCalledWith(expect.any(String), source.queueItemId, 'turn-successor');
    await screen.findByRole('article', { name: '引导' });
  });

  it('does not send to the reloaded ROOT when canonical control has no RUNNING ROOT', async () => {
    const { active } = await setup();
    const steer = vi.spyOn(active, 'steerQueuedPrompt');
    active.emit({ ...active.current(), activeTurnId: 'turn-old-snapshot', control: {}, eventSequence: 10 });
    fireEvent.click(within(screen.getByRole('region', { name: '等待处理的输入' })).getByRole('button', { name: '发送' }));
    expect(steer).not.toHaveBeenCalled();
    await findToast('warning');
    expect(screen.getByRole('region', { name: '等待处理的输入' })).toBeTruthy();
  });

  it('keeps the exact source after the completion fence rejects the action', async () => {
    const { active, container } = await setup();
    vi.spyOn(active, 'steerQueuedPrompt').mockImplementation(async commandId => ({
      commandId, status: 'rejected', publicCode: 'STEER_TARGET_CLOSED', publicMessage: '当前任务已结束；输入仍按队列顺序处理。',
    }));
    fireEvent.click(within(screen.getByRole('region', { name: '等待处理的输入' })).getByRole('button', { name: '发送' }));
    await screen.findByText('当前任务已结束；输入仍按队列顺序处理。');
    expect(container.querySelector(
      '[data-queue-item-id="queue-source"] .prompt-content-body',
    )?.textContent).toBe(
      promptContentTextProjection(source.content),
    );
    expect(screen.queryByRole('article', { name: '引导' })).toBeNull();
    expect(active.submitPrompt).not.toHaveBeenCalled();
  });

  it('edits only after cancellation ACK and restores the requested permission', async () => {
    const { active } = await setup();
    const cancellation = deferred<CommandReceipt>();
    const cancel = vi.spyOn(active, 'cancelQueuedPrompt').mockReturnValue(cancellation.promise);
    fireEvent.click(screen.getByRole('button', { name: '编辑' }));
    const input = screen.getByLabelText('发送给 Pulsara');
    expect(input.textContent).toBe('');
    expect(screen.getByRole('region', { name: '等待处理的输入' })).toBeTruthy();
    await waitFor(() => expect(cancel).toHaveBeenCalledTimes(1));
    cancellation.resolve({ commandId: cancel.mock.calls[0][0], status: 'succeeded', publicCode: 'PROMPT_CANCELLED',
      promptDelivery: { queueItemId: source.queueItemId, queueStatus: 'CANCELLED', deliveryMode: 'new-turn' } });
    await waitFor(() => expect(composerIsDisabled(screen.getByLabelText('发送给 Pulsara')))
      .toBe(false));
    const restored = screen.getByLabelText('发送给 Pulsara');
    expect(restored.querySelector('br')).not.toBeNull();
    expect(restored.textContent).toContain('keep');
    expect(restored.textContent).toContain('原文');
    expect(screen.getByRole('button', { name: /每次询问/ })).toBeTruthy();
    await waitFor(() => expect(document.activeElement)
      .toBe(screen.getByLabelText('发送给 Pulsara')));
    expect(active.submitPrompt).not.toHaveBeenCalled();
    fireEvent.keyDown(restored, { key: 'Enter' });
    await waitFor(() => expect(active.submitPrompt).toHaveBeenCalledWith(
      expect.any(String),
      source.content,
      'ask-permissions',
    ));
  });

  it('hydrates every queued image before cancellation and restores exact typed nodes', async () => {
    const digest = `sha256:${'1'.repeat(64)}`;
    const imageSource = {
      ...source,
      queueItemId: 'queue-images',
      sourceKind: 'command', commandId: 'source-images',
      content: {
        parts: [
          { type: 'text' as const, text: 'before' },
          {
            type: 'image' as const,
            source: 'canonical' as const,
            digest,
            encodedBytes: 3,
            mediaType: 'image/png',
            width: 2,
            height: 1,
            refOrdinal: 0,
            owner: { kind: 'queue' as const, queueItemId: 'queue-images' },
          },
          { type: 'text' as const, text: '\nafter' },
          {
            type: 'image' as const,
            source: 'canonical' as const,
            digest,
            encodedBytes: 3,
            mediaType: 'image/png',
            width: 2,
            height: 1,
            refOrdinal: 1,
            owner: { kind: 'queue' as const, queueItemId: 'queue-images' },
          },
        ],
      },
    };
    const adapter = new FakeAdapter();
    adapter.connectionValue = {
      ...projection(''),
      messages: [],
      queuedCount: 1,
      queuedPrompts: [imageSource],
      control: {
        active_turns: [{ turn_id: 'turn-1', scope_kind: 'ROOT', status: 'RUNNING' }],
      },
    };
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const queue = await screen.findByRole('region', { name: '等待处理的输入' });
    expect(within(queue).getAllByRole('button', { name: /^打开 Figure [12]$/ }))
      .toHaveLength(2);
    const active = adapter.lastConnection!;
    const secondRead = deferred<Uint8Array>();
    const read = vi.spyOn(active, 'readPromptImage').mockImplementation(async (image) => {
      if (image.refOrdinal === 0) return new Uint8Array([1, 2, 3]);
      return secondRead.promise;
    });
    const cancel = vi.spyOn(active, 'cancelQueuedPrompt');

    fireEvent.click(within(queue).getByRole('button', { name: '编辑' }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    expect(read.mock.calls.map(([image]) => [image.owner, image.refOrdinal])).toEqual([
      [{ kind: 'queue', queueItemId: 'queue-images' }, 0],
      [{ kind: 'queue', queueItemId: 'queue-images' }, 1],
    ]);
    expect(cancel).not.toHaveBeenCalled();
    expect(screen.getByRole('region', { name: '等待处理的输入' })).toBeTruthy();
    expect(composerIsDisabled(screen.getByLabelText('发送给 Pulsara'))).toBe(true);

    secondRead.resolve(new Uint8Array([4, 5, 6]));
    await waitFor(() => expect(cancel).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(composerIsDisabled(
      screen.getByLabelText('发送给 Pulsara'),
    )).toBe(false));
    const composer = screen.getByLabelText('发送给 Pulsara');
    expect(within(composer).getAllByRole('button', { name: /^打开 Figure [12]$/ })).toHaveLength(2);
    expect(composer.textContent).toContain('before');
    expect(composer.textContent).toContain('after');
    await waitFor(() => expect(document.activeElement).toBe(composer));

    fireEvent.keyDown(composer, { key: 'Enter' });
    await waitFor(() => expect(active.submitPrompt).toHaveBeenCalledWith(
      expect.any(String),
      {
        parts: [
          { type: 'text', text: 'before' },
          {
            type: 'image', source: 'local',
            bytes: new Uint8Array([1, 2, 3]), declaredMediaType: 'image/png',
          },
          { type: 'text', text: '\nafter' },
          {
            type: 'image', source: 'local',
            bytes: new Uint8Array([4, 5, 6]), declaredMediaType: 'image/png',
          },
        ],
      },
      'ask-permissions',
    ));
  });

  it('rechecks its own action after a terminal source read and restores an edit committed between the two reads', async () => {
    const { active, adapter } = await setup();
    const cancel = vi.spyOn(active, 'cancelQueuedPrompt').mockRejectedValue(new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', 'ACK lost', true));
    fireEvent.click(screen.getByRole('button', {name:'编辑'}));
    await waitFor(()=>expect(adapter.connectCalls).toHaveLength(2));
    const next = adapter.lastConnection!;
    await waitFor(()=>expect(next.readQueueStatus).toHaveBeenCalledWith(source.queueItemId));
    const commandId = cancel.mock.calls[0][0];
    const missingRead = deferred<void>();
    const terminalRead = deferred<Awaited<ReturnType<typeof next.readQueueStatus>>>();
    const order: string[] = []; let reads = 0;
    next.queryCommand.mockImplementation(async id => {
      if (id !== commandId) return undefined;
      reads++;
      if (reads === 1) { order.push('action absent'); missingRead.resolve(); return undefined; }
      order.push('action succeeded');
      return {commandId:id,status:'succeeded',publicCode:'PROMPT_CANCELLED',promptDelivery:{queueItemId:source.queueItemId,queueStatus:'CANCELLED',deliveryMode:'new-turn'}};
    });
    next.readQueueStatus.mockImplementation(async id => {
      expect(id).toBe(source.queueItemId); await missingRead.promise;
      const terminal = await terminalRead.promise; order.push('source cancelled'); return terminal;
    });
    act(()=>next.emit({...next.current(),eventSequence:20}));
    await missingRead.promise;
    const composer = screen.getByLabelText('发送给 Pulsara');
    expect(composerIsDisabled(composer)).toBe(true);
    await act(async()=>terminalRead.resolve({queueItemId:source.queueItemId,status:'CANCELLED',deliveryMode:'new-turn'}));
    await waitFor(()=>expect(order).toEqual(['action absent','source cancelled','action succeeded']));
    await waitFor(()=>expect(composerIsDisabled(screen.getByLabelText('发送给 Pulsara'))).toBe(false));
    const restoredComposer = screen.getByLabelText('发送给 Pulsara');
    expect(restoredComposer.textContent).toContain('keep');expect(restoredComposer.textContent).toContain('原文');
    expect(document.querySelector('[data-queue-item-id="queue-source"]')).toBeNull();
    expect(cancel).toHaveBeenCalledTimes(1);expect(next.submitPrompt).not.toHaveBeenCalled();
    fireEvent.keyDown(restoredComposer,{key:'Enter'});
    await waitFor(()=>expect(next.submitPrompt).toHaveBeenCalledWith(expect.any(String),source.content,'ask-permissions'));
  });

  it('releases an unknown edit when its exact source has been canonically consumed', async () => {
    const { active, adapter } = await setup();
    const cancel = vi.spyOn(active, 'cancelQueuedPrompt').mockImplementation(async () => {
      // FIFO won; the rejection was not persisted as an action command.
      throw new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', 'rejection ACK lost', true);
    });
    fireEvent.click(screen.getByRole('button', { name: '编辑' }));
    await waitFor(() => expect(adapter.connectCalls).toHaveLength(2));
    const next = adapter.lastConnection!;
    await waitFor(() => expect(next.queryCommand).toHaveBeenCalledWith(cancel.mock.calls[0][0]));
    const input = screen.getByLabelText('发送给 Pulsara');
    expect(composerIsDisabled(input)).toBe(true);
    // Identical text from a different submission is not evidence about source.
    next.emit({ ...next.current(), eventSequence: 10, messages: [{
      id: 'other', role: 'user', userKind: 'prompt', time: 'now',
      body: promptContentTextProjection(source.content),
      inputSource: { identityKind: 'queue', sourceKind: 'command', commandId: 'other-command', queueItemId: 'other-queue', deliveryMode: 'new-turn' },
    }] });
    await waitFor(() => expect(next.queryCommand.mock.calls.length).toBeGreaterThan(1));
    expect(composerIsDisabled(input)).toBe(true);
    next.emit({ ...next.current(), eventSequence: 20, queuedPrompts: [], queuedCount: 0, messages: [{
      id: 'consumed-source', turnId: 'turn-next', entrySequence: 20,
      role: 'user', userKind: 'prompt', time: 'now',
      body: promptContentTextProjection(source.content),
      inputSource: { identityKind: 'queue', sourceKind: 'command', commandId: source.commandId, queueItemId: source.queueItemId, deliveryMode: 'new-turn' },
    }] });
    await waitFor(() => expect(composerIsDisabled(input)).toBe(false));
    expect(input.textContent).toBe('');
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(next.submitPrompt).not.toHaveBeenCalled();
  });

  it('reserves skill insertion as well as typing while an edit is in flight', async () => {
    const { active } = await setup();
    const pending = deferred<CommandReceipt>();
    const cancel = vi.spyOn(active, 'cancelQueuedPrompt').mockReturnValue(pending.promise);
    fireEvent.click(screen.getByRole('button', { name: '添加文件、技能或规划' }));
    await waitFor(() => expect((screen.getByRole('button', { name: '选择技能' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(await screen.findByRole('button', { name: '选择技能' }));
    const skill = screen.getByRole('button', { name: /\/pdf/ });
    fireEvent.click(screen.getByRole('button', { name: '编辑' }));
    // Even an already-open menu must not bypass the composer reservation.
    fireEvent.click(skill);
    await waitFor(() => expect(cancel).toHaveBeenCalledTimes(1));
    pending.resolve({ commandId: cancel.mock.calls[0][0], status: 'succeeded', publicCode: 'PROMPT_CANCELLED',
      promptDelivery: { queueItemId: source.queueItemId, queueStatus: 'CANCELLED', deliveryMode: 'new-turn' } });
    await waitFor(() => expect(composerIsDisabled(screen.getByLabelText('发送给 Pulsara')))
      .toBe(false));
    const restored = screen.getByLabelText('发送给 Pulsara');
    expect(restored.querySelector('[data-skill-reference]')).toBeNull();
    expect(restored.querySelector('br')).not.toBeNull();
    fireEvent.keyDown(restored, { key: 'Enter' });
    await waitFor(() => expect(active.submitPrompt).toHaveBeenCalledWith(
      expect.any(String),
      source.content,
      'ask-permissions',
    ));
  });

  it('queries a rejected steer even if no pending snapshot ever contained the replacement', async () => {
    const { active } = await setup();
    const steer = vi.spyOn(active, 'steerQueuedPrompt').mockImplementation(async commandId => accepted(commandId));
    const query = vi.spyOn(active, 'queryCommand').mockImplementation(async commandId => accepted(commandId));
    fireEvent.click(within(screen.getByRole('region', { name: '等待处理的输入' })).getByRole('button', { name: '发送' }));
    await screen.findByRole('article', { name: '引导' });
    const commandId = steer.mock.calls[0][0];
    query.mockImplementation(async id => id === source.commandId ? {
      commandId: id, status: 'succeeded', publicCode: 'PROMPT_CANCELLED',
      promptDelivery: { queueItemId: source.queueItemId, queueStatus: 'CANCELLED', deliveryMode: 'new-turn' },
    } : ({ commandId: id, status: 'rejected', publicCode: 'STEER_TARGET_TERMINAL',
      publicMessage: '目标任务已中断，引导未被接纳。',
      promptDelivery: { queueItemId: 'replacement', queueStatus: 'REJECTED', deliveryMode: 'steer' } }));
    active.emit({ ...active.current(), isRunning: false, control: { active_turns: [] },
      eventSequence: 10, messages: [], queuedPrompts: [], queuedCount: 0 });
    await waitFor(() => expect(screen.queryByRole('article', { name: '引导' })).toBeNull());
    expect(query).toHaveBeenCalledWith(commandId);
    expect(steer).toHaveBeenCalledTimes(1);
    expect(screen.getByText('目标任务已中断，引导未被接纳。')).toBeTruthy();
  });

  it('queries the exact consumed source when it is absent from visible history', async () => {
    const { active, adapter } = await setup();
    const cancel = vi.spyOn(active, 'cancelQueuedPrompt').mockRejectedValue(
      new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', 'rejection ACK lost', true),
    );
    fireEvent.click(screen.getByRole('button', { name: '编辑' }));
    await waitFor(() => expect(adapter.connectCalls).toHaveLength(2));
    const next = adapter.lastConnection!;
    await waitFor(() => expect(next.queryCommand).toHaveBeenCalledWith(cancel.mock.calls[0][0]));
    next.readQueueStatus.mockResolvedValue({queueItemId:source.queueItemId,status:'CONSUMED',deliveryMode:'new-turn',consumedEntryId:'entry:outside-visible-window'});
    next.emit({ ...next.current(), eventSequence: 20, messages: [], queuedPrompts: [], queuedCount: 0 });
    const input = screen.getByLabelText('发送给 Pulsara');
    await waitFor(() => expect(composerIsDisabled(input)).toBe(false));
    expect(next.readQueueStatus).toHaveBeenCalledWith(source.queueItemId);
    expect(input.textContent).toBe('');
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(next.submitPrompt).not.toHaveBeenCalled();
  });

  it('rechecks a newer cut after the original action query finishes without issuing concurrent queries', async () => {
    const { active } = await setup();
    const pendingQuery = deferred<CommandReceipt>();
    const steer = vi.spyOn(active, 'steerQueuedPrompt').mockImplementation(async id => accepted(id));
    const query = vi.spyOn(active, 'queryCommand').mockReturnValue(pendingQuery.promise);
    fireEvent.click(within(screen.getByRole('region', { name: '等待处理的输入' })).getByRole('button', { name: '发送' }));
    await screen.findByRole('article', { name: '引导' });
    const commandId = steer.mock.calls[0][0];
    await waitFor(() => expect(query).toHaveBeenCalledWith(commandId));
    query.mockImplementation(async id => id === source.commandId ? {
      commandId: id, status: 'succeeded', publicCode: 'PROMPT_CANCELLED',
      promptDelivery: { queueItemId: source.queueItemId, queueStatus: 'CANCELLED', deliveryMode: 'new-turn' },
    } : {
      commandId: id, status: 'rejected', publicCode: 'STEER_TARGET_TERMINAL',
      publicMessage: '目标任务已中断，引导未被接纳。',
      promptDelivery: { queueItemId: 'replacement', queueStatus: 'REJECTED', deliveryMode: 'steer' },
    });
    active.emit({ ...active.current(), isRunning: false, control: { active_turns: [] },
      eventSequence: 10, messages: [], queuedPrompts: [], queuedCount: 0 });
    await waitFor(() => expect(query).toHaveBeenCalledWith(source.commandId));
    expect(query.mock.calls.filter(([id]) => id === commandId)).toHaveLength(1);
    expect(screen.getByRole('article', { name: '引导' })).toBeTruthy();
    pendingQuery.resolve(accepted(commandId));
    await waitFor(() => expect(screen.queryByRole('article', { name: '引导' })).toBeNull());
    expect(query.mock.calls.filter(([id]) => id === commandId)).toHaveLength(2);
    expect(screen.getByText('目标任务已中断，引导未被接纳。')).toBeTruthy();
    expect(steer).toHaveBeenCalledTimes(1);
  });
});

function pr05Projection(busy = false): RuntimeProjection {
  return { ...projection('PR05'), hostSessionId: 'host:pr05', interaction: {
    id: 'interaction:pr05', kind: 'tool-confirmation', prompt: 'Allow terminal?', options: ['ALLOW', 'DENY'],
    expiresAtUtc: '2099-01-01T00:00:00Z', decisionInProgress: busy,
  } };
}

it.each([
  [false, 'PROTOCOL_TRANSPORT_CLOSED'], [true, 'PROTOCOL_TRANSPORT_CLOSED'],
  [false, 'INTERACTION_OUTCOME_UNKNOWN'], [true, 'INTERACTION_OUTCOME_UNKNOWN'],
] as const)('PR05 original command survives unknown ACK and card remount, projected busy=%s, code=%s', async (busy, code) => {
  const adapter = new FakeAdapter();
  adapter.connectionValue = pr05Projection();
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  const allow = await screen.findByRole('button', { name: /允许本次操作/ });
  const first = adapter.lastConnection!;
  const reconnects = code === 'PROTOCOL_TRANSPORT_CLOSED';
  first.resolveInteraction.mockRejectedValueOnce(new RuntimeApiError(code, 'lost ACK', reconnects));
  fireEvent.click(allow);
  await waitFor(() => expect(adapter.connectCalls).toHaveLength(reconnects ? 2 : 1));
  const submitted = first.resolveInteraction.mock.calls[0][1];
  expect(submitted.kind).toBe('tool');
  if (submitted.kind !== 'tool') throw new Error('expected tool command');
  expect(isCanonicalIdentity(submitted.commandId, 'command')).toBe(true);
  const recovered = adapter.lastConnection!;
  await waitFor(() => expect(recovered.queryCommand).toHaveBeenCalledWith(submitted.commandId));
  expect(screen.getByRole('button', { name: /允许本次操作/ }).hasAttribute('disabled')).toBe(true);
  await act(async () => recovered.emit({ ...pr05Projection(busy), liveControlRevision: 4 }));
  fireEvent.click(screen.getByRole('button', { name: /允许本次操作/ }));
  if (recovered !== first) expect(recovered.resolveInteraction).not.toHaveBeenCalled();
  expect(first.resolveInteraction).toHaveBeenCalledTimes(1);
});

it('PR05 projection prevents deciding while another controller is writing or confirming', async () => {
  const adapter = new FakeAdapter();
  adapter.connectionValue = pr05Projection(true);
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  const allow = await screen.findByRole('button', { name: /允许本次操作/ });
  expect(allow.hasAttribute('disabled')).toBe(true);
  expect(document.querySelector('.tool-confirmation-status time')).toBeNull();
  expect(document.querySelector('.tool-confirmation-status .is-spinning')).not.toBeNull();
  fireEvent.click(allow);
  expect(adapter.lastConnection!.resolveInteraction).not.toHaveBeenCalled();
});

it('PR05 late tool decision stays with A while B retains its draft and buttons', async () => {
  const adapter = new FakeAdapter();
  adapter.sessions = [initialSession, { ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '另一个会话', live: false }];
  adapter.connectionValue = pr05Projection();
  const pending = deferred<CommandReceipt>();
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  const allow = await screen.findByRole('button', { name: /允许本次操作/ });
  const first = adapter.lastConnection!;
  first.resolveInteraction.mockImplementationOnce(() => pending.promise);
  fireEvent.click(allow);
  const submitted = first.resolveInteraction.mock.calls[0][1];
  if (submitted.kind !== 'tool') throw new Error('expected tool');
  fireEvent.click(screen.getByRole('button', { name: sessionItemName(/另一个会话/) }));
  await screen.findByRole('heading', { name: '另一个会话' });
  const composer = await typeComposer('B private draft', focusedPane());
  await act(async () => pending.resolve({ commandId: submitted.commandId, status: 'succeeded', publicCode: 'INTERACTION_ALLOW' }));
  expect(composer.textContent).toBe('B private draft');
  expect(activeToast('success')).toBeNull();
  expect(adapter.connectCalls).toHaveLength(2);
});

it('PR05 queries a lost HTTP ACK before waiting for connection cleanup', async () => {
  const adapter = new FakeAdapter();
  adapter.connectionValue = pr05Projection();
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  const allow = await screen.findByRole('button', { name: /允许本次操作/ });
  const first = adapter.lastConnection!;
  const close = vi.spyOn(first, 'close').mockReturnValue(new Promise(() => {}));
  first.resolveInteraction.mockRejectedValueOnce(new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', 'HTTP ACK lost', true));
  first.queryCommand.mockImplementation(async commandId => ({ commandId, status: 'succeeded', publicCode: 'INTERACTION_ALLOW' }));
  fireEvent.click(allow);
  await findToast('success');
  const submitted = first.resolveInteraction.mock.calls[0][1];
  if (submitted.kind !== 'tool') throw new Error('expected tool');
  expect(first.queryCommand).toHaveBeenCalledWith(submitted.commandId);
  expect(first.resolveInteraction).toHaveBeenCalledTimes(1);
  expect(adapter.connectCalls).toHaveLength(1);
  expect(close).not.toHaveBeenCalled();
});

it('PR05 confirmed non-acceptance permits a new explicit click on the same valid confirmation', async () => {
  const adapter = new FakeAdapter();
  adapter.connectionValue = pr05Projection();
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  const allow = await screen.findByRole('button', { name: /允许本次操作/ });
  const active = adapter.lastConnection!;
  active.resolveInteraction.mockRejectedValueOnce(new RuntimeApiError('INTERACTION_NOT_ACCEPTED', 'confirmed rollback', false));
  fireEvent.click(allow);
  await findToast('warning');
  expect(active.queryCommand).not.toHaveBeenCalled();
  await waitFor(() => expect(allow.hasAttribute('disabled')).toBe(false));
  const first = active.resolveInteraction.mock.calls[0][1];
  active.resolveInteraction.mockImplementationOnce(async (_, resolution) => {
    if (resolution.kind !== 'tool') throw new Error('expected tool');
    return {commandId: resolution.commandId!, status: 'succeeded', publicCode: 'INTERACTION_ALLOW'};
  });
  fireEvent.click(allow);
  await findToast('success');
  expect(active.resolveInteraction).toHaveBeenCalledTimes(2);
  const second = active.resolveInteraction.mock.calls[1][1];
  if (first.kind !== 'tool' || second.kind !== 'tool') throw new Error('expected tool');
  expect(second.commandId).not.toBe(first.commandId);
  expect(adapter.connectCalls).toHaveLength(1);
});

it.each([false, true])('PR05 later unknown command recovers independently of old unresolved query, pending=%s', async pending => {
  const adapter = new FakeAdapter();
  adapter.connectionValue = pr05Projection();
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  const allow = await screen.findByRole('button', { name: /允许本次操作/ });
  const active = adapter.lastConnection!;
  const blocked = deferred<CommandReceipt | undefined>();
  const queries = new Map<string, number>();
  let firstCommand: string | undefined;
  active.resolveInteraction.mockRejectedValue(new RuntimeApiError('SERVER_OPERATION_FAILED', 'unknown', false));
  active.queryCommand.mockImplementation(commandId => {
    firstCommand ??= commandId;
    const count = (queries.get(commandId) ?? 0) + 1;
    queries.set(commandId, count);
    if (count === 1) return Promise.resolve(undefined); // Direct post-ACK read.
    if (commandId === firstCommand) return pending ? blocked.promise : Promise.resolve(undefined);
    return Promise.resolve({commandId, status: 'succeeded', publicCode: 'INTERACTION_ALLOW'});
  });
  fireEvent.click(allow);
  await waitFor(() => expect(queries.get(firstCommand!)).toBe(2));
  const next = pr05Projection();
  if (next.interaction?.kind !== 'tool-confirmation') throw new Error('expected confirmation');
  next.interaction = {...next.interaction, id: 'interaction:next'};
  next.liveControlRevision = 8;
  next.eventSequence = 8;
  await act(async () => active.emit(next));
  if (pending) expect(queries.get(firstCommand!)).toBe(2); // One read in flight per command/connection.
  const nextAllow = screen.getByRole('button', { name: /允许本次操作/ });
  await waitFor(() => expect(nextAllow.hasAttribute('disabled')).toBe(false));
  fireEvent.click(nextAllow);
  await findToast('success');
  const second = active.resolveInteraction.mock.calls[1][1];
  if (second.kind !== 'tool') throw new Error('expected tool');
  expect(queries.get(second.commandId!)).toBe(2);
  expect(active.resolveInteraction).toHaveBeenCalledTimes(2);
  await act(async () => blocked.resolve(undefined));
  const oldQueries = queries.get(firstCommand!);
  await act(async () => active.emit({...next, eventSequence: 9, liveControlRevision: 9}));
  expect(queries.get(firstCommand!)).toBe(oldQueries); // Ended old intent is retired.
  expect(nextAllow.hasAttribute('disabled')).toBe(true); // Accepted is never re-enabled by an empty read.
});


it.each(['sidebar', 'topbar', 'double-click'])('renames the session from %s and updates shared title displays', async (entry) => {
  const adapter = new FakeAdapter();
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByLabelText(`${initialSession.title} 更多操作`);
  if (entry === 'double-click') fireEvent.doubleClick(screen.getByRole('button', { name: new RegExp(initialSession.title + '当前会话') }));
  else if (entry === 'sidebar') fireEvent.click(await sidebarMenuTrigger());
  else fireEvent.click(await screen.findByRole('button', { name: '更多会话操作' }));
  if (entry !== 'double-click') {
    fireEvent.click(await screen.findByRole(entry === 'topbar' ? 'button' : 'menuitem', { name: entry === 'topbar' ? /重命名/ : '重命名' }));
  }
  const dialog = await screen.findByRole('dialog', { name: '重命名会话' });
  fireEvent.change(within(dialog).getByLabelText('会话标题'), { target: { value: '新的会话标题' } });
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '重命名会话' })).toBeNull());
  expect(adapter.renameSession).toHaveBeenCalledExactlyOnceWith(initialSession.id, '新的会话标题');
  expect(screen.getByLabelText('新的会话标题 更多操作')).toBeTruthy();
  expect(screen.getByRole('heading', { name: '新的会话标题' })).toBeTruthy();
});

it('replaces commands with session search and opens a result outside the loaded sidebar', async () => {
  const adapter = new FakeAdapter();
  const hidden = { ...initialSession, id: 'search-hidden', title: '搜索找到的旧会话', live: false };
  adapter.searchSessions.mockImplementation(async () => {
    adapter.sessions = [initialSession, hidden]; // Created elsewhere after the initial sidebar load.
    return { items: [{ session: hidden, matchKind: 'recent', snippet: '' }], nextCursor: null };
  });
  adapter.readSession.mockImplementation(async id => id === hidden.id ? hidden : initialSession);
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByLabelText(`${initialSession.title} 更多操作`);
  expect(screen.queryByRole('button', { name: '命令面板' })).toBeNull();
  expect(screen.queryByText(hidden.title)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /搜索会话/ }));
  fireEvent.click(await screen.findByRole('button', { name: new RegExp(hidden.title) }));
  await waitFor(() => expect(adapter.connectCalls.some(call => call.sessionId === hidden.id)).toBe(true));
  expect(adapter.readSession).toHaveBeenCalledWith(hidden.id);
  expect(screen.queryByRole('dialog', { name: '搜索会话' })).toBeNull();
  expect(await screen.findByRole('heading', { name: hidden.title })).toBeTruthy();
  fireEvent.keyDown(window, { key: 'k', metaKey: true });
  expect(await screen.findByRole('dialog', { name: '搜索会话' })).toBeTruthy();
  fireEvent.keyDown(screen.getByLabelText('搜索关键词'), { key: 'Escape' });
  expect(screen.queryByRole('dialog', { name: '搜索会话' })).toBeNull();
});

it('refreshes mutable Agent queue rows from a searched child opened in the main workbench', async () => {
  const adapter = new FakeAdapter();
  const child = {...initialSession, id: deriveIdentity('session', 'queue-search', 'child'), title: '搜索找到的子 Agent'};
  const queued = {
    queueItemId: deriveIdentity('queue', 'queue-search', 'instruction'), sourceKind: 'agent' as const, inputOrigin: 'AGENT_INSTRUCTION',
    sequence: '1', status: 'pending' as const, deliveryMode: 'new-turn' as const, content: textPrompt('依赖等待中'),
  };
  adapter.searchSessions.mockResolvedValue({items: [{session: child, matchKind: 'recent', snippet: ''}], nextCursor: null});
  adapter.readSession.mockImplementation(async id => id === child.id ? child : initialSession);
  adapter.connectionValues.set(child.id, {...projection(''), messages: [], queuedCount: 1, queuedPrompts: [queued]});
  renderWorkbench(<PulsaraApp adapter={adapter}/>);
  await screen.findByLabelText(`${initialSession.title} 更多操作`);
  fireEvent.click(screen.getByRole('button', {name: /搜索会话/}));
  fireEvent.click(await screen.findByRole('button', {name: new RegExp(child.title)}));
  await screen.findByText('依赖等待中');
  const reader = adapter.lastConnection!;
  expect(reader.sessionId).toBe(child.id);
  const before = reader.readQueuePage.mock.calls.length;
  reader.readQueuePage.mockResolvedValue({items: [{...queued, content: textPrompt('依赖已就绪')}], nextCursor: null});
  await act(async () => reader.emit({...reader.current(), eventSequence: 2, control: {...reader.current().control}}));
  await screen.findByText('依赖已就绪');
  expect(reader.readQueuePage).toHaveBeenCalledTimes(before + 1);
});

describe('explicit runtime reopen owner', () => {
  it('releases an idle tab without closing the canonical session', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('heading', { name: '准备发布' });
    const original = adapter.lastConnection!;
    const stop = vi.spyOn(original, 'stopActiveTurn');
    fireEvent.click(screen.getByRole('button', { name: '更多会话操作' }));
    fireEvent.click(screen.getByRole('button', { name: '关闭会话标签' }));
    await waitFor(() => expect(adapter.closeSessionTab).toHaveBeenCalledExactlyOnceWith(original, { formIds: [], otherClients: false }));
    await waitFor(() => expect(original.closed).toBe(true));
    expect(screen.getByRole('region', { name: '会话欢迎页' })).toBeTruthy();
    expect(screen.getByRole('button', { name: /^新建会话/ })).toBeTruthy();
    expect(screen.queryByLabelText('发送给 Pulsara')).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(adapter.sessions.some(session => session.id === initialSession.id)).toBe(true);
    expect(adapter.deleteSession).not.toHaveBeenCalled();
    expect(stop).not.toHaveBeenCalled();
    expect(adapter.connectCalls).toHaveLength(1);
  });

  it('does not detach a newly selected session when another tab finishes closing', async () => {
    const adapter = new FakeAdapter();
    const other = { ...initialSession, id: 'session:agtwi5siitkjqcaje6pp3y6ixu', title: '其他会话' };
    adapter.sessions.push(other);
    const closed = deferred<Awaited<ReturnType<RuntimeAdapter['closeSessionTab']>>>();
    adapter.closeSessionTab.mockReturnValueOnce(closed.promise);
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const closeOriginal = await screen.findByRole('button', { name: '关闭会话 准备发布' });
    const original = adapter.lastConnection!;
    fireEvent.click(closeOriginal);
    expect(original.closed).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: /其他会话.*可恢复/ }));
    await screen.findByRole('heading', { name: '其他会话' });
    const current = adapter.lastConnection!;
    expect(current).not.toBe(original);
    await act(async () => closed.resolve({ status: 'closed' }));
    await waitFor(() => expect(original.closed).toBe(true));
    expect(current.closed).toBe(false);
    expect(screen.getByLabelText('发送给 Pulsara')).toBeTruthy();
  });

  it('submits before closing the controller and owns reconnect after a slow server detach', async () => {
    const adapter = new FakeAdapter();
    const connect = adapter.connect.bind(adapter);
    let disconnect!: (error: Error) => void;
    vi.spyOn(adapter, 'connect').mockImplementationOnce(async (...args) => {
      const connection = await connect(...args);
      vi.spyOn(connection, 'observe').mockImplementation(() => new Promise((_resolve, reject) => { disconnect = reject; }));
      return connection;
    });
    const accepted = deferred<{status:'reopened'}>();
    const reopen = vi.spyOn(adapter, 'reopenRuntime').mockImplementation(async () => {
      expect(adapter.lastConnection?.closed).toBe(false);
      return accepted.promise;
    });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const actions = await screen.findByRole('button', {name:'更多会话操作'});
    const original = adapter.lastConnection!;
    fireEvent.click(actions);
    fireEvent.click(screen.getByRole('button', {name:/重新加载会话/}));
    await waitFor(() => expect(reopen).toHaveBeenCalledOnce());
    await act(async () => {
      disconnect(new RuntimeApiError('DETACHED', 'connection detached', true));
      await new Promise(resolve => setTimeout(resolve, 550));
    });
    expect(adapter.connectCalls).toHaveLength(1);
    await act(async () => accepted.resolve({status:'reopened'}));
    await waitFor(() => expect(adapter.connectCalls).toHaveLength(2));
    expect(original.closed).toBe(true);
    await waitFor(() => expect((screen.getByRole('button', {name:'更多会话操作'}) as HTMLButtonElement).disabled).toBe(false));
  });
});


it.each(['ACTIVE', 'PAUSED'] as const)('shows the title clock for an %s schedule and hides it when the session has no tasks', async (status) => {
  const task = { id: deriveIdentity('schedule', 'session-header', status), session_id: initialSession.id, name: '会话定时计划', prompt: '检查进展', status, revision: 1,
    next_run_at: '2026-10-13T00:00:00Z', timezone: 'Asia/Shanghai', permission_mode: 'bypass-permissions' as const,
    schedule: { kind: 'daily' as const, start_date: '2026-10-13', time: '08:00' } };
  vi.spyOn(LocalScheduledTasksApi.prototype, 'listSessions').mockResolvedValue({sessions:[],next_cursor:null});
  const list = vi.spyOn(LocalScheduledTasksApi.prototype, 'list').mockResolvedValue({tasks:[task],next_cursor:null});
  try {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    const clock = await screen.findByRole('button', {name: '查看此会话的定时任务'});
    expect(clock.previousElementSibling).toBe(screen.getByRole('heading', {name: initialSession.title}));
    fireEvent.click(clock);
    expect(list).toHaveBeenCalledWith('', undefined, expect.any(AbortSignal), initialSession.id);
    const row = (await screen.findByRole('heading', { name: task.name })).closest('article')!;
    await waitFor(() => expect(document.activeElement).toBe(row));
    expect(row.classList.contains('is-highlighted')).toBe(true);
    list.mockResolvedValue({tasks:[],next_cursor:null});
    fireEvent.click(within(row).getByRole('button', { name: initialSession.title }));
    await screen.findByRole('heading', { name: initialSession.title });
    await waitFor(() => expect(screen.queryByRole('button', { name: '查看此会话的定时任务' })).toBeNull());
  } finally { list.mockRestore(); }
});

it('publishes asynchronous reader readiness while observe is waiting and preserves the unsent draft', async () => {
  const adapter = new FakeAdapter();
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByText('我已经开始检查。');
  const active = adapter.lastConnection!;
  await typeComposer('保留草稿');
  await act(async () => active.publishRead(projection('正文读取完成')));
  expect(await screen.findByText('正文读取完成')).toBeTruthy();
  expect(screen.getByLabelText('发送给 Pulsara').textContent).toContain('保留草稿');
  expect(active.subscribe).toHaveBeenCalledTimes(1);
  expect(active.submitPrompt).not.toHaveBeenCalled();
  act(() => active.emit(projection('后续实时进展')));
  expect(await screen.findByText('后续实时进展')).toBeTruthy();
});

it.each(['loading', 'ready'] as const)('keeps known submitted text while grouping loads with a %s canonical body', async contentState => {
  const adapter = new FakeAdapter();
  adapter.connectionValue = { ...projection(''), messages: [], isRunning: false, activeTurnId: undefined };
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByRole('heading', { name: '准备发布' });
  const active = adapter.lastConnection!;
  active.submitPrompt.mockImplementationOnce(async commandId => ({ commandId, status: 'pending', promptDelivery: {
    queueItemId: 'queue-body', queueStatus: 'PENDING', deliveryMode: 'new-turn',
  } }));
  await typeComposer('本地唯一的已知正文');
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
  await waitFor(() => expect(active.submitPrompt).toHaveBeenCalledTimes(1));
  const commandId = active.submitPrompt.mock.calls[0][0];
  await waitFor(() => expect(screen.getByLabelText('发送给 Pulsara').textContent).toBe(''));
  await typeComposer('下一条尚未发送');
  const metadata: RuntimeProjection = { ...projection(''), eventSequence: 3, messages: [{
    id: 'entry-body', role: 'user', userKind: 'prompt', time: '现在', body: contentState === 'ready' ? '校验后的正式正文' : '', contentState, historyContextState:'loading',
    inputSource: { identityKind: 'queue', sourceKind: 'command', commandId, queueItemId: 'queue-body', deliveryMode: 'new-turn' },
  }] };
  act(() => active.emit(metadata));
  expect(await screen.findByText('本地唯一的已知正文')).toBeTruthy();
  expect(screen.getAllByText('本地唯一的已知正文')).toHaveLength(1);
  expect(screen.getByLabelText('发送给 Pulsara').textContent).toContain('下一条尚未发送');
  await act(async () => active.publishRead({ ...metadata, messages: [{ ...metadata.messages[0],
    body: '校验后的正式正文', promptContent: textPrompt('校验后的正式正文'), contentState: 'ready', historyContextState:'ready',
  }] }));
  expect(await screen.findByText('校验后的正式正文')).toBeTruthy();
  expect(screen.queryByText('本地唯一的已知正文')).toBeNull();
  expect(screen.getByLabelText('发送给 Pulsara').textContent).toContain('下一条尚未发送');
  expect(active.submitPrompt).toHaveBeenCalledTimes(1);
});

it.each(['command', 'queue'])('rejects mismatched %s receipts without fetching or replaying a consumed entry', async mismatch => {
  const adapter = new FakeAdapter();
  adapter.connectionValue = { ...projection(''), messages: [], queuedCount: 1, queuedPrompts: [{
    queueItemId: 'queue-exact', sourceKind: 'command', commandId: 'command-exact', sequence: '1', status: 'pending',
    deliveryMode: 'new-turn', content: textPrompt('保留精确队列正文'),
  }] };
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByText('保留精确队列正文');
  await typeComposer('尚未发送的草稿');
  const active = adapter.lastConnection!;
  const snapshot = vi.spyOn(active, 'snapshot');
  active.queryCommand.mockResolvedValue({ commandId: mismatch === 'command' ? 'wrong' : 'command-exact', status: 'succeeded',
    promptDelivery: { queueItemId: mismatch === 'queue' ? 'wrong' : 'queue-exact', queueStatus: 'CONSUMED',
      deliveryMode: 'new-turn', consumedEntryId: 'unrelated-entry' } });
  act(() => active.emit({ ...projection(''), messages: [], eventSequence: 2 }));
  await waitFor(() => expect(active.queryCommand).toHaveBeenCalledWith('command-exact'));
  await findToast('warning');
  expect(screen.queryByText('保留精确队列正文')).toBeNull();
  expect(document.querySelector('[data-queue-item-id="queue-exact"]')).toBeNull();
  expect(active.readEntry).not.toHaveBeenCalled();
  expect(snapshot).not.toHaveBeenCalled();
  expect(active.submitPrompt).not.toHaveBeenCalled();
  // Only confirmed pending entries occupy the queue. When exact canonical
  // metadata arrives later, the locally retained original stays visible while
  // its body and grouping are being read.
  const exactInput = {identityKind:'queue' as const, sourceKind:'command' as const,
    commandId:'command-exact', queueItemId:'queue-exact', deliveryMode:'new-turn' as const};
  act(() => active.emit({ ...projection(''), eventSequence: 3, messages: [{id:'entry-exact', role:'user',
    userKind:'prompt', time:'', body:'', inputSource:exactInput, contentState:'unloaded', historyContextState:'loading'}] }));
  expect(await screen.findByText('保留精确队列正文')).toBeTruthy();
  expect(screen.getByLabelText('发送给 Pulsara').textContent).toContain('尚未发送的草稿');
  expect(active.readEntry).not.toHaveBeenCalled();
  expect(snapshot).not.toHaveBeenCalled();
  expect(active.submitPrompt).not.toHaveBeenCalled();
});

it('keeps the exact consumed-entry read alive while minimized and cancels it when its tab closes', async () => {
  const adapter = new FakeAdapter();
  const second = { ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '另一个会话', live: false };
  adapter.sessions = [initialSession, second];
  adapter.connectionValues.set(second.id, projection('新会话的正文'));
  adapter.connectionValue = { ...projection(''), messages: [], queuedCount: 1, queuedPrompts: [{
    queueItemId: 'queue-consumed', sourceKind: 'command', commandId: 'command-consumed', sequence: '1', status: 'pending',
    deliveryMode: 'new-turn', content: textPrompt('待交接正文'),
  }] };
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByText('待交接正文');
  const active = adapter.lastConnection!;
  const snapshot = vi.spyOn(active, 'snapshot');
  const read = deferred<void>();
  active.readEntry.mockReturnValue(read.promise);
  active.queryCommand.mockResolvedValue({ commandId: 'command-consumed', status: 'succeeded', promptDelivery: {
    queueItemId: 'queue-consumed', queueStatus: 'CONSUMED', deliveryMode: 'new-turn', consumedEntryId: 'entry-exact',
  } });
  act(() => active.emit({ ...projection(''), messages: [], eventSequence: 2 }));
  await waitFor(() => expect(active.readEntry).toHaveBeenCalledWith('entry-exact', expect.any(AbortSignal)));
  expect(snapshot).not.toHaveBeenCalled();
  const signal = active.readEntry.mock.calls[0][1]!;
  act(() => active.emit(projection('读取正文期间仍有实时进展')));
  expect(await screen.findByText('读取正文期间仍有实时进展')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: sessionItemName(/另一个会话/) }));
  await screen.findByText('新会话的正文');
  expect(signal.aborted).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: '关闭会话 准备发布' }));
  await waitFor(() => expect(active.closed).toBe(true));
  expect(signal.aborted).toBe(true);
  await act(async () => { read.resolve(); active.publishRead(projection('旧订阅迟到')); });
  expect(screen.queryByText('迟到的旧正文')).toBeNull();
  expect(screen.queryByText('旧订阅迟到')).toBeNull();
  expect(screen.getByText('新会话的正文')).toBeTruthy();
  expect(active.submitPrompt).not.toHaveBeenCalled();
});

it('passes an explicit process reasoning read through the active session reader', async () => {
  const originalObserver = globalThis.IntersectionObserver;
  const observed: Array<{node: Element; notify: IntersectionObserverCallback}> = [];
  vi.stubGlobal('IntersectionObserver', class {
    constructor(private notify: IntersectionObserverCallback) {}
    observe(node: Element) { observed.push({node, notify:this.notify}); }
    disconnect() {}
  });
  try {
    const adapter = new FakeAdapter();
    const completed = projection('最后已核验的回复');
    adapter.connectionValue = {...completed, isRunning:false, activeTurnId:undefined, messages:[{
      ...completed.messages[0], assistantKind:'terminal', status:'completed', rootFinal:true, reasoningContentState:'unloaded',
    }]};
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByText('最后已核验的回复');
    const active = adapter.lastConnection!;
    expect(active.hydrateEntries).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
    await waitFor(() => expect(active.readProcessEnd).toHaveBeenCalledWith('assistant-1', expect.any(AbortSignal)));
    await screen.findByRole('button', { name: '收起处理过程' });
    const thought = observed.find(item => item.node.getAttribute('data-reasoning-entry') === 'assistant-1') ?? observed[0];
    expect(thought).toBeTruthy();
    act(() => thought.notify([{target:thought.node,isIntersecting:true}] as IntersectionObserverEntry[],{} as IntersectionObserver));
    await waitFor(()=>expect(active.hydrateEntries).toHaveBeenCalledExactlyOnceWith(['assistant-1'],expect.any(AbortSignal),true));
    expect(active.submitPrompt).not.toHaveBeenCalled();
  } finally {
    vi.stubGlobal('IntersectionObserver',originalObserver);
  }
});


it('keeps the initial history context in the opening page while subscription and observe already run', async () => {
  uiPreferences.setItem('pulsara-workspace-open', 'true');
  const adapter = new FakeAdapter();
  const pending: RuntimeProjection = { ...projection('初始正文'), history: {
    initialReady: false, hasOlder: false, loading: true, windows: [], compactions: [],
  } };
  pending.messages = pending.messages.map(message => ({ ...message, historyContextState: 'loading' }));
  adapter.connectionValue = pending;
  const observe = vi.spyOn(FakeConnection.prototype, 'observe');
  try {
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('region', { name: '会话加载页' });
    await waitFor(() => expect(observe).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('button', { name: '网页', exact: true })).toBeNull();
    const active = adapter.lastConnection!;
    expect(active.subscribe).toHaveBeenCalledTimes(1);
    expect(document.querySelector('.conversation-transcript')).toBeNull();
    expect(document.querySelector('[data-source-entry]')).toBeNull();
    expect(screen.queryByLabelText('发送给 Pulsara')).toBeNull();
    const ready: RuntimeProjection = { ...projection('初始正文'), history: { ...pending.history!, initialReady: true, loading: false } };
    await act(async () => active.publishRead(ready));
    expect(await screen.findByText('初始正文')).toBeTruthy();
    expect(screen.queryByRole('region', { name: '会话加载页' })).toBeNull();
    await typeComposer('后续刷新保留草稿');
    await act(async () => active.emit({ ...ready, history: { ...ready.history!, loading: true } }));
    expect(screen.queryByRole('region', { name: '会话加载页' })).toBeNull();
    expect(screen.getByLabelText('发送给 Pulsara').textContent).toContain('后续刷新保留草稿');
    expect(adapter.connectCalls).toHaveLength(1);
  } finally { observe.mockRestore(); }
});

it('retries initial context on the pending session and keeps the placed draft', async () => {
  const adapter = new FakeAdapter();
  const other = { ...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '另一会话' };
  adapter.sessions.push(other);
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByText('我已经开始检查。');
  await typeComposer('恢复后保留的草稿');
  const failed: RuntimeProjection = { ...projection('重试后正文'), history: {
    initialReady: false, initialError: '首次分组读取失败', hasOlder: false, loading: false, windows: [], compactions: [],
  } };
  adapter.connectionValues.set(other.id, failed);
  fireEvent.click(screen.getByRole('button', { name: /另一会话.*可恢复/ }));
  const retry = await screen.findByRole('button', { name: /另一会话.*首次分组读取失败/ });
  expect(screen.getByRole('textbox', { name: '发送给 Pulsara' }).textContent).toContain('恢复后保留的草稿');
  const active = adapter.lastConnection!;
  expect(active.sessionId).toBe(other.id);
  const ready: RuntimeProjection = { ...failed, history: { ...failed.history!, initialReady: true, initialError: undefined } };
  const read = deferred<RuntimeProjection>();
  active.readHistory.mockImplementationOnce(async () => read.promise);
  const connects = adapter.connectCalls.length;
  fireEvent.click(retry);
  await waitFor(() => expect(active.readHistory).toHaveBeenCalledExactlyOnceWith(undefined, undefined, expect.any(AbortSignal)));
  expect(active.subscribe).toHaveBeenCalledTimes(1);
  expect(adapter.connectCalls).toHaveLength(connects);
  await act(async () => read.resolve(ready));
  expect(await screen.findByText('重试后正文')).toBeTruthy();
  expect(screen.queryByRole('region', { name: '会话加载页' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /准备发布.*已载入/ }));
  expect(focusedPane().getByRole('textbox', { name: '发送给 Pulsara' }).textContent).toContain('恢复后保留的草稿');
  expect(adapter.connectCalls).toHaveLength(connects);
});


it('keeps one sidebar and toggle across pages, with tabs and current session only on the workbench', async () => {
  vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  const adapter = new FakeAdapter();
  const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByRole('heading', { name: initialSession.title });
  const sidebar = container.querySelector<HTMLElement>('.session-sidebar')!;
  const toggle = screen.getByRole('button', { name: '切换会话侧栏' });
  const current = sidebar.querySelector('.session-item.is-active')!;
  expect(current).toBeTruthy();
  const calls = adapter.connectCalls.length;
  for (const name of ['记忆', '设置', '能力', '定时任务']) {
    fireEvent.click(screen.getByRole('button', { name, exact: true }));
    const surface = container.querySelector<HTMLElement>('.desktop-shell > .surface-view')!;
    expect(within(surface).getByRole('heading', { name, level: 1 })).toBeTruthy();
    expect(screen.getByRole('button', { name: '切换会话侧栏' })).toBe(toggle);
    expect(container.querySelector('.session-sidebar')).toBe(sidebar);
    expect(sidebar.querySelector('.session-item.is-active')).toBeNull();
    expect(screen.queryByRole('tablist', { name: '已载入会话' })).toBeNull();
    expect(toggle.getAttribute('aria-expanded')).toBe(name === '设置' ? 'false' : 'true');
    if (name === '记忆' || name === '设置') fireEvent.click(toggle);
  }
  fireEvent.click(current);
  await screen.findByRole('tab', { name: /准备发布/ });
  expect(sidebar.querySelector('.session-item.is-active')).toBe(current);
  expect(container.querySelector('.session-canvas-window[data-focused]')?.getAttribute('data-mode')).toBe('maximized');
  expect(adapter.connectCalls).toHaveLength(calls);
});

it('previews on another page without opening, cancels, then floats and re-docks the same session', async () => {
  vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  const adapter = new FakeAdapter();
  const other = { ...initialSession, id: deriveIdentity('session', 'sidebar-drop'), title: '拖动目标' };
  adapter.sessions.push(other);
  const { container } = renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByRole('heading', { name: initialSession.title });
  const calls = adapter.connectCalls.length;
  const visitMemory = () => {
    fireEvent.click(screen.getByRole('button', { name: '记忆', exact: true }));
    const layer = container.querySelector<HTMLElement>('.session-canvas__drop-layer')!;
    vi.spyOn(layer, 'getBoundingClientRect').mockReturnValue(new DOMRect(226, 44, 1000, 680));
  };
  const drag = async (clientX: number) => {
    fireEvent.pointerDown(screen.getByRole('button', { name: /^拖动目标.*(可恢复|已载入)/ }), { button: 0, clientX: 80, clientY: 310, pointerId: 1 });
    fireEvent.pointerMove(document, { clientX, clientY: 300, pointerId: 1 });
    await act(async () => { await new Promise(requestAnimationFrame); });
    expect(screen.queryByRole('tablist', { name: '已载入会话' })).toBeNull();
    expect(container.querySelector('.session-canvas[hidden]')).toBeTruthy();
    expect(container.querySelector('.session-canvas__preview')?.textContent).toBe(other.title);
  };
  const release = (clientX: number) => fireEvent.pointerUp(document, { clientX, clientY: 300, pointerId: 1 });
  visitMemory();
  await drag(700);
  fireEvent.keyDown(document, { key: 'Escape' });
  release(700);
  expect(container.querySelector('.session-canvas__preview')).toBeNull();
  await drag(700);
  release(75);
  expect(adapter.connectCalls).toHaveLength(calls);
  await drag(700);
  expect(adapter.connectCalls).toHaveLength(calls);
  release(700);
  await screen.findByRole('tab', { name: /拖动目标/ });
  const pane = container.querySelector('.session-canvas-window[data-focused]')!;
  expect(pane.getAttribute('data-mode')).toBe('floating');
  expect(adapter.connectCalls).toHaveLength(calls + 1);
  visitMemory();
  await drag(1220);
  expect(container.querySelector<HTMLElement>('.session-canvas__preview[data-snap]')?.style.left).toBe('50%');
  release(1220);
  await screen.findByRole('tab', { name: /拖动目标/ });
  expect(container.querySelector('.session-canvas-window[data-focused]')).toBe(pane);
  expect(pane.getAttribute('data-mode')).toBe('docked');
  expect(adapter.connectCalls).toHaveLength(calls + 1);
});

it('keeps desktop navigation visible when selecting or creating a session', async () => {
  vi.stubGlobal('matchMedia', vi.fn(() => ({matches:true, addEventListener:vi.fn(), removeEventListener:vi.fn()})));
  const adapter = new FakeAdapter();
  adapter.sessions.push({...initialSession,id:'session:desktop-layout',title:'Desktop other'});
  const view = renderWorkbench(<PulsaraApp adapter={adapter}/>);
  await screen.findByLabelText('发送给 Pulsara');
  expect(view.container.querySelector('.desktop-shell')?.classList.contains('sidebar-visible')).toBe(true);
  fireEvent.click(screen.getByRole('button',{name:/Desktop other.*可恢复/}));
  await screen.findByRole('heading',{name:'Desktop other'});
  expect(view.container.querySelector('.desktop-shell')?.classList.contains('sidebar-visible')).toBe(true);
  fireEvent.click(screen.getByRole('button',{name:'创建快速开始会话'}));
  await screen.findByRole('heading',{name:'新会话'});
  expect(view.container.querySelector('.desktop-shell')?.classList.contains('sidebar-visible')).toBe(true);
});

it('keeps each loaded workspace open independently and remembers the default for new sessions', async () => {
  vi.stubGlobal('matchMedia', vi.fn(() => ({matches:true, addEventListener:vi.fn(), removeEventListener:vi.fn()})));
  const adapter = new FakeAdapter();
  const other = { ...initialSession, id:'session:hk7ud7dvpyxqz4csc3z3hqksuq', title:'另一个会话' };
  adapter.sessions.push(other);
  let view = renderWorkbench(<PulsaraApp adapter={adapter}/>);
  await screen.findByRole('heading', {name:'准备发布'});
  const isOpen = () => focusedPane().getByRole('button', {name:'切换检查器'}).getAttribute('aria-expanded') === 'true';
  expect(isOpen()).toBe(false);
  fireEvent.click(focusedPane().getByRole('button', {name:'切换检查器'}));
  expect(isOpen()).toBe(true);
  fireEvent.click(screen.getByRole('button', {name:/另一个会话.*可恢复/}));
  await screen.findByRole('heading', {name:'另一个会话'});
  expect(isOpen()).toBe(true);
  fireEvent.click(focusedPane().getByRole('button', {name:'收起工作区'}));
  expect(isOpen()).toBe(false);
  fireEvent.click(within(screen.getByRole('region', {name:'会话目录'})).getByRole('button', {name:/准备发布.*已载入/}));
  await screen.findByRole('heading', {name:'准备发布'});
  expect(isOpen()).toBe(true);
  expect(uiPreferences.getItem('pulsara-workspace-open')).toBe('false');
  view.unmount();
  view = renderWorkbench(<PulsaraApp adapter={adapter}/>);
  await screen.findByRole('heading', {name:'准备发布'});
  expect(isOpen()).toBe(false);
  fireEvent.click(screen.getByRole('button', {name:'创建快速开始会话'}));
  await screen.findByRole('heading', {name:'新会话'});
  expect(isOpen()).toBe(false);
  view.unmount();
});

it('remembers the left sidebar globally across sessions and remounts', async () => {
  vi.stubGlobal('matchMedia', vi.fn(() => ({matches:true, addEventListener:vi.fn(), removeEventListener:vi.fn()})));
  const adapter = new FakeAdapter();
  let view = renderWorkbench(<PulsaraApp adapter={adapter}/>);
  await screen.findByRole('heading', {name:'准备发布'});
  expect(view.container.querySelector('.sidebar-visible')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name:'切换会话侧栏'}));
  expect(view.container.querySelector('.sidebar-visible')).toBeNull();
  expect(uiPreferences.getItem('pulsara-sidebar-open')).toBe('false');
  view.unmount();
  view = renderWorkbench(<PulsaraApp adapter={adapter}/>);
  await screen.findByRole('heading', {name:'准备发布'});
  expect(view.container.querySelector('.sidebar-visible')).toBeNull();
  fireEvent.click(screen.getByRole('button', {name:'切换会话侧栏'}));
  expect(view.container.querySelector('.sidebar-visible')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name:'创建快速开始会话'}));
  await screen.findByRole('heading', {name:'新会话'});
  expect(view.container.querySelector('.sidebar-visible')).toBeTruthy();
  expect(uiPreferences.getItem('pulsara-sidebar-open')).toBe('true');
  view.unmount();
});

it('collapses the left sidebar at the drawer breakpoint but still allows manual reopening', async () => {
  const sidebarMedia = Object.assign(new EventTarget(), { matches: true });
  const remove = vi.spyOn(sidebarMedia, 'removeEventListener');
  vi.stubGlobal('matchMedia', vi.fn((query: string) => query === '(min-width: 1151px)' ? sidebarMedia : { matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  const view = renderWorkbench(<PulsaraApp adapter={new FakeAdapter()} />);
  await screen.findByRole('heading', { name: '准备发布' });
  expect(view.container.querySelector('.sidebar-visible')).toBeTruthy();
  sidebarMedia.matches = false;
  act(() => sidebarMedia.dispatchEvent(Object.assign(new Event('change'), { matches: false })));
  expect(view.container.querySelector('.sidebar-visible')).toBeNull();
  expect(uiPreferences.getItem('pulsara-sidebar-open')).toBe('false');
  fireEvent.click(screen.getByRole('button', { name: '切换会话侧栏' }));
  expect(view.container.querySelector('.sidebar-visible')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '切换会话侧栏' }));
  sidebarMedia.matches = true;
  act(() => sidebarMedia.dispatchEvent(Object.assign(new Event('change'), { matches: true })));
  expect(view.container.querySelector('.sidebar-visible')).toBeNull();
  view.unmount();
  expect(remove).toHaveBeenCalledWith('change', expect.any(Function));
});


describe('user capability synchronization', () => {
  it('retires an earlier user GET when a successful mutation is adopted', async () => {
    const adapter = new FakeAdapter();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await within(screen.getByRole('navigation', {name:'主要功能'})).findByRole('button', {name:'能力'}));
    await screen.findByText('Personal Tools');
    fireEvent.click(screen.getByRole('tab', {name: /技能/}));
    const stale = deferred<UserCapabilitySnapshot>();
    adapter.inspectUserCapabilities.mockImplementationOnce(() => stale.promise);
    fireEvent.click(screen.getByRole('button', {name: '刷新能力'}));
    await waitFor(() => expect(adapter.inspectUserCapabilities).toHaveBeenCalledTimes(2));
    adapter.inspectUserCapabilities.mockResolvedValue({...userCapabilitySnapshot, skills: {...userCapabilitySnapshot.skills,
      items: userCapabilitySnapshot.skills.items.map(skill => ({...skill, enabled: false})),
    }});
    fireEvent.click(screen.getByRole('switch', {name: '关闭 personal-pdf'}));
    await screen.findByRole('switch', {name: '开启 personal-pdf'});
    await act(async () => stale.resolve(userCapabilitySnapshot));
    expect(screen.getByRole('switch', {name: '开启 personal-pdf'})).toBeTruthy();
    expect((screen.getByRole('button', {name: '刷新能力'}) as HTMLButtonElement).disabled).toBe(false);
  });

  it('observes stable user services without any selected session and pauses while hidden', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [];
    render(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await within(screen.getByRole('navigation', {name:'主要功能'})).findByRole('button', {name:'能力'}));
    await screen.findByText('Personal Tools');
    fireEvent.click(screen.getByRole('tab', {name: /MCP/}));
    adapter.inspectUserCapabilities.mockResolvedValue({...userCapabilitySnapshot, mcp: {
      ...userCapabilitySnapshot.mcp,
      servers: userCapabilitySnapshot.mcp.servers.map(server => ({...server, status: 'failed-retryable' as const})),
    }});
    const visibility = vi.spyOn(document, 'visibilityState', 'get');
    vi.useFakeTimers();
    try {
      await act(async () => fireEvent.focus(window));
      expect(document.querySelector('.capability-live-status.status-failed-retryable')).not.toBeNull();
      const before = adapter.inspectUserCapabilities.mock.calls.length;
      await act(async () => vi.advanceTimersByTimeAsync(30_000));
      expect(adapter.inspectUserCapabilities.mock.calls.length).toBe(before + 1);
      visibility.mockReturnValue('hidden');
      await act(async () => fireEvent(document, new Event('visibilitychange')));
      await act(async () => vi.advanceTimersByTimeAsync(60_000));
      expect(adapter.inspectUserCapabilities.mock.calls.length).toBe(before + 1);
      visibility.mockReturnValue('visible');
      await act(async () => fireEvent(document, new Event('visibilitychange')));
      expect(adapter.inspectUserCapabilities.mock.calls.length).toBe(before + 2);
      expect(adapter.connectCalls).toHaveLength(0);
    } finally {
      cleanup();
      vi.useRealTimers();
      visibility.mockRestore();
    }
  });

  it('keeps periodic reads serial and uses the existing fast settling cadence', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions = [];
    const connecting = {...userCapabilitySnapshot, mcp: {...userCapabilitySnapshot.mcp,
      servers: userCapabilitySnapshot.mcp.servers.map(server => ({...server, status: 'connecting' as const})),
    }};
    adapter.inspectUserCapabilities.mockResolvedValue(connecting);
    render(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await within(screen.getByRole('navigation', {name:'主要功能'})).findByRole('button', {name:'能力'}));
    await screen.findByText('Personal Tools');
    vi.useFakeTimers();
    try {
      await act(async () => fireEvent.focus(window));
      const before = adapter.inspectUserCapabilities.mock.calls.length;
      const pending = deferred<UserCapabilitySnapshot>();
      adapter.inspectUserCapabilities.mockReturnValueOnce(pending.promise);
      await act(async () => vi.advanceTimersByTimeAsync(650));
      expect(adapter.inspectUserCapabilities.mock.calls.length).toBe(before + 1);
      await act(async () => vi.advanceTimersByTimeAsync(10_000));
      expect(adapter.inspectUserCapabilities.mock.calls.length).toBe(before + 1);
      adapter.inspectUserCapabilities.mockResolvedValue(userCapabilitySnapshot);
      await act(async () => pending.resolve(userCapabilitySnapshot));
      await act(async () => vi.advanceTimersByTimeAsync(650));
      expect(adapter.inspectUserCapabilities.mock.calls.length).toBe(before + 1);
      await act(async () => vi.advanceTimersByTimeAsync(30_000 - 650));
      expect(adapter.inspectUserCapabilities.mock.calls.length).toBe(before + 2);
      fireEvent.click(screen.getByRole('button', {name: '会话'}));
      await act(async () => vi.advanceTimersByTimeAsync(60_000));
      expect(adapter.inspectUserCapabilities.mock.calls.length).toBe(before + 2);
    } finally { cleanup(); vi.useRealTimers(); }
  });

  it('adopts a user mutation after switching the selected session', async () => {
    const adapter = new FakeAdapter();
    adapter.sessions.push({...initialSession, id: 'session:hrluejkx3v2ajzf4ec6bb3ierm', title: '另一会话'});
    const mutation = deferred<Awaited<ReturnType<RuntimeAdapter['setUserSkillEnabled']>>>();
    adapter.setUserSkillEnabled.mockReturnValueOnce(mutation.promise);
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByLabelText('发送给 Pulsara');
    fireEvent.click(within(screen.getByRole('navigation', {name:'主要功能'})).getByRole('button', {name:'能力'}));
    await screen.findByText('Personal Tools');
    fireEvent.click(screen.getByRole('tab', {name: /技能/}));
    fireEvent.click(screen.getByRole('switch', {name: '关闭 personal-pdf'}));
    fireEvent.click(screen.getByRole('button', {name: '会话', exact: true}));
    fireEvent.click(screen.getByRole('button', {name: /另一会话.*可恢复/}));
    await screen.findByRole('heading', {name: '另一会话'});
    fireEvent.click(within(screen.getByRole('navigation', {name:'主要功能'})).getByRole('button', {name:'能力'}));
    await screen.findByText('Personal Tools');
    adapter.inspectUserCapabilities.mockResolvedValue({...userCapabilitySnapshot, skills: {...userCapabilitySnapshot.skills,
      items: userCapabilitySnapshot.skills.items.map(skill => ({...skill, enabled: false})),
    }});
    await act(async () => mutation.resolve({operation: {status: 'DISABLED', success: true, message: '已关闭', details: []},
      capabilities: {...userCapabilitySnapshot, skills: {...userCapabilitySnapshot.skills,
        items: userCapabilitySnapshot.skills.items.map(skill => ({...skill, enabled: false})),
      }}}));
    fireEvent.click(screen.getByRole('tab', {name: /技能/}));
    expect(screen.getByRole('switch', {name: '开启 personal-pdf'})).toBeTruthy();
  });

  it('passes a visible real package guard to plugin mutations', async () => {
    const adapter = new FakeAdapter();
    render(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await within(screen.getByRole('navigation', {name:'主要功能'})).findByRole('button', {name:'能力'}));
    await screen.findByText('Personal Tools');
    fireEvent.click(screen.getByRole('switch', {name:'关闭 Personal Tools'}));
    await waitFor(() => expect(adapter.setUserPluginEnabled).toHaveBeenCalledWith('personal-tools', 'package:aaaaaaaaaaaaaaaaaaaaaaaaaa', false, []));
    fireEvent.click(screen.getByRole('button', {name:'查看 Personal Tools'}));
    fireEvent.click(screen.getByRole('button', {name:'移除插件'}));
    fireEvent.click(screen.getByRole('button', {name:'确认移除'}));
    await waitFor(() => expect(adapter.removeUserPlugin).toHaveBeenCalledWith('personal-tools', 'package:aaaaaaaaaaaaaaaaaaaaaaaaaa'));
  });

  it('keeps withheld plugin controls guarded while preserving the editor', async () => {
    const adapter = new FakeAdapter();
    const auth = {type:'oauth', redirect_uri:'http://127.0.0.1:12345/callback'};
    const connection = {serverId:'docs', credentialOwner:{kind:'plugin' as const, scope_key:'user', plugin_id:'personal-tools', server_id:'docs'},
      config:{transport:{type:'streamable_http',endpoint:'https://example.test/mcp'},auth},
      defaults:{transport:{type:'streamable_http',endpoint:'https://example.test/mcp'},auth},overlay:null};
    adapter.inspectUserCapabilities.mockResolvedValue({...userCapabilitySnapshot, plugins:{...userCapabilitySnapshot.plugins,
      items:userCapabilitySnapshot.plugins.items.map(plugin => ({...plugin, packageInstallId:{visibility:'WITHHELD' as const},mcpConnections:[connection]}))}});
    render(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await within(screen.getByRole('navigation', {name:'主要功能'})).findByRole('button', {name:'能力'}));
    await screen.findByText('Personal Tools');
    fireEvent.click(screen.getByRole('switch', {name:'关闭 Personal Tools'}));
    await waitFor(() => expect(adapter.setUserPluginEnabled).not.toHaveBeenCalled());
    fireEvent.click(screen.getByRole('button', {name:'查看 Personal Tools'}));
    fireEvent.click(screen.getByRole('button', {name:'配置连接'}));
    await screen.findByRole('dialog', {name:'编辑 MCP 服务'});
    fireEvent.click(screen.getByRole('button', {name:'查看授权状态'}));
    expect(adapter.pluginMcpAuthorization).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name:'保存连接'}));
    expect(adapter.updatePluginConnection).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toContain('[object Object]');
    fireEvent.click(screen.getByRole('button', {name:'取消', exact:true}));
    fireEvent.click(screen.getByRole('button', {name:'移除插件'}));
    fireEvent.click(screen.getByRole('button', {name:'确认移除'}));
    expect(adapter.removeUserPlugin).not.toHaveBeenCalled();
  });

  it.each(['save', 'external', 'remove'] as const)('retires old plugin authorization after %s replaces the connection', async source => {
    const adapter = new FakeAdapter();
    const auth = {type: 'oauth', redirect_uri: 'http://127.0.0.1:12345/callback'};
    const connection = {serverId: 'docs', credentialOwner: {kind: 'plugin' as const, scope_key: 'user', plugin_id: 'personal-tools', server_id: 'docs'},
      config: {transport: {type: 'streamable_http', endpoint: 'https://old.example/mcp'}, auth},
      defaults: {transport: {type: 'streamable_http', endpoint: 'https://old.example/mcp'}, auth}, overlay: null};
    const initial = {...userCapabilitySnapshot, plugins: {...userCapabilitySnapshot.plugins,
      items: userCapabilitySnapshot.plugins.items.map(plugin => ({...plugin, mcpConnections: [connection]})),
    }};
    const updated = {...initial, plugins: {...initial.plugins,
      items: source === 'remove' ? [] : initial.plugins.items.map(plugin => ({...plugin, mcpConnections: [{...connection,
        config: {...connection.config, transport: {type: 'streamable_http', endpoint: 'https://new.example/mcp'}},
        overlay: {endpoint: 'https://new.example/mcp'},
      }]})),
    }};
    adapter.inspectUserCapabilities.mockResolvedValue(initial);
    adapter.updatePluginConnection.mockResolvedValue({operation: {status: 'UPDATED', success: true, message: '已保存', details: []}, capabilities: updated});
    adapter.pluginMcpAuthorization.mockResolvedValue({state: 'authorized', error: null});
    render(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await within(screen.getByRole('navigation', {name:'主要功能'})).findByRole('button', {name:'能力'}));
    await screen.findByText('Personal Tools');
    const open = async () => {
      fireEvent.click(screen.getByRole('button', {name: '查看 Personal Tools'}));
      fireEvent.click(screen.getByRole('button', {name: '配置连接'}));
      await screen.findByRole('dialog', {name: '编辑 MCP 服务'});
    };
    await open();
    fireEvent.click(screen.getByRole('button', {name: '查看授权状态'}));
    await waitFor(() => expect(screen.getByRole('dialog', {name:'编辑 MCP 服务'}).querySelector('[role="status"][data-state="authorized"]')).not.toBeNull());
    adapter.inspectUserCapabilities.mockResolvedValue(updated);
    if (source === 'save') {
      fireEvent.change(screen.getByLabelText('服务地址'), {target: {value: 'https://new.example/mcp'}});
      fireEvent.click(screen.getByRole('button', {name: '保存连接'}));
    } else {
      fireEvent.click(screen.getByRole('button', {name: '取消', exact: true}));
      fireEvent.click(screen.getByRole('button', {name: '刷新能力'}));
    }
    await waitFor(() => expect(screen.queryByRole('dialog', {name: '编辑 MCP 服务'})).toBeNull());
    if (source !== 'remove') {
      // The drawer remains expanded after an edit; reopen its connection.
      fireEvent.click(await screen.findByRole('button', {name: '配置连接'}));
      await screen.findByRole('dialog', {name: '编辑 MCP 服务'});
      expect((screen.getByLabelText('服务地址') as HTMLInputElement).value).toBe('https://new.example/mcp');
      expect(screen.getByRole('dialog', {name:'编辑 MCP 服务'}).querySelector('[role="status"][data-state="authorized"]')).toBeNull();
    } else {
      await waitFor(() => expect(document.querySelector('.capability-page-empty')).not.toBeNull());
      expect(screen.queryByText('Personal Tools')).toBeNull();
    }
  });

  it('keeps global memory, settings and creation available after selected-session failure', async () => {
    const adapter = new FakeAdapter();
    vi.spyOn(adapter, 'connect').mockRejectedValue(new RuntimeApiError('SESSION_BROKEN', '该会话连接失败', false));
    const projects = vi.spyOn(adapter.memory, 'projects').mockResolvedValue({items: [], next_cursor: null});
    vi.spyOn(adapter.memory, 'catalog').mockResolvedValue({items: [], next_cursor: null});
    const scheduled = vi.spyOn(LocalScheduledTasksApi.prototype, 'list').mockResolvedValue({tasks: [], next_cursor: null});
    render(<PulsaraApp adapter={adapter} />);
    await waitFor(() => expect((screen.getByRole('button', {name: /新建会话/}) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', {name: '记忆', exact: true}));
    await waitFor(() => expect(projects).toHaveBeenCalled());
    expect(document.querySelector('.memory-reconnect')).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: '定时任务', exact: true}));
    await waitFor(() => expect(scheduled).toHaveBeenCalled());
    fireEvent.click(screen.getByRole('button', {name: '设置', exact: true}));
    fireEvent.click(screen.getByRole('button', { name: '本地服务' }));
    fireEvent.click(await screen.findByRole('button', {name: /数据库.*PostgreSQL/}));
    expect((await screen.findByRole('button', {name: '重置数据'}) as HTMLButtonElement).disabled).toBe(false);
    scheduled.mockRestore();
  });

  it('retries failed global bootstrap from memory without opening the selected session', async () => {
    const adapter = new FakeAdapter();
    const boot = vi.spyOn(adapter, 'bootstrap').mockRejectedValueOnce(new RuntimeApiError('UNAVAILABLE', '暂时不可用', true));
    vi.spyOn(adapter.memory, 'projects').mockResolvedValue({items: [], next_cursor: null});
    vi.spyOn(adapter.memory, 'catalog').mockResolvedValue({items: [], next_cursor: null});
    render(<PulsaraApp adapter={adapter} />);
    fireEvent.click(await screen.findByRole('button', {name: '记忆', exact: true}));
    const reconnect = await screen.findByRole('button', {name:'重新连接', exact:true});
    expect(reconnect.closest('[role="status"]')).not.toBeNull();
    fireEvent.click(reconnect);
    await waitFor(() => expect(boot).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(adapter.memory.projects).toHaveBeenCalled());
    expect(adapter.connectCalls).toHaveLength(0);
    expect(reconnect.isConnected).toBe(false);
  });
});

it('settles a consumed offscreen input before its resident tail retires, without replaying the local bubble on return', async () => {
  const adapter = new FakeAdapter();
  adapter.connectionValue = {...projection(''), messages:[], isRunning:false, activeTurnId:undefined};
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByLabelText('发送给 Pulsara');
  const active = adapter.lastConnection!;
  await typeComposer('远端已接受的旧输入');
  fireEvent.click(screen.getByRole('button',{name:'发送'}));
  await waitFor(() => expect(active.submitPrompt).toHaveBeenCalledOnce());
  const commandId = active.submitPrompt.mock.calls[0][0];
  const oldHistory = {readingOwner:{},atLatest:false,initialReady:true,hasOlder:false,loading:false,compactions:[],windows:[{
    id:'old-band',entryIds:['old'],firstEntryId:'old',lastEntryId:'old',hasOlder:false,hasNewer:true,loading:false,contextState:'ready' as const,
  }]};
  await act(async () => active.emit({...projection(''),eventSequence:20,isRunning:false,history:oldHistory,
    messages:[{id:'old',role:'assistant',assistantKind:'terminal',rootFinal:true,time:'',body:'正在翻阅的旧消息'}],
    canonicalInputs:[{id:'accepted-offscreen',inputSource:{ identityKind: 'queue', sourceKind: 'command',commandId,queueItemId:'queue:accepted',deliveryMode:'new-turn'},contentState:'unloaded',historyContextState:'ready'}],
  }));
  expect(screen.getByText('正在翻阅的旧消息')).toBeTruthy();
  expect(screen.queryByText('远端已接受的旧输入')).toBeNull();
  // Subsequent retention has retired the already re-readable accepted input.
  const latest = {...projection('最新回复'),messages:[{id:'assistant-1',role:'assistant' as const,assistantKind:'terminal' as const,rootFinal:true,time:'',body:'最新回复'}],eventSequence:600,isRunning:false,canonicalInputs:[],
    history:{...oldHistory,readingOwner:{},atLatest:true,windows:[{...oldHistory.windows[0],id:'tail',entryIds:['assistant-1'],firstEntryId:'assistant-1',lastEntryId:'assistant-1',hasNewer:false}]}};
  Object.assign(active,{readLatestHistory:vi.fn(async () => latest)});
  fireEvent.click(screen.getByRole('button',{name:'回到最新'}));
  await screen.findByText('最新回复');
  expect(screen.queryByText('远端已接受的旧输入')).toBeNull();
  expect(document.querySelector('[data-pending-message]')).toBeNull();
});

it.each(['CELL_OUTPUT','SCHEDULED_TASK'] as const)('settles lost cancellation rejection from exact %s row outside the history window without a source command',async origin=>{
 const adapter=new FakeAdapter();const source:QueuedPrompt={queueItemId:'queue:nonhuman',sequence:'1',status:'pending',deliveryMode:'new-turn',inputOrigin:origin,sourceKind:origin==='CELL_OUTPUT'?'cell':'system',content:textPrompt('source body')};
 adapter.connectionValue={...projection(''),messages:[],canonicalInputs:[],queuedPrompts:[source],queuedCount:1};
 renderWorkbench(<PulsaraApp adapter={adapter}/>);await screen.findByText('source body');const active=adapter.lastConnection!;const stop=vi.spyOn(active,'stopActiveTurn');
 const cancel=vi.spyOn(active,'cancelQueuedPrompt').mockRejectedValue(new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE','rejection ACK lost',true));
 fireEvent.click(screen.getByRole('button',{name:'删除'}));await waitFor(()=>expect(adapter.connectCalls).toHaveLength(2));
 const pending = await findToast('warning');
 const next=adapter.lastConnection!;const nextStop=vi.spyOn(next,'stopActiveTurn');next.readQueueStatus.mockResolvedValue({queueItemId:source.queueItemId,status:'CONSUMED',deliveryMode:'new-turn',consumedEntryId:'entry:outside-window'});
 act(()=>next.emit({...next.current(),eventSequence:30,queuedPrompts:[],queuedCount:0,messages:[],canonicalInputs:[]}));
 await waitFor(()=>expect(next.readQueueStatus).toHaveBeenCalledWith(source.queueItemId));
 await waitFor(()=>expect(document.querySelector('[data-queue-item-id="queue:nonhuman"]')).toBeNull());
 const settled = await findToast('warning', pending);
 expect(settled.textContent).not.toBe(pending.textContent);
 expect(next.current().messages).toEqual([]);
 expect(cancel).toHaveBeenCalledTimes(1);expect(next.submitPrompt).not.toHaveBeenCalled();
 expect(stop).not.toHaveBeenCalled();expect(nextStop).not.toHaveBeenCalled();
});
