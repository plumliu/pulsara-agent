import { agentCellApi } from '../../frontend/lib/agent-cell-api';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ComponentProps } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { BackgroundProcess } from '../../frontend/lib/runtime-adapter';
import type { CapabilitySnapshot } from '../../frontend/lib/pulsara-types';
import { DesktopWorkspaceProvider, useDesktopWorkspace } from '../../frontend/components/desktop-workspace';
import { InspectorPanel } from '../../frontend/components/inspector-panel';

afterEach(cleanup);

function Panel(props: ComponentProps<typeof InspectorPanel>) {
  return <DesktopWorkspaceProvider sessionId={props.session.id} onShow={() => {}}><InspectorPanel {...props} /></DesktopWorkspaceProvider>;
}

const backgroundProcess: BackgroundProcess = {
  processId: 'process-one',
  command: 'sleep 30',
  cwd: '/tmp/pr03',
  status: 'running',
  physicalState: 'RUNNING',
  ioMode: 'pipe',
  streamId: 'stream-one',
  outputCursor: '0',
  retainedFromCursor: '0',
  durationSeconds: 1,
  timedOut: false,
  originTurnId: 'turn-root',
};

const capabilitySnapshot: CapabilitySnapshot = {
  sessionId: 'session-one',
  workspacePath: '/tmp/pr03',
  workspaceKind: 'quick',
  credentialScopeKey: 'workspace-one',
  adoption: { scope: 'workspace', pending: false, when: 'next-provider-dispatch' },
  skills: {
    status: 'ready',
    configPath: '/tmp/pr03/.pulsara/skills.yaml',
    items: [
      {
        id: 'workspace-skill',
        name: '工作区技能',
        description: '工作区能力',
        location: '/tmp/pr03/.agents/skills/workspace-skill/SKILL.md',
        path: '/tmp/pr03/.agents/skills/workspace-skill/SKILL.md',
        source: 'workspace',
        editable: true,
        enabled: true,
        effective: true,
        configured: true,
        authoringNotes: [],
      },
      {
        id: 'user-skill',
        name: '用户技能',
        description: '继承的用户能力',
        location: '/Users/test/.agents/skills/user-skill/SKILL.md',
        path: '/Users/test/.agents/skills/user-skill/SKILL.md',
        source: 'user',
        editable: false,
        enabled: true,
        effective: true,
        configured: false,
        authoringNotes: [],
      },
    ],
    issues: [],
    details: [],
    roots: [],
  },
  mcp: {
    configPath: '/tmp/pr03/.pulsara/mcp.yaml',
    servers: [
      {
        id: 'workspace-mcp',
        name: '工作区 MCP',
        source: 'workspace',
        editable: true,
        enabled: true,
        configuredEnabled: true,
        needsApproval: false,
        effective: true,
        status: 'ready',
        availableToSubagents: false,
        toolCount: 0,
        discoveredToolCount: 0,
        resourceCount: 0,
        resourceTemplateCount: 0,
        promptCount: 0,
        instructions: '',
        hasFailure: false,
        tools: [],
      },
      {
        id: 'user-mcp',
        name: '用户 MCP',
        source: 'user',
        editable: false,
        enabled: true,
        configuredEnabled: true,
        needsApproval: false,
        effective: true,
        status: 'ready',
        availableToSubagents: false,
        toolCount: 0,
        discoveredToolCount: 0,
        resourceCount: 0,
        resourceTemplateCount: 0,
        promptCount: 0,
        instructions: '',
        hasFailure: false,
        tools: [],
      },
    ],
  },
};

function props(overrides: Partial<ComponentProps<typeof InspectorPanel>> = {}): ComponentProps<typeof InspectorPanel> {
  return {
    adapter: {openAgentReader: vi.fn(), createAgentContentReader: vi.fn()},
    sessionContentAvailable: true,
    projectMcpForms: {
      preview: vi.fn(async () => []),
      import: vi.fn(async () => true),
      test: vi.fn(async () => ({ status: 'ready' as const, tools: 0, resources: 0, resource_templates: 0, prompts: 0 })),
      authorize: vi.fn(async () => undefined),
    },
    session: { id: 'session-one', title: 'PR03 会话', subtitle: '', status: 'running', updatedAt: '刚刚', live: true },
    isOpen: true,
    loading: false,
    canControl: false,
    capabilities: undefined,
    capabilityLoading: true,
    capabilityError: undefined,
    capabilityBusy: undefined,
    error: undefined,
    onRetry: vi.fn(),
    onReadToolOutput: vi.fn(),
    onReadPromptImage: vi.fn(),
    backgroundOwnerKey: 'session-one:host-one',
    backgroundHostSessionId: 'host-one',
    onLoadBackgroundProcesses: vi.fn(async () => ({ processes: [backgroundProcess] })),
    onReadBackgroundProcessLog: vi.fn(async () => ({
      process: backgroundProcess,
      output: '',
      outputCursor: '0',
      retainedFromCursor: '0',
      gapBeforeOutput: false,
      truncatedByResponseBound: false,
      sourceCoverage: 'COMPLETE',
    })),
    onPrepareBackgroundControl: vi.fn(), onTerminateBackgroundProcess: vi.fn(),
    onQueryControl: vi.fn(async () => ({ status: 'RESULT_UNAVAILABLE' as const })),
    onRetryCapabilities: vi.fn(),
    onToggleProjectSkill: vi.fn(async () => undefined),
    onPreviewProjectSkills: vi.fn(async () => []),
    onInstallProjectSkill: vi.fn(async () => undefined),
    onRemoveProjectSkill: vi.fn(async () => undefined),
    onCreateProjectMcp: vi.fn(async () => undefined),
    onEditProjectMcp: vi.fn(async () => undefined),
    onToggleProjectMcp: vi.fn(async () => undefined),
    onRemoveProjectMcp: vi.fn(async () => undefined),
    onReconnectProjectMcp: vi.fn(async () => undefined),
    onOpenHomeSettings: vi.fn(),
    onOpenUserCapabilities: vi.fn(),
    onShowProjectScopeNotice: vi.fn(),
    onPickDirectory: vi.fn(async () => null),
    onNotify: vi.fn(),
    onClose: vi.fn(),
    ...overrides,
  };
}

describe('InspectorPanel PR03 production navigation', () => {
  it('keeps the process card in the transition destination while its fresh metadata is pending', async () => {
    const load = vi.fn()
      .mockResolvedValueOnce({ processes: [backgroundProcess] })
      .mockImplementation(() => new Promise(() => {}));
    const readLog = vi.fn();
    const original = document.startViewTransition;
    let view: ReturnType<typeof render>;
    const transition = vi.fn(({ update }: { update: () => void }) => {
      update();
      const detail = view.container.querySelector('.process-detail')!;
      expect(detail).toBeTruthy();
      expect(within(detail.querySelector('header')!).getByText(backgroundProcess.command)).toBeTruthy();
      expect(within(detail as HTMLElement).getByText(backgroundProcess.cwd)).toBeTruthy();
      expect(view.container.querySelector('.workspace-loading')).toBeNull();
      expect(readLog).not.toHaveBeenCalled();
      return { ready: Promise.resolve(), finished: Promise.resolve() };
    });
    Object.defineProperty(document, 'startViewTransition', { configurable: true, value: transition });
    try {
      const base = props({ onLoadBackgroundProcesses: load, onReadBackgroundProcessLog: readLog });
      view = render(<Panel {...base} />);
      fireEvent.click(screen.getByRole('button', { name: '进程' }));
      fireEvent.click(await screen.findByRole('button', { name: /^sleep 30/ }));
      expect(transition).toHaveBeenCalledWith(expect.objectContaining({ types: ['process-detail'] }));
      await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
      expect(readLog).not.toHaveBeenCalled();
      view.rerender(<Panel {...base} backgroundHostSessionId="host-replacement" />);
      expect(within(screen.getByRole('tabpanel')).getByRole('status')).toBeTruthy();
      expect(load).toHaveBeenCalledTimes(2);
      expect(readLog).not.toHaveBeenCalled();
      expect(view.container.querySelector('.process-detail')).toBeNull();
    } finally { Object.defineProperty(document, 'startViewTransition', { configurable: true, value: original }); }
  });

  it('creates tabs from all five category buttons immediately after the selected tab', async () => {
    const agents = vi.spyOn(agentCellApi, 'agents').mockResolvedValue({ agents: [], next_cursor: null });
    const cells = vi.spyOn(agentCellApi, 'cells').mockResolvedValue({ cells: [], next_cursor: null, has_more: false });
    try {
      render(<Panel {...props()} />);
      const navigation = screen.getByRole('navigation', { name: '工作区入口' });
      const tabs = () => within(screen.getByRole('tablist', { name: '打开的内容' }));
      const order = () => tabs().getAllByRole('tab');
      const selected = () => tabs().getByRole('tab', {selected: true});
      fireEvent.click(within(navigation).getByRole('button', { name: '能力' }));
      const capabilities = selected();
      fireEvent.click(within(navigation).getByRole('button', { name: '进程' }));
      const processes = selected();
      fireEvent.click(capabilities);
      fireEvent.click(within(navigation).getByRole('button', { name: '子代理' }));
      const agentsTab = selected();
      expect(order()).toEqual([capabilities, agentsTab, processes]);
      fireEvent.click(capabilities);
      fireEvent.click(within(navigation).getByRole('button', { name: 'cell' }));
      const cellsTab = selected();
      expect(order()).toEqual([capabilities, cellsTab, agentsTab, processes]);
      fireEvent.click(capabilities);
      fireEvent.click(within(navigation).getByRole('button', { name: '网页' }));
      const browser = selected();
      expect(order()).toEqual([capabilities, browser, cellsTab, agentsTab, processes]);
      fireEvent.click(within(navigation).getByRole('button', { name: '进程' }));
      expect(order()).toEqual([capabilities, browser, cellsTab, agentsTab, processes]);
      expect(selected()).toBe(processes);
      await waitFor(() => expect(agents).toHaveBeenCalled());
      expect(cells).toHaveBeenCalled();
    } finally { agents.mockRestore(); cells.mockRestore(); }
  });

  it('keeps the empty skills panel and warning stable during background capability refreshes', () => {
    const snapshot: CapabilitySnapshot = {
      ...capabilitySnapshot,
      skills: { ...capabilitySnapshot.skills, items: [], details: ['Plugin Skill definitions are unavailable'] },
    };
    const base = props({ capabilities: snapshot, capabilityLoading: false });
    const view = render(<Panel {...base} />);
    fireEvent.click(screen.getByRole('button', { name: '能力' }));
    const panel = screen.getByRole('tabpanel');
    const empty = panel.querySelector('.inspector-empty');
    const warning = panel.querySelector('.task-inventory-notice--error');
    expect(empty).toBeTruthy();
    expect(warning).toBeTruthy();
    for (const loading of [true, false, true, false]) {
      view.rerender(<Panel {...base} capabilityLoading={loading} />);
      expect(panel.querySelector('.inspector-empty')).toBe(empty);
      expect(panel.querySelector('.task-inventory-notice--error')).toBe(warning);
      expect(within(panel).queryByRole('status')).toBeNull();
      expect(view.container.querySelector('.project-capability-panel')?.getAttribute('aria-busy')).toBe(String(loading));
    }
  });

  it('shows loading rather than an empty result before the first capability snapshot arrives', () => {
    render(<Panel {...props()} />);
    fireEvent.click(screen.getByRole('button', { name: '能力' }));
    const panel = screen.getByRole('tabpanel');
    expect(within(panel).getByRole('status').closest('[aria-busy=true]')).toBeTruthy();
    expect(panel.querySelector('.inspector-empty')).toBeNull();
  });

  it('does not describe an unavailable skill catalog as having no installed skills', () => {
    const snapshot: CapabilitySnapshot = {
      ...capabilitySnapshot,
      skills: { ...capabilitySnapshot.skills, status: 'attention', items: [], details: ['Plugin Skill definitions are unavailable'] },
    };
    render(<Panel {...props({ capabilities: snapshot, capabilityLoading: false })} />);
    fireEvent.click(screen.getByRole('button', { name: '能力' }));
    const panel = screen.getByRole('tabpanel');
    expect(panel.querySelector('.task-inventory-notice--error')).toBeTruthy();
    expect(panel.querySelector('.inspector-empty')).toBeNull();
  });

  it('closes capability editing on control loss and keeps it closed after control returns', () => {
    const base = props({ capabilities: capabilitySnapshot, capabilityLoading: false, canControl: true });
    const view = render(<Panel {...base} />);
    fireEvent.click(screen.getByRole('button', { name: '能力' }));
    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    expect(screen.getByRole('dialog')).toBeTruthy();

    view.rerender(<Panel {...base} canControl={false} />);
    expect(screen.queryByRole('dialog')).toBeNull();
    view.rerender(<Panel {...base} />);
    expect(screen.queryByRole('dialog')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(base.onCreateProjectMcp).not.toHaveBeenCalled();
    expect(base.onInstallProjectSkill).not.toHaveBeenCalled();
  });

  it('keeps an unselected session out of data loading and loads after selection', async () => {
    const loadBackground = vi.fn(async () => ({ processes: [backgroundProcess] }));
    const emptyProps = props({
      session: { id: '', title: '尚未选择会话', subtitle: '', status: 'draft', updatedAt: '', live: false },
      onLoadBackgroundProcesses: loadBackground,
      capabilityLoading: false,
    });
    const panel = render(<Panel {...emptyProps} />);
    fireEvent.click(screen.getByRole('button', { name: '能力' }));
    expect(within(screen.getByRole('tabpanel')).getByRole('status')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '添加' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '进程' }));
    expect(within(screen.getByRole('tabpanel')).getByRole('status')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
    expect(loadBackground).not.toHaveBeenCalled();

    panel.rerender(<Panel {...props({ onLoadBackgroundProcesses: loadBackground })} />);
    fireEvent.click(screen.getByRole('button', { name: '进程' }));
    expect(await screen.findByText('sleep 30')).toBeTruthy();
    expect(loadBackground).toHaveBeenCalledWith(undefined);

    panel.rerender(<Panel {...emptyProps} />);
    expect(within(screen.getByRole('tabpanel')).getByRole('status')).toBeTruthy();
    expect(screen.queryByText('sleep 30')).toBeNull();
  });

  it('keeps capability and background navigation available', async () => {
    const loadBackground = vi.fn(async () => ({ processes: [backgroundProcess] }));
    render(<Panel {...props({ onLoadBackgroundProcesses: loadBackground })} />);

    const navigation = screen.getByRole('navigation', { name: '工作区入口' });
    expect(screen.queryAllByRole('tab')).toHaveLength(0);
    fireEvent.click(within(navigation).getByRole('button', { name: '能力' }));
    expect(screen.getByRole('tab', { name: '能力' })).toBeTruthy();
    expect(within(screen.getByRole('tabpanel')).getByRole('status').closest('[aria-busy=true]')).toBeTruthy();

    fireEvent.click(within(navigation).getByRole('button', { name: '进程' }));
    await waitFor(() => expect(loadBackground).toHaveBeenCalledWith(undefined));
    expect(await screen.findByText('sleep 30')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '终止 sleep 30' })).toBeNull();

    fireEvent.click(within(navigation).getByRole('button', { name: '能力' }));
    expect(within(screen.getByRole('tabpanel')).getByRole('status').closest('[aria-busy=true]')).toBeTruthy();
  });

  it('keeps capability tabs on the left, groups MCP actions on the right, and shows effective totals', () => {
    render(<Panel {...props({ capabilities: capabilitySnapshot, capabilityLoading: false })} />);
    fireEvent.click(screen.getByRole('button', { name: '能力' }));

    const tabs = screen.getByRole('tablist', { name: '能力类型' });
    expect(within(tabs).getByRole('tab', { name: '技能 2' })).toBeTruthy();
    expect(within(tabs).getByRole('tab', { name: 'MCP 2' })).toBeTruthy();

    const actions = screen.getByRole('group', { name: '能力操作' });
    expect(Array.from(tabs.parentElement!.children)).toEqual([tabs, actions]);
    const add = () => within(actions).getByRole('button', {name: '添加'});
    expect(within(actions).getAllByRole('button')).toEqual([add()]);

    fireEvent.click(within(tabs).getByRole('tab', { name: 'MCP 2' }));

    expect(screen.getByRole('tablist', { name: '能力类型' })).toBe(tabs);
    const importMcp = within(actions).getByRole('button', {name: '导入 MCP'});
    expect(within(actions).getAllByRole('button')).toEqual([importMcp, add()]);
    expect(importMcp.className).toBe(add().className);
  });

  it('animates the inherited list and opens MCP details in a separate flat tab', () => {
    const view = render(<Panel {...props({ capabilities: capabilitySnapshot, capabilityLoading: false })} />);
    fireEvent.click(screen.getByRole('button', { name: '能力' }));
    fireEvent.click(screen.getByRole('tab', { name: 'MCP 2' }));

    const inheritedToggle = screen.getByRole('button', { name: '继承的能力1' });
    const inheritedGroup = inheritedToggle.closest('.project-capability-group')!;
    const inheritedDisclosure = inheritedGroup.querySelector('.project-capability-group__disclosure')!;
    expect(inheritedDisclosure.classList.contains('is-open')).toBe(false);

    fireEvent.click(inheritedToggle);
    expect(inheritedDisclosure.classList.contains('is-open')).toBe(true);
    const mcpRow = screen.getByText('用户 MCP').closest('.project-capability-row')!;
    expect(mcpRow.querySelector('.project-capability-row__detail')).toBeNull();
    expect(within(mcpRow as HTMLElement).queryByRole('button', { name: '展开详情' })).toBeNull();

    fireEvent.click(inheritedToggle);
    expect(inheritedDisclosure.classList.contains('is-open')).toBe(false);
    expect(view.container.querySelector('.project-capability-group__items')).toBeTruthy();
    fireEvent.click(inheritedToggle);
    fireEvent.click(within(mcpRow as HTMLElement).getByRole('button', { name: /用户 MCP/ }));
    expect(screen.getByRole('tab', { name: '用户 MCP' })).toBeTruthy();
    expect(screen.queryByRole('tablist', { name: '能力类型' })).toBeNull();
    expect(screen.queryByRole('button', { name: /继承的能力/ })).toBeNull();
    expect(screen.queryByRole('button', { name: '收起详情' })).toBeNull();
    expect(view.container.querySelector('.project-mcp-detail .project-capability-row__detail')).toBeTruthy();
  });
});

it('keeps the original MCP identity unavailable after removal or Host replacement without reconnecting', () => {
  const base = props({ capabilities: capabilitySnapshot, capabilityLoading: false, canControl: true });
  const view = render(<Panel {...base} />);
  fireEvent.click(screen.getByRole('button', { name: '能力' }));
  fireEvent.click(screen.getByRole('tab', { name: 'MCP 2' }));
  fireEvent.click(screen.getByRole('button', { name: /^工作区 MCP/ }));
  expect(screen.getByRole('tab', { name: '工作区 MCP' })).toBeTruthy();
  expect(base.onReconnectProjectMcp).not.toHaveBeenCalled();
  expect(screen.queryByRole('tablist', { name: '能力类型' })).toBeNull();
  expect(screen.queryByRole('group', { name: '能力操作' })).toBeNull();
  expect(screen.getByRole('tabpanel').querySelector('.project-capability-list')).toBeNull();
  expect(screen.queryByRole('button', { name: '收起详情' })).toBeNull();
  expect(screen.getByRole('button', { name: '重新连接' })).toBeTruthy();
  expect(screen.getByRole('button', { name: '移除' })).toBeTruthy();
  fireEvent.click(screen.getByRole('tab', { name: '能力' }));
  fireEvent.click(screen.getByRole('button', { name: /^工作区 MCP/ }));
  expect(screen.getAllByRole('tab', { name: '工作区 MCP' })).toHaveLength(1);
  expect(base.onReconnectProjectMcp).not.toHaveBeenCalled();
  view.rerender(<Panel {...base} capabilities={{...capabilitySnapshot, mcp: {...capabilitySnapshot.mcp, servers: []}}} />);
  const unavailable = () => {
    expect(screen.getByRole('tab', {name: '工作区 MCP', selected: true})).toBeTruthy();
    expect(screen.queryByRole('button', {name: '重新连接'})).toBeNull();
    expect(screen.queryByRole('button', {name: '移除'})).toBeNull();
    return within(screen.getByRole('tabpanel')).getByRole('status').textContent;
  };
  const removed = unavailable();
  view.rerender(<Panel {...base} backgroundHostSessionId="host-replacement" />);
  expect(unavailable()).not.toBe(removed);
  fireEvent.click(screen.getByRole('button', { name: '关闭 工作区 MCP' }));
  expect(base.onReconnectProjectMcp).not.toHaveBeenCalled();
  expect(base.onTerminateBackgroundProcess).not.toHaveBeenCalled();
});

it('reads an already-open canonical Cell source after the active Host changes',async()=>{
 const read=vi.spyOn(agentCellApi,'source').mockResolvedValue({source_exec_attempt_id:'attempt:stable',source:{status:'AVAILABLE',text:'canonical source',offset_chars:0,returned_chars:16,total_chars:16,has_more:false,next_offset_chars:null}});
 vi.spyOn(agentCellApi,'graph').mockResolvedValue({status:'CLOSED',message:'实时工作流视图已关闭'});
 const live=vi.spyOn(agentCellApi,'cell');
 const properties=props({backgroundHostSessionId:'host:new'});
 function OpenSource(){const workspace=useDesktopWorkspace();return <button onClick={()=>workspace?.open({id:'source:stable',kind:'cell',sessionId:properties.session.id,title:'历史源码',entityId:'cell:a',hostSessionId:'host:old',sourceExecAttemptId:'attempt:stable'})}>打开历史源码</button>;}
 const view=render(<DesktopWorkspaceProvider sessionId={properties.session.id} onShow={()=>{}}><OpenSource/><InspectorPanel {...properties}/></DesktopWorkspaceProvider>);
 fireEvent.click(screen.getByRole('button',{name:'打开历史源码'}));
 await waitFor(()=>expect(view.container.textContent).toContain('canonical source'));
 expect(read).toHaveBeenCalledWith(properties.session.id,'attempt:stable',0,expect.any(AbortSignal));expect(live).not.toHaveBeenCalled();
 expect(screen.getByRole('tab', {name:'历史源码', selected:true})).toBeTruthy();
 vi.restoreAllMocks();
});
