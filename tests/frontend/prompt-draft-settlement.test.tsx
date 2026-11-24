import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import PulsaraApp from '../../frontend/app/pulsara-app';
import { randomIdentity } from '../../frontend/lib/identity';
import { PromptDraftStore } from '../../frontend/lib/prompt-draft';
import {
  RuntimeApiError,
  type CommandReceipt,
  type RuntimeProjection,
} from '../../frontend/lib/runtime-adapter';
import {
  deferred,
  FakeAdapter,
  initialSession,
  projection,
  renderWorkbench,
  sessionItemName,
  textPrompt,
  typeComposer,
} from './pulsara-app-fixture';

const transportFailure = () => new RuntimeApiError('LOCAL_TRANSPORT_UNAVAILABLE', '连接断开。', true);
const composer = () => screen.getByRole('textbox', { name: '发送给 Pulsara' });
const queueReceipt = (commandId: string, queueItemId: string): CommandReceipt => ({
  commandId,
  status: 'pending',
  publicCode: 'PROMPT_QUEUED',
  promptDelivery: { queueItemId, queueStatus: 'PENDING', deliveryMode: 'new-turn', execution: null },
});
const idle = () => ({ ...projection(''), messages: [], isRunning: false, activeTurnId: undefined });

afterEach(() => vi.restoreAllMocks());

it.each(['original', 'edited', 'not found'] as const)(
  'settles an exact draft after the submit request triggers reconnect (%s)',
  async outcome => {
    const clear = vi.spyOn(PromptDraftStore.prototype, 'clearIfSnapshot');
    const adapter = new FakeAdapter();
    adapter.connectionValue = idle();
    const readLatestHistory = vi.fn(async () => idle());
    const connect = adapter.connect.bind(adapter);
    vi.spyOn(adapter, 'connect').mockImplementation(async (...args) => {
      const next = await connect(...args);
      return args[2] === false ? Object.assign(next, { readLatestHistory }) : next;
    });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('textbox', { name: '发送给 Pulsara' });
    const first = adapter.lastConnection!;
    const receipt = deferred<CommandReceipt>();
    first.submitPrompt.mockReturnValueOnce(receipt.promise);
    await typeComposer('确认这份原始草稿');
    fireEvent.click(screen.getByRole('button', { name: '发送', exact: true }));
    await waitFor(() => expect(first.submitPrompt).toHaveBeenCalledOnce());
    if (outcome === 'edited') await typeComposer(' 和后续编辑');
    const beforeReconnect = composer().textContent;
    const [commandId] = first.submitPrompt.mock.calls[0];
    if (outcome !== 'not found') adapter.queryCommandResult = queueReceipt(commandId, randomIdentity('queue'));

    await act(async () => receipt.reject(transportFailure()));
    const replacement = adapter.lastConnection!;
    expect(replacement).not.toBe(first);
    expect(replacement.queryCommand).toHaveBeenCalledWith(commandId);
    expect(replacement.submitPrompt).not.toHaveBeenCalled();
    expect(readLatestHistory).not.toHaveBeenCalled();
    expect(adapter.connectCalls).toHaveLength(2);
    expect(adapter.connectCalls.at(-1)).toMatchObject({ sessionId: initialSession.id, reopenTab: false });
    await screen.findAllByText(outcome === 'not found' ? '提交状态未知' : '输入已接受');
    expect(composer().textContent).toBe(outcome === 'original' ? '' : beforeReconnect);
    expect((screen.getByRole('button', { name: '发送', exact: true }) as HTMLButtonElement).disabled)
      .toBe(outcome === 'original');
    expect(clear).toHaveBeenCalledTimes(outcome === 'not found' ? 0 : 1);
  },
);

it.each([
  { source: 'queue', edited: false, duplicateReceipt: true },
  { source: 'queue', edited: true, duplicateReceipt: false },
  { source: 'transcript', edited: false, duplicateReceipt: false },
  { source: 'query', edited: false, duplicateReceipt: false },
] as const)(
  'settles when observation reconnects first ($source, edited=$edited, duplicate=$duplicateReceipt)',
  async ({ source, edited, duplicateReceipt }) => {
    const clear = vi.spyOn(PromptDraftStore.prototype, 'clearIfSnapshot');
    const adapter = new FakeAdapter();
    const active = { ...idle(), isRunning: true, activeTurnId: randomIdentity('turn') };
    adapter.connectionValue = active;
    const observation = deferred<RuntimeProjection>();
    const connect = adapter.connect.bind(adapter);
    vi.spyOn(adapter, 'connect').mockImplementation(async (...args) => {
      const next = await connect(...args);
      if (adapter.connectCalls.length === 1) vi.spyOn(next, 'observe').mockReturnValueOnce(observation.promise);
      return next;
    });
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await screen.findByRole('textbox', { name: '发送给 Pulsara' });
    const first = adapter.lastConnection!;
    const pending = deferred<CommandReceipt>();
    first.submitPrompt.mockReturnValueOnce(pending.promise);
    const submitted = '观察连接恢复后应结算这条输入';
    await typeComposer(submitted);
    fireEvent.click(screen.getByRole('button', { name: '排队发送' }));
    await waitFor(() => expect(first.submitPrompt).toHaveBeenCalledOnce());
    if (edited) await typeComposer(' 和后续编辑');
    const draft = composer().textContent;
    const [commandId] = first.submitPrompt.mock.calls[0];
    const queueItemId = randomIdentity('queue');
    const entryId = randomIdentity('entry');
    if (source === 'queue') {
      adapter.connectionValue = {
        ...active, queuedCount: 1, queuedPrompts: [{
          queueItemId, commandId, sourceKind: 'command', sequence: '1', status: 'pending',
          deliveryMode: 'new-turn', content: textPrompt(submitted), permission: 'bypass-permissions',
        }],
      };
    } else if (source === 'transcript') {
      adapter.connectionValue = { ...active, messages: [{
        id: entryId, role: 'user', userKind: 'prompt', turnId: active.activeTurnId,
        body: submitted, time: '现在',
        inputSource: { identityKind: 'queue', sourceKind: 'command', commandId, queueItemId, deliveryMode: 'new-turn' },
      }] };
    } else {
      adapter.queryCommandResult = {
        commandId, status: 'succeeded',
        promptDelivery: {
          queueItemId, queueStatus: 'CONSUMED', consumedEntryId: entryId, deliveryMode: 'new-turn', execution: null,
        },
      };
    }

    await act(async () => observation.reject(transportFailure()));
    await waitFor(() => expect(adapter.lastConnection).not.toBe(first));
    await waitFor(() => expect(clear).toHaveBeenCalledOnce());
    const replacement = adapter.lastConnection!;
    if (source === 'query') expect(replacement.queryCommand).toHaveBeenCalledWith(commandId);
    if (source === 'queue') expect(screen.getByRole('region', { name: '等待处理的输入' })
      .querySelector(`[data-queue-item-id="${queueItemId}"]`)).toBeTruthy();
    if (source === 'transcript') expect(screen.getAllByText(submitted)).toHaveLength(1);
    expect(replacement.submitPrompt).not.toHaveBeenCalled();

    await act(async () => {
      if (duplicateReceipt) pending.resolve(queueReceipt(commandId, queueItemId));
      else pending.reject(transportFailure());
    });
    expect(composer().textContent).toBe(edited ? draft : '');
    expect(clear).toHaveBeenCalledOnce();
    expect(first.submitPrompt).toHaveBeenCalledOnce();
    expect(replacement.submitPrompt).not.toHaveBeenCalled();
  },
);

it('clears only the submitted session draft when its direct receipt arrives in another session', async () => {
  const clear = vi.spyOn(PromptDraftStore.prototype, 'clearIfSnapshot');
  const adapter = new FakeAdapter();
  const other = { ...initialSession, id: randomIdentity('session'), title: '另一份草稿', live: false };
  adapter.sessions.push(other);
  adapter.connectionValue = idle();
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByRole('textbox', { name: '发送给 Pulsara' });
  const initial = document.getElementById(initialSession.id)!;
  const first = adapter.lastConnection!;
  const receipt = deferred<CommandReceipt>();
  first.submitPrompt.mockReturnValueOnce(receipt.promise);
  await typeComposer('只清除已送出的原稿');
  fireEvent.click(screen.getByRole('button', { name: '发送', exact: true }));
  await waitFor(() => expect(first.submitPrompt).toHaveBeenCalledOnce());
  fireEvent.click(screen.getByRole('button', { name: sessionItemName(/另一份草稿/) }));
  const otherWindow = within(await waitFor(() => {
    const element = document.getElementById(other.id);
    expect(element).toBeTruthy();
    return element!;
  }));
  await typeComposer('保留另一会话的输入', otherWindow);

  const [commandId] = first.submitPrompt.mock.calls[0];
  await act(async () => receipt.resolve(queueReceipt(commandId, randomIdentity('queue'))));
  expect(clear.mock.calls.map(([sessionId]) => sessionId)).toEqual([initialSession.id]);
  expect(initial.querySelector('[contenteditable]')?.textContent).toBe('');
  expect(otherWindow.getByRole('textbox', { name: '发送给 Pulsara' }).textContent).toBe('保留另一会话的输入');
});

it.each(['rejected', 'failed'] as const)('retains the draft when the prompt returns %s before admission', async status => {
  const clear = vi.spyOn(PromptDraftStore.prototype, 'clearIfSnapshot');
  const adapter = new FakeAdapter();
  adapter.connectionValue = idle();
  renderWorkbench(<PulsaraApp adapter={adapter} />);
  await screen.findByRole('textbox', { name: '发送给 Pulsara' });
  const first = adapter.lastConnection!;
  first.submitPrompt.mockImplementationOnce(async commandId => ({
    commandId, status, publicCode: 'INVALID_PROMPT', publicMessage: '拒绝此输入。',
  }));
  await typeComposer('仍可编辑的拒绝草稿');
  fireEvent.click(screen.getByRole('button', { name: '发送', exact: true }));
  await screen.findAllByText('输入被拒绝');
  expect(composer().textContent).toBe('仍可编辑的拒绝草稿');
  expect(clear).not.toHaveBeenCalled();
  expect(first.submitPrompt).toHaveBeenCalledOnce();
  expect(adapter.connectCalls).toHaveLength(1);
});

it.each(['edited', 'choices only'] as const)(
  'keeps the next click’s permission and plan when a formerly unknown command settles (%s)',
  async outcome => {
    const adapter = new FakeAdapter();
    adapter.connectionValue = idle();
    renderWorkbench(<PulsaraApp adapter={adapter} />);
    await typeComposer('first');
    const first = adapter.lastConnection!;
    const choose = (current: string, choice: RegExp) => {
      fireEvent.click(screen.getByRole('button', {name: current, exact: true}));
      fireEvent.click(screen.getByRole('button', {name: choice}));
    };
    const togglePlan = (label: string) => {
      fireEvent.click(screen.getByRole('button', {name: '添加文件、技能或规划'}));
      fireEvent.click(screen.getByRole('button', {name: label, exact: true}));
    };
    choose('完全访问', /只读.*只观察/);
    togglePlan('先规划');
    first.submitPrompt.mockRejectedValueOnce(transportFailure());
    fireEvent.click(screen.getByRole('button', {name: '发送', exact: true}));
    await screen.findAllByText('提交状态未知');
    const replacement = adapter.lastConnection!;
    const [commandId, , permission] = first.submitPrompt.mock.calls[0];
    expect(permission).toBe('read-only');
    expect(first.enterPlan).toHaveBeenCalledWith('read-only');

    // The final values equal the original ones, but both are newer user choices.
    choose('只读', /每次询问.*每次有副作用/);
    choose('每次询问', /只读.*只观察/);
    togglePlan('本轮先规划');
    togglePlan('先规划');
    if (outcome === 'edited') await typeComposer(' second');
    const submittedText = composer().textContent;
    await act(async () => replacement.publishRead({
      ...idle(), eventSequence: 2, queuedCount: 1, queuedPrompts: [{
        queueItemId: randomIdentity('queue'), commandId, sourceKind: 'command', sequence: '1',
        status: 'pending', deliveryMode: 'new-turn', content: textPrompt('first'), permission: 'read-only',
      }],
    }));
    expect(composer().textContent).toBe(outcome === 'edited' ? submittedText : '');
    expect(screen.getByRole('button', {name: '只读', exact: true})).toBeTruthy();
    if (outcome === 'choices only') await typeComposer('second');
    fireEvent.click(screen.getByRole('button', {name: /^(排队发送|发送)$/}));
    await waitFor(() => expect(replacement.submitPrompt).toHaveBeenCalledOnce());
    expect(replacement.submitPrompt.mock.calls[0][2]).toBe('read-only');
    expect(replacement.enterPlan).toHaveBeenCalledWith('read-only');
  },
);
