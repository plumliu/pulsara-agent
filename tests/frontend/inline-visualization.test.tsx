import { DesktopWorkspaceProvider, DesktopWorkspace } from '../../frontend/components/desktop-workspace';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { MarkdownBody } from '../../frontend/components/markdown-body';
import { InlineVisualization, VisualizationOwnerContext } from '../../frontend/components/inline-visualization';
import { FileMediaContext } from '../../frontend/components/file-link-context';
import type { FilePreviewApi } from '../../frontend/lib/file-preview';
import { visualizationLayoutMessageType } from '../../frontend/lib/visualization-frame';
import examples from '../fixtures/visualization-markers.json';

const intersectionEntry = (target: Element, width = 100, height = 100): IntersectionObserverEntry =>
  ({target, isIntersecting: true, intersectionRect: {width, height}} as IntersectionObserverEntry);

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class {constructor(private callback: () => void) {} observe() {this.callback();} disconnect() {}});
  vi.stubGlobal('IntersectionObserver', class {
    constructor(private callback: IntersectionObserverCallback) {}
    observe(target: Element) {
      if (target.classList.contains('inline-visualization__page')) this.callback([intersectionEntry(target)], this as unknown as IntersectionObserver);
    }
    disconnect() {}
  });
  vi.stubGlobal('matchMedia', () => ({matches: false, addEventListener() {}, removeEventListener() {}}));
});
afterEach(() => {cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks();});
const item = {ordinal: 0, state: 'READY' as const, contentDigest: 'sha256:'+'a'.repeat(64), contentSize: 16, sourceFilename: 'chart.html'};
const marker = '```pulsara-viz\nchart.html\n```';

it('agrees with the backend marker corpus', () => {
  for (const example of examples) {
    const read = vi.fn();
    const items = Array.from({length: 10}, (_, ordinal) => ({ordinal, state: 'FAILED' as const, failureDetail: String(ordinal)}));
    const view = render(<MarkdownBody body={example.body} onNotify={() => {}} visualization={{entryId:'a', items, onRead:read}}/>);
    expect(view.container.querySelectorAll('.inline-visualization'), example.name).toHaveLength(example.groups?.length ?? example.paths.length);
    let offset = 0;
    const starts = (example.groups ?? example.paths.map(() => 1)).map(count => {const start=offset;offset+=count;return start;});
    expect([...view.container.querySelectorAll('.inline-visualization__page')].map(page => Number(page.getAttribute('data-visualization-ordinal'))), example.name).toEqual(starts);
    expect(read).not.toHaveBeenCalled(); view.unmount();
  }
});
it('renders only bound top-level assistant markers in place, including failures', async () => {
  const read = vi.fn(async () => '<h1>frozen</h1>');
  const body = 'before\n\n```pulsara-viz\n\n```\n\nbetween\n\n'+marker+'\n\nafter';
  const view = render(<MarkdownBody body={body} onNotify={() => {}} visualization={{entryId: 'a', items: [{ordinal:0,state:'FAILED',failureDetail:'bad path'}, {...item,ordinal:1}], onRead:read}}/>);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  const content = view.container.textContent!;
  expect(content.indexOf('before')).toBeLessThan(content.indexOf('bad path'));
  const chart = view.container.querySelector('iframe')!;
  expect(screen.getByText('between').compareDocumentPosition(chart) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(chart.compareDocumentPosition(screen.getByText('after')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(view.container.querySelector('button[title="chart.html"]')).toBeTruthy();
  expect(read).toHaveBeenCalledWith('a',1,item.contentDigest,16, expect.objectContaining({ contentDigest: expect.any(String) }), expect.any(AbortSignal));
  expect(view.container.querySelectorAll('iframe')).toHaveLength(1);
});
it('keeps user and completed unbound markers ordinary and never reads during streaming', () => {
  const read = vi.fn();
  const view = render(<MarkdownBody body={marker} onNotify={() => {}}/>);
  expect(view.container.querySelector('iframe')).toBeNull();
  view.rerender(<MarkdownBody body={marker} streaming onNotify={() => {}} visualization={{entryId:'a',items:[],onRead:read}}/>);
  expect(screen.getByRole('status')).toBeTruthy();
  expect(view.container.querySelector('iframe')).toBeNull();
  view.rerender(<MarkdownBody body={marker} onNotify={() => {}} visualization={{entryId:'a',items:[],onRead:read}}/>);
  expect(view.container.querySelector('[role=status]')).toBeNull(); expect(read).not.toHaveBeenCalled();
});
it('displays repeated paths independently and retries the saved occurrence', async () => {
  const read = vi.fn().mockRejectedValueOnce(Error('offline')).mockResolvedValue('<p>saved</p>');
  const view = render(<MarkdownBody body={marker+'\n\n'+marker} onNotify={() => {}} visualization={{entryId:'a',items:[item,{...item,ordinal:1}],onRead:read}}/>);
  const retry = await screen.findByRole('button',{name:'重试'});
  await waitFor(() => expect(view.container.querySelectorAll('iframe')).toHaveLength(1));
  fireEvent.click(retry);
  await waitFor(() => expect(view.container.querySelectorAll('iframe')).toHaveLength(2));
  expect(read).toHaveBeenLastCalledWith('a',0,item.contentDigest,16, expect.objectContaining({ contentDigest: expect.any(String) }), expect.any(AbortSignal));
});
it('updates environment without replacing srcdoc and rejects stale viewport reports', async () => {
  vi.spyOn(HTMLElement.prototype,'clientWidth','get').mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype,'clientHeight','get').mockReturnValue(500);
  const view = render(<InlineVisualization entryId="a" items={[item]} onRead={async () => '<h1>frozen</h1>'}/>);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  const frame = view.container.querySelector('iframe')!; const html = frame.srcdoc;
  await act(async () => {document.documentElement.dataset.theme='dark';});
  expect(frame.srcdoc).toBe(html);
  const send = (width: number) => window.dispatchEvent(new MessageEvent('message',{source:frame.contentWindow,data:{type:visualizationLayoutMessageType,mode:'root',viewport:{width,height:500},rect:{x:14,y:16,width:300,height:100}}}));
  act(() => {send(700);}); expect(view.container.querySelector('[data-visualization-layout]')?.getAttribute('data-visualization-layout')).toBe('page');
  act(() => {send(800);}); expect(view.container.querySelector('[data-visualization-layout]')?.getAttribute('data-visualization-layout')).toBe('root');
  expect((view.container.querySelector('.inline-visualization__stage') as HTMLElement).style.height).toBe('100px');
  expect(frame.style.height).toBe('500px');
  expect(frame.style.width).toBe('800px');
  expect(frame.style.transform).toBe('translateY(-16px)');
  expect((view.container.querySelector('.inline-visualization__crop') as HTMLElement).style.width).toBe('');
});

it('preserves the iframe when its containing MarkdownBody receives equivalent new props', async () => {
  const read = vi.fn(async () => '<input value="keep me">'); const notify = vi.fn();
  const view = render(<MarkdownBody body={marker} onNotify={notify} visualization={{entryId:'a',items:[item],onRead:read}}/>);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  const original = view.container.querySelector('iframe');
  view.rerender(<MarkdownBody body={marker} onNotify={notify} visualization={{entryId:'a',items:[{...item}],onRead:read}}/>);
  expect(view.container.querySelector('iframe')).toBe(original);
  expect(read).toHaveBeenCalledTimes(1);
});

it('encloses fractional root bounds without a fractional iframe translation or viewport resize', async () => {
  vi.spyOn(HTMLElement.prototype,'clientWidth','get').mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype,'clientHeight','get').mockReturnValue(893);
  const view = render(<InlineVisualization entryId="a" items={[item]} onRead={async () => '<h1>frozen</h1>'}/>);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  const frame = view.container.querySelector('iframe')!;
  const source = frame.srcdoc;
  for (const [y, height, top, cropHeight] of [[381.5,130,381,131], [381,130,381,130], [381.25,130.5,381,131]]) {
    act(() => {window.dispatchEvent(new MessageEvent('message',{source:frame.contentWindow,data:{type:visualizationLayoutMessageType,mode:'root',viewport:{width:800,height:893},rect:{x:20,y,width:460,height}}}));});
    expect(frame.style.transform).toBe(`translateY(${-top}px)`);
    expect((view.container.querySelector('.inline-visualization__stage') as HTMLElement).style.height).toBe(`${cropHeight}px`);
    expect((view.container.querySelector('.inline-visualization__crop') as HTMLElement).style.height).toBe(`${cropHeight}px`);
    expect(top).toBeLessThanOrEqual(y);
    expect(top + cropHeight).toBeGreaterThanOrEqual(y + height);
    expect(frame.style.height).toBe('893px');
    expect(frame.srcdoc).toBe(source);
  }
});

it('renders independent galleries and switches pages without reloading retained frames', async () => {
  const read = vi.fn(async () => '<input value="keep me">');
  const items = Array.from({length: 3}, (_, ordinal) => ({...item,ordinal,sourceFilename:`${ordinal}.html`}));
  const view = render(<MarkdownBody body={'```pulsara-viz\n0.html\n1.html\n```\n\nBetween\n\n```pulsara-viz\n2.html\n```'} onNotify={() => {}} visualization={{entryId:'a',items,onRead:read}}/>);
  await waitFor(() => expect(view.container.querySelectorAll('iframe')).toHaveLength(2));
  const original = view.container.querySelector('iframe');
  const other = view.container.querySelectorAll('iframe')[1];
  expect(screen.queryByRole('button',{name:'下一张可视化'})).toBeNull();
  expect(screen.getAllByRole('group',{name:'可视化缩略图'})).toHaveLength(1);
  fireEvent.click(screen.getByRole('button',{name:'查看可视化 2'}));
  await waitFor(() => expect(view.container.querySelectorAll('iframe')).toHaveLength(3));
  expect(view.container.querySelector('[data-visualization-ordinal="0"]')?.hasAttribute('hidden')).toBe(true);
  expect(view.container.querySelector('[data-visualization-ordinal="0"]')?.hasAttribute('inert')).toBe(true);
  expect(view.container.querySelector('[data-visualization-ordinal="2"] iframe')).toBe(other);
  fireEvent.click(screen.getByRole('button',{name:'查看可视化 1'}));
  expect(view.container.querySelector('[data-visualization-ordinal="0"] iframe')).toBe(original);
  expect(read).toHaveBeenCalledTimes(3);
});

it('keeps failures selectable and keyboard navigation uses gallery-local positions', async () => {
  const read = vi.fn(async () => '<p>saved</p>');
  const view = render(<InlineVisualization entryId="a" items={[{ordinal:4,state:'FAILED',failureDetail:'missing file'},{...item,ordinal:5},{...item,ordinal:6}]} onRead={read}/>);
  expect(screen.getByText('missing file')).toBeTruthy();
  const first = screen.getByRole('button',{name:'查看可视化 1（无法显示）'});
  fireEvent.keyDown(first,{key:'End'});
  await waitFor(() => expect(view.container.querySelector('[data-visualization-ordinal="6"] iframe')).toBeTruthy());
  expect(screen.getByRole('button',{name:'查看可视化 3'}).getAttribute('aria-pressed')).toBe('true');
  fireEvent.keyDown(document.activeElement!,{key:'Home'});
  expect(screen.getByText('missing file')).toBeTruthy();
  expect(document.activeElement).toBe(first);
  fireEvent.keyDown(first,{key:'ArrowDown'});
  expect(screen.getByRole('button',{name:'查看可视化 2'}).getAttribute('aria-pressed')).toBe('true');
  fireEvent.keyDown(document.activeElement!,{key:'ArrowUp'});
  expect(document.activeElement).toBe(first);
  expect(read).toHaveBeenCalledWith('a',6,item.contentDigest,16, expect.objectContaining({ contentDigest: expect.any(String) }), expect.any(AbortSignal));
});

it('limits retained frames per gallery without limiting navigable items', async () => {
  const read = vi.fn(async (_entry: string, _ordinal: number) => '<input>');
  const view = render(<InlineVisualization entryId="a" items={Array.from({length:5},(_,ordinal)=>({...item,ordinal}))} onRead={read}/>);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  for (let index=1;index<5;index++) {
    fireEvent.click(screen.getByRole('button',{name:`查看可视化 ${index + 1}`}));
    await waitFor(() => expect(view.container.querySelector(`[data-visualization-ordinal="${index}"] iframe`)).toBeTruthy());
    expect(view.container.querySelectorAll('iframe').length).toBeLessThanOrEqual(3);
  }
  expect(view.container.querySelector('[data-visualization-ordinal="0"]')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'查看可视化 1'}));
  await waitFor(() => expect(view.container.querySelector('[data-visualization-ordinal="0"] iframe')).toBeTruthy());
  expect(read.mock.calls.filter(call=>call[1]===0)).toHaveLength(2);
});

it('sends hidden environment to inactive pages and restores visibility on selection', async () => {
  const read = vi.fn(async () => '<input>');
  const view = render(<InlineVisualization entryId="a" items={[item,{...item,ordinal:1}]} onRead={read}/>);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  const frame = view.container.querySelector('iframe')!;
  const post = vi.spyOn(frame.contentWindow!,'postMessage');
  fireEvent.click(screen.getByRole('button',{name:'查看可视化 2'}));
  await waitFor(() => expect(post).toHaveBeenCalledWith(expect.objectContaining({environment:expect.objectContaining({visible:false})}),'*'));
  fireEvent.click(screen.getByRole('button',{name:'查看可视化 1'}));
  await waitFor(() => expect(post).toHaveBeenLastCalledWith(expect.objectContaining({environment:expect.objectContaining({visible:true})}),'*'));
  expect(view.container.querySelector('iframe')).toBe(frame);
});

it('waits for positive-area visibility to read and mount, then retains the paused frame offscreen', async () => {
  const observed: Array<{target: Element; callback: IntersectionObserverCallback}> = [];
  vi.stubGlobal('IntersectionObserver', class {
    constructor(private callback: IntersectionObserverCallback) {}
    observe(target: Element) { observed.push({target, callback: this.callback}); }
    disconnect() {}
  });
  let resolve!: (html: string) => void;
  const read = vi.fn(() => new Promise<string>(done => { resolve = done; }));
  const view = render(<InlineVisualization entryId="a" items={[item]} onRead={read}/>);
  const page = observed.find(value => value.target.classList.contains('inline-visualization__page'))!;
  const observe = (width: number, height: number) => act(() => page.callback([intersectionEntry(page.target, width, height)], {} as IntersectionObserver));
  expect(read).not.toHaveBeenCalled();
  expect(view.container.querySelector('iframe')).toBeNull();
  observe(100, 0);
  observe(0, 100);
  expect(read).not.toHaveBeenCalled();
  observe(100, 100);
  expect(read).toHaveBeenCalledTimes(1);
  observe(0, 0);
  await act(async () => { resolve('<input value="retain">'); });
  expect(view.container.querySelector('iframe')).toBeNull();
  observe(100, 100);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  const frame = view.container.querySelector('iframe')!;
  const source = frame.srcdoc;
  const post = vi.spyOn(frame.contentWindow!, 'postMessage');
  observe(0, 0);
  expect(post).toHaveBeenLastCalledWith(expect.objectContaining({environment: expect.objectContaining({visible: false})}), '*');
  observe(100, 100);
  expect(post).toHaveBeenLastCalledWith(expect.objectContaining({environment: expect.objectContaining({visible: true})}), '*');
  expect(view.container.querySelector('iframe')).toBe(frame);
  expect(frame.srcdoc).toBe(source);
  expect(read).toHaveBeenCalledTimes(1);
});

it('uses the latest visibility when the browser batches edge and visible entries', async () => {
  const observed: Array<{target: Element; callback: IntersectionObserverCallback}> = [];
  vi.stubGlobal('IntersectionObserver', class {
    constructor(private callback: IntersectionObserverCallback) {}
    observe(target: Element) { observed.push({target, callback: this.callback}); }
    disconnect() {}
  });
  const read = vi.fn(async () => '<input value="retain">');
  const view = render(<InlineVisualization entryId="a" items={[item]} onRead={read}/>);
  const page = observed.find(value => value.target.classList.contains('inline-visualization__page'))!;
  const edge = intersectionEntry(page.target, 0, 100);
  const visible = intersectionEntry(page.target, 100, 100);
  act(() => page.callback([edge, visible], {} as IntersectionObserver));
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  const frame = view.container.querySelector('iframe')!;
  const post = vi.spyOn(frame.contentWindow!, 'postMessage');
  act(() => page.callback([visible, edge], {} as IntersectionObserver));
  expect(post).toHaveBeenLastCalledWith(expect.objectContaining({environment: expect.objectContaining({visible: false})}), '*');
  act(() => page.callback([edge, visible], {} as IntersectionObserver));
  expect(post).toHaveBeenLastCalledWith(expect.objectContaining({environment: expect.objectContaining({visible: true})}), '*');
  expect(view.container.querySelector('iframe')).toBe(frame);
  expect(read).toHaveBeenCalledTimes(1);
});

it('does not start HTML while the document is hidden and pauses existing documents without remounting', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
  const read = vi.fn(async () => '<input>');
  const view = render(<InlineVisualization entryId="a" items={[item]} onRead={read}/>);
  expect(read).not.toHaveBeenCalled();
  visibility.mockReturnValue('visible');
  act(() => document.dispatchEvent(new Event('visibilitychange')));
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  const frame = view.container.querySelector('iframe')!;
  const post = vi.spyOn(frame.contentWindow!, 'postMessage');
  visibility.mockReturnValue('hidden');
  act(() => document.dispatchEvent(new Event('visibilitychange')));
  expect(post).toHaveBeenLastCalledWith(expect.objectContaining({environment: expect.objectContaining({visible: false})}), '*');
  visibility.mockReturnValue('visible');
  act(() => document.dispatchEvent(new Event('visibilitychange')));
  expect(post).toHaveBeenLastCalledWith(expect.objectContaining({environment: expect.objectContaining({visible: true})}), '*');
  expect(view.container.querySelector('iframe')).toBe(frame);
  expect(read).toHaveBeenCalledTimes(1);
});

it('lazily loads actual PNG thumbnails and keeps thumbnail failures independent of pages', async () => {
  type Observed = {callback: IntersectionObserverCallback; elements: Element[]; root?: Element | Document | null};
  const observed: Observed[]=[];
  vi.stubGlobal('IntersectionObserver',class {
    record: Observed;
    constructor(callback: IntersectionObserverCallback, options?: IntersectionObserverInit) {this.record={callback,elements:[],root:options?.root};observed.push(this.record);}
    observe(element: Element) {
      this.record.elements.push(element);
      if (element.classList.contains('inline-visualization__page')) this.record.callback([intersectionEntry(element)], this as unknown as IntersectionObserver);
    } disconnect() {}
  });
  const read = vi.fn(async () => '<p>saved</p>');
  const thumb = vi.fn().mockResolvedValueOnce('data:image/png;base64,UE5H').mockRejectedValueOnce(Error('no thumbnail'));
  const view = render(<InlineVisualization entryId="a" items={[item,{...item,ordinal:1}]} onRead={read} onReadThumbnail={thumb}/>);
  expect(thumb).not.toHaveBeenCalled();
  const strip = observed.find(value=>value.root)!;
  act(()=>strip.callback(strip.elements.map(target=>({target,isIntersecting:true} as IntersectionObserverEntry)),{} as IntersectionObserver));
  await waitFor(()=>expect(thumb).toHaveBeenCalledTimes(2));
  await waitFor(()=>expect(view.container.querySelectorAll('.inline-visualization__thumbnail-image img')).toHaveLength(1));
  expect(thumb).toHaveBeenNthCalledWith(1,'a',0,item.contentDigest,16,expect.any(AbortSignal));
  fireEvent.click(screen.getByRole('button',{name:'查看可视化 2'}));
  await waitFor(()=>expect(view.container.querySelector('[data-visualization-ordinal="1"] iframe')).toBeTruthy());
});

it('keeps tall roots valid and scrollable without translating or resizing the reference iframe', async () => {
  vi.spyOn(HTMLElement.prototype,'clientWidth','get').mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype,'clientHeight','get').mockReturnValue(720);
  const view = render(<InlineVisualization entryId="a" items={[item]} onRead={async () => '<main>long chart</main>'}/>);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  const frame = view.container.querySelector('iframe')!;
  act(() => {window.dispatchEvent(new MessageEvent('message',{source:frame.contentWindow,data:{type:visualizationLayoutMessageType,mode:'root',viewport:{width:800,height:720},rect:{x:20,y:100,width:700,height:1500}}}));});
  expect(view.container.querySelector('[data-visualization-layout]')?.getAttribute('data-visualization-layout')).toBe('root-scroll');
  expect((view.container.querySelector('.inline-visualization__stage') as HTMLElement).style.height).toBe('720px');
  expect(frame.style.height).toBe('720px');
  expect(frame.style.transform).toBe('');
  const crop = view.container.querySelector('.inline-visualization__crop') as HTMLElement;
  expect(crop.style.height).toBe('');
  expect(crop.style.width).toBe('');
});

it('omits zoom below its 46px footprint and responds to changing root height', async () => {
  vi.spyOn(HTMLElement.prototype,'clientWidth','get').mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype,'clientHeight','get').mockReturnValue(500);
  const view = render(<InlineVisualization entryId="a" items={[item]} onRead={async () => '<main>short</main>'}/>);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  const frame = view.container.querySelector('iframe')!;
  for (const height of [8, 20, 45, 46, 165, 20]) {
    act(() => {window.dispatchEvent(new MessageEvent('message',{source:frame.contentWindow,data:{type:visualizationLayoutMessageType,mode:'root',viewport:{width:800,height:500},rect:{x:0,y:0,width:800,height}}}));});
    expect(Boolean(screen.queryByRole('button',{name:'放大可视化'}))).toBe(height >= 46);
    const stage = view.container.querySelector('.inline-visualization__stage') as HTMLElement;
    expect(stage.style.height).toBe(`${height}px`);
    expect(stage.getAttribute('data-visualization-compact')).toBe(height < 46 ? 'true' : null);
    expect((view.container.querySelector('.inline-visualization__crop') as HTMLElement).style.height).toBe(`${height}px`);
    expect(frame.style.height).toBe('500px');
  }
});

it('opens frozen occurrences as independent tabs despite equal filenames and content', async () => {
  vi.spyOn(HTMLElement.prototype,'clientWidth','get').mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype,'clientHeight','get').mockReturnValue(500);
  const read = vi.fn(async () => '<main>frozen</main>');
  render(<DesktopWorkspaceProvider sessionId="session-a" onShow={() => {}}>
    <InlineVisualization entryId="entry-a" items={[item,{...item,ordinal:1}]} onRead={read}/>
    <DesktopWorkspace isOpen onClose={() => {}} toolbar={null} renderTab={() => null}/>
  </DesktopWorkspaceProvider>);
  await waitFor(() => expect(screen.getByRole('button',{name:'放大可视化'})).toBeTruthy());
  fireEvent.click(screen.getByRole('button',{name:'放大可视化'}));
  expect(screen.getAllByRole('tab',{name:'chart.html'})).toHaveLength(1);
  fireEvent.click(screen.getByRole('button',{name:'放大可视化'}));
  expect(screen.getAllByRole('tab',{name:'chart.html'})).toHaveLength(1);
  fireEvent.click(screen.getByRole('button',{name:'查看可视化 2'}));
  fireEvent.click(screen.getByRole('button',{name:'放大可视化'}));
  expect(screen.getAllByRole('tab',{name:'chart.html'})).toHaveLength(2);
  expect(read.mock.calls.every(call => call[0] === 'entry-a')).toBe(true);
});

it('clears a derived visualization when its Agent owner retires', async () => {
  vi.spyOn(HTMLElement.prototype,'clientWidth','get').mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype,'clientHeight','get').mockReturnValue(500);
  let available = true;
  const check = vi.fn(async () => available);
  const view = render(<DesktopWorkspaceProvider sessionId="session-a" onShow={() => {}}>
    <VisualizationOwnerContext.Provider value={check}><InlineVisualization entryId="entry-a" items={[item]} onRead={async () => '<main>frozen</main>'}/></VisualizationOwnerContext.Provider>
    <DesktopWorkspace isOpen onClose={() => {}} toolbar={null} renderTab={() => null}/>
  </DesktopWorkspaceProvider>);
  await waitFor(() => expect(screen.getByRole('button',{name:'放大可视化'})).toBeTruthy());
  vi.useFakeTimers();
  fireEvent.click(screen.getByRole('button',{name:'放大可视化'}));
  await act(async () => {});
  const frozen = screen.getByRole('region', {name:'历史可视化：chart.html'});
  expect(frozen.querySelector('iframe')).toBeTruthy();
  available = false;
  await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  expect(within(frozen).getByRole('status')).toBeTruthy();
  expect(check).toHaveLastResolvedWith(false);
  expect(frozen.querySelector('iframe')).toBeNull();
  view.unmount();
});

it('mixes direct saved images and HTML without screenshotting images and releases URLs', async () => {
  const create = vi.fn(() => 'blob:saved-image');
  const revoke = vi.fn();
  vi.stubGlobal('URL', Object.assign(URL, {createObjectURL: create, revokeObjectURL: revoke}));
  const picture = {...item, ordinal: 1, sourceFilename:'plot.png', mediaType:'image/png', codec:'binary', imageRef:'image:'+'a'.repeat(26), width:7,height:5};
  const read = vi.fn(async (_entry, ordinal) => ordinal === 0 ? '<h1>interactive</h1>' : new Uint8Array([1,2,3]));
  const thumbnail = vi.fn();
  const view=render(<InlineVisualization entryId="entry:owner" items={[item,picture,{ordinal:2,state:'FAILED',failureDetail:'图片不可用'}]} onRead={read} onReadThumbnail={thumbnail}/>);
  await waitFor(()=>expect(view.container.querySelector('iframe')).toBeTruthy());
  fireEvent.click(screen.getByRole('button',{name:'查看可视化 2'}));
  await waitFor(()=>expect(view.container.querySelector('img[alt="plot.png"]')?.getAttribute('src')).toBe('blob:saved-image'));
  expect(thumbnail).not.toHaveBeenCalled();
  expect(read).toHaveBeenCalledWith('entry:owner',1,item.contentDigest,16,expect.objectContaining({imageRef:picture.imageRef,width:7,height:5}),expect.any(AbortSignal));
  fireEvent.click(screen.getByRole('button',{name:'查看可视化 3（无法显示）'}));
  expect(screen.getByText('图片不可用')).toBeTruthy();
  expect(revoke).toHaveBeenCalledWith('blob:saved-image');
  view.unmount();
});

it('reserves image proportions while a newly selected image is still being read', async () => {
  const pictures = [[500, 900], [800, 800]].map(([width, height], ordinal) => ({
    ...item, ordinal, sourceFilename: `${ordinal}.png`, mediaType: 'image/png', codec: 'binary',
    imageRef: 'image:' + String(ordinal).repeat(26), width, height,
  }));
  const pending = new Map<number, (bytes: Uint8Array) => void>();
  const read = vi.fn((_entry: string, ordinal: number) => new Promise<Uint8Array>(resolve => pending.set(ordinal, resolve)));
  const view = render(<InlineVisualization entryId="images" items={pictures} onRead={read}/>);
  const page = () => view.container.querySelector<HTMLElement>('.inline-visualization__image-page')!;
  expect(page().style.aspectRatio).toBe('500 / 900');
  expect(within(page()).getByRole('status')).toBeTruthy();
  expect(page().querySelector('img')).toBeNull();
  await act(async () => { pending.get(0)!(new Uint8Array([1])); });
  expect(view.container.querySelector('img[alt="0.png"]')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '查看可视化 2' }));
  expect(page().style.aspectRatio).toBe('800 / 800');
  expect(within(page()).getByRole('status')).toBeTruthy();
  expect(page().querySelector('img')).toBeNull();
  await act(async () => { pending.get(1)!(new Uint8Array([2])); });
  expect(page().style.aspectRatio).toBe('800 / 800');
  expect(view.container.querySelector('img[alt="1.png"]')).toBeTruthy();
});

it('permits image references only in explicit assistant chat and does not fetch before clicking', async () => {
  const {FileLinkContext}=await import('../../frontend/components/file-link-context');
  const read=vi.fn(async()=>({bytes:new Uint8Array([1]),mediaType:'image/png',width:1,height:1}));
  const body='![之前上传的图片](image:'+'a'.repeat(26)+')';
  const view=render(<FileLinkContext.Provider value={{open:vi.fn(),readImageReference:read}}><MarkdownBody body={body} onNotify={()=>{}} assistantChat/></FileLinkContext.Provider>);
  expect(screen.getByRole('button',{name:'查看图片：之前上传的图片'})).toBeTruthy();
  expect(read).not.toHaveBeenCalled();
  view.rerender(<FileLinkContext.Provider value={{open:vi.fn(),readImageReference:read,basePreview:'file-token'}}><MarkdownBody body={body} onNotify={()=>{}}/></FileLinkContext.Provider>);
  expect(screen.queryByRole('button',{name:'查看图片：之前上传的图片'})).toBeNull();
  expect(read).not.toHaveBeenCalled();
});


it('keeps in-flight and loaded images stable across equivalent runtime projections', async () => {
  const create = vi.fn(() => 'blob:stable-image');
  const revoke = vi.fn();
  vi.stubGlobal('URL', Object.assign(URL, {createObjectURL: create, revokeObjectURL: revoke}));
  vi.stubGlobal('IntersectionObserver', class {
    constructor(private callback: IntersectionObserverCallback) {}
    observe(target: Element) { this.callback([{target,isIntersecting:true} as IntersectionObserverEntry], this as unknown as IntersectionObserver); }
    disconnect() {}
  });
  const picture = {...item, sourceFilename:'plot.png', mediaType:'image/png', codec:'binary', imageRef:'image:'+'a'.repeat(26), width:7,height:5};
  let resolve!: (bytes: Uint8Array) => void;
  const pending = new Promise<Uint8Array>(done => {resolve = done;});
  const read = vi.fn((_entry, _ordinal, _digest, _size, _item, _signal) => pending);
  const renderGallery = () => <InlineVisualization entryId="entry:owner" items={[{...picture},{ordinal:1,state:'FAILED',failureDetail:'missing'}]} onRead={read}/>;
  const view = render(renderGallery());
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  view.rerender(renderGallery());
  expect(read).toHaveBeenCalledTimes(2);
  expect(read.mock.calls.every(call => !call[5].aborted)).toBe(true);
  await act(async () => {resolve(new Uint8Array([1]));});
  await waitFor(() => expect(view.container.querySelectorAll('img')).toHaveLength(2));
  view.rerender(renderGallery());
  expect(read).toHaveBeenCalledTimes(2);
  expect(revoke).not.toHaveBeenCalled();
  view.unmount();
  expect(revoke).toHaveBeenCalledTimes(2);
});

it('wraps a linked image reference in only one image opener', async () => {
  const ref = 'image:'+'a'.repeat(26);
  const {FileLinkContext} = await import('../../frontend/components/file-link-context');
  const read = vi.fn(async () => ({bytes:new Uint8Array([1]),mediaType:'image/png',width:1,height:1}));
  const view = render(<FileLinkContext.Provider value={{open:vi.fn(),readImageReference:read}}><MarkdownBody body={`[![图](${ref})](${ref})`} onNotify={()=>{}} assistantChat/></FileLinkContext.Provider>);
  expect(view.container.querySelectorAll('button')).toHaveLength(1);
  expect(view.container.querySelector('button button')).toBeNull();
  fireEvent.click(screen.getByRole('button', {name:'查看图片：图片'}));
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
});


it('cancels only the image viewer when its session owner changes', async () => {
  const {FileLinkContext} = await import('../../frontend/components/file-link-context');
  const create = vi.fn(() => 'blob:late');
  vi.stubGlobal('URL', Object.assign(URL, {createObjectURL:create,revokeObjectURL:vi.fn()}));
  let resolve!: (image: {bytes:Uint8Array;mediaType:string;width:number;height:number}) => void;
  const read = vi.fn((_ref: string, _signal: AbortSignal) => new Promise<{bytes:Uint8Array;mediaType:string;width:number;height:number}>(done => {resolve=done;}));
  const notify = vi.fn();
  const renderOwner = (owner: string) => <FileLinkContext.Provider value={{imageOwnerKey:owner,open:vi.fn(),readImageReference:read}}><MarkdownBody body={'![图](image:'+'a'.repeat(26)+')'} onNotify={notify} assistantChat/></FileLinkContext.Provider>;
  const view = render(renderOwner('session-A'));
  fireEvent.click(screen.getByRole('button',{name:'查看图片：图'}));
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
  view.rerender(renderOwner('session-A'));
  expect(read.mock.calls[0][1].aborted).toBe(false);
  expect(read).toHaveBeenCalledTimes(1);
  view.rerender(renderOwner('session-B'));
  expect(read.mock.calls[0][1].aborted).toBe(true);
  expect(view.container.querySelector('.yarl__root')).toBeNull();
  await act(async () => {resolve({bytes:new Uint8Array([1]),mediaType:'image/png',width:1,height:1});});
  expect(create).not.toHaveBeenCalled();
  expect(read).toHaveBeenCalledTimes(1);
});

it('binds saved HTML to local media once and releases its own lease, including late binding', async () => {
  const {FileMediaContext} = await import('../../frontend/components/file-link-context');
  const files = {snapshot:vi.fn(async (_path:string, html:string) => ({read_token:'media-root', html, resource_prefix:window.location.origin+'/api/file-previews/media-root/resources/'})),close:vi.fn(async () => {}),open:vi.fn(),page:vi.fn(),action:vi.fn()};
  const read = vi.fn(async () => JSON.stringify({path:'/work/.pulsara/viz/gallery.html',html:'<h1>saved</h1>'}));
  const props = {entryId:'entry',items:[{...item,mediaType:'application/vnd.pulsara.html-snapshot+json'}],onRead:read};
  const view = render(<FileMediaContext.Provider value={{api:files,ownerKey:'owner',sessionId:'session',open:vi.fn()}}><InlineVisualization {...props}/></FileMediaContext.Provider>);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  expect(files.snapshot).toHaveBeenCalledExactlyOnceWith('/work/.pulsara/viz/gallery.html','<h1>saved</h1>');
  const frame=view.container.querySelector('iframe')!;
  const doc = new DOMParser().parseFromString(frame.srcdoc, 'text/html');
  const policy = doc.querySelector<HTMLMetaElement>('meta[http-equiv="Content-Security-Policy"]')!.content;
  const directives = policy.split(';').map(rule => rule.trim().split(/\s+/));
  expect(directives.filter(([kind]) => kind === 'media-src')).toEqual([['media-src', window.location.origin+'/api/file-previews/media-root/resources/']]);
  view.rerender(<FileMediaContext.Provider value={{api:files,ownerKey:'owner',sessionId:'session',open:vi.fn()}}><InlineVisualization {...props}/></FileMediaContext.Provider>);
  expect(view.container.querySelector('iframe')).toBe(frame);
  view.unmount();
  expect(files.close).toHaveBeenCalledExactlyOnceWith('media-root');
  let finish!: (value:Awaited<ReturnType<typeof files.snapshot>>) => void;
  files.close.mockClear();
  files.snapshot.mockImplementation(() => new Promise(resolve => {finish=resolve;}));
  const late = render(<FileMediaContext.Provider value={{api:files,ownerKey:'owner',sessionId:'session',open:vi.fn()}}><InlineVisualization {...props}/></FileMediaContext.Provider>);
  await waitFor(() => expect(files.snapshot).toHaveBeenCalledTimes(2));
  late.unmount();
  await act(async () => finish({read_token:'late-root',html:'saved',resource_prefix:'unused'}));
  expect(files.close).toHaveBeenCalledExactlyOnceWith('late-root');
});

it('uses the original fence path for an existing HTML snapshot and keeps its layout on missing media', async () => {
  const {FileMediaContext} = await import('../../frontend/components/file-link-context');
  const files={snapshot:vi.fn().mockRejectedValue(Error('directory removed')),close:vi.fn(),open:vi.fn(),page:vi.fn(),action:vi.fn()};
  const view=render(<FileMediaContext.Provider value={{api:files,ownerKey:'owner',sessionId:'session',open:vi.fn()}}><MarkdownBody body={marker} onNotify={vi.fn()} visualization={{entryId:'entry',items:[item],onRead:async () => '<h1>original layout</h1>'}}/></FileMediaContext.Provider>);
  await waitFor(() => expect(view.container.querySelector('iframe')).toBeTruthy());
  expect(files.snapshot).toHaveBeenCalledExactlyOnceWith('chart.html','<h1>original layout</h1>');
  expect(screen.getByRole('status')).toBeTruthy();
  expect(files.close).not.toHaveBeenCalled();
  expect(view.container.querySelector('iframe')!.srcdoc).toContain('original layout');
});


it('keeps audio and HTML in declaration order, with static audio thumbs and native media reads only on selection', async () => {
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
  const api: FilePreviewApi = {
    open: vi.fn(async () => ({read_token:'audio',path:'/project/speech.wav',reading_root:'/project',name:'speech.wav',kind:'audio',modified_ns:'1',size:10,notice:null,content_url:'/api/audio/content',document_url:null,images_url:null,can_open:false})),
    close: vi.fn(async () => {}), snapshot: vi.fn(), page: vi.fn(), action: vi.fn(), annotations: vi.fn(),
  };
  const audio = {...item,ordinal:1,mediaType:'application/vnd.pulsara.audio-reference+json',sourceFilename:'speech.wav'};
  const onRead = vi.fn(async (_entry: string, ordinal: number) => ordinal === 1 ? JSON.stringify({path:'/project/speech.wav'}) : '<p>Saved HTML layout</p>');
  const thumbnail = vi.fn();
  const view = render(<FileMediaContext.Provider value={{api,ownerKey:'media-test',sessionId:'session-test',open:vi.fn()}}><InlineVisualization entryId="entry" items={[item,audio,{...item,ordinal:2,sourceFilename:'last.html'}]} onRead={onRead} onReadThumbnail={thumbnail}/></FileMediaContext.Provider>);
  expect([...view.container.querySelectorAll('button[data-ordinal]')].map(node => node.getAttribute('title'))).toEqual(['chart.html','speech.wav','last.html']);
  expect(screen.getByText('speech.wav')).toBeDefined();
  expect(api.open).not.toHaveBeenCalled();
  expect(onRead.mock.calls.some(call => call[1] === 1)).toBe(false);
  fireEvent.click(screen.getByRole('button',{name:'查看音频 2'}));
  await waitFor(() => expect(view.container.querySelector('audio')).toBeTruthy());
  expect(api.open).toHaveBeenCalledExactlyOnceWith('file:///project/speech.wav');
  const media = view.container.querySelector('audio')!;
  expect(media.controls).toBe(true);
  expect(media.autoplay).toBe(false);
  expect(view.container.querySelector('video')).toBeNull();
  expect(thumbnail.mock.calls.some(call => call[1] === 1)).toBe(false);
  fireEvent.click(screen.getByRole('button',{name:'查看可视化 3'}));
  expect(media.pause).toHaveBeenCalled();
  view.unmount();
  expect(api.close).toHaveBeenCalledExactlyOnceWith('audio');
});
