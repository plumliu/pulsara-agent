import { FileLinkContext, FileMediaContext } from '../../frontend/components/file-link-context';
import type { FilePreviewApi } from '../../frontend/lib/file-preview';
import type { ToolBusinessValue } from '../../frontend/lib/tool-business-value';
import { PresentationContext } from '../../frontend/components/presentation-provider';
import type { PulsaraDesktop } from '../../frontend/lib/desktop-host';
import { createHash, webcrypto } from 'node:crypto';
import { LocalHttpRuntimeAdapter } from '../../frontend/lib/runtime-adapter';
import { ToolResultDisplayContext } from '../../frontend/lib/tool-result-display';
import type { ReactElement, PropsWithChildren } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ComponentProps } from 'react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { QueuedPrompt, QueuedPromptAction, ToolOutputPage } from '../../frontend/lib/runtime-adapter';
import { PromptDraftStore } from '../../frontend/lib/prompt-draft';
import { promptContentTextProjection } from '../../frontend/lib/prompt-content';
import { ConversationMessages, WorkbenchView } from '../../frontend/components/workbench-view';
import { ContextMenuProvider } from '../../frontend/components/context-menu';
import { DesktopWorkspaceProvider, useDesktopWorkspace } from '../../frontend/components/desktop-workspace';
import { agentCellApi } from '../../frontend/lib/agent-cell-api';
import { WELCOME_TYPEWRITER_PHRASES } from '../../frontend/components/welcome-typewriter';
import type { Message } from '../../frontend/lib/pulsara-types';
import { randomIdentity } from '../../frontend/lib/identity';

const isWelcomeHeading = (name: string) => (WELCOME_TYPEWRITER_PHRASES as readonly string[]).includes(name);

function renderWithToolDetails(ui: ReactElement) {
  return render(ui, { wrapper: ({ children }: PropsWithChildren) => (
    <ToolResultDisplayContext.Provider value={{ showBuiltinToolResults: true, onChange: () => {} }}>
      {children}
    </ToolResultDisplayContext.Provider>
  ) });
}

type SendPrompt = ComponentProps<typeof WorkbenchView>['onSend'];

const acceptPrompt: SendPrompt = async (_content, _permission, _requestPlan, onAccepted) => {
  onAccepted(true);
};

function deferredPrompt() {
  let deliver!: (accepted: boolean) => void;
  const onSend = vi.fn<SendPrompt>((_content, _permission, _requestPlan, onAccepted) => (
    new Promise<void>(resolve => {
      deliver = accepted => {
        if (accepted) onAccepted(true);
        resolve();
      };
    })
  ));
  return { onSend, settle: (accepted: boolean) => deliver(accepted) };
}

let promptDraftStore: PromptDraftStore;
beforeEach(() => {
  promptDraftStore = new PromptDraftStore();
});

describe('visualization occurrence layout', () => {
  beforeEach(() => {
    vi.stubGlobal('IntersectionObserver', class {
      constructor(private callback: IntersectionObserverCallback) {}
      observe(target: Element) {
        if (target.classList.contains('inline-visualization__page')) this.callback([
          {target, isIntersecting: true, intersectionRect: {width: 100, height: 100}} as IntersectionObserverEntry,
        ], this as unknown as IntersectionObserver);
      }
      disconnect() {}
    });
  });
  it('uses a replaced visualization reader for unchanged response markup', async () => {
    vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
    vi.stubGlobal('matchMedia', () => ({matches:false,addEventListener() {},removeEventListener() {}}));
    const first = vi.fn().mockRejectedValue(Error('offline'));
    const latest = vi.fn(async () => '<p>restored</p>');
    const messages = [{id:'chart-answer',role:'assistant' as const,assistantKind:'terminal' as const,
      status:'completed' as const,time:'13:04',body:'```pulsara-viz\nchart.html\n```',
      visualizations:[{ordinal:0,state:'READY' as const,contentDigest:`sha256:${'a'.repeat(64)}`,contentSize:15}]}];
    const notify = vi.fn(), readTool = vi.fn();
    const view = render(<ConversationMessages messages={messages} outputOwnerKey="session-one"
      onReadToolOutput={readTool} onNotify={notify} onReadVisualization={first}/>);
    await waitFor(() => expect(view.container.querySelector('.inline-visualization__status[role="status"]')).toBeTruthy());
    expect(view.container.querySelector('iframe')).toBeNull();
    view.rerender(<ConversationMessages messages={messages} outputOwnerKey="session-one"
      onReadToolOutput={readTool} onNotify={notify} onReadVisualization={latest}/>);
    // The existing gallery owner restarts its read when its reader changes.
    await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
    expect(first).toHaveBeenCalledTimes(1);
    expect(latest).toHaveBeenCalledTimes(1);
  });

  it('renders bound occurrences at the body marker, reads only selected HTML, and reuses resident frames', async () => {
    vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
    const read = vi.fn(async () => '<h1>Chart</h1>');
    const visualizations = [0, 1].map(ordinal => ({
      ordinal, state: 'READY' as const, contentDigest: `sha256:${String(ordinal).repeat(64)}`, contentSize: 14,
    }));
    const view = render(<ConversationMessages canFork={true}
      messages={[{ id: 'chart-answer', role: 'assistant', assistantKind: 'terminal', status: 'completed',
        time: '13:04', body: '图表如下。\n\n```pulsara-viz\nfirst.html\nsecond.html\n```\n\n图表之后的说明。', visualizations }]}
      outputOwnerKey="session-one" onReadToolOutput={vi.fn()} onNotify={vi.fn()} onReadVisualization={read} />);
    expect(screen.getAllByRole('region', { name: '可视化图集' })).toHaveLength(1);
    await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
    expect(read).toHaveBeenCalledOnce();
    expect(read).toHaveBeenCalledWith('chart-answer', 0, visualizations[0].contentDigest, 14, expect.objectContaining({ contentDigest: expect.any(String) }), expect.any(AbortSignal));
    const frame = view.container.querySelector('iframe');
    const gallery = screen.getByRole('region', { name: '可视化图集' });
    expect(screen.getByText('图表如下。').compareDocumentPosition(gallery) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(gallery.compareDocumentPosition(screen.getByText('图表之后的说明。')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole('button', { name: '查看可视化 1' }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('button', { name: '查看可视化 2' }).getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(screen.getByRole('button', { name: '查看可视化 2' }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    expect(read).toHaveBeenLastCalledWith('chart-answer', 1, visualizations[1].contentDigest, 14, expect.objectContaining({ contentDigest: expect.any(String) }), expect.any(AbortSignal));
    expect(view.container.querySelector('[data-visualization-ordinal="0"]')?.hasAttribute('hidden')).toBe(true);
    expect(view.container.querySelector('[data-visualization-ordinal="0"]')?.hasAttribute('inert')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: '查看可视化 1' }));
    expect(view.container.querySelector('[data-visualization-ordinal="0"] iframe')).toBe(frame);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it('does not append a gallery or read occurrences when the assistant body has no marker', () => {
    const read = vi.fn();
    const view = render(<ConversationMessages canFork={true}
      messages={[{ id: 'unmarked-answer', role: 'assistant', assistantKind: 'terminal', status: 'completed',
        time: '13:04', body: '只有文字说明。', visualizations: [{
          ordinal: 0, state: 'READY', contentDigest: `sha256:${'a'.repeat(64)}`, contentSize: 14,
        }] }]}
      outputOwnerKey="session-one" onReadToolOutput={vi.fn()} onNotify={vi.fn()} onReadVisualization={read} />);
    expect(screen.getByText('只有文字说明。')).toBeTruthy();
    expect(screen.queryByRole('region', { name: '可视化图集' })).toBeNull();
    expect(view.container.querySelector('iframe')).toBeNull();
    expect(read).not.toHaveBeenCalled();
  });
});
afterEach(() => {
  delete window.pulsaraDesktop;
  cleanup();
  promptDraftStore.destroy();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function textPrompt(text: string) {
  return { parts: [{ type: 'text' as const, text }] };
}

function stubClipboard(writeText: (value: string) => Promise<void>) {
  Object.defineProperty(window, 'pulsaraDesktop', { configurable: true, writable: true, value: { writeClipboardText: writeText } });
}

describe('PR04 composer queue hard cut', () => {
  const item: QueuedPrompt = {
    queueItemId: 'source', sourceKind: 'command', commandId: 'submission', sequence: '1', status: 'pending',
    deliveryMode: 'new-turn', content: textPrompt('  original\n原文  '), permission: 'read-only',
    requestedPermission: 'ask-permissions',
  };
  const acceptedAction = (kind: QueuedPromptAction['kind']): QueuedPromptAction => ({
    sessionId: 'session-one', connectionGeneration: 1, commandId: 'action', kind,
    source: item,
    restoredContent: kind === 'edit' ? textPrompt(promptContentTextProjection(item.content)) : undefined,
    targetTurnId: kind === 'send' ? 'turn-one' : undefined,
    submittedAt: '2026-09-12T05:00:00Z', status: 'accepted', receipt: {
      commandId: 'action', status: kind === 'send' ? 'pending' : 'succeeded',
      promptDelivery: { queueItemId: kind === 'send' ? 'replacement' : 'source',
        queueStatus: kind === 'send' ? 'PENDING' : 'CANCELLED', deliveryMode: kind === 'send' ? 'steer' : 'new-turn' },
    },
  });

  it('creates a queue card only after confirmation and preserves it on refresh', () => {
    const view = render(<WorkbenchView {...props({ localSubmissions: [{
      sessionId: 'session-one', connectionGeneration: 1, commandId: item.commandId,
      content: item.content, deliveryMode: 'new-turn', status: 'sending',
      targetTurnId: 'internal-turn-id', permission: 'read-only', detail: '正在核对投递状态',
    }] })} />);
    expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
    view.rerender(<WorkbenchView {...props({ queuedPrompts: [item] })} />);
    const queue = screen.getByRole('region', { name: '等待处理的输入' });
    const card = queue.querySelector('article');
    const content = queue.querySelector('.queued-prompt-content');
    view.rerender(<WorkbenchView {...props({ queuedPrompts: [{ ...item }] })} />);
    expect(queue.querySelector('article')).toBe(card);
    expect(queue.querySelector('.queued-prompt-content')).toBe(content);
    expect((within(queue).getByRole('button', { name: '编辑' }) as HTMLButtonElement).disabled).toBe(false);
    expect(queue.querySelector('.prompt-content-body')?.textContent).toBe(promptContentTextProjection(item.content));
  });

  it('keeps the source busy until accepted then shows one exact steer, replaced by its canonical entry', () => {
    const action = acceptedAction('send');
    const view = render(<WorkbenchView {...props({ queuedPrompts: [item], queueActions: [{ ...action, status: 'submitting' }] })} />);
    expect(screen.queryByRole('article', { name: '引导' })).toBeNull();
    const queue = screen.getByRole('region', { name: '等待处理的输入' });
    for (const name of ['发送', '编辑', '删除']) {
      expect(within(queue).queryByRole('button', { name })).toBeNull();
    }
    expect(within(queue).getByRole('status', {name:'发送处理中'})).toBeTruthy();
    expect(queue.querySelector('.composer-queue__notice')).toBeNull();
    view.rerender(<WorkbenchView {...props({ queuedPrompts: [item], queueActions: [action] })} />);
    expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
    expect(screen.getAllByRole('article', { name: '引导' })).toHaveLength(1);
    expect(view.container.querySelector('.user-steer .prompt-content-body')?.textContent)
      .toBe(promptContentTextProjection(item.content));
    expect(view.container.querySelector('.user-steer [role="status"]')).toBeNull();
    view.rerender(<WorkbenchView {...props({ queueActions: [action], messages: [{
      id: 'entry', turnId: 'turn-one', role: 'user', userKind: 'steer', body: promptContentTextProjection(item.content),
      time: '13:00', status: 'completed', inputSource: { identityKind: 'queue', sourceKind: 'command', commandId: 'action', queueItemId: 'replacement', deliveryMode: 'steer' },
    }] })} />);
    expect(screen.getAllByRole('article', { name: '引导' })).toHaveLength(1);
    expect(view.container.querySelector('[data-action-command-id]')).toBeNull();
  });

  it('does not deduplicate another command with identical text', () => {
    render(<WorkbenchView {...props({ queueActions: [acceptedAction('send')], messages: [{
      id: 'other-entry', turnId: 'turn-one', role: 'user', userKind: 'steer', body: promptContentTextProjection(item.content),
      time: '12:59', status: 'completed', inputSource: { identityKind: 'queue', sourceKind: 'command', commandId: 'other-command', queueItemId: 'other-queue', deliveryMode: 'steer' },
    }] })} />);
    expect(screen.getAllByRole('article', { name: '引导' })).toHaveLength(2);
  });

  it('shows an Agent steer to ROOT with its sender while waiting for model acceptance', () => {
    const steer: QueuedPrompt = { queueItemId: 'agent-steer', sourceKind: 'agent', sourceSessionId: 'session:sender',
      sourceWorkId: 'queue:work', sequence: '2', status: 'pending', inputOrigin: 'AGENT_MESSAGE',
      deliveryMode: 'steer', targetTurnId: 'turn-one', content: textPrompt('来自代理的消息') };
    const view = render(<WorkbenchView {...props({ activeTurnId: 'turn-one', queuedPrompts: [steer] })} />);
    const pending = screen.getByRole('article', { name: '子代理消息(session:sender)' });
    expect(pending.querySelector('strong')?.textContent).toContain(steer.sourceSessionId);
    expect(pending.querySelector('details')).toBeNull();
    expect(pending.querySelector('.user-message')).toBeTruthy();
    expect(within(pending).getByText('来自代理的消息')).toBeTruthy();
    view.rerender(<WorkbenchView {...props({ activeTurnId: 'turn-one', queuedPrompts: [steer], messages: [{
      id: 'accepted-steer', turnId: 'turn-one', role: 'user', userKind: 'steer', inputOrigin: 'AGENT_MESSAGE',
      body: '来自代理的消息', time: '', inputSource: {identityKind: 'queue', sourceKind: 'agent',
        sourceSessionId: 'session:sender', sourceWorkId: 'queue:work', queueItemId: 'agent-steer', deliveryMode: 'steer'},
    }] })} />);
    expect(screen.getAllByRole('article', { name: '子代理消息(session:sender)' })).toHaveLength(1);
    expect(view.container.querySelector('[data-queue-item-id="agent-steer"]')).toBeNull();
  });

  it('refuses edit with any draft and preserves both texts without sending cancellation', () => {
    const onQueueAction = vi.fn(async () => undefined);
    render(<WorkbenchView {...props({ queuedPrompts: [item], onQueueAction })} />);
    act(() => promptDraftStore.insertText('session-one', 'existing draft'));
    fireEvent.click(screen.getByRole('button', { name: '编辑' }));
    expect(onQueueAction).not.toHaveBeenCalled();
    expect(promptDraftStore.summary('session-one').text).toBe('existing draft');
    expect(screen.getByRole('region', { name: '等待处理的输入' })
      .querySelector('.prompt-content-body')?.textContent)
      .toBe(promptContentTextProjection(item.content));
  });

  it('restores the complete original and requested permission only after exact edit cancellation', async () => {
    const onPermissionChange = vi.fn();
    const action = acceptedAction('edit');
    const onQueueActionHandled = () => view.rerender(<WorkbenchView {...props({ queueActions: [{ ...action, handled: true }], onPermissionChange, onQueueActionHandled })} />);
    const view = render(<WorkbenchView {...props({ queuedPrompts: [item], queueActions: [{ ...action, status: 'submitting' }], onPermissionChange })} />);
    const input = screen.getByLabelText('发送给 Pulsara');
    expect(promptDraftStore.summary('session-one').text).toBe('');
    expect(input.getAttribute('contenteditable')).toBe('false');
    view.rerender(<WorkbenchView {...props({ queueActions: [action], onPermissionChange, onQueueActionHandled })} />);
    await waitFor(() => expect(promptDraftStore.summary('session-one').text)
      .toBe(promptContentTextProjection(item.content)));
    expect(onPermissionChange).toHaveBeenCalledWith('ask-permissions');
    await waitFor(() => expect(document.activeElement)
      .toBe(screen.getByLabelText('发送给 Pulsara')));
    const restoredEditor = promptDraftStore.getEditor('session-one');
    expect(restoredEditor.state.selection.from).toBe(
      restoredEditor.state.doc.content.size - 1,
    );
  });

  it('keeps a rejected delete in place and moves successful delete focus to the next row', async () => {
    const next = { ...item, queueItemId: 'next', commandId: 'next-command', sequence: '2' };
    const action = acceptedAction('delete');
    const view = render(<WorkbenchView {...props({ queuedPrompts: [item, next], queueActions: [{ ...action, status: 'rejected' }] })} />);
    expect(view.container.querySelectorAll('.composer-queue article')).toHaveLength(2);
    view.rerender(<WorkbenchView {...props({ queuedPrompts: [item, next], queueActions: [action] })} />);
    expect(view.container.querySelectorAll('.composer-queue article')).toHaveLength(1);
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: '删除' })));
  });

  it('does not reuse a pending edit from another session', () => {
    render(<WorkbenchView {...props({ queueActions: [{ ...acceptedAction('edit'), sessionId: 'another-session' }] })} />);
    expect(promptDraftStore.summary('session-one').text).toBe('');
  });

  it.each(['sending','unknown','cancelled','rejected','consumed'] as const)('does not add local %s records to the queue or its omission count', status => {
    const view = render(<WorkbenchView {...props({queuedCount:1,queuedPrompts:[item],localSubmissions:[{
      sessionId:'session-one',connectionGeneration:1,commandId:'local-only',queueItemId:'local-only-queue',
      deliveryMode:'new-turn',status,content:textPrompt('本地状态原文'),
    }]})}/>);
    const queue = screen.getByRole('region',{name:'等待处理的输入'});
    expect(queue.querySelectorAll('article')).toHaveLength(1);
    expect(queue.textContent).not.toContain('本地状态原文');
    expect(view.container.querySelector('.composer-queue__omission')).toBeNull();
  });

  it('lets an exact cancellation override a stale pending page without a cancelled card', () => {
    const view = render(<WorkbenchView {...props({queuedCount:1,queuedPrompts:[item]})}/>);
    view.rerender(<WorkbenchView {...props({queuedCount:1,queuedPrompts:[item],localSubmissions:[{
      sessionId:'session-one',connectionGeneration:1,commandId:item.commandId,queueItemId:item.queueItemId,
      deliveryMode:'new-turn',status:'cancelled',content:item.content,
    }]})}/>);
    expect(screen.queryByRole('region',{name:'等待处理的输入'})).toBeNull();
    expect(view.container.querySelector('[data-pending-message]')).toBeNull();
  });

  it('keeps an uncertain delete on the existing card with one inert spinner', () => {
    const action = {...acceptedAction('delete'),status:'unknown' as const};
    const onQueueAction = vi.fn(async () => {});
    const view = render(<WorkbenchView {...props({queuedPrompts:[item],queuedCount:1,queueActions:[action],onQueueAction})}/>);
    const queue = screen.getByRole('region',{name:'等待处理的输入'});
    expect(queue.querySelectorAll('article')).toHaveLength(1);
    expect(within(queue).getByRole('status',{name:'删除处理中'})).toBeTruthy();
    expect(within(queue).queryByRole('button',{name:'删除'})).toBeNull();
    expect(within(queue).getAllByRole('status')).toHaveLength(1);
    expect(onQueueAction).not.toHaveBeenCalled();
    view.rerender(<WorkbenchView {...props({queuedPrompts:[item],queuedCount:1,queueActions:[{...action,status:'rejected'}],onQueueAction})}/>);
    expect(within(queue).queryByRole('status',{name:'删除处理中'})).toBeNull();
    expect(within(queue).getByRole('button',{name:'删除'})).toBeTruthy();
  });

  it('keeps an unexpected draft editable while retaining an accepted edit for later restoration', async () => {
    const onNotify = vi.fn();
    const view = render(<WorkbenchView {...props()} />);
    const input = screen.getByLabelText('发送给 Pulsara');
    act(() => promptDraftStore.insertText('session-one', 'another draft'));
    // A restored connection can reveal an accepted edit after a local draft exists.
    const action = acceptedAction('edit');
    const onQueueActionHandled = vi.fn();
    view.rerender(<WorkbenchView {...props({ queueActions: [action], onQueueActionHandled, onNotify })} />);
    expect(input.getAttribute('contenteditable')).toBe('true');
    expect(promptDraftStore.summary('session-one').text).toBe('another draft');
    expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
    expect(onNotify).toHaveBeenCalledOnce();
    expect(onQueueActionHandled).not.toHaveBeenCalled();
    const current = await promptDraftStore.capture('session-one');
    act(() => { promptDraftStore.clearIfSnapshot('session-one', current); });
    await waitFor(() => expect(promptDraftStore.summary('session-one').text)
      .toBe(promptContentTextProjection(item.content)));
    expect(onQueueActionHandled).toHaveBeenCalledWith(action.commandId);
  });
  it.each([{}, { metaKey: true }, { ctrlKey: true }])(
    'keeps modified Enter on the existing new-turn submit path %j',
    async (modifiers) => {
    const onSend = vi.fn(acceptPrompt);
    render(<WorkbenchView {...props({ onSend })} />);
    act(() => promptDraftStore.insertText('session-one', '  exact\ninput  '));
    fireEvent.keyDown(screen.getByLabelText('发送给 Pulsara'), { key: 'Enter', ...modifiers });
    await waitFor(() => expect(onSend).toHaveBeenCalledWith(
      textPrompt('  exact\ninput  '), 'read-only', false, expect.any(Function),
    ));
  });

  it.each([true, false])('animates editor shrink only after an accepted submission: %s', async (accepted) => {
    const { onSend, settle } = deferredPrompt();
    const view = render(<WorkbenchView {...props({ onSend })} />);
    act(() => promptDraftStore.insertText('session-one', '第一行\n第二行\n第三行'));
    const editor = view.container.querySelector('.composer-editor') as HTMLElement;
    editor.getBoundingClientRect = () => new DOMRect(0, 0, 720,
      promptDraftStore.summary('session-one').hasContent ? 140 : 52);
    const animate = vi.fn(() => ({ cancel: vi.fn() }) as unknown as Animation);
    editor.animate = animate;
    fireEvent.keyDown(screen.getByLabelText('发送给 Pulsara'), { key: 'Enter' });
    await waitFor(() => expect(onSend).toHaveBeenCalledTimes(1));
    expect(animate).not.toHaveBeenCalled();
    expect(promptDraftStore.summary('session-one').hasContent).toBe(true);
    await act(async () => settle(accepted));
    expect(promptDraftStore.summary('session-one').hasContent).toBe(!accepted);
    if (accepted) {
      expect(animate).toHaveBeenCalledExactlyOnceWith([
        { height: '140px', overflow: 'hidden' },
        { height: '52px', overflow: 'hidden' },
      ], { duration: 240, easing: 'cubic-bezier(.2, .7, .2, 1)' });
    } else expect(animate).not.toHaveBeenCalled();
  });

  it.each([false, true])('restores Enter focus without stealing a later focus choice: %s', async (movedFocus) => {
    const { onSend, settle } = deferredPrompt();
    render(<WorkbenchView {...props({ onSend })} />);
    // Restored drafts can have revision zero, just like the replacement editor.
    act(() => promptDraftStore.restoreIfEmpty('session-one', textPrompt('继续测试焦点')));
    const oldEditor = screen.getByLabelText('发送给 Pulsara');
    act(() => oldEditor.focus());
    fireEvent.keyDown(oldEditor, { key: 'Enter' });
    await waitFor(() => expect(onSend).toHaveBeenCalledTimes(1));
    const otherControl = screen.getByRole('button', { name: '切换检查器' });
    if (movedFocus) act(() => otherControl.focus());
    await act(async () => settle(true));
    const newEditor = screen.getByLabelText('发送给 Pulsara');
    expect(newEditor).not.toBe(oldEditor);
    expect(promptDraftStore.summary('session-one').hasContent).toBe(false);
    await waitFor(() => expect(document.activeElement).toBe(movedFocus ? otherControl : newEditor));
  });

  it('settles accepted layout when clear and queued restore leave hasContent true in one batch', async () => {
    const originalClear = promptDraftStore.clearIfSnapshot.bind(promptDraftStore);
    vi.spyOn(promptDraftStore, 'clearIfSnapshot').mockImplementation((sessionId, snapshot) => {
      const cleared = originalClear(sessionId, snapshot);
      if (cleared) expect(promptDraftStore.restoreIfEmpty(sessionId, textPrompt('下一条恢复的输入'))).toBe(true);
      return cleared;
    });
    const view = render(<WorkbenchView {...props({ onSend: vi.fn(acceptPrompt) })} />);
    act(() => promptDraftStore.restoreIfEmpty('session-one', textPrompt('原来的多行输入')));
    const editor = view.container.querySelector('.composer-editor') as HTMLElement;
    editor.getBoundingClientRect = () => new DOMRect(0, 0, 720,
      promptDraftStore.summary('session-one').text === '原来的多行输入' ? 140 : 52);
    const animate = vi.fn(() => ({cancel:vi.fn()}) as unknown as Animation);
    editor.animate = animate;
    act(() => screen.getByLabelText('发送给 Pulsara').focus());
    fireEvent.keyDown(screen.getByLabelText('发送给 Pulsara'), {key:'Enter'});
    await waitFor(() => expect(animate).toHaveBeenCalledExactlyOnceWith([
      {height:'140px',overflow:'hidden'}, {height:'52px',overflow:'hidden'},
    ], {duration:240,easing:'cubic-bezier(.2, .7, .2, 1)'}));
    expect(promptDraftStore.summary('session-one').hasContent).toBe(true);
    expect(screen.getByLabelText('发送给 Pulsara').textContent).toBe('下一条恢复的输入');
    await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText('发送给 Pulsara')));
  });

  it.each([false, true])('does not replay an accepted layout after switching away and back (late acceptance: %s)', async late => {
    const { onSend, settle } = deferredPrompt();
    const shared = props({ onSend });
    const second = {...shared,session:{...shared.session,id:'session-two',title:'另一个会话'}};
    const view = render(<WorkbenchView {...shared} />);
    act(() => promptDraftStore.restoreIfEmpty('session-one', textPrompt('原来的多行输入')));
    const wrapper = view.container.querySelector('.composer-editor') as HTMLElement;
    wrapper.getBoundingClientRect = () => new DOMRect(0,0,720,
      promptDraftStore.summary('session-one').hasContent ? 140 : 52);
    const animate = vi.fn(() => ({cancel:vi.fn()}) as unknown as Animation);
    wrapper.animate = animate;
    const focus = vi.spyOn(promptDraftStore,'focus');
    act(() => screen.getByLabelText('发送给 Pulsara').focus());
    fireEvent.keyDown(screen.getByLabelText('发送给 Pulsara'),{key:'Enter'});
    await waitFor(() => expect(shared.onSend).toHaveBeenCalledOnce());
    if (late) {
      view.rerender(<WorkbenchView {...second} />);
      act(() => screen.getByLabelText('发送给 Pulsara').focus());
    }
    await act(async () => settle(true));
    if (late) {
      expect(focus).not.toHaveBeenCalled();
      expect(animate).not.toHaveBeenCalled();
    } else {
      await waitFor(() => expect(focus).toHaveBeenCalledOnce());
      expect(animate).toHaveBeenCalledOnce();
      view.rerender(<WorkbenchView {...second} />);
    }
    focus.mockClear(); animate.mockClear();
    view.rerender(<WorkbenchView {...shared} />);
    expect(promptDraftStore.summary('session-one').hasContent).toBe(false);
    expect(focus).not.toHaveBeenCalled();
    expect(animate).not.toHaveBeenCalled();
  });

  it('places exact duplicate inputs in composer with accessible icon actions and copy first', () => {
    const queuedPrompts = ['one', 'two'].map((id, index) => ({
      queueItemId: id, sourceKind: 'command' as const, commandId: `command-${id}`, sequence: String(index + 1),
      status: 'pending' as const, deliveryMode: 'new-turn' as const,
      content: textPrompt('same\n原文'), permission: 'read-only' as const,
    }));
    const view = render(<WorkbenchView {...props({ queuedPrompts, queuedCount: 2 })} />);
    const queue = screen.getByRole('region', { name: '等待处理的输入' });
    expect(queue.closest('.composer-wrap')).toBeTruthy();
    expect(view.container.querySelector('.thread-scroll .prompt-queue')).toBeNull();
    expect(within(queue).getAllByRole('button', { name: '发送' })).toHaveLength(2);
    expect(within(queue).getAllByRole('button', { name: '编辑' })).toHaveLength(2);
    expect(within(queue).getAllByRole('button', { name: '删除' })).toHaveLength(2);
    expect(queue.querySelectorAll('.composer-queue__actions button svg')).toHaveLength(8);
    expect([...queue.querySelectorAll('.composer-queue__actions')[0].querySelectorAll('button')].map(button => button.getAttribute('aria-label'))).toEqual(['复制', '编辑', '删除', '发送']);
    expect(within(queue).getAllByRole('button', { name: '复制' })).toHaveLength(2);
  });
});

const model = {
  id: 'model-one',
  source: 'models_dev' as const,
  route_id: 'test',
  route_name: 'Test',
  wire_api: 'openai_responses' as const,
  model_id: 'test-model',
  display_name: 'test-model',
  base_url: 'http://localhost',
  status: 'ready' as const,
  authentication: 'none' as const,
  credential_configured: true,
  reasoning: { kind: 'provider_default' as const },
  default_reasoning: null,
};

function props(overrides: Partial<ComponentProps<typeof WorkbenchView>> = {}): ComponentProps<typeof WorkbenchView> {
  return {
    workspace: { id: 'workspace-one', name: 'PR03', path: '/tmp/pr03', kind: 'project' },
    session: {
      id: 'session-one', title: 'PR03 会话', subtitle: '', status: 'running', updatedAt: '刚刚', live: true,
      modelCallBinding: { connection_id: model.id, reasoning: null },
    },
    messages: [],
    activePlanMode: false,
    isRunning: true,
    inspectorOpen: false,
    queuedCount: 0,
    queuedPrompts: [],
    localSubmissions: [],
    queueActions: [],
    onQueueAction: vi.fn(async () => undefined),
    onQueueActionHandled: vi.fn(),
    runtimeStatus: 'online',
    modelConfigurations: [model],
    modelCallBinding: { connection_id: model.id, reasoning: null },
    canControl: true,
    isObserver: false,
    permission: 'read-only',
    skills: [],
    onFork: vi.fn(async () => undefined),
    onReconnect: vi.fn(),
    onTakeControl: vi.fn(),
    onToggleInspector: vi.fn(),
    onOpenModelSettings: vi.fn(),
    onModelCallBindingChange: vi.fn(async () => undefined),
    onSend: vi.fn(acceptPrompt),
    onStop: vi.fn(),
    onCompact: vi.fn(async () => undefined),
    onRenameSession: vi.fn(),
    onReopenRuntime: vi.fn(),
    onCloseSession: vi.fn(),
    runtimeReopenBusy: false,
    onReadInteraction: vi.fn(),
    onResolveInteraction: vi.fn(),
    outputOwnerKey: 'session-one:host-one:entry-result',
    onReadToolOutput: vi.fn(),
    onReadPromptImage: vi.fn(async () => new Uint8Array()),
    promptDraftStore,
    onNotify: vi.fn(),
    onPermissionChange: vi.fn(),
    ...overrides,
  };
}

it('keeps confirmed history readable while the old execution is stopping and offers the native restart action', () => {
  const restartWorkbench = vi.fn(async () => {});
  window.pulsaraDesktop = { restartWorkbench } as unknown as PulsaraDesktop;
  try {
    render(<WorkbenchView {...props({ runtimeClosing: true, historyOnly: true, canControl: false,
      messages: [{ id: 'saved', role: 'assistant', assistantKind: 'terminal', status: 'completed', time: '', body: '已保存的回答' }],
    })} />);
    expect(screen.getByText('已保存的回答')).toBeTruthy();
    expect(screen.queryByLabelText('发送给 Pulsara')).toBeNull();
    expect(screen.getByRole('status', { name: '' }).closest('.readonly-dock')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '在此窗口继续' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '重启工作台' }));
    expect(restartWorkbench).toHaveBeenCalledOnce();
    expect(screen.queryByRole('dialog')).toBeNull();
  } finally { delete window.pulsaraDesktop; }
});

it('reserves the open TODO above tall queues and follows editor growth and viewport changes', async () => {
  let viewportHeight = 800;
  let editorHeight = 86;
  const observers: Array<{ elements: Element[]; resize: () => void }> = [];
  vi.stubGlobal('ResizeObserver', class {
    entry: { elements: Element[]; resize: () => void };
    constructor(resize: () => void) { this.entry = { elements: [], resize }; observers.push(this.entry); }
    observe(element: Element) { this.entry.elements.push(element); }
    disconnect() { this.entry.elements = []; }
    unobserve() {}
  });
  const queueHeight = () => {
    const queue = document.querySelector<HTMLElement>('.composer-queue');
    const maximum = queue?.style.getPropertyValue('--composer-queue-available-height');
    return Math.min(700, maximum ? parseFloat(maximum) : 700);
  };
  const composerHeight = () => queueHeight() + editorHeight + 14 + 3 + 41;
  const composerTop = () => viewportHeight - composerHeight();
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function(this: HTMLElement) {
    return this.classList.contains('workbench') ? viewportHeight : 0;
  });
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function(this: HTMLElement) {
    if (this.classList.contains('composer-wrap')) return composerHeight();
    if (this.classList.contains('composer-queue')) return queueHeight();
    if (this.classList.contains('todo-dock__popover')) return Math.min(180, parseFloat(this.style.maxHeight) || 180);
    return 0;
  });
  vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function(this: HTMLElement) {
    return this.classList.contains('composer-wrap') ? composerTop() : 0;
  });
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function(this: HTMLElement) {
    if (this.classList.contains('composer-wrap')) return new DOMRect(0, composerTop(), 720, composerHeight());
    if (this.classList.contains('todo-dock__trigger')) return new DOMRect(0, composerTop(), 200, 31);
    if (this.classList.contains('todo-dock__popover')) return new DOMRect(0, composerTop() - 9 - this.offsetHeight, 520, this.offsetHeight);
    return new DOMRect();
  });
  const view = render(<WorkbenchView {...props({
    todo: { id: 'todo-queue', items: [{ ordinal: 0, label: '当前步骤', status: 'in-progress' }] },
    queuedCount: 1, queuedPrompts: [{ queueItemId: 'queue', sourceKind: 'command', commandId: 'input', sequence: '1',
      status: 'pending', deliveryMode: 'new-turn', permission: 'read-only', content: textPrompt('很长的输入') }],
  })} />);
  const thread = view.container.querySelector('.thread-scroll') as HTMLDivElement;
  Object.defineProperties(thread, {
    scrollHeight: { configurable: true, value: 1200 },
    clientHeight: { configurable: true, value: 400 },
    scrollTop: { configurable: true, writable: true, value: 0 },
  });
  fireEvent.scroll(thread);
  const queue = view.container.querySelector('.composer-queue') as HTMLElement;
  const latest = await screen.findByRole('button', { name: '回到最新' });
  // 800 - 105 top reserve - (86 + 14 + 3 + 41) composer - (180 + 9 + 12) TODO.
  await waitFor(() => expect(queueHeight()).toBe(350));
  expect(screen.getByRole('region', { name: 'TODO清单' }).style.maxHeight).toBe('180px');
  expect(latest.style.bottom).toBe('695px');
  editorHeight += 120;
  act(() => observers.filter(observer => observer.elements.some(element => element.classList.contains('composer')))
    .forEach(observer => observer.resize()));
  await waitFor(() => expect(queueHeight()).toBe(230));
  expect(screen.getByRole('region', { name: 'TODO清单' }).style.maxHeight).toBe('180px');
  fireEvent.click(screen.getByRole('button', { name: '收起TODO清单' }));
  await waitFor(() => expect(queueHeight()).toBe(431));
  fireEvent.click(screen.getByRole('button', { name: '展开TODO清单' }));
  await waitFor(() => expect(queueHeight()).toBe(230));
  viewportHeight = 700;
  fireEvent(window, new Event('resize'));
  await waitFor(() => expect(queue.style.getPropertyValue('--composer-queue-available-height')).toBe('130px'));
  expect(screen.getByRole('region', { name: 'TODO清单' }).style.maxHeight).toBe('180px');
  expect(latest.style.bottom).toBe('595px');
});

describe('prompt delivery and preparation', () => {
  const submission = {
    sessionId: 'session-one', connectionGeneration: 1, commandId: 'command:start',
    queueItemId: 'queue:start', content: { parts: [{ type: 'text' as const, text: '开始处理这条消息' }] },
    deliveryMode: 'new-turn' as const, permission: 'read-only' as const, displayAsMessage: true,
  };

  it('shows stopped execution while preserving consumed input in the conversation', () => {
    const view = render(<WorkbenchView {...props({ isRunning: false, localSubmissions: [{
      ...submission, status: 'consumed',
      outcomeCode: 'HOST_TAKEOVER',
      execution: { status: 'stopped', terminal_reason: 'HOST_TAKEOVER' },
    }] })} />);
    const stopped = view.container.querySelector('[data-pending-message] [role="status"]')!.textContent;
    expect(screen.getByText('开始处理这条消息')).toBeTruthy();
    expect(view.container.querySelector('[data-pending-message]')?.getAttribute('aria-busy')).toBe('false');
    expect(screen.queryByLabelText('Pulsara 处理状态')).toBeNull();
    view.rerender(<WorkbenchView {...props({ isRunning:false, localSubmissions:[{ ...submission, status:'consumed' }] })} />);
    expect(view.container.querySelector('[data-pending-message] [role="status"]')!.textContent).not.toBe(stopped);
  });

  it('separates confirmed delivery from preparation, then replaces the placeholder with real activity', () => {
    const view = render(<WorkbenchView {...props({ isRunning: false, localSubmissions: [{ ...submission, status: 'sending' }] })} />);
    const sending = view.container.querySelector('[data-pending-message] [role="status"]')!.textContent;
    expect(view.container.querySelector('[data-pending-message]')?.getAttribute('aria-busy')).toBe('true');
    expect(screen.queryByLabelText('Pulsara 处理状态')).toBeNull();
    view.rerender(<WorkbenchView {...props({ isRunning: false, localSubmissions: [{ ...submission, status: 'synchronizing' }] })} />);
    expect(view.container.querySelector('.user-turn [role="status"]')!.textContent).not.toBe(sending);
    const preparing = within(screen.getByLabelText('Pulsara 处理状态')).getByRole('status').textContent;
    const user = { id: 'entry:start', role: 'user' as const, turnId: 'turn:start', body: '开始处理这条消息', time: '12:00' };
    view.rerender(<WorkbenchView {...props({ activeTurnId: 'turn:start', messages: [user] })} />);
    expect(screen.getAllByText('开始处理这条消息')).toHaveLength(1);
    expect(within(screen.getByLabelText('Pulsara 处理状态')).getByRole('status').textContent).not.toBe(preparing);
    expect(view.container.querySelector('[data-pending-message]')).toBeNull();
    view.rerender(<WorkbenchView {...props({ activeTurnId: 'turn:start', messages: [user,
      { id: 'live:start', role: 'assistant', turnId: 'turn:start', body: '收到', time: '', status: 'running' },
    ] })} />);
    expect(screen.queryByLabelText('Pulsara 处理状态')).toBeNull();
    expect(screen.getByText('收到')).toBeTruthy();
  });

  it.each([0, 1, 4])('keeps known input layout through canonical hydration after %i replies', priorReplies => {
    const previous = Array.from({ length: priorReplies }, (_, index) => ({
      id: `answer:${index}`, turnId: `previous:${index}`, role: 'assistant' as const,
      assistantKind: 'terminal' as const, rootFinal: true, body: '之前的回复', time: '12:00',
      historyContextState: 'ready' as const, historyWindowId: 'tail',
    }));
    const localSubmissions = [{ ...submission, status: 'queued' as const }];
    const base = props({ messages: previous, isRunning: false, localSubmissions });
    const view = render(<WorkbenchView {...base} />);
    const waiting = screen.getByLabelText('Pulsara 处理状态');
    const user = { id: 'entry:start', turnId: 'turn:start', role: 'user' as const,
      userKind: 'prompt' as const, body: '', time: '12:01', historyWindowId: 'tail',
      inputSource: { identityKind: 'queue', sourceKind: 'command', commandId: submission.commandId, queueItemId: submission.queueItemId, deliveryMode: 'new-turn' as const },
      pendingContent: submission.content };
    for (const phase of ['context', 'unloaded', 'loading', 'ready'] as const) {
      const contextState = phase === 'context' ? 'loading' as const : 'ready' as const;
      const history = { hasOlder: false, loading: false, windows: [{
        id: 'tail', hasOlder: false, hasNewer: false, loading: false, contextState,
        entryIds: [...previous.map(message => message.id), user.id],
      }] };
      view.rerender(<WorkbenchView {...base} isRunning activeTurnId="turn:start" history={history}
        messages={[...previous, { ...user, historyContextState: contextState,
          contentState: phase === 'context' ? 'unloaded' : phase,
          promptContent: phase === 'ready' ? submission.content : undefined }]} />);
      expect(screen.getByLabelText('Pulsara 处理状态')).toBe(waiting);
      expect(screen.getAllByText('开始处理这条消息')).toHaveLength(1);
      expect(view.container.querySelector('.history-boundary, .history-content-status')).toBeNull();
      expect(view.container.querySelector('[data-source-entry="entry:start"] > .user-turn')).toBeTruthy();
    }
    expect(screen.getByText('12:01')).toBeTruthy();
    expect(document.querySelector('[data-source-entry] .message-foot [role="status"]')).toBeNull();
  });

  it('retains canonical read errors and retry for locally known input', () => {
    const read = vi.fn(async () => {});
    const base = props({ isRunning: true, activeTurnId: 'turn:start', onHydrateEntries: read });
    const user = { id: 'entry:start', turnId: 'turn:start', role: 'user' as const, body: '', time: '',
      pendingContent: submission.content, historyContextState: 'ready' as const,
      contentState: 'error' as const, contentError: '正文读取失败' };
    const view = render(<WorkbenchView {...base} messages={[user]} />);
    expect(screen.getByText('开始处理这条消息')).toBeTruthy();
    expect(screen.getByText('正文读取失败')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '重试正文' }));
    expect(read).toHaveBeenCalledWith(['entry:start'], false);
    view.rerender(<WorkbenchView {...base} messages={[{ ...user, contentState: 'unloaded', historyContextState: 'error' }]} />);
    expect(view.container.querySelector('[data-source-entry="entry:start"] > [role="status"]')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '重试正文' })).toBeNull();
  });

  it('still shows tail loading for an input whose content is not locally known', () => {
    const history = { hasOlder: false, loading: false, windows: [{
      id: 'tail', hasOlder: false, hasNewer: false, loading: false,
      contextState: 'loading' as const, entryIds: ['other-input'],
    }] };
    render(<WorkbenchView {...props({ isRunning: true, activeTurnId: 'other-turn', history,
      localSubmissions: [{ ...submission, status: 'queued' }],
      messages: [{ id: 'other-input', turnId: 'other-turn', role: 'user', body: '', time: '',
        historyWindowId: 'tail', historyContextState: 'loading', contentState: 'unloaded',
        inputSource: { identityKind: 'queue', sourceKind: 'command', commandId: 'other-command', queueItemId: 'other-queue', deliveryMode: 'new-turn' } }],
    })} />);
    expect(document.querySelector('.history-boundary [role="status"]')).toBeTruthy();
    expect(screen.getAllByText('开始处理这条消息')).toHaveLength(1);
    expect(document.querySelector('[data-source-entry] .message-foot [role="status"]')).toBeNull();
  });

  it.each(['unknown', 'rejected', 'cancelled'] as const)('does not imply preparation for %s delivery', status => {
    render(<WorkbenchView {...props({ isRunning: false, localSubmissions: [{ ...submission, status }] })} />);
    expect(document.querySelector('[data-pending-message][aria-busy="true"]')).toBeNull();
    expect(screen.queryByLabelText('Pulsara 处理状态')).toBeNull();
  });

  it('does not start another assistant for queued or disconnected submissions', () => {
    const localSubmissions = [{ ...submission, status: 'queued' as const }];
    const view = render(<WorkbenchView {...props({ localSubmissions })} />);
    expect(screen.queryByLabelText('Pulsara 处理状态')).toBeNull();
    view.rerender(<WorkbenchView {...props({ isRunning: false, runtimeStatus: 'reconnecting', localSubmissions })} />);
    expect(screen.queryByLabelText('Pulsara 处理状态')).toBeNull();
  });
});

describe('current-session runtime actions', () => {
  it('opens rename from the header menu and closes the menu', () => {
    const onRenameSession = vi.fn();
    render(<WorkbenchView {...props({ onRenameSession })} />);
    const trigger = screen.getByRole('button', { name: '更多会话操作' });
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole('button', { name: '重命名' }));
    expect(onRenameSession).toHaveBeenCalledOnce();
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
  });

  it('keeps compaction and runtime reopen inside the session actions menu', () => {
    const onReopenRuntime = vi.fn();
    render(<WorkbenchView {...props({ onReopenRuntime })} />);
    const trigger = screen.getByRole('button', { name: '更多会话操作' });
    expect(screen.queryByRole('button', { name: '压缩上下文' })).toBeNull();
    expect(screen.queryByRole('button', { name: '重新加载会话' })).toBeNull();

    fireEvent.click(trigger);
    expect(screen.getByRole('button', { name: '压缩上下文' })).toBeTruthy();
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    fireEvent.click(screen.getByRole('button', { name: /重新加载会话/ }));
    expect(onReopenRuntime).toHaveBeenCalledOnce();
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
  });

  it('closes the runtime menu on Escape or outside click and disables it while reopening', () => {
    const view = render(<WorkbenchView {...props()} />);
    const trigger = screen.getByRole('button', { name: '更多会话操作' }) as HTMLButtonElement;
    fireEvent.click(trigger);
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(trigger);

    fireEvent.click(trigger);
    fireEvent.pointerDown(document.body);
    expect(trigger.getAttribute('aria-expanded')).toBe('false');

    view.rerender(<WorkbenchView {...props({ runtimeReopenBusy: true })} />);
    expect(trigger.disabled).toBe(true);
  });
});

describe('empty session welcome composer', () => {
  it.each(['wheel', 'scrollbar', 'keyboard'] as const)('never offers latest on welcome after %s input, but keeps it available once messages exist', method => {
    const input = props({ isRunning: false });
    const view = render(<WorkbenchView {...input} />);
    const thread = view.container.querySelector('.thread-scroll') as HTMLElement;
    Object.defineProperties(thread, {
      scrollHeight: { configurable: true, value: 1200 },
      clientHeight: { configurable: true, value: 400 },
      scrollTop: { configurable: true, writable: true, value: 0 },
    });
    if (method === 'wheel') fireEvent.wheel(thread, { deltaY: -1 });
    else if (method === 'scrollbar') fireEvent.pointerDown(thread);
    else fireEvent.keyDown(thread, { key: 'PageUp' });
    fireEvent.scroll(thread);
    expect(view.container.querySelector('.is-welcome')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
    view.rerender(<WorkbenchView {...input} messages={[{ id: 'first-message', role: 'user', body: '已发送的消息', time: '现在' }]} />);
    expect(view.container.querySelector('.is-welcome')).toBeNull();
    expect(screen.getByRole('button', { name: '回到最新' })).toBeTruthy();
  });

  it('disables compaction for an empty session even with an unsent draft, but allows existing context', () => {
    const input = props({ isRunning: false });
    const view = render(<WorkbenchView {...input} />);
    fireEvent.click(screen.getByRole('button', { name: '更多会话操作' }));
    const compact = () => screen.getByRole('button', { name: '压缩上下文' }) as HTMLButtonElement;
    expect(compact().disabled).toBe(true);
    act(() => promptDraftStore.insertText('session-one', '尚未发送'));
    expect(compact().disabled).toBe(true);
    fireEvent.click(compact());
    expect(input.onCompact).not.toHaveBeenCalled();
    view.rerender(<WorkbenchView {...input} messages={[{ id: 'user-one', role: 'user', body: '已发送', time: '现在' }]} />);
    expect(compact().disabled).toBe(false);
    view.rerender(<WorkbenchView {...input} initialContextBase={{ base_kind: 'SNAPSHOT', display_after_entry_sequence: 0 }} />);
    expect(compact().disabled).toBe(false);
    view.rerender(<WorkbenchView {...input} isRunning />);
    expect(compact().disabled).toBe(false);
    view.rerender(<WorkbenchView {...input} isRunning runtimeStatus="offline" />);
    expect(compact().disabled).toBe(true);
  });

  it('keeps the same focused editor when the first send leaves welcome, and retains a rejected draft', async () => {
    const { onSend, settle } = deferredPrompt();
    const view = render(<WorkbenchView {...props({ isRunning: false, onSend,
      initialContextBase: { base_kind: 'FULL_HISTORY', display_after_entry_sequence: 0 },
    })} />);
    expect(screen.getByRole('heading', { name: isWelcomeHeading })).toBeTruthy();
    const wrap = view.container.querySelector('.composer-wrap') as HTMLElement;
    wrap.getBoundingClientRect = () => new DOMRect(0,
      view.container.querySelector('.is-welcome') ? 280 : 650, 720, 70);
    Object.defineProperty(wrap, 'offsetTop', { configurable: true,
      get: () => view.container.querySelector('.is-welcome') ? 280 : 650 });
    Object.defineProperty(view.container.querySelector('.workbench'), 'clientHeight', { configurable: true, value: 800 });
    const animate = vi.fn(() => ({ cancel: vi.fn() }) as unknown as Animation);
    wrap.animate = animate;
    act(() => promptDraftStore.insertText('session-one', '从这里开始'));
    const thread = view.container.querySelector('.thread-scroll') as HTMLElement;
    Object.defineProperties(thread, {
      scrollHeight: { configurable: true, value: 1200 },
      clientHeight: { configurable: true, value: 400 },
      scrollTop: { configurable: true, writable: true, value: 0 },
    });
    fireEvent.scroll(thread);
    expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
    const editor = screen.getByLabelText('发送给 Pulsara');
    act(() => editor.focus());
    expect(document.activeElement).toBe(editor);
    fireEvent.keyDown(editor, { key: 'Enter' });
    await waitFor(() => expect(onSend).toHaveBeenCalledOnce());
    expect(screen.getByLabelText('发送给 Pulsara')).toBe(editor);
    expect(editor.contains(document.activeElement)).toBe(true);
    expect(view.container.querySelector('.is-welcome')).toBeNull();
    // The composer moved without resizing; the old welcome offset must not linger.
    const latest = await screen.findByRole('button', { name: '回到最新' });
    await waitFor(() => expect(latest.style.bottom).toBe('162px'));
    expect(screen.queryByRole('heading', { name: isWelcomeHeading })).toBeNull();
    expect(animate).toHaveBeenCalledWith([
      { transform: 'translateY(-370px)' }, { transform: 'translateY(0)' },
    ], expect.objectContaining({ duration: 560 }));
    await act(async () => settle(false));
    expect(promptDraftStore.summary('session-one').text).toBe('从这里开始');
  });

  it('offers model and permission directly in welcome and guides missing model selection', () => {
    const view = render(<WorkbenchView {...props({ isRunning: false })} />);
    expect(screen.getByRole('button', { name: 'test-model' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '只读' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '输入选项' })).toBeNull();
    view.rerender(<WorkbenchView {...props({ isRunning: false, modelCallBinding: null })} />);
    const model = screen.getByRole('button', { name: /选择模型/ });
    expect(model.classList.contains('needs-selection')).toBe(true);
    expect(view.container.querySelector('.composer-note')).toBeNull();
    fireEvent.click(model);
    expect(model.classList.contains('needs-selection')).toBe(false);
    expect(model.getAttribute('aria-expanded')).toBe('true');
    view.rerender(<WorkbenchView {...props({ isRunning: false })} />);
    expect(view.container.querySelector('.needs-selection')).toBeNull();
  });

  it.each(['click', 'enter'])('opens model selection instead of submitting an unconfigured draft via %s', async (method) => {
    const input = props({ isRunning: false, modelCallBinding: null });
    render(<WorkbenchView {...input} />);
    act(() => promptDraftStore.insertText('session-one', '先选择模型'));
    const send = screen.getByRole('button', { name: '发送' }) as HTMLButtonElement;
    expect(send.disabled).toBe(false);
    if (method === 'click') fireEvent.click(send);
    else fireEvent.keyDown(screen.getByLabelText('发送给 Pulsara'), { key: 'Enter' });
    expect(screen.getByRole('button', { name: /选择模型/ }).getAttribute('aria-expanded')).toBe('true');
    expect(screen.getByRole('heading', { name: isWelcomeHeading })).toBeTruthy();
    expect(promptDraftStore.summary('session-one').text).toBe('先选择模型');
    expect(input.onSend).not.toHaveBeenCalled();
    expect(input.onNotify).not.toHaveBeenCalled();
  });

  it('uses welcome only for empty sessions, not running or inherited conversations', () => {
    const view = render(<WorkbenchView {...props({ isRunning: false })} />);
    expect(view.container.querySelector('.is-welcome')).toBeTruthy();
    view.rerender(<WorkbenchView {...props()} />);
    expect(view.container.querySelector('.is-welcome')).toBeNull();
    view.rerender(<WorkbenchView {...props({ isRunning: false,
      initialContextBase: { base_kind: 'SNAPSHOT', display_after_entry_sequence: 0 },
    })} />);
    expect(view.container.querySelector('.is-welcome')).toBeNull();
  });
});

describe('WorkbenchView controls and tool results', () => {
  it.each([true, false])('shows the pending model and preserves the draft while saving (accepted: %s)', async (accepted) => {
    const nextModel = { ...model, id: 'model-two', display_name: 'next-model' };
    const binding = { connection_id: nextModel.id, reasoning: null };
    let finish!: () => void;
    let fail!: (error: Error) => void;
    const onModelCallBindingChange = vi.fn(() => new Promise<void>((resolve, reject) => {
      finish = resolve;
      fail = reject;
    }));
    const input = props({ isRunning: false, modelConfigurations: [model, nextModel], onModelCallBindingChange });
    const view = render(<WorkbenchView {...input} />);
    act(() => promptDraftStore.insertText('session-one', '正在编辑'));
    fireEvent.click(screen.getByRole('button', { name: 'test-model' }));
    fireEvent.click(screen.getByRole('button', { name: /Test · next-model/ }));

    const pending = screen.getByRole('button', { name: '正在保存模型配置：next-model' }) as HTMLButtonElement;
    expect(pending.getAttribute('aria-expanded')).toBe('false');
    expect(pending.getAttribute('aria-busy')).toBe('true');
    expect(pending.disabled).toBe(true);
    expect(screen.queryByRole('button', { name: /Test · next-model/ })).toBeNull();
    expect(onModelCallBindingChange).toHaveBeenCalledExactlyOnceWith(binding);

    const editor = screen.getByLabelText('发送给 Pulsara');
    const send = screen.getByRole('button', { name: '发送' }) as HTMLButtonElement;
    expect(editor.getAttribute('contenteditable')).toBe('true');
    act(() => promptDraftStore.insertText('session-one', '中的草稿'));
    expect(send.disabled).toBe(true);
    fireEvent.click(send);
    await act(async () => { fireEvent.keyDown(editor, { key: 'Enter' }); });
    expect(input.onSend).not.toHaveBeenCalled();

    await act(async () => {
      if (accepted) {
        view.rerender(<WorkbenchView {...input} modelCallBinding={binding} />);
        finish();
      } else {
        fail(new Error('配置无法保存'));
      }
    });
    expect(screen.getByRole('button', { name: accepted ? 'next-model' : 'test-model' }).getAttribute('aria-busy')).toBeNull();
    expect(send.disabled).toBe(false);
    expect(promptDraftStore.summary('session-one').text).toBe('正在编辑中的草稿');
    if (accepted) expect(input.onNotify).not.toHaveBeenCalled();
    else expect(input.onNotify).toHaveBeenCalledWith(expect.any(String), '配置无法保存');
  });

  it('positions latest above the composer, TODO and queue independently of welcome animation', async () => {
    let composerTop = 650;
    const visualOffset = -300;
    const offsetTop = vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function(this: HTMLElement) {
      return this.classList.contains('composer-wrap') ? composerTop : 0;
    });
    const clientHeight = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function(this: HTMLElement) {
      return this.classList.contains('workbench') ? 800 : 0;
    });
    const rect = (top: number, height: number): DOMRect => ({
      x: 0, y: top, top, bottom: top + height, left: 0, right: 800,
      width: 800, height, toJSON: () => ({}),
    });
    const geometry = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function box(this: HTMLElement) {
        if (this.classList.contains('workbench')) return rect(0, 800);
        if (this.classList.contains('composer-wrap')) return rect(composerTop + visualOffset, 800 - composerTop);
        if (this.classList.contains('todo-dock__trigger')) return rect(composerTop + visualOffset, 31);
        if (this.classList.contains('todo-dock__popover')) return rect(composerTop + visualOffset - 180, 164);
        return rect(0, 0);
      });
    try {
      const view = render(<WorkbenchView {...props({
        todo: {
          id: 'todo-one',
          items: [{ ordinal: 0, label: '验证输入框高度', status: 'in-progress' }],
        },
      })} />);
      const composer = screen.getByLabelText('发送给 Pulsara');
      const thread = view.container.querySelector('.thread-scroll') as HTMLDivElement;
      Object.defineProperties(thread, {
        scrollHeight: { configurable: true, value: 1200 },
        clientHeight: { configurable: true, value: 400 },
        scrollTop: { configurable: true, writable: true, value: 0 },
      });
      fireEvent.scroll(thread);

      act(() => promptDraftStore.insertText('session-one', '第一行\n第二行'));
      expect(composer.classList.contains('composer-prosemirror')).toBe(true);
      const todo = screen.getByRole('button', { name: '收起TODO清单' });
      expect(todo.closest('.composer-frame')).toBe(composer.closest('.composer-frame'));
      const latest = await screen.findByRole('button', { name: '回到最新' });
      await waitFor(() => expect(latest.style.bottom).toBe('342px'));

      fireEvent.click(todo);
      await waitFor(() => expect(latest.style.bottom).toBe('162px'));
      // Multiline draft growth changes the actual composer layout.
      composerTop = 530;
      fireEvent(window, new Event('resize'));
      await waitFor(() => expect(latest.style.bottom).toBe('282px'));
      view.rerender(<WorkbenchView {...props()} />);
      await waitFor(() => expect(latest.style.bottom).toBe('282px'));
      // Queue cards are inside the same composer wrapper and move its top.
      composerTop = 430;
      view.rerender(<WorkbenchView {...props({ queuedCount: 1, queuedPrompts: [{
        queueItemId: 'queued-one', sourceKind: 'command', commandId: 'queued-command', sequence: '1',
        status: 'pending', deliveryMode: 'new-turn', content: textPrompt('下一轮'), permission: 'read-only',
      }] })} />);
      await waitFor(() => expect(latest.style.bottom).toBe('382px'));
      composerTop = 720;
      view.rerender(<WorkbenchView {...props({ isObserver: true, canControl: false })} />);
      await waitFor(() => expect(latest.style.bottom).toBe('92px'));
    } finally {
      geometry.mockRestore();
      offsetTop.mockRestore();
      clientHeight.mockRestore();
    }
  });

  it('labels STOP narrowly and preserves the existing producer/observer split', () => {
    const stop = vi.fn(), onQueueAction = vi.fn();
    const view = render(<WorkbenchView {...props({ onStop: stop, onQueueAction })} />);
    const button = screen.getByRole('button', { name: '停止本轮运行' });
    fireEvent.click(button);
    expect(stop).toHaveBeenCalledTimes(1);
    expect(onQueueAction).not.toHaveBeenCalled();

    view.rerender(<WorkbenchView {...props({ isObserver: true, canControl: false, onStop: stop })} />);
    expect(screen.queryByRole('button', { name: '停止本轮运行' })).toBeNull();
    expect(screen.queryByLabelText('发送给 Pulsara')).toBeNull();
    expect(view.container.querySelector('.observer-dock--observer')).toBeTruthy();
  });

  it('streams exact terminal text and uses the final saved typed process value', () => {
    const terminalTrace = (resultText: string, status: 'running' | 'completed', resultState?: string, businessValue?: ToolBusinessValue) => ({
      id: 'terminal-stream', kind: 'terminal' as const, toolName: 'exec_process', title: '运行命令',
      subtitle: 'printf', status, command: 'printf output', resultText, resultState, businessValue,
    });
    const viewProps = (trace: ReturnType<typeof terminalTrace>) => props({
      isRunning: true,
      messages: [{
        id: 'assistant-terminal-stream', role: 'assistant' as const, time: '现在', body: '',
        status: 'running' as const, traces: [trace],
      }],
    });
    const display = (trace: ReturnType<typeof terminalTrace>) => (
      <ToolResultDisplayContext.Provider value={{ showBuiltinToolResults: false, onChange: () => {} }}>
        <WorkbenchView {...viewProps(trace)} />
      </ToolResultDisplayContext.Provider>
    );

    const view = render(display(terminalTrace('first', 'running')));
    fireEvent.click(screen.getByRole('button', { name: '展开工具详情：exec_process' }));
    expect(screen.getByRole('region', { name: '命令输出' }).textContent).toContain('first');
    expect(screen.getByLabelText('命令仍在执行')).toBeTruthy();

    view.rerender(display(terminalTrace('first\nsecond', 'running')));
    const stream = screen.getByRole('region', { name: '命令输出' });
    expect(stream.textContent).toContain('first\nsecond');
    const scrollingOutput = stream.querySelector('pre')!;
    Object.defineProperties(scrollingOutput, {
      scrollHeight: { configurable: true, value: 1_000 },
      clientHeight: { configurable: true, value: 100 },
    });
    scrollingOutput.scrollTop = 0;
    view.rerender(display(terminalTrace('first\nsecond\nthird', 'running')));
    expect(scrollingOutput.scrollTop).toBe(1_000);

    scrollingOutput.scrollTop = 0;
    fireEvent.scroll(scrollingOutput);
    view.rerender(display(terminalTrace('first\nsecond\nthird\nfourth', 'running')));
    expect(scrollingOutput.scrollTop).toBe(0);

    const jsonPrintedByCommand = '{"exit_code":0,"output":"this is command output"}';
    view.rerender(display(terminalTrace(jsonPrintedByCommand, 'running')));
    expect(screen.getByRole('region', { name: '命令输出' }).textContent).toContain(jsonPrintedByCommand);

    const finalEnvelope = JSON.stringify({
      status: 'success', terminal_process_action: 'start', output: 'first\nsecond', exit_code: 0,
    });
    view.rerender(display(terminalTrace(finalEnvelope, 'completed', 'SUCCESS', {meta:{status:'SUCCESS',process_status:'EXITED',exit_code:0},content:[{type:'text',value:'first\nsecond'}]})));
    const output = screen.getByRole('region', { name: '命令输出' });
    expect(output.textContent).toContain('first\nsecond');
    expect(output.textContent).not.toContain('terminal_process_action');
    expect(screen.queryByLabelText('命令仍在执行')).toBeNull();
    expect(document.querySelector('.terminal-stream__backgrounded')).toBeNull();
    expect(screen.queryByRole('region', { name: '工具展示结果' })).toBeNull();

    const backgroundEnvelope = JSON.stringify({
      status: 'running', terminal_process_action: 'start', output: 'first\nsecond',
      exit_code: -1, yielded_to_background: true,
    });
    view.rerender(display(terminalTrace(backgroundEnvelope, 'completed', 'SUCCESS', {meta:{status:'SUCCESS',process_status:'RUNNING',exit_code:null},content:[{type:'text',value:'first\nsecond'}]})));
    const backgroundNotice = document.querySelector('.terminal-stream__backgrounded em')!;
    expect(backgroundNotice.tagName).toBe('EM');
    expect(backgroundNotice.closest('[aria-label="命令输出"]')).toBeTruthy();
  });

  it('copies the exact complete typed edit diff', () => {
    const raw = '--- a/file\n+++ b/file\n@@ -1 +1 @@\n-old\n+new';
    const writeText = vi.fn(async () => undefined);
    stubClipboard(writeText);
    render(<WorkbenchView {...props({
      isRunning: false,
      messages: [{
        id: 'assistant-one', role: 'assistant', time: '现在', body: '文件已处理。', status: 'completed',
        traces: [{
          id: 'trace-edit', kind: 'edit', toolName: 'edit_file', title: '更新文件', subtitle: '已完成',
          status: 'completed', businessValue:{meta:{status:'SUCCESS'},content:[{type:'text',value:raw}]},
          resultEntryId: 'entry-result',
        }],
      }],
    })} />);
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    fireEvent.click(screen.getByRole('button', { name: '展开工具详情：edit_file' }));
    expect(screen.getByLabelText('文件差异').textContent).toBe(raw);
    fireEvent.click(screen.getByRole('button', {name:'复制文件差异'}));
    expect(writeText).toHaveBeenCalledWith(raw);
  });

  it('does not apply an output page after the whole tool card is collapsed', async () => {
    let resolve!: (page: ToolOutputPage) => void;
    const pending = new Promise<ToolOutputPage>((accept) => { resolve = accept; });
    const readOutput = vi.fn(async () => pending);
    render(<WorkbenchView {...props({
      isRunning: false,
      messages: [{
        id: 'assistant-one', role: 'assistant', time: '现在', body: '完成。', status: 'completed',
        traces: [{
          id: 'trace-tool', kind: 'mcp', toolName: 'call_mcp_tool', title: '未知工具', subtitle: '已完成',
          status: 'completed', resultText: '{"value":true}', resultEntryId: 'entry-result',
          outputBody: { available: true, sourceCoverage: 'COMPLETE', omitted: true },
        }],
      }],
      onReadToolOutput: readOutput,
    })} />);
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    fireEvent.click(screen.getByRole('button', { name: '展开工具详情：call_mcp_tool' }));
    fireEvent.click(screen.getByRole('button', { name: '查看完整输出' }));
    fireEvent.click(screen.getByRole('button', { name: '收起工具详情：call_mcp_tool' }));
    resolve({
      resultEntryId: 'entry-result', text: 'late-output-page', position: { line: 1, charOffset: 0 },

    });
    await Promise.resolve();
    fireEvent.click(screen.getByRole('button', { name: '展开工具详情：call_mcp_tool' }));
    await waitFor(() => expect(readOutput).toHaveBeenCalledTimes(1));
    expect(screen.queryByText('late-output-page')).toBeNull();
  });

  it('shows a large tool image only when expanded, without Figure links or raw details', () => {
    const readImage = vi.fn(async () => new Uint8Array([1, 2, 3]));
    render(<WorkbenchView {...props({
      isRunning: false,
      onReadPromptImage: readImage,
      messages: [{
        id: 'assistant-image', role: 'assistant', time: '现在', body: '', status: 'completed',
        traces: [{
          id: 'trace-image', kind: 'read', toolName: 'view_image', title: '读取图片',
          subtitle: '已完成', status: 'completed', resultText: '{"status":"image_attached"}',
          resultEntryId: 'entry-image', resultContent: { parts: [{
            type: 'image', source: 'canonical', digest: `sha256:${'a'.repeat(64)}`,
            encodedBytes: 3, mediaType: 'image/png', width: 12, height: 8,
            refOrdinal: 0, owner: { kind: 'entry', entryId: 'entry-image' },
          }] },
        }],
      }],
    })} />);

    expect(screen.queryByRole('region', { name: '工具读取的图片' })).toBeNull();
    expect(readImage).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    fireEvent.click(screen.getByRole('button', { name: '展开工具详情：view_image' }));
    expect(screen.getByRole('region', { name: '工具读取的图片' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '放大图片' }).className).toBe('tool-image-preview');
    expect(screen.queryByText(/Figure/)).toBeNull();
    expect(screen.queryByRole('region', { name: '工具展示结果' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '收起工具详情：view_image' }));
    expect(screen.queryByRole('region', { name: '工具读取的图片' })).toBeNull();
  });
});

describe('completed reply process disclosure', () => {
  it('keeps imported final replies visible without granting extra fork actions', () => {
    const { container } = render(<ConversationMessages canFork={true}
      messages={[
        { id: 'user-one', turnId: 'history-one', role: 'user', userKind: 'prompt', time: '09:37', body: 'hello?' },
        { id: 'tool-one', turnId: 'history-one', role: 'assistant', assistantKind: 'tool-request', time: '09:37', body: '', status: 'completed',
          traces: [{ id: 'read-one', kind: 'read', toolName: 'read_file', title: '读取文件', subtitle: '已完成', status: 'completed' }] },
        { id: 'final-one', turnId: 'history-one', role: 'assistant', assistantKind: 'terminal', entryOwnerKind: 'IMPORTED_HISTORY',
          rootFinal: true, forkEligible: false, time: '09:37', body: '历史最终回复', status: 'completed' },
        { id: 'user-two', turnId: 'history-two', role: 'user', userKind: 'prompt', time: '09:38', body: '继续' },
        { id: 'tool-two', turnId: 'history-two', role: 'assistant', assistantKind: 'tool-request', time: '09:38', body: '', status: 'completed',
          traces: [{ id: 'read-two', kind: 'read', toolName: 'read_file', title: '读取文件', subtitle: '已完成', status: 'completed' }] },
        { id: 'final-two', turnId: 'history-two', role: 'assistant', assistantKind: 'terminal', entryOwnerKind: 'IMPORTED_HISTORY',
          rootFinal: true, forkEligible: true, time: '09:38', body: '分叉锚点回复', status: 'completed' },
      ]}
      outputOwnerKey="fork-session" onReadToolOutput={vi.fn()} onNotify={vi.fn()}
    />);

    expect(screen.getAllByRole('button', { name: '展开处理过程' })).toHaveLength(2);
    expect(screen.queryByText('中间过程')).toBeNull();
    expect(screen.getByText('历史最终回复').closest('.conversation-run__step')).toBeNull();
    expect(screen.getByText('分叉锚点回复').closest('.conversation-run__step')).toBeNull();
    expect(container.querySelectorAll('.conversation-run__step')).toHaveLength(0);
    expect(container.querySelectorAll('.trace-card')).toHaveLength(0);
    expect(screen.getAllByRole('button', { name: '复制回复' })).toHaveLength(2);
    expect(screen.getAllByRole('button', { name: '从此处分叉' })).toHaveLength(1);
  });

  const progress = {
    id: 'progress', turnId: 'turn-one', entrySequence: 2, role: 'assistant' as const,
    assistantKind: 'tool-request' as const, time: '13:01', body: '先检查原始资料。',
    forkEligible: false, status: 'completed' as const,
    traces: [{ id: 'read-one', kind: 'terminal' as const, title: '读取文件', toolName: 'read_file', status: 'completed' as const, subtitle: '已读取', resultText: '文件内容'  }],
  };
  const steer = {
    id: 'steer', turnId: 'turn-one', entrySequence: 3, role: 'user' as const,
    userKind: 'steer' as const, time: '13:02', body: '请保留原来的配色。',
  };
  const final = {
    id: 'final', turnId: 'turn-one', entrySequence: 4, role: 'assistant' as const,
    assistantKind: 'terminal' as const, time: '13:03', body: '已完成，并保留原来的配色。',
    rootFinal: true, forkEligible: true, status: 'completed' as const,
  };
  // Collapsed processes must unmount their complex bodies, not merely hide them.
  const hiddenProgress = () => screen.queryByText(progress.body) === null;

  it('keeps one executing heading across live reasoning and committed tool cycles', () => {
    const committed = { ...progress, historyGroupId: 'root-process', historyWindowId: 'tail',
      entryOwnerKind: 'EXECUTED_TURN' as const };
    const draft = (id: string) => ({ id, turnId: 'turn-one', role: 'assistant' as const,
      assistantKind: 'live' as const, time: '', body: '', status: 'running' as const,
      reasoning: [{ id: `${id}-reason`, kind: 'full' as const, body: `思考 ${id}`, active: true }] });
    const base = { activeTurnId: 'turn-one', isRunning: true,
      outputOwnerKey: 'session-one', onReadToolOutput: vi.fn(), onNotify: vi.fn(),
      history: { hasOlder: false, loading: false, windows: [{ id: 'tail',
        firstEntryId: 'progress', lastEntryId: 'progress', hasOlder: false, hasNewer: false, loading: false }] } };
    const view = render(<ConversationMessages {...base} messages={[committed, draft('thinking-one')]} />);
    const heading = view.container.querySelector('.assistant-heading');
    const check = () => {
      expect(view.container.querySelectorAll('.assistant-heading')).toHaveLength(1);
      expect(view.container.querySelector('.assistant-heading')).toBe(heading);
      expect(heading?.querySelector('.thinking-label')).toBeTruthy();
      expect(view.container.querySelectorAll('.conversation-run')).toHaveLength(1);
    };
    check();
    const tool = { ...committed, id: 'next-tool', body: '', traces: [{ ...progress.traces[0], id: 'read-two' }] };
    view.rerender(<ConversationMessages {...base} messages={[committed, tool]} />);
    check();
    view.rerender(<ConversationMessages {...base} messages={[committed, tool, draft('thinking-two')]} />);
    check();
    expect(screen.getByText('思考 thinking-two')).toBeTruthy();
    view.rerender(<ConversationMessages {...base} isRunning={false} messages={[committed, tool,
      { ...final, historyGroupId: 'root-process', historyWindowId: 'tail' }]} />);
    expect(view.container.querySelectorAll('.assistant-heading')).toHaveLength(1);
    expect(document.querySelector('.assistant-heading--run-start .thinking-label')).toBeNull();
    expect(screen.getByText(final.body)).toBeTruthy();
  });

  it('removes a split executing process when a new reading window installs the completed turn', () => {
    const committed = { ...progress, historyGroupId: 'root-process', historyWindowId: 'running-band',
      historyContextState: 'ready' as const, entryOwnerKind: 'EXECUTED_TURN' as const,
      reasoning: [{ id: 'first-reasoning', kind: 'full' as const, body: '思考预览\n\n思考详情' }] };
    const unsettled = { ...committed, id: 'unsettled', body: '下一步进展', traces: undefined, reasoning: undefined,
      historyContextState: 'loading' as const };
    const live: Message = { id: 'live-draft', turnId: progress.turnId, role: 'assistant', assistantKind: 'live',
      status: 'running', time: '', body: '', reasoning: [{ id: 'live-reasoning', kind: 'full', body: '实时思考', active: true }] };
    const history = (id: string) => ({ hasOlder: true, loading: false, windows: [{ id, hasOlder: true, hasNewer: false, loading: false }] });
    const base = props({ activeTurnId: progress.turnId, history: history('running-band'), messages: [committed, unsettled, live] });
    const view = render(<WorkbenchView {...base} />);
    const running = view.container.querySelectorAll('.conversation-run');
    expect(running).toHaveLength(2);

    view.rerender(<WorkbenchView {...base} activeTurnId={undefined} isRunning={false} history={history('completed-band')}
      messages={[committed, unsettled, final].map(message => ({ ...message,
        historyGroupId: 'root-process', historyWindowId: 'completed-band', historyContextState: 'ready',
      }))} />);

    const pager = screen.getByRole('region', { name: '较早记录' });
    const run = view.container.querySelector('.conversation-run')!;
    expect(pager.nextElementSibling).toBe(run);
    expect(view.container.querySelectorAll('.conversation-run')).toHaveLength(1);
    expect(run).toBe(running[0]);
    expect(document.querySelector('.assistant-heading--run-start .thinking-label')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    fireEvent.click(screen.getByRole('button', { name: '展开思考' }));
    fireEvent.click(screen.getByRole('button', { name: '展开工具详情：read_file' }));
    expect(screen.getByText('思考详情')).toBeTruthy();
    expect(screen.getByText('文件内容')).toBeTruthy();
  });

  it('renders the reader’s old band with only a bottom continuation boundary', () => {
    const view = render(<ConversationMessages activeTurnId="turn-one" isRunning
      messages={[{ ...progress, historyGroupId: 'root-process', historyWindowId: 'older' }]}
      history={{ atLatest: false, hasOlder: false, loading: false, windows: [{ id: 'older',
        firstEntryId: 'progress', lastEntryId: 'progress', hasOlder: false, hasNewer: true, loading: false }] }}
      outputOwnerKey="session-one" onReadToolOutput={vi.fn()} onNotify={vi.fn()} />);
    expect(view.container.querySelectorAll('.conversation-run')).toHaveLength(1);
    expect(view.container.querySelectorAll('.history-boundary')).toHaveLength(1);
    expect(screen.getByRole('region', {name:'后续消息'}).previousElementSibling).toBe(view.container.querySelector('.conversation-run'));
  });

  it('keeps streaming and steer in order, closes only on a confirmed final, and preserves manual expansion', () => {
    const view = renderWithToolDetails(<WorkbenchView {...props({ activeTurnId: 'turn-one', messages: [progress, steer] })} />);
    expect(hiddenProgress()).toBe(false);
    const draft = { ...final, id: 'live-final', assistantKind: 'live' as const, status: 'running' as const, rootFinal: false, forkEligible: false };
    view.rerender(<WorkbenchView {...props({ activeTurnId: 'turn-one', messages: [progress, steer, draft] })} />);
    expect(hiddenProgress()).toBe(false);
    const streamingLayout = screen.getByText(draft.body).closest('.assistant-markdown')?.className;
    expect(screen.getByText(draft.body).closest('.conversation-run__drawer')).toBeNull();
    expect(screen.getByText(draft.body).closest('.assistant-copy')?.querySelector('.response-actions')).toBeNull();
    // A committed assistant text without terminal-final eligibility is not enough.
    view.rerender(<WorkbenchView {...props({ activeTurnId: 'turn-one', messages: [progress, steer, { ...final, rootFinal: false, forkEligible: false }] })} />);
    expect(hiddenProgress()).toBe(false);
    expect(screen.queryByRole('button', { name: '复制回复' })).toBeNull();
    view.rerender(<WorkbenchView {...props({ isRunning: false, messages: [progress, steer, final] })} />);
    expect(hiddenProgress()).toBe(true);
    expect(screen.getByText(final.body).closest('.assistant-markdown')?.className).toBe(streamingLayout);
    expect(screen.getByText(steer.body).closest('.conversation-run__step')?.hasAttribute('inert')).toBe(false);
    expect(screen.queryByText(progress.body)).toBeNull();
    expect(screen.getByText(steer.body).closest('[inert]')).toBeNull();
    expect(screen.getByText(final.body).closest('.conversation-run__step')).toBeNull();
    expect(screen.getByRole('button', { name: '复制回复' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '展开工具详情：read_file' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    expect(hiddenProgress()).toBe(false);
    expect(screen.getByRole('button', { name: '展开工具详情：read_file' })).toBeTruthy();
    const body = view.container.textContent!;
    expect(body.indexOf(progress.body)).toBeLessThan(body.indexOf(steer.body));
    expect(body.indexOf(steer.body)).toBeLessThan(body.indexOf(final.body));
    view.rerender(<WorkbenchView {...props({ isRunning: false, messages: [{ ...progress }, { ...steer }, { ...final }] })} />);
    expect(hiddenProgress()).toBe(false);
  });

  it('separates a streaming answer from its process without completing the turn or hiding text on collapse', () => {
    const readProcess = vi.fn(async () => {});
    const draft = { ...final, id: 'draft-answer', assistantKind: 'live' as const,
      status: 'running' as const, rootFinal: false, forkEligible: false,
      body: '正在输出第一段。', reasoning: [{ id: 'draft-reasoning', kind: 'full' as const, body: '核对过来源。' }] };
    const base = { activeTurnId: 'turn-one', isRunning: true, outputOwnerKey: 'session-one',
      onReadToolOutput: vi.fn(), onNotify: vi.fn(), onReadProcessEnd: readProcess };
    const display = (body: string) => <ConversationMessages {...base} messages={[progress, { ...draft, body }]} />;
    const view = render(display(draft.body));
    const answer = screen.getByText(draft.body).closest('[data-view-role="final"]');
    expect(answer).toBeTruthy();
    expect(view.container.querySelector('.conversation-run__toggle--bottom')?.nextElementSibling).toBe(answer);
    expect(document.querySelector('.assistant-heading--run-start .thinking-label')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '复制回复' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '收起处理过程' }));
    expect(readProcess).not.toHaveBeenCalled();
    expect(screen.queryByText(progress.body)).toBeNull();
    expect(screen.getByText(draft.body).closest('[inert]')).toBeNull();
    view.rerender(display(draft.body + '继续输出第二段。'));
    expect(screen.getByText(draft.body + '继续输出第二段。').closest('.conversation-run__drawer')).toBeNull();
    expect(screen.getByRole('button', { name: '展开处理过程' })).toBeTruthy();
  });

  it('returns a live preface to the process once that response announces a tool call', () => {
    const draft = { ...final, id: 'draft-preface', assistantKind: 'live' as const,
      status: 'running' as const, rootFinal: false, forkEligible: false, body: '我再核对一个来源。' };
    const base = { activeTurnId: 'turn-one', isRunning: true, outputOwnerKey: 'session-one',
      onReadToolOutput: vi.fn(), onNotify: vi.fn() };
    const view = render(<ConversationMessages {...base} messages={[progress, draft]} />);
    expect(screen.getByText(draft.body).closest('.conversation-run__drawer')).toBeNull();
    view.rerender(<ConversationMessages {...base} messages={[progress, { ...draft, traces: [progress.traces[0]] }]} />);
    expect(screen.getByText(draft.body).closest('.conversation-run__drawer')).toBeTruthy();
    expect(view.container.querySelector('[data-view-role="final"]')).toBeNull();
    expect(screen.getAllByText(draft.body)).toHaveLength(1);
    expect(screen.queryByRole('button', { name: '复制回复' })).toBeNull();
  });

  it.each(['full', 'summary'] as const)('loads history collapsed, preserves %s reasoning when expanded, and leaves standalone answers alone', (kind) => {
    const view = render(<WorkbenchView {...props({ isRunning: false, messages: [progress, {
      ...final, reasoning: [{ id: 'reason', kind, body: '核对完成。' }],
    }] })} />);
    expect(hiddenProgress()).toBe(true);
    expect(screen.queryByRole('button', { name: /展开思考/ })).toBeNull();
    expect(view.container.querySelectorAll('[data-source-entry="final"]')).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    fireEvent.click(screen.getByRole('button', { name: kind === 'summary' ? '展开思考摘要' : '展开思考' }));
    expect(screen.getByText('核对完成。').closest('.reasoning-row__body')).toBeTruthy();
    view.rerender(<WorkbenchView {...props({ isRunning: false, messages: [final] })} />);
    expect(screen.queryByRole('button', { name: /处理过程/ })).toBeNull();
    expect(screen.getByText(final.body)).toBeTruthy();
  });

  it('does not fold the next running turn with a previous completed one', () => {
    render(<WorkbenchView {...props({ activeTurnId: 'turn-two', messages: [progress, final,
      { id: 'next-user', turnId: 'turn-two', role: 'user', userKind: 'prompt', time: '13:04', body: '接着做' },
      { ...progress, id: 'next-progress', turnId: 'turn-two', body: '正在处理第二轮。' },
    ] })} />);
    expect(screen.getByRole('button', {name:'展开处理过程'})).toBeTruthy();
    expect(screen.getByRole('button', {name:'收起处理过程'})).toBeTruthy();
    expect(hiddenProgress()).toBe(true);
    expect(screen.getByText('正在处理第二轮。').closest('.conversation-run__step')?.hasAttribute('inert')).toBe(false);
  });

  it('keeps interrupted history available without presenting an answer or a successful completion', () => {
    render(<WorkbenchView {...props({ isRunning: false, messages: [progress, steer] })} />);
    expect(hiddenProgress()).toBe(true);
    expect(document.querySelector('.assistant-heading--run-start .thinking-label')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    expect(hiddenProgress()).toBe(false);
    expect(screen.queryByRole('button', { name: '复制回复' })).toBeNull();
  });

  it('keeps compaction inside its process and opens it for an explicit history location', () => {
    const common = {
      messages: [{ ...progress, historyGroupId: 'before-adoption' }, { ...steer, historyGroupId: 'before-adoption' }, { ...final, historyGroupId: 'after-adoption' }], outputOwnerKey: 'session-one',
      onReadToolOutput: vi.fn(), onNotify: vi.fn(), history: { hasOlder: false, loading: false, windows: [], compactions: [{ eventId: 'adoption', adoptedAfterEntrySequence: 3, displayAfterEntryId: 'steer' }] },
    };
    const view = renderWithToolDetails(<ConversationMessages {...common} />);
    expect(hiddenProgress()).toBe(true);
    expect(screen.queryByRole('separator', { name: '上下文已压缩' })).toBeNull();
    expect(screen.getAllByRole('button', { name: '展开处理过程' })).toHaveLength(1);
    expect(screen.getByText(final.body).closest('[hidden]')).toBeNull();
    view.rerender(<ConversationMessages {...common}
      focusedEntry={{ sessionId: 'session-one', entryId: progress.id }} />);
    expect(hiddenProgress()).toBe(false);
    expect(screen.getByRole('separator', { name: '上下文已压缩' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '展开工具详情：read_file' })).toBeTruthy();
  });

});

describe('composer + menu', () => {
  it('opens skills inside the same menu and can return or insert a skill', () => {
    render(<WorkbenchView {...props({ skills: [{ name: 'review', description: 'Review a project', location: '/tmp/review/SKILL.md', scope: 'user', configured: false }] })} />);
    fireEvent.click(screen.getByRole('button', { name: '添加文件、技能或规划' }));
    const menu = screen.getByRole('dialog', { name: '添加内容与模式' });
    fireEvent.click(screen.getByRole('button', { name: '选择技能' }));
    expect(screen.getAllByRole('dialog')).toHaveLength(1);
    expect(within(menu).getByText('/review')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '添加文件' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '返回添加菜单' }));
    expect(within(menu).getByRole('button', { name: '添加文件' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '选择技能' }));
    fireEvent.click(within(menu).getByText('/review').closest('button')!);
    expect(screen.queryByRole('dialog', { name: '添加内容与模式' })).toBeNull();
    expect(promptDraftStore.summary('session-one').text).toContain('review');
  });
  it.each([false, true])('reserves queued edit against an open menu and late picker, directory=%s', async directory => {
    const upload = vi.fn(async () => ({ path: '/tmp/imports/id/report.pdf', name: 'report.pdf', bytes: 1 }));
    promptDraftStore.setImporter(upload);
    const item: QueuedPrompt = { queueItemId: 'source', sourceKind: 'command', commandId: 'submitted', sequence: '1', status: 'pending', deliveryMode: 'new-turn', content: textPrompt('queued body'), permission: 'read-only' };
    const action: QueuedPromptAction = { commandId: 'edit-command', sessionId: 'session-one', connectionGeneration: 1, kind: 'edit', source: item, status: 'submitting', submittedAt: 'now' };
    const onNotify = vi.fn();
    const view = render(<WorkbenchView {...props({ queuedPrompts: [item], onNotify })} />);
    fireEvent.click(screen.getByRole('button', { name: '添加文件、技能或规划' }));
    let resolvePicker!: (value: string | string[]) => void;
    const pick = vi.fn(() => new Promise<string | string[]>(resolve => { resolvePicker = resolve; }));
    window.pulsaraDesktop = { chooseFiles: pick, chooseDirectory: pick } as unknown as PulsaraDesktop;
    view.rerender(<WorkbenchView {...props({ queuedPrompts: [item], queueActions: [action], onNotify })} />);
    expect(screen.getByLabelText('发送给 Pulsara').getAttribute('contenteditable')).toBe('false');
    const menuItem = screen.getByRole('button', { name: directory ? '添加文件夹' : '添加文件' }) as HTMLButtonElement;
    expect(menuItem.disabled).toBe(true);
    fireEvent.click(menuItem);
    expect(pick).not.toHaveBeenCalled();
    view.rerender(<WorkbenchView {...props({ queuedPrompts: [item], onNotify })} />);
    fireEvent.click(screen.getByRole('button', { name: directory ? '添加文件夹' : '添加文件' }));
    expect(pick).toHaveBeenCalledOnce();
    view.rerender(<WorkbenchView {...props({ queuedPrompts: [item], queueActions: [action], onNotify })} />);
    const file = new File(['bytes'], 'report.pdf');
    Object.defineProperty(file, 'webkitRelativePath', { value: 'folder/report.pdf' });
    await act(async () => {
      resolvePicker(directory ? '/tmp/folder' : ['/tmp/report.pdf']);
      fireEvent.paste(screen.getByLabelText('发送给 Pulsara'), { clipboardData: { files: [file] } });
      fireEvent.drop(screen.getByLabelText('发送给 Pulsara'), { dataTransfer: { files: [file] } });
    });
    expect(promptDraftStore.summary('session-one').hasContent).toBe(false);
    expect(upload).not.toHaveBeenCalled();
    expect(onNotify).toHaveBeenCalledWith(expect.any(String), expect.any(String), 'warning');
  });

  it('groups attachments, skills and planning and appends a picked file beyond the current cursor', async () => {
    window.pulsaraDesktop = { chooseFiles: vi.fn(async () => ['/tmp/original/report.pdf']) } as unknown as PulsaraDesktop;
    const onSend = vi.fn(acceptPrompt);
    const view = render(<WorkbenchView {...props({ isRunning: false, onSend })} />);
    const editor = promptDraftStore.getEditor('session-one');
    act(() => { promptDraftStore.insertText('session-one', 'before'); editor.commands.setTextSelection(2); });
    fireEvent.click(screen.getByRole('button', { name: '添加文件、技能或规划' }));
    expect(screen.getByRole('button', { name: '添加文件' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '添加文件夹' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '选择技能' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '先规划' }));
    expect(view.container.querySelector('.composer-plan-status')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '添加文件、技能或规划' }));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '添加文件' })); });
    const content = (await promptDraftStore.capture('session-one')).content;
    expect(content.parts[0]).toMatchObject({ type: 'text', text: expect.stringContaining('/tmp/original/report.pdf') });
    expect(screen.queryByRole('button', { name: '先规划' })).toBeNull();
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    expect(onSend).toHaveBeenCalledWith(content, 'read-only', true, expect.any(Function));
    expect(view.container.querySelector('.composer-plan-status')).toBeNull();
  });
});

describe('workbench file drop boundary', () => {
  const transfer = (files: File[] = []) => ({ types: ['Files'], files, items: [], getData: () => '', dropEffect: 'none', effectAllowed: 'all' });
  const importFile = async (_session: string, files: readonly File[]) => ({ path: `/tmp/imports/${files[0].name}`, name: files[0].name, bytes: files[0].size });

  it('Windows file selection keeps the browser File input mounted and imports bytes through the original owner', async () => {
    const chooseFiles = vi.fn();
    window.pulsaraDesktop = {platform:'win32', chooseFiles, pathForFile:() => ''} as unknown as PulsaraDesktop;
    const upload = vi.fn(importFile);
    promptDraftStore.setImporter(upload);
    render(<WorkbenchView {...props()} />);
    fireEvent.click(screen.getByRole('button', {name:'添加文件、技能或规划'}));
    fireEvent.click(screen.getByRole('button', {name:'添加文件'}));
    expect(screen.queryByRole('button', {name:'添加文件'})).toBeNull();
    const input = screen.getByLabelText('从 Windows 添加文件');
    const file = new File(['abc'], '中文附件.bin');
    fireEvent.change(input, {target:{files:[file]}});
    await waitFor(() => expect(upload).toHaveBeenCalledOnce());
    await waitFor(() => expect(promptDraftStore.summary('session-one').pendingFiles).toBe(0));
    expect(chooseFiles).not.toHaveBeenCalled();
    expect(upload.mock.calls[0][1][0]).toBe(file);
    expect(promptDraftStore.summary('session-one').text).toContain('/tmp/imports/中文附件.bin');
  });

  it.each([
    { insideEditor: false, mixed: false }, { insideEditor: true, mixed: false },
    { insideEditor: false, mixed: true }, { insideEditor: true, mixed: true },
  ])('rejects a directory drop once, before importing any entries: %j', async ({ insideEditor, mixed }) => {
    const upload = vi.fn(importFile);
    promptDraftStore.setImporter(upload);
    const onNotify = vi.fn();
    const view = render(<WorkbenchView {...props({ onNotify })} />);
    act(() => promptDraftStore.insertText('session-one', 'existing draft'));
    const directory = new File([], 'memos');
    const files = mixed ? [new File(['pdf'], 'report.pdf'), directory] : [directory];
    const dataTransfer = { ...transfer(files), items: files.map(file => ({
      kind: 'file', getAsFile: () => file,
      webkitGetAsEntry: () => ({ isDirectory: file === directory, isFile: file !== directory }),
    })) };
    const target = insideEditor ? screen.getByRole('textbox') : view.container.querySelector('.thread-scroll')!;
    fireEvent.dragEnter(target, { dataTransfer: transfer() });
    expect(fireEvent.drop(target, { dataTransfer })).toBe(false);
    await act(async () => {});
    expect(onNotify).toHaveBeenCalledOnce();
    expect(upload).not.toHaveBeenCalled();
    expect(promptDraftStore.summary('session-one').text).toBe('existing draft');
    expect(promptDraftStore.summary('session-one').pendingFiles).toBe(0);
    expect(promptDraftStore.summary('session-one').failedFiles).toBe(0);
    expect(document.querySelector('.workbench-file-drop')).toBeNull();
  });

  it('accepts an empty extensionless file using its file entry metadata', async () => {
    const upload = vi.fn(importFile);
    promptDraftStore.setImporter(upload);
    const onNotify = vi.fn();
    render(<WorkbenchView {...props({ onNotify })} />);
    const file = new File([], 'memos');
    fireEvent.drop(screen.getByRole('region', { name: '会话工作台' }), { dataTransfer: {
      ...transfer([file]), items: [{ kind: 'file', webkitGetAsEntry: () => ({ isDirectory: false, isFile: true }) }],
    } });
    await waitFor(() => expect(upload).toHaveBeenCalledOnce());
    await waitFor(() => expect(promptDraftStore.summary('session-one').pendingFiles).toBe(0));
    expect(promptDraftStore.summary('session-one').text).toBe('【本地文件（只读副本，0 bytes）："/tmp/imports/memos"】');
    expect(onNotify).not.toHaveBeenCalled();
  });

  it('appends mixed files from the message area in order and focuses the existing draft without sending', async () => {
    const upload = vi.fn(importFile);
    promptDraftStore.setImporter(upload);
    const onSend = vi.fn(acceptPrompt);
    const view = render(<WorkbenchView {...props({ onSend })} />);
    const editor = promptDraftStore.getEditor('session-one');
    act(() => { promptDraftStore.insertText('session-one', 'before'); editor.commands.setTextSelection(2); });
    const image = new File(['image'], 'paste.png', { type: 'image/png' });
    Object.defineProperty(image, 'arrayBuffer', { value: async () => new Uint8Array([1, 2]).buffer });
    const files = [new File(['pdf'], 'report.pdf'), image, new File(['doc'], 'draft.docx')];
    const messageArea = view.container.querySelector('.thread-scroll')!;
    fireEvent.dragEnter(messageArea, { dataTransfer: transfer() });
    expect(document.querySelector('.workbench-file-drop[role="status"]')).toBeTruthy();
    fireEvent.drop(messageArea, { dataTransfer: transfer(files) });
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(promptDraftStore.summary('session-one').pendingFiles).toBe(0));
    expect((await promptDraftStore.capture('session-one')).content.parts).toEqual([
      { type: 'text', text: 'before【本地文件（只读副本，3 bytes）："/tmp/imports/report.pdf"】' },
      { type: 'image', source: 'local', bytes: new Uint8Array([1, 2]), declaredMediaType: 'image/png' },
      { type: 'text', text: '【本地文件（只读副本，3 bytes）："/tmp/imports/draft.docx"】' },
    ]);
    expect(document.querySelector('.workbench-file-drop')).toBeNull();
    expect(onSend).not.toHaveBeenCalled();
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('textbox')));
  });

  it('lets Tiptap insert at the drop position once instead of also appending it', async () => {
    const upload = vi.fn(importFile);
    promptDraftStore.setImporter(upload);
    render(<WorkbenchView {...props()} />);
    const editor = promptDraftStore.getEditor('session-one');
    act(() => promptDraftStore.insertText('session-one', 'abcd'));
    vi.spyOn(editor.view, 'posAtCoords').mockReturnValue({ pos: 3, inside: -1 });
    fireEvent.drop(screen.getByRole('textbox'), { dataTransfer: transfer([new File(['pdf'], 'report.pdf')]), clientX: 1, clientY: 1 });
    await waitFor(() => expect(upload).toHaveBeenCalledOnce());
    await waitFor(() => expect(promptDraftStore.summary('session-one').pendingFiles).toBe(0));
    expect(promptDraftStore.summary('session-one').text).toBe('ab【本地文件（只读副本，3 bytes）："/tmp/imports/report.pdf"】cd');
  });

  it('keeps the hint stable across children and clears it on leaving or cancelling', () => {
    const view = render(<WorkbenchView {...props()} />);
    const region = screen.getByRole('region', { name: '会话工作台' });
    const child = screen.getByRole('heading', { name: 'PR03 会话' });
    const dataTransfer = transfer(); // OS drag metadata arrives before file bytes.
    fireEvent.dragEnter(region, { dataTransfer });
    fireEvent.dragEnter(child, { dataTransfer });
    fireEvent.dragLeave(region, { dataTransfer });
    expect(document.querySelector('.workbench-file-drop[role="status"]')).toBeTruthy();
    fireEvent.dragLeave(child, { dataTransfer });
    expect(document.querySelector('.workbench-file-drop')).toBeNull();
    fireEvent.dragEnter(region, { dataTransfer });
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(document.querySelector('.workbench-file-drop')).toBeNull();
    fireEvent.dragEnter(region, { dataTransfer });
    fireEvent.dragEnd(window);
    expect(view.container.querySelector('.is-file-dragging')).toBeNull();
  });

  it('excludes both sidebars, plain text, and internal drags', () => {
    const upload = vi.fn(importFile);
    promptDraftStore.setImporter(upload);
    render(<><aside aria-label="左侧栏" /><WorkbenchView {...props()} /><aside aria-label="右侧栏" /></>);
    const dataTransfer = transfer([new File(['pdf'], 'report.pdf')]);
    for (const name of ['左侧栏', '右侧栏']) {
      const sidebar = screen.getByRole('complementary', { name });
      fireEvent.dragEnter(sidebar, { dataTransfer });
      expect(document.querySelector('.workbench-file-drop')).toBeNull();
      expect(fireEvent.drop(sidebar, { dataTransfer })).toBe(true);
    }
    const region = screen.getByRole('region', { name: '会话工作台' });
    const textTransfer = { ...transfer(), types: ['text/plain'], getData: () => 'normal text' };
    fireEvent.dragEnter(region, { dataTransfer: textTransfer });
    expect(fireEvent.drop(region, { dataTransfer: textTransfer })).toBe(true);
    fireEvent.dragStart(region, { dataTransfer });
    fireEvent.dragEnter(region, { dataTransfer });
    expect(document.querySelector('.workbench-file-drop')).toBeNull();
    expect(fireEvent.drop(region, { dataTransfer })).toBe(true);
    expect(upload).not.toHaveBeenCalled();
    expect(promptDraftStore.summary('session-one').hasContent).toBe(false);
  });

  it.each([{ runtimeStatus: 'offline' as const }, { canControl: false, isObserver: true }])('does not import while unavailable: %j', async blockedProps => {
    const upload = vi.fn(importFile);
    promptDraftStore.setImporter(upload);
    render(<WorkbenchView {...props(blockedProps)} />);
    const region = screen.getByRole('region', { name: '会话工作台' });
    const dataTransfer = transfer([new File(['pdf'], 'report.pdf')]);
    fireEvent.dragEnter(region, { dataTransfer });
    expect(document.querySelector('.workbench-file-drop')).toBeNull();
    fireEvent.dragOver(region, { dataTransfer });
    expect(dataTransfer.dropEffect).toBe('none');
    await act(async () => fireEvent.drop(region, { dataTransfer }));
    expect(upload).not.toHaveBeenCalled();
    expect(promptDraftStore.summary('session-one').hasContent).toBe(false);
  });

  it('rejects a drop if the session changes mid-drag, then allows a fresh gesture', async () => {
    const upload = vi.fn(importFile);
    promptDraftStore.setImporter(upload);
    const onNotify = vi.fn();
    const view = render(<WorkbenchView {...props({ onNotify })} />);
    const region = screen.getByRole('region', { name: '会话工作台' });
    const dataTransfer = transfer([new File(['pdf'], 'report.pdf')]);
    fireEvent.dragEnter(region, { dataTransfer });
    view.rerender(<WorkbenchView {...props({ onNotify, session: { ...props().session, id: 'session-two' } })} />);
    expect(document.querySelector('.workbench-file-drop')).toBeNull();
    await act(async () => fireEvent.drop(region, { dataTransfer }));
    expect(upload).not.toHaveBeenCalled();
    expect(onNotify).toHaveBeenCalledOnce();
    expect(promptDraftStore.summary('session-one').hasContent).toBe(false);
    expect(promptDraftStore.summary('session-two').hasContent).toBe(false);
    fireEvent.dragEnter(region, { dataTransfer });
    fireEvent.drop(region, { dataTransfer });
    await waitFor(() => expect(upload).toHaveBeenCalledWith('session-two', expect.any(Array), expect.any(AbortSignal)));
  });
});

describe('shared workspace read-only dock', () => {
  it.each([true, false])('shows and copies the full recovery path and keeps refresh separate from creation (clipboard available: %s)', async clipboardAvailable => {
    const path = '/private/var/folders/example/temporary/pulsara-visualization-production-test/workspaces/quick-20261014-123544-461f6478';
    const copy = vi.fn(async () => { if (!clipboardAvailable) throw new Error('denied'); });
    stubClipboard(copy);
    const notify = vi.fn(), restore = vi.fn(), recheck = vi.fn();
    const base = props({canControl:false, isRunning:false,
      workspaceAvailability:{outcome:'MISSING', path}, onNotify:notify,
      onRestoreWorkspace:restore, onRecheckWorkspace:recheck});
    const view = render(<WorkbenchView {...base} />);
    const pathButton = screen.getByRole('button', {name:'复制工作目录路径'});
    fireEvent.mouseEnter(pathButton);
    expect(screen.getByRole('tooltip').textContent).toBe(path);
    expect(pathButton.getAttribute('aria-describedby')).toBe(screen.getByRole('tooltip').id);
    fireEvent.click(pathButton);
    await waitFor(() => expect(notify).toHaveBeenCalledWith(
      expect.any(String),
      clipboardAvailable ? undefined : expect.any(String),
      clipboardAvailable ? 'success' : 'warning',
    ));
    expect(copy).toHaveBeenCalledExactlyOnceWith(path);
    fireEvent.click(screen.getByRole('button', {name:'重新检查工作目录'}));
    expect(recheck).toHaveBeenCalledOnce();
    expect(restore).not.toHaveBeenCalled();
    view.rerender(<WorkbenchView {...base} workspaceRecoveryBusy />);
    expect(screen.getByRole('button', {name:'重新检查工作目录'})).toHaveProperty('disabled', true);
    expect(screen.getByRole('button', {name:'正在创建…'})).toHaveProperty('disabled', true);
  });

  it('retains historical text and drafts while blocking fork and chat writes', () => {
    promptDraftStore.restoreIfEmpty('session-one', textPrompt('keep my draft'));
    const restore = vi.fn();
    const original = props({ canControl: false, isRunning: false,
      workspaceAvailability: {outcome:'MISSING', path:'/tmp/pr03'},
      onRestoreWorkspace: restore,
      messages:[{id:'answer', role:'assistant', time:'现在', body:'saved history',
        status:'completed', assistantKind:'terminal', rootFinal:true, forkEligible:true}],
    });
    const view = render(<WorkbenchView {...original} />);
    expect(screen.getByText('saved history')).toBeTruthy();
    expect(view.container.querySelector('.live-badge--readonly')).toBeTruthy();
    expect(screen.getByRole('button',{name:'复制工作目录路径'}).textContent).toBe(original.workspaceAvailability?.path);
    expect(screen.queryByRole('button', {name:'从这里开始新对话'})).toBeNull();
    expect(screen.queryByLabelText('发送给 Pulsara')).toBeNull();
    fireEvent.click(screen.getByRole('button', {name:'创建目录并继续'}));
    expect(restore).toHaveBeenCalledOnce();
    view.rerender(<WorkbenchView {...original} canControl={true} workspaceAvailability={{outcome:'AVAILABLE', path:'/tmp/pr03'}} />);
    expect(screen.getByLabelText('发送给 Pulsara').textContent).toContain('keep my draft');
  });

  it('requires takeover before offering creation and never creates an unavailable path', () => {
    const takeover = vi.fn(), restore = vi.fn(), recheck = vi.fn();
    const base = props({canControl:false, isObserver:true,
      workspaceAvailability:{outcome:'MISSING', path:'/tmp/pr03'},
      onTakeControl:takeover, onRestoreWorkspace:restore, onRecheckWorkspace:recheck});
    const view = render(<WorkbenchView {...base} />);
    expect(view.container.querySelector('.observer-dock--observer')).toBeTruthy();
    expect(screen.queryByRole('button',{name:'复制工作目录路径'})).toBeNull();
    expect(screen.queryByRole('button',{name:'创建目录并继续'})).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'在此窗口继续'}));
    expect(takeover).toHaveBeenCalledOnce();
    expect(restore).not.toHaveBeenCalled();
    view.rerender(<WorkbenchView {...base} isObserver={false}
      workspaceAvailability={{outcome:'UNAVAILABLE', path:'/tmp/pr03', reason:'路径是文件'}} />);
    expect(view.container.querySelector('.readonly-dock')).toBeTruthy();
    expect(screen.getByText('路径是文件')).toBeTruthy();
    expect(screen.queryByRole('button',{name:'创建目录并继续'})).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'重新检查工作目录'}));
    expect(recheck).toHaveBeenCalledOnce();
    expect(restore).not.toHaveBeenCalled();
  });
});


it('closes composer menus on control loss without reopening them when control returns', () => {
  const base = props({ canControl: true });
  const view = render(<WorkbenchView {...base} />);
  fireEvent.click(screen.getByRole('button', { name: '添加文件、技能或规划' }));
  expect(screen.getByRole('dialog', { name: '添加内容与模式' })).toBeTruthy();

  view.rerender(<WorkbenchView {...base} canControl={false} />);
  expect(screen.queryByRole('dialog', { name: '添加内容与模式' })).toBeNull();
  view.rerender(<WorkbenchView {...base} />);
  expect(screen.queryByRole('dialog', { name: '添加内容与模式' })).toBeNull();

  fireEvent.click(screen.getByRole('button', { name: '添加文件、技能或规划' }));
  expect(screen.getByRole('dialog', { name: '添加内容与模式' })).toBeTruthy();
});

describe('ROOT context compaction progress', () => {
  it.each([false, true])('shows live compaction for controller and observer windows (observer=%s)', isObserver => {
    render(<WorkbenchView {...props({ isObserver, canControl: !isObserver, contextCompactionInProgress: true })} />);
    const status = screen.getByRole('status', { name: '上下文正在压缩' });
    expect(status.getAttribute('aria-busy')).toBe('true');
    expect(status.querySelector('.context-compaction-divider__spinner')).toBeTruthy();
    expect(screen.queryByRole('separator', { name: '上下文已压缩' })).toBeNull();
    if (!isObserver) {
      fireEvent.click(screen.getByRole('button', { name: '更多会话操作' }));
      const button = screen.getByRole('button', { name: '压缩中…' }) as HTMLButtonElement;
      expect(button.disabled).toBe(true);
      expect(button.getAttribute('aria-busy')).toBe('true');
      expect(button.querySelector('.session-actions__busy')).toBeTruthy();
    }
  });

  it('replaces live progress with only the adopted canonical boundary', () => {
    const base = { outputOwnerKey: 'session-one', onReadToolOutput: vi.fn(), onNotify: vi.fn(), messages: [{ id: 'q', role: 'user' as const, time: '', body: '问题' }] };
    const view = render(<ConversationMessages {...base} contextCompactionInProgress />);
    expect(screen.getByRole('status', { name: '上下文正在压缩' })).toBeTruthy();
    view.rerender(<ConversationMessages {...base} history={{ hasOlder: false, loading: false, windows: [], compactions: [{ eventId: 'adoption', adoptedAfterEntrySequence: 1, displayAfterEntryId: 'q' }] }} />);
    expect(screen.queryByRole('status', { name: '上下文正在压缩' })).toBeNull();
    expect(screen.getAllByRole('separator', { name: '上下文已压缩' })).toHaveLength(1);
    // A second attempt leaves the old adopted marker intact.
    view.rerender(<ConversationMessages {...base} history={{ hasOlder: false, loading: false, windows: [], compactions: [{ eventId: 'adoption', adoptedAfterEntrySequence: 1, displayAfterEntryId: 'q' }] }} contextCompactionInProgress />);
    expect(screen.getAllByRole('separator', { name: '上下文已压缩' })).toHaveLength(1);
    expect(screen.getByRole('status', { name: '上下文正在压缩' })).toBeTruthy();
  });

  it('removes failed or cancelled progress without creating a completed boundary', () => {
    const base = { outputOwnerKey: 'session-one', onReadToolOutput: vi.fn(), onNotify: vi.fn(), messages: [] };
    const view = render(<ConversationMessages {...base} contextCompactionInProgress />);
    view.rerender(<ConversationMessages {...base} />);
    expect(screen.queryByRole('status', { name: '上下文正在压缩' })).toBeNull();
    expect(screen.queryByRole('separator', { name: '上下文已压缩' })).toBeNull();
  });
});

describe('bounded history reading and DOM locations', () => {
  const answer = (id: string, group = 'root-one') => ({ id, turnId: group, historyGroupId: group,
    historyWindowId: 'tail', role: 'assistant' as const, assistantKind: 'terminal' as const,
    time: '', body: `正文 ${id}`, rootFinal: true, status: 'completed' as const, contentState: 'ready' as const });
  const history = { hasOlder: true, loading: false,
    windows: [{ id: 'tail', firstEntryId: 'answer', lastEntryId: 'answer', hasOlder: true, hasNewer: false, loading: false }] };

  it.each([1, 14])('shows the folded turn’s original prompt at entry %i and offers paging only for earlier conversation', async sequence => {
    const prompt: Message = { id: 'original', role: 'user', userKind: 'prompt', entrySequence: sequence,
      turnId: 'root-one', time: '', body: '识别图上的所有曲线，包含数值，导出csv表格' };
    const readPrompt = vi.fn(async () => prompt);
    const load = vi.fn(async () => {});
    const final = { ...answer('answer'), historyInitialEntryId: prompt.id };
    const view = render(<WorkbenchView {...props({ isRunning: false, messages: [final], history,
      onLoadHistory: load, onReadProcessPrompt: readPrompt })} />);
    const toggle = screen.getByRole('button', { name: '展开处理过程' });
    const checkFolded = async () => {
      const user = await screen.findByText(prompt.body);
      expect(user.compareDocumentPosition(toggle) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(Boolean(screen.queryByRole('button', { name: '加载更早记录' }))).toBe(sequence > 1);
    };
    await checkFolded();
    fireEvent.click(toggle);
    expect(screen.getByRole('button', { name: '收起处理过程' })).toBe(toggle);
    expect(screen.getByRole('button', { name: '加载更早记录' })).toBeTruthy();
    fireEvent.click(toggle);
    await checkFolded();
    const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
    Object.defineProperty(thread, 'clientHeight', {value: 500});
    fireEvent.wheel(thread, {deltaY: -50});
    fireEvent.scroll(thread);
    await act(async () => {});
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    if (sequence === 1) expect(load).not.toHaveBeenCalled();
    expect(screen.getAllByText(prompt.body)).toHaveLength(1);
  });

  it('starts with the tail and merges repeated explicit page demands without walking older pages', async () => {
    let finish!: () => void;
    const read = vi.fn(() => new Promise<void>(resolve => { finish = resolve; }));
    const base = props({ isRunning: false, messages: [answer('answer')], history, onLoadHistory: read });
    const view = render(<WorkbenchView {...base} />);
    expect(read).not.toHaveBeenCalled();
    const button = screen.getByRole('button', { name: '加载更早记录' });
    fireEvent.click(button); fireEvent.click(button);
    await waitFor(() => expect(read).toHaveBeenCalledExactlyOnceWith('tail', 'older'));
    await act(async () => finish());
    view.rerender(<WorkbenchView {...base} messages={[answer('older', 'root-old'), answer('answer')]}
      history={{ ...history, windows: [{ ...history.windows[0], firstEntryId: 'older' }] }} />);
    expect(read).toHaveBeenCalledOnce();
    expect(screen.getByText('正文 older')).toBeTruthy();
  });

  it('places paging only at the two edges of the single displayed reading band', async () => {
    const read = vi.fn(async () => {});
    const windows = [{ id: 'anchor', firstEntryId: 'old', lastEntryId: 'old', hasOlder: true, hasNewer: true, loading: false }];
    const view = render(<WorkbenchView {...props({ isRunning: false, messages: [{ ...answer('old', 'root-old'), historyWindowId: 'anchor' }],
      history: { ...history, atLatest: false, windows }, onLoadHistory: read })} />);
    expect(view.container.querySelectorAll('.history-boundary')).toHaveLength(2);
    const band = view.container.querySelector('[data-source-entry="old"]')!;
    expect(screen.getByRole('region', {name: '较早记录'}).compareDocumentPosition(band) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(band.compareDocumentPosition(screen.getByRole('region', {name: '后续消息'})) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '继续向后阅读' }));
    await waitFor(() => expect(read).toHaveBeenCalledWith('anchor', 'newer'));
    fireEvent.click(screen.getByRole('button', { name: '加载更早记录' }));
    await waitFor(() => expect(read).toHaveBeenCalledWith('anchor', 'older'));
  });

  it('shows one loading status at the older boundary and restores the keyboard page action afterwards', async () => {
    const read = vi.fn(async () => {});
    const messages = [{ ...answer('middle'), assistantKind: 'tool-request' as const, rootFinal: false,
      body: '中间步骤', historyEarlierUnloaded: true }, answer('answer')];
    const base = { outputOwnerKey: 'session-one', onReadToolOutput: vi.fn(), onNotify: vi.fn(), messages, onLoadHistory: read };
    const view = render(<ConversationMessages {...base} history={history} />);
    expect(view.container.querySelector('.conversation-run .history-boundary')).toBeNull();
    view.rerender(<ConversationMessages {...base} history={{ ...history, loading: true, windows: [{ ...history.windows[0], loading: true }] }} />);
    expect(document.querySelectorAll('.history-boundary [role="status"]')).toHaveLength(1);
    expect(within(screen.getByRole('region',{name:'较早记录'})).getByRole('status')).toBeTruthy();
    expect(view.container.querySelector('.conversation-run .history-boundary')).toBeNull();
    expect(screen.queryByRole('button', { name: '加载更早记录' })).toBeNull();
    // The entries request has ended, but its context is still pending. Keep the
    // existing final body and known user content; aggregate the new entry shells.
    view.rerender(<ConversationMessages {...base} messages={[
      { ...answer('pending-one'), historyContextState: 'loading' },
      { ...answer('pending-two'), historyContextState: 'loading' },
      { id: 'known-pending', historyWindowId: 'tail', role: 'user', time: '', body: '',
        historyContextState: 'loading', contentState: 'unloaded', pendingContent: { parts: [{ type: 'text', text: '本地仍可读' }] } },
      ...messages,
    ]} history={{ ...history, windows: [{ ...history.windows[0], loading: false, contextState: 'loading' }] }} />);
    expect(document.querySelectorAll('.history-boundary [role="status"]')).toHaveLength(1);
    expect(document.querySelector('[data-source-entry] > [role="status"]')).toBeNull();
    expect(view.container.querySelector('.conversation-run .history-boundary')).toBeNull();
    expect(screen.getByText('正文 answer')).toBeTruthy();
    expect(screen.getByText('本地仍可读')).toBeTruthy();
    expect(view.container.querySelector('[data-source-entry="pending-one"]')).toBeNull();
    view.rerender(<ConversationMessages {...base} history={history} />);
    expect(document.querySelector('.history-boundary [role="status"]')).toBeNull();
    expect(view.container.querySelector('.conversation-run .history-boundary')).toBeNull();
    const button = screen.getByRole('button', { name: '加载更早记录' });
    button.focus();
    await userEvent.keyboard('{Enter}');
    expect(read).toHaveBeenCalledExactlyOnceWith('tail', 'older');
  });

  it('keeps the real group disclosure identity when an earlier part of the same turn is prepended', () => {
    const process = { ...answer('middle'), assistantKind: 'tool-request' as const, rootFinal: false, body: '中间步骤', historyEarlierUnloaded: true };
    const base = { outputOwnerKey: 'session-one', onReadToolOutput: vi.fn(), onNotify: vi.fn() };
    const view = render(<ConversationMessages {...base} messages={[process, answer('answer')]} />);
    expect(screen.queryByText('中间步骤')).toBeNull();
    expect(view.container.querySelector('.conversation-run .history-boundary')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    const host = view.container.querySelector('.conversation-run');
    view.rerender(<ConversationMessages {...base} messages={[{ ...process, id: 'earlier', body: '较早步骤' }, process, answer('answer')]} />);
    expect(view.container.querySelector('.conversation-run')).toBe(host);
    expect(screen.getByText('较早步骤')).toBeTruthy();
    expect(screen.getByRole('button', { name: '收起处理过程' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '收起处理过程' }));
    expect(screen.queryByText('较早步骤')).toBeNull();
    expect(screen.queryByText('中间步骤')).toBeNull();
  });

  it('reads an older page on the first boundary click and keeps the resident process folded', async () => {
    const read = vi.fn(async () => {});
    const readProcessEnd = vi.fn(async () => {});
    const process = { ...answer('middle'), assistantKind: 'tool-request' as const, rootFinal: false, body: '中间步骤' };
    const final = { ...answer('answer'), historyInitialEntryId: 'first-input' };
    const initial = { id: 'first-input', role: 'user' as const, userKind: 'prompt' as const, time: '', body: '请分析曲线' };
    const base = props({ isRunning: false, messages: [process, final], history, onLoadHistory: read, onReadProcessEnd: readProcessEnd });
    const view = render(<WorkbenchView {...base} />);
    expect(screen.queryByText('中间步骤')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '加载更早记录' }));
    await waitFor(() => expect(read).toHaveBeenCalledExactlyOnceWith('tail', 'older'));
    expect(readProcessEnd).not.toHaveBeenCalled();
    expect(screen.queryByText('中间步骤')).toBeNull();

    view.rerender(<WorkbenchView {...base} messages={[initial, process, final]} history={{ ...history, hasOlder: false,
      windows: [{ ...history.windows[0], firstEntryId: initial.id, hasOlder: false }] }} />);
    expect(screen.getByText('请分析曲线')).toBeTruthy();
    expect(screen.queryByText('中间步骤')).toBeNull();
    expect(screen.queryByRole('region', { name: '较早记录' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    await screen.findByText('中间步骤');
    expect(screen.getByText('请分析曲线').compareDocumentPosition(screen.getByText('中间步骤')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('pages a folded process once on a fresh upward gesture without reopening it or draining more pages', async () => {
    const release: Array<() => void> = [];
    const read = vi.fn(() => new Promise<void>(resolve => { release.push(resolve); }));
    const process = { ...answer('middle'), assistantKind: 'tool-request' as const, rootFinal: false, body: '中间步骤' };
    const final = { ...answer('answer'), historyInitialEntryId: 'first-input' };
    const readProcessEnd = vi.fn(async () => {});
    const base = props({ isRunning: false, messages: [process, final], history, onLoadHistory: read, onReadProcessEnd: readProcessEnd });
    const view = render(<WorkbenchView {...base} />);
    const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
    Object.defineProperties(thread, { scrollHeight: { value: 1500 }, clientHeight: { value: 400 }, scrollTop: { value: 0, writable: true } });
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    await screen.findByText('中间步骤');
    fireEvent.click(screen.getByRole('button', { name: '收起处理过程' }));
    await screen.findByRole('button', { name: '展开处理过程' });
    await waitFor(() => expect(screen.queryByText('中间步骤')).toBeNull());
    const explicitProcessReads = readProcessEnd.mock.calls.length;

    fireEvent.wheel(thread, { deltaY: -100 });
    fireEvent.scroll(thread);
    await waitFor(() => expect(read).toHaveBeenCalledExactlyOnceWith('tail', 'older'));
    const earlier = { ...process, id: 'earlier', body: '更早步骤' };
    view.rerender(<WorkbenchView {...base} messages={[earlier, process, final]} history={{ ...history,
      windows: [{ ...history.windows[0], firstEntryId: earlier.id }] }} />);
    await act(async () => release[0]());
    expect(read).toHaveBeenCalledTimes(1);
    expect(readProcessEnd).toHaveBeenCalledTimes(explicitProcessReads);
    expect(screen.queryByText('更早步骤')).toBeNull();
    expect(screen.getByRole('button', { name: '展开处理过程' }).getAttribute('aria-expanded')).toBe('false');

    fireEvent.wheel(thread, { deltaY: -100 });
    fireEvent.scroll(thread);
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    await act(async () => release[1]());
  });

  it('waits for the annotation source after the reader completes, and cancels an older location', async () => {
    const scroll = vi.fn();
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { value: scroll, configurable: true });
    const read = vi.fn(async () => {});
    const references = { id: 'references', role: 'user' as const, time: '', body: '', promptContent: { parts: [
      { type: 'annotation' as const, quote: '正文 old', source: { entry_id: 'old', start: 0, end: 6 } },
      { type: 'annotation' as const, quote: '正文 newer', source: { entry_id: 'newer', start: 0, end: 8 } },
    ] } };
    const base = props({ isRunning: false, messages: [answer('answer'), references], onLocateAnnotation: read });
    const view = render(<WorkbenchView {...base} />);
    fireEvent.click(screen.getByRole('button', { name: '查看批注 1' }));
    fireEvent.click(await screen.findByRole('button', { name: '引用回复', hidden: true }));
    await waitFor(() => expect(read).toHaveBeenCalledWith('old', expect.any(AbortSignal)));
    expect(scroll).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '查看批注 2' }));
    fireEvent.click(await screen.findByRole('button', { name: '引用回复', hidden: true }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    view.rerender(<WorkbenchView {...base} messages={[answer('old', 'old-root'), answer('newer', 'newer-root'), answer('answer'), references]} />);
    // The history locator centers the entry, then the annotation centers its quote.
    await waitFor(() => expect(scroll).toHaveBeenCalledTimes(2));
    for (const scrolled of scroll.mock.instances as HTMLElement[]) expect(scrolled.textContent).toContain('正文 newer');
    expect(read.mock.calls[0][1].aborted).toBe(true);
    delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView;
  });

  it('requests only intersecting bodies, keeps failures local, and preserves known input until verification', async () => {
    let notify!: IntersectionObserverCallback;
    const observed: Element[] = [];
    vi.stubGlobal('IntersectionObserver', class {
      constructor(callback: IntersectionObserverCallback) { notify = callback; }
      observe(node: Element) { observed.push(node); }
      disconnect() {}
    });
    const read = vi.fn(async () => {});
    const message = { id: 'input', role: 'user' as const, time: '', body: '', contentState: 'unloaded' as const,
      inputSource: { identityKind: 'queue', sourceKind: 'command', commandId: 'command', queueItemId: 'queue', deliveryMode: 'new-turn' as const } };
    const local: import('../../frontend/lib/runtime-adapter').LocalPromptSubmission = {
      sessionId: 'session-one', connectionGeneration: 1, commandId: 'command', queueItemId: 'queue',
      deliveryMode: 'new-turn', status: 'synchronizing', displayAsMessage: true, content: textPrompt('保留本地原文'),
    };
    const base = props({ isRunning: false, messages: [message], localSubmissions: [local], onHydrateEntries: read });
    const view = render(<WorkbenchView {...base} />);
    expect(read).not.toHaveBeenCalled();
    expect(screen.getAllByText('保留本地原文')).toHaveLength(1);
    expect(view.container.querySelector('[data-pending-message]')).toBeNull();
    expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
    act(() => notify([{ target: observed[0], isIntersecting: true }] as IntersectionObserverEntry[], {} as IntersectionObserver));
    await waitFor(() => expect(read).toHaveBeenCalledExactlyOnceWith(['input'], false));
    view.rerender(<WorkbenchView {...base} messages={[{ ...message, historyContextState: 'loading' }]} />);
    expect(screen.getAllByText('保留本地原文')).toHaveLength(1);
    expect(document.querySelector('[data-source-entry] > [role="status"]')).toBeNull();
    expect(view.container.querySelector('[data-source-entry="input"]')?.getAttribute('data-content-state')).toBe('loading');
    expect(view.container.querySelector('[data-source-entry="input"] > .user-turn')).toBeTruthy();
    view.rerender(<WorkbenchView {...base} messages={[{ ...message, contentState: 'error', contentError: '读取失败' }]} />);
    expect(screen.getAllByText('保留本地原文')).toHaveLength(1);
    expect(screen.getByLabelText('发送给 Pulsara')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '重试正文' }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  });

  it('does not request a final answer’s reasoning until its process is explicitly expanded', async () => {
    const observed: Array<{ node: Element; notify: IntersectionObserverCallback }> = [];
    vi.stubGlobal('IntersectionObserver', class {
      notify: IntersectionObserverCallback;
      constructor(callback: IntersectionObserverCallback) { this.notify = callback; }
      observe(node: Element) { observed.push({ node, notify: this.notify }); }
      disconnect() {}
    });
    const read = vi.fn(async () => {});
    render(<WorkbenchView {...props({ isRunning: false, messages: [{ ...answer('answer'), reasoningContentState: 'unloaded' }], onHydrateEntries: read })} />);
    expect(screen.getByText('正文 answer')).toBeTruthy();
    expect(read).not.toHaveBeenCalled();
    expect(observed).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    expect(observed).toHaveLength(1);
    act(() => observed[0].notify([{ target: observed[0].node, isIntersecting: true }] as IntersectionObserverEntry[], {} as IntersectionObserver));
    await waitFor(() => expect(read).toHaveBeenCalledExactlyOnceWith(['answer'], true));
  });

  it('keeps a tail containing only task records reachable without pretending the conversation is empty', () => {
    const read = vi.fn(async () => {});
    const view = render(<WorkbenchView {...props({ isRunning: false, messages: [], onLoadHistory: read,
      history: { ...history, windows: [{ ...history.windows[0], firstEntryId: undefined, lastEntryId: undefined, entryIds: ['task-entry'] }] } })} />);
    expect(view.container.querySelector('.history-boundary[role="status"]')).toBeTruthy();
    expect(screen.getByRole('button', { name: '加载更早记录' })).toBeTruthy();
    expect(view.container.querySelector('.is-welcome')).toBeNull();
    expect(read).not.toHaveBeenCalled();
  });

  it('keeps reading intent when new output arrives and follows only after an explicit return', () => {
    const base = props({ isRunning: false, messages: [answer('answer')] });
    const view = render(<WorkbenchView {...base} />);
    const thread = view.container.querySelector('.thread-scroll')! as HTMLElement;
    Object.defineProperty(thread, 'scrollHeight', { value: 2000, configurable: true });
    Object.defineProperty(thread, 'clientHeight', { value: 500, configurable: true });
    thread.scrollTop = 600;
    fireEvent.wheel(thread, { deltaY: -100 });
    fireEvent.scroll(thread);
    view.rerender(<WorkbenchView {...base} messages={[answer('answer'), answer('new', 'new-root')]} />);
    expect(thread.scrollTop).toBe(600);
    fireEvent.click(screen.getByRole('button', { name: '回到最新' }));
    expect(thread.scrollTop).toBe(2000);
    expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
  });

  it('places only context-backed compaction boundaries, never a latest summary outside the loaded window', () => {
    const base = props({ isRunning: false, messages: [answer('answer')], history,
      contextCompaction: { contextBindingRevisionId: 'binding', turnId: 'earlier', sourceThroughSequence: 1, adoptedAfterEntrySequence: 2, acceptedAt: '' } });
    const view = render(<WorkbenchView {...base} />);
    expect(screen.queryByRole('separator', { name: '上下文已压缩' })).toBeNull();
    view.rerender(<WorkbenchView {...base} history={{ ...history, compactions: [{ eventId: 'adoption', adoptedAfterEntrySequence: 2, displayBeforeEntryId: 'answer' }] }} />);
    expect(screen.queryByRole('separator', { name: '上下文已压缩' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    expect(screen.getAllByRole('separator', { name: '上下文已压缩' })).toHaveLength(1);
  });
});

describe('independent interruption timeline rows', () => {
  const notice = { ownerKind: 'EXECUTED_TURN' as const, ownerId: 'stopped-root', reason: 'USER_STOPPED',
    terminalAtUtc: '2026-10-18T00:00:00Z', displayAfterEntrySequence: 20, displayAfterEntryId: 'cell-result' };
  const window = { id: 'cell-result-window', firstEntryId: undefined, lastEntryId: undefined,
    entryIds: ['cell-result'], hasOlder: true, hasNewer: true, loading: false };

  it('shows a page with a hidden Cell result in its own window with both paging directions', async () => {
    const read = vi.fn(async () => {});
    render(<WorkbenchView {...props({ isRunning: false, messages: [], interruptionNotices: [notice], onLoadHistory: read,
      history: { hasOlder: true, loading: false, windows: [window] } })} />);
    expect(screen.getByRole('button', { name: '查看中断详情' })).toBeTruthy();
    expect(screen.getAllByRole('button', { name: '加载更早记录' })).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: '继续向后阅读' }));
    await waitFor(() => expect(read).toHaveBeenCalledWith('cell-result-window', 'newer'));
  });

  it('orders an independent notice by its exact retained window without attaching to an unrelated ROOT', () => {
    const messages = [
      { id: 'before', role: 'user' as const, body: '之前ROOT', time: '', entrySequence: 10, historyWindowId: 'before-window' },
      { id: 'after', role: 'user' as const, body: '之后ROOT', time: '', entrySequence: 30, historyWindowId: 'after-window' },
    ];
    const view = render(<ConversationMessages messages={messages} interruptionNotices={[notice]}
      outputOwnerKey="one" onReadToolOutput={vi.fn()} onNotify={vi.fn()}
      history={{ hasOlder: false, loading: false, windows: [
        { ...window, id: 'before-window', entryIds: ['before'], firstEntryId: 'before', lastEntryId: 'before', hasOlder: false },
        window,
        { ...window, id: 'after-window', entryIds: ['after'], firstEntryId: 'after', lastEntryId: 'after', hasNewer: false },
      ] }} />);
    const before = screen.getByText('之前ROOT'); const after = screen.getByText('之后ROOT'); const marker = screen.getByRole('button', { name: '查看中断详情' });
    expect(before.compareDocumentPosition(marker) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(marker.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(marker.closest('[data-source-entry]')?.getAttribute('data-source-entry')).toBe('cell-result');
    expect(view.container.querySelectorAll('[data-interruption-owner]')).toHaveLength(1);
  });
});

describe('activity and pending-input body demands', () => {

  it('retains reader-held known queue text during canonical and context hydration with no local submission', () => {
    render(<WorkbenchView {...props({ isRunning: false, localSubmissions: [], messages: [{
      id: 'consumed-entry', role: 'user', time: '', body: '', contentState: 'loading', historyContextState: 'loading',
      pendingContent: textPrompt('已知队列原文'), inputSource: { identityKind: 'queue', sourceKind: 'command', commandId: 'old-command', queueItemId: 'old-queue', deliveryMode: 'new-turn' },
    }] })} />);
    expect(screen.getAllByText('已知队列原文')).toHaveLength(1);
    expect(screen.getByText('本地已知内容')).toBeTruthy();
    expect(screen.queryByRole('region', { name: '等待处理的输入' })).toBeNull();
  });
});

it.each(['wheel', 'Home'])('restores the semantic anchor after an edge gesture with no scroll event: %s', async gesture => {
  const message = { id: 'kept', role: 'user' as const, time: '', body: '保持位置', historyWindowId: 'tail' };
  const history = { hasOlder: true, loading: false, windows: [{ id: 'tail', firstEntryId: 'kept', lastEntryId: 'kept', entryIds: ['kept'], hasOlder: true, hasNewer: false, loading: false }] };
  const base = props({ isRunning: false, messages: [message], history, onLoadHistory: vi.fn(async () => {}) });
  const view = render(<WorkbenchView {...base} />);
  const thread = view.container.querySelector('.thread-scroll')! as HTMLElement;
  vi.spyOn(thread, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 600, 500));
  const source = screen.getByText('保持位置').closest('article')!;
  let sourceTop = 20;
  vi.spyOn(source, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, sourceTop, 600, 80));
  if (gesture === 'wheel') fireEvent.wheel(thread, { deltaY: -100 });
  else fireEvent.keyDown(thread, { key: 'Home' });
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '加载更早记录' })); });
  sourceTop = 220;
  view.rerender(<WorkbenchView {...base} messages={[{ ...message, id: 'earlier', body: '更早内容' }, message]}
    history={{ ...history, windows: [{ ...history.windows[0], firstEntryId: 'earlier', entryIds: ['earlier', 'kept'] }] }} />);
  expect(thread.scrollTop).toBe(200);
});

describe('independent history context errors', () => {
  it('keeps messages and composer usable and retries boundary metadata even without an older page', async () => {
    const retry = vi.fn(async () => {});
    const reconnect = vi.fn();
    const history = { hasOlder: false, loading: false, error: '历史边界查询暂时失败', windows: [{
      id: 'tail', firstEntryId: 'answer', lastEntryId: 'answer', entryIds: ['answer'],
      hasOlder: false, hasNewer: false, loading: false,
    }] };
    const base = props({ isRunning: false, history, onLoadHistory: retry, onReconnect: reconnect,
      messages: [{ id: 'answer', role: 'assistant', assistantKind: 'terminal', rootFinal: true, time: '', body: '正常回复仍然可读' }] });
    const view = render(<WorkbenchView {...base} />);
    expect(screen.getByText('正常回复仍然可读')).toBeTruthy();
    expect(screen.getByLabelText('发送给 Pulsara').getAttribute('contenteditable')).toBe('true');
    expect(screen.getByRole('alert').textContent).toBe('历史边界查询暂时失败');
    fireEvent.click(screen.getByRole('button', { name: '重试历史上下文' }));
    await waitFor(() => expect(retry).toHaveBeenCalledExactlyOnceWith(undefined, 'older'));
    expect(reconnect).not.toHaveBeenCalled();
    view.rerender(<WorkbenchView {...base} history={{ ...history, error: undefined }} />);
    expect(screen.queryByRole('region', { name: '历史上下文读取失败' })).toBeNull();
    expect(screen.getByText('正常回复仍然可读')).toBeTruthy();
  });

  it('keeps a window error in its existing retry region without duplicating a global error', () => {
    render(<ConversationMessages messages={[{ id: 'answer', role: 'user', time: '', body: '正文' }]}
      outputOwnerKey="one" onReadToolOutput={vi.fn()} onNotify={vi.fn()} onLoadHistory={vi.fn(async () => {})}
      history={{ hasOlder: false, loading: false, error: '此页上下文读取失败', windows: [{
        id: 'tail', firstEntryId: 'answer', lastEntryId: 'answer', entryIds: ['answer'],
        hasOlder: false, hasNewer: false, loading: false, error: '此页上下文读取失败',
      }] }} />);
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '重试历史上下文' })).toBeNull();
  });
});

describe('source location disclosure demand', () => {
  const final = { id: 'final', role: 'assistant' as const, assistantKind: 'terminal' as const,
    historyGroupId: 'root', historyWindowId: 'tail', turnId: 'root', time: '', body: '最终回复正文', rootFinal: true,
    contentState: 'ready' as const, reasoningContentState: 'unloaded' as const, sourceEntryIds: ['final'] };
  const process = { id: 'process', role: 'assistant' as const, assistantKind: 'tool-request' as const,
    historyGroupId: 'root', historyWindowId: 'tail', turnId: 'root', time: '', body: '',
    contentState: 'unloaded' as const, sourceEntryIds: ['process', 'tool-result'],
    traces: [{ id: 'tool-call', kind: 'read' as const, title: '读取文件', subtitle: '已完成', toolName: 'read_file', status: 'completed' as const, resultEntryId: 'tool-result' }] };

  it('locates a final answer without expanding or hydrating its earlier tools and reasoning', async () => {
    const observe = vi.fn();
    vi.stubGlobal('IntersectionObserver', class { observe = observe; disconnect() {} });
    const hydrate = vi.fn(async () => {});
    const read = vi.fn(async () => {});
    const scroll = vi.fn();
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { value: scroll, configurable: true });
    const reference = { id: 'reference', role: 'user' as const, time: '', body: '', promptContent: { parts: [
      { type: 'annotation' as const, quote: final.body, source: { entry_id: 'final', start: 0, end: final.body.length } },
    ] } };
    const view = render(<WorkbenchView {...props({ isRunning: false, messages: [process, final, reference], onHydrateEntries: hydrate, onLocateAnnotation: read })} />);
    fireEvent.click(screen.getByRole('button', { name: '查看批注 1' }));
    fireEvent.click(await screen.findByRole('button', { name: '引用回复', hidden: true }));
    // Entry-level and exact-quote centering both target the final answer.
    await waitFor(() => expect(scroll).toHaveBeenCalledTimes(2));
    for (const scrolled of scroll.mock.instances as HTMLElement[]) expect(scrolled.textContent).toContain(final.body);
    expect(read).toHaveBeenCalledWith('final', expect.any(AbortSignal));
    expect(screen.getByText('最终回复正文', { selector: '[data-source-text]' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '展开处理过程' })).toBeTruthy();
    expect(view.container.querySelector('[data-source-entry="process"]')).toBeNull();
    expect(view.container.querySelector('[data-source-entry="final:process"]')).toBeNull();
    expect(observe).not.toHaveBeenCalled();
    expect(hydrate).not.toHaveBeenCalled();
    delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView;
  });

  it('still expands the process for an exact tool-result alias and preserves that choice when locating the final body', () => {
    const base = { messages: [{ ...process, contentState: 'ready' as const }, { ...final, reasoningContentState: 'ready' as const }],
      outputOwnerKey: 'one', onReadToolOutput: vi.fn(), onNotify: vi.fn() };
    const view = render(<ConversationMessages {...base} focusedEntry={{ sessionId: 'one', entryId: 'tool-result' }} />);
    expect(screen.getByRole('button', { name: '收起处理过程' })).toBeTruthy();
    expect(view.container.querySelector('[data-result-entry="tool-result"]')).toBeTruthy();
    view.rerender(<ConversationMessages {...base} focusedEntry={{ sessionId: 'one', entryId: 'final' }} />);
    expect(screen.getByRole('button', { name: '收起处理过程' })).toBeTruthy();
  });
});

it('keeps the same expanded tool card when its committed result arrives and rejects an old result read', async () => {
  let resolveOld!: (page: ToolOutputPage) => void;
  const read = vi.fn(() => new Promise<ToolOutputPage>(resolve => { resolveOld = resolve; }));
  const display = (resultEntryId?: string) => <WorkbenchView {...props({
    activeTurnId: 'turn-one', onReadToolOutput: read, messages: [{
      id: 'tool-request', turnId: 'turn-one', role: 'assistant', time: '', body: '', assistantKind: 'tool-request',
      traces: [{ id: 'call', kind: 'mcp', toolName: 'call_mcp_tool', title: '读取', subtitle: '',
        status: resultEntryId ? 'completed' : 'running', resultEntryId, resultText: resultEntryId ?? 'streamed output',
        outputBody: resultEntryId ? { available: true, sourceCoverage: 'COMPLETE', omitted: true } : undefined,
      }],
    }],
  })} />;
  const view = render(display());
  fireEvent.click(screen.getByRole('button', { name: '展开工具详情：call_mcp_tool' }));
  const button = screen.getByRole('button', { name: '收起工具详情：call_mcp_tool' });
  view.rerender(display('result-one'));
  expect(screen.getByRole('button', { name: '收起工具详情：call_mcp_tool' })).toBe(button);
  fireEvent.click(screen.getByRole('button', { name: '查看完整输出' }));
  view.rerender(display('result-two'));
  await act(async () => resolveOld({ resultEntryId: 'result-one', text: 'stale result page',
    position: { line: 1, charOffset: 0 },  }));
  expect(screen.queryByText('stale result page')).toBeNull();
  expect(screen.getByRole('button', { name: '收起工具详情：call_mcp_tool' })).toBe(button);
  expect(screen.getByRole('region', { name: '工具展示结果' }).textContent).toContain('result-two');
});

it('keeps a streamed final visible until exact canonical grouping and body reads finish', async () => {
  vi.stubGlobal('crypto', webcrypto);
  const text = '这段最终回复应当连续显示，直到正式记录准备好。';
  const bytes = Buffer.from(text);
  const digest = `sha256:${createHash('sha256').update(bytes).digest('hex')}`;
  let releaseContext!: () => void, releaseBody!: () => void;
  const contextGate = new Promise<void>(resolve => { releaseContext = resolve; });
  const bodyGate = new Promise<void>(resolve => { releaseBody = resolve; });
  const previous = [{ entry_id: 'request-before-final', turn_id: 'turn-final', entry_sequence: '1',
    entry_kind: 'ASSISTANT_TOOL_REQUEST', scope_kind: 'ROOT',
    blocks: [{ block_id: 'tool-block', block_kind: 'TOOL_CALL', tool_call_id: 'tool-before-final', tool_name: 'call_mcp_tool' }] },
  { entry_id: 'result-before-final', turn_id: 'turn-final', entry_sequence: '2', entry_kind: 'TOOL_RESULT', scope_kind: 'ROOT',
    content: { kind: 'INLINE', inline_content: Buffer.from('tool completed').toString('base64') },
    tool_result: { assistant_entry_id: 'request-before-final', tool_call_id: 'tool-before-final', result_state: 'SUCCESS' } }];
  const entry = { entry_id: 'final-entry', turn_id: 'turn-final', entry_sequence: '3',
    entry_kind: 'ASSISTANT_MESSAGE', scope_kind: 'ROOT', root_final: true, fork_eligible: true,
    blocks: [{ block_id: 'text-final', block_kind: 'TEXT', content: {
      kind: 'CANONICAL_BLOB', digest, size: String(bytes.length), codec: 'utf-8', media_type: 'text/plain',
    } }] };
  vi.stubGlobal('fetch', vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    let value: unknown;
    if (String(url).endsWith('/connections')) value = {
      connection_id: 'connection-final', connection_generation: 1, session_id: 'session-one', role: 'controller',
      snapshot: { snapshot: { session_id: 'session-one', writer_generation: '1', event_sequence_cut: '2',
        entries: previous, control: { active_turns: [{ turn_id: 'turn-final', scope_kind: 'ROOT', status: 'RUNNING' }] } } },
      live_hello: { live_owner_epoch: '1', live_revision: '1', live_snapshot: { events: [{
        live_revision: '1', event_type: 'TEXT_DELTA', draft_identity: 'draft-final',
        turn_id: 'turn-final', scope_kind: 'ROOT', payload: { text_delta: { delta: text } },
      }] } }, live_control_snapshot: { snapshot: {} },
    };
    else if (String(url).endsWith('/observe')) value = { observation: {
      through_event_sequence: '3', live_owner_epoch: '1', through_live_revision: '2',
      committed: [{ projection_kind: 'IMMUTABLE_ENTRY', entry },
        { projection_kind: 'CURRENT_CONTROL', current_control: { active_turns: [] } }],
      settlements: [{ kind: 'LIVE_GENERATION_COMMITTED', draft_identity: 'draft-final', committed_entry_id: 'final-entry' }],
    } };
    else if (String(url).endsWith('/history/context')) {
      const ids = JSON.parse(String(init?.body)).entry_ids as string[];
      if (ids.includes('final-entry')) await contextGate;
      value = { session_id: 'session-one', cut_sequence: '3', event_sequence_cut: '3', entry_ids: ids,
        groups: [{ owner_kind: 'EXECUTED_TURN', owner_id: 'turn-final', initial_entry_id: 'request-before-final' }],
        entry_contexts: ids.map(id => ({ entry_id: id, owner_kind: 'EXECUTED_TURN', owner_id: 'turn-final',
          segment_id: 'turn-final', segment_start_entry_id: 'request-before-final' })),
        tasks: [], batches: [], interruption_notices: [], compactions: [], };
    } else if (String(url).endsWith('/read-content')) {
      await bodyGate;
      value = { content: { digest, complete_size: String(bytes.length), offset_bytes: '0', content: bytes.toString('base64'), complete: true } };
    } else throw new Error(`Unexpected request: ${url}`);
    return new Response(JSON.stringify(value), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }));
  const connection = await new LocalHttpRuntimeAdapter().connect('session-one');
  await waitFor(() => expect(connection.current().messages[0].historyContextState).toBe('ready'));
  const display = () => <WorkbenchView {...props({ ...connection.current(),
    onHydrateEntries: async (ids, reasoning) => { await connection.hydrateEntries!(ids, undefined, reasoning); },
  })} />;
  const view = render(display());
  const unsubscribe = connection.subscribe(() => view.rerender(display()));
  try {
    expect(screen.getByText(text)).toBeTruthy();
    expect(screen.getByRole('button', { name: '展开工具详情：call_mcp_tool' })).toBeTruthy();
    await act(async () => { await connection.observe(); view.rerender(display()); });
    expect(connection.current().isRunning).toBe(false);
    expect(screen.getAllByText(text)).toHaveLength(1);
    expect(screen.queryByRole('button', { name: '复制回复' })).toBeNull();
    expect(screen.queryByRole('button', { name: '展开工具详情：call_mcp_tool' })).toBeNull();
    expect(view.container.querySelectorAll('.conversation-run')).toHaveLength(1);
    await act(async () => { releaseContext(); await contextGate; });
    await waitFor(() => expect(connection.current().messages.find(message => message.id === 'final-entry')?.historyContextState).toBe('ready'));
    expect(screen.getAllByText(text)).toHaveLength(1);
    await act(async () => { releaseBody(); await bodyGate; });
    await waitFor(() => expect(screen.getByRole('button', { name: '复制回复' })).toBeTruthy());
    expect(screen.getAllByText(text)).toHaveLength(1);
    expect(connection.current().messages.find(message => message.id === 'final-entry')).not.toHaveProperty('pendingAssistant');
  } finally { releaseContext(); releaseBody(); unsubscribe(); }
});

it('keeps tail-follow aligned while queue animations resize the viewport between stream updates', () => {
  const observations = new Map<Element, () => void>();
  vi.stubGlobal('ResizeObserver', class {
    constructor(private callback: () => void) {}
    observe(node: Element) { observations.set(node, this.callback); }
    disconnect() {} unobserve() {}
  });
  const view = render(<WorkbenchView {...props({ activeTurnId: 'turn-one', messages: [{
    id: 'prompt', turnId: 'turn-one', role: 'user', time: '', body: '开始处理',
  }] })} />);
  const thread = view.container.querySelector('.thread-scroll')! as HTMLElement;
  let viewportHeight = 500, top = 1500;
  Object.defineProperties(thread, {
    scrollHeight: { value: 2000, configurable: true },
    clientHeight: { get: () => viewportHeight },
    scrollTop: { get: () => top, set: value => { top = Math.max(0, Math.min(2000 - viewportHeight, value)); } },
  });
  const resizeViewport = () => observations.get(thread)?.();
  // Queue admission animates the composer without changing the message column.
  viewportHeight = 380;
  act(resizeViewport);
  expect(top).toBe(1620);
  expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
  // The first thinking delta arrives while the same queue animation is active.
  view.rerender(<WorkbenchView {...props({ activeTurnId: 'turn-one', messages: [
    { id: 'prompt', turnId: 'turn-one', role: 'user', time: '', body: '开始处理' },
    { id: 'live', turnId: 'turn-one', role: 'assistant', assistantKind: 'live',
      time: '', body: '', status: 'running', reasoning: [{ id: 'reason', kind: 'full', body: '先检查', active: true }] },
  ] })} />);
  viewportHeight = 320;
  act(resizeViewport);
  expect(top).toBe(1680);
  // A reader who scrolls away keeps that intent through later viewport changes.
  fireEvent.wheel(thread, { deltaY: -100 });
  top = 900;
  fireEvent.scroll(thread);
  viewportHeight = 500;
  act(resizeViewport);
  expect(top).toBe(900);
  expect(screen.getByRole('button', { name: '回到最新' })).toBeTruthy();
});

it('restores explicit process, tool and reasoning choices after their history page is reread', () => {
 const messages: ComponentProps<typeof WorkbenchView>['messages']=[
  {id:'process',historyGroupId:'segment:one',role:'assistant',assistantKind:'tool-request',turnId:'turn-one',time:'',body:'处理中',reasoning:[{id:'reason',kind:'full',body:'思考正文'}],traces:[{id:'tool',kind:'mcp',toolName:'call_mcp_tool',title:'读取',subtitle:'完成',status:'completed',resultText:'tool body'}]},
  {id:'answer',historyGroupId:'segment:one',role:'assistant',assistantKind:'terminal',turnId:'turn-one',rootFinal:true,time:'',body:'最终正文'},
 ];
 const base=props({messages,isRunning:false});
 const view=render(<WorkbenchView {...base}/>);
 fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
 fireEvent.click(screen.getByRole('button',{name:'展开工具详情：call_mcp_tool'}));
 fireEvent.click(screen.getByRole('button',{name:'展开思考'}));
 view.rerender(<WorkbenchView {...base} messages={[]}/>);
 expect(screen.queryByText('tool body')).toBeNull();
 view.rerender(<WorkbenchView {...base} messages={messages.map(message=>({...message,historyWindowId:'reread-window'}))}/>);
 expect(screen.getByRole('button',{name:'收起处理过程'})).toBeTruthy();
 expect(screen.getByRole('button',{name:'收起工具详情：call_mcp_tool'})).toBeTruthy();
 expect(screen.getByRole('button',{name:'收起思考'})).toBeTruthy();
 view.rerender(<WorkbenchView {...base} session={{...base.session,id:'other-session'}}/>);
 expect(screen.getByRole('button',{name:'展开处理过程'})).toBeTruthy();
});

it('reports viewport working-set interests through the existing thread scroll owner', async () => {
 const retain=vi.fn();
 const view=render(<WorkbenchView {...props({onRetainHistory:retain,isRunning:false,messages:[{id:'visible',role:'user',body:'可见正文',time:''},{id:'far',role:'user',body:'远处正文',time:''}]})}/>);
 const thread=view.container.querySelector<HTMLElement>('.thread-scroll')!;
 vi.spyOn(thread,'getBoundingClientRect').mockReturnValue(new DOMRect(0,0,600,400));
 for(const node of thread.querySelectorAll<HTMLElement>('[data-source-entry]')) vi.spyOn(node,'getBoundingClientRect').mockReturnValue(new DOMRect(0,node.dataset.sourceEntry==='visible'?20:4000,600,80));
 fireEvent.scroll(thread);
 await waitFor(()=>expect(retain).toHaveBeenCalledWith(expect.objectContaining({visibleEntryIds:['visible'],pinnedEntryIds:[]})));
 retain.mockClear();
 view.rerender(<WorkbenchView {...props({onRetainHistory:retain,isRunning:false,messages:[
  {id:'collapsed:one',turnId:'same',historyGroupId:'same',role:'assistant',body:'hidden one',time:''},
  {id:'collapsed:two',turnId:'same',historyGroupId:'same',role:'assistant',body:'hidden two',time:''},
 ]})}/>);
 const header=thread.querySelector<HTMLElement>('[data-history-entry]')!;
 expect(header.dataset.historyEntryAliases).toBe('collapsed:one collapsed:two');
 expect(thread.querySelector('[data-source-entry="collapsed:one"]')).toBeNull();
 vi.spyOn(header,'getBoundingClientRect').mockReturnValue(new DOMRect(0,20,600,30));
 fireEvent.scroll(thread);
 await waitFor(()=>expect(retain).toHaveBeenCalledWith(expect.objectContaining({visibleEntryIds:['collapsed:one'],pinnedEntryIds:[]})));
});

it('keeps repeated tool-call and live reasoning IDs isolated by their canonical assistant owner on reread', () => {
 const makeMessages=(owner:string):ComponentProps<typeof WorkbenchView>['messages']=>[
  {id:`process:${owner}`,historyGroupId:`segment:${owner}`,role:'assistant',assistantKind:'tool-request',turnId:`turn:${owner}`,time:'',body:'处理中',reasoning:[{id:'reasoning:0',kind:'full',body:'思考正文'}],traces:[{id:'call_1',kind:'mcp',toolName:'call_mcp_tool',title:'读取',subtitle:'完成',status:'completed',resultText:'tool body'}]},
  {id:`answer:${owner}`,historyGroupId:`segment:${owner}`,role:'assistant',assistantKind:'terminal',turnId:`turn:${owner}`,rootFinal:true,time:'',body:'最终正文'},
 ];
 const base=props({isRunning:false,messages:makeMessages('a')});
 const view=render(<WorkbenchView {...base}/>);
 fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
 fireEvent.click(screen.getByRole('button',{name:'展开工具详情：call_mcp_tool'}));
 fireEvent.click(screen.getByRole('button',{name:'展开思考'}));
 view.rerender(<WorkbenchView {...base} messages={makeMessages('b')}/>);
 fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
 expect(screen.getByRole('button',{name:'展开工具详情：call_mcp_tool'})).toBeTruthy();
 expect(screen.getByRole('button',{name:'展开思考'})).toBeTruthy();
 fireEvent.click(screen.getByRole('button',{name:'展开工具详情：call_mcp_tool'}));
 fireEvent.click(screen.getByRole('button',{name:'收起工具详情：call_mcp_tool'}));
 view.rerender(<WorkbenchView {...base} messages={makeMessages('a')}/>);
 expect(screen.getByRole('button',{name:'收起工具详情：call_mcp_tool'})).toBeTruthy();
 expect(screen.getByRole('button',{name:'收起思考'})).toBeTruthy();
 view.rerender(<WorkbenchView {...base} messages={makeMessages('b')}/>);
 expect(screen.getByRole('button',{name:'展开工具详情：call_mcp_tool'})).toBeTruthy();
 expect(screen.getByRole('button',{name:'展开思考'})).toBeTruthy();
});

it('follows an automatically open tail process and its tool, then yields to upward reading', () => {
  let resizeColumn: () => void = () => {};
  vi.stubGlobal('ResizeObserver', class {
    constructor(private callback: () => void) {}
    observe(node: Element) {if (node.classList.contains('thread-column')) resizeColumn=this.callback;}
    disconnect() {} unobserve() {}
  });
  const messages: ComponentProps<typeof WorkbenchView>['messages']=[
    {id:'process',role:'assistant',assistantKind:'tool-request',turnId:'turn-one',time:'',body:'处理中',traces:[
      {id:'tool',kind:'mcp',toolName:'call_mcp_tool',title:'读取',subtitle:'完成',status:'completed',resultText:'tool body'},
    ]},
  ];
  const base=props({messages,isRunning:true,activeTurnId:'turn-one'});
  const view=render(<WorkbenchView {...base}/>);
  const thread=view.container.querySelector('.thread-scroll')! as HTMLElement;
  let height=1000, top=600;
  Object.defineProperties(thread,{scrollHeight:{get:()=>height},clientHeight:{get:()=>400},scrollTop:{get:()=>top,set:value=>{top=Math.max(0,Math.min(height-400,value));},configurable:true}});
  vi.spyOn(thread,'getBoundingClientRect').mockReturnValue(new DOMRect(0,0,600,400));
  expect(screen.getByRole('button',{name:'收起处理过程'})).toBeTruthy();
  height=1500;act(()=>resizeColumn());
  expect(top).toBe(1100);
  expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
  const tool=screen.getByRole('button',{name:'展开工具详情：call_mcp_tool'});
  vi.spyOn(tool,'getBoundingClientRect').mockImplementation(()=>new DOMRect(0,800-top,600,24));
  fireEvent.click(tool);
  height=1800;act(()=>resizeColumn());
  expect(top).toBe(1400);
  fireEvent.wheel(thread, {deltaY: -.25});
  top = 1399.75; fireEvent.scroll(thread); fireEvent.pointerUp(thread);
  // A resize-induced scroll event must not silently re-enable following.
  fireEvent.scroll(thread);height=1900;act(()=>resizeColumn());
  expect(top).toBe(1399.75);
  fireEvent.click(screen.getByRole('button',{name:'回到最新'}));
  expect(top).toBe(1500);
  height=2100;act(()=>resizeColumn());
  expect(top).toBe(1700);
});

it('releases a closed process after its drawer finishes without hydrating exiting bodies', async () => {
  const observed: Array<{node:Element,notify:IntersectionObserverCallback}>=[];
  vi.stubGlobal('IntersectionObserver',class {
    constructor(private notify:IntersectionObserverCallback) {}
    observe(node:Element){observed.push({node,notify:this.notify});} disconnect(){}
  });
  const hydrate=vi.fn(async()=>{});
  const view=render(<WorkbenchView {...props({isRunning:false,onHydrateEntries:hydrate,messages:[
    {id:'reasoning',role:'assistant',assistantKind:'progress',turnId:'turn-one',time:'',body:'进展正文',contentState:'ready',reasoningContentState:'unloaded'},
    {id:'final',role:'assistant',assistantKind:'terminal',turnId:'turn-one',rootFinal:true,time:'',body:'最终正文'},
  ]})}/>);
  fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
  const host=view.container.querySelector('[data-source-entry="reasoning"]')!;
  expect(host.querySelector('.history-content-status[role="status"]')).toBeTruthy();
  const drawer = view.container.querySelector('.conversation-run__drawer')!;
  let finish!: () => void;
  const finished = new Promise<void>(resolve => { finish = resolve; });
  Object.defineProperty(drawer, 'getAnimations', { value: () => [{ finished }] });
  fireEvent.click(screen.getByRole('button',{name:'收起处理过程'}));
  expect(host.isConnected).toBe(true);
  expect(drawer.hasAttribute('inert')).toBe(true);
  expect(view.container.querySelectorAll('.conversation-run__drawer')).toHaveLength(1);
  act(()=>observed.forEach(item=>item.notify([{target:item.node,isIntersecting:true}] as IntersectionObserverEntry[],{} as IntersectionObserver)));
  expect(hydrate).not.toHaveBeenCalled();
  await act(async () => finish());
  expect(host.isConnected).toBe(false);
  expect(drawer.querySelector('.conversation-run__step')).toBeNull();
  expect(screen.getByText('最终正文')).toBeTruthy();
});

it('keeps tail following when clicking a file reference popover', () => {
  let resizeColumn: () => void = () => {};
  vi.stubGlobal('ResizeObserver', class {
    constructor(private callback: () => void) {}
    observe(node: Element) { if (node.classList.contains('thread-column')) resizeColumn = this.callback; }
    disconnect() {} unobserve() {}
  });
  const view = render(<WorkbenchView {...props({ isRunning: false, messages: [
    { id: 'file-user', role: 'user', time: '', body: '【本地文件："/project/notes.md"】看看这个文件', promptContent: { parts: [{ type: 'text', text: '【本地文件："/project/notes.md"】看看这个文件' }] } },
    { id: 'file-answer', role: 'assistant', assistantKind: 'terminal', rootFinal: true, time: '', body: '已找到。' },
  ] })} />);
  const thread = view.container.querySelector('.thread-scroll')! as HTMLElement;
  let height = 1000, top = 600;
  Object.defineProperties(thread, {
    scrollHeight: { get: () => height }, clientHeight: { get: () => 400 },
    scrollTop: { get: () => top, set: value => { top = Math.max(0, Math.min(height - 400, value)); } },
  });
  fireEvent.click(screen.getByRole('button', { name: '文件：notes.md' }));
  expect(screen.getByRole('group', { name: '文件引用详情' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
  height = 1200; act(() => resizeColumn());
  expect(top).toBe(800);
});

it('resumes tail following on a downward gesture at the bottom even without a scroll event', async () => {
  const view = render(<WorkbenchView {...props({ isRunning: false, messages: [
    { id: 'process-edge', role: 'assistant', assistantKind: 'progress', turnId: 'turn-edge', time: '', body: '处理中' },
    { id: 'answer-edge', role: 'assistant', assistantKind: 'terminal', turnId: 'turn-edge', rootFinal: true, time: '', body: '正文' },
  ] })} />);
  const thread = view.container.querySelector('.thread-scroll')! as HTMLElement;
  let top = 600;
  Object.defineProperties(thread, {
    scrollHeight: { get: () => 1000 }, clientHeight: { get: () => 400 },
    scrollTop: { get: () => top, set: value => { top = Math.max(0, Math.min(600, value)); } },
  });
  // Tiny upward input changes intent; visible latest keeps the button hidden.
  fireEvent.wheel(thread, {deltaY: -.25});
  fireEvent.pointerUp(thread);
  expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
  fireEvent.wheel(thread, { deltaY: 100 });
  await waitFor(() => expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull());
  expect(top).toBe(600);
});

it('keeps tail-follow while scrolling a contained plan document, including its edges', async () => {
  const view = render(<WorkbenchView {...props({isRunning: false, interaction: {id: 'plan-scroll', kind: 'plan-draft', workflowId: 'workflow', workflowRevision: 1}, onReadInteraction: async () => ({kind: 'plan-draft', body: '## Long plan\n\n1. first\n2. second'})})} />);
  await screen.findByRole('heading', {name: 'Long plan'});
  const thread = view.container.querySelector('.thread-scroll')! as HTMLElement;
  const plan = view.container.querySelector('.plan-draft-body')! as HTMLElement;
  plan.style.overflowY = 'auto'; plan.style.overscrollBehaviorY = 'contain';
  Object.defineProperties(thread, {scrollHeight: {value: 2000, configurable: true}, clientHeight: {value: 500, configurable: true}});
  Object.defineProperties(plan, {scrollHeight: {value: 1000, configurable: true}, clientHeight: {value: 300, configurable: true}});
  thread.scrollTop = 1500;
  for (const top of [200, 0]) {
    plan.scrollTop = top;
    fireEvent.wheel(plan.querySelector('li')!, {deltaY: -100});
    fireEvent.scroll(plan);
    expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
    expect(thread.scrollTop).toBe(1500);
  }
  fireEvent.click(screen.getByRole('button', {name: '提出修改'}));
  fireEvent.keyDown(screen.getByRole('textbox', {name: '你想调整哪里？'}), {key: 'ArrowUp'});
  expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
  fireEvent.wheel(thread, {deltaY: -100});
  expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
  thread.scrollTop -= 100; fireEvent.scroll(thread);
  expect(screen.getByRole('button', {name: '回到最新'})).toBeTruthy();
});

it('retains the preparation layout until a live draft actually contains activity', () => {
  const base = props({isRunning:true,activeTurnId:'turn-empty',messages:[]});
  const view = render(<WorkbenchView {...base} />);
  const waiting = screen.getByRole('article', {name:'Pulsara 处理状态'});
  view.rerender(<WorkbenchView {...base} messages={[{id:'live-empty',turnId:'turn-empty',role:'assistant',assistantKind:'live',status:'running',time:'',body:''}]} />);
  expect(screen.getByRole('article', {name:'Pulsara 处理状态'})).toBe(waiting);
  expect(view.container.querySelector('.conversation-run')).toBeNull();
  view.rerender(<WorkbenchView {...base} messages={[{id:'live-empty',turnId:'turn-empty',role:'assistant',assistantKind:'live',status:'running',time:'',body:'开始分析'}]} />);
  expect(screen.queryByRole('article', {name:'Pulsara 处理状态'})).toBeNull();
  expect(screen.getByText('开始分析')).toBeTruthy();
  expect(view.container.querySelector('.response-actions')).toBeNull();
});

it('preserves thought beside commentary throughout canonical reasoning hydration', () => {
  const reason = [{id:'reason',kind:'full' as const,body:'核对数据口径'}];
  const message = {id:'entry',turnId:'turn-one',role:'assistant' as const,assistantKind:'progress' as const,status:'completed' as const,
    time:'',body:'接下来分析趋势',historyContextState:'ready' as const,contentState:'ready' as const,reasoningContentState:'unloaded' as const,
    pendingAssistant:{body:'接下来分析趋势',reasoning:reason}};
  const base = props({isRunning:true,activeTurnId:'turn-one'});
  const view = render(<WorkbenchView {...base} messages={[message]} />);
  expect(screen.getByText('核对数据口径')).toBeTruthy();
  expect(screen.getByText(message.body)).toBeTruthy();
  expect(view.container.querySelector('.history-content-status')).toBeNull();
  const run = view.container.querySelector('.conversation-run');
  view.rerender(<WorkbenchView {...base} messages={[{...message,pendingAssistant:undefined,reasoning:reason,reasoningContentState:'ready'}]} />);
  expect(screen.getByText('核对数据口径')).toBeTruthy();
  expect(view.container.querySelector('.conversation-run')).toBe(run);
});

it('keeps old-band bottom distinct from latest and leaves the old band in place when return-latest fails', async () => {
  const latest = vi.fn().mockRejectedValue(new Error('暂时无法读取'));
  const notify = vi.fn();
  const history = {atLatest:false, readingOwner:{}, hasOlder:false, loading:false, windows:[{
    id:'old',entryIds:['old'],firstEntryId:'old',lastEntryId:'old',hasOlder:false,hasNewer:true,loading:false,
  }]};
  const view = render(<WorkbenchView {...props({history,isRunning:true,activeTurnId:'running',contextCompactionInProgress:true,
    messages:[{id:'old',role:'user',time:'',body:'旧位置'}],onReadLatestHistory:latest,onNotify:notify,
    localSubmissions:[{sessionId:'session-one',connectionGeneration:1,commandId:'sending',status:'sending',displayAsMessage:true,deliveryMode:'new-turn',content:textPrompt('远处待发送输入')}],
  })} />);
  const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
  Object.defineProperty(thread,'scrollHeight',{value:1000,configurable:true});
  Object.defineProperty(thread,'clientHeight',{value:500,configurable:true});
  thread.scrollTop = 500;
  fireEvent.wheel(thread,{deltaY:100}); fireEvent.scroll(thread);
  expect(screen.getByRole('button',{name:'回到最新'})).toBeTruthy();
  expect(screen.queryByText('远处待发送输入')).toBeNull();
  expect(screen.queryByLabelText('Pulsara 处理状态')).toBeNull();
  expect(view.container.querySelector('.context-compaction-divider--progress')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'回到最新'}));
  await waitFor(() => expect(notify).toHaveBeenCalledWith(expect.any(String),'暂时无法读取','warning'));
  expect(screen.getByText('旧位置')).toBeTruthy();
  expect(thread.scrollTop).toBe(500);
  expect(screen.getByRole('button',{name:'回到最新'})).toBeTruthy();
});

it('keeps forward loading and retry at the bottom edge only', async () => {
  const load = vi.fn(async () => {});
  const window = {id:'old',entryIds:['old'],hasOlder:true,hasNewer:true,loading:true,boundaryDirection:'newer' as const};
  const base = {messages:[{id:'old',role:'user' as const,body:'旧位置',time:''}],outputOwnerKey:'session',onReadToolOutput:vi.fn(),onNotify:vi.fn(),onLoadHistory:load};
  const view = render(<ConversationMessages {...base} history={{hasOlder:true,loading:true,windows:[window]}} />);
  expect(document.querySelectorAll('.history-boundary [role="status"]')).toHaveLength(1);
  expect(within(screen.getByRole('region',{name:'后续消息'})).getByRole('status')).toBeTruthy();
  view.rerender(<ConversationMessages {...base} history={{hasOlder:true,loading:false,windows:[{...window,loading:false,error:'后续读取失败'}]}} />);
  expect(within(screen.getByRole('region',{name:'较早记录'})).queryByRole('alert')).toBeNull();
  fireEvent.click(within(screen.getByRole('region',{name:'后续消息'})).getByRole('button',{name:'重试'}));
  await waitFor(() => expect(load).toHaveBeenCalledExactlyOnceWith('old','newer'));
});

it('preserves the selected response DOM when cache-page identity changes around the reading band', () => {
  const messages = [{id:'answer',historyGroupId:'group',historyWindowId:'first-page',turnId:'turn',role:'assistant' as const,assistantKind:'terminal' as const,rootFinal:true,time:'',body:'选中的正文保持不变。'}];
  const base = props({messages,isRunning:false});
  const view = render(<WorkbenchView {...base} />);
  const element = screen.getByText('选中的正文保持不变。');
  const range = document.createRange(); range.selectNodeContents(element);
  window.getSelection()!.removeAllRanges(); window.getSelection()!.addRange(range);
  view.rerender(<WorkbenchView {...base} messages={messages.map(message => ({...message,historyWindowId:'retained-page'}))} />);
  expect(screen.getByText('选中的正文保持不变。')).toBe(element);
  expect(window.getSelection()!.toString()).toBe('选中的正文保持不变。');
  window.getSelection()!.removeAllRanges();
});


describe('long turn process reading', () => {
  const step = (n: number): ComponentProps<typeof WorkbenchView>['messages'][number] => ({
    id: `step:${n}`, turnId: 'long-turn', historyGroupId: `epoch:${Math.floor(n / 100)}`,
    historyWindowId: 'band', entryOwnerKind: 'EXECUTED_TURN', role: 'assistant',
    assistantKind: 'terminal', time: '', body: `过程 ${n}`, entrySequence: n,
  });
  const final = { ...step(1001), id: 'long-final', rootFinal: true, body: '长任务最终答案' };
  const common = { outputOwnerKey: 'session-one', onReadToolOutput: vi.fn(), onNotify: vi.fn() };

  it('keeps a thousand-step turn across several compactions in one fold, with no hidden per-entry shells', () => {
    const messages = [...Array.from({ length: 1000 }, (_, i) => step(i + 1)), final];
    const compactions = [100, 500, 900].map(n => ({ eventId: `compact:${n}`, adoptedAfterEntrySequence: n, displayAfterEntryId: `step:${n}` }));
    const view = render(<ConversationMessages {...common} messages={messages} history={{ hasOlder: false, loading: false, windows: [], compactions }} />);
    expect(screen.getAllByRole('button', { name: '展开处理过程' })).toHaveLength(1);
    expect(view.container.querySelectorAll('.conversation-run__step, .conversation-run__disclosure')).toHaveLength(0);
    expect(screen.queryByText('过程 1')).toBeNull();
    expect(screen.getByText(final.body)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    expect(screen.getAllByRole('separator', { name: '上下文已压缩' })).toHaveLength(3);
    const text = view.container.textContent!;
    expect(text.indexOf('过程 100')).toBeLessThan(text.indexOf('上下文已压缩'));
    expect(text.indexOf('上下文已压缩')).toBeLessThan(text.indexOf('过程 101'));
  });

  it.each(['scroll', 'selection', 'offscreen-final'] as const)('keeps the middle process open on completion after %s', mode => {
    const base = props({ activeTurnId: 'long-turn', messages: [step(500), step(501)] });
    const view = render(<WorkbenchView {...base} />);
    const process = view.container.querySelector('.conversation-run');
    const text = screen.getByText('过程 500');
    const thread = view.container.querySelector('.thread-scroll')!;
    if (mode === 'selection') {
      vi.spyOn(Range.prototype, 'getClientRects').mockReturnValue([new DOMRect(0, 20, 100, 20)] as unknown as DOMRectList);
      const range = document.createRange(); range.selectNodeContents(text);
      const selection = document.getSelection()!; selection.removeAllRanges(); selection.addRange(range);
      fireEvent(document, new Event('selectionchange'));
    } else fireEvent.wheel(thread, { deltaY: -100 });
    view.rerender(<WorkbenchView {...base} isRunning={false} messages={mode === 'offscreen-final' ? [step(500), step(501)] : [step(500), step(501), final]} />);
    expect(view.container.querySelector('.conversation-run')).toBe(process);
    expect(screen.getByRole('button', { name: '收起处理过程' })).toBeTruthy();
    expect(screen.getByText('过程 500')).toBe(text);
    if (mode === 'selection') {
      expect(document.getSelection()?.toString()).toBe('过程 500');
      document.getSelection()?.removeAllRanges();
    }
  });

  it('does not collapse merely because execution stops without a final', () => {
    const base = props({ activeTurnId: 'long-turn', messages: [step(500)] });
    const view = render(<WorkbenchView {...base} />);
    view.rerender(<WorkbenchView {...base} isRunning={false} />);
    expect(screen.getByText('过程 500')).toBeTruthy();
    expect(screen.getByRole('button', { name: '收起处理过程' })).toBeTruthy();
  });

  it('opens only after the final-window read succeeds and preserves the closed process on failure', async () => {
    let resolve!: () => void, reject!: (error: Error) => void;
    const read = vi.fn(() => new Promise<void>((done, fail) => { resolve = done; reject = fail; }));
    const notify = vi.fn();
    const base = props({ isRunning: false, messages: [step(900), final], onReadProcessEnd: read, onNotify: notify });
    const view = render(<WorkbenchView {...base} />);
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    expect(read).toHaveBeenCalledWith(final.id, expect.any(AbortSignal));
    expect(screen.queryByText('过程 900')).toBeNull();
    await act(async () => reject(new Error('窗口读取失败')));
    expect(notify).toHaveBeenCalledWith(expect.any(String), '窗口读取失败', 'warning');
    expect(screen.getByRole('button', { name: '展开处理过程' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
    view.rerender(<WorkbenchView {...base} messages={[step(999), final]} />);
    await act(async () => resolve());
    expect(screen.getByRole('button', { name: '收起处理过程' })).toBeTruthy();
    expect(screen.getByText('过程 999')).toBeTruthy();
    expect(screen.queryByText('过程 900')).toBeNull();
  });

  it('keeps a completed turn mounted when navigation retires an earlier turn interruption', async () => {
    let resolve!: () => void;
    const read = vi.fn(() => new Promise<void>(done => { resolve = done; }));
    const stopped = { ...step(1), id: 'stopped', turnId: 'previous-turn', body: '之前的任务' };
    const notice = { ownerKind: 'EXECUTED_TURN' as const, ownerId: 'previous-turn', reason: 'USER_STOPPED',
      terminalAtUtc: '2026-10-22T00:00:00Z', displayAfterEntrySequence: 1, displayAfterEntryId: 'stopped', displayAfterMessageId: 'stopped' };
    const base = props({ isRunning: false, messages: [stopped, step(900), final], interruptionNotices: [notice], onReadProcessEnd: read });
    const view = render(<WorkbenchView {...base} />);
    const button = screen.getAllByRole('button', { name: '展开处理过程' }).at(-1)!;
    const run = button.closest('.conversation-run');
    fireEvent.click(button);
    view.rerender(<WorkbenchView {...base} messages={[step(999), final]} interruptionNotices={[]} />);
    await act(async () => resolve());
    expect(screen.getByRole('button', { name: '收起处理过程' }).closest('.conversation-run')).toBe(run);
    expect(screen.getByText('过程 999')).toBeTruthy();
  });

  it('cancels a pending automatic collapse when the reader scrolls, even if the read resolves late', async () => {
    let resolve!: () => void;
    const read = vi.fn(() => new Promise<void>(done => { resolve = done; }));
    const notify = vi.fn();
    const base = props({ activeTurnId: 'long-turn', messages: [step(999)], onReadProcessEnd: read, onNotify: notify });
    const view = render(<WorkbenchView {...base} />);
    view.rerender(<WorkbenchView {...base} isRunning={false} messages={[step(999), final]} />);
    expect(read).toHaveBeenCalledOnce();
    fireEvent.wheel(view.container.querySelector('.thread-scroll')!, { deltaY: -100 });
    expect(read.mock.calls[0][1].aborted).toBe(true);
    await act(async () => resolve());
    expect(screen.getByRole('button', { name: '收起处理过程' })).toBeTruthy();
    expect(screen.getByText('过程 999')).toBeTruthy();
    expect(notify).not.toHaveBeenCalled();
  });

  it('cancels automatic collapse when a new turn starts before its window finishes', async () => {
    let resolve!: () => void;
    const read = vi.fn(() => new Promise<void>(done => { resolve = done; }));
    const base = props({ activeTurnId: 'long-turn', messages: [step(999)], onReadProcessEnd: read });
    const view = render(<WorkbenchView {...base} />);
    view.rerender(<WorkbenchView {...base} isRunning={false} messages={[step(999), final]} />);
    expect(read).toHaveBeenCalledOnce();
    const next = { ...step(1002), turnId: 'next-turn', body: '新任务正在执行' };
    view.rerender(<WorkbenchView {...base} activeTurnId="next-turn" messages={[step(999), final, next]} />);
    expect(read.mock.calls[0][1].aborted).toBe(true);
    await act(async () => resolve());
    expect(screen.getByText(next.body)).toBeTruthy();
    expect(screen.getByText('过程 999')).toBeTruthy();
  });

  it('keeps post-answer compactions after a standalone final without inventing an empty process', () => {
    render(<ConversationMessages {...common} messages={[final]} history={{ hasOlder: false, loading: false, windows: [],
      compactions: [1, 2].map(n => ({ eventId: `after-final:${n}`, adoptedAfterEntrySequence: 1001, displayAfterEntryId: final.id })) }} />);
    expect(screen.queryByRole('button', { name: '展开处理过程' })).toBeNull();
    const divider = screen.getByRole('separator', { name: '上下文已压缩 · 2 次' });
    expect(screen.getByText(final.body).compareDocumentPosition(divider) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it.each(['same-edge', 'adjacent-slots', 'duplicate-event', 'separate-content'] as const)('groups compactions by visual slot: %s', kind => {
    const first = { eventId: 'compact-a', adoptedAfterEntrySequence: 500, displayAfterEntryId: 'step:500' };
    const second = kind === 'duplicate-event' ? first : kind === 'adjacent-slots'
      ? { eventId: 'compact-b', adoptedAfterEntrySequence: 500, displayBeforeEntryId: 'step:501' }
      : { eventId: 'compact-b', adoptedAfterEntrySequence: kind === 'separate-content' ? 501 : 500, displayAfterEntryId: kind === 'separate-content' ? 'step:501' : 'step:500' };
    const view = render(<ConversationMessages {...common} messages={[step(500), step(501)]} activeTurnId="long-turn" isRunning
      history={{ hasOlder: false, loading: false, windows: [], compactions: [first, second] }} />);
    const separators = screen.getAllByRole('separator', { name: /上下文已压缩/ });
    expect(separators).toHaveLength(kind === 'separate-content' ? 2 : 1);
    if (kind === 'same-edge' || kind === 'adjacent-slots') expect(separators[0].textContent?.match(/[0-9]+/g)?.map(Number)).toEqual([2]);
    if (kind === 'duplicate-event') expect(separators[0].textContent?.match(/[0-9]+/g)).toBeNull();
    expect(view.container.querySelectorAll('.conversation-run')).toHaveLength(1);
    expect(screen.getByText('过程 500').compareDocumentPosition(separators[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

it.each(['wheel', 'scrollbar', 'native-scrollbar', 'shift-space'] as const)(
  'releases tail-follow for a tiny upward %s movement and resumes in the downward 48px return zone', async gesture => {
    const observations = new Map<Element, () => void>();
    vi.stubGlobal('ResizeObserver', class {
      constructor(private callback: () => void) {}
      observe(node: Element) { observations.set(node, this.callback); }
      disconnect() {} unobserve() {}
    });
    const base = props({ isRunning: false, messages: [
      { id: 'tiny-scroll-answer', role: 'assistant', time: '', body: '阅读正文' },
    ] });
    const view = render(<WorkbenchView {...base} />);
    const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
    let height = 1000, top = 600;
    Object.defineProperties(thread, {
      scrollHeight: { get: () => height }, clientHeight: { get: () => 400 },
      scrollTop: { get: () => top, set: value => { top = Math.max(0, Math.min(height - 400, value)); } },
    });
    view.rerender(<WorkbenchView {...base} />);
    if (gesture === 'wheel') fireEvent.wheel(thread, { deltaY: -.25 });
    if (gesture === 'scrollbar') fireEvent.pointerDown(thread);
    if (gesture === 'shift-space') fireEvent.keyDown(thread, { key: ' ', shiftKey: true });
    // Native scrollbars may deliver only a scroll event to the document.
    top = 599.75;
    fireEvent.scroll(thread);
    fireEvent.pointerUp(thread);
    expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
    await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)); });
    view.rerender(<WorkbenchView {...base} />);
    expect(top).toBe(599.75);
    // New output/viewport layout must not recapture the reader near the tail.
    height = 1100;
    act(() => observations.get(thread)?.());
    expect(top).toBe(599.75);
    fireEvent.wheel(thread, { deltaY: 10 });
    top = 630;
    fireEvent.scroll(thread);
    await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)); });
    expect(screen.getByRole('button', { name: '回到最新' })).toBeTruthy();
    expect(top).toBe(630);
    fireEvent.wheel(thread, { deltaY: 10 });
    top = 660;
    fireEvent.scroll(thread);
    expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
    expect(top).toBe(700);
    height = 1120;
    act(() => observations.get(thread)?.());
    expect(top).toBe(720);
  },
);

it.each(['drawer', 'viewport', 'short-thread'] as const)(
  'keeps tail-follow when completion clamps the viewport before the %s resize notification', async change => {
    const observations = new Map<Element, () => void>();
    vi.stubGlobal('ResizeObserver', class {
      constructor(private callback: () => void) {}
      observe(node: Element) { observations.set(node, this.callback); }
      disconnect() {} unobserve() {}
    });
    const progress = { id: 'finishing-process', role: 'assistant' as const, assistantKind: 'progress' as const,
      turnId: 'finishing-turn', time: '', body: '正在核对结果' };
    const answer = { id: 'finishing-answer', role: 'assistant' as const, assistantKind: 'terminal' as const,
      turnId: 'finishing-turn', rootFinal: true, time: '', body: '最终答案' };
    const base = props({ activeTurnId: 'finishing-turn', messages: [progress] });
    const view = render(<WorkbenchView {...base} />);
    const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
    let height = 2000, viewport = 400, top = 1600;
    const limit = () => Math.max(0, height - viewport);
    Object.defineProperties(thread, {
      scrollHeight: { get: () => height }, clientHeight: { get: () => viewport },
      scrollTop: { get: () => top, set: value => { top = Math.max(0, Math.min(limit(), value)); } },
    });
    view.rerender(<WorkbenchView {...base} />);
    view.rerender(<WorkbenchView {...base} isRunning={false} messages={[progress, answer]} />);
    await screen.findByRole('button', { name: '展开处理过程' });
    // The browser clamps scrollTop as the automatic drawer exit changes the
    // scroll range. Its scroll event may precede ResizeObserver delivery.
    if (change === 'viewport') viewport = 600;
    else height = change === 'short-thread' ? 350 : 1700;
    top = limit();
    fireEvent.scroll(thread);
    expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
    act(() => observations.get(thread)?.());
    height += 100;
    act(() => observations.get(thread)?.());
    expect(top).toBe(limit());
    expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
  },
);

it('still releases tail-follow for native upward scrolling during a drawer resize', () => {
  const base = props({ isRunning: false, messages: [
    { id: 'resizing-answer', role: 'assistant', time: '', body: '最新正文' },
  ] });
  const view = render(<WorkbenchView {...base} />);
  const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
  let height = 2000, top = 1600;
  Object.defineProperties(thread, {
    scrollHeight: { get: () => height }, clientHeight: { get: () => 400 },
    scrollTop: { get: () => top, set: value => { top = Math.max(0, Math.min(height - 400, value)); } },
  });
  view.rerender(<WorkbenchView {...base} />);
  height = 1700;
  top = 1299.75;
  fireEvent.scroll(thread);
  expect(screen.queryByRole('button', { name: '回到最新' })).toBeNull();
  expect(top).toBe(1299.75);
  height += 100; view.rerender(<WorkbenchView {...base} />);
  expect(top).toBe(1299.75);
  expect(screen.getByRole('button', { name: '回到最新' })).toBeTruthy();
});

describe('selection and empty-space reading intent', () => {
  afterEach(() => document.getSelection()?.removeAllRanges());
  function setup(overrides: Partial<ComponentProps<typeof WorkbenchView>> = {}) {
    const observations = new Map<Element, () => void>();
    vi.stubGlobal('ResizeObserver', class {
      constructor(private callback: () => void) {}
      observe(node: Element) { observations.set(node, this.callback); }
      disconnect() {} unobserve() {}
    });
    vi.spyOn(Range.prototype, 'getClientRects').mockReturnValue([new DOMRect(0, 20, 100, 20)] as unknown as DOMRectList);
    const base = props({ isRunning: false, messages: [
      { id: 'selection-answer', role: 'assistant', assistantKind: 'terminal', rootFinal: true, status: 'completed', time: '', body: '供选择的正文' },
    ], ...overrides });
    const view = render(<WorkbenchView {...base} />, {wrapper: ContextMenuProvider});
    const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
    const geometry = {height: 1000, top: 600};
    Object.defineProperties(thread, {
      scrollHeight: { get: () => geometry.height }, clientHeight: { get: () => 400 },
      clientWidth: { get: () => 600 },
      scrollTop: { get: () => geometry.top, set: value => { geometry.top = Math.max(0, Math.min(geometry.height - 400, value)); } },
    });
    vi.spyOn(thread, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 610, 400));
    view.rerender(<WorkbenchView {...base} />);
    const select = (node = screen.getByText('供选择的正文')) => {
      const range = document.createRange(); range.selectNodeContents(node);
      document.getSelection()!.removeAllRanges(); document.getSelection()!.addRange(range);
      fireEvent(document, new Event('selectionchange'));
    };
    const clear = () => { document.getSelection()!.removeAllRanges(); fireEvent(document, new Event('selectionchange')); };
    const resize = () => act(() => observations.get(thread)?.());
    return {geometry, thread, select, clear, resize};
  }
  it('keeps following after an ordinary click on an empty scrollport margin', () => {
    const {geometry, thread, resize} = setup();
    fireEvent.pointerDown(thread, {button: 0, clientX: 100, clientY: 100});
    fireEvent.pointerUp(thread); fireEvent.click(thread);
    expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
    geometry.height += 60; resize();
    expect(geometry.top).toBe(660);
    expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
  });
  it('pauses for selected text without offering latest until new output extends below it', () => {
    const {geometry, select, clear, resize} = setup();
    select();
    expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
    geometry.height += 15; resize();
    expect(geometry.top).toBe(600);
    expect(screen.getByRole('button', {name: '回到最新'})).toBeTruthy();
    geometry.height += 45; resize();
    expect(geometry.top).toBe(600);
    expect(screen.getByRole('button', {name: '回到最新'})).toBeTruthy();
    expect(document.getSelection()?.toString()).toBe('供选择的正文');
    clear(); resize();
    expect(geometry.top).toBe(660);
    expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
  });
  it('resumes after clearing a selection while the reader is still near latest', () => {
    const {geometry, select, clear, resize} = setup();
    select(); clear();
    geometry.height += 60; resize();
    expect(geometry.top).toBe(660);
    expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
  });
  it.each(['success', 'failure'] as const)('returns to latest with selected response text after %s', async outcome => {
    let resolve!: () => void, reject!: (error: Error) => void;
    const read = vi.fn(() => new Promise<void>((done, fail) => { resolve = done; reject = fail; }));
    const notify = vi.fn();
    const {geometry, select, resize} = setup({onReadLatestHistory: read, onNotify: notify});
    const source = screen.getByText('供选择的正文');
    select(); geometry.height += 100; resize();
    expect(screen.queryByRole('menuitem', {name: '添加注释'})).toBeNull();
    fireEvent.contextMenu(source, {clientX: 30, clientY: 30});
    expect(screen.getByRole('menuitem', {name: '添加注释'})).toBeTruthy();
    const latest = screen.getByRole('button', {name: '回到最新'});
    fireEvent.pointerDown(latest);
    fireEvent.click(latest);
    expect(read).toHaveBeenCalledExactlyOnceWith(expect.any(AbortSignal));
    expect(document.getSelection()?.toString()).toBe('供选择的正文');
    expect(geometry.top).toBe(600);
    if (outcome === 'failure') {
      await act(async () => reject(new Error('读取失败')));
      expect(document.getSelection()?.toString()).toBe('供选择的正文');
      expect(geometry.top).toBe(600);
      expect(notify).toHaveBeenCalledWith(expect.any(String), '读取失败', 'warning');
      expect(screen.getByRole('button', {name: '回到最新'})).toBeTruthy();
    } else {
      await act(async () => resolve());
      expect(document.getSelection()?.isCollapsed).toBe(true);
      expect(geometry.top).toBe(700);
      fireEvent(document, new Event('selectionchange'));
      fireEvent.contextMenu(source, {clientX: 30, clientY: 30});
      expect(screen.queryByRole('menuitem', {name: '添加注释'})).toBeNull();
      geometry.height += 60; resize();
      expect(geometry.top).toBe(760);
      expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
    }
  });
  it('lets an upward gesture take ownership from a paused selection', () => {
    const {geometry, thread, select, clear, resize} = setup();
    select(); fireEvent.wheel(thread, {deltaY: -.25});
    geometry.top = 599.75; fireEvent.scroll(thread);
    clear(); geometry.height += 60; resize();
    expect(geometry.top).toBe(599.75);
    expect(screen.getByRole('button', {name: '回到最新'})).toBeTruthy();
  });
  it('keeps selected text still after a downward gesture at the physical tail', async () => {
    const {geometry, thread, select, resize} = setup();
    select(); fireEvent.wheel(thread, {deltaY: 10});
    await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)); });
    expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
    geometry.height += 60; resize();
    expect(geometry.top).toBe(600);
    expect(screen.getByRole('button', {name: '回到最新'})).toBeTruthy();
  });
  it.each(['whitespace', 'hidden', 'inert'] as const)('ignores a %s selection in the conversation', mode => {
    const {geometry, thread, select, resize} = setup();
    const node = document.createElement('span');
    node.textContent = mode === 'whitespace' ? ' \n\t ' : '不可见的文字';
    if (mode !== 'whitespace') node.setAttribute(mode, '');
    thread.append(node); select(node);
    geometry.height += 60; resize();
    expect(geometry.top).toBe(660);
    expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
  });
});

it('pauses automatic positioning before a scrollbar drag moves the viewport', () => {
  const base = props({ isRunning: false, messages: [
    { id: 'scrollbar-answer', role: 'assistant', time: '', body: '阅读正文' },
  ] });
  const view = render(<WorkbenchView {...base} />);
  const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
  let height = 1000, top = 600;
  Object.defineProperties(thread, {
    scrollHeight: { get: () => height }, clientHeight: { get: () => 400 }, clientWidth: { get: () => 600 },
    scrollTop: { get: () => top, set: value => { top = Math.max(0, Math.min(height - 400, value)); } },
  });
  vi.spyOn(thread, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 610, 400));
  view.rerender(<WorkbenchView {...base} />);
  fireEvent.pointerDown(thread, {button: 0, clientX: 605, clientY: 100});
  height = 1020;
  view.rerender(<WorkbenchView {...base} />);
  expect(top).toBe(600);
  expect(screen.getByRole('button', { name: '回到最新' })).toBeTruthy();
});

it('holds the clicked process header through the final-window read and manual collapse', async () => {
  let resizeColumn: () => void = () => {};
  vi.stubGlobal('ResizeObserver', class {
    constructor(private callback: () => void) {}
    observe(node: Element) { if (node.classList.contains('thread-column')) resizeColumn = this.callback; }
    disconnect() {} unobserve() {}
  });
  const read = vi.fn(async () => {});
  const base = props({ isRunning: false, onReadProcessEnd: read, messages: [
    { id: 'collapse-process', role: 'assistant', assistantKind: 'progress', turnId: 'collapse-turn', time: '', body: '过程正文' },
    { id: 'collapse-answer', role: 'assistant', assistantKind: 'terminal', turnId: 'collapse-turn', rootFinal: true, time: '', body: '最终正文' },
  ] });
  const view = render(<WorkbenchView {...base} />);
  fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
  const toggle = await screen.findByRole('button', { name: '收起处理过程' });
  const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
  let top = 600, headerTop = 740, height = 2200;
  Object.defineProperties(thread, {
    scrollHeight: { get: () => height }, clientHeight: { get: () => 400 },
    scrollTop: { get: () => top, set: value => { top = Math.max(0, Math.min(height - 400, value)); } },
  });
  vi.spyOn(thread, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 600, 400));
  vi.spyOn(toggle, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, headerTop - top, 600, 24));
  const answer = view.container.querySelector('[data-source-entry="collapse-answer"]')!.firstElementChild!;
  vi.spyOn(answer, 'getBoundingClientRect').mockImplementation(() =>
    new DOMRect(0, headerTop + (toggle.getAttribute('aria-expanded') === 'true' ? 800 : 40) - top, 600, 80));
  fireEvent.wheel(thread, {deltaY: -.25});
  fireEvent.pointerUp(thread);
  let finish!: () => void;
  read.mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve; }));
  fireEvent.click(toggle);
  expect(toggle.getBoundingClientRect().top).toBe(140);
  // Reading the final window retires earlier content before the disclosure commits.
  headerTop = 600;
  act(resizeColumn);
  expect(toggle.getBoundingClientRect().top).toBe(140);
  await act(async () => finish());
  expect(toggle.getAttribute('aria-expanded')).toBe('false');
  height = 1000;
  act(resizeColumn);
  expect(toggle.getBoundingClientRect().top).toBe(140);
  expect(top).toBe(460);
  expect(screen.queryByText('过程正文')).toBeNull();
  // Each interpolated height can clamp the browser's scroll range. Adopt
  // those nearest positions without layering a competing column animation.
  const animate = vi.fn();
  Object.defineProperty(thread.querySelector('.thread-column')!, 'animate', { value: animate, configurable: true });
  for (const nextHeight of [900, 820, 760, 720]) {
    height = nextHeight;
    top = Math.min(top, height - 400);
    act(resizeColumn);
    expect(top).toBe(Math.min(460, height - 400));
    expect(toggle.getBoundingClientRect().top).toBe(headerTop - top);
  }
  expect(animate).not.toHaveBeenCalled();
  fireEvent.wheel(thread, { deltaY: -2 });
  top -= 2;
  fireEvent.scroll(thread);
  expect(top).toBe(318);
});

it('reverses a process drawer without remounting steps or hiding interleaved user messages', async () => {
  const view = render(<ConversationMessages messages={[
    { id: 'drawer-first', role: 'assistant', assistantKind: 'progress', turnId: 'drawer-turn', time: '', body: '第一段处理过程' },
    { id: 'drawer-steer', role: 'user', userKind: 'steer', turnId: 'drawer-turn', time: '', body: '用户补充要求' },
    { id: 'drawer-last', role: 'assistant', assistantKind: 'progress', turnId: 'drawer-turn', time: '', body: '最后一段处理过程' },
    { id: 'drawer-answer', role: 'assistant', assistantKind: 'terminal', turnId: 'drawer-turn', rootFinal: true, time: '', body: '抽屉测试答案' },
  ]} onNotify={vi.fn()} onReadToolOutput={vi.fn()} />);
  fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
  const step = screen.getByText('最后一段处理过程');
  const drawers = [...view.container.querySelectorAll('.conversation-run__drawer')];
  expect(drawers).toHaveLength(2);
  let finish!: () => void;
  const finished = new Promise<void>(resolve => { finish = resolve; });
  for (const drawer of drawers) Object.defineProperty(drawer, 'getAnimations', { value: () => [{ finished }] });
  fireEvent.click(screen.getByRole('button', { name: '收起处理过程' }));
  expect(step.closest('[inert]')).toBeTruthy();
  expect(screen.getByText('用户补充要求').closest('[inert]')).toBeNull();
  expect(screen.getByText('抽屉测试答案').closest('[inert]')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
  await act(async () => finish());
  expect(screen.getByText('最后一段处理过程')).toBe(step);
  expect(step.closest('[inert]')).toBeNull();
  expect(screen.getByRole('button', { name: '收起处理过程' })).toBeTruthy();
});

it('defers residence reporting during the drawer and ignores its completion after a session change', async () => {
  const retain = vi.fn();
  const messages: ComponentProps<typeof WorkbenchView>['messages'] = [
    { id: 'moving-process', role: 'assistant', assistantKind: 'progress', turnId: 'moving-turn', time: '', body: '抽屉内容' },
    { id: 'moving-final', role: 'assistant', assistantKind: 'terminal', turnId: 'moving-turn', rootFinal: true, time: '', body: '抽屉答案' },
  ];
  const base = props({ isRunning: false, messages, onRetainHistory: retain });
  const view = render(<WorkbenchView {...base} />);
  await waitFor(() => expect(retain).toHaveBeenCalled());
  retain.mockClear();
  let finish!: () => void;
  const finished = new Promise<void>(resolve => { finish = resolve; });
  const getAnimations = vi.fn(() => [{ finished }]);
  Object.defineProperty(view.container.querySelector('.conversation-run__drawer')!, 'getAnimations', { value: getAnimations });
  fireEvent.click(screen.getByRole('button', { name: '展开处理过程' }));
  await waitFor(() => expect(getAnimations).toHaveBeenCalled());
  expect(retain).not.toHaveBeenCalled();
  const nextRetain = vi.fn();
  view.rerender(<WorkbenchView {...base} session={{ ...base.session, id: 'other-session' }} onRetainHistory={nextRetain} />);
  await waitFor(() => expect(nextRetain).toHaveBeenCalled());
  await act(async () => finish());
  expect(retain).not.toHaveBeenCalled();
});

it('keeps the original disclosure button at the process bottom and shares state with the top collapse control', async () => {
  const messages: ComponentProps<typeof WorkbenchView>['messages'] = [
    {id:'dual-process',turnId:'dual-turn',role:'assistant',assistantKind:'progress',time:'',body:'过程内容'},
    {id:'dual-final',turnId:'dual-turn',role:'assistant',assistantKind:'terminal',rootFinal:true,time:'',body:'答案内容'},
  ];
  const view=render(<WorkbenchView {...props({isRunning:false,messages,onReadProcessEnd:vi.fn(async()=>{})})}/>);
  const original=screen.getByRole('button',{name:'展开处理过程'});
  fireEvent.click(original);
  await screen.findByRole('button',{name:'收起处理过程'});
  expect(screen.getByRole('button',{name:'收起处理过程'})).toBe(original);
  const top=screen.getByRole('button',{name:'从顶部收起处理过程'});
  const content=screen.getByText('过程内容');
  expect(top.compareDocumentPosition(content)&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(content.compareDocumentPosition(original)&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(original.compareDocumentPosition(screen.getByText('答案内容'))&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(original);
  await screen.findByRole('button',{name:'展开处理过程'});
  expect(original.closest('.conversation-run')?.getAttribute('data-process-motion-edge')).toBe('bottom');
  expect(screen.getByRole('button',{name:'展开处理过程'})).toBe(original);
  expect(screen.queryByRole('button',{name:'从顶部收起处理过程'})).toBeNull();
  fireEvent.click(original);
  const topAgain=await screen.findByRole('button',{name:'从顶部收起处理过程'});
  topAgain.focus();
  fireEvent.click(topAgain);
  await screen.findByRole('button',{name:'展开处理过程'});
  expect(original.closest('.conversation-run')?.getAttribute('data-process-motion-edge')).toBe('top');
  await waitFor(()=>expect(view.container.querySelectorAll('.conversation-run__step')).toHaveLength(0));
  expect(document.activeElement).toBe(original);
});

it('loads older history after opening several processes and dragging a native scrollbar directly to the top', async () => {
  const load=vi.fn(async()=>{});
  const messages: ComponentProps<typeof WorkbenchView>['messages']=Array.from({length:3},(_,i)=>[
    {id:`drag-step:${i}`,turnId:`drag-turn:${i}`,role:'assistant' as const,assistantKind:'progress' as const,time:'',body:`步骤 ${i}`},
    {id:`drag-final:${i}`,turnId:`drag-turn:${i}`,role:'assistant' as const,assistantKind:'terminal' as const,rootFinal:true,time:'',body:`答案 ${i}`},
  ]).flat();
  const history={atLatest:true,hasOlder:true,loading:false,windows:[{id:'drag-band',hasOlder:true,hasNewer:false,loading:false}]};
  const view=render(<WorkbenchView {...props({isRunning:false,messages,history,onLoadHistory:load,onReadProcessEnd:vi.fn(async()=>{})})}/>);
  const thread=view.container.querySelector<HTMLElement>('.thread-scroll')!;
  let top=1000;
  Object.defineProperties(thread,{scrollHeight:{value:2000},clientHeight:{value:400},scrollTop:{get:()=>top,set:value=>{top=Math.max(0,Math.min(1600,value));}}});
  for(const button of screen.getAllByRole('button',{name:'展开处理过程'})){
    fireEvent.click(button);
    await waitFor(()=>expect(button.getAttribute('aria-expanded')).toBe('true'));
  }
  // Native scrollbars need not emit DOM pointerdown/wheel events.
  top=0;fireEvent.scroll(thread);
  await waitFor(()=>expect(load).toHaveBeenCalledWith('drag-band','older'));
});

it('continues loading at the top when a pending page settles without another scroll, and stops on error',async()=>{
  const load=vi.fn(async()=>{});
  const history={atLatest:true,hasOlder:true,loading:true,windows:[{id:'first',firstEntryId:'e:100',hasOlder:true,hasNewer:false,loading:true}]};
  const base=props({isRunning:false,history,onLoadHistory:load,messages:[{id:'read',role:'assistant',time:'',body:'正在阅读'}]});
  const view=render(<WorkbenchView {...base}/>);
  const thread=view.container.querySelector<HTMLElement>('.thread-scroll')!;
  Object.defineProperties(thread,{scrollHeight:{value:1500},clientHeight:{value:400},scrollTop:{value:0,writable:true}});
  fireEvent.wheel(thread,{deltaY:-500});fireEvent.scroll(thread);
  expect(load).not.toHaveBeenCalled();
  view.rerender(<WorkbenchView {...base} history={{...history,loading:false,windows:[{...history.windows[0],loading:false}]}}/>);
  await waitFor(()=>expect(load).toHaveBeenCalledOnce());
  view.rerender(<WorkbenchView {...base} history={{...history,loading:false,error:'offline',windows:[{...history.windows[0],loading:false,error:'offline'}]}}/>);
  fireEvent.wheel(thread,{deltaY:-10});fireEvent.scroll(thread);
  await act(async()=>{await new Promise(resolve=>requestAnimationFrame(resolve));});
  expect(load).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole('button',{name:'重试'}));
  await waitFor(()=>expect(load).toHaveBeenCalledTimes(2));
});

it('rechecks the older boundary after its deduplicated request settles when the advanced projection arrived first', async () => {
  const releases: Array<() => void> = [];
  const load = vi.fn(() => new Promise<void>(resolve => { releases.push(resolve); }));
  const history = { atLatest: true, hasOlder: true, loading: false,
    windows: [{ id: 'settlement-band', firstEntryId: 'entry:100', hasOlder: true, hasNewer: false, loading: false }] };
  const base = props({ isRunning: false, history, onLoadHistory: load,
    messages: [{ id: 'settlement-reader', role: 'assistant', time: '', body: '保持当前阅读位置' }] });
  const view = render(<WorkbenchView {...base} />);
  const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
  Object.defineProperties(thread, {
    scrollHeight: { value: 1500 }, clientHeight: { value: 400 }, scrollTop: { value: 0, writable: true },
  });
  fireEvent.wheel(thread, { deltaY: -100 });
  fireEvent.scroll(thread);
  await waitFor(() => expect(load).toHaveBeenCalledTimes(1));

  // The page/context publisher commits before the load promise returns. This
  // layout check still encounters the first request's deduplication entry.
  view.rerender(<WorkbenchView {...base} history={{ ...history,
    windows: [{ ...history.windows[0], firstEntryId: 'entry:80' }],
  }} />);
  expect(load).toHaveBeenCalledTimes(1);
  await act(async () => { releases[0](); });
  await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
  expect(load.mock.calls).toEqual([['settlement-band', 'older'], ['settlement-band', 'older']]);
  expect(thread.scrollTop).toBe(0);

  // No scroll/resize is emitted after the first gesture. A result without
  // further edge progress must not turn the settlement recheck into a loop.
  await act(async () => { releases[1](); });
  expect(load).toHaveBeenCalledTimes(2);
});

// PULSARA_LATEST_FOLLOW_REDESIGN_PLAN §4.3: long/streaming thought is the
// primary contract; process/tool details share the same coordinator.
it.each([false, true])('follows a long streaming thought through expansion and completion (reader takes over: %s)', takesOver => {
  const observations = new Map<Element, () => void>();
  vi.stubGlobal('ResizeObserver', class {
    constructor(private callback: () => void) {} observe(node: Element) { observations.set(node, this.callback); } disconnect() {}
  });
  const thought = (extra = '', active = true): ComponentProps<typeof WorkbenchView>['messages'][number] => ({
    id: 'long-thinking', role: 'assistant', assistantKind: 'live', status: active ? 'running' : 'completed',
    turnId: 'thinking-turn', time: '', body: '', reasoning: [{id: 'thinking-body', kind: 'full', active,
      body: Array.from({length: 80}, (_, index) => `第 ${index + 1} 段推导：保留当前推理上下文，继续验证边界。`).join('\n\n') + extra}],
  });
  const base = props({activeTurnId: 'thinking-turn', messages: [thought()]});
  const view = render(<WorkbenchView {...base} />);
  const thread = view.container.querySelector<HTMLElement>('.thread-scroll')!;
  let height = 1200, top = 800;
  Object.defineProperties(thread, {scrollHeight: {get: () => height}, clientHeight: {get: () => 400},
    scrollTop: {get: () => top, set: value => {top = Math.max(0, Math.min(height - 400, value));}}});
  view.rerender(<WorkbenchView {...base} />);
  fireEvent.click(screen.getByRole('button', {name: '展开思考'}));
  height = 6000; act(() => observations.get(thread)?.()); expect(top).toBe(5600);
  expect(screen.queryByRole('button', {name: '回到最新'})).toBeNull();
  if (takesOver) { fireEvent.wheel(thread, {deltaY: -.25}); top -= .25; fireEvent.scroll(thread); fireEvent.pointerUp(thread); }
  height = 6400;
  view.rerender(<WorkbenchView {...base} messages={[thought('\n\n新增推导')]} />);
  expect(top).toBe(takesOver ? 5599.75 : 6000);
  const final: ComponentProps<typeof WorkbenchView>['messages'][number] = {id:'thinking-final',role:'assistant',assistantKind:'terminal',turnId:'thinking-turn',rootFinal:true,time:'',body:'推导已完成。'};
  view.rerender(<WorkbenchView {...base} isRunning={false} messages={[thought('\n\n新增推导', false), final]} />);
  if (takesOver) {
    expect(top).toBe(5599.75); expect(screen.getByRole('button', {name:'收起处理过程'})).toBeTruthy();
    expect(screen.getByRole('button', {name:'收起思考'})).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name:'收起思考'}));
    expect(top).toBe(5599.75);
  } else expect(screen.getByRole('button', {name:'展开处理过程'})).toBeTruthy();
});

it('keeps an explicitly reopened tail process open on completion while still following', () => {
  const progress: ComponentProps<typeof WorkbenchView>['messages'][number] = {id:'manual-process',role:'assistant',assistantKind:'progress',turnId:'manual-turn',time:'',body:'处理中的内容'};
  const base = props({activeTurnId:'manual-turn',messages:[progress]});
  const view=render(<WorkbenchView {...base}/>);
  fireEvent.click(screen.getByRole('button',{name:'收起处理过程'}));
  fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
  view.rerender(<WorkbenchView {...base} isRunning={false} messages={[progress,{id:'manual-final',role:'assistant',assistantKind:'terminal',turnId:'manual-turn',rootFinal:true,time:'',body:'完成'}]}/>);
  expect(screen.getByRole('button',{name:'收起处理过程'})).toBeTruthy();
  expect(screen.queryByRole('button',{name:'回到最新'})).toBeNull();
});

it('does not turn a disclosure button activation or a touch press into main-thread reading', () => {
  const base=props({activeTurnId:'turn-one',messages:[{id:'touch-thinking',role:'assistant',assistantKind:'live',turnId:'turn-one',time:'',body:'',reasoning:[{id:'touch-body',kind:'full',body:'长思考'.repeat(100)}]}]});
  const view=render(<WorkbenchView {...base}/>);
  const thread=view.container.querySelector<HTMLElement>('.thread-scroll')!;
  let height=1000,top=600;
  Object.defineProperties(thread,{scrollHeight:{get:()=>height},clientHeight:{get:()=>400},scrollTop:{get:()=>top,set:value=>{top=Math.min(height-400,value);}}});
  view.rerender(<WorkbenchView {...base}/>);
  const button=screen.getByRole('button',{name:'展开思考'});
  fireEvent.keyDown(button,{key:' ',shiftKey:true});
  fireEvent.touchStart(thread,{touches:[{clientY:100}]});
  height+=100;view.rerender(<WorkbenchView {...base}/>); expect(top).toBe(700);
});

it.each(['failure', 'cancel', 'switch', 'success'] as const)('settles latest only after installation and respects %s', async outcome => {
  let resolve!:()=>void, reject!:(error:Error)=>void;
  const latest=vi.fn(()=>new Promise<void>((done,fail)=>{resolve=done;reject=fail;}));
  const notify=vi.fn();
  const base=props({isRunning:false,history:{atLatest:false,hasOlder:false,loading:false,windows:[]},messages:[{id:'navigation-old',role:'user',time:'',body:'原阅读区间'}],onReadLatestHistory:latest,onNotify:notify});
  const view=render(<WorkbenchView {...base}/>);
  const thread=view.container.querySelector<HTMLElement>('.thread-scroll')!;
  let top=100;
  Object.defineProperties(thread,{scrollHeight:{value:1400},clientHeight:{value:400},scrollTop:{get:()=>top,set:value=>{top=Math.min(1000,value);}}});
  fireEvent.click(screen.getByRole('button',{name:'回到最新'}));
  if(outcome==='failure') await act(async()=>reject(Error('读取失败')));
  else {
    if(outcome==='cancel')fireEvent.wheel(thread,{deltaY:-.25});
    if(outcome==='switch')view.rerender(<WorkbenchView {...base} session={{...base.session,id:'navigation-successor'}}/>);
    await act(async()=>resolve());
  }
  if(outcome==='success'){
    expect(top).toBe(100); expect(screen.getByRole('button',{name:'正在读取最新消息…'})).toBeTruthy();
    view.rerender(<WorkbenchView {...base} history={{...base.history!,atLatest:true}}/>);
    await waitFor(()=>expect(top).toBe(1000));
    expect(screen.queryByRole('button',{name:'回到最新'})).toBeNull();
  }else if(outcome!=='switch'){
    expect(top).toBe(100);expect(screen.getByText('原阅读区间')).toBeTruthy();
    if(outcome==='failure')expect(notify).toHaveBeenCalledWith(expect.any(String),'读取失败','warning');
  }
});

it('cancels an unfinished historical process open on a reverse click and ignores its late read', async () => {
  let finish!:()=>void;
  const read=vi.fn(()=>new Promise<void>(resolve=>{finish=resolve;}));
  const base=props({isRunning:false,onReadProcessEnd:read,messages:[
    {id:'reverse-old',role:'assistant',assistantKind:'tool-request',turnId:'reverse-old-turn',time:'',body:'旧过程'},
    {id:'reverse-answer',role:'assistant',assistantKind:'terminal',turnId:'reverse-old-turn',rootFinal:true,time:'',body:'旧回答'},
    {id:'reverse-new',role:'user',time:'',body:'后面的用户消息'},
  ]});
  const view=render(<WorkbenchView {...base}/>);
  const button=screen.getByRole('button',{name:'展开处理过程'});
  fireEvent.click(button);
  const signal=read.mock.calls[0][1] as AbortSignal;
  fireEvent.click(button);
  expect(signal.aborted).toBe(true);
  await act(async()=>finish());
  expect(screen.getByRole('button',{name:'展开处理过程'})).toBe(button);
  expect(screen.queryByText('旧过程')).toBeNull();
  expect(view.container.querySelector('.conversation-run')?.getAttribute('data-process-expanded')).toBe('false');
});

it('uses the existing stop button for an idle manual operation and removes it when the owner ends', () => {
  const onStop = vi.fn();
  const view = render(<WorkbenchView {...props({
    isRunning: false, activeTurnId: undefined,
    manualCompactionCommandId: 'command:manual-original', onStop,
  })} />);
  fireEvent.click(screen.getByRole('button', {name: '停止本轮运行'}));
  expect(onStop).toHaveBeenCalledTimes(1);
  view.rerender(<WorkbenchView {...props({isRunning: false, activeTurnId: undefined, onStop})} />);
  expect(screen.queryByRole('button', {name: '停止本轮运行'})).toBeNull();
});

it('shows mixed future inputs in one queue and cancels only the selected Cell record without expanding edit or steer', async()=>{
 const queue:QueuedPrompt[]=[{queueItemId:'human-a',sourceKind:'command',commandId:'command:a',sequence:'1',status:'pending',deliveryMode:'new-turn',content:textPrompt('human A')},
 {queueItemId:'cell-a',sourceKind:'cell',sourceSessionId:'session:root',sourceExecAttemptId:'attempt:a',sequence:'2',status:'pending',inputOrigin:'CELL_OUTPUT',deliveryMode:'new-turn',content:textPrompt('**Cell first**'),cellOutput:{cellId:'cell:a',sourceTurnId:'turn:source',sourceExecAttemptId:'attempt:a',recordSequence:1,kind:'log'}},
 {queueItemId:'cell-b',sourceKind:'cell',sourceExecAttemptId:'attempt:a',sequence:'3',status:'pending',inputOrigin:'CELL_OUTPUT',deliveryMode:'new-turn',content:textPrompt('real failure'),cellOutput:{cellId:'cell:a',sourceTurnId:'turn:source',sourceExecAttemptId:'attempt:a',recordSequence:2,kind:'error'}},
 {queueItemId:'timer-a',sourceKind:'system',sequence:'4',status:'pending',inputOrigin:'SCHEDULED_TASK',deliveryMode:'new-turn',content:textPrompt('timer input'),scheduledInput:{taskId:'scheduled:a',taskRevision:1,dueAtUtc:'2026-10-31T00:00:00Z',triggerSource:'RUN_ONCE'}}];
 const onQueueAction=vi.fn(async()=>{});
 const view=render(<WorkbenchView {...props({queuedPrompts:queue,queuedCount:4,onQueueAction})}/>);
 const region=screen.getByRole('region',{name:'等待处理的输入'});
 expect([...region.querySelectorAll('[data-queue-item-id]')].map(row=>row.getAttribute('data-queue-item-id'))).toEqual(queue.map(item=>item.queueItemId));
 expect(view.container.querySelector('.queue-badge')?.textContent?.match(/[0-9]+/g)?.map(Number)).toEqual([queue.length]);
 expect(region.querySelector('.composer-queue__source')).toBeNull();
 expect(within(region).getByText('real failure')).toBeTruthy();
 const first=region.querySelector('[data-queue-item-id="cell-a"]')!;
 expect(within(first as HTMLElement).queryByRole('button',{name:'发送'})).toBeNull();
 expect(within(first as HTMLElement).queryByRole('button',{name:'编辑'})).toBeNull();
 fireEvent.click(within(first as HTMLElement).getByRole('button',{name:'删除'}));
 await waitFor(()=>expect(onQueueAction).toHaveBeenCalledExactlyOnceWith(queue[1],'delete'));
 expect(region.querySelector('[data-queue-item-id="cell-b"]')).toBeTruthy();
 const scheduled=region.querySelector('[data-queue-item-id="timer-a"]')!;
 expect(within(scheduled as HTMLElement).getByRole('button',{name:'编辑'}).hasAttribute('disabled')).toBe(false);
 expect(within(scheduled as HTMLElement).queryByRole('button',{name:'发送'})).toBeNull();
 view.rerender(<WorkbenchView {...props({queuedPrompts:queue,queuedCount:4,isObserver:true,canControl:false})}/>);
 const observerQueue=screen.getByRole('region',{name:'等待处理的输入'});
 expect([...observerQueue.querySelectorAll('.composer-queue__actions button')].map(button=>button.getAttribute('aria-label'))).toEqual(Array(4).fill('复制'));
});
it('stacks mixed steers when collapsed and restores their original slots through the process toggle', async () => {
 const steers: Message[] = [
  {id:'stack:human',turnId:'stack:turn',role:'user',userKind:'steer',time:'',body:'人类补充'},
  {id:'stack:cell',turnId:'stack:turn',role:'user',userKind:'steer',inputOrigin:'CELL_OUTPUT',time:'',body:'脚本补充',cellOutput:{cellId:'cell:stack',sourceTurnId:'stack:turn',sourceExecAttemptId:'attempt:stack',recordSequence:1,kind:'log'}},
  {id:'stack:timer',turnId:'stack:turn',role:'user',userKind:'steer',inputOrigin:'SCHEDULED_TASK',time:'',body:'定时补充'},
  {id:'stack:agent',turnId:'stack:turn',role:'user',userKind:'steer',inputOrigin:'AGENT_MESSAGE',time:'',body:'代理补充',inputSource:{identityKind:'origin',sourceKind:'agent',sourceSessionId:'session:peer',deliveryMode:'steer'}},
 ];
 const messages: Message[] = [
  {id:'stack:instruction',turnId:'stack:turn',role:'user',userKind:'prompt',inputOrigin:'AGENT_INSTRUCTION',time:'',body:'整理任务'},
  {id:'stack:material',turnId:'stack:turn',role:'user',userKind:'prompt',inputOrigin:'AGENT_MATERIAL',time:'',body:'初始依赖结果'},
  ...steers.flatMap((steer, index): Message[] => [
   {id:`stack:progress:${index}`,turnId:'stack:turn',role:'assistant',assistantKind:'progress',time:'',body:`处理阶段 ${index}`},steer,
  ]),
  {id:'stack:answer',turnId:'stack:turn',role:'assistant',assistantKind:'terminal',rootFinal:true,time:'',body:'整理结果'},
 ];
 const view=render(<ConversationMessages messages={messages} outputOwnerKey="stack:session" onReadToolOutput={vi.fn()} onNotify={vi.fn()}/>);
 const run=view.container.querySelector('.conversation-run')!;
 expect(run.querySelectorAll('.user-steer')).toHaveLength(1);
 expect(screen.getByText('代理补充').closest('[data-steer-stack-depth]')?.getAttribute('data-steer-stack-depth')).toBe('3');
 expect(screen.queryByText('人类补充')).toBeNull();
 expect(screen.getByText('初始依赖结果').closest('[data-steer-stack-depth]')).toBeNull();
 expect(screen.getByText('整理结果').closest('.conversation-run__step')).toBeNull();
 expect(screen.getAllByRole('button',{name:/展开处理过程/})).toHaveLength(1);
 fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
 expect(run.querySelectorAll('.user-steer')).toHaveLength(4);
 const entries=[...run.querySelectorAll('[data-source-entry]')].map(node=>node.getAttribute('data-source-entry'));
 for(let index=0;index<steers.length;index++){
  expect(entries.indexOf(`stack:progress:${index}`)).toBeLessThan(entries.indexOf(steers[index].id));
  if(index) expect(entries.indexOf(steers[index-1].id)).toBeLessThan(entries.indexOf(`stack:progress:${index}`));
 }
 fireEvent.click(screen.getByRole('button',{name:'收起处理过程'}));
 await waitFor(()=>expect(run.querySelectorAll('.user-steer')).toHaveLength(1));
 expect(screen.getByText('代理补充').closest('[inert]')).toBeNull();
});

it('keeps one foreground steer with at most two back cards as live steers arrive', async () => {
 const progress: Message={id:'stack:progress',turnId:'stack:turn',role:'assistant',assistantKind:'progress',time:'',body:'处理中'};
 const steers: Message[]=Array.from({length:51},(_,index)=>({id:`stack:steer:${index}`,turnId:'stack:turn',role:'user',userKind:'steer',time:'',body:`补充 ${index}`}));
 const options={outputOwnerKey:'stack:session',onReadToolOutput:vi.fn(),onNotify:vi.fn(),activeTurnId:'stack:turn',isRunning:true};
 const view=render(<ConversationMessages {...options} messages={[progress,steers[0]]}/>);
 fireEvent.click(screen.getByRole('button',{name:'收起处理过程'}));
 await waitFor(()=>expect(screen.queryByText('处理中')).toBeNull());
 expect(screen.getByText('补充 0')).toBeTruthy();
 expect(view.container.querySelector('[data-steer-stack-depth]')).toBeNull();
 view.rerender(<ConversationMessages {...options} messages={[progress,...steers.slice(0,2)]}/>);
 expect(screen.queryByText('补充 0')).toBeNull();
 expect(screen.getByText('补充 1').closest('[data-steer-stack-depth]')?.getAttribute('data-steer-stack-depth')).toBe('2');
 view.rerender(<ConversationMessages {...options} messages={[progress,...steers.slice(0,50)]}/>);
 expect(view.container.querySelectorAll('.user-steer')).toHaveLength(1);
 expect(screen.getByText('补充 49').closest('[data-steer-stack-depth]')?.getAttribute('data-steer-stack-depth')).toBe('3');
 view.rerender(<ConversationMessages {...options} messages={[progress,...steers]}/>);
 expect(screen.queryByText('补充 49')).toBeNull();
 expect(screen.getByText('补充 50')).toBeTruthy();
 expect(view.container.querySelectorAll('.user-steer')).toHaveLength(1);
 fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
 expect(view.container.querySelectorAll('.user-steer')).toHaveLength(51);
 expect(screen.getByText('补充 0')).toBeTruthy();
});

it('keeps a Cell steer inside the same process as a bounded Markdown bubble',()=>{
 const messages:import('../../frontend/lib/pulsara-types').Message[]=[{id:'input',turnId:'turn:a',role:'user',userKind:'prompt',body:'task',time:''},
 {id:'step',turnId:'turn:a',role:'assistant',assistantKind:'tool-request',body:'',time:'',traces:[{id:'tool',kind:'tool',title:'工具',subtitle:'已完成',status:'completed'}]},
 {id:'cell-steer',turnId:'turn:a',role:'user',userKind:'steer',inputOrigin:'CELL_OUTPUT',body:'## Result\n**selected output** /unknown @file',time:'',cellOutput:{cellId:'cell:a',sourceTurnId:'turn:source',sourceExecAttemptId:'attempt:a',recordSequence:1,kind:'log'},inputSource:{identityKind:'queue',queueItemId:'cell-q',sourceKind:'cell',sourceExecAttemptId:'attempt:a',deliveryMode:'steer'}},
 {id:'answer',turnId:'turn:a',role:'assistant',assistantKind:'terminal',body:'Answer',time:''}];
 const view=render(<ConversationMessages messages={messages} outputOwnerKey="session:a" onReadToolOutput={vi.fn()} onNotify={vi.fn()}/>);
 expect(view.container.querySelectorAll('.conversation-run')).toHaveLength(1);
 const material=screen.getByRole('article',{name:'脚本输出'});
 expect(material.querySelector('details')).toBeNull();
 expect(material.querySelector('.user-message .user-steer__preview')).toBeTruthy();
 expect(material.querySelector('strong')?.textContent).toBe(material.getAttribute('aria-label'));
 expect(within(material).getByRole('heading',{name:'Result'})).toBeTruthy();
 expect(material.querySelector('[data-skill-reference]')).toBeNull();
});

it.each(['agent','cell','scheduled'] as const)('opens the correct source for overflowing %s material, with no scheduled navigation',async kind=>{
 vi.spyOn(HTMLElement.prototype,'clientHeight','get').mockImplementation(function(){return this.classList.contains('user-steer__preview')?120:0;});
 vi.spyOn(HTMLElement.prototype,'scrollHeight','get').mockImplementation(function(){return this.classList.contains('user-steer__preview')?240:0;});
 const readAgent=vi.spyOn(agentCellApi,'agent').mockResolvedValue({agent:{agent_id:'agent:source',title:'研究员',current_work_id:null,queued_count:0}});
 const readSource=vi.spyOn(agentCellApi,'source').mockResolvedValue({source_exec_attempt_id:'attempt:source',source:{status:'AVAILABLE',text:'console.log(1)',offset_chars:0,returned_chars:14,total_chars:14,has_more:false,next_offset_chars:null},live_cell:null});
 let workspace:ReturnType<typeof useDesktopWorkspace>;
 function Probe(){workspace=useDesktopWorkspace();return null;}
 const message:import('../../frontend/lib/pulsara-types').Message={id:'material',role:'user',userKind:'steer',time:'',body:'## 完整材料\n\n保留全文。',
  inputOrigin:kind==='agent'?'AGENT_MESSAGE':kind==='cell'?'CELL_OUTPUT':'SCHEDULED_TASK',
  inputSource:kind==='agent'?{identityKind:'origin',sourceKind:'agent',sourceSessionId:'agent:source',sourceWorkId:'work:source',deliveryMode:'steer'}
   :kind==='cell'?{identityKind:'queue',queueItemId:'queue:cell',sourceKind:'cell',sourceExecAttemptId:'attempt:source',deliveryMode:'steer'}
   :{identityKind:'queue',queueItemId:'queue:timer',sourceKind:'system',deliveryMode:'steer'}};
 const onShow=vi.fn();
 const view=render(<DesktopWorkspaceProvider sessionId="root:session" onShow={onShow}><Probe/><ConversationMessages messages={[message]} outputOwnerKey="root:session" onReadToolOutput={vi.fn()} onNotify={vi.fn()}/></DesktopWorkspaceProvider>);
 expect(view.container.querySelector('.user-message .user-steer__preview')).toBeTruthy();
 expect(view.container.querySelector('.user-steer details')).toBeNull();
 if(kind==='scheduled'){
  expect(screen.queryByRole('link')).toBeNull();
  expect(onShow).not.toHaveBeenCalled();
 }else{
  fireEvent.click(screen.getByRole('link',{name:kind==='agent'?'查看子代理':'查看脚本'}));
  await waitFor(()=>expect(onShow).toHaveBeenCalledTimes(1));
  const tab=workspace!.tabs.find(item=>item.id===workspace!.activeId)!;
  expect(tab.sessionId).toBe('root:session');
  expect(tab.kind).toBe(kind==='agent'?'agent':'cell');
  if(tab.kind==='agent'){
   expect(tab.entityId).toBe('agent:source');
   expect(tab.workLocation?.workId).toBe('work:source');
  }else if(tab.kind==='cell') expect(tab.sourceExecAttemptId).toBe('attempt:source');
 }
 expect(readAgent).toHaveBeenCalledTimes(kind==='agent'?1:0);
 expect(readSource).toHaveBeenCalledTimes(kind==='cell'?1:0);
});

it.each(['running', 'completed'] as const)('opens the %s Cell bubble in the sidebar without expanding inline output', async status => {
 const sessionId = randomIdentity('session'), attemptId = randomIdentity('attempt');
 const readSource = vi.spyOn(agentCellApi, 'source').mockResolvedValue({
  source_exec_attempt_id: attemptId,
  source: {status:'AVAILABLE',text:'console.log(1)',offset_chars:0,returned_chars:14,total_chars:14,has_more:false,next_offset_chars:null},
  live_cell: null,
 });
 let workspace: ReturnType<typeof useDesktopWorkspace>;
 function Probe() { workspace = useDesktopWorkspace(); return null; }
 const onShow = vi.fn(), readOutput = vi.fn();
 const messages: Message[] = [{id:'cell-request',role:'assistant',assistantKind:'tool-request',time:'',body:'',
  traces:[{id:'cell-call',kind:'tool',toolName:'exec_cell',attemptId,title:'运行脚本',subtitle:'脚本已接纳',status,
   resultText:'inline Cell receipt',resultEntryId:'cell-result'}]}];
 const view = renderWithToolDetails(<DesktopWorkspaceProvider sessionId={sessionId} onShow={onShow}>
  <Probe/><ConversationMessages messages={messages} outputOwnerKey={sessionId} onReadToolOutput={readOutput} onNotify={vi.fn()}/>
 </DesktopWorkspaceProvider>);
 fireEvent.click(screen.getByRole('button', {name:'展开处理过程'}));
 expect(screen.queryByRole('button', {name:'查看源码'})).toBeNull();
 const bubble = await screen.findByRole('button', {name:'查看运行脚本'});
 expect(bubble.hasAttribute('aria-expanded')).toBe(false);
 fireEvent.click(bubble);
 await waitFor(() => expect(onShow).toHaveBeenCalledTimes(1));
 const tab = workspace!.tabs.find(item => item.id === workspace!.activeId)!;
 expect(tab.kind).toBe('cell');
 expect(tab.sessionId).toBe(sessionId);
 if (tab.kind === 'cell') expect(tab.sourceExecAttemptId).toBe(attemptId);
 expect(readSource).toHaveBeenCalledTimes(1);
 expect(view.container.querySelector('.trace-card.is-expanded')).toBeNull();
 expect(screen.queryByText('inline Cell receipt')).toBeNull();
 expect(readOutput).not.toHaveBeenCalled();
});

it('keeps process and final views distinct while targeting the canonical entry', async () => {
  const readEnd = vi.fn(async () => {}), fork = vi.fn(async () => {}), hydrate = vi.fn(async () => {});
  const answer: Message = {id:'entry:final',role:'assistant',assistantKind:'terminal',turnId:'turn:one',rootFinal:true,
    forkEligible:true,time:'',body:'已完成的回答',status:'completed',sourceEntryIds:['entry:final'],
    reasoning:[{id:'reasoning-block:one',kind:'full',body:'处理过程中的思考'}]};
  const view = render(<WorkbenchView {...props({isRunning:false,messages:[answer],onReadProcessEnd:readEnd,onFork:fork,onHydrateEntries:hydrate})} />);
  fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
  await waitFor(() => expect(readEnd).toHaveBeenCalledWith('entry:final', expect.any(AbortSignal)));
  await waitFor(() => expect(view.container.querySelectorAll('[data-source-entry="entry:final"]')).toHaveLength(2));
  expect(view.container.querySelector('[data-source-entry="entry:final:process"]')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'从此处分叉'}));
  expect(fork).toHaveBeenCalledWith('entry:final');
  expect(hydrate).not.toHaveBeenCalledWith(expect.arrayContaining(['entry:final:process']), expect.anything());
});

it('keeps a detached live view out of canonical history targets', () => {
  const hydrate = vi.fn(async () => {});
  const message: Message = {id:'view:aaaaaaaaaaaaaaaaaaaaaaaaaa',viewSource:{kind:'detached-result',id:'view:aaaaaaaaaaaaaaaaaaaaaaaaaa'},
    role:'assistant',assistantKind:'tool-request',turnId:'turn:active',time:'',body:'',status:'running',contentState:'unloaded',
    traces:[{id:'view:aaaaaaaaaaaaaaaaaaaaaaaaaa',kind:'tool',title:'操作结果',subtitle:'调用信息尚未加载',status:'running',resultText:'已收到'}]};
  const view=render(<WorkbenchView {...props({isRunning:true,activeTurnId:'turn:active',messages:[message],onHydrateEntries:hydrate})}/>);
  expect(view.container.querySelector('[data-source-entry="view:aaaaaaaaaaaaaaaaaaaaaaaaaa"]')).toBeNull();
  expect(hydrate).not.toHaveBeenCalled();
});


it('renders media time navigation in the actual completed result card alongside canonical images', async () => {
  const open=vi.fn();
  const api: FilePreviewApi={open:vi.fn(),close:vi.fn(),snapshot:vi.fn(),page:vi.fn(),action:vi.fn(),annotations:vi.fn()};
  const ref='image:aaaaaaaaaaaaaaaaaaaaaaaaaa';
  const read=vi.fn(async()=>({bytes:new Uint8Array([1,2,3]),mediaType:'image/png',width:2,height:1}));
  const businessValue={target:{kind:'PATH',path:'/project/movie.mp4'},meta:{status:'SUCCESS' as const},content:[
    {type:'text' as const,value:'已读取所请求的画面。\n'},
    {type:'object' as const,value:{frames:[{n:1,t:12.125}]}},
    {type:'image' as const,value:{kind:'IMAGE_REF' as const,image_ref:ref}},
  ]};
  render(<FileLinkContext.Provider value={{imageOwnerKey:'images',open:vi.fn(),readImageReference:read}}>
    <FileMediaContext.Provider value={{api,ownerKey:'owner',sessionId:'session',open}}><WorkbenchView {...props({isRunning:false,messages:[{id:'media-answer',role:'assistant',time:'现在',body:'',status:'completed',traces:[{id:'media-read',kind:'read',toolName:'read_video_frames',title:'读取画面',subtitle:'已完成',status:'completed',businessValue}]}]})}/></FileMediaContext.Provider>
  </FileLinkContext.Provider>);
  expect(open).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
  fireEvent.click(screen.getByRole('button',{name:'展开工具详情：read_video_frames'}));
  expect(screen.getByRole('region',{name:'工具完整结果'})).toBeDefined();
  await waitFor(()=>expect(read).toHaveBeenCalledExactlyOnceWith(ref,expect.any(AbortSignal)));
  expect(await screen.findByRole('img',{name:'工具读取的图片'})).toBeDefined();
  fireEvent.click(screen.getByRole('button',{name:'0:12.125'}));
  expect(open).toHaveBeenCalledExactlyOnceWith('/project/movie.mp4',12.125);
  expect(api.open).not.toHaveBeenCalled();
});

it('expands and copies an MCP structured-only business result through the trace card',async()=>{
 const copy=vi.fn(async(_text:string)=>{});
 stubClipboard(copy);
 const structuredContent={forecast:'sunny',days:[{high:23,low:15}]};
 render(<WorkbenchView {...props({isRunning:false,messages:[{id:'mcp-answer',role:'assistant',time:'现在',body:'',status:'completed',traces:[{
   id:'mcp-read',kind:'read',toolName:'call_mcp_tool',title:'读取天气',subtitle:'已完成',status:'completed',
   businessValue:{meta:{status:'SUCCESS'},content:[],structuredContent},
 }]}]})}/>);
 fireEvent.click(screen.getByRole('button',{name:'展开处理过程'}));
 fireEvent.click(screen.getByRole('button',{name:'展开工具详情：call_mcp_tool'}));
 const details=document.querySelector<HTMLDetailsElement>('.tool-result-details')!;
 expect(details.open).toBe(false);
 details.open=true;
 expect(details.querySelector('pre')?.textContent).toBe(JSON.stringify(structuredContent,null,2));
 fireEvent.click(screen.getByRole('button',{name:'复制结构化结果'}));
 await waitFor(()=>expect(copy).toHaveBeenCalledExactlyOnceWith(JSON.stringify(structuredContent,null,2)));
});
