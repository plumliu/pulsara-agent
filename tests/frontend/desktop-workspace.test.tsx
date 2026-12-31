import { agentCellApi, type AgentRow } from '../../frontend/lib/agent-cell-api';
import { uiPreferences } from '../../frontend/lib/ui-preferences';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { createPortal } from 'react-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { DesktopWorkspace, DesktopWorkspaceProvider, useDesktopWorkspace } from '../../frontend/components/desktop-workspace';
import { ContextMenuProvider } from '../../frontend/components/context-menu';
import { DesktopTitlebar } from '../../frontend/components/desktop-titlebar';
import { PromptDraftStore } from '../../frontend/lib/prompt-draft';
import { rejectDirectoryDrop } from '../../frontend/lib/file-drop';
import type { PulsaraDesktop } from '../../frontend/lib/desktop-host';

afterEach(() => { cleanup(); vi.useRealTimers(); delete window.pulsaraDesktop; vi.restoreAllMocks(); vi.unstubAllGlobals(); });
let workspace: NonNullable<ReturnType<typeof useDesktopWorkspace>>;
function Content({ onClose = () => {}, isOpen = true }: { onClose?: () => void; isOpen?: boolean }) { workspace = useDesktopWorkspace()!; return <DesktopWorkspace isOpen={isOpen} onClose={onClose} toolbar={null} renderTab={tab => <p>{tab.sessionId}:{tab.entityId}</p>} />; }
function Host({ sessionId, onClose }: { sessionId: string; onClose?: () => void }) { return <DesktopWorkspaceProvider sessionId={sessionId} onShow={() => {}}><Content onClose={onClose} /></DesktopWorkspaceProvider>; }
it('inserts each new tab after the latest selection without moving existing tabs', () => {
  render(<Host sessionId="a" />);
  const file = (id: string) => ({ id, sessionId: 'a', kind: 'file' as const, title: id });
  act(() => { workspace.open(file('first')); workspace.open(file('second')); workspace.open(file('last')); });
  expect(workspace.tabs.map(tab => tab.id)).toEqual(['first', 'second', 'last']);
  act(() => { workspace.activate('first'); workspace.open(file('new')); workspace.open(file('next')); });
  expect(workspace.tabs.map(tab => tab.id)).toEqual(['first', 'new', 'next', 'second', 'last']);
  expect(workspace.activeId).toBe('next');
  const reading = workspace.tabs.find(tab => tab.id === 'second')!.view!;
  reading.top = 120;
  act(() => workspace.open(file('second')));
  expect(workspace.tabs.map(tab => tab.id)).toEqual(['first', 'new', 'next', 'second', 'last']);
  expect(workspace.activeId).toBe('second');
  expect(workspace.tabs.find(tab => tab.id === 'second')!.view).toBe(reading);
  act(() => workspace.open(file('background'), { background: true }));
  expect(workspace.tabs.map(tab => tab.id)).toEqual(['first', 'new', 'next', 'second', 'background', 'last']);
  expect(workspace.activeId).toBe('second');
});

it('publishes new tabs beside the selection in batch order while retaining existing tabs', () => {
  render(<Host sessionId="a" />);
  const file = (id: string) => ({ id, sessionId: 'a', kind: 'file' as const, title: id });
  act(() => { workspace.open(file('first')); workspace.open(file('middle')); workspace.open(file('last')); workspace.activate('middle'); });
  act(() => workspace.publish([file('batch-a'), file('batch-b'), file('batch-a')], false));
  expect(workspace.tabs.map(tab => tab.id)).toEqual(['first', 'middle', 'batch-a', 'batch-b', 'last']);
  expect(workspace.activeId).toBe('middle');
  const reading = workspace.tabs.find(tab => tab.id === 'batch-a')!.view!;
  act(() => workspace.publish([file('batch-a'), file('batch-c'), file('batch-d')], true));
  expect(workspace.tabs.map(tab => tab.id)).toEqual(['first', 'middle', 'batch-c', 'batch-d', 'batch-a', 'batch-b', 'last']);
  expect(workspace.activeId).toBe('batch-d');
  expect(workspace.tabs.find(tab => tab.id === 'batch-a')!.view).toBe(reading);
});

it('uses the close fallback selection before an immediate new tab', async () => {
  userBrowserHost();
  render(<Host sessionId="a" />);
  act(() => { workspace.open({ id: 'first', sessionId: 'a', title: 'first', kind: 'file' }); workspace.open({ id: 'second', sessionId: 'a', title: 'second', kind: 'file' }); });
  await act(async () => { workspace.browserTabs.open(); });
  act(() => { workspace.activate('first'); workspace.close('first'); workspace.open({ id: 'new', sessionId: 'a', title: 'new', kind: 'file' }); });
  expect(workspace.tabs).toMatchObject([{ id: 'second' }, { kind: 'browser' }, { id: 'new' }]);
  expect(workspace.activeId).toBe('new');
});

it('does not render session-owned file or visualization content while the session loads', () => {
  const renderFile = vi.fn(() => <p>file body</p>);
  const renderVisualization = vi.fn(() => <p>visualization body</p>);
  function Pane({ available }: { available: boolean }) {
    workspace = useDesktopWorkspace()!;
    return <DesktopWorkspace isOpen onClose={() => {}} toolbar={null} sessionContentAvailable={available} renderTab={() => <p>other</p>} />;
  }
  const view = render(<DesktopWorkspaceProvider sessionId="a" onShow={() => {}}><Pane available /></DesktopWorkspaceProvider>);
  act(() => workspace.open({ id: 'file', sessionId: 'a', title: 'file', kind: 'file', render: renderFile }));
  expect(screen.getByText('file body')).toBeTruthy();
  view.rerender(<DesktopWorkspaceProvider sessionId="a" onShow={() => {}}><Pane available={false} /></DesktopWorkspaceProvider>);
  const previousFileCalls = renderFile.mock.calls.length;
  expect(screen.queryByText('file body')).toBeNull();
  expect(screen.getByRole('tabpanel').contains(screen.getByRole('status'))).toBe(true);
  act(() => workspace.open({ id: 'visualization', sessionId: 'a', title: 'visualization', kind: 'visualization', render: renderVisualization }));
  expect(renderFile).toHaveBeenCalledTimes(previousFileCalls);
  expect(renderVisualization).not.toHaveBeenCalled();
  view.rerender(<DesktopWorkspaceProvider sessionId="a" onShow={() => {}}><Pane available /></DesktopWorkspaceProvider>);
  expect(screen.getByText('visualization body')).toBeTruthy();
});
it('updates overflow arrows on scroll and resize without changing the selected tab', () => {
  let resize = () => {};
  vi.stubGlobal('ResizeObserver', class { constructor(callback: () => void) { resize = callback; } observe() {} disconnect() {} });
  render(<Host sessionId="a" />);
  act(() => workspace.open({ id: 'file', sessionId: 'a', title: 'guide.md', kind: 'file' }));
  const list = screen.getByRole('tablist');
  Object.defineProperties(list, { clientWidth: { configurable: true, value: 300 }, scrollWidth: { configurable: true, value: 900 } });
  list.scrollBy = vi.fn();
  act(() => resize());
  const left = screen.getByRole('button', { name: '向左滚动标签页' }) as HTMLButtonElement;
  const right = screen.getByRole('button', { name: '向右滚动标签页' }) as HTMLButtonElement;
  expect(left.disabled).toBe(true);
  expect(right.disabled).toBe(false);
  fireEvent.click(right);
  expect(list.scrollBy).toHaveBeenCalledWith({ left: 210, behavior: 'smooth' });
  list.scrollLeft = 600;
  fireEvent.scroll(list);
  expect(left.disabled).toBe(false);
  expect(right.disabled).toBe(true);
  expect(workspace.activeId).toBe('file');
  Object.defineProperty(list, 'clientWidth', { value: 900 });
  list.scrollLeft = 0;
  act(() => resize());
  expect(left.disabled).toBe(true);
  expect(right.disabled).toBe(true);
});
it('scrolls tabs horizontally with the vertical wheel while preserving native horizontal gestures and zoom', () => {
  render(<Host sessionId="a" />);
  act(() => workspace.open({ id: 'file', sessionId: 'a', title: 'guide.md', kind: 'file' }));
  const list = screen.getByRole('tablist');
  Object.defineProperties(list, { clientWidth: { configurable: true, value: 300 }, scrollWidth: { configurable: true, value: 900 } });
  list.scrollLeft = 100;
  const wheel = (deltaX: number, deltaY: number, options: WheelEventInit = {}) => {
    const event = new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX, deltaY, ...options });
    fireEvent(screen.getByRole('tab', { name: 'guide.md' }), event);
    return event;
  };
  expect(wheel(0, 80).defaultPrevented).toBe(true);
  expect(list.scrollLeft).toBe(180);
  expect(wheel(0, -40).defaultPrevented).toBe(true);
  expect(list.scrollLeft).toBe(140);
  expect(wheel(50, 2).defaultPrevented).toBe(false);
  expect(wheel(0, 80, { ctrlKey: true }).defaultPrevented).toBe(false);
  expect(list.scrollLeft).toBe(140);
  list.style.lineHeight = '20px';
  wheel(0, 2, { deltaMode: WheelEvent.DOM_DELTA_LINE });
  expect(list.scrollLeft).toBe(180);
  wheel(0, 1, { deltaMode: WheelEvent.DOM_DELTA_PAGE });
  expect(list.scrollLeft).toBe(480);
  wheel(0, 500);
  expect(list.scrollLeft).toBe(600);
  wheel(0, -1000);
  expect(list.scrollLeft).toBe(0);
  expect(workspace.activeId).toBe('file');
  Object.defineProperty(list, 'scrollWidth', { value: 300 });
  expect(wheel(0, 80).defaultPrevented).toBe(false);
});
it('hides after a deliberate rightward drag and reopens the same tab at a usable width', () => {
  vi.stubGlobal('PointerEvent', MouseEvent);
  const closed = vi.fn();
  function Resizable() {
    workspace = useDesktopWorkspace()!;
    const [open, setOpen] = useState(true);
    return <><button onClick={() => setOpen(true)}>Reopen</button><DesktopWorkspace isOpen={open} onClose={() => { closed(); setOpen(false); }} toolbar={null} renderTab={tab => <p>{tab.title}</p>} /></>;
  }
  render(<DesktopWorkspaceProvider sessionId="a" onShow={() => {}}><Resizable /></DesktopWorkspaceProvider>);
  const dispose = vi.fn();
  act(() => workspace.open({ id: 'file', sessionId: 'a', title: 'guide.md', kind: 'file', onClose: dispose }));
  const pane = screen.getByLabelText('会话标签工作区');
  const separator = screen.getByRole('separator');
  separator.setPointerCapture = vi.fn();
  separator.releasePointerCapture = vi.fn();
  vi.spyOn(pane, 'getBoundingClientRect').mockReturnValue({ width: 400 } as DOMRect);
  fireEvent.pointerDown(separator, { clientX: 1000, button: 0 });
  expect(pane.classList.contains('is-resizing')).toBe(true);
  fireEvent.pointerMove(separator, { clientX: 1110 });
  expect(pane.style.getPropertyValue('--workspace-width')).toBe('350px');
  expect(closed).not.toHaveBeenCalled();
  fireEvent.pointerMove(separator, { clientX: 1240 });
  fireEvent.pointerMove(separator, { clientX: 1300 });
  expect(closed).toHaveBeenCalledOnce();
  expect(pane.classList.contains('is-open')).toBe(false);
  expect(pane.classList.contains('is-resizing')).toBe(false);
  expect(pane.hasAttribute('inert')).toBe(true);
  expect(dispose).not.toHaveBeenCalled();
  expect(separator.releasePointerCapture).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByText('Reopen'));
  expect(pane.classList.contains('is-open')).toBe(true);
  expect(pane.hasAttribute('inert')).toBe(false);
  expect(pane.style.getPropertyValue('--workspace-width')).toBe('400px');
  expect(screen.getByRole('tab', { name: 'guide.md' }).getAttribute('aria-selected')).toBe('true');
  fireEvent.pointerDown(separator, { clientX: 1000, button: 0 });
  fireEvent.lostPointerCapture(separator);
  fireEvent.pointerMove(separator, { clientX: 1300 });
  expect(closed).toHaveBeenCalledOnce();
});
it('focuses exact instances and preserves independent session tabs without retargeting', () => {
  const view = render(<Host sessionId="a" />);
  act(() => workspace.open({ id: 'a-agent', sessionId: 'a', kind: 'agent', title: 'Review', entityId: 'agent-1' }));
  act(() => workspace.open({ id: 'a-agent', sessionId: 'a', kind: 'agent', title: 'Review', entityId: 'agent-1' }));
  expect(screen.getAllByRole('tab')).toHaveLength(1);
  view.rerender(<Host sessionId="b" />);
  expect(screen.queryByRole('tab')).toBeNull();
  act(() => workspace.open({ id: 'b-agent', sessionId: 'b', kind: 'agent', title: 'Other', entityId: 'agent-2' }));
  expect(screen.getByText('b:agent-2')).toBeTruthy();
  view.rerender(<Host sessionId="a" />);
  expect(screen.getByText('a:agent-1')).toBeTruthy();
  expect(screen.queryByRole('tab', { name: 'Other' })).toBeNull();
});
it('closes only the view and retains uncertain controls under the original Host', () => {
  const closeRead = vi.fn();
  render(<Host sessionId="a" />);
  const original = new Map();
  workspace.backgroundControls.set('["a","host-a"]', original);
  act(() => workspace.open({ id: 'process-1', sessionId: 'a', kind: 'process', hostSessionId: 'host-a', entityId: 'p1', title: 'build', onClose: closeRead }));
  fireEvent.click(screen.getByRole('button', { name: '关闭 build' }));
  expect(closeRead).toHaveBeenCalledOnce();
  expect(workspace.backgroundControls.get('["a","host-a"]')).toBe(original);
  expect(screen.queryByRole('tab')).toBeNull();
});
it('accepts native files as original paths and does not read or import their bytes', async () => {
  const file = new File(['secret bytes'], 'photo.png', { type: 'image/png' });
  const read = vi.fn(); Object.defineProperty(file, 'arrayBuffer', { value: read });
  window.pulsaraDesktop = { pathForFile: candidate => candidate === file ? '/tmp/original/photo.png' : '' } as PulsaraDesktop;
  const store = new PromptDraftStore();
  act(() => { store.getEditor('a'); store.insertFiles('a', [file], 'end'); });
  const result = await store.capture('a');
  expect(result.content.parts).toEqual([{ type: 'text', text: '【本地文件："/tmp/original/photo.png"】' }]);
  expect(read).not.toHaveBeenCalled();
  store.destroy();
});
it('references a native directory itself without recursively importing its children', async () => {
  const file = new File([], 'project');
  window.pulsaraDesktop = { pathForFile: () => '/tmp/project' } as PulsaraDesktop;
  const transfer = { files: [file], items: [{kind: 'file', getAsFile: () => file, webkitGetAsEntry: () => ({ isDirectory: true })}] } as unknown as DataTransfer;
  expect(rejectDirectoryDrop(transfer, vi.fn())).toBe(false);
  const store = new PromptDraftStore();
  act(() => { store.getEditor('a'); store.insertFiles('a', [file], 'end'); });
  const result = await store.capture('a');
  expect(result.content.parts).toEqual([{ type: 'text', text: '【本地文件夹："/tmp/project"】' }]);
  store.destroy();
});
it('clears only a confirmed deleted session and disposes its file resources', () => {
  const control = { current: null as import('../../frontend/components/desktop-workspace').WorkspaceControl | null };
  const release = vi.fn();
  render(<DesktopWorkspaceProvider sessionId="a" onShow={() => {}} controlRef={control}><Content /></DesktopWorkspaceProvider>);
  act(() => workspace.open({ id: 'a-file', sessionId: 'a', title: 'notes.md', kind: 'file', onClose: release }));
  act(() => workspace.open({ id: 'b-agent', sessionId: 'b', title: 'Work', kind: 'agent' }));
  workspace.backgroundControls.set('["a","host-a"]', new Map());
  workspace.backgroundControls.set('["b","host-b"]', new Map());
  act(() => control.current!.forgetSession('a'));
  expect(release).toHaveBeenCalledOnce();
  expect(workspace.tabs).toHaveLength(0);
  expect(workspace.backgroundControls.has('["a","host-a"]')).toBe(false);
  expect(workspace.backgroundControls.has('["b","host-b"]')).toBe(true);
});

it('keeps category controls in the top header and instance tabs below it', () => {
  const view = render(<Host sessionId="a" />);
  act(() => workspace.open({id:'a-agent',sessionId:'a',kind:'agent',title:'Review',entityId:'agent-1'}));
  const topbar = view.container.querySelector('.workspace-topbar')!;
  expect(topbar.querySelector('[role="tablist"]')).toBeNull();
  expect(topbar.nextElementSibling?.querySelector('[role="tablist"]')).toBe(screen.getByRole('tablist'));
  expect(topbar.querySelector('.workspace-toolbar')).toBeTruthy();
  expect(view.container.querySelectorAll('header')).toHaveLength(1);
  expect(screen.getByRole('button',{name:'收起工作区'})).toBeTruthy();
});
it('keeps application title, sidebar toggle, and maximize gesture in the system header', () => {
  const sidebar=vi.fn(), maximize=vi.fn();
  window.pulsaraDesktop={platform:'darwin',toggleMaximize:maximize} as unknown as PulsaraDesktop;
  const view=render(<main><DesktopTitlebar sidebarOpen onToggleSidebar={sidebar}/></main>);
  const header = view.container.querySelector('header')!;
  expect(header.contains(screen.getByText('Pulsara'))).toBe(true);
  expect(header.contains(screen.getByRole('button',{name:'切换会话侧栏'}))).toBe(true);
  fireEvent.click(screen.getByRole('button',{name:'切换会话侧栏'}));
  expect(sidebar).toHaveBeenCalledOnce();
  fireEvent.doubleClick(screen.getByRole('button',{name:'切换会话侧栏'}));
  expect(maximize).not.toHaveBeenCalled();
  fireEvent.doubleClick(header);
  expect(maximize).toHaveBeenCalledOnce();
});

it('hosts session tabs beside the native controls and reserves blank titlebar space for maximize', () => {
  const maximize = vi.fn();
  window.pulsaraDesktop = { platform: 'win32', toggleMaximize: maximize } as unknown as PulsaraDesktop;
  function TitlebarWithTabs() {
    const [host, setHost] = useState<HTMLDivElement | null>(null);
    return <>
      <DesktopTitlebar conversation sidebarOpen onToggleSidebar={vi.fn()} onTabsHost={setHost} />
      {host && createPortal(<div role="tablist"><button type="button" role="tab">会话甲</button></div>, host)}
    </>;
  }
  const view = render(<TitlebarWithTabs />);
  const header = view.container.querySelector('header')!;
  const tab = screen.getByRole('tab', { name: '会话甲' });
  expect(header.contains(tab)).toBe(true);
  expect(screen.queryByText('Pulsara')).toBeNull();
  fireEvent.doubleClick(tab);
  expect(maximize).not.toHaveBeenCalled();
  fireEvent.doubleClick(screen.getByRole('tablist'));
  expect(maximize).toHaveBeenCalledOnce();
});

it('routes Linux window controls to the desktop host without maximizing on a button double-click', () => {
  const minimize = vi.fn(), maximize = vi.fn(), close = vi.fn();
  window.pulsaraDesktop = { platform: 'linux', minimize, toggleMaximize: maximize, closeWindow: close } as unknown as PulsaraDesktop;
  const view = render(<main><DesktopTitlebar sidebarOpen onToggleSidebar={vi.fn()} /></main>);
  expect(screen.getByRole('group', { name: '窗口控制' }).parentElement).toBe(view.container.querySelector('header'));
  fireEvent.click(screen.getByRole('button', { name: '最小化' }));
  fireEvent.click(screen.getByRole('button', { name: '最大化或还原' }));
  fireEvent.click(screen.getByRole('button', { name: '关闭窗口' }));
  fireEvent.doubleClick(screen.getByRole('button', { name: '关闭窗口' }));
  expect(minimize).toHaveBeenCalledOnce();
  expect(maximize).toHaveBeenCalledOnce();
  expect(close).toHaveBeenCalledOnce();
});

it.each(['darwin', 'linux', 'win32'] as const)('places workspace categories in the pane header on %s', platform => {
  window.pulsaraDesktop = { platform } as PulsaraDesktop;
  const toolbar = <nav aria-label="工作区入口"><button>能力</button><button>任务</button><button>后台进程</button><button>新建网页</button></nav>;
  const collapse = vi.fn();
  function WithCategories() {
    workspace = useDesktopWorkspace()!;
    return <DesktopWorkspace isOpen onClose={collapse} toolbar={toolbar} renderTab={() => null} />;
  }
  const view = render(<DesktopWorkspaceProvider sessionId="a" onShow={vi.fn()}>
    <WithCategories />
  </DesktopWorkspaceProvider>);
  act(() => workspace.open({ id: 'a-file', sessionId: 'a', title: 'guide.md', kind: 'file' }));
  const topbar = view.container.querySelector('.workspace-topbar')!;
  const categories = screen.getByRole('navigation', { name: '工作区入口' });
  expect(topbar.contains(categories)).toBe(true);
  expect(topbar.nextElementSibling).toBe(view.container.querySelector('.workspace-tab-strip'));
  expect(topbar.contains(screen.getByRole('button', { name: '收起工作区' }))).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: '收起工作区' }));
  expect(collapse).toHaveBeenCalledOnce();
});

it('collapses only after closing the current session last tab and retains other sessions', () => {
  const collapse = vi.fn(), release = vi.fn();
  const view = render(<Host sessionId="a" onClose={collapse} />);
  act(() => workspace.open({ id: 'a-file', sessionId: 'a', kind: 'file', title: 'guide.md', onClose: release }));
  act(() => workspace.open({ id: 'a-agent', sessionId: 'a', kind: 'agent', title: 'Review' }));
  act(() => workspace.open({ id: 'b-file', sessionId: 'b', kind: 'file', title: 'Other' }));
  fireEvent.click(screen.getByRole('button', { name: '关闭 Review' }));
  expect(collapse).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '关闭 guide.md' }));
  expect(collapse).toHaveBeenCalledOnce();
  expect(release).toHaveBeenCalledOnce();
  view.rerender(<Host sessionId="b" onClose={collapse} />);
  expect(screen.getByRole('tab', { name: 'Other' })).toBeTruthy();
});

it('shares the saved pane width across webpages, sessions and remounting, saving after drag completion', async () => {
  userBrowserHost();
  vi.stubGlobal('PointerEvent', MouseEvent);
  let view = render(<Host sessionId="a" />);
  const pane = () => screen.getByLabelText('会话标签工作区');
  const separator = screen.getByRole('separator');
  separator.setPointerCapture = vi.fn();
  vi.spyOn(pane(), 'getBoundingClientRect').mockReturnValue({width:350} as DOMRect);
  fireEvent.pointerDown(separator, {clientX:800,button:0});
  fireEvent.pointerMove(separator, {clientX:700});
  expect(uiPreferences.getItem('pulsara-workspace-width')).toBeNull();
  fireEvent.pointerUp(separator);
  expect(uiPreferences.getItem('pulsara-workspace-width')).toBe('450');
  act(() => workspace.open({ id:'file', sessionId:'a', kind:'file', title:'guide.md' }));
  await act(async () => { workspace.browserTabs.open(); });
  expect(pane().style.getPropertyValue('--workspace-width')).toBe('450px');
  expect(screen.getByRole('textbox', {name:'网页地址'})).toHaveProperty('value', '');
  act(() => workspace.activate('file'));
  expect(pane().style.getPropertyValue('--workspace-width')).toBe('450px');
  view.rerender(<Host sessionId="b" />);
  expect(pane().style.getPropertyValue('--workspace-width')).toBe('450px');
  vi.spyOn(pane(), 'getBoundingClientRect').mockReturnValue({width:450} as DOMRect);
  fireEvent.keyDown(screen.getByRole('separator'), {key:'ArrowLeft'});
  expect(uiPreferences.getItem('pulsara-workspace-width')).toBe('482');
  view.rerender(<Host sessionId="a" />);
  expect(pane().style.getPropertyValue('--workspace-width')).toBe('482px');
  view.unmount();
  view = render(<Host sessionId="b" />);
  expect(pane().style.getPropertyValue('--workspace-width')).toBe('482px');
});

function userBrowserHost() {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  const create = vi.fn(async ({tabId}: {tabId:string}) => ({
    instanceId: `native:${tabId}`, tabId, url: '', pendingUrl: null, title: '', loading: false,
    canGoBack: false, canGoForward: false, error: null, crashed: false,
  }));
  const close = vi.fn(async () => {});
  window.pulsaraDesktop = { browser: {create, close, command: vi.fn(async () => {}), onEvent: () => () => {}} } as unknown as PulsaraDesktop;
  return {create, close};
}

it('uses the background webpage URL and closes only the other workspace tabs of its session', async () => {
  const browser = userBrowserHost();
  const copy = vi.fn(async () => {});
  const openExternal = vi.fn(async () => {});
  Object.assign(window.pulsaraDesktop!, { writeClipboardText: copy, openExternal });
  const closeLocal = vi.fn();
  const closeForeign = vi.fn();
  const closeWorkspace = vi.fn();
  render(<ContextMenuProvider><Host sessionId="a" onClose={closeWorkspace} /></ContextMenuProvider>);
  const url = 'https://current.test/';
  let record!: import('../../frontend/lib/browser-tabs').BrowserTabRecord;
  await act(async () => { record = workspace.browserTabs.open(); });
  record.state!.url = url;
  record.state!.pendingUrl = 'https://pending.test/';
  act(() => {
    workspace.open({ id: 'foreign-file', sessionId: 'b', kind: 'file', title: 'foreign', onClose: closeForeign });
    workspace.open({ id: 'local-file', sessionId: 'a', kind: 'file', title: 'local', onClose: closeLocal });
  });

  const webpage = screen.getByRole('tab', { name: '新网页' });
  fireEvent.contextMenu(webpage);
  expect(workspace.activeId).toBe('local-file');
  fireEvent.click(screen.getByRole('menuitem', { name: '复制网址' }));
  expect(copy).toHaveBeenCalledExactlyOnceWith(url);
  fireEvent.contextMenu(webpage);
  fireEvent.click(screen.getByRole('menuitem', { name: '在系统浏览器中打开' }));
  expect(openExternal).toHaveBeenCalledExactlyOnceWith(url);

  fireEvent.contextMenu(webpage);
  fireEvent.click(screen.getByRole('menuitem', { name: '关闭其他标签' }));
  expect(closeLocal).toHaveBeenCalledOnce();
  expect(closeForeign).not.toHaveBeenCalled();
  expect(workspace.tabs.map(tab => tab.id)).toEqual([record.id]);
  expect(workspace.activeId).toBe(record.id);
  expect(closeWorkspace).not.toHaveBeenCalled();

  fireEvent.keyDown(webpage, { key: 'F10', shiftKey: true });
  expect((screen.getByRole('menuitem', { name: '关闭其他标签' }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole('menuitem', { name: '关闭标签' }));
  expect(browser.close).toHaveBeenCalledExactlyOnceWith(`native:${record.id}`);
  expect(closeWorkspace).toHaveBeenCalledOnce();
});

it('inserts webpages and session tabs beside each other using the current selection', async () => {
  userBrowserHost();
  const view = render(<Host sessionId="a" />);
  act(() => { workspace.open({ id: 'first', sessionId: 'a', title: 'first', kind: 'file' }); workspace.open({ id: 'last', sessionId: 'a', title: 'last', kind: 'file' }); workspace.activate('first'); });
  let browserId = '';
  await act(async () => {
    browserId = workspace.browserTabs.open().id;
    workspace.open({ id: 'new-file', sessionId: 'a', title: 'new-file', kind: 'file' });
  });
  expect(workspace.tabs.map(tab => tab.id)).toEqual(['first', browserId, 'new-file', 'last']);
  expect(workspace.activeId).toBe('new-file');
  let backgroundId = '';
  await act(async () => { workspace.activate(browserId); backgroundId = workspace.browserTabs.open(undefined, { newTab: true, background: true }).id; });
  expect(workspace.tabs.map(tab => tab.id)).toEqual(['first', browserId, backgroundId, 'new-file', 'last']);
  expect(workspace.activeId).toBe(browserId);
  view.rerender(<Host sessionId="b" />);
  expect(workspace.tabs).toEqual([]);
});

it('keeps each session guest mounted through tab changes and sidebar or session collapse', async () => {
  const browser = userBrowserHost();
  type Workspace = NonNullable<ReturnType<typeof useDesktopWorkspace>>;
  const owners = new Map<string, Workspace>();
  function Pane({ isOpen }: {isOpen: boolean}) {
    const owner = useDesktopWorkspace()!;
    owners.set(owner.sessionId, owner);
    return <Content isOpen={isOpen} />;
  }
  function Hosts({ collapse = false, showA = true }: { collapse?: boolean; showA?: boolean }) {
    return <>
      {showA && <section hidden={collapse} aria-label="会话 A"><DesktopWorkspaceProvider sessionId="a" onShow={() => {}} visible={!collapse}><Pane isOpen={!collapse} /></DesktopWorkspaceProvider></section>}
      <section aria-label="会话 B"><DesktopWorkspaceProvider sessionId="b" onShow={() => {}}><Pane isOpen /></DesktopWorkspaceProvider></section>
    </>;
  }
  const view = render(<Hosts />);
  await act(async () => { owners.get('a')!.browserTabs.open(); owners.get('b')!.browserTabs.open(); });
  const a = owners.get('a')!.tabs[0], b = owners.get('b')!.tabs[0];
  const guestA = view.container.querySelector('[aria-label="会话 A"] webview');
  const guestB = view.container.querySelector('[aria-label="会话 B"] webview');
  expect(guestA).toBeTruthy(); expect(guestB).toBeTruthy();
  expect(a.sessionId).toBe('a'); expect(b.sessionId).toBe('b');
  act(() => owners.get('a')!.open({id:'a-file',sessionId:'a',kind:'file',title:'A file'}));
  expect(guestA?.closest('[role="tabpanel"]')?.hasAttribute('hidden')).toBe(true);
  act(() => owners.get('a')!.activate(a.id));
  view.rerender(<Hosts collapse />);
  view.rerender(<Hosts />);
  expect(view.container.querySelector('[aria-label="会话 A"] webview')).toBe(guestA);
  expect(view.container.querySelector('[aria-label="会话 B"] webview')).toBe(guestB);
  expect(browser.close).not.toHaveBeenCalled();
  view.rerender(<Hosts showA={false} />);
  expect(browser.close).toHaveBeenCalledExactlyOnceWith(`native:${a.id}`);
  expect(view.container.querySelector('[aria-label="会话 B"] webview')).toBe(guestB);
});

it('deduplicates against the selected browser within its session', async () => {
  userBrowserHost();
  render(<Host sessionId="a" />);
  let first!: import('../../frontend/lib/browser-tabs').BrowserTabRecord;
  let second!: import('../../frontend/lib/browser-tabs').BrowserTabRecord;
  await act(async () => {
    first = workspace.browserTabs.open(); second = workspace.browserTabs.open(undefined, {newTab:true});
  });
  first.state!.url = second.state!.url = 'https://example.test/';
  expect(workspace.activeId).toBe(second.id);
  let found;
  act(() => { found = workspace.browserTabs.open('https://example.test'); });
  expect(found).toBe(second); expect(workspace.tabs).toHaveLength(2);
});

it('releases a late webpage allocation when its session workspace is destroyed', async () => {
  const browser = userBrowserHost();
  let resolve!: (state: Awaited<ReturnType<typeof browser.create>>) => void;
  browser.create.mockImplementation(() => new Promise(done => {resolve=done;}));
  const view = render(<Host sessionId="a" />);
  act(() => { workspace.browserTabs.open(); });
  const id = workspace.tabs[0].id;
  view.unmount();
  await act(async () => resolve({instanceId:'late',tabId:id,url:'',pendingUrl:null,title:'',loading:false,canGoBack:false,canGoForward:false,error:null,crashed:false}));
  expect(browser.close).toHaveBeenCalledExactlyOnceWith('late');
});

it('refreshes inactive Agent tab metadata serially without replacing its identity or reading state', async () => {
  vi.useFakeTimers();
  const row = (work: string): AgentRow => ({agent_id:'session:agent',title:'Researcher',current_work:{work_id:work,work_title:work,status:'running'},queued_work_count:1,has_running_turn:true});
  let finish!: (value: {agent:AgentRow}) => void;
  const pending = new Promise<{agent:AgentRow}>(resolve => {finish=resolve;});
  const fetch = vi.spyOn(agentCellApi,'agent').mockResolvedValueOnce({agent:row('先前调查')}).mockReturnValueOnce(pending).mockResolvedValue({agent:row('后续复核')});
  render(<Host sessionId="a" />);
  act(() => { workspace.open({id:'agent-tab',sessionId:'a',kind:'agent',entityId:'session:agent',title:'Researcher',workLocation:{workId:'queue:history',requestId:1}}); workspace.open({id:'file',sessionId:'a',kind:'file',title:'file'}); });
  await act(async () => {});
  const reading=workspace.tabs.find(tab=>tab.id==='agent-tab')!.view!;
  reading.top=117;
  const locate=workspace.tabs.find(tab=>tab.id==='agent-tab')!.workLocation;
  expect(screen.getByRole('tab',{name:'Researcher'}).getAttribute('title')).toContain('先前调查');
  await act(async () => { await vi.advanceTimersByTimeAsync(12000); });
  expect(fetch).toHaveBeenCalledTimes(2);
  await act(async () => { finish({agent:row('后续复核')}); await pending; });
  expect(screen.getByRole('tab',{name:'Researcher'}).getAttribute('title')).toContain('后续复核');
  const tab=workspace.tabs.find(tab=>tab.id==='agent-tab')!;
  expect(tab.title).toBe('Researcher'); expect(tab.view).toBe(reading); expect(tab.view!.top).toBe(117); expect(tab.workLocation).toBe(locate);
  expect(workspace.activeId).toBe('file');
});
it('ignores metadata from a closed Agent tab after reopening its exact target', async () => {
  let finish!: (value: {agent:AgentRow}) => void;
  const pending = new Promise<{agent:AgentRow}>(resolve => {finish=resolve;});
  const row:AgentRow={agent_id:'session:agent',title:'Researcher',current_work:null,queued_work_count:0,has_running_turn:true};
  vi.spyOn(agentCellApi,'agent').mockReturnValueOnce(pending).mockResolvedValue({agent:row});
  render(<Host sessionId="a" />);
  const tab={id:'agent-tab',sessionId:'a',kind:'agent' as const,entityId:'session:agent',title:'Researcher'};
  await act(async () => { workspace.open(tab); });
  act(() => workspace.close(tab.id));
  await act(async () => { workspace.open(tab); });
  await act(async () => { finish({agent:{...row,current_work:{work_id:'queue:old',work_title:'迟到旧标题',status:'running'}}}); await pending; });
  expect(workspace.tabs.find(item=>item.id===tab.id)?.agentMetadata?.agent).toEqual(row);
  expect(screen.getByRole('tab',{name:'Researcher'}).getAttribute('title')).not.toContain('迟到旧标题');
});
it('does not publish Agent metadata across a root switch', async () => {
  let finish!: (value: {agent:AgentRow}) => void;
  const pending = new Promise<{agent:AgentRow}>(resolve => {finish=resolve;});
  vi.spyOn(agentCellApi,'agent').mockReturnValueOnce(pending).mockResolvedValue({agent:{agent_id:'session:b',title:'B',current_work:null,queued_work_count:0,has_running_turn:false}});
  const view=render(<Host sessionId="a" />);
  await act(async () => { workspace.open({id:'agent-a',sessionId:'a',kind:'agent',entityId:'session:a',title:'A'}); });
  view.rerender(<Host sessionId="b" />);
  await act(async () => { workspace.open({id:'agent-b',sessionId:'b',kind:'agent',entityId:'session:b',title:'B'}); });
  await act(async () => { finish({agent:{agent_id:'session:a',title:'A',current_work:{work_id:'queue:old',work_title:'旧会话标题',status:'running'},queued_work_count:0,has_running_turn:true}}); await pending; });
  expect(screen.queryByRole('tab',{name:'A'})).toBeNull();
  expect(screen.getByRole('tab',{name:'B'}).getAttribute('title')).not.toContain('旧会话标题');
});
