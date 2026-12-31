import { useContext, type ReactElement } from "react";
import { deriveIdentity } from '../../frontend/lib/identity';
import { FileMediaContext } from "../../frontend/components/file-link-context";
import { ContextMenuProvider } from "../../frontend/components/context-menu";
import {
  DesktopWorkspace,
  DesktopWorkspaceProvider,
} from "../../frontend/components/desktop-workspace";
import {
  act,
  cleanup,
  fireEvent,
  render as rtlRender,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { FilePreviewProvider } from "../../frontend/components/file-browser";
import { MarkdownBody } from "../../frontend/components/markdown-body";
import type {
  FilePreview,
  FilePreviewApi,
} from "../../frontend/lib/file-preview";
import {
  classifyFileLink,
  markdownImageUrl,
} from "../../frontend/lib/file-preview";
import { htmlPreviewShell } from "../../frontend/components/sandboxed-html-preview";

function Harness({
  children,
}: {
  children: ReactElement<{ ownerKey?: string; sessionId?: string }>;
}) {
  return (
    <ContextMenuProvider><DesktopWorkspaceProvider
      sessionId={children.props.sessionId ?? children.props.ownerKey ?? "one"}
      onShow={() => {}}
    >
      {children}
      <DesktopWorkspace
        isOpen
        onClose={() => {}}
        toolbar={null}
        renderTab={() => null}
      />
    </DesktopWorkspaceProvider></ContextMenuProvider>
  );
}
function render(ui: ReactElement<{ ownerKey?: string; sessionId?: string }>) {
  const result = rtlRender(<Harness>{ui}</Harness>);
  return {
    ...result,
    rerender: (next: typeof ui) => result.rerender(<Harness>{next}</Harness>),
  };
}

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function () {
    this.removeAttribute("open");
  };
  HTMLElement.prototype.scrollTo = vi.fn();
});
afterEach(() => {
  cleanup();
  delete window.pulsaraDesktop;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
const notify = vi.fn();
const file = (name: string): FilePreview => ({
  read_token: name,
  name,
  path: `/project/${name}`,
  reading_root: "/project",
  kind: "text",
  size: 5,
  notice: null,
  content_url: `/api/file-previews/${name}/content`,
  document_url: null,
  images_url: null,
  can_open: false,
});
function api(): FilePreviewApi {
  return {
    annotations: vi.fn(async () => ({items: [], next: null})),
    snapshot: vi.fn(),
    open: vi.fn(async (path) => file(path)),
    close: vi.fn(async () => undefined),
    action: vi.fn(async () => undefined),
    page: vi.fn(async () => ({
      mode: "text" as const,
      text: "hello",
      cursor: 0,
      next_cursor: null,
    })),
  };
}
function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((yes) => {
    resolve = yes;
  });
  return { promise, resolve };
}

it('shares video tabs across local links and the native picker and restores playback position', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
  const play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  const reader = api();
  let issued = 0;
  vi.mocked(reader.open).mockImplementation(async path => ({
    ...file(path.endsWith('.txt') ? 'notes.txt' : 'clip.mp4'),
    read_token: `preview-${++issued}`,
    kind: path.endsWith('.txt') ? 'text' : 'video',
  }));
  window.pulsaraDesktop = { chooseFiles: vi.fn().mockResolvedValue(['/project/clip.mp4']) } as unknown as import('../../frontend/lib/desktop-host').PulsaraDesktop;
  const view = render(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
    <MarkdownBody body="[视频](clip.mp4) [文字](notes.txt)" onNotify={notify} />
  </FilePreviewProvider>);
  fireEvent.click(screen.getByRole('link', { name: '视频' }));
  await screen.findByRole('button', { name: '从目录中打开' });
  const video = view.container.querySelector('video')!;
  expect(video.src).toContain('/api/file-previews/clip.mp4/content');
  expect(reader.page).not.toHaveBeenCalled();
  Object.defineProperty(video, 'duration', { value: 96, configurable: true });
  fireEvent.loadedMetadata(video);
  video.currentTime = 42;
  fireEvent.timeUpdate(video);
  fireEvent.click(screen.getByRole('button', { name: '从目录中打开' }));
  await waitFor(() => expect(reader.close).toHaveBeenCalledWith('preview-2'));
  expect(reader.open).toHaveBeenLastCalledWith('file:///project/clip.mp4', undefined, undefined);
  expect(screen.getAllByRole('tab')).toHaveLength(1);
  expect(view.container.querySelector('video')).toBe(video);
  expect(video.currentTime).toBe(42);
  fireEvent.click(screen.getByRole('link', { name: '文字' }));
  await screen.findByText('hello');
  fireEvent.click(screen.getByRole('tab', { name: 'clip.mp4' }));
  const restored = view.container.querySelector('video')!;
  Object.defineProperty(restored, 'duration', { value: 96, configurable: true });
  fireEvent.loadedMetadata(restored);
  expect(restored.currentTime).toBe(42);
  expect(play).not.toHaveBeenCalled();
  expect(view.container.querySelector('.video-reading-track')).toBeNull();
  expect(view.container.querySelector('.video-notes')).toBeNull();
  const latePicker = deferred<string[]>();
  vi.mocked(window.pulsaraDesktop.chooseFiles).mockReturnValue(latePicker.promise);
  fireEvent.click(screen.getByRole('button', { name: '从目录中打开' }));
  const beforeClose = vi.mocked(reader.open).mock.calls.length;
  fireEvent.click(screen.getByRole('button', { name: '关闭 clip.mp4' }));
  expect(reader.close).toHaveBeenCalledWith('preview-1');
  await act(async () => latePicker.resolve(['/project/late.mp4']));
  expect(reader.open).toHaveBeenCalledTimes(beforeClose);
});

it('refreshes annotations in an already open video without resetting playback', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
  const play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  const reader = api();
  vi.mocked(reader.open).mockResolvedValue({...file('clip.mp4'), kind: 'video', modified_ns: '123'});
  const ui = (revision?: string) => <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify} mediaAnnotationsRevision={revision}>
    <MarkdownBody body="[视频](clip.mp4)" onNotify={notify} />
  </FilePreviewProvider>;
  const view = render(ui());
  fireEvent.click(screen.getByRole('link', {name: '视频'}));
  await waitFor(() => expect(reader.annotations).toHaveBeenCalledExactlyOnceWith('clip.mp4', null, expect.any(AbortSignal)));
  expect(view.container.querySelector('.video-notes')).toBeNull();
  const video = view.container.querySelector('video')!;
  Object.defineProperty(video, 'duration', {value: 60, configurable: true});
  fireEvent.loadedMetadata(video);
  video.currentTime = 20;
  fireEvent.timeUpdate(video);
  const note = {
    resultId: deriveIdentity('entry', 'annotation-refresh', 'result'),
    entryId: deriveIdentity('entry', 'annotation-refresh', 'call'),
    sessionId: deriveIdentity('session', 'annotation-refresh', 'source'),
    from: 12.5, to: 14, text: '这段展示了数据分析任务的完整要求。',
  };
  vi.mocked(reader.annotations).mockResolvedValue({items: [note], next: null});
  view.rerender(ui(note.resultId));
  await screen.findByText(note.text);
  expect(reader.annotations).toHaveBeenCalledTimes(2);
  expect(view.container.querySelector('.video-note-range')).not.toBeNull();
  expect(view.container.querySelector('video')).toBe(video);
  expect(video.currentTime).toBe(20);
  expect(play).not.toHaveBeenCalled();
  expect(reader.open).toHaveBeenCalledOnce();
  expect(reader.close).not.toHaveBeenCalled();
});

it("keeps file actions in one navigation row and copies the actual native path", async () => {
  const reader = api();
  vi.mocked(reader.open).mockResolvedValue({ ...file("SKILL.md"), kind: "markdown" });
  const copy = vi.fn().mockResolvedValue(undefined);
  window.pulsaraDesktop = { writeClipboardText: copy } as unknown as import('../../frontend/lib/desktop-host').PulsaraDesktop;
  const view = render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody body="[手册](SKILL.md)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole('link', { name: '手册' }));
  await screen.findByRole('button', { name: '复制路径' });
  const row = screen.getByRole('navigation', { name: '文件操作' });
  expect(within(row).getByRole('button', {name: '后退'})).toHaveProperty('disabled', true);
  expect(within(row).getByRole('button', {name: '前进'})).toHaveProperty('disabled', true);
  expect(within(row).getByRole('button', {name: '刷新文件'})).toHaveProperty('disabled', false);
  expect(within(row).getByRole('button', {name: '查看源码'})).toHaveProperty('disabled', false);
  expect(view.container.querySelector('.file-preview-title')).toBeNull();
  fireEvent.click(within(row).getByRole('button', { name: '复制路径' }));
  await waitFor(() => expect(copy).toHaveBeenCalledExactlyOnceWith('/project/SKILL.md'));
  fireEvent.click(within(row).getByRole('button', { name: '打开所在文件夹' }));
  await waitFor(() => expect(reader.action).toHaveBeenCalledExactlyOnceWith('SKILL.md', 'reveal'));
  const tab = screen.getByRole('tab', { name: 'SKILL.md' });
  fireEvent.contextMenu(tab);
  fireEvent.click(screen.getByRole('menuitem', { name: '复制路径' }));
  expect(copy.mock.calls).toEqual([['/project/SKILL.md'], ['/project/SKILL.md']]);
  fireEvent.contextMenu(tab);
  fireEvent.click(screen.getByRole('menuitem', { name: '在文件管理器中显示' }));
  expect(vi.mocked(reader.action).mock.calls).toEqual([['SKILL.md', 'reveal'], ['SKILL.md', 'reveal']]);
  fireEvent.click(screen.getByRole('button', { name: '关闭 SKILL.md' }));
  expect(reader.close).toHaveBeenCalledWith('SKILL.md');
});

it("classifies local links without granting scripts or foreign file hosts", () => {
  for (const value of [
    "a/b.csv",
    "/tmp/a.md",
    "~/notes.md",
    "file:///tmp/a%20b.html",
  ])
    expect(classifyFileLink(value)).toBe("local");
  for (const value of [
    "javascript:x",
    "data:text/html,hi",
    "sandbox:/a",
    "file://evil/a",
    "%00",
    "%zz",
    "a\\b",
  ])
    expect(classifyFileLink(value)).toBe("invalid");
  expect(classifyFileLink("https://example.com/a")).toBe("external");
  expect(markdownImageUrl("../secret.png", "/images/")).toBeUndefined();
  expect(markdownImageUrl("./plots/中文.png", "/images/")).toBe(
    "/images/plots/%E4%B8%AD%E6%96%87.png",
  );
});

it("intercepts file links and renders the original text while keeping external links", async () => {
  const reader = api();
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody
        body="[报告](report.txt) [官网](https://example.com) [坏地址](javascript:alert)"
        onNotify={notify}
      />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "报告" }), {
    ctrlKey: true,
  });
  await screen.findByText("hello");
  expect(reader.open).toHaveBeenCalledWith("report.txt", undefined, undefined);
  expect(
    screen.getByRole("link", { name: "官网" }).getAttribute("target"),
  ).toBe("_blank");
  expect(
    screen.getByRole("link", { name: "坏地址" }).getAttribute("href"),
  ).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "关闭 report.txt" }));
  await waitFor(() => expect(reader.close).toHaveBeenCalledWith("report.txt"));
});

it("opens independent reads concurrently and closes only the selected tab", async () => {
  const reader = api();
  const first = deferred<FilePreview>();
  vi.mocked(reader.open).mockImplementationOnce(() => first.promise);
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody body="[甲](a.txt) [乙](b.txt)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "甲" }));
  await waitFor(() => expect(reader.open).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("link", { name: "乙" }));
  expect(reader.open).toHaveBeenCalledTimes(2);
  await act(async () => first.resolve(file("a.txt")));
  await screen.findByText("hello");
  expect(reader.close).not.toHaveBeenCalled();
  expect(reader.open).toHaveBeenLastCalledWith("b.txt", undefined, undefined);
  expect(screen.getAllByRole("tab")).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "关闭 b.txt" }));
  expect(reader.close).toHaveBeenCalledWith("b.txt");
  expect(reader.close).not.toHaveBeenCalledWith("a.txt");
});

it("switches owners without remounting conversation children or accepting old results", async () => {
  const a = api(),
    b = api(),
    pending = deferred<FilePreview>();
  vi.mocked(a.open).mockReturnValue(pending.promise);
  function Child() {
    return <input defaultValue="draft" aria-label="unchanged composer" />;
  }
  const body = (
    <>
      <Child />
      <MarkdownBody body="[报告](a.txt)" onNotify={notify} />
    </>
  );
  const view = render(
    <FilePreviewProvider api={a} ownerKey="one" onNotify={notify}>
      {body}
    </FilePreviewProvider>,
  );
  const editor = screen.getByLabelText("unchanged composer");
  fireEvent.click(screen.getByRole("link", { name: "报告" }));
  await waitFor(() => expect(a.open).toHaveBeenCalled());
  view.rerender(
    <FilePreviewProvider api={b} ownerKey="two" onNotify={notify}>
      {body}
    </FilePreviewProvider>,
  );
  await act(async () => pending.resolve(file("a.txt")));
  expect(screen.getByLabelText("unchanged composer")).toBe(editor);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(a.close).toHaveBeenCalledWith("a.txt");
  expect(b.close).not.toHaveBeenCalled();
});

it("shares a restricted HTML shell without letting content break into its trusted script", () => {
  const shell = htmlPreviewShell({
    html: "</script><script>parent.escaped=true</script>",
    measure: true,
  });
  const parsed = new DOMParser().parseFromString(shell, "text/html");
  expect(parsed.querySelectorAll("script")).toHaveLength(1);
  expect(parsed.querySelector("iframe")?.getAttribute("sandbox")).toBe(
    "allow-scripts",
  );
  expect(parsed.querySelector("meta")?.getAttribute("content")).toContain(
    "frame-src 'none'",
  );
  expect(parsed.querySelector("meta")?.getAttribute("content")).toContain(
    "script-src 'unsafe-inline' data:",
  );
  const local = new DOMParser().parseFromString(
    htmlPreviewShell({ url: "/api/file-previews/test/resources/index.html" }),
    "text/html",
  );
  expect(local.querySelector("meta")?.getAttribute("content")).not.toContain(
    "script-src 'unsafe-inline' data:",
  );
  expect(() => htmlPreviewShell({ url: "https://evil.example/a" })).toThrow();
});

it("switches Markdown source without losing the loaded page", async () => {
  const reader = api();
  const text = '---\nname: skill-example\ndescription: Read this document\n---\n# Heading';
  vi.mocked(reader.open).mockResolvedValue({
    ...file("report.md"),
    kind: "markdown",
  });
  vi.mocked(reader.page).mockResolvedValue({
    mode: "text",
    text,
    cursor: 0,
    next_cursor: null,
  });
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody body="[报告](report.md)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "报告" }));
  await screen.findByRole("heading", { name: "Heading" });
  expect(screen.getByRole('region', { name: '文档属性' }).textContent).toContain('skill-example');
  fireEvent.click(screen.getByRole("button", { name: "查看源码" }));
  await waitFor(() => expect(document.querySelector('.file-preview-code code')?.textContent).toBe(text));
  expect(screen.queryByRole('region', { name: '文档属性' })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "显示预览" }));
  await screen.findByRole("heading", { name: "Heading" });
  expect(reader.page).toHaveBeenCalledTimes(1);
});

it('highlights code one preview page at a time without fetching the whole file', async () => {
  const reader = api();
  vi.mocked(reader.open).mockResolvedValue(file('main.py'));
  const first = 'def greet():\n    return "hello';
  const second = ' world"\n\nprint(42)\n';
  vi.mocked(reader.page).mockImplementation(async (_token, cursor) => ({
    mode: 'text', text: cursor === 0 ? first : second,
    cursor, next_cursor: cursor === 0 ? 30 : null,
  }));
  const view = render(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
    <MarkdownBody body="[代码](main.py)" onNotify={notify} />
  </FilePreviewProvider>);
  fireEvent.click(screen.getByRole('link', { name: '代码' }));
  await waitFor(() => expect(view.container.querySelector('.file-preview-code code')?.textContent).toBe(first));
  await waitFor(() => expect(view.container.querySelector('.file-preview-code [class*="code-card__token--"]')).toBeTruthy());
  expect(reader.page).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '下一页 →' }));
  await waitFor(() => expect(view.container.querySelector('.file-preview-code code')?.textContent).toBe(second));
  expect(reader.page).toHaveBeenCalledTimes(2);
  expect(vi.mocked(reader.page).mock.calls.map(call => call[1])).toEqual([0, 30]);
});

it("shows HTML source as text while preserving the preview frame", async () => {
  const reader = api();
  vi.mocked(reader.open).mockResolvedValue({
    ...file("plot.html"),
    kind: "html",
    document_url: "/api/file-previews/preview/resources/plot.html",
  });
  const html = "<h1>Raw heading</h1><script>window.injected=true</script>";
  vi.mocked(reader.page).mockResolvedValue({
    mode: "text",
    text: html,
    cursor: 0,
    next_cursor: null,
  });
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody body="[图表](plot.html)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "图表" }));
  const toggle = await screen.findByRole("button", { name: "查看源码" });
  expect(screen.getByRole('navigation', {name: '文件操作'}).contains(toggle)).toBe(true);
  const frame = document.querySelector('iframe[title="plot.html"]')!;
  fireEvent.click(toggle);
  await screen.findByText(html);
  expect(screen.queryByRole("heading", { name: "Raw heading" })).toBeNull();
  expect(frame.parentElement?.hidden).toBe(true);
  expect(screen.queryByLabelText("文件分页")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "显示预览" }));
  expect(document.querySelector('iframe[title="plot.html"]')!).toBe(frame);
  expect(frame.parentElement?.hidden).toBe(false);
});

it("keeps CSV pagination available and restarts at row zero after a source toggle", async () => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  const reader = api();
  vi.mocked(reader.open).mockResolvedValue({
    ...file("rows.csv"),
    kind: "table",
  });
  vi.mocked(reader.page).mockImplementation(async (_, cursor, mode) =>
    mode === "table"
      ? {
          mode,
          rows: [[cursor === 0 ? "name" : "next record"]],
          cursor,
          next_cursor: cursor === 0 ? 1 : null,
        }
      : { mode, text: "name\nnext record", cursor, next_cursor: null },
  );
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody body="[表格](rows.csv)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "表格" }));
  await screen.findByRole("columnheader", { name: "name" });
  fireEvent.click(screen.getByRole("button", { name: "下一页 →" }));
  await screen.findByRole("cell", { name: "next record" });
  expect(screen.getByLabelText("文件分页").tagName).toBe("FOOTER");
  fireEvent.click(screen.getByRole("button", { name: "查看源码" }));
  await screen.findByText("name next record");
  expect(screen.queryByLabelText("文件分页")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "显示预览" }));
  await screen.findByRole("columnheader", { name: "name" });
  expect(
    vi.mocked(reader.page).mock.calls.map(([, cursor, mode]) => [cursor, mode]),
  ).toEqual([
    [0, "table"],
    [1, "table"],
    [0, "text"],
    [0, "table"],
  ]);
});

it("retries a missing Markdown sibling using its original resolved target", async () => {
  const reader = api();
  vi.mocked(reader.open)
    .mockResolvedValueOnce({
      ...file("report.md"),
      path: "/project/reports/report.md",
      kind: "markdown",
    })
    .mockRejectedValueOnce(new Error("文件不存在"))
    .mockResolvedValueOnce(file("new.txt"));
  vi.mocked(reader.page).mockResolvedValueOnce({
    mode: "text",
    text: "[下一份](sub/new.txt)",
    cursor: 0,
    next_cursor: null,
  });
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody body="[报告](report.md)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "报告" }));
  fireEvent.click(await screen.findByRole("link", { name: "下一份" }));
  await screen.findByText("文件不存在");
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  await screen.findByText("hello");
  expect(reader.open).toHaveBeenLastCalledWith(
    "file:///project/reports/sub/new.txt",
    "report.md",
    "/project",
  );
});

it("keeps the final columns reachable without an oversized scroll surface", async () => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  const reader = api();
  vi.mocked(reader.open).mockResolvedValue({
    ...file("wide.csv"),
    kind: "table",
  });
  const row = Array.from({ length: 200001 }, (_, index) =>
    index === 199680 ? "final group" : "",
  );
  vi.mocked(reader.page).mockResolvedValue({
    mode: "table",
    rows: [row],
    cursor: 0,
    next_cursor: null,
  });
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody body="[表格](wide.csv)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "表格" }));
  fireEvent.change(await screen.findByLabelText("列分组"), {
    target: { value: "196" },
  });
  await screen.findByText("final group");
  expect(
    screen.getByRole("table").querySelectorAll("[role=columnheader]").length,
  ).toBeLessThan(20);
  vi.unstubAllGlobals();
});

it("keeps the conversation mounted during consecutive table scroll events", async () => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  const reader = api();
  vi.mocked(reader.open).mockResolvedValue({
    ...file("wide.csv"),
    kind: "table",
  });
  const rows = Array.from({ length: 80 }, (_, r) =>
    Array.from({ length: 40 }, (_, c) => `r${r}c${c}`),
  );
  vi.mocked(reader.page).mockResolvedValue({
    mode: "table",
    rows,
    cursor: 0,
    next_cursor: null,
  });
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <p>当前会话</p>
      <MarkdownBody body="[表格](wide.csv)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "表格" }));
  const table = await screen.findByRole("table");
  // Scroll updates may be batched; React clears currentTarget after dispatch.
  act(() => {
    fireEvent.scroll(table, { target: { scrollLeft: 180, scrollTop: 34 } });
    fireEvent.scroll(table, { target: { scrollLeft: 1800, scrollTop: 340 } });
  });
  expect(await screen.findByText("r10c10")).toBeTruthy();
  expect(screen.queryByText("r0c0")).toBeNull();
  expect(screen.getByText("当前会话")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "关闭 wide.csv" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByText("当前会话")).toBeTruthy();
});

it("navigates HTML to HTML to Markdown in one instance with its inherited root", async () => {
  const reader = api();
  vi.mocked(reader.open).mockImplementation(async (path) => {
    const pathname = new URL(path, "file:///project/").pathname;
    const name = pathname.split("/").pop()!;
    const html = name.endsWith(".html");
    return {
      ...file(name),
      path: pathname,
      kind: html ? "html" : "markdown",
      read_token: pathname.includes("learner") ? "child" : "entry",
      document_url: html
        ? `/api/file-previews/${pathname.includes("learner") ? "child" : "entry"}/resources/${pathname.slice("/project/".length)}`
        : null,
    };
  });
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody body="[入口](index.html)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "入口" }));
  await waitFor(() => expect(document.querySelector("iframe")).not.toBeNull());
  const navigate = (token: string, path: string) =>
    fireEvent(
      window,
      new MessageEvent("message", {
        source: document.querySelector("iframe")!.contentWindow,
        data: {
          type: "pulsara-preview-navigation",
          token,
          href: `${window.location.origin}/api/file-previews/${token}/resources/${path}`,
        },
      }),
    );
  navigate("entry", "learner/index.html");
  await waitFor(() =>
    expect(reader.open).toHaveBeenLastCalledWith(
      "file:///project/learner/index.html",
      "entry",
      "/project",
    ),
  );
  await waitFor(() => expect(reader.close).toHaveBeenCalledWith("entry"));
  await waitFor(() => {
    const shell = new DOMParser().parseFromString(document.querySelector('iframe')!.srcdoc, 'text/html');
    const policy = shell.querySelector<HTMLMetaElement>('meta[http-equiv="Content-Security-Policy"]')!.content;
    const sources = policy.split(';').map(rule => rule.trim().split(/\s+/)).find(([directive]) => directive === 'frame-src');
    expect(sources?.slice(1)).toEqual([new URL('/api/file-previews/child/resources/learner/index.html', location.origin).href]);
  });
  navigate("child", "learner/role_manuals/ACCESS-07.md");
  await screen.findByText("hello");
  expect(reader.open).toHaveBeenLastCalledWith(
    "file:///project/learner/role_manuals/ACCESS-07.md",
    "child",
    "/project",
  );
  expect(screen.getAllByRole("tab")).toHaveLength(1);
  expect(screen.getByRole("tab").textContent).toContain("ACCESS-07.md");
});

it("keeps new-navigation failures off history and retries historical failures in place", async () => {
  const reader = api();
  let broken = false;
  vi.mocked(reader.open).mockImplementation(async (path) => {
    const name = new URL(path, "file:///project/").pathname.split("/").pop()!;
    if (name === "missing.md" || (name === "a.md" && broken))
      throw new Error("FILE_NOT_FOUND");
    return { ...file(name), kind: "markdown" };
  });
  vi.mocked(reader.page).mockResolvedValue({
    mode: "text",
    text: "[乙](b.md) [缺失](missing.md)",
    cursor: 0,
    next_cursor: null,
  });
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody body="[甲](a.md)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "甲" }));
  fireEvent.click(await screen.findByRole("link", { name: "缺失" }));
  await screen.findByText("FILE_NOT_FOUND");
  expect(
    (screen.getByRole("button", { name: "后退" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  expect(screen.getByRole("tab").textContent).toContain("a.md");
  fireEvent.click(screen.getByRole("link", { name: "乙" }));
  await waitFor(() =>
    expect(screen.getByRole("tab").textContent).toContain("b.md"),
  );
  broken = true;
  fireEvent.click(screen.getByRole("button", { name: "后退" }));
  await screen.findByText("FILE_NOT_FOUND");
  expect(screen.getByRole("tab").textContent).toContain("a.md");
  expect(
    (screen.getByRole("button", { name: "前进" }) as HTMLButtonElement)
      .disabled,
  ).toBe(false);
  broken = false;
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  await screen.findByRole("link", { name: "乙" });
  expect(
    (screen.getByRole("button", { name: "后退" }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "前进" }));
  await waitFor(() =>
    expect(screen.getByRole("tab").textContent).toContain("b.md"),
  );
});

it("retries a file tab identity already in the workspace before preview IO", async () => {
  const reader = api();
  const get = vi.spyOn(crypto, 'getRandomValues');
  get.mockImplementationOnce(array => { (array as Uint8Array).fill(0); return array; });
  render(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}><MarkdownBody body="[甲](a.txt) [乙](b.txt)" onNotify={notify} /></FilePreviewProvider>);
  fireEvent.click(screen.getByRole('link', {name:'甲'}));
  await screen.findByText('hello');
  get.mockImplementationOnce(array => { (array as Uint8Array).fill(0); return array; });
  get.mockImplementationOnce(array => { (array as Uint8Array).fill(1); return array; });
  fireEvent.click(screen.getByRole('link', {name:'乙'}));
  await waitFor(() => expect(screen.getAllByRole('tab')).toHaveLength(2));
  expect(reader.open).toHaveBeenCalledTimes(2);
  expect(get).toHaveBeenCalledTimes(3);
  get.mockRestore();
});

it("deduplicates only current pages and allows explicit independent copies", async () => {
  const reader = api();
  render(
    <FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
      <MarkdownBody body="[甲](a.txt)" onNotify={notify} />
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "甲" }));
  await screen.findByText("hello");
  fireEvent.click(screen.getByRole("link", { name: "甲" }));
  await waitFor(() => expect(reader.open).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getAllByRole("tab")).toHaveLength(1));
  fireEvent.click(screen.getByRole("link", { name: "甲" }), { ctrlKey: true });
  await waitFor(() => expect(screen.getAllByRole("tab")).toHaveLength(2));
});

it("reopens the current child using the original root after a session round trip", async () => {
  const a = api(),
    b = api();
  vi.mocked(a.open).mockResolvedValue({
    ...file("index.html"),
    path: "/project/site/index.html",
    reading_root: "/project/site",
    kind: "markdown",
  });
  vi.mocked(a.page).mockResolvedValue({
    mode: "text",
    text: "[Child](nested/manual.md)",
    cursor: 0,
    next_cursor: null,
  });
  const contents = (
    <MarkdownBody body="[Entry](site/index.html)" onNotify={notify} />
  );
  const view = render(
    <FilePreviewProvider
      api={a}
      ownerKey="connection-a"
      sessionId="one"
      onNotify={notify}
    >
      {contents}
    </FilePreviewProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: "Entry" }));
  await screen.findByRole("link", { name: "Child" });
  vi.mocked(a.open).mockResolvedValue({
    ...file("manual.md"),
    path: "/project/site/nested/manual.md",
    reading_root: "/project/site",
    kind: "markdown",
  });
  fireEvent.click(screen.getByRole("link", { name: "Child" }));
  await waitFor(() =>
    expect(screen.getByRole("tab").textContent).toContain("manual.md"),
  );
  view.rerender(
    <FilePreviewProvider
      api={b}
      ownerKey="connection-b"
      sessionId="two"
      onNotify={notify}
    >
      {contents}
    </FilePreviewProvider>,
  );
  expect(screen.queryByRole("tab")).toBeNull();
  view.rerender(
    <FilePreviewProvider
      api={a}
      ownerKey="connection-a-new"
      sessionId="one"
      onNotify={notify}
    >
      {contents}
    </FilePreviewProvider>,
  );
  await waitFor(() =>
    expect(a.open).toHaveBeenLastCalledWith(
      "file:///project/site/nested/manual.md",
      undefined,
      "/project/site",
    ),
  );
  expect(screen.getAllByRole("tab")).toHaveLength(1);
});

it('preserves file URL fragments on a new view and a deduplicated view', async () => {
  // jsdom lacks CSS.escape; these fixture anchors contain only ASCII letters.
  vi.stubGlobal('CSS', { ...CSS, escape: (value: string) => value });
  const reader=api();
  vi.mocked(reader.open).mockResolvedValue({...file('anchor.md'),kind:'markdown'});
  vi.mocked(reader.page).mockResolvedValue({mode:'text',text:'# First\n\n# Second',cursor:0,next_cursor:null});
  const scrolled:string[]=[];
  const original=HTMLElement.prototype.scrollIntoView;
  HTMLElement.prototype.scrollIntoView=function(){scrolled.push(this.id);};
  try {
    render(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}><MarkdownBody body={'[first](file:///project/anchor.md#first) [second](file:///project/anchor.md#second)'} onNotify={notify}/></FilePreviewProvider>);
    fireEvent.click(screen.getByRole('link',{name:'first'}));
    await waitFor(()=>expect(scrolled).toContain('first'));
    fireEvent.click(screen.getByRole('link',{name:'second'}));
    await waitFor(()=>expect(scrolled).toContain('second'));
    expect(screen.getAllByRole('tab')).toHaveLength(1);expect(reader.close).toHaveBeenCalledOnce();
  } finally {HTMLElement.prototype.scrollIntoView=original;}
});

it.each([
  ['/Users/demo/网店经营数据/促销复盘看板.html', 'file:///Users/demo/%E7%BD%91%E5%BA%97%E7%BB%8F%E8%90%A5%E6%95%B0%E6%8D%AE/%E4%BF%83%E9%94%80%E5%A4%8D%E7%9B%98%E7%9C%8B%E6%9D%BF.html'],
  ['/tmp/%E5%9B%BE%20one.html#section', 'file:///tmp/%E5%9B%BE%20one.html#section'],
  ['/tmp/100%25.html', 'file:///tmp/100%25.html'],
])('opens Markdown URL %s without encoding it as a native path again', async (href, expected) => {
  vi.stubGlobal('CSS', {escape: (value: string) => value});
  const reader = api();
  render(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>
    <MarkdownBody body={`[看板](${href})`} onNotify={notify} />
  </FilePreviewProvider>);
  fireEvent.click(screen.getByRole('link', {name:'看板'}));
  await waitFor(() => expect(reader.open).toHaveBeenCalledWith(expected, undefined, undefined));
});

it.each(['ready', 'error'] as const)('settles the shared HTML loader on %s without replacing the preview frame', async (outcome) => {
  const reader = api();
  vi.mocked(reader.open).mockResolvedValue({...file('plot.html'), kind: 'html', document_url: '/api/file-previews/preview/resources/plot.html'});
  render(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}><MarkdownBody body="[图表](plot.html)" onNotify={notify}/></FilePreviewProvider>);
  fireEvent.click(screen.getByRole('link', {name:'图表'}));
  const loading = await screen.findByRole('status');
  const frame = document.querySelector('iframe[title="plot.html"]') as HTMLIFrameElement;
  expect(frame).toBeTruthy();
  act(() => window.dispatchEvent(new MessageEvent('message', {source: frame.contentWindow, data: {type: `pulsara-preview-${outcome}`}})));
  expect(loading.isConnected).toBe(false);
  expect(document.querySelector('iframe[title="plot.html"]')).toBe(frame);
  expect(screen.queryAllByRole('status')).toHaveLength(outcome === 'error' ? 1 : 0);
});

it.each(['load', 'error'] as const)('settles the shared image loader on %s', async (outcome) => {
  const reader = api();
  vi.mocked(reader.open).mockResolvedValue({...file('plot.png'), kind:'image'});
  render(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}><MarkdownBody body="[图片](plot.png)" onNotify={notify}/></FilePreviewProvider>);
  fireEvent.click(screen.getByRole('link', {name:'图片'}));
  const loading = await screen.findByRole('status');
  fireEvent[outcome](screen.getByRole('img', {name:'plot.png'}));
  expect(loading.isConnected).toBe(false);
  expect(screen.queryAllByRole('status')).toHaveLength(outcome === 'error' ? 1 : 0);
});

beforeEach(() => {
  vi.stubGlobal('IntersectionObserver', class {observe() {} disconnect() {}});
});

it('activates media once for an actual read and keeps later reads from reopening it', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
  const play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  const reader = api();
  vi.mocked(reader.open).mockImplementation(async path => ({...file(path.endsWith('.txt')?'notes.txt':'clip.mp4'),kind:path.endsWith('.txt')?'text':'video',modified_ns:'123'}));
  const span = {canonical_path:'/project/clip.mp4',file_mtime_ns:'123',from_seconds:10,to_seconds:20,attempt_id:'read-1'};
  const content = <MarkdownBody body="[文字](notes.txt)" onNotify={notify}/>;
  const view = render(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify} mediaRanges={[span]}>{content}</FilePreviewProvider>);
  expect(reader.open).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('link',{name:'文字'}));
  await screen.findByText('hello');
  view.rerender(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify} mediaRanges={[span]} mediaReadStarts={[span]}>{content}</FilePreviewProvider>);
  await screen.findByRole('tab',{name:'clip.mp4'});
  expect(screen.getByRole('tab',{name:'clip.mp4'}).getAttribute('aria-selected')).toBe('true');
  const video = view.container.querySelector('video')!;
  Object.defineProperty(video,'duration',{value:100,configurable:true});
  fireEvent.loadedMetadata(video);
  expect(screen.getByRole('button',{name:'定位用户预览到模型读取范围 00:10–00:20'})).toBeTruthy();
  expect(video.currentTime).toBe(0);
  expect(play).not.toHaveBeenCalled();
  expect(reader.action).toHaveBeenCalledWith('clip.mp4','activate');
  fireEvent.click(screen.getByRole('button',{name:'关闭 clip.mp4'}));
  const count = vi.mocked(reader.open).mock.calls.length;
  const next = {...span,from_seconds:30,to_seconds:40,attempt_id:'read-2'};
  view.rerender(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify} mediaRanges={[next]} mediaReadStarts={[next]}>{content}</FilePreviewProvider>);
  expect(screen.queryByRole('tab',{name:'clip.mp4'})).toBeNull();
  expect(reader.open).toHaveBeenCalledTimes(count);
  expect(screen.getByRole('tab',{name:'notes.txt'}).getAttribute('aria-selected')).toBe('true');
});

it('rejects changed media evidence before adopting or seeking the current player', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
  const reader = api();
  let serial = 0;
  vi.mocked(reader.open).mockImplementation(async () => ({...file('clip.mp4'),read_token:`media-${++serial}`,kind:'video',modified_ns:'123'}));
  function Evidence() {
    const media = useContext(FileMediaContext);
    return <><button onClick={() => media?.open('/project/clip.mp4',12,{modified_ns:'123',size:5})}>原证据</button>
      <button onClick={() => media?.open('/project/clip.mp4',90,{modified_ns:'122',size:5})}>过期证据</button></>;
  }
  const view = render(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}><Evidence/></FilePreviewProvider>);
  fireEvent.click(screen.getByRole('button',{name:'原证据'}));
  await screen.findByRole('tab',{name:'clip.mp4'});
  const video = view.container.querySelector('video')!;
  Object.defineProperty(video,'duration',{value:100,configurable:true});
  fireEvent.loadedMetadata(video);
  expect(video.currentTime).toBe(12);
  fireEvent.click(screen.getByRole('button',{name:'过期证据'}));
  await waitFor(() => expect(reader.close).toHaveBeenCalledWith('media-2'));
  expect(notify).toHaveBeenCalledWith('无法打开文件','媒体已变化，无法定位历史证据','warning');
  expect(screen.getAllByRole('tab')).toHaveLength(1);
  expect(view.container.querySelector('video')).toBe(video);
  expect(video.currentTime).toBe(12);
});

it('revokes a replacement prepared after a read start and allows a new version start to open', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
  const reader = api();
  vi.mocked(reader.open).mockImplementation(async path => path.endsWith('.txt') ? file('notes.txt') : {...file('clip.mp4'),read_token:'replacement',kind:'video',modified_ns:'2'});
  const first = {canonical_path:'/project/clip.mp4',file_mtime_ns:'1',from_seconds:0,to_seconds:1,attempt_id:'first'};
  const content = <MarkdownBody body="[文字](notes.txt)" onNotify={notify}/>;
  const view = render(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify}>{content}</FilePreviewProvider>);
  fireEvent.click(screen.getByRole('link',{name:'文字'}));
  await screen.findByText('hello');
  view.rerender(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify} mediaRanges={[first]} mediaReadStarts={[first]}>{content}</FilePreviewProvider>);
  await waitFor(() => expect(reader.close).toHaveBeenCalledWith('replacement'));
  expect(screen.queryByRole('tab',{name:'clip.mp4'})).toBeNull();
  expect(screen.getByRole('tab',{name:'notes.txt'}).getAttribute('aria-selected')).toBe('true');
  const fresh = {...first,file_mtime_ns:'2',attempt_id:'second'};
  view.rerender(<FilePreviewProvider api={reader} ownerKey="one" onNotify={notify} mediaRanges={[fresh]} mediaReadStarts={[fresh]}>{content}</FilePreviewProvider>);
  await screen.findByRole('tab',{name:'clip.mp4'});
  expect(screen.getByRole('tab',{name:'clip.mp4'}).getAttribute('aria-selected')).toBe('true');
});
