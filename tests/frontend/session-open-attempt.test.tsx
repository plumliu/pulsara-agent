import {act, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {expect, it, vi} from 'vitest';
import PulsaraApp from '../../frontend/app/pulsara-app';
import {uiPreferences} from '../../frontend/lib/ui-preferences';
import {RuntimeApiError, type RuntimeProjection} from '../../frontend/lib/runtime-adapter';
import {deferred, FakeAdapter, initialSession, projection, renderWorkbench, typeComposer} from './pulsara-app-fixture';

function selectSession(title = initialSession.title) {
  const target = screen.getAllByRole('button').find(button => button.querySelector('strong')?.textContent === title);
  expect(target).toBeTruthy();
  fireEvent.click(target!);
}

it('shares the original background attempt with early navigation without publishing a premature active session', async () => {
  const adapter = new FakeAdapter(), pending = deferred<void>();
  const native = adapter.connect.bind(adapter);
  let close: ReturnType<typeof vi.spyOn> | undefined;
  const connect = vi.spyOn(adapter, 'connect').mockImplementation(async (...args) => {
    await pending.promise;
    const next = await native(...args);
    close = vi.spyOn(next, 'close');
    return next;
  });
  const startup = vi.fn();
  const view = render(<PulsaraApp adapter={adapter} onStartupSettled={startup}/>);
  await waitFor(() => expect(startup).toHaveBeenCalledTimes(1));
  expect(connect.mock.calls).toEqual([[initialSession.id, false, true]]);
  expect(screen.getByRole('button', {name:'会话',exact:true}).getAttribute('aria-current')).toBe('page');
  selectSession();
  await act(async () => {});
  expect(connect.mock.calls).toEqual([[initialSession.id, false, true]]);
  expect(screen.queryByRole('textbox', {name:'发送给 Pulsara'})).toBeNull();
  expect(adapter.lastConnection).toBeUndefined();
  expect(uiPreferences.getItem('pulsara-active-session')).toBeNull();
  expect(screen.getByRole('button', {name:/准备发布.*正在载入/})).toBeTruthy();
  expect(screen.queryByRole('button', {current:'page',name:/准备发布/})).toBeNull();
  expect(screen.queryByRole('tab', {name:/准备发布/})).toBeNull();
  await act(async () => pending.resolve());
  expect((await screen.findByRole('textbox', {name:'发送给 Pulsara'})).getAttribute('contenteditable')).toBe('true');
  expect(screen.getByRole('tab', {name:/准备发布/}).getAttribute('aria-selected')).toBe('true');
  expect(uiPreferences.getItem('pulsara-active-session')).toBe(initialSession.id);
  expect(connect).toHaveBeenCalledTimes(1);
  expect(close).not.toHaveBeenCalled();
  view.unmount();
  expect(close).toHaveBeenCalledTimes(1);
});

it('preserves different-target cancellation and closes a late superseded background connection', async () => {
  const adapter = new FakeAdapter(), pending = deferred<void>();
  const other = {...initialSession,id:'session:hrluejkx3v2ajzf4ec6bb3ierm',title:'另一会话'};
  adapter.sessions.push(other);
  const native = adapter.connect.bind(adapter);
  let close: ReturnType<typeof vi.spyOn> | undefined;
  const connect = vi.spyOn(adapter, 'connect').mockImplementation(async (...args) => {
    if (args[0] === initialSession.id) await pending.promise;
    const next = await native(...args);
    if (args[0] === initialSession.id) close = vi.spyOn(next, 'close');
    return next;
  });
  render(<PulsaraApp adapter={adapter}/>);
  await waitFor(() => expect(connect).toHaveBeenCalledTimes(1));
  selectSession(other.title);
  await screen.findByRole('textbox', {name:'发送给 Pulsara'});
  await act(async () => pending.resolve());
  expect(close).toHaveBeenCalledTimes(1);
  expect(connect.mock.calls).toEqual([[initialSession.id,false,true],[other.id,false,true]]);
  expect(screen.getByRole('heading', {name:other.title})).toBeTruthy();
});

it('allows a new retry after a failed shared attempt settles', async () => {
  const adapter = new FakeAdapter(), pending = deferred<void>();
  const native = adapter.connect.bind(adapter);
  const connect = vi.spyOn(adapter, 'connect').mockImplementationOnce(async () => {
    await pending.promise;
    throw new Error('恢复暂不可用');
  }).mockImplementation(native);
  render(<PulsaraApp adapter={adapter}/>);
  await waitFor(() => expect(connect).toHaveBeenCalledTimes(1));
  selectSession();
  expect(connect).toHaveBeenCalledTimes(1);
  await act(async () => pending.resolve());
  expect((await screen.findByRole('alert')).textContent).toContain('恢复暂不可用');
  selectSession();
  await screen.findByRole('textbox', {name:'发送给 Pulsara'});
  expect(connect).toHaveBeenCalledTimes(2);
});

it('still closes the actual late connection after unmounting a shared attempt', async () => {
  const adapter = new FakeAdapter(), pending = deferred<void>();
  const native = adapter.connect.bind(adapter);
  let close: ReturnType<typeof vi.spyOn> | undefined;
  const connect = vi.spyOn(adapter, 'connect').mockImplementation(async (...args) => {
    await pending.promise;
    const next = await native(...args);
    close = vi.spyOn(next, 'close');
    return next;
  });
  const view = render(<PulsaraApp adapter={adapter}/>);
  await waitFor(() => expect(connect).toHaveBeenCalledTimes(1));
  selectSession();
  expect(connect).toHaveBeenCalledTimes(1);
  view.unmount();
  await act(async () => pending.resolve());
  expect(close).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('textbox', {name:'发送给 Pulsara'})).toBeNull();
});

it.each(['takeover','reconnecting'] as const)('keeps an in-flight %s intent when the loaded session is selected again', async intent => {
  const adapter = new FakeAdapter();
  adapter.connectionRole = intent === 'takeover' ? 'observer' : 'controller';
  adapter.connectionValue = {...projection(''), messages:[], isRunning:false, activeTurnId:undefined};
  renderWorkbench(<PulsaraApp adapter={adapter}/>);
  if (intent === 'takeover') await screen.findAllByRole('button', {name:'在此窗口继续'});
  else await screen.findByRole('textbox', {name:'发送给 Pulsara'});
  const first = adapter.lastConnection!;
  const originalWindow = document.getElementById(initialSession.id);
  const originalTab = screen.getByRole('tab', {name:/准备发布/});
  fireEvent.click(screen.getByRole('button', {name:'还原会话窗口'}));
  expect(originalWindow?.getAttribute('data-mode')).toBe('floating');
  const pending = deferred<void>(), native = adapter.connect.bind(adapter);
  const connect = vi.spyOn(adapter, 'connect').mockImplementation(async (...args) => {
    await pending.promise;
    return native(...args);
  });
  if (intent === 'takeover') fireEvent.click(screen.getAllByRole('button', {name:'在此窗口继续'})[0]);
  else {
    vi.spyOn(first, 'submitPrompt').mockRejectedValueOnce(new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE','lost ACK',true));
    await typeComposer('只发送一次');
    fireEvent.click(screen.getByRole('button', {name:'发送',exact:true}));
  }
  await waitFor(() => expect(connect).toHaveBeenCalledTimes(1));
  selectSession();
  expect(originalWindow?.getAttribute('data-mode')).toBe('maximized');
  expect(screen.getByRole('tab', {name:/准备发布/})).toBe(originalTab);
  expect(connect.mock.calls).toEqual([[initialSession.id,intent === 'takeover',false]]);
  await act(async () => pending.resolve());
  await waitFor(() => expect(screen.getByRole('textbox', {name:'发送给 Pulsara'}).getAttribute('contenteditable')).toBe('true'));
  expect(first.closed).toBe(true);
  expect(adapter.lastConnection?.closed).toBe(false);
  expect(adapter.lastConnection?.role).toBe('controller');
  expect(document.getElementById(initialSession.id)).toBe(originalWindow);
  expect(connect.mock.calls).toEqual([[initialSession.id,intent === 'takeover',false]]);
  if (intent === 'reconnecting') expect(first.submitPrompt).toHaveBeenCalledTimes(1);
});

function historyProjection(entryId: string, body: string, atLatest: boolean, eventSequence: number): RuntimeProjection {
  return {
    ...projection(), eventSequence, isRunning: false, activeTurnId: undefined,
    messages: [{ id: entryId, role: 'assistant', assistantKind: 'terminal', rootFinal: true, time: '', body }],
    history: {
      readingOwner: {}, atLatest, initialReady: true, hasOlder: false, loading: false, compactions: [],
      windows: [{ id: entryId, entryIds: [entryId], firstEntryId: entryId, lastEntryId: entryId,
        hasOlder: false, hasNewer: !atLatest, loading: false, contextState: 'ready' }],
    },
  };
}

it.each(['restore', 'retry', 'latest', 'move', 'missing', 'revoked'] as const)('handles a retained reconnect viewport with outcome %s', async outcome => {
  const adapter = new FakeAdapter();
  const old = historyProjection('entry:old-reading', '正在阅读的旧记录', false, 9);
  if (outcome === 'move') {
    old.history!.windows[0].entryIds.push('entry:next-reading');
    old.messages.push({ id: 'entry:next-reading', role: 'user', time: '', body: '在旧窗口重新选中的记录' });
  }
  const tail = historyProjection('entry:new-tail', '断线期间提交的回复', true, 10);
  const restored = {...old, messages: [...old.messages, {
    id: 'entry:neighbor', role: 'user' as const, time: '', body: '新窗口读取到的相邻记录',
  }]};
  adapter.connectionValue = {...old, messages: [...old.messages, {
    id: 'view:old-draft', role: 'assistant', assistantKind: 'live', time: '', body: '旧连接临时输出',
    viewSource: { kind: 'draft', identity: { kind: 'revision', value: 5 } },
  }]};
  const disconnected = deferred<RuntimeProjection>();
  const attachment = deferred<void>();
  const anchorRead = deferred<void>();
  const nativeConnect = adapter.connect.bind(adapter);
  const firstObserve = vi.fn(() => disconnected.promise);
  const opening = vi.spyOn(adapter, 'connect')
    .mockImplementationOnce(async (...args) => {
      const connection = await nativeConnect(...args);
      vi.spyOn(connection, 'observe').mockImplementationOnce(firstObserve);
      return connection;
    })
    .mockImplementationOnce(async (...args) => {
      await attachment.promise;
      adapter.connectionValue = tail;
      const connection = await nativeConnect(...args);
      vi.spyOn(connection, 'observe');
      Object.assign(connection, {readLatestHistory: vi.fn(async () => {
        const latest = {...connection.current(), history: tail.history, messages: tail.messages};
        connection.publishRead(latest);
        return latest;
      })});
      connection.locateEntry.mockImplementation(async (_entryId, signal) => {
        await anchorRead.promise;
        if (outcome === 'retry' && connection.locateEntry.mock.calls.length === 1) {
          throw new RuntimeApiError('HISTORY_CONTEXT_UNAVAILABLE', '读取原窗口暂时失败', true);
        }
        if (outcome === 'missing') throw new RuntimeApiError('HISTORY_ANCHOR_MISSING', '原阅读条目不存在', false);
        if (outcome === 'revoked') throw new RuntimeApiError('LOCAL_RESOURCE_NOT_FOUND', '资源已失效', true);
        const reread = {...connection.current(), ...restored, eventSequence: connection.current().eventSequence};
        // A late response is still possible if the HTTP operation was already
        // complete. Its projection must never be installed after navigation.
        if (signal?.aborted) return reread;
        verticalOffset = 515;
        connection.publishRead(reread);
        return reread;
      });
      return connection;
    });
  const view = renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByText('正在阅读的旧记录');
  await typeComposer('重连时的未提交草稿');
  const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
  let verticalOffset = 425;
  let scrollTop = 300;
  Object.defineProperties(thread, {
    scrollHeight: {value: 1200}, clientHeight: {value: 400},
    scrollTop: {get: () => scrollTop, set: value => { scrollTop = value; }},
  });
  const threadRect = vi.spyOn(thread, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 600, 400));
  const initialRect = HTMLElement.prototype.getBoundingClientRect;
  const anchorRect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (this.closest('[data-source-entry="entry:old-reading"]')) return new DOMRect(0, verticalOffset - scrollTop, 600, 70);
    if (this.closest('[data-source-entry="entry:next-reading"]')) return new DOMRect(0, 900 - scrollTop, 600, 70);
    return initialRect.call(this);
  });
  try {
    fireEvent.wheel(thread, {deltaY: -20});
    fireEvent.pointerUp(thread);
    await waitFor(() => expect(firstObserve).toHaveBeenCalledOnce());
    await act(async () => disconnected.reject(new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', 'connection dropped', true)));
    await waitFor(() => expect(opening).toHaveBeenCalledTimes(2));
    expect(screen.getByText('正在阅读的旧记录')).toBeTruthy();
    expect(screen.queryByText('旧连接临时输出')).toBeNull();
    expect(screen.getByRole('textbox', {name: '发送给 Pulsara'}).textContent).toContain('重连时的未提交草稿');

    await act(async () => attachment.resolve());
    const next = adapter.lastConnection!;
    await waitFor(() => expect(next.locateEntry).toHaveBeenCalledWith('entry:old-reading', expect.any(AbortSignal)));
    expect(next.observe).toHaveBeenCalled();
    expect(next.setRetainedDisplay).toHaveBeenCalledWith(true);
    await act(async () => next.emit({...tail, eventSequence: 11}));
    await waitFor(() => expect(next.observe).toHaveBeenCalledTimes(2));
    expect(screen.getByText('正在阅读的旧记录')).toBeTruthy();
    expect(screen.queryByText('断线期间提交的回复')).toBeNull();

    if (outcome === 'latest') {
      fireEvent.click(screen.getByRole('button', {name: '回到最新'}));
      expect(await screen.findByText('断线期间提交的回复')).toBeTruthy();
      expect(next.locateEntry.mock.calls[0]?.[1]?.aborted).toBe(true);
      await act(async () => anchorRead.resolve());
      expect(screen.queryByText('正在阅读的旧记录')).toBeNull();
      expect(screen.queryByText('新窗口读取到的相邻记录')).toBeNull();
      return;
    }
    if (outcome === 'move') {
      fireEvent.wheel(thread, {deltaY: 475});
      scrollTop = 775;
      fireEvent.scroll(thread);
      fireEvent.pointerUp(thread);
    }
    if (outcome === 'revoked') adapter.readSession.mockResolvedValueOnce(null);
    await act(async () => anchorRead.resolve());
    if (outcome === 'revoked') {
      await waitFor(() => expect(screen.queryByText('正在阅读的旧记录')).toBeNull());
      expect(adapter.readSession).toHaveBeenCalledWith(initialSession.id);
      return;
    }
    if (outcome === 'missing') {
      expect(await screen.findByText('原阅读条目不存在')).toBeTruthy();
      expect(screen.getByText('正在阅读的旧记录')).toBeTruthy();
      expect(screen.queryByRole('button', {name: '重试读取'})).toBeNull();
      fireEvent.click(screen.getByRole('button', {name: '回到最新'}));
      expect(await screen.findByText('断线期间提交的回复')).toBeTruthy();
      return;
    }
    if (outcome === 'retry') {
      expect(await screen.findByText('读取原窗口暂时失败')).toBeTruthy();
      expect(screen.getByText('正在阅读的旧记录')).toBeTruthy();
      fireEvent.click(screen.getByRole('button', {name: '重试读取'}));
      expect(opening).toHaveBeenCalledTimes(2);
    }
    expect(await screen.findByText('新窗口读取到的相邻记录')).toBeTruthy();
    expect(next.setRetainedDisplay).toHaveBeenLastCalledWith(false);
    const readingText = outcome === 'move' ? '在旧窗口重新选中的记录' : '正在阅读的旧记录';
    expect(screen.getByText(readingText).getBoundingClientRect().top).toBe(125);
    expect(screen.getByRole('textbox', {name: '发送给 Pulsara'}).textContent).toContain('重连时的未提交草稿');
    expect(next.locateEntry).toHaveBeenCalledTimes(outcome === 'retry' || outcome === 'move' ? 2 : 1);
    if (outcome === 'move') {
      expect(next.locateEntry).toHaveBeenLastCalledWith('entry:next-reading', expect.any(AbortSignal));
    }
    expect(next.submitPrompt).not.toHaveBeenCalled();
  } finally {
    threadRect.mockRestore();
    anchorRect.mockRestore();
  }
});

it('reconnects a following viewport directly to the new committed tail once', async () => {
  const adapter = new FakeAdapter();
  adapter.connectionValue = historyProjection('entry:previous-tail', '原最新记录', true, 3);
  const disconnected = deferred<RuntimeProjection>();
  const nativeConnect = adapter.connect.bind(adapter);
  const firstObserve = vi.fn(() => disconnected.promise);
  vi.spyOn(adapter, 'connect').mockImplementationOnce(async (...args) => {
    const connection = await nativeConnect(...args);
    vi.spyOn(connection, 'observe').mockImplementationOnce(firstObserve);
    return connection;
  });
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByText('原最新记录');
  await waitFor(() => expect(firstObserve).toHaveBeenCalledOnce());
  adapter.connectionValue = historyProjection('entry:latest-tail', '断线期间完成的新记录', true, 4);
  await act(async () => disconnected.reject(new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', 'connection dropped', true)));
  expect(await screen.findByText('断线期间完成的新记录')).toBeTruthy();
  expect(screen.getAllByText('断线期间完成的新记录')).toHaveLength(1);
  expect(adapter.lastConnection?.locateEntry).not.toHaveBeenCalled();
});
