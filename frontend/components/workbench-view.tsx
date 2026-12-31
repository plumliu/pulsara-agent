import { isContextMenuKey, useContextMenu } from './context-menu';
import { PermissionNotice } from './system-permissions';
import type { ListMcpPrompts, PreviewMcpPrompt } from '../lib/mcp-prompts';
import { createPortal } from 'react-dom';
import { usePromptHover } from '../lib/prompt-hover';
import { useDesktopWorkspace } from './desktop-workspace';
import { workTitle, prepareSessionTarget, type SessionNavigation } from '../lib/agent-cell-api';
import { ProviderRetryStatus } from './provider-retry-status';
import { PresentationContext } from './presentation-provider';
import { parsePresentationTargets } from '../lib/presentation-targets';
import { PresentationResult } from './presentation-result';
import { desktopHost, writeClipboardText } from '../lib/desktop-host';

import { captureHistoryAnchor, collectHistoryResidence, restoreHistoryAnchor, waitForHistoryEntry, type HistoryReadingAnchor } from '../lib/history-dom';
import { ThreadFollowController } from '../lib/thread-follow-controller';
import { splitSkillReferences } from '../lib/skill-reference';

import { AgentInputAvatar, UserAvatar } from './user-avatar';

import { InteractionCardHeader } from './interaction-card-header';
import { CapabilityInteractionEditor } from './capability-interaction-editor';

import {
  ArrowDown,
  ArrowRight,
  ArrowUpRight,
  FileQuestion,
  ListChecks,
  CircleAlert,
  ArrowLeft,
  AlarmClock,
  Clock,
  Plus,
  FolderPlus,
  BookOpenText,
  Bot,
  BrainCircuit,
  Braces,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Square,
  Clock3,
  Copy,
  CornerDownRight,
  CornerDownLeft,
  FileDiff,
  FileText,
  FileSearch,
  Upload,
  GitFork,
  ListTodo,
  LoaderCircle,
  Minimize2,
  MoreHorizontal,
  PanelRight,
  Play,
  Pencil,
  Trash2,
  RotateCcw,
  ArrowUp,
  ShieldCheck,
  Settings,
  Sparkles,
  TerminalSquare,
  TriangleAlert,
  WandSparkles,
  Zap,
} from 'lucide-react';
import {
  Fragment,
  memo,
  startTransition,
  type ReactNode,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useImperativeHandle,
  useMemo,
  useLayoutEffect,
  useRef,
  useState,
  useId,
  useSyncExternalStore,
  type Ref,
} from 'react';
import { TurnInterruptionHistoryNotice } from './turn-interruption-notice';
import { WorkspaceRecoveryDock } from './workspace-recovery-dock';
import type { TurnInterruptionNotice } from '../lib/runtime-adapter';
import { compareSequence } from '../lib/runtime-adapter';
import { ContextUsageIndicator } from './context-usage-indicator';
import type {
  ContextUsagePreview,
  ContextCompactionBoundary,
  ProtocolCanonicalControl,
  ModelCallBindingPayload,
  ModelConfigurationSummary,
  ReasoningSelectionPayload,
  RuntimeInteractionContent,
  RuntimeInteractionResolution,
  RuntimeInteractionSummary,
  QueuedPrompt,
  QueuedPromptAction,
  LocalPromptSubmission,
  ToolOutputPage,
  CanonicalPromptImagePart,
  EditablePromptContent,
} from '../lib/runtime-adapter';
import type { Message, PermissionMode, ReasoningBlock, RuntimeStatus, SessionSummary, SkillCapability, TodoRun, ToolTrace, Workspace } from '../lib/pulsara-types';
import { permissionLabels, permissionModeOrder, messageSourceEntryId, messageViewKey } from '../lib/pulsara-types';
import { MarkdownBody, MarkdownInline, type MarkdownNotify } from './markdown-body';
import { AnnotationBody, AnnotationReader, ResponseAnnotations, selectionContainsPoint } from './response-annotations';
import { PromptComposer } from './prompt-composer';
import { PromptContentView } from './prompt-content-view';
import { MediaEvidenceIndex } from './media-evidence-index';
import { SessionCanvasTitleActions, SessionCanvasTitleIdentity, useSessionCanvasWindow } from './session-canvas';
import { ToolBusinessContent } from './tool-business-content';
import { WelcomeTypewriter } from './welcome-typewriter';
import { AnimatedDisclosure } from './animated-disclosure';
import { AnimatedPromptQueue, PROMPT_QUEUE_TRANSITION_MS, queuePreviewCapacity } from './animated-prompt-queue';
import { builtinToolSummary } from '../lib/builtin-tool-summary';
import { ToolResultDisplayContext, isUserFacingToolResult, toolResultCanExpand, toolResultDiagnosticText } from '../lib/tool-result-display';
import { PromptDraftStore, type PromptDraftSnapshot } from '../lib/prompt-draft';
import { useWorkbenchFileDrop } from '../lib/workbench-file-drop';
import { promptContentTextProjection } from '../lib/prompt-content';

export interface WorkbenchHistory {
  readingOwner?: object;
  atLatest?: boolean;
  hasOlder: boolean;
  loading: boolean;
  error?: string;
  compactions?: Array<{ eventId: string; adoptedAfterEntrySequence: number; displayBeforeEntryId?: string; displayAfterEntryId?: string }>;
  windows: Array<{
    id: string; firstEntryId?: string; lastEntryId?: string; entryIds?: string[];
    hasOlder: boolean; hasNewer: boolean; loading: boolean; boundaryDirection?: 'older' | 'newer'; error?: string; contextError?: string;
    contextState?: 'loading' | 'ready' | 'error';
  }>;
}

interface LocatedEntry { sessionId: string; entryId: string; revealProcess?: boolean }

function QueueActionButton({ icon: Icon, label, tooltip, onClick, deleteQueueId, busy = false }: {
  icon: typeof Copy;
  label: string;
  tooltip: string;
  onClick: () => void;
  deleteQueueId?: string;
  busy?: boolean;
}) {
  const { trigger, details, position, show, hide, dismiss } = usePromptHover(180);
  const [placement, setPlacement] = useState(position);
  if (position && position !== placement) setPlacement(position);
  const id = useId();
  if (busy) return <span className="composer-queue__action-busy" role="status" aria-label={`${label}处理中`}>
    <LoaderCircle size={13} className="is-spinning" aria-hidden="true" />
  </span>;
  return <>
    <button ref={trigger} type="button" aria-label={label} aria-describedby={position ? id : undefined}
      data-delete-queue={deleteQueueId}
      onMouseEnter={show} onMouseLeave={hide} onFocus={show} onBlur={hide}
      onClick={() => { dismiss(); onClick(); }}><Icon size={13} aria-hidden="true" /></button>
    {placement && createPortal(<span ref={details} id={id} role="tooltip" className="queue-action-tooltip"
      data-open={Boolean(position)} data-side={placement.above ? 'above' : 'below'} aria-hidden={!position} inert={!position}
      style={{ left: placement.left, top: placement.top, translate: placement.above ? '0 calc(-100% - 6px)' : '0 6px' }}
      >{tooltip}</span>, document.body)}
  </>;
}

interface ComposerChoices {
  permission: boolean;
  plan: boolean;
}

interface AcceptedDraftView {
  sessionId: string;
  accept(snapshot: PromptDraftSnapshot, choices: ComposerChoices, followSend: boolean): void;
}

// An unknown command can outlive its submitting render and connection. Keep
// only its exact draft capability and the slot for the currently mounted view.
function draftAcceptance(
  store: PromptDraftStore, sessionId: string, snapshot: PromptDraftSnapshot,
  view: {current: AcceptedDraftView | undefined}, choices: ComposerChoices, followIdleSend: boolean,
): (followSend: boolean) => void {
  return followSend => {
    if (view.current?.sessionId === sessionId) view.current.accept(snapshot, choices, followSend && followIdleSend);
    else store.clearIfSnapshot(sessionId, snapshot);
  };
}

export interface WorkbenchReadingPosition {
  capture(): HistoryReadingAnchor | undefined;
  restore(anchor: HistoryReadingAnchor): void;
}

interface WorkbenchViewProps {
  history?: WorkbenchHistory;
  readingPositionRef?: Ref<WorkbenchReadingPosition>;
  retainedHistory?: { error?: string; retry?: () => void };
  onLoadHistory?: (windowId?: string, direction?: 'older' | 'newer') => Promise<void>;
  onHydrateEntries?: (entryIds: string[], includeReasoning?: boolean) => Promise<void>;
  onReadLatestHistory?: (signal: AbortSignal) => Promise<void>;
  onReadProcessEnd?: (entryId: string, signal: AbortSignal) => Promise<void>;
  onReadProcessPrompt?: (finalEntryId: string, signal: AbortSignal) => Promise<Message | undefined>;
  onRetainHistory?: (interest: import('../lib/runtime-adapter').HistoryResidence) => void;
  onLocateAnnotation?: (entryId: string, signal: AbortSignal) => Promise<void>;
  onCompletePaths?: import('../lib/file-reference').CompleteWorkspacePaths;
  onListMcpPrompts?: ListMcpPrompts;
  onPreviewMcpPrompt?: PreviewMcpPrompt;
  workspace: Workspace;
  session: SessionSummary;
  messages: Message[];
  interruptionNotices?: TurnInterruptionNotice[];
  contextCompaction?: ContextCompactionBoundary;
  contextCompactionInProgress?: boolean;
  initialContextBase?: ProtocolCanonicalControl['initial_context_base'];
  onFork: (entryId: string) => Promise<void>;
  todo?: TodoRun;
  activePlanMode: boolean;
  providerRetry?: import('../lib/runtime-adapter').ProviderRetry | null;
  isRunning: boolean;
  activeTurnId?: string;
  manualCompactionCommandId?: string;
  inspectorOpen: boolean;
  queuedCount: number;
  queuedPrompts: QueuedPrompt[];
  steerNextCursor?: string | null;
  steerLoading?: boolean;
  steerReadError?: string;
  onLoadMoreSteers?: () => void;
  localSubmissions: LocalPromptSubmission[];
  queueActions: QueuedPromptAction[];
  onQueueAction: (item: QueuedPrompt, kind: QueuedPromptAction['kind']) => Promise<void>;
  onQueueActionHandled: (commandId: string) => void;
  runtimeStatus: RuntimeStatus;
  runtimeError?: string;
  runtimeErrorDetails?: string;
  runtimeRecoveryBlocked?: boolean;
  modelConfigurations: ModelConfigurationSummary[];
  modelCatalogLoading?: boolean;
  modelCallBinding?: ModelCallBindingPayload | null;
  suggestion?: string;
  onReadContextUsage?: (signal: AbortSignal) => Promise<ContextUsagePreview>;
  contextUsageRevision?: number | string;
  interaction?: RuntimeInteractionSummary;
  toolDecisionPending?: boolean;
  canControl: boolean;
  historyOnly?: boolean;
  runtimeClosing?: boolean;
  runtimeCloseFailed?: boolean;
  isObserver: boolean;
  workspaceAvailability?: import('../lib/runtime-adapter').WorkspaceAvailability;
  workspaceRecoveryBusy?: boolean;
  workspaceRecoveryError?: string;
  onRestoreWorkspace?: () => Promise<void>;
  onRecheckWorkspace?: () => Promise<void>;
  permission: PermissionMode;
  skills: SkillCapability[];
  onReconnect: () => void;
  onTakeControl: () => void;
  onToggleInspector: () => void;
  onOpenModelSettings: () => void;
  onModelCallBindingChange: (binding: ModelCallBindingPayload) => Promise<void>;
  onSend: (
    content: EditablePromptContent,
    permission: PermissionMode,
    requestPlan: boolean,
    onAccepted: (followSend: boolean) => void,
  ) => Promise<void>;
  onStop: () => void;
  stopControl?: { busy: boolean; message: string; onRetry?: () => void; onDismiss: () => void };
  onCompact: () => Promise<void>;
  onRenameSession: () => void;
  onOpenScheduledTask?: () => void;
  onReopenRuntime: () => void;
  onCloseSession?: () => void;
  runtimeReopenBusy: boolean;
  onReadInteraction: (
    interaction: RuntimeInteractionSummary,
  ) => Promise<RuntimeInteractionContent>;
  onResolveInteraction: (
    interaction: RuntimeInteractionSummary,
    resolution: RuntimeInteractionResolution,
  ) => Promise<boolean>;
  outputOwnerKey: string;
  onReadToolOutput: (resultEntryId: string, position: ToolOutputPage['position']) => Promise<ToolOutputPage>;
  onReadPromptImage: (image: CanonicalPromptImagePart) => Promise<Uint8Array>;
  onReadVisualization?: import("./inline-visualization").ReadVisualization;
  onReadVisualizationThumbnail?: import("./inline-visualization").ReadVisualizationThumbnail;
  promptDraftStore: PromptDraftStore;
  onNotify: MarkdownNotify;
  onPermissionChange: (permission: PermissionMode) => void;
}

const traceIcons: Record<ToolTrace['kind'], typeof TerminalSquare> = {
  terminal: TerminalSquare,
  read: FileSearch,
  edit: FileDiff,
  search: FileSearch,
  tool: Braces,
  mcp: Zap,
};

type JsonObject = Record<string, unknown>;

function parseJsonObject(value?: string): JsonObject | undefined {
  if (!value) return undefined;
  try {
    const parsed = JSON.parse(value) as unknown;
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? parsed as JsonObject
      : undefined;
  } catch {
    return undefined;
  }
}


function objectField(value: JsonObject | undefined, key: string): JsonObject | undefined {
  const field = value?.[key];
  return field && typeof field === 'object' && !Array.isArray(field)
    ? field as JsonObject
    : undefined;
}

function stringValue(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function normalizedSkillDocumentPath(value: string): string {
  return value.replaceAll('\\', '/').replace(/\/+$/u, '');
}

function traceSkill(trace: ToolTrace, skills: SkillCapability[]): SkillCapability | undefined {
  if (trace.toolName !== 'read_file') return undefined;
  const requested = stringValue(objectField(parseJsonObject(trace.argumentsJson), 'target')?.path);
  const normalized = normalizedSkillDocumentPath(requested);
  if (!normalized || normalized.split('/').at(-1) !== 'SKILL.md') return undefined;
  return skills.find((skill) => (
    skill.enabled
    && skill.effective
    && [skill.path, skill.skillPath]
      .filter(Boolean)
      .map(normalizedSkillDocumentPath)
      .includes(normalized)
  ));
}

function TraceSummary({ icon, title, purpose, subtitle, state, status, action }: {
  icon: ReactNode; title: string; purpose?: string; subtitle: string;
  state?: ReactNode; status: string; action?: ReactNode;
}) {
  return <>
    {icon}
    <span className="trace-summary-copy">
      <span className="trace-summary-title"><strong>{title}</strong>{purpose && <span className="trace-purpose">{purpose}</span>}</span>
      <small>{subtitle}</small>
    </span>
    <span className={`trace-state trace-state--${status}`}>{state}</span>
    {action}
  </>;
}

function TraceCard({
  trace,
  disclosureOwnerId,
  skills,
  outputOwnerKey,
  onReadToolOutput,
  onReadPromptImage,
  onNotify,
}: {
  trace: ToolTrace;
  disclosureOwnerId: string;
  skills: SkillCapability[];
  outputOwnerKey: string;
  onReadToolOutput: WorkbenchViewProps['onReadToolOutput'];
  onReadPromptImage: WorkbenchViewProps['onReadPromptImage'];
  onNotify: MarkdownNotify;
}) {
  const copyOutput = (text: string) => {
    void writeClipboardText(text).catch(() => onNotify('无法复制输出', '系统剪贴板暂时不可用，请重试', 'warning'));
  };
  const { showBuiltinToolResults } = useContext(ToolResultDisplayContext);
  const [expanded, setExpanded] = useHistoryDisclosure(JSON.stringify(['trace', disclosureOwnerId, trace.id]));
  const [outputPage, setOutputPage] = useState<ToolOutputPage>();
  const [outputBusy, setOutputBusy] = useState(false);
  const [outputError, setOutputError] = useState('');
  const outputRequestRevision = useRef(0);
  const outputOwnerKeyRef = useRef(outputOwnerKey);
  const outputResultEntryIdRef = useRef(trace.resultEntryId);
  const terminalOutputRef = useRef<HTMLPreElement>(null);
  const terminalFollowTailRef = useRef(true);
  useEffect(() => {
    outputRequestRevision.current += 1;
    return () => { outputRequestRevision.current += 1; };
  }, []);
  useLayoutEffect(() => {
    outputOwnerKeyRef.current = outputOwnerKey;
    outputResultEntryIdRef.current = trace.resultEntryId;
    outputRequestRevision.current += 1;
    setOutputPage(undefined);
    setOutputBusy(false);
    setOutputError('');
  }, [outputOwnerKey, trace.resultEntryId]);
  const Icon = traceIcons[trace.kind];
  const skill = traceSkill(trace, skills);
  const builtinSummary = builtinToolSummary(trace);
  const purpose = skill ? `使用 ${skill.name} 技能` : builtinSummary?.title ?? trace.title;
  const showPurposeAsTitle = Boolean(builtinSummary);
  const subtitle = builtinSummary?.subtitle ?? trace.subtitle;
  const showTargets = useContext(PresentationContext);
  const sourceWorkspace = useDesktopWorkspace();
  const openSource = useInputNavigation(onNotify);
  const cellSource = trace.toolName === 'exec_cell' && trace.attemptId && sourceWorkspace
    ? { kind: 'cell' as const, rootSessionId: sourceWorkspace.sessionId, sourceExecAttemptId: trace.attemptId }
    : undefined;
  const presentation = trace.toolName === 'open_in_pulsara'
    ? parsePresentationTargets(trace.resultFacts?.presentation_targets) : undefined;
  const terminalTool = trace.toolName === 'exec_process' || trace.toolName === 'manage_process';
  const businessText = trace.businessValue?.content.filter(part=>part.type === 'text').map(part=>part.value).join('');
  const terminalOutput = terminalTool ? businessText ?? trace.resultText ?? (trace.status === 'running' ? '' : undefined) : undefined;
  const hasTerminalOutput = terminalOutput !== undefined;
  const terminalYieldedToBackground = Boolean(
    trace.toolName === 'exec_process'
    && trace.status === 'completed'
    && trace.businessValue?.meta.process_status === 'RUNNING',
  );
  useLayoutEffect(() => {
    if (!expanded || trace.status !== 'running' || !terminalFollowTailRef.current) return;
    const output = terminalOutputRef.current;
    if (output) output.scrollTop = output.scrollHeight;
  }, [expanded, terminalOutput, trace.status]);
  const userFacing = isUserFacingToolResult(trace);
  const diagnosticText = !userFacing || trace.toolName === 'exec_cell' ? toolResultDiagnosticText(trace) : undefined;
  const diffText = trace.toolName === 'edit_file' && trace.status === 'completed' ? businessText ?? trace.resultText ?? '' : '';
  const hasRawResult = !trace.businessValue && !terminalTool && !diffText
    && Object.prototype.hasOwnProperty.call(trace, 'resultText');
  const canReadOutput = Boolean(!trace.businessValue && trace.resultEntryId && trace.outputBody?.available);
  const outputUnavailable = Boolean(trace.outputBody?.omitted && !trace.outputBody.available);
  const hasMediaEvidence = ['read_video_frames', 'read_transcript'].includes(trace.toolName ?? '')
    && Boolean(trace.resultText || trace.resultContent);
  const expandable = toolResultCanExpand(trace, showBuiltinToolResults) && Boolean(
    trace.programCalls?.length || presentation || trace.command || diffText
    || hasTerminalOutput || hasRawResult || trace.resultContent || trace.businessValue
    || canReadOutput || outputUnavailable || hasMediaEvidence
  );
  const outputAtEnd = Boolean(outputPage && !outputPage.next);
  const outputIsSinglePage = Boolean(
    outputAtEnd
    && outputPage?.position.line === 1
    && outputPage.position.charOffset === 0,
  );
  const closeOutputPage = () => {
    outputRequestRevision.current += 1;
    setOutputPage(undefined);
    setOutputBusy(false);
    setOutputError('');
  };
  const readOutputPage = (position: ToolOutputPage['position']) => {
    const expectedOwnerKey = outputOwnerKey;
    const expectedResultEntryId = trace.resultEntryId!;
    const requestRevision = ++outputRequestRevision.current;
    setOutputBusy(true);
    setOutputError('');
    void onReadToolOutput(expectedResultEntryId, position).then(
      (page) => {
        if (
          requestRevision !== outputRequestRevision.current
          || outputOwnerKeyRef.current !== expectedOwnerKey
          || outputResultEntryIdRef.current !== expectedResultEntryId
        ) return;
        setOutputPage(page);
      },
      () => {
        if (
          requestRevision !== outputRequestRevision.current
          || outputOwnerKeyRef.current !== expectedOwnerKey
          || outputResultEntryIdRef.current !== expectedResultEntryId
        ) return;
        setOutputError('完整输出暂时无法读取。');
      },
    ).finally(() => {
      if (
        requestRevision === outputRequestRevision.current
        && outputOwnerKeyRef.current === expectedOwnerKey
        && outputResultEntryIdRef.current === expectedResultEntryId
      ) setOutputBusy(false);
    });
  };
  const summary = <TraceSummary
    icon={<span className={`trace-icon trace-icon--${trace.kind}`}><Icon size={14} /></span>}
    title={showPurposeAsTitle ? purpose : trace.toolName ?? trace.title}
    purpose={!showPurposeAsTitle && trace.toolName && purpose !== trace.toolName ? purpose : undefined}
    subtitle={subtitle} status={trace.status}
    state={trace.status === 'running' ? `进行中 · ${trace.duration ?? ''}` : trace.duration ?? (builtinSummary ? undefined : trace.meta)}
    action={cellSource ? <ArrowUpRight size={13} /> : expandable && <ChevronRight className="trace-chevron" size={13} />} />;
  const toggleResult = () => {
    if (expanded) closeOutputPage();
    else terminalFollowTailRef.current = true;
    setExpanded(value => !value);
  };
  const disclosureKey = JSON.stringify(['trace', disclosureOwnerId, trace.id]);

  return (
    <div className={`trace-node trace-node--${trace.status}`}>
      <span className="trace-node__dot" />
      <article data-result-entry={trace.resultEntryId} className={`trace-card${expandable && expanded ? ' is-expanded' : ''}`}>
        {cellSource ? (
          <div className="trace-card__heading">
            <button type="button" className="trace-card__summary" aria-label="查看运行脚本"
              onClick={() => void openSource(cellSource)}>{summary}</button>
            {expandable && <button type="button" className="trace-card__result-toggle"
              data-thread-disclosure="" data-disclosure-key={disclosureKey}
              aria-expanded={expanded} aria-label={`${expanded ? '收起' : '展开'}工具详情：${trace.toolName}`}
              onClick={toggleResult}><ChevronRight className="trace-chevron" size={13} /></button>}
          </div>
        ) : expandable ? (
          <button
            data-thread-disclosure="" data-disclosure-key={disclosureKey} className="trace-card__summary"
            onClick={toggleResult}
            aria-expanded={expanded}
            aria-label={`${expanded ? '收起' : '展开'}工具详情：${trace.toolName ?? trace.title}`}
          >{summary}</button>
        ) : <div className="trace-card__summary">{summary}</div>}
        {expandable && <AnimatedDisclosure unmountOnClose open={expanded} className="trace-card__disclosure">
          {trace.programCalls?.map(call => <TraceCard key={call.id} trace={call} disclosureOwnerId={disclosureOwnerId}
            skills={skills} outputOwnerKey={outputOwnerKey}
            onReadToolOutput={onReadToolOutput} onReadPromptImage={onReadPromptImage} onNotify={onNotify} />)}
          {presentation && <PresentationResult result={presentation} onOpen={showTargets} />}
          {!trace.businessValue && <MediaEvidenceIndex trace={trace} />}
          {diagnosticText ? <section className="tool-result-raw tool-result-images" aria-label="工具执行说明"><pre>{diagnosticText}</pre></section>
            : trace.toolName === 'exec_cell' && userFacing && !trace.businessValue?.content.length ? null
            : trace.businessValue && !terminalTool && !diffText ? <ToolBusinessContent value={trace.businessValue} toolName={trace.toolName} onCopy={copyOutput} inspectFields={!userFacing} onNotify={onNotify}/> : trace.resultContent ? (
            <section className="tool-result-images" aria-label="工具读取的图片">
              <PromptContentView
                content={trace.resultContent}
                variant="tool"
                onReadImage={onReadPromptImage}
              />
            </section>
          ) : (
            (!presentation || hasRawResult || canReadOutput) && <div className="terminal-output">
            {trace.command && <div className="terminal-command"><span>$</span> {trace.command}</div>}
            {hasTerminalOutput && (
              <section className="terminal-stream" aria-label="命令输出">
                <header>
                  <strong>输出</strong>
                  <button type="button" aria-label="复制命令输出" onClick={() => copyOutput(terminalOutput)}><Copy size={12} /></button>
                </header>
                <pre
                  ref={terminalOutputRef}
                  className="tool-output-scroll"
                  onScroll={(event) => {
                    const output = event.currentTarget;
                    terminalFollowTailRef.current = output.scrollHeight
                      - output.scrollTop - output.clientHeight <= 8;
                  }}
                >
                  {terminalOutput === '' ? <span className="empty-result">（暂无输出）</span> : terminalOutput}
                  {trace.status === 'running' && <span className="terminal-cursor" aria-label="命令仍在执行" />}
                </pre>
                {terminalYieldedToBackground && (
                  <p className="terminal-stream__backgrounded"><em>已转到后台运行</em></p>
                )}
              </section>
            )}
            {diffText
              ? <>{trace.outputBody?.omitted && <p className="tool-output-page__notice">差异节选</p>}
                <section className="terminal-stream"><header><strong>文件差异</strong>
                  <button type="button" aria-label="复制文件差异" onClick={()=>copyOutput(diffText)}><Copy size={12}/></button>
                </header><pre className="tool-result-diff tool-output-scroll" aria-label="文件差异">{diffText}</pre></section></>
              : trace.toolName !== 'exec_process' && trace.resultSummary
                && <div className="tool-result-summary">{trace.resultSummary}</div>}
            {hasRawResult && (
              <section className="tool-result-raw" aria-label="工具展示结果">
                <header>
                  <strong>本次展示</strong>
                  <button type="button" aria-label="复制工具展示结果" onClick={() => copyOutput(trace.resultText ?? '')}><Copy size={12} /></button>
                </header>
                <pre className="tool-output-scroll">{trace.resultText === '' ? <span className="empty-result">（空字符串）</span> : trace.resultText}</pre>
              </section>
            )}
            {outputUnavailable && (
              <p className="tool-output-page__notice" role="status">
                <TriangleAlert size={12} />
                {trace.outputBody?.unavailabilityReason === 'BODY_TOO_LARGE'
                  ? '输出过大，未完整保存。'
                  : trace.outputBody?.unavailabilityReason === 'BODY_PUBLICATION_UNCONFIRMED'
                    ? '完整输出的保存状态未确认。'
                    : '完整输出暂时无法读取。'}
              </p>
            )}
            {canReadOutput && trace.resultEntryId && (
              <section className={`tool-output-page${outputPage ? ' is-open' : ''}`} aria-label="完整工具输出">
                {trace.outputBody?.sourceCoverage === 'RETAINED_SNAPSHOT' && (
                  <p className="tool-output-page__notice"><TriangleAlert size={12} />仅保留快照；页码相对于保留内容。</p>
                )}
                {outputPage ? (
                  <>
                    <header className="tool-output-page__header">
                      <div className="tool-output-page__title">
                        <span className="tool-output-page__icon"><BookOpenText size={13} /></span>
                        <strong>完整输出</strong>
                        <span className="tool-output-page__range">
                          第 {outputPage.position.line} 行{outputPage.position.charOffset ? ` · 字符 ${outputPage.position.charOffset + 1}` : ''}
                        </span>
                      </div>
                      <div className="tool-output-page__actions">
                        <button
                          type="button"
                          className="tool-output-page__icon-button"
                          aria-label="复制当前工具输出页"
                          title="复制当前页"
                          onClick={() => copyOutput(outputPage.text)}
                        ><Copy size={13} /></button>
                        <button
                          type="button"
                          className="tool-output-page__icon-button"
                          disabled={outputBusy}
                          aria-label="收起完整输出"
                          title="收起完整输出"
                          onClick={closeOutputPage}
                        ><ChevronUp size={14} /></button>
                      </div>
                    </header>
                    <pre className="tool-output-scroll">{outputPage.text}</pre>
                    <footer className="tool-output-page__footer">
                      <span className="tool-output-page__coverage">
                        <i />{trace.outputBody?.sourceCoverage === 'RETAINED_SNAPSHOT' ? '保留快照' : '完整保留'}
                      </span>
                      {outputAtEnd ? (
                        <span
                          className="tool-output-page__complete"
                          role="status"
                          aria-label="完整输出读取状态"
                          title={outputIsSinglePage ? '完整输出只有这一页' : '已读取到完整输出末页'}
                        ><Check size={12} />已到末页</span>
                      ) : (
                        <button
                          type="button"
                          className="tool-output-page__next"
                          disabled={outputBusy}
                          aria-label={outputBusy ? '正在读取完整输出' : '读取下一页'}
                          onClick={() => {
                            if (outputPage.next !== undefined) {
                              void readOutputPage(outputPage.next);
                            }
                          }}
                        >{outputBusy ? <LoaderCircle className="is-spinning" size={13} /> : <ArrowDown size={13} />}{outputBusy ? '正在读取…' : '继续读取'}</button>
                      )}
                    </footer>
                  </>
                ) : (
                  <button
                    type="button"
                    className="tool-output__trigger"
                    disabled={outputBusy}
                    aria-label={outputBusy ? '正在读取完整输出' : outputError ? '重新读取完整输出' : '查看完整输出'}
                    onClick={() => readOutputPage({ line: 1, charOffset: 0 })}
                  >
                    <span className="tool-output__trigger-icon">
                      {outputBusy ? <LoaderCircle className="is-spinning" size={13} /> : <BookOpenText size={13} />}
                    </span>
                    <span className="tool-output__trigger-copy">
                      <strong>{outputBusy ? '正在读取…' : outputError ? '重新读取完整输出' : '查看完整输出'}</strong>
                      <small>{outputError || '按需加载保留的工具结果'}</small>
                    </span>
                    <ChevronRight size={13} />
                  </button>
                )}
              </section>
            )}
            </div>
          )}
        </AnimatedDisclosure>}
      </article>
    </div>
  );
}

function TodoDock({
  todo,
  interactionOpen,
  onLayoutChange,
}: {
  todo?: TodoRun;
  interactionOpen: boolean;
  onLayoutChange: () => void;
}) {
  const { focused } = useSessionCanvasWindow();
  const [open, setOpen] = useState(true);
  const todoListId = useId();
  const containerRef = useRef<HTMLDivElement>(null);
  const popoverRef = useRef<HTMLElement>(null);
  const items = todo?.items ?? [];
  const completed = items.filter((item) => item.status === 'completed').length;
  const activeIndex = items.findIndex((item) => item.status === 'in-progress');
  const pendingIndex = items.findIndex((item) => item.status === 'pending');
  const currentStep = activeIndex >= 0
    ? activeIndex + 1
    : pendingIndex >= 0
      ? pendingIndex + 1
      : items.length;
  const expanded = open && !interactionOpen;

  useEffect(() => {
    if (!expanded || !focused) return undefined;
    const closeOnOutsidePointer = (event: PointerEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.isComposing && !event.defaultPrevented) setOpen(false);
    };
    document.addEventListener('pointerdown', closeOnOutsidePointer);
    document.addEventListener('keydown', closeOnEscape);
    return () => {
      document.removeEventListener('pointerdown', closeOnOutsidePointer);
      document.removeEventListener('keydown', closeOnEscape);
    };
  }, [expanded, focused]);

  useEffect(() => {
    let frame = window.requestAnimationFrame(onLayoutChange);
    if (typeof ResizeObserver === 'undefined') {
      return () => window.cancelAnimationFrame(frame);
    }
    const observer = new ResizeObserver(() => {
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(onLayoutChange);
    });
    if (containerRef.current) observer.observe(containerRef.current);
    if (popoverRef.current) observer.observe(popoverRef.current);
    return () => {
      observer.disconnect();
      window.cancelAnimationFrame(frame);
    };
  }, [expanded, items.length, onLayoutChange]);

  if (!todo || items.length === 0) return null;

  return (
    <div className={`todo-dock${expanded ? ' is-open' : ''}`} ref={containerRef}>
      {expanded && (
        <section
          ref={popoverRef}
          className="todo-dock__popover"
          id={todoListId}
          aria-label="TODO清单"
          aria-live="polite"
          onAnimationEnd={onLayoutChange}
        >
          <header className="todo-dock__header">
            <span><ListTodo size={14} /><strong>TODO清单</strong></span>
            <small>{completed} / {items.length} 已完成</small>
          </header>
          <div className="todo-dock__progress" aria-hidden="true">
            <span style={{ width: `${(completed / items.length) * 100}%` }} />
          </div>
          <ol>
            {items.map((item) => (
              <li className={`todo-dock__item todo-dock__item--${item.status}`} key={item.ordinal}>
                <span className="todo-dock__marker" aria-hidden="true">
                  {item.status === 'completed' ? <Check size={10} /> : null}
                </span>
                <span>{item.label}</span>
                {item.status === 'in-progress' && <small>正在进行</small>}
              </li>
            ))}
          </ol>
        </section>
      )}
      <button
        className="todo-dock__trigger"
        type="button"
        onClick={() => setOpen((value) => !value)}
        disabled={interactionOpen}
        aria-expanded={expanded}
        aria-controls={todoListId}
        aria-label={expanded ? '收起TODO清单' : '展开TODO清单'}
        title={interactionOpen ? '完成当前确认后可查看清单' : undefined}
      >
        <span className={`todo-dock__trigger-state${completed === items.length ? ' is-complete' : ''}`}>
          {completed === items.length ? <Check size={10} /> : null}
        </span>
        <span>{completed === items.length ? `${items.length} / ${items.length} 步已完成` : `第 ${currentStep} / ${items.length} 步`}</span>
        <ChevronDown size={12} />
      </button>
    </div>
  );
}

function reasoningPreview(body: string, running: boolean): string {
  if (running) {
    const text = body.trimEnd();
    return text.slice(text.lastIndexOf('\n') + 1).trimStart();
  }
  const text = body.trimStart();
  const end = text.indexOf('\n');
  return (end < 0 ? text : text.slice(0, end)).trimEnd();
}

function ReasoningRow({ block, ownerId, onNotify }: { block: ReasoningBlock; ownerId: string; onNotify: MarkdownNotify }) {
  const [expanded, setExpanded] = useHistoryDisclosure(JSON.stringify(['reasoning', ownerId, block.id]));
  const title = block.kind === 'summary' ? '思考摘要' : '思考';
  const running = Boolean(block.active);
  return (
    <section className={`reasoning-row${expanded ? ' is-expanded' : ''}`}>
      <button
        data-thread-disclosure="" data-disclosure-key={JSON.stringify(['reasoning', ownerId, block.id])} className="reasoning-row__summary"
        onClick={() => setExpanded((value) => !value)}
        aria-expanded={expanded}
        aria-label={`${expanded ? '收起' : '展开'}${title}`}
      >
        <span className="reasoning-row__icon"><Sparkles size={11} /></span>
        <span className="reasoning-row__copy">
          <strong>{title}</strong>
          {!expanded && <small><MarkdownInline body={reasoningPreview(block.body, running)} onNotify={onNotify} /></small>}
        </span>
        {running && <span className="reasoning-row__live"><i />思考中</span>}
        <ChevronRight className="reasoning-row__chevron" size={13} />
      </button>
      <AnimatedDisclosure unmountOnClose open={expanded} className="reasoning-row__disclosure">
        <div className="reasoning-row__body assistant-markdown"><MarkdownBody body={block.body} onNotify={onNotify} streaming={running} /></div>
      </AnimatedDisclosure>
    </section>
  );
}

function ReasoningDisclosure({
  blocks,
  ownerId,
  onNotify,
  nested = false,
}: {
  blocks: ReasoningBlock[];
  ownerId: string;
  onNotify: MarkdownNotify;
  nested?: boolean;
}) {
  return (
    <div className={`reasoning-disclosure${nested ? ' reasoning-disclosure--nested' : ''}`}>
      {blocks.map((block) => <ReasoningRow key={block.id} block={block} ownerId={ownerId} onNotify={onNotify} />)}
    </div>
  );
}

const unavailablePromptImage = async (): Promise<Uint8Array> => {
  throw new Error('这张图片当前无法读取。');
};

const unavailableVisualization = async (): Promise<string> => {
  throw new Error('Visualization content reader is unavailable');
};

function inputLabel(item: { inputOrigin?: string; scheduledInput?: Message['scheduledInput']; cellOutput?: Message['cellOutput']; sourceKind?: string; sourceSessionId?: string; sourceExecAttemptId?: string }) {
  if (item.inputOrigin === 'CELL_OUTPUT') return '脚本输出';
  if (item.inputOrigin === 'SCHEDULED_TASK') return '定时任务';
  if (item.inputOrigin === 'AGENT_MATERIAL') return '任务材料';
  if (item.inputOrigin === 'AGENT_MESSAGE' || item.sourceKind === 'agent') return item.sourceSessionId ? `子代理消息(${item.sourceSessionId})` : '子代理消息';
  return item.sourceKind === 'command' ? '你' : '运行时';
}
function useInputNavigation(onNotify: MarkdownNotify) {
  const workspace = useDesktopWorkspace();
  const current = useRef(workspace); current.current = workspace;
  return async (intent: SessionNavigation, workId?: string) => {
    const owner = current.current;
    if (!owner) return;
    owner.interact(); const version = owner.interactionVersion();
    const valid = () => current.current === owner && owner.interactionVersion() === version && owner.visible;
    let prepared: Awaited<ReturnType<typeof prepareSessionTarget>>;
    try {
      prepared = await prepareSessionTarget(intent, valid);
      const tab = prepared?.adopt();
      if (tab && valid()) owner.open(workId && tab.kind === 'agent' ? { ...tab, workLocation: { workId, requestId: Date.now() } } : tab);
    } catch (error) { if (valid()) onNotify('无法定位来源', error instanceof Error ? error.message : '来源当前不可用。', 'warning'); }
    finally { prepared?.release(); }
  };
}
function SteerMaterialBubble({ message, text, onNotify }: { message: Message; text: string; onNotify: MarkdownNotify }) {
  const workspace = useDesktopWorkspace();
  const navigate = useInputNavigation(onNotify);
  const preview = useRef<HTMLDivElement>(null);
  const [overflowing, setOverflowing] = useState(false);
  useLayoutEffect(() => {
    const node = preview.current;
    if (!node) return;
    const measure = () => setOverflowing(node.scrollHeight > node.clientHeight);
    measure();
    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(measure);
    observer?.observe(node);
    for (const child of node.children) observer?.observe(child);
    let current = true;
    void document.fonts?.ready.then(() => { if (current) measure(); });
    return () => { current = false; observer?.disconnect(); };
  }, [text]);
  const identity = message.inputSource;
  const attempt = message.cellOutput?.sourceExecAttemptId ?? (identity?.sourceKind === 'cell' ? identity.sourceExecAttemptId : undefined);
  let destination: { intent: SessionNavigation; workId?: string; label: string } | undefined;
  if (workspace && message.inputOrigin !== 'SCHEDULED_TASK') {
    if (attempt) destination = { intent: { kind: 'cell', rootSessionId: workspace.sessionId, sourceExecAttemptId: attempt }, label: '查看脚本' };
    else if (identity?.sourceKind === 'agent' && identity.sourceSessionId && identity.sourceSessionId !== workspace.sessionId) {
      destination = { intent: { kind: 'agent', rootSessionId: workspace.sessionId, agentSessionId: identity.sourceSessionId }, workId: identity.sourceWorkId, label: '查看子代理' };
    }
  }
  return <div className="user-message">
    <div ref={preview} className="assistant-markdown user-steer__preview"><MarkdownBody body={text} onNotify={onNotify} /></div>
    {overflowing && destination && <button type="button" role="link" className="user-steer__source-link"
      onClick={() => { if (destination) void navigate(destination.intent, destination.workId); }}>{destination.label}</button>}
  </div>;
}

function pendingSteerSender(item: QueuedPrompt): { label: string; senderKind: 'user' | 'agent' } {
  return { label: inputLabel(item), senderKind: item.sourceKind === 'command' ? 'user' : 'agent' };
}

function UserMessage({
  message,
  label = '你',
  senderKind = 'user',
  pendingContent,
  deliveryStatus,
  onNotify,
  onReadPromptImage = unavailablePromptImage,
}: {
  message: Message;
  label?: string;
  senderKind?: 'user' | 'agent';
  pendingContent?: LocalPromptSubmission['content'];
  deliveryStatus?: string;
  onNotify: WorkbenchViewProps['onNotify'];
  onReadPromptImage?: WorkbenchViewProps['onReadPromptImage'];
}) {
  const content = pendingContent ?? message.promptContent;
  const sourceTextStyle = { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } as const;
  const copyText = content ? promptContentTextProjection(content) : message.body;
  const copyButton = copyText && <button type="button" className="user-message-copy" aria-label="复制消息" title="复制消息"
    onClick={() => { void writeClipboardText(copyText).then(
      () => onNotify('已复制消息'),
      () => onNotify('无法复制消息', '系统剪贴板暂时不可用，请重试'),
    ); }}><Copy size={13} /></button>;

  const automatic = message.inputOrigin === 'CELL_OUTPUT' || message.inputOrigin === 'SCHEDULED_TASK' || message.inputOrigin === 'AGENT_MESSAGE'
    || message.inputOrigin === 'AGENT_MATERIAL';
  if (automatic) {
    const title = inputLabel({ ...message, ...message.inputSource });
    const startsTurn = message.userKind !== 'steer'
      && (message.inputOrigin === 'CELL_OUTPUT' || message.inputOrigin === 'SCHEDULED_TASK');
    return <article className={`user-turn user-steer user-steer--automatic${message.cellOutput?.kind === 'diagnostic' ? ' is-error' : ''}`} aria-label={title}>
      <header className="user-steer__heading">{startsTurn && copyButton}<strong>{title}</strong>{message.userKind === 'steer' && <CornerDownLeft size={13} aria-hidden="true" />}{!startsTurn && copyButton}</header>
      <SteerMaterialBubble message={message} text={copyText ?? ''} onNotify={onNotify} />
      {deliveryStatus && <span role="status">{deliveryStatus}</span>}
    </article>;
  }

  if (message.userKind === 'steer') {
    const renderSteerBubble = (body: ReactNode) => body ? <div className="user-message">{body}</div> : null;
    return <article className="user-turn user-steer" aria-label="引导">
      <header className="user-steer__heading"><strong>{label === '你' ? '引导' : `${label} · 引导`}</strong><CornerDownLeft size={13} aria-hidden="true" />{copyButton}</header>
      {content ? <PromptContentView content={content} variant="message"
        onReadImage={onReadPromptImage} renderMessageBody={renderSteerBubble} />
        : renderSteerBubble(<p style={sourceTextStyle}>{message.body}</p>)}
      {deliveryStatus && <span role="status">{deliveryStatus}</span>}
    </article>;
  }

  const renderBubble = (body: ReactNode) => body ? <div className="user-message">{body}</div> : null;

  return (
    <article className="user-turn">
      <header className="user-heading">
        {message.inputOrigin === 'AGENT_INSTRUCTION' && <span className="user-work-title" data-work-id={message.inputSource?.queueItemId}
          title={workTitle(message.inputSource?.workTitle)}>{workTitle(message.inputSource?.workTitle)}</span>}
        {copyButton}
        <strong>{message.userKind === 'scheduled' ? '定时任务' : label}</strong>
        {message.userKind === 'scheduled' ? <AgentInputAvatar kind="scheduled" />
          : senderKind === 'agent' ? <AgentInputAvatar kind="agent" /> : <UserAvatar />}
      </header>
      {content
        ? <PromptContentView
            content={content}
            variant="message"
            onReadImage={onReadPromptImage}
            renderMessageBody={renderBubble}
          />
        : renderBubble(<p style={sourceTextStyle}>{message.body}</p>)}
      {(deliveryStatus || message.time) && <div className="message-foot">{deliveryStatus ? <span role="status">{deliveryStatus}</span> : <time>{message.time}</time>}</div>}
    </article>
  );
}

function AssistantHeading({ message, response, label = 'Pulsara', running = message.status === 'running' }: { message: Message; response: boolean; label?: string; running?: boolean }) {
  return (
    <header className={`assistant-heading${response ? ' assistant-heading--response' : ' assistant-heading--run-start'}`}>
      <div className="assistant-avatar" aria-hidden="true">
        {/* Local static asset: the standalone app has no Next image service. */}
        <img src="/assets/pulsara-icon.png" width={27} height={27} alt="" draggable={false} />
      </div>
      <div className="assistant-identity">
        <strong>{label}</strong>
        {running && (
          <span className="thinking-label"><i /> {response ? '正在回复' : '正在执行'}</span>
        )}
      </div>
      {message.model && <span className="model-label">{message.model}</span>}
    </header>
  );
}

function AssistantMessage({
  message,
  responseActionEligible,
  startsAssistantRun,
  joinsPreviousToolChain,
  joinsNextToolChain,
  skills,
  onNotify,
  onFork,
  canFork,
  outputOwnerKey,
  onReadToolOutput,
  onReadPromptImage,
  onReadVisualization,
  onReadVisualizationThumbnail,
  assistantLabel,
}: {
  message: Message;
  responseActionEligible: boolean;
  startsAssistantRun: boolean;
  joinsPreviousToolChain: boolean;
  joinsNextToolChain: boolean;
  skills: SkillCapability[];
  onNotify: WorkbenchViewProps['onNotify'];
  onFork: WorkbenchViewProps['onFork'];
  canFork: boolean;
  outputOwnerKey: string;
  onReadToolOutput: WorkbenchViewProps['onReadToolOutput'];
  onReadPromptImage: WorkbenchViewProps['onReadPromptImage'];
  onReadVisualization: NonNullable<WorkbenchViewProps['onReadVisualization']>;
  onReadVisualizationThumbnail?: WorkbenchViewProps['onReadVisualizationThumbnail'];
  assistantLabel?: string;
}) {
  const [forking, setForking] = useState(false);
  const forkInFlight = useRef(false);
  const sourceEntryId = messageSourceEntryId(message);
  const visualization = useMemo(() => message.visualizations?.length && sourceEntryId ? {
    entryId: sourceEntryId, items: message.visualizations,
    onRead: onReadVisualization, onReadThumbnail: onReadVisualizationThumbnail,
  } : undefined, [sourceEntryId, message.visualizations, onReadVisualization, onReadVisualizationThumbnail]);
  const hasNaturalLanguage = Boolean(message.body.trim());
  const isStreaming = message.status === 'running';
  const canCopyResponse = hasNaturalLanguage && responseActionEligible;
  const { open: openReplyMenu } = useContextMenu();
  const copyResponse = () => {
    void writeClipboardText(message.body).then(
      () => onNotify('已复制回复'),
      () => onNotify('无法复制回复', '系统剪贴板暂时不可用，请重试'),
    );
  };
  const forkResponse = () => {
    if (!canFork || !sourceEntryId || forkInFlight.current) return;
    forkInFlight.current = true;
    setForking(true);
    void onFork(sourceEntryId).finally(() => { forkInFlight.current = false; setForking(false); });
  };
  const showReplyMenu = (event: React.MouseEvent<HTMLElement> | React.KeyboardEvent<HTMLElement>) => {
    if (!canCopyResponse || isStreaming) return;
    const mouse = 'clientX' in event;
    if (event.target instanceof Element && event.target.closest('a,button,input,textarea,[contenteditable],iframe,video,audio')
      && (mouse || !event.target.closest('.response-actions'))) return;
    const selection = window.getSelection();
    if (selection?.rangeCount && !selection.isCollapsed) {
      const range = selection.getRangeAt(0);
      const thread = event.currentTarget.closest('.thread-scroll');
      if (thread?.contains(range.startContainer) && thread.contains(range.endContainer)
        && (!mouse || selectionContainsPoint(range, event.clientX, event.clientY))) return;
    }
    openReplyMenu(event, '完整回复操作', [
      { label: '复制回复', icon: Copy, run: copyResponse },
      ...(canFork && message.forkEligible && sourceEntryId ? [{ label: '从此处分叉', icon: GitFork, disabled: forking, run: forkResponse }] : []),
    ]);
  };

  const hasReasoning = Boolean(message.reasoning?.length);
  const hasOperationalContent = Boolean(
    hasReasoning || message.traces?.length,
  );
  const className = [
    'assistant-turn',
    hasNaturalLanguage ? 'assistant-turn--response' : 'assistant-turn--operational',
    hasNaturalLanguage && hasReasoning ? 'assistant-turn--response-with-reasoning' : '',
    startsAssistantRun ? 'assistant-turn--run-start' : '',
    joinsPreviousToolChain ? 'assistant-turn--tool-chain-before' : '',
    joinsNextToolChain ? 'assistant-turn--tool-chain-after' : '',
  ].filter(Boolean).join(' ');

  return (
    <article className={className}>
      {startsAssistantRun && <AssistantHeading message={message} response={hasNaturalLanguage} label={assistantLabel} />}

      {message.reasoning?.length ? (
        <ReasoningDisclosure blocks={message.reasoning} ownerId={message.sourceEntryIds?.[0] ?? messageViewKey(message)} onNotify={onNotify} />
      ) : null}

      {hasNaturalLanguage && (
        <>
          <div className="assistant-copy" tabIndex={canCopyResponse ? -1 : undefined}
            onContextMenu={showReplyMenu} onKeyDown={event => { if (isContextMenuKey(event)) showReplyMenu(event); }}>
            <div className="assistant-markdown">
              <AnnotationBody entryId={!isStreaming && message.assistantKind !== 'live' ? sourceEntryId : undefined} body={message.body}>
                <MarkdownBody assistantChat visualization={visualization} annotationSource={!isStreaming && message.assistantKind !== 'live'} body={message.body} onNotify={onNotify} streaming={isStreaming} />
              </AnnotationBody>
            </div>
            {(canCopyResponse || message.forkEligible) ? (
              <div className="response-actions">
                <button
                  onClick={copyResponse}
                  aria-label="复制回复"
                ><Copy size={13} /></button>
                {canFork && message.forkEligible && sourceEntryId && (
                  <button aria-label="从此处分叉" title="从此处分叉" disabled={forking} aria-busy={forking}
                    onClick={forkResponse}
                  >{forking ? <LoaderCircle size={13} /> : <GitFork size={13} />}</button>
                )}
                <time className="response-time">{message.time}</time>
              </div>
            ) : null}
          </div>
        </>
      )}

      {!hasNaturalLanguage && !hasOperationalContent && message.status === 'running' && (
        <div className="assistant-progress"><i /> 正在处理…</div>
      )}

      {message.traces && <div className="execution-rail">{message.traces.map((trace) => <TraceCard onNotify={onNotify} key={`${outputOwnerKey}:${trace.id}`} trace={trace} disclosureOwnerId={message.sourceEntryIds?.[0] ?? messageViewKey(message)} skills={skills} outputOwnerKey={outputOwnerKey} onReadToolOutput={onReadToolOutput} onReadPromptImage={onReadPromptImage} />)}</div>}

    </article>
  );
}

function isEmptyLiveAssistant(message: Message): boolean {
  return message.role === 'assistant' && message.assistantKind === 'live'
    && !message.body.trim() && !message.reasoning?.length && !message.traces?.length
    && !message.visualizations?.length;
}

function isCompleteAnswer(message: Message): boolean {
  // Final-answer presentation is independent of whether this historical answer
  // can serve as a new fork anchor.
  return message.role === 'assistant' && message.assistantKind === 'terminal'
    && message.status !== 'running'
    && (message.rootFinal === true || message.forkEligible === true);
}

function isStreamingAnswerPreview(message: Message): boolean {
  return message.role === 'assistant' && message.assistantKind === 'live'
    && message.status === 'running' && Boolean(message.body.trim()) && !message.traces?.length;
}

const HistoryHydrationContext = createContext<WorkbenchViewProps['onHydrateEntries']>(undefined);
// Only explicit choices live beyond a mounted page. No page/body or measured
// height directory is retained by this UI owner.
const HistoryDisclosureContext = createContext<Map<string, boolean> | undefined>(undefined);
function useHistoryDisclosure(key: string): [boolean, (value: boolean | ((previous: boolean) => boolean)) => void] {
  const choices = useContext(HistoryDisclosureContext);
  const [expanded, update] = useState(() => choices?.get(key) ?? false);
  return [expanded, value => update(previous => {
    const next = typeof value === 'function' ? value(previous) : value;
    choices?.set(key, next);
    return next;
  })];
}

function HistoryMessageHost({ message, children, knownContent, contextLoadingSummarized = false }: { message: Message; children: ReactNode; knownContent?: ReactNode; contextLoadingSummarized?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const hydrate = useContext(HistoryHydrationContext);
  const contextPending = message.historyContextState === 'loading' || message.historyContextState === 'error';
  const includeReasoning = message.historyIncludeReasoning === true;
  const contentStates = [message.contentState, ...(includeReasoning ? [message.reasoningContentState] : [])];
  const contentState = contentStates.includes('error') ? 'error' : contentStates.includes('loading') ? 'loading'
    : contentStates.includes('unloaded') ? 'unloaded' : 'ready';
  const pending = contentState !== 'ready';
  const sourceIds = message.sourceEntryIds?.length ? message.sourceEntryIds : messageSourceEntryId(message) ? [messageSourceEntryId(message)!] : [];
  const read = () => hydrate?.(sourceIds, includeReasoning).catch(() => {});
  useEffect(() => {
    const host = ref.current;
    if (!host || host.closest('[inert]') || !hydrate || !sourceIds.length || contextPending || contentState !== 'unloaded') return;
    const read = () => { void hydrate(sourceIds, includeReasoning).catch(() => {}); };
    if (typeof IntersectionObserver === 'undefined') {
      const viewport = host.closest('.thread-scroll')?.getBoundingClientRect();
      const rect = host.getBoundingClientRect();
      if (!viewport || (rect.bottom >= viewport.top && rect.top <= viewport.bottom)) read();
      return;
    }
    const observer = new IntersectionObserver(entries => {
      if (host.isConnected && !host.closest('[inert]') && entries.some(entry => entry.isIntersecting)) { observer.disconnect(); read(); }
    }, { root: host.closest('.thread-scroll'), rootMargin: '200px' });
    observer.observe(host);
    return () => observer.disconnect();
  }, [contextPending, hydrate, message.id, contentState, message.sourceEntryIds, includeReasoning]);
  const summarized = contextLoadingSummarized && message.historyContextState === 'loading';
  if (summarized && !knownContent) return null;
  return <div ref={ref} data-source-entry={messageSourceEntryId(message)} data-view-role={message.viewRole} data-content-state={contextPending ? 'loading' : contentState} data-source-entries={message.sourceEntryIds?.join(' ')}>
    {/* Exact known input/output keeps its layout while canonical reads catch up.
        Errors still expose their status and retry action below. */}
    {knownContent && (contextPending || pending || message.pendingAssistant)
      && message.historyContextState !== 'error' && contentState !== 'error'
      ? knownContent : summarized ? knownContent : contextPending ? <div role="status">{knownContent}{message.historyContextState === 'error' ? '记录分组读取失败，请重试此页。' : '正在读取记录分组…'}</div>
      : pending ? <div role="status" className="history-content-status">
        {knownContent}
        {contentState === 'error' ? message.contentError ?? message.reasoningContentError ?? '正文读取失败。' : '已保存，正文读取中…'}
        {contentState === 'error' && hydrate && <button type="button" onClick={() => { void read(); }}>重试正文</button>}
      </div> : children}
  </div>;
}

type ProcessReadingControls = {
  canAutoCollapse?: () => boolean;
  onReadProcessEnd?: (entryId: string, signal: AbortSignal, automatic: boolean, disclosureKey?: string) => Promise<void>;
  onProcessLayout?: () => void;
};

function processIdentity(message: Message): string {
  // Imported interrupted groups retain their canonical segments. Executed
  // turns keep one disclosure through every provider compaction epoch.
  return message.entryOwnerKind !== 'IMPORTED_HISTORY' && message.turnId
    ? JSON.stringify(['turn', message.turnId]) : message.historyGroupId ?? messageViewKey(message);
}

function FoldedProcessStart({ finalId, readPrompt, boundary, renderPrompt }: {
  finalId: string;
  readPrompt: NonNullable<WorkbenchViewProps['onReadProcessPrompt']>;
  boundary: ReactNode;
  renderPrompt: (message: Message) => ReactNode;
}) {
  const [result, setResult] = useState<{ prompt?: Message; error?: string }>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    void readPrompt(finalId, request.signal).then(prompt => {
      if (!request.signal.aborted) setResult({ prompt });
    }).catch(error => {
      if (!request.signal.aborted) setResult({ error: error instanceof Error ? error.message : '原始消息读取失败。' });
    });
    return () => request.abort();
  }, [finalId, readPrompt, attempt]);
  if (!result) return <div role="status" className="history-content-status">正在读取原始消息…</div>;
  if (result.error) return <>{boundary}<div role="alert" className="history-content-status">
    {result.error} <button onClick={() => { setResult(undefined); setAttempt(value => value + 1); }}>重试原始消息</button>
  </div></>;
  return <>{result.prompt?.entrySequence !== 1 && boundary}{result.prompt && renderPrompt(result.prompt)}</>;
}

function ConversationRun({ messages, choiceKey, leadingBoundary, renderMessage, focusRequest, completed, active, assistantLabel,
  compactions = [], compactionInProgress = false, tail = false, canAutoCollapse, onReadProcessEnd, onProcessLayout, onNotify, earlierProcess = false,
}: {
  messages: Message[];
  choiceKey: string;
  leadingBoundary?: { folded: ReactNode; expanded: ReactNode };
  renderMessage: (message: Message, startsRun: boolean) => ReactNode;
  focusRequest?: object | number;
  completed: boolean;
  tail?: boolean;
  active: boolean;
  assistantLabel: string;
  compactions?: NonNullable<WorkbenchHistory['compactions']>;
  compactionInProgress?: boolean;
  earlierProcess?: boolean;
  onNotify: MarkdownNotify;
} & ProcessReadingControls) {
  const finalAnswer = messages.find(message => isCompleteAnswer(message));
  const latest = messages.at(-1);
  const answer = finalAnswer ?? (latest && isStreamingAnswerPreview(latest) ? latest : undefined);
  const complete = completed || Boolean(finalAnswer);
  const choices = useContext(HistoryDisclosureContext);
  const [disclosure, setDisclosure] = useState({
    motionEdge: 'bottom' as 'top' | 'bottom',
    focusRequest, expanded: Boolean(focusRequest) || (choices?.get(choiceKey) ?? (active && !complete)),
  });
  const [busy, setBusy] = useState(false);
  const runRef = useRef<HTMLElement>(null);
  const request = useRef<AbortController | undefined>(undefined);
  const requestedExpansion = useRef<boolean | undefined>(undefined);
  const wasComplete = useRef(complete);
  const laidOutExpanded = useRef(disclosure.expanded);
  useLayoutEffect(() => {
    if (laidOutExpanded.current === disclosure.expanded) return;
    laidOutExpanded.current = disclosure.expanded;
    // Restore the reading anchor when the drawer layout changes;
    // ResizeObserver also covers content that finishes loading later.
    onProcessLayout?.();
  }, [disclosure.expanded, onProcessLayout]);
  useEffect(() => () => request.current?.abort(), []);
  if (disclosure.focusRequest !== focusRequest) {
    setDisclosure(previous => ({ ...previous, focusRequest, expanded: focusRequest ? true : previous.expanded }));
  }
  const changeDisclosure = (expanded: boolean, automatic = false, edge: 'top' | 'bottom' = 'bottom') => {
    const cancelling = requestedExpansion.current !== undefined && expanded === disclosure.expanded;
    request.current?.abort();
    request.current = undefined;
    requestedExpansion.current = undefined;
    if (cancelling) { setBusy(false); onProcessLayout?.(); return; }
    const finalId = (finalAnswer && messageSourceEntryId(finalAnswer)) ?? messages.find(message => message.historyFinalEntryId)?.historyFinalEntryId;
    const commit = () => {
      choices?.set(choiceKey, expanded);
      // Reverse an unfinished exit from its current content edge. A fresh open
      // starts at the bottom; each close uses the control that was clicked.
      const reversing = expanded && Boolean(runRef.current?.querySelector('.conversation-run__drawer-body'));
      setDisclosure(previous => ({ ...previous, expanded, motionEdge: expanded ? (reversing ? previous.motionEdge : 'bottom') : edge }));
    };
    if (!onReadProcessEnd || !finalId) { commit(); return; }
    const operation = new AbortController(); request.current = operation;
    requestedExpansion.current = expanded;
    setBusy(true);
    void onReadProcessEnd(finalId, operation.signal, automatic, choiceKey).then(() => {
      if (!operation.signal.aborted && request.current === operation) commit();
    }).catch(error => {
      const cancelled = typeof error === 'object' && error !== null && 'name' in error && error.name === 'AbortError';
      if (!operation.signal.aborted && !cancelled) onNotify('无法读取处理过程', error instanceof Error ? error.message : '请重试。', 'warning');
    }).finally(() => { if (request.current === operation) { request.current = undefined; requestedExpansion.current = undefined; setBusy(false); } });
  };
  useEffect(() => {
    const justCompleted = complete && !wasComplete.current;
    wasComplete.current = complete;
    if (justCompleted && disclosure.expanded && choices?.get(choiceKey) !== true && (canAutoCollapse?.() ?? true)) changeDisclosure(false, true);
  });
  const process = messages.flatMap((message) => {
    if (message !== answer) return [message];
    return message.reasoning?.length || (message.reasoningContentState && message.reasoningContentState !== 'ready') || message.traces?.length
      ? [{ ...message, viewRole: 'process' as const, body: '', forkEligible: false, visualizations: undefined,
          pendingAssistant: message.pendingAssistant ? { ...message.pendingAssistant, body: '' } : undefined }] : [];
  });
  const afterFinalEvents = new Set(compactions.filter(marker => finalAnswer && !marker.displayBeforeEntryId && marker.displayAfterEntryId === finalAnswer.id).map(marker => marker.eventId));
  const hasProcess = earlierProcess || compactions.some(marker => !afterFinalEvents.has(marker.eventId)) || compactionInProgress
    || process.some((message) => message.role === 'assistant');
  if (!hasProcess) return <>{renderMessage({ ...answer!, viewRole: 'final' }, true)}{afterFinalEvents.size > 0 && <ContextCompactionDivider count={afterFinalEvents.size} />}</>;
  // Different accepted compactions can share a canonical edge, or map from
  // separate tool results to one visible host. Group the *visual insertion
  // slot*, retaining event identity/count rather than erasing real events.
  const orderedHosts = [...process.map(message => messageSourceEntryId(message)), ...(answer ? [messageSourceEntryId(answer)] : [])];
  const compactSlots = new Map<number, Set<string>>();
  for (const marker of compactions) {
    const host = marker.displayBeforeEntryId ?? marker.displayAfterEntryId;
    if (!host) continue;
    const index = marker.displayBeforeEntryId ? orderedHosts.indexOf(host) : orderedHosts.lastIndexOf(host);
    if (index < 0) continue;
    const slot = index + (marker.displayBeforeEntryId ? 0 : 1);
    const events = compactSlots.get(slot) ?? new Set<string>();
    events.add(marker.eventId); compactSlots.set(slot, events);
  }
  const compactAt = (slot: number) => compactSlots.has(slot) ? <ContextCompactionDivider count={compactSlots.get(slot)!.size} /> : null;
  // Keep only the newest steer outside the drawers. Older steers fold with
  // the process, preserving their exact chronological slots when expanded.
  // Initial Work materials and visualizations remain independently visible.
  const steers = process.filter(message => message.role === 'user' && message.userKind === 'steer');
  const latestSteer = steers.at(-1);
  const steerStackDepth = Math.min(steers.length, 3);
  const toggle = (edge: 'top' | 'bottom') => (<button type="button" className={`conversation-run__toggle conversation-run__toggle--${edge}`} data-process-toggle="" data-process-key={choiceKey} data-process-edge={edge} data-process-earlier={earlierProcess || undefined}
      data-history-entry={edge === 'top' ? messageSourceEntryId(messages[0]) : (finalAnswer && messageSourceEntryId(finalAnswer)) ?? messageSourceEntryId(messages[0])}
      data-history-entry-aliases={messages.flatMap(message => message.sourceEntryIds ?? (messageSourceEntryId(message) ? [messageSourceEntryId(message)!] : [])).join(' ')}
      data-thread-disclosure="" data-disclosure-key={choiceKey} aria-expanded={disclosure.expanded} aria-busy={busy}
      aria-label={edge === 'top' ? '从顶部收起处理过程' : disclosure.expanded ? '收起处理过程' : '展开处理过程'}
      onClick={event => {
        if (edge === 'top' && event.currentTarget === event.currentTarget.ownerDocument.activeElement) {
          event.currentTarget.closest('.conversation-run')?.querySelector<HTMLButtonElement>('[data-process-edge="bottom"]')?.focus({ preventScroll: true });
        }
        changeDisclosure(!(requestedExpansion.current ?? disclosure.expanded), false, edge);
      }}>
      <span>{busy ? '正在读取…' : disclosure.expanded ? '收起处理过程' : '处理过程'}</span><ChevronRight size={13} />
    </button>);
  const processRows: ReactNode[] = [];
  let folding: ReactNode[] = [<Fragment key="top-toggle">{toggle('top')}</Fragment>];
  let drawerKey = 'start';
  const flushDrawer = () => {
    if (!folding.length) return;
    processRows.push(<AnimatedDisclosure key={`drawer:${drawerKey}`} open={disclosure.expanded}
      unmountOnClose className="conversation-run__drawer">
      <div className="conversation-run__drawer-body">{folding}</div>
    </AnimatedDisclosure>);
    folding = [];
  };
  process.forEach((message, index) => {
    const persistent = message.visualizations?.length
      || (message.role === 'user' && (message.userKind !== 'steer' || message === latestSteer));
    if (persistent) {
      if (compactSlots.has(index)) folding.push(<Fragment key={`compact:${message.id}`}>{compactAt(index)}</Fragment>);
      flushDrawer();
      const stacked = message === latestSteer && steerStackDepth > 1;
      processRows.push(<div key={messageViewKey(message)} className={`conversation-run__step${stacked ? ' conversation-run__steer-stack' : ''}`}
        data-steer-stack-depth={stacked ? steerStackDepth : undefined}>
        {renderMessage({ ...message, historyIncludeReasoning: disclosure.expanded }, false)}
      </div>);
      drawerKey = messageViewKey(message);
    } else {
      folding.push(<div key={messageViewKey(message)} className="conversation-run__step">
        {compactAt(index)}
        {renderMessage({ ...message, historyIncludeReasoning: true }, false)}
      </div>);
    }
  });
  if (compactSlots.has(process.length)) folding.push(<Fragment key="last-compaction">{compactAt(process.length)}</Fragment>);
  if (compactionInProgress) folding.push(<ContextCompactionDivider key="compacting" inProgress />);
  flushDrawer();
  return <>{disclosure.expanded ? leadingBoundary?.expanded : leadingBoundary?.folded}<section ref={runRef} className="conversation-run" data-thread-tail={tail} data-process-expanded={disclosure.expanded} data-process-motion-edge={disclosure.motionEdge}>
    <AssistantHeading message={messages[0]} response={false} running={active && !complete} label={assistantLabel} />
    {processRows}
    {toggle('bottom')}
    {answer && renderMessage({ ...answer, viewRole: 'final', historyIncludeReasoning: false, reasoning: undefined, traces: undefined,
      pendingAssistant: answer.pendingAssistant ? { body: answer.pendingAssistant.body } : undefined }, false)}
    {answer && compactAt(process.length + 1)}
  </section></>;
}

function previousBoundary(previous: Message, current: Message): boolean {
  return !previous.historyGroupId || previous.historyGroupId !== current.historyGroupId
    || previous.historyWindowId !== current.historyWindowId;
}

function findToolChainConnections(messages: Message[]): {
  before: ReadonlySet<string>;
  after: ReadonlySet<string>;
} {
  const before = new Set<string>();
  const after = new Set<string>();
  const startsWithTools = (message: Message) => message.role === 'assistant'
    && Boolean(message.traces?.length)
    && !message.body.trim()
    && !message.reasoning?.length;
  const endsWithTools = (message: Message) => message.role === 'assistant'
    && Boolean(message.traces?.length)
   ;

  for (let index = 1; index < messages.length; index += 1) {
    if (previousBoundary(messages[index - 1], messages[index])) continue;
    const previous = messages[index - 1];
    const current = messages[index];
    if (!endsWithTools(previous) || !startsWithTools(current)) continue;
    after.add(previous.id);
    before.add(current.id);
  }
  return { before, after };
}

export const ConversationMessages = memo(function ConversationMessages({
  history, onLoadHistory, localSubmissions = [], activeTurnId, canAutoCollapse, onReadProcessEnd, onReadProcessPrompt, onProcessLayout,
  messages,
  interruptionNotices = [],
  skills = [],
  outputOwnerKey,
  onReadToolOutput,
  onNotify,
  onFork = async () => undefined,
  canFork = false,
  onReadPromptImage = unavailablePromptImage,
  onReadVisualization = unavailableVisualization,
  onReadVisualizationThumbnail,
  userLabel = '你',
  userSenderKind = 'user',
  assistantLabel = 'Pulsara',
  contextCompactionInProgress = false,
  isRunning = false,
  focusedEntry,
}: {
  history?: WorkbenchHistory;
  canAutoCollapse?: ProcessReadingControls['canAutoCollapse'];
  onReadProcessEnd?: ProcessReadingControls['onReadProcessEnd'];
  onReadProcessPrompt?: WorkbenchViewProps['onReadProcessPrompt'];
  onProcessLayout?: ProcessReadingControls['onProcessLayout'];
  onLoadHistory?: WorkbenchViewProps['onLoadHistory'];
  localSubmissions?: LocalPromptSubmission[];
  activeTurnId?: string;
  messages: Message[];
  interruptionNotices?: TurnInterruptionNotice[];
  skills?: SkillCapability[];
  outputOwnerKey: string;
  onReadToolOutput: (resultEntryId: string, position: ToolOutputPage['position']) => Promise<ToolOutputPage>;
  onNotify: MarkdownNotify;
  onFork?: (entryId: string) => Promise<void>;
  canFork?: boolean;
  onReadPromptImage?: WorkbenchViewProps['onReadPromptImage'];
  onReadVisualization?: WorkbenchViewProps['onReadVisualization'];
  onReadVisualizationThumbnail?: WorkbenchViewProps['onReadVisualizationThumbnail'];
  userLabel?: string;
  userSenderKind?: 'user' | 'agent';
  assistantLabel?: string;
  contextCompactionInProgress?: boolean;
  isRunning?: boolean;
  focusedEntry?: LocatedEntry;
}) {
  const toolChainConnections = useMemo(
    () => findToolChainConnections(messages), [messages],
  );
  const knownPromptContent = (message: Message) => message.role === 'user'
    ? localSubmissions.find(item => item.commandId === message.inputSource?.commandId
      && (!item.queueItemId || item.queueItemId === message.inputSource?.queueItemId))?.content ?? message.pendingContent
    : undefined;
  const renderUser = (message: Message, pendingContent?: LocalPromptSubmission['content']) =>
    <UserMessage message={message} label={message.inputOrigin === 'AGENT_INSTRUCTION' ? 'ROOT' : userLabel}
      senderKind={message.inputOrigin?.startsWith('AGENT_') ? 'agent' : userSenderKind} onNotify={onNotify}
      onReadPromptImage={onReadPromptImage} pendingContent={pendingContent} deliveryStatus={pendingContent && '本地已知内容'} />;
  const renderMessage = (message: Message, startsRun: boolean) => {
    const pendingContent = knownPromptContent(message);
    const assistant = (value: Message, preview = false) => <AssistantMessage message={value}
      responseActionEligible={!preview && isCompleteAnswer(value)} startsAssistantRun={startsRun}
      joinsPreviousToolChain={toolChainConnections.before.has(value.id)}
      joinsNextToolChain={toolChainConnections.after.has(value.id)} skills={skills}
      onNotify={onNotify} onFork={onFork} canFork={!preview && canFork} outputOwnerKey={outputOwnerKey}
      onReadToolOutput={onReadToolOutput} onReadPromptImage={onReadPromptImage}
      onReadVisualization={onReadVisualization} onReadVisualizationThumbnail={onReadVisualizationThumbnail}
      assistantLabel={assistantLabel} />;
    const fallback = message.pendingAssistant;
    const knownAssistant = fallback && assistant({ ...message, ...fallback,
      assistantKind: 'live', status: 'completed', forkEligible: false, visualizations: undefined,
      reasoning: message.historyIncludeReasoning === false ? undefined : fallback.reasoning,
    }, true);
    return <HistoryMessageHost key={messageViewKey(message)} message={message}
      contextLoadingSummarized={history?.windows.some(window => window.id === message.historyWindowId && window.contextState === 'loading')} knownContent={pendingContent
      ? renderUser(message, pendingContent) : knownAssistant}>
      {message.role === 'user'
        ? renderUser(message)
        : assistant(message)}
    </HistoryMessageHost>;
  };
  const latestMessage = messages.findLast(message => !isEmptyLiveAssistant(message));
  const loadedEntries = new Set(messages.map(messageSourceEntryId));
  const completedTurns = new Set(messages.filter(message => isCompleteAnswer(message)).map(message => message.turnId).filter(Boolean));
  const content: ReactNode[] = [];
  if (history?.error && !history.windows.some(window => window.error === history.error)) {
    content.push(<div key="history-context-error" className="history-boundary" role="region" aria-label="历史上下文读取失败">
      <span role="alert">{history.error}</span>
      {onLoadHistory && <button type="button" disabled={history.loading} onClick={() => { void onLoadHistory().catch(() => {}); }}>重试历史上下文</button>}
    </div>);
  }
  let olderBoundary: ReactNode;
  let run: Message[] = [];
  const interruptionBoundaries = new Map<string, string>();
  const renderedProcesses = new Set<string>();
  const flush = () => {
    if (!run.length) return;
    const first = run[0];
    const process = processIdentity(first);
    // A pending context row can split a turn into separate mounted drawers.
    // Keep the first drawer stable across paging and live-to-canonical handoff.
    const fragment = renderedProcesses.has(process) ? messageViewKey(first) : undefined;
    const choiceKey = `process:${JSON.stringify([process, fragment])}`;
    renderedProcesses.add(process);
    const sourceInProcess = focusedEntry && run.some(message => {
      // The accepted answer's body is always mounted outside the disclosure.
      // Its tool-result aliases still belong to the process.
      if (messageSourceEntryId(message) === focusedEntry.entryId) return focusedEntry.revealProcess || !isCompleteAnswer(message);
      return message.sourceEntryIds?.includes(focusedEntry.entryId)
        || message.traces?.some(trace => trace.resultEntryId === focusedEntry.entryId);
    });
    const focused = sourceInProcess
      ? focusedEntry
      : undefined;
    const runIds = history?.compactions?.length ? new Set(run.map(messageSourceEntryId)) : undefined;
    const clippedAnswer = run.find(message => isCompleteAnswer(message) && message.historyInitialEntryId && !loadedEntries.has(message.historyInitialEntryId));
    let leadingBoundary;
    if (clippedAnswer && onReadProcessPrompt && olderBoundary && content.at(-1) === olderBoundary) {
      // In the folded view the original prompt is the visible beginning of
      // this turn. Opening the drawer restores the actual earlier-page edge.
      content.pop();
      const finalId = messageSourceEntryId(clippedAnswer)!;
      leadingBoundary = { expanded: olderBoundary, folded: <FoldedProcessStart key={finalId} finalId={finalId}
        readPrompt={onReadProcessPrompt} boundary={olderBoundary} renderPrompt={renderUser} /> };
    }
    content.push(<ConversationRun key={JSON.stringify([outputOwnerKey, choiceKey, interruptionBoundaries.get(first.turnId ?? '')])}
      messages={run} choiceKey={choiceKey} leadingBoundary={leadingBoundary}
      renderMessage={renderMessage} focusRequest={focused} assistantLabel={assistantLabel}
      tail={Boolean(latestMessage && run.includes(latestMessage))}
      completed={Boolean(run[0].turnId && completedTurns.has(run[0].turnId))}
      canAutoCollapse={canAutoCollapse} onReadProcessEnd={onReadProcessEnd} onProcessLayout={onProcessLayout} onNotify={onNotify}
      earlierProcess={Boolean(clippedAnswer)}
      compactions={runIds ? history?.compactions?.filter(marker => runIds.has(marker.displayBeforeEntryId ?? marker.displayAfterEntryId ?? '')) : undefined}
      compactionInProgress={contextCompactionInProgress && isRunning && run[0].turnId === activeTurnId}
      active={isRunning && run[0].turnId === activeTurnId} />);
    run = [];
  };
  type TimelineItem = { message: Message; windowId?: string } | { notice: TurnInterruptionNotice; windowId: string };
  const timeline: TimelineItem[] = messages.filter(message => !isEmptyLiveAssistant(message)).map(message => ({ message, windowId: message.historyWindowId
    ?? history?.windows.find(window => { const source = messageSourceEntryId(message); return Boolean(source && (window.entryIds?.includes(source) || window.firstEntryId === source || window.lastEntryId === source)); })?.id }));
  for (const notice of interruptionNotices.filter(item => !item.displayAfterMessageId)) {
    // A retained entry without a chat bubble still locates the interruption
    // inside its own loaded window.
    const window = history?.windows.find(item => notice.displayAfterEntryId && item.entryIds?.includes(notice.displayAfterEntryId));
    if (!window) continue;
    const windowIndex = history!.windows.indexOf(window);
    const position = timeline.findIndex(item => {
      const itemWindow = history!.windows.findIndex(candidate => candidate.id === item.windowId);
      if (itemWindow > windowIndex || (itemWindow < 0 && 'message' in item && item.message.entrySequence === undefined)) return true;
      if (itemWindow !== windowIndex) return false;
      const sequence = 'message' in item ? item.message.entrySequence : item.notice.displayAfterEntrySequence;
      return sequence !== undefined && sequence > notice.displayAfterEntrySequence;
    });
    timeline.splice(position < 0 ? timeline.length : position, 0, { notice, windowId: window.id });
  }
  const readingWindow = history?.windows[0];
  const emitNotice = (notice: TurnInterruptionNotice, independent = false) => {
    flush();
    content.push(<div key={`${notice.ownerKind}:${notice.ownerId}`} data-source-entry={independent ? notice.displayAfterEntryId : undefined}>
      <TurnInterruptionHistoryNotice notice={notice} />
    </div>);
    interruptionBoundaries.set(notice.ownerId, `${notice.ownerKind}:${notice.ownerId}`);
  };
  if (readingWindow) {
    const window = readingWindow;
    // A tail context refresh is invisible when every pending entry already
    // has exact local content. Actual gaps and unknown shells keep feedback.
    const unknownContext = window.contextState === 'loading' && timeline.some(candidate =>
      candidate.windowId === window.id && 'message' in candidate
      && candidate.message.historyContextState === 'loading'
      && !candidate.message.pendingAssistant && !knownPromptContent(candidate.message));
    const olderError = window.boundaryDirection === 'newer' ? window.contextError : window.error;
    const olderLoading = window.loading && window.boundaryDirection !== 'newer';
    if (window.hasOlder || olderError || olderLoading || unknownContext) {
      olderBoundary = <div key={`history:${window.id}`} className="history-boundary" role="region" aria-label="较早记录" data-history-edge="older">
        {olderLoading || window.contextState === 'loading' ? <span role="status">正在加载…</span> : <>
          <span>更早的消息</span>
          {olderError && <span role="alert">{olderError}</span>}
          {onLoadHistory && (window.hasOlder || olderError) && <button type="button" disabled={window.loading} onClick={() => { void onLoadHistory(window.id, 'older').catch(() => {}); }}>{olderError ? '重试' : '加载更早记录'}</button>}
        </>}
      </div>;
      content.push(olderBoundary);
    }
  }
  timeline.forEach(item => {
    if ('notice' in item) emitNotice(item.notice, true);
    else {
      const message = item.message;
      const beforeMarkers = (history?.compactions ?? []).filter(marker => marker.displayBeforeEntryId === messageSourceEntryId(message));
      if (beforeMarkers.length && !run.length && message.role === 'user') {
        content.push(<ContextCompactionDivider key={`before:${message.id}`} count={new Set(beforeMarkers.map(marker => marker.eventId)).size} />);
      }
      if ((message.historyContextState === 'loading' && !message.pendingAssistant) || message.historyContextState === 'error') {
        flush(); content.push(renderMessage(message, false));
      } else {
        const newInput = message.role === 'user'
          && message.userKind !== 'steer';
        // A live root draft has no canonical history segment/window yet. It
        // continues only the immediately preceding process of the active turn;
        // gaps, compactions and interruption notices already flush that run.
        // Keep this a presentation join, without inventing historical metadata.
        const continuesLiveRun = isRunning && message.role === 'assistant' && message.assistantKind === 'live'
          && message.turnId === activeTurnId && Boolean(activeTurnId)
          && !message.historyGroupId && !message.historyWindowId
          && run[0]?.turnId === message.turnId && run[0]?.entryOwnerKind !== 'IMPORTED_HISTORY';
        // The exact committed successor can keep the same visible run while its
        // group read finishes, including after execution has already stopped.
        const continuesHandoff = message.historyContextState === 'loading' && Boolean(message.pendingAssistant)
          && Boolean(message.turnId) && run[0]?.turnId === message.turnId && run[0]?.entryOwnerKind !== 'IMPORTED_HISTORY'
          && (!run[0]?.historyWindowId || run[0].historyWindowId === message.historyWindowId);
        const sameProcess = run[0]?.turnId && run[0].entryOwnerKind !== 'IMPORTED_HISTORY' && message.entryOwnerKind !== 'IMPORTED_HISTORY'
          ? run[0].turnId === message.turnId : run[0]?.historyGroupId === message.historyGroupId && run[0]?.turnId === message.turnId;
        if (newInput || (run.length && !continuesLiveRun && !continuesHandoff && (!sameProcess || run[0].historyWindowId !== message.historyWindowId))) flush();
        if (message.role === 'user' && !run.length) content.push(renderMessage(message, false));
        else run.push(message);
        if (isCompleteAnswer(message)) flush();
      }
      const afterMarkers = (history?.compactions ?? []).filter(marker => !marker.displayBeforeEntryId && marker.displayAfterEntryId === messageSourceEntryId(message));
      if (afterMarkers.length && !run.length && message.role === 'user') {
        content.push(<ContextCompactionDivider key={`after:${message.id}`} count={new Set(afterMarkers.map(marker => marker.eventId)).size} />);
      }
      for (const notice of interruptionNotices.filter(n => n.displayAfterMessageId === messageSourceEntryId(message))) emitNotice(notice);
    }
  });
  flush();
  if (readingWindow?.hasNewer) content.push(<div key="history-newer" className="history-boundary" role="region" aria-label="后续消息">
    {readingWindow.loading && readingWindow.boundaryDirection === 'newer' ? <span role="status">正在加载…</span> : <>
      <span>后面还有消息</span>
      {readingWindow.boundaryDirection === 'newer' && readingWindow.error && <span role="alert">{readingWindow.error}</span>}
      {onLoadHistory && <button type="button" disabled={readingWindow.loading} onClick={() => { void onLoadHistory(readingWindow.id, 'newer').catch(() => {}); }}>{readingWindow.boundaryDirection === 'newer' && readingWindow.error ? '重试' : '继续向后阅读'}</button>}
    </>}
  </div>);
  if (contextCompactionInProgress && !messages.some(message => message.role === 'assistant' && message.turnId === activeTurnId && isRunning)) content.push(<ContextCompactionDivider key="compaction-progress" inProgress />);
  return content;
});

function nestedScrollConsumes(target: EventTarget | null, thread: HTMLElement, deltaY: number): boolean {
  for (let node = target instanceof Element ? target : null; node && node !== thread; node = node.parentElement) {
    if (!(node instanceof HTMLElement)) continue;
    const style = getComputedStyle(node);
    if (!/^(auto|scroll)$/.test(style.overflowY) || node.scrollHeight <= node.clientHeight) continue;
    if (deltaY === 0 || (deltaY < 0 && node.scrollTop > 0)
      || (deltaY > 0 && node.scrollTop + node.clientHeight < node.scrollHeight)
      || ['contain', 'none'].includes(style.overscrollBehaviorY)) return true;
  }
  return false;
}

function InteractionCard({
  interaction,
  toolDecisionPending,
  onRead,
  onResolve,
  onNotify,
}: {
  interaction: RuntimeInteractionSummary;
  toolDecisionPending: boolean;
  onRead: WorkbenchViewProps['onReadInteraction'];
  onResolve: WorkbenchViewProps['onResolveInteraction'];
  onNotify: MarkdownNotify;
}) {
  const [content, setContent] = useState<RuntimeInteractionContent>();
  const [loadError, setLoadError] = useState('');
  const [busy, setBusy] = useState(false);
  const [freeText, setFreeText] = useState('');
  const [revisionOpen, setRevisionOpen] = useState(false);
  const [feedback, setFeedback] = useState('');
  const answerId = useId();
  const feedbackId = useId();
  const prompt = 'prompt' in interaction ? interaction.prompt : '';
  const interactionId = interaction.id;
  const interactionKind = interaction.kind;
  const [now, setNow] = useState(Date.now);
  const expiresAtUtc = 'expiresAtUtc' in interaction ? interaction.expiresAtUtc : '';
  const decisionInProgress = interaction.kind === 'tool-confirmation' && interaction.decisionInProgress;
  const expired = Boolean(expiresAtUtc) && Date.parse(expiresAtUtc) <= now;
  useEffect(() => {
    if (!expiresAtUtc) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [expiresAtUtc]);
  const toolBusy = busy || decisionInProgress || toolDecisionPending;
  const toolDisabled = toolBusy || expired || !expiresAtUtc;
  const secondsLeft = Math.max(0, Math.ceil((Date.parse(expiresAtUtc) - now) / 1000));
  const optionsKey = 'options' in interaction ? interaction.options.join('\u0000') : '';
  const workflowId = 'workflowId' in interaction ? interaction.workflowId : '';
  const workflowRevision = 'workflowRevision' in interaction ? interaction.workflowRevision : 0;

  useEffect(() => {
    let current = true;
    const requested: RuntimeInteractionSummary = interactionKind === 'tool-confirmation' || interactionKind === 'capability-form'
      ? {
        id: interactionId,
        ...(interactionKind === 'tool-confirmation'
          ? { kind: 'tool-confirmation' as const, expiresAtUtc, decisionInProgress }
          : { kind: 'capability-form' as const }),
        prompt,
        options: optionsKey ? optionsKey.split('\u0000') : [],
      }
      : { id: interactionId, kind: interactionKind, workflowId, workflowRevision, expiresAtUtc };
    void onRead(requested).then(
      (value) => {
        if (current) setContent(value);
      },
      () => {
        if (current) setLoadError('内容暂时无法读取，请等待更新后重试。');
      },
    );
    return () => { current = false; };
  }, [interactionId, interactionKind, onRead, optionsKey, prompt, workflowId, workflowRevision, expiresAtUtc, decisionInProgress]);

  const resolve = async (resolution: RuntimeInteractionResolution) => {
    if (busy || (resolution.kind === 'tool' && toolDisabled)) return;
    setBusy(true);
    const accepted = await onResolve(interaction, resolution);
    if (!accepted) setBusy(false);
  };

  const capabilityLoaded = content?.kind === 'capability-form';
  return (
    <section className={`interaction-card interaction-card--${interaction.kind}`} aria-live="polite" aria-busy={!content && !loadError || busy || Boolean(decisionInProgress || toolDecisionPending)}>
      {!capabilityLoaded && <InteractionCardHeader
        icon={interactionKind === 'tool-confirmation' ? ShieldCheck : interactionKind === 'plan-question' ? FileQuestion : ListChecks}
        title={interactionKind === 'tool-confirmation' ? '允许本次操作？' : interactionKind === 'plan-question' ? '先确认一个选择' : interactionKind === 'capability-form' ? '需要你的配置' : '方案已准备好'}
        tone={interactionKind === 'tool-confirmation' ? 'amber' : 'blue'}
        scope={interactionKind === 'tool-confirmation' ? '仅本次操作' : undefined}
      >
        {(interaction.kind === 'plan-question' || interaction.kind === 'plan-draft') && expiresAtUtc && <p className="interaction-plan-deadline" aria-live="off"><Clock3 size={13} aria-hidden="true" /><span>{expired ? '等待已到期，正在更新状态…' : `剩余 ${Math.floor(secondsLeft / 60)} 分 ${secondsLeft % 60} 秒`}</span></p>}
      </InteractionCardHeader>}
      {!content && !loadError && <div className="interaction-loading" role="status"><LoaderCircle size={18} /> <div>正在准备内容…<span className="interaction-skeleton" /><span className="interaction-skeleton is-short" /></div></div>}
      {loadError && <div className="interaction-error" role="alert"><CircleAlert size={18} /><span>{loadError}</span></div>}
      {content?.kind === 'capability-form' && <CapabilityInteractionEditor form={content.form} onResolve={resolution => onResolve(interaction, resolution)} />}
      {content?.kind === 'tool-confirmation' && <>
        <p className="interaction-question">{content.prompt}</p>
        <div className="tool-confirmation-footer">
          <div className="tool-confirmation-status">
            {toolBusy ? <LoaderCircle size={16} className="is-spinning" /> : <Clock3 size={16} />}
            <div>
              <span>{toolBusy ? '正在处理确认' : expired ? '已到截止时间' : <span aria-live="off">剩余 {Math.floor(secondsLeft / 60)} 分 {secondsLeft % 60} 秒</span>}</span>
              <small>{toolBusy ? '确认后会继续更新' : expired ? '正在等待确认状态更新' : <time dateTime={expiresAtUtc} aria-live="off">截至 {new Date(expiresAtUtc).toLocaleTimeString('zh-CN')}</time>}</small>
            </div>
          </div>
          <div className="form-actions">
            <button disabled={toolDisabled} onClick={() => void resolve({ kind: 'tool', decision: 'deny' })}>拒绝</button>
            <button className="primary-action" disabled={toolDisabled} onClick={() => void resolve({ kind: 'tool', decision: 'allow' })}>{toolBusy ? <LoaderCircle size={13} /> : <Check size={13} />} 允许本次操作</button>
          </div>
        </div>
      </>}
      {content?.kind === 'plan-question' && <>
        <p className="interaction-question">{content.question}</p>
        <div className="plan-options">
          {content.options.map((option, index) => <button key={option.ordinal} className={option.recommended ? 'is-recommended' : undefined} disabled={busy || expired} onClick={() => void resolve({ kind: 'plan-question-option', optionOrdinal: option.ordinal })}>
            <span className="plan-option-number" aria-hidden="true">{index + 1}</span>
            <span className="plan-option-content"><span><strong>{option.label}</strong>{option.recommended && <em>建议</em>}</span>{option.description && <small>{option.description}</small>}</span>
            <ArrowRight size={15} aria-hidden="true" />
          </button>)}
        </div>
        <div className="interaction-text-answer form-actions">
          <label className="sr-only" htmlFor={answerId}>也可以写下你的想法</label>
          <textarea id={answerId} value={freeText} onChange={event => setFreeText(event.target.value)} placeholder="写下你的想法…" disabled={busy} rows={1} />
          <button className="primary-action" disabled={busy || expired || !freeText.trim()} onClick={() => void resolve({ kind: 'plan-question-text', text: freeText })}>{busy && <LoaderCircle size={13} />}提交回答<ArrowRight size={14} /></button>
        </div>
      </>}
      {content?.kind === 'plan-draft' && <>
        <div className="plan-draft-body"><MarkdownBody body={content.body} onNotify={onNotify} /></div>
        {revisionOpen ? <div className="interaction-text-answer interaction-text-answer--revision">
          <label htmlFor={feedbackId}><Pencil size={15} />你想调整哪里？</label>
          <textarea id={feedbackId} value={feedback} onChange={event => setFeedback(event.target.value)} placeholder="说说你想调整的地方…" disabled={busy} rows={3} autoFocus />
          <div className="form-actions">
            <button disabled={busy} onClick={() => setRevisionOpen(false)}><RotateCcw size={13} />返回方案</button>
            <button className="primary-action" disabled={busy || expired || !feedback.trim()} onClick={() => void resolve({ kind: 'plan-draft', decision: 'revise', revisionPrompt: { parts: [{ type: 'text', text: feedback }] } })}>{busy && <LoaderCircle size={13} />}提交修改意见<ArrowRight size={14} /></button>
          </div>
        </div> : <div className="dialog-actions form-actions interaction-actions--plan">
          <button className="interaction-quiet" disabled={busy || expired} onClick={() => void resolve({ kind: 'plan-draft', decision: 'cancel' })}>取消本次审批</button>
          <button disabled={busy || expired} onClick={() => setRevisionOpen(true)}><Pencil size={13} />提出修改</button>
          <button className="primary-action" disabled={busy || expired} onClick={() => void resolve({ kind: 'plan-draft', decision: 'approve' })}>{busy ? <LoaderCircle size={13} /> : <Check size={13} />} 批准并继续</button>
        </div>}
      </>}
    </section>
  );
}

function ContextCompactionDivider({ inherited = false, inProgress = false, count = 1 }: { inherited?: boolean; inProgress?: boolean; count?: number }) {
  const label = inProgress ? '上下文正在压缩' : inherited ? '已保留分叉点的有效上下文，压缩前记录请在原会话查看' : `上下文已压缩${count > 1 ? ` · ${count} 次` : ''}`;
  return (
    <div
      className="context-compaction-divider"
      role={inProgress ? "status" : "separator"}
      aria-busy={inProgress || undefined}
      aria-label={label}
    >
      <span className="context-compaction-divider__line" aria-hidden="true" />
      <span className="context-compaction-divider__label">{inProgress && <LoaderCircle className="context-compaction-divider__spinner" size={12} aria-hidden="true" />}{label}</span>
      <span className="context-compaction-divider__line" aria-hidden="true" />
    </div>
  );
}

function modelConnectionLabel(connection?: ModelConfigurationSummary): string {
  if (!connection) return '选择模型';
  const protocol = connection.wire_api === 'openai_responses' ? 'Responses' : 'Chat';
  return `${connection.route_name ?? connection.route_id} · ${connection.display_name ?? connection.model_id} · ${protocol}`;
}

function reasoningSelectionLabel(
  connection: ModelConfigurationSummary | undefined,
  selection: ReasoningSelectionPayload | null | undefined,
): string {
  if (!connection) return '推理不可用';
  if (selection?.kind === 'effort') return selection.value === null || selection.value === 'none' ? '推理关闭' : `推理 ${selection.value}`;
  if (selection?.kind === 'toggle') return selection.enabled ? '推理开启' : '推理关闭';
  if (selection?.kind === 'budget_tokens') return `推理 ${selection.tokens.toLocaleString('zh-CN')} tokens`;
  if (connection.reasoning.kind === 'fixed_on') return '推理固定开启';
  if (connection.reasoning.kind === 'provider_default') return '默认';
  return '无推理选项';
}

function DraftSkillOptions({ store, sessionId, skills, disabled, onSelect }: {
  store: PromptDraftStore;
  sessionId: string;
  skills: SkillCapability[];
  disabled: boolean;
  onSelect: (name: string) => void;
}) {
  const text = useSyncExternalStore(store.subscribe,
    () => store.summary(sessionId).text, () => store.summary(sessionId).text);
  return <div className="skill-menu__list">{skills.map(skill => {
    const selected = skill.configured || splitSkillReferences(text).some(reference => typeof reference !== 'string' && reference.name === skill.name);
    return <button key={`${skill.name}:${skill.skillPath}`} className={selected ? 'is-selected' : ''}
      onClick={() => onSelect(skill.name)} disabled={skill.configured || disabled}>
      <span><strong>/{skill.name}</strong><small>{skill.description}</small></span>{selected && <Check size={13} />}
    </button>;
  })}</div>;
}

export interface AgentReadingState {
  choices: Map<string, boolean>;
  anchor?: HistoryReadingAnchor;
}

interface ConversationReadingOptions extends Pick<WorkbenchViewProps,
  'history' | 'onLoadHistory' | 'onReadLatestHistory' | 'onReadProcessEnd' | 'onRetainHistory' | 'onLocateAnnotation' | 'onNotify' | 'messages' | 'activeTurnId'> {
  sessionId: string;
  visible?: boolean;
  minimized?: boolean;
  savedState?: AgentReadingState;
}

function olderHistoryEdge(history?: WorkbenchHistory) {
  const window = history?.windows[0];
  return { owner: history?.readingOwner, windowId: window?.id, firstEntryId: window?.entryIds?.[0] ?? window?.firstEntryId };
}

function useConversationReading({ sessionId, visible = true, minimized = false, history, onLoadHistory, onReadLatestHistory,
  onReadProcessEnd, onRetainHistory, onLocateAnnotation, onNotify, messages, activeTurnId,
  savedState }: ConversationReadingOptions) {
  const [latestVisible, setLatestVisible] = useState(true);
  const [bodyReleased, setBodyReleased] = useState(false);
  const centeringEntryRef = useRef(false);
  const threadRef = useRef<HTMLDivElement>(null);
  const touchPosition = useRef<number | undefined>(undefined);
  // Page context provides exact marker hosts. A latest control summary alone
  // cannot place a boundary inside a partially loaded history window.
  const [locatedFocus, setLocatedFocus] = useState<LocatedEntry>();
  const currentSessionRef = useRef(sessionId);
  const visibleRef = useRef(visible);
  visibleRef.current = visible;
  const currentHistory = useRef(history); currentHistory.current = history;
  const atLatestHistory = history?.atLatest !== false;
  const readingOwner = history?.readingOwner;
  const [jumpingToLatest, setJumpingToLatest] = useState(false);
  const latestInstallCheck = useRef<(() => void) | undefined>(undefined);
  useLayoutEffect(() => { latestInstallCheck.current?.(); });
  const locateRequest = useRef<AbortController | undefined>(undefined);
  const automaticProcessRead = useRef<{ request: AbortController; turnId?: string } | undefined>(undefined);
  const loadRequests = useRef(new Map<string, Promise<void>>());
  const olderReadIntent = useRef(false);
  const lastOlderRequest = useRef<ReturnType<typeof olderHistoryEdge> | undefined>(undefined);
  const checkOlderBoundary = useRef<() => void>(() => {});
  const follow = useMemo(() => new ThreadFollowController(
    () => currentSessionRef.current === sessionId && visibleRef.current ? threadRef.current : null,
    () => currentHistory.current?.atLatest !== false && !(currentHistory.current?.loading && !currentHistory.current.windows.length),
    setLatestVisible,
    () => { locateRequest.current?.abort(); setJumpingToLatest(false); },
    () => checkOlderBoundary.current(),
  ), [sessionId]);
  const resetReading = useCallback(() => follow.read(), [follow]);
  const restoreReadingPosition = useCallback(() => follow.coordinate(), [follow]);
  const restoreReconnectedReading = useCallback((anchor: HistoryReadingAnchor) => {
    follow.read();
    follow.anchor = {...anchor};
    if (anchor.entryId && (anchor.viewRole === 'process' || anchor.traceId || anchor.processEdge === 'top')) {
      setLocatedFocus({sessionId, entryId: anchor.traceId ?? anchor.entryId, revealProcess: true});
    }
  }, [follow, sessionId]);
  const beginUserScroll = useCallback((towardLatest = false) => {
    olderReadIntent.current = !towardLatest;
    lastOlderRequest.current = undefined;
    follow.input(towardLatest ? 'down' : 'up');
  }, [follow]);
  useLayoutEffect(() => {
    currentSessionRef.current = sessionId;
    follow.activate();
    locatingEntry.current = undefined;
    loadRequests.current.clear();
    olderReadIntent.current = false;
    lastOlderRequest.current = undefined;
    return () => { locateRequest.current?.abort(); follow.dispose(); };
  }, [sessionId, follow]);
  const loadHistory = useCallback((windowId?: string, direction: 'older' | 'newer' = 'older'): Promise<void> => {
    if (!onLoadHistory) return Promise.resolve();
    locateRequest.current?.abort();
    setJumpingToLatest(false);
    const key = `${sessionId}:${windowId ?? ''}:${direction}`;
    const existing = loadRequests.current.get(key);
    if (existing) return existing;
    resetReading();
    const edge = olderHistoryEdge(currentHistory.current);
    if (direction === 'older') lastOlderRequest.current = edge;
    const request = Promise.resolve().then(() => onLoadHistory(windowId, direction)).finally(() => {
      if (loadRequests.current.get(key) === request) loadRequests.current.delete(key);
      // A synchronous page/context publication can precede promise settlement.
      // Resume only after actual edge progress; errors remain explicit retries.
      const current = olderHistoryEdge(currentHistory.current);
      if (currentSessionRef.current === sessionId && current.owner === edge.owner && direction === 'older'
        && current.firstEntryId !== edge.firstEntryId) checkOlderBoundary.current();
    });
    loadRequests.current.set(key, request);
    return request;
  }, [onLoadHistory, resetReading, sessionId]);
  const locateAnnotation = useCallback(async (entryId: string, signal: AbortSignal) => {
    if (signal.aborted || currentSessionRef.current !== sessionId) throw new DOMException('定位已取消', 'AbortError');
    locateRequest.current?.abort();
    setJumpingToLatest(false);
    const request = new AbortController(); locateRequest.current = request;
    const abort = () => request.abort();
    signal.addEventListener('abort', abort, { once: true });
    if (signal.aborted) request.abort();
    const owner = sessionId;
    olderReadIntent.current = false;
    locatingEntry.current = entryId;
    resetReading();
    try {
      if (onLocateAnnotation) await onLocateAnnotation(entryId, request.signal);
      if (request.signal.aborted || currentSessionRef.current !== owner) throw new DOMException('定位已取消', 'AbortError');
      follow.anchor = undefined;
      setLocatedFocus({ sessionId: owner, entryId });
      const thread = threadRef.current;
      if (!thread) return;
      const target = await waitForHistoryEntry(thread, entryId, request.signal);
      if (request.signal.aborted || currentSessionRef.current !== owner) throw new DOMException('定位已取消', 'AbortError');
      centeringEntryRef.current = true;
      follow.center(target);
      centeringEntryRef.current = false;
    } finally {
      if (locateRequest.current === request) locatingEntry.current = undefined;
      signal.removeEventListener('abort', abort);
    }
  }, [onLocateAnnotation, resetReading, sessionId, follow]);

  useLayoutEffect(restoreReadingPosition);
  const loadOlderAtBoundary = useCallback(() => {
    const thread = threadRef.current, current = currentHistory.current;
    if (!onLoadHistory || !visibleRef.current || !thread || thread.clientHeight <= 0) return;
    if (thread.scrollTop >= 160) {
      lastOlderRequest.current = undefined;
      return;
    }
    if (!olderReadIntent.current || follow.intent === 'follow' || follow.hasViewProtection || locatingEntry.current || centeringEntryRef.current || loadRequests.current.size > 0
      || !current?.hasOlder || current.loading || current.error || current.windows.some(window => window.contextState && window.contextState !== 'ready')
      || !thread.querySelector('[data-history-edge="older"] > button')) return;
    const edge = olderHistoryEdge(current);
    const previous = lastOlderRequest.current;
    const foldedEarlierProcess = thread.querySelector('[data-process-edge="bottom"][data-process-earlier="true"][aria-expanded="false"]');
    // Prepended rows in a folded process can advance the cursor without
    // moving the viewport. Wait for fresh input before loading another page.
    if (previous && previous.owner === edge.owner && (foldedEarlierProcess
      || (previous.windowId === edge.windowId && previous.firstEntryId === edge.firstEntryId))) return;
    void loadHistory(edge.windowId).catch(() => {});
  }, [loadHistory, onLoadHistory, follow]);
  useLayoutEffect(() => { checkOlderBoundary.current = loadOlderAtBoundary; loadOlderAtBoundary(); });
  useEffect(() => {
    const thread = threadRef.current;
    if (!thread || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => checkOlderBoundary.current());
    observer.observe(thread);
    if (thread.firstElementChild) observer.observe(thread.firstElementChild);
    return () => observer.disconnect();
  }, [sessionId]);

  const jumpToLatest = useCallback(async () => {
    olderReadIntent.current = false;
    locateRequest.current?.abort();
    locatingEntry.current = undefined;
    const request = new AbortController(); locateRequest.current = request;
    const owner = sessionId;
    setJumpingToLatest(true);
    follow.beginNavigation();
    try {
      if (onReadLatestHistory) await onReadLatestHistory(request.signal);
      if (request.signal.aborted || currentSessionRef.current !== owner) return;
      if (locateRequest.current !== request) return;
      // Reader publication may be React-batched after its promise resolves.
      // Success belongs to the installed continuous tail, not the read promise.
      if (currentHistory.current?.atLatest === false) await new Promise<void>((resolve, reject) => {
        const cleanup = () => { if (latestInstallCheck.current === check) latestInstallCheck.current = undefined; request.signal.removeEventListener('abort', abort); };
        const abort = () => { cleanup(); reject(new DOMException('定位已取消', 'AbortError')); };
        const check = () => { if (currentHistory.current?.atLatest !== false) { cleanup(); resolve(); } };
        latestInstallCheck.current = check;
        request.signal.addEventListener('abort', abort, { once: true });
        if (request.signal.aborted) abort(); else check();
      });
      if (request.signal.aborted || currentSessionRef.current !== owner || locateRequest.current !== request) return;
      follow.latest();
    } catch (error) {
      if (!request.signal.aborted) onNotify('无法回到最新', error instanceof Error ? error.message : '请重试。', 'warning');
    } finally { if (locateRequest.current === request) { setJumpingToLatest(false); follow.endNavigation(); } }
  }, [onReadLatestHistory, onNotify, follow, sessionId]);

  const canAutoCollapse = useCallback(() => visibleRef.current && follow.canFollow, [follow]);
  useLayoutEffect(() => {
    if (!visible) automaticProcessRead.current?.request.abort();
    else follow.selectionChanged();
  }, [follow, visible]);
  useLayoutEffect(() => {
    const pending = automaticProcessRead.current;
    const latestTurn = activeTurnId ?? messages.at(-1)?.turnId;
    if (pending && latestTurn && latestTurn !== pending.turnId) pending.request.abort();
  }, [activeTurnId, messages]);
  useEffect(() => {
    const selected = () => follow.selectionChanged();
    document.addEventListener('selectionchange', selected);
    return () => document.removeEventListener('selectionchange', selected);
  }, [follow]);
  const readProcessEnd = useCallback(async (entryId: string, signal: AbortSignal, automatic: boolean, disclosureKey?: string) => {
    if (!onReadProcessEnd) return;
    signal.throwIfAborted();
    if (automatic && !canAutoCollapse()) throw new DOMException('阅读位置已改变', 'AbortError');
    locateRequest.current?.abort();
    const request = new AbortController(); locateRequest.current = request;
    if (automatic) automaticProcessRead.current = { request, turnId: messages.find(message => messageSourceEntryId(message) === entryId)?.turnId };
    const abort = () => request.abort();
    signal.addEventListener('abort', abort, { once: true });
    const thread = threadRef.current;
    const owner = sessionId;
    const clickedKey = automatic ? undefined : disclosureKey;
    const protection = follow.pendingDisclosure(clickedKey, true);
    let succeeded = false;
    const cancelForSelection = () => {
      if (automatic && !canAutoCollapse()) request.abort();
    };
    thread?.ownerDocument.addEventListener('selectionchange', cancelForSelection);
    // Do not let old DOM interests repopulate an aperture during its handoff.
    locatingEntry.current = entryId;
    try {
      await onReadProcessEnd(entryId, request.signal);
      request.signal.throwIfAborted();
      if (currentSessionRef.current !== owner) throw new DOMException('会话已切换', 'AbortError');
      if (locateRequest.current !== request) throw new DOMException('读取已取消', 'AbortError');
      if (thread) await waitForHistoryEntry(thread, entryId, request.signal);
      request.signal.throwIfAborted();
      succeeded = true;
      restoreReadingPosition();
    } finally {
      if (protection) follow.pendingDisclosure(clickedKey, false, !succeeded, protection);
      signal.removeEventListener('abort', abort);
      thread?.ownerDocument.removeEventListener('selectionchange', cancelForSelection);
      if (automaticProcessRead.current?.request === request) automaticProcessRead.current = undefined;
      if (locateRequest.current === request) { locatingEntry.current = undefined; locateRequest.current = undefined; }
    }
  }, [onReadProcessEnd, canAutoCollapse, sessionId, restoreReadingPosition, messages, follow]);

  const disclosureChoices = useMemo(() => savedState?.choices ?? new Map<string, boolean>(), [sessionId, savedState]);
  const locatingEntry = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!minimized) {
      setBodyReleased(false);
      return;
    }
    // Let the canvas paint the newly placed window before retiring the old
    // transcript. Recall mounts the current projection immediately.
    let releaseFrame = requestAnimationFrame(() => {
      releaseFrame = requestAnimationFrame(() => {
        const thread = threadRef.current;
        if (!thread || locatingEntry.current || latestInstallCheck.current) return;
        // Open output pages, customized code and live media have view state
        // that belongs to the mounted widget. Keep those readers intact.
        if (thread.querySelector([
          '.tool-output-page.is-open', '.tool-output__trigger:disabled', '.trace-card.is-expanded',
          '.code-card__body.is-expanded', '.code-card__body.is-wrapped',
          '[data-process-toggle][aria-busy="true"]', 'iframe', 'video', 'audio',
        ].join(', '))) return;
        locateRequest.current?.abort();
        locatingEntry.current = undefined;
        olderReadIntent.current = false;
        lastOlderRequest.current = undefined;
        touchPosition.current = undefined;
        follow.suspendBody();
        // An implicitly open running process can finish while minimized.
        // Keep it open if the reader's anchor belongs to it.
        const entryId = follow.intent === 'read' ? follow.anchor?.entryId : undefined;
        if (entryId) {
          const edge = [...thread.querySelectorAll<HTMLElement>('[data-process-expanded="true"] [data-process-edge="top"]')]
            .find(node => node.dataset.historyEntryAliases?.split(' ').includes(entryId));
          if (edge?.dataset.processKey) disclosureChoices.set(edge.dataset.processKey, true);
        }
        startTransition(() => setBodyReleased(true));
      });
    });
    return () => cancelAnimationFrame(releaseFrame);
  }, [disclosureChoices, follow, minimized]);
  const residenceFrame = useRef<number | undefined>(undefined);
  const reportResidence = useCallback(() => {
    if (!visibleRef.current || !onRetainHistory || residenceFrame.current !== undefined || currentSessionRef.current !== sessionId) return;
    residenceFrame.current = requestAnimationFrame(() => {
      residenceFrame.current = undefined;
      if (!visibleRef.current || currentSessionRef.current !== sessionId) return;
      const thread = threadRef.current;
      const drawerAnimations = [...thread?.querySelectorAll<HTMLElement>('.conversation-run__drawer') ?? []]
        .flatMap(drawer => drawer.getAnimations?.() ?? []);
      if (drawerAnimations.length) {
        // A moving drawer must not retire the contents it is revealing. Retry
        // with the settled DOM and current reading owner after finish/cancel.
        void Promise.allSettled(drawerAnimations.map(animation => animation.finished)).then(reportResidence);
        return;
      }
      if (!thread) return;
      if (locatingEntry.current) return;
      const interest: import('../lib/runtime-adapter').HistoryResidence = collectHistoryResidence(thread);
      if (currentHistory.current?.readingOwner !== readingOwner) return;
      interest.readingOwner = readingOwner;
      interest.followLatest = follow.canFollow;
      interest.anchorEntryId = follow.residenceAnchor?.entryId;
      interest.pinnedEntryIds.push(...follow.protectedEntryIds);
      if (locatingEntry.current) interest.pinnedEntryIds.push(locatingEntry.current);
      onRetainHistory(interest);
    });
  }, [onRetainHistory, readingOwner, sessionId, follow]);
  useLayoutEffect(reportResidence);
  useLayoutEffect(() => {
    const thread = threadRef.current;
    if (!thread) return;
    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(reportResidence);
    observer?.observe(thread);
    if (thread.firstElementChild) observer?.observe(thread.firstElementChild);
    thread.addEventListener('scroll', reportResidence);
    thread.addEventListener('focusin', reportResidence);
    thread.addEventListener('focusout', reportResidence);
    document.addEventListener('selectionchange', reportResidence);
    return () => {
      observer?.disconnect();
      thread.removeEventListener('scroll', reportResidence);
      thread.removeEventListener('focusin', reportResidence);
      thread.removeEventListener('focusout', reportResidence);
      document.removeEventListener('selectionchange', reportResidence);
      if (residenceFrame.current !== undefined) cancelAnimationFrame(residenceFrame.current);
      residenceFrame.current = undefined;
    };
  }, [reportResidence, sessionId]);

  useEffect(() => {
    const thread = threadRef.current;
    const column = thread?.querySelector('.thread-column');
    if (!thread || !column || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(restoreReadingPosition);
    const mutations = new MutationObserver(restoreReadingPosition);
    mutations.observe(column, {childList: true, subtree: true, attributes: true, attributeFilter: ['aria-expanded', 'inert', 'hidden', 'data-source-entry']});
    const release = () => { if (follow.userScrolling) follow.endInput(); };
    const trackTransition = (event: TransitionEvent) => {
      follow.coordinate(event.target instanceof Element && event.target.matches('.animated-disclosure'));
    };
    document.addEventListener('pointerup', release);
    document.addEventListener('pointercancel', release);
    thread.addEventListener('transitionrun', trackTransition);
    thread.addEventListener('transitionend', trackTransition);
    thread.addEventListener('transitioncancel', trackTransition);
    thread.addEventListener('load', restoreReadingPosition, true);
    thread.addEventListener('focusin', follow.focusChanged);
    thread.addEventListener('focusout', follow.focusChanged);
    document.fonts?.addEventListener('loadingdone', restoreReadingPosition);
    observer.observe(column);
    // Queue/composer animations resize the viewport without resizing messages.
    // Settle the same reading intent before paint, rather than on the next delta.
    observer.observe(thread);
    return () => {
      observer.disconnect();
      mutations.disconnect();
      document.removeEventListener('pointerup', release);
      document.removeEventListener('pointercancel', release);
      thread.removeEventListener('transitionrun', trackTransition);
      thread.removeEventListener('transitionend', trackTransition);
      thread.removeEventListener('transitioncancel', trackTransition);
      thread.removeEventListener('load', restoreReadingPosition, true);
      thread.removeEventListener('focusin', follow.focusChanged);
      thread.removeEventListener('focusout', follow.focusChanged);
      document.fonts?.removeEventListener('loadingdone', restoreReadingPosition);
    };
  }, [sessionId, restoreReadingPosition, follow]);

  useLayoutEffect(() => {
    if (!savedState) return;
    const saved = savedState.anchor;
    const entryId = saved?.entryId;
    const controller = new AbortController();
    if (saved && entryId && onLocateAnnotation) {
      void (async () => {
        try {
          await onLocateAnnotation(entryId, controller.signal);
          const thread = threadRef.current;
          if (!thread || controller.signal.aborted) return;
          await waitForHistoryEntry(thread, entryId, controller.signal);
          if (controller.signal.aborted) return;
          follow.read();
          restoreHistoryAnchor(thread, saved);
          follow.anchor = saved;
        } catch (error) {
          if (!controller.signal.aborted && !(error instanceof DOMException && error.name === 'AbortError')) {
            onNotify('无法恢复阅读位置', error instanceof Error ? error.message : '请重试。', 'warning');
          }
        }
      })();
    }
    return () => {
      controller.abort();
      const thread = threadRef.current;
      if (thread) savedState.anchor = captureHistoryAnchor(thread);
    };
  }, [sessionId, savedState]);

  return { mountTranscript: !minimized || !bodyReleased, latestVisible, centeringEntryRef, threadRef, touchPosition, locatedFocus,
    currentSessionRef, atLatestHistory, jumpingToLatest,
    olderReadIntent, checkOlderBoundary, follow, restoreReadingPosition,
    beginUserScroll, loadHistory, locateAnnotation, jumpToLatest, canAutoCollapse,
    readProcessEnd, disclosureChoices, restoreReconnectedReading };
}

function ConversationScroll({ reading, children }: { reading: ReturnType<typeof useConversationReading>; children: ReactNode }) {
  const { threadRef, follow, olderReadIntent, beginUserScroll,
    touchPosition, centeringEntryRef, checkOlderBoundary } = reading;
  return (
    <div
        className="thread-scroll"
        ref={threadRef}
        style={{ overflowAnchor: 'none', scrollBehavior: 'auto' }}
        onClickCapture={event => {
          // Only in-flow disclosures move the reading anchor. ARIA expanded
          // also describes floating file/annotation popovers that add no height.
          const button = (event.target as HTMLElement).closest<HTMLElement>('button[data-thread-disclosure]');
          if (!button || !event.currentTarget.contains(button)) return;
          follow.disclose(button);
          olderReadIntent.current = false;
        }}
        onWheel={event => {
          if (nestedScrollConsumes(event.target, event.currentTarget, event.deltaY)) return;
          if (!event.deltaY) return;
          beginUserScroll(event.deltaY > 0);
        }}
        onTouchStart={event => { touchPosition.current = event.touches[0]?.clientY; }}
        onTouchMove={event => {
          const y = event.touches[0]?.clientY, previous = touchPosition.current;
          touchPosition.current = y;
          if (y === undefined || previous === undefined || y === previous) return;
          const delta = previous - y;
          if (!nestedScrollConsumes(event.target, event.currentTarget, delta)) beginUserScroll(delta > 0);
        }}
        onPointerDown={event => {
          const thread = event.currentTarget;
          if (event.button !== 0 || event.target !== thread || thread.clientWidth <= 0 || thread.scrollHeight <= thread.clientHeight) return;
          const left = thread.getBoundingClientRect().left + thread.clientLeft;
          // A press on the native scrollbar takes ownership before it moves.
          // Empty margins inside the scrollport are ordinary clicks.
          if (event.clientX < left || event.clientX >= left + thread.clientWidth) follow.input('drag');
        }}
        onPointerUp={() => follow.endInput()}
        onPointerCancel={() => follow.endInput()}
        onTouchEnd={() => { touchPosition.current = undefined; follow.endInput(); }}
        onKeyDown={event => {
          const target = event.target;
          if (target instanceof Element && target.closest('input, textarea, select, button, a, [role="button"], [contenteditable="true"]')) return;
          const upward = ['ArrowUp', 'PageUp', 'Home'].includes(event.key) || (event.key === ' ' && event.shiftKey);
          if (nestedScrollConsumes(target, event.currentTarget, upward ? -1 : 1)) return;
          if (['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) beginUserScroll(['ArrowDown', 'PageDown', 'End'].includes(event.key) || (event.key === ' ' && !event.shiftKey));
        }}
        onScroll={(event) => {
          if (event.target !== event.currentTarget) return;
          if (centeringEntryRef.current) return;
          follow.scroll();
          if (follow.intent === 'read' && !follow.hasViewProtection) olderReadIntent.current = true;
          checkOlderBoundary.current();
        }}
      >
      {children}
    </div>
  );
}

export function AgentConversationView({ sessionId, agentName, reader, contentReader, projection, queue, queueCursor,
  onMoreQueue, readingState, onNotify, entryLocation, terminalWork, steerNextCursor, steerLoading, steerReadError, onMoreSteers }: {
  sessionId: string; agentName: string;
  reader: import('../lib/runtime-adapter').AgentConversationReader;
  contentReader: import('../lib/runtime-adapter').AgentContentReader;
  projection: import('../lib/runtime-adapter').RuntimeProjection;
  queue: QueuedPrompt[]; queueCursor: string | null;
  steerNextCursor?: string | null; steerLoading?: boolean; steerReadError?: string; onMoreSteers?: () => void;
  onMoreQueue: () => void; readingState: AgentReadingState; onNotify: MarkdownNotify;
  entryLocation?: { entryId: string; requestId: number };
  terminalWork?: { workId: string; workTitle: string | null; status: string; reason?: string | null };
}) {
  const onLoadHistory = useCallback(async (windowId?: string, direction?: 'older' | 'newer') => { await reader.readHistory(windowId, direction); }, [reader]);
  const onHydrateEntries = useCallback(async (ids: string[], includeReasoning?: boolean) => { await reader.hydrateEntries(ids, undefined, includeReasoning); }, [reader]);
  const onReadLatestHistory = useCallback(async (signal: AbortSignal) => { await reader.readLatestHistory(signal); }, [reader]);
  const onReadProcessEnd = useCallback(async (entryId: string, signal: AbortSignal) => { await reader.readProcessEnd(entryId, signal); }, [reader]);
  const onReadProcessPrompt = useCallback((id: string, signal: AbortSignal) => reader.readProcessPrompt(id, signal), [reader]);
  const onLocateAnnotation = useCallback(async (entryId: string, signal: AbortSignal) => { await reader.locateEntry(entryId, signal); }, [reader]);
  const onRetainHistory = useCallback((interest: import('../lib/runtime-adapter').HistoryResidence) => { reader.retainHistory(interest); }, [reader]);
  const reading = useConversationReading({ sessionId, history: projection.history, messages: projection.messages,
    activeTurnId: projection.activeTurnId, onLoadHistory, onReadLatestHistory, onReadProcessEnd,
    onRetainHistory, onLocateAnnotation, onNotify, savedState: readingState });
  useEffect(() => {
    if (!entryLocation) return;
    const request = new AbortController();
    void reading.locateAnnotation(entryLocation.entryId, request.signal).catch(error => {
      if (!request.signal.aborted) onNotify('无法定位任务', error instanceof Error ? error.message : '请重试。', 'warning');
    });
    return () => request.abort();
  }, [entryLocation?.entryId, entryLocation?.requestId, reading.locateAnnotation, onNotify]);
  const visibleQueue = queue.filter(item => !projection.canonicalInputs.some(input => input.inputSource?.queueItemId === item.queueItemId));
  const pending = visibleQueue.filter(item => item.deliveryMode === 'new-turn');
  const steers = visibleQueue.filter(item => item.deliveryMode === 'steer' && item.targetTurnId === projection.activeTurnId);
  return <HistoryDisclosureContext.Provider value={reading.disclosureChoices}>
    <HistoryHydrationContext.Provider value={onHydrateEntries}>
      <div className="agent-conversation-reader">
        <div className="agent-conversation-history">
        <AnnotationReader owner={reading.threadRef} onLocate={reading.locateAnnotation} onNotify={onNotify}>
        <ConversationScroll reading={reading}>
          <div className="thread-column conversation-transcript">
            {projection.initialContextBase?.base_kind === 'SNAPSHOT' && <ContextCompactionDivider inherited />}
            {projection.history && !projection.messages.length && (projection.history.loading || projection.history.error) && <div className="history-boundary" role="status">
              {projection.history.loading ? '正在读取最近记录…' : projection.history.error}
              {projection.history.error && <button type="button" onClick={() => void reading.loadHistory().catch(() => {})}>重试</button>}
            </div>}
            <ConversationMessages history={projection.history} onLoadHistory={reading.loadHistory}
              messages={projection.messages} interruptionNotices={projection.interruptionNotices}
              activeTurnId={projection.activeTurnId} isRunning={projection.isRunning} assistantLabel={agentName}
              outputOwnerKey={sessionId} onReadToolOutput={contentReader.readToolOutput}
              onReadPromptImage={contentReader.readPromptImage} onNotify={onNotify}
              onReadVisualization={contentReader.readVisualizationContent}
              onReadVisualizationThumbnail={contentReader.readVisualizationThumbnail}
              contextCompactionInProgress={reading.atLatestHistory && projection.liveControl?.compaction_in_progress === true}
              canAutoCollapse={reading.canAutoCollapse}
              onReadProcessEnd={reading.readProcessEnd} onReadProcessPrompt={onReadProcessPrompt} onProcessLayout={reading.restoreReadingPosition}
              focusedEntry={reading.locatedFocus} />
            {reading.atLatestHistory && <ProviderRetryStatus retry={projection.providerRetry} />}
            {reading.atLatestHistory && projection.isRunning && projection.activeTurnId
              && !projection.messages.some(message => message.role === 'assistant' && message.turnId === projection.activeTurnId && !isEmptyLiveAssistant(message))
              && <article className="assistant-turn assistant-turn--operational assistant-turn--run-start" aria-label={`${agentName} 处理状态`}>
                <AssistantHeading message={{id:'agent-preparing', role:'assistant', time:'', body:''}} response={false} label={agentName} />
                <div className="assistant-progress" role="status"><i />正在处理…</div>
              </article>}
            {reading.atLatestHistory && steers.map(item => <div key={item.queueItemId} data-queue-item-id={item.queueItemId}>
              <UserMessage message={{ id: item.queueItemId, role: 'user', userKind: 'steer', inputOrigin: item.inputOrigin, scheduledInput: item.scheduledInput, cellOutput: item.cellOutput, inputSource: { identityKind: 'queue', ...item }, body: promptContentTextProjection(item.content), promptContent: item.content, time: '' }}
                {...pendingSteerSender(item)} onReadPromptImage={contentReader.readPromptImage} onNotify={onNotify} />
            </div>)}
            {reading.atLatestHistory && steerReadError && <div role="status">补充输入刷新失败：{steerReadError}</div>}
            {reading.atLatestHistory && steerNextCursor && onMoreSteers && <button type="button" disabled={steerLoading} onClick={onMoreSteers}>加载更多补充输入</button>}
            <div data-thread-tail-end="" aria-hidden="true" />
          </div>
        </ConversationScroll>
        </AnnotationReader>
        {(!reading.latestVisible || !reading.atLatestHistory) && <button className="jump-to-bottom" disabled={reading.jumpingToLatest} onClick={() => void reading.jumpToLatest()}>回到最新</button>}
        </div>
        <div className="agent-conversation-queue">
          {projection.todo && <TodoDock todo={projection.todo} interactionOpen={false} onLayoutChange={reading.restoreReadingPosition} />}
          {terminalWork && <article data-queue-item-id={terminalWork.workId} tabIndex={-1}>
            <strong className="agent-work-title" title={terminalWork.workId}>{workTitle(terminalWork.workTitle)}</strong><span>任务已结束</span><small className="agent-conversation-queue__status">{terminalWork.status === 'stopped' ? '已停止' : terminalWork.status === 'completed' ? '已完成' : terminalWork.status}{terminalWork.reason ? `：${terminalWork.reason}` : ''}</small>
          </article>}
          <AnimatedPromptQueue>
            {pending.map(item => <article key={item.queueItemId} data-queue-item-id={item.queueItemId} tabIndex={-1}>
              <CornerDownRight size={13} aria-hidden="true" />
              <div className="composer-queue__body">{item.inputOrigin === 'AGENT_INSTRUCTION' && <strong className="agent-work-title" title={item.queueItemId}>{workTitle(item.workTitle)}</strong>}{item.contentUnavailable ? <p>正文暂时无法读取。</p> : <PromptContentView content={item.content} variant="queue" onReadImage={contentReader.readPromptImage} />}
                <small className="agent-conversation-queue__status">{item.waitingOn?.length ? `等待依赖：${item.waitingOn.join('、')}` : '排队中'}</small></div>
            </article>)}
            {queueCursor && <button key="queue-more" type="button" onClick={onMoreQueue}>加载更多排队任务</button>}
          </AnimatedPromptQueue>
        </div>
      </div>
    </HistoryHydrationContext.Provider>
  </HistoryDisclosureContext.Provider>;
}

export function WorkbenchView({
  history, readingPositionRef, retainedHistory, onLoadHistory, onReadLatestHistory, onReadProcessEnd, onReadProcessPrompt, onHydrateEntries, onRetainHistory,
  workspace,
  session,
  messages,
  interruptionNotices,
  contextCompaction,
  contextCompactionInProgress = false,
  initialContextBase,
  onFork,
  todo,
  activePlanMode,
  isRunning,
  providerRetry,
  activeTurnId,
  manualCompactionCommandId,
  inspectorOpen,
  queuedCount,
  queuedPrompts,
  steerNextCursor, steerLoading, steerReadError, onLoadMoreSteers,
  localSubmissions,
  queueActions,
  onQueueAction,
  onQueueActionHandled,
  runtimeStatus,
  runtimeError,
  runtimeErrorDetails,
  runtimeRecoveryBlocked = false,
  modelConfigurations,
  modelCatalogLoading = false,
  modelCallBinding,
  suggestion,
  onReadContextUsage,
  contextUsageRevision = 0,
  interaction,
  toolDecisionPending = false,
  canControl,
  historyOnly = false,
  runtimeClosing = false,
  runtimeCloseFailed = false,
  isObserver,
  workspaceAvailability,
  workspaceRecoveryBusy = false,
  workspaceRecoveryError,
  onRestoreWorkspace,
  onRecheckWorkspace,
  permission,
  skills,
  onReconnect,
  onTakeControl,
  onToggleInspector,
  onOpenModelSettings,
  onModelCallBindingChange,
  onSend,
  onStop,
  stopControl,
  onCompact,
  onRenameSession,
  onOpenScheduledTask,
  onReopenRuntime,
  onCloseSession,
  runtimeReopenBusy,
  onReadInteraction,
  onResolveInteraction,
  outputOwnerKey,
  onReadToolOutput,
  onReadPromptImage,
  onReadVisualization = unavailableVisualization,
  onReadVisualizationThumbnail,
  promptDraftStore: draftStore,
  onLocateAnnotation,
  onCompletePaths,
  onListMcpPrompts,
  onPreviewMcpPrompt,
  onNotify,
  onPermissionChange,
}: WorkbenchViewProps) {
  const { focused, visible, minimized, inCanvas } = useSessionCanvasWindow();
  const windowActive = focused && visible;
  const windowActiveRef = useRef(windowActive);
  windowActiveRef.current = windowActive;
  // The editor and open skill menu own text updates. The surrounding history
  // only needs these current-session admission/control primitives.
  const draft = {
    hasContent: useSyncExternalStore(draftStore.subscribe,
      () => draftStore.summary(session.id).hasContent, () => draftStore.summary(session.id).hasContent),
    pendingFiles: useSyncExternalStore(draftStore.subscribe,
      () => draftStore.summary(session.id).pendingFiles, () => draftStore.summary(session.id).pendingFiles),
    failedFiles: useSyncExternalStore(draftStore.subscribe,
      () => draftStore.summary(session.id).failedFiles, () => draftStore.summary(session.id).failedFiles),
  };
  const acceptedDraftView = useRef<AcceptedDraftView>(undefined);
  const submittedChoices = useRef<ComposerChoices>(undefined);
  const selectPermission = useCallback((value: PermissionMode) => {
    if (submittedChoices.current) submittedChoices.current.permission = false;
    onPermissionChange(value);
  }, [onPermissionChange]);
  const [planRequests, setPlanRequests] = useState<Record<string, boolean>>({});
  const requestPlan = planRequests[session.id] ?? false;
  const setRequestPlan = useCallback((value: boolean | ((current: boolean) => boolean)) => {
    if (submittedChoices.current) submittedChoices.current.plan = false;
    setPlanRequests(current => ({ ...current, [session.id]: typeof value === 'function' ? value(current[session.id] ?? false) : value }));
  }, [session.id]);
  const [submitting, setSubmitting] = useState(false);
  const [promptPanelOpen, setPromptPanelOpen] = useState(false);
  const [welcomeState, setWelcomeState] = useState({ sessionId: session.id, started: false });
  if (welcomeState.sessionId !== session.id) {
    setWelcomeState({ sessionId: session.id, started: false });
  }
  const welcomeDeparture = useRef<{ sessionId: string; top: number } | null>(null);
  const [compacting, setCompacting] = useState(false);
  const compactionBusy = compacting || contextCompactionInProgress;
  const directoryReadOnly = workspaceAvailability?.outcome === 'MISSING' || workspaceAvailability?.outcome === 'UNAVAILABLE';
  const readOnlyDock = isObserver || directoryReadOnly || historyOnly || runtimeClosing || runtimeCloseFailed;
  const sessionStatusLabel = runtimeCloseFailed ? '暂时无法接入' : runtimeClosing ? '任务仍在停止' : isObserver ? '观察中'
    : workspaceAvailability?.outcome === 'MISSING' ? '目录丢失'
    : workspaceAvailability?.outcome === 'UNAVAILABLE' ? '目录不可用'
    : session.status === 'running' ? '进行中'
    : session.status === 'completed' ? '已完成'
    : session.status === 'interrupted' ? '已中断' : undefined;
  const [sessionActionsOpen, setSessionActionsOpen] = useState(false);
  const [permissionOpen, setPermissionOpen] = useState(false);
  const [skillOpen, setSkillOpen] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [menuSession, setMenuSession] = useState(session.id);
  if (menuSession !== session.id) {
    setMenuSession(session.id);
    setSessionActionsOpen(false);
    setAddOpen(false);
    setSkillOpen(false);
  }
  const addTrigger = useRef<HTMLButtonElement>(null);
  const addMenu = useRef<HTMLDivElement>(null);
  const [modelOpen, setModelOpen] = useState(false);
  const [reasoningOpen, setReasoningOpen] = useState(false);
  const [previousCanControl, setPreviousCanControl] = useState(canControl);
  if (previousCanControl !== canControl) {
    setPreviousCanControl(canControl);
    if (!canControl) {
      setSessionActionsOpen(false); setAddOpen(false); setSkillOpen(false);
      setPermissionOpen(false); setModelOpen(false); setReasoningOpen(false);
    }
  }
  const [modelBindingSave, setModelBindingSave] = useState<{ sessionId: string; modelName: string } | null>(null);
  const pendingModelBinding = modelBindingSave?.sessionId === session.id ? modelBindingSave : null;
  const modelBindingBusy = Boolean(pendingModelBinding);
  const [preparingQueueEdit, setPreparingQueueEdit] = useState<string>();
  const [jumpBottom, setJumpBottom] = useState(126);
  const [queueVisibleItems, setQueueVisibleItems] = useState(5);
  const workbenchRef = useRef<HTMLElement>(null);
  const sessionActionsRef = useRef<HTMLDivElement>(null);
  const sessionActionsTriggerRef = useRef<HTMLButtonElement>(null);
  const composerWrapRef = useRef<HTMLDivElement>(null);
  const composerEditorRef = useRef<HTMLDivElement>(null);
  const [acceptedDraftLayout, setAcceptedDraftLayout] = useState<{ sessionId: string; height: number; restoreFocus: boolean } | null>(null);
  if (acceptedDraftLayout && acceptedDraftLayout.sessionId !== session.id) {
    setAcceptedDraftLayout(null);
  }
  const budgetInputRef = useRef<HTMLInputElement>(null);
  const handledQueueActions = useRef(new Set<string>());
  const queueClicks = useRef(new Set<string>());
  const activeQueueActions = queueActions.filter(item => item.sessionId === session.id);
  const pendingEditRestoration = activeQueueActions.find(item => item.kind === 'edit' && item.status === 'accepted' && !item.handled);
  // If another draft exists despite the reservation, keep both texts and let
  // the user finish/clear that draft. The accepted edit restores once empty.
  const editRestoreConflict = pendingEditRestoration && draft.hasContent;
  const editingQueue = preparingQueueEdit?.startsWith(`${session.id}:`) === true
    || activeQueueActions.some(item => item.kind === 'edit' && (
    ['submitting', 'unknown'].includes(item.status)
    || (item.status === 'accepted' && !item.handled && !draft.hasContent)
    ));
  const canonicalSubmission = (item: LocalPromptSubmission) => messages.some(message => message.inputSource?.commandId === item.commandId
    && (!item.queueItemId || message.inputSource.queueItemId === item.queueItemId));
  const inlineSubmissions = localSubmissions.filter(item => !canonicalSubmission(item) && item.displayAsMessage
    && item.deliveryMode === 'new-turn' && item.outcomeCode !== 'USER_REDIRECTED_TO_STEER');
  const terminalQueueIds = new Set(localSubmissions.filter(item => ['cancelled', 'rejected', 'consumed'].includes(item.status))
    .map(item => item.queueItemId));
  for (const action of activeQueueActions) if (action.status === 'accepted') terminalQueueIds.add(action.source.queueItemId);
  for (const message of messages) if (message.inputSource?.queueItemId) terminalQueueIds.add(message.inputSource.queueItemId);
  const newTurnQueue = queuedPrompts.filter(item => item.deliveryMode === 'new-turn');
  const pendingQueue = newTurnQueue.filter(item => !terminalQueueIds.has(item.queueItemId));
  const admittedIdleSubmission = pendingQueue.find(queued => inlineSubmissions.some(item =>
    ['sending', 'synchronizing', 'queued'].includes(item.status) && queued.commandId === item.commandId
    && (!item.queueItemId || queued.queueItemId === item.queueItemId)));
  const admittedIdleQueueId = admittedIdleSubmission?.queueItemId;
  const [shownIdleQueueId, setShownIdleQueueId] = useState<string>();
  const canDeferIdleQueue = pendingQueue.length === 1 && queuedCount <= 1
    && history?.atLatest !== false && runtimeStatus === 'online'
    && !readOnlyDock && !interaction && !compactionBusy && !manualCompactionCommandId;
  // An idle send often crosses the durable queue within a single queue animation.
  // Keep its inline bubble through that handoff. A row still waiting after
  // this visual grace period gets the ordinary queue controls.
  useEffect(() => {
    if (!admittedIdleQueueId || shownIdleQueueId === admittedIdleQueueId) return;
    if (!canDeferIdleQueue) {
      setShownIdleQueueId(admittedIdleQueueId);
      return;
    }
    const reveal = setTimeout(() => setShownIdleQueueId(admittedIdleQueueId), PROMPT_QUEUE_TRANSITION_MS);
    return () => clearTimeout(reveal);
  }, [admittedIdleQueueId, canDeferIdleQueue, shownIdleQueueId]);
  const deferredQueueId = canDeferIdleQueue && admittedIdleQueueId !== shownIdleQueueId ? admittedIdleQueueId : undefined;
  const visibleQueue = pendingQueue.filter(item => item.queueItemId !== deferredQueueId);
  const queuedDisplayCount = Math.max(0, queuedCount - newTurnQueue.length + visibleQueue.length);
  const conversationSubmissions = inlineSubmissions.filter(item => !visibleQueue.some(queued =>
    queued.commandId === item.commandId && (!item.queueItemId || queued.queueItemId === item.queueItemId)));
  const preparingSubmission = !isRunning && runtimeStatus === 'online'
    && conversationSubmissions.find(item => ['synchronizing', 'queued'].includes(item.status));
  const awaitingFirstActivity = isRunning && runtimeStatus === 'online' && activeTurnId && !interaction
    && !messages.some(message => message.role === 'assistant' && message.turnId === activeTurnId && !isEmptyLiveAssistant(message));
  const pendingSteers = queuedPrompts.filter(item => item.deliveryMode === 'steer' && item.targetTurnId === activeTurnId
    && !messages.some(message => message.userKind === 'steer'
      && message.inputSource?.queueItemId === item.queueItemId));
  for (const action of activeQueueActions) {
    const delivery = action.receipt?.promptDelivery;
    if (action.kind !== 'send' || action.status !== 'accepted' || !delivery
      || !['PENDING', 'CONSUMED'].includes(delivery.queueStatus)) continue;
    const consumed = messages.some(message => message.userKind === 'steer'
      && message.inputSource?.commandId === action.commandId
      && message.inputSource.queueItemId === delivery.queueItemId);
    if (consumed || pendingSteers.some(item => item.commandId === action.commandId && item.queueItemId === delivery.queueItemId)) continue;
    pendingSteers.push({ ...action.source, queueItemId: delivery.queueItemId,
      sourceKind: 'command', commandId: action.commandId, deliveryMode: 'steer', targetTurnId: action.targetTurnId,
      submittedAt: action.submittedAt });
  }
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
    for (const action of queueActions) {
      if (action.sessionId !== session.id || action.kind === 'send' || action.status !== 'accepted'
        || action.handled || handledQueueActions.current.has(action.commandId)) continue;
      if (action.kind === 'edit') {
        // Editing reserves the empty composer until the exact cancellation is
        // known. Never overwrite a draft, including one restored by another action.
        if (draft.hasContent || !action.restoredContent) continue;
        if (!draftStore.restoreIfEmpty(session.id, action.restoredContent)) continue;
        if (action.source.requestedPermission) selectPermission(action.source.requestedPermission);
        setRequestPlan(false);
      }
      handledQueueActions.current.add(action.commandId);
      onQueueActionHandled(action.commandId);
      requestAnimationFrame(() => {
        if (!windowActiveRef.current || !workbenchRef.current) return;
        const next = queuedPrompts.filter(item => item.deliveryMode === 'new-turn'
          && compareSequence(item.sequence, action.source.sequence) > 0 && visibleQueue.some(visible => visible.queueItemId === item.queueItemId))[0];
        const button = action.kind === 'delete' && next
          ? [...(composerWrapRef.current?.querySelectorAll<HTMLButtonElement>('button[data-delete-queue]') ?? [])]
            .find(item => item.dataset.deleteQueue === next.queueItemId)
          : undefined;
        if (button) button.focus();
        else {
          draftStore.focus(session.id, action.kind === 'edit' ? 'end' : undefined);
        }
      });
    }
    });
    return () => cancelAnimationFrame(frame);
  }, [draft.hasContent, draftStore, selectPermission, onQueueActionHandled,
    queueActions, queuedPrompts, session.id, setRequestPlan, visibleQueue]);

  const queueAction = async (item: QueuedPrompt, kind: QueuedPromptAction['kind']) => {
    if ((kind === 'send' && (item.sourceKind !== 'command' || item.inputOrigin === 'SCHEDULED_TASK')) || (kind === 'edit' && item.sourceKind !== 'command' && item.inputOrigin !== 'SCHEDULED_TASK') || !canControl || isObserver || editingQueue || queueClicks.current.has('composer-edit') || queueClicks.current.has(item.queueItemId)) return;
    if (kind === 'edit' && (draft.hasContent || submitting)) {
      onNotify('请先处理当前草稿', '当前草稿和排队输入都会保留。');
      return;
    }
    if (kind === 'edit') queueClicks.current.add('composer-edit');
    queueClicks.current.add(item.queueItemId);
    const preparationOwner = `${session.id}:${item.queueItemId}`;
    if (kind === 'edit') setPreparingQueueEdit(preparationOwner);
    try { await onQueueAction(item, kind); }
    finally {
      queueClicks.current.delete(item.queueItemId);
      if (kind === 'edit') {
        queueClicks.current.delete('composer-edit');
        setPreparingQueueEdit((current) => current === preparationOwner
          ? undefined
          : current);
      }
    }
  };
  const restoreConflictId = editRestoreConflict ? pendingEditRestoration.commandId : undefined;
  const notifiedRestoreConflict = useRef<string>(undefined);
  useEffect(() => {
    if (!restoreConflictId || notifiedRestoreConflict.current === restoreConflictId) return;
    notifiedRestoreConflict.current = restoreConflictId;
    onNotify('请先处理当前草稿', '已取消排队的原文会在草稿清空后恢复。');
  }, [restoreConflictId, onNotify]);

  // Only confirmed pending rows occupy queue positions. Local submissions
  // remain available to reconciliation and canonical-content hydration.
  const composerQueue = (
    <AnimatedPromptQueue key={session.id} maxVisibleItems={queueVisibleItems}
      unloadedCount={Math.max(0, queuedDisplayCount - visibleQueue.length)}>
      {visibleQueue.map(queued => {
        const QueueIcon = queued.inputOrigin === 'SCHEDULED_TASK' ? AlarmClock
          : queued.sourceKind === 'command' ? CornerDownRight : Bot;
        const queueIconLabel = queued.inputOrigin === 'SCHEDULED_TASK' ? '定时输入'
          : queued.sourceKind === 'command' ? '人类输入' : '助手输入';
        const action = activeQueueActions.find(action => action.source.queueItemId === queued.queueItemId
          && ['submitting', 'unknown'].includes(action.status));
        const busyKind = action?.kind ?? (preparingQueueEdit === `${session.id}:${queued.queueItemId}` ? 'edit' : undefined);
        const busy = Boolean(busyKind);
        const canSendQueued = Boolean(queued.sourceKind === 'command' && queued.inputOrigin !== 'SCHEDULED_TASK'
          && !busy && !editingQueue && canControl && (isRunning || interaction?.kind === 'plan-draft'));
        const canEditQueued = Boolean((queued.sourceKind === 'command' || queued.inputOrigin === 'SCHEDULED_TASK')
          && !busy && !editingQueue && canControl);
        const canDeleteQueued = !busy && !editingQueue && canControl;
        return <article key={queued.sourceKind === 'command' ? queued.commandId : queued.queueItemId}
          data-queue-item-id={queued.queueItemId} data-command-id={queued.commandId} aria-busy={busy}>
          <QueueIcon size={13} role="img" aria-label={queueIconLabel} />
          <div className="composer-queue__body">
            {queued.contentUnavailable ? <p role="status">输入正文暂时无法完整读取，正在核对…</p>
              : <PromptContentView content={queued.content} variant="queue" markdown={queued.sourceKind !== 'command'} onNotify={onNotify} onReadImage={onReadPromptImage} />}
          </div>
          <div className="composer-queue__actions">
            <QueueActionButton icon={Copy} label="复制" tooltip="复制"
              onClick={() => { void writeClipboardText(promptContentTextProjection(queued.content)).then(() => onNotify('已复制输入'), () => onNotify('无法复制输入')); }} />
            {!isObserver && (canEditQueued || busyKind === 'edit') && <QueueActionButton icon={Pencil} label="编辑" tooltip="编辑" busy={busyKind === 'edit'}
              onClick={() => { void queueAction(queued, 'edit'); }} />}
            {!isObserver && (canDeleteQueued || busyKind === 'delete') && <QueueActionButton icon={Trash2} label="删除" tooltip="删除" deleteQueueId={queued.queueItemId} busy={busyKind === 'delete'}
              onClick={() => { void queueAction(queued, 'delete'); }} />}
            {!isObserver && (canSendQueued || busyKind === 'send') && <QueueActionButton icon={CornerDownLeft} label="发送" tooltip="发送" busy={busyKind === 'send'}
              onClick={() => { void queueAction(queued, 'send'); }} />}
          </div>
        </article>;
      })}
    </AnimatedPromptQueue>
  );
  const selectedModel = modelConfigurations.find((item) => item.id === modelCallBinding?.connection_id);
  const modelBindingMissing = Boolean(modelCallBinding && !selectedModel);
  const modelLabel = modelBindingMissing ? '模型配置已删除' : selectedModel?.display_name ?? selectedModel?.model_id ?? '选择模型';
  const modelSaveStatus = pendingModelBinding ? `正在保存模型配置：${pendingModelBinding.modelName}` : undefined;
  const modelPending = modelCatalogLoading && selectedModel?.source === 'models_dev' && selectedModel.status !== 'ready';
  const modelReady = Boolean(
    modelCallBinding
    && selectedModel?.status === 'ready'
    && (selectedModel.authentication === 'none' || selectedModel.credential_configured),
  );
  const hasCanonicalHistory = Boolean(history?.hasOlder || history?.windows.some(window => window.entryIds?.length));
  const welcome = Boolean(!hasCanonicalHistory && !history?.loading && session.id && !readOnlyDock && messages.length === 0
    && !isRunning && localSubmissions.length === 0 && queuedPrompts.length === 0
    && !interaction && initialContextBase?.base_kind !== 'SNAPSHOT' && !contextCompaction
    && session.status !== 'interrupted' && runtimeStatus === 'online'
    && !(welcomeState.sessionId === session.id && welcomeState.started));
  const hasCompactionContext = hasCanonicalHistory || messages.length > 0 || isRunning
    || initialContextBase?.base_kind === 'SNAPSHOT' || Boolean(contextCompaction);
  useEffect(() => {
    if (!sessionActionsOpen || !windowActive) return;
    const outside = (event: PointerEvent) => {
      if (event.target instanceof Node && !sessionActionsRef.current?.contains(event.target)) {
        setSessionActionsOpen(false);
      }
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || event.defaultPrevented) return;
      setSessionActionsOpen(false);
      sessionActionsTriggerRef.current?.focus();
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [sessionActionsOpen, windowActive]);
  useLayoutEffect(() => {
    const departure = welcomeDeparture.current;
    if (welcome || !departure) return;
    welcomeDeparture.current = null;
    const composer = composerWrapRef.current;
    if (!composer || departure.sessionId !== session.id) return;
    const offset = departure.top - composer.getBoundingClientRect().top;
    const animation = composer.animate?.([
      { transform: `translateY(${offset}px)` }, { transform: 'translateY(0)' },
    ], { duration: 560, easing: 'cubic-bezier(.22, 1, .36, 1)' });
    return () => animation?.cancel();
  }, [welcome, session.id]);

  useLayoutEffect(() => {
    if (addOpen && windowActiveRef.current) addMenu.current?.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus({ preventScroll: true });
  }, [addOpen, skillOpen]);
  useEffect(() => {
    if (!windowActive || (!addOpen && !modelOpen && !reasoningOpen && !skillOpen && !permissionOpen)) return;
    const close = () => {
      setAddOpen(false); setModelOpen(false); setReasoningOpen(false);
      setSkillOpen(false); setPermissionOpen(false);
    };
    const outside = (event: PointerEvent) => {
      if (event.target instanceof Node && !composerWrapRef.current?.contains(event.target)) close();
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || event.defaultPrevented) return;
      close();
      if (addOpen) addTrigger.current?.focus();
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [addOpen, modelOpen, reasoningOpen, skillOpen, permissionOpen, windowActive]);
  const reading = useConversationReading({ sessionId: session.id, visible, minimized, history,
    onLoadHistory, onReadLatestHistory, onReadProcessEnd, onRetainHistory, onLocateAnnotation,
    onNotify, messages, activeTurnId });
  const {follow, threadRef, restoreReconnectedReading} = reading;
  useImperativeHandle(readingPositionRef, () => ({
    capture() {
      if (follow.intent === 'follow' && history?.atLatest !== false && !follow.hasViewProtection) return;
      const held = follow.residenceAnchor;
      const anchor = held?.entryId ? held : threadRef.current && captureHistoryAnchor(threadRef.current);
      if (anchor?.entryId) return {...anchor};
    },
    restore: restoreReconnectedReading,
  }), [follow, history?.atLatest, threadRef, restoreReconnectedReading]);
  const { latestVisible, locatedFocus, atLatestHistory, jumpingToLatest,
    restoreReadingPosition, loadHistory, locateAnnotation, jumpToLatest,
    canAutoCollapse, readProcessEnd, disclosureChoices } = reading;


  const insertSkill = useCallback((name: string) => {
    if (editingQueue || queueClicks.current.has('composer-edit')) return;
    if (splitSkillReferences(draftStore.summary(session.id).text).some(reference => typeof reference !== 'string' && reference.name === name)) return;
    draftStore.insertSkillReference(session.id, name);
    setSkillOpen(false);
    setAddOpen(false);
    window.requestAnimationFrame(() => {
      if (windowActiveRef.current && workbenchRef.current) draftStore.focus(session.id);
    });
  }, [draftStore, editingQueue, session.id]);

  const fileEntryBlocked = !canControl || isObserver || runtimeStatus !== 'online' || editingQueue || submitting;
  const fileDrop = useWorkbenchFileDrop({ sessionId: session.id, store: draftStore,
    blocked: () => fileEntryBlocked || queueClicks.current.has('composer-edit'), notify: onNotify });
  const pickerCurrent = useRef({ sessionId: session.id, blocked: fileEntryBlocked });
  pickerCurrent.current = { sessionId: session.id, blocked: fileEntryBlocked };
  const windowsFileInput = useRef<HTMLInputElement>(null);
  const windowsFileSession = useRef<string | null>(null);
  const openFilePicker = (directory: boolean) => {
    if (fileEntryBlocked || queueClicks.current.has('composer-edit')) return;
    const selectedSession = session.id;
    setAddOpen(false);
    const host = desktopHost();
    if (!host) { onNotify('文件未加入草稿', '请从 Pulsara 桌面应用选择本机文件。', 'warning'); return; }
    if (host.platform === 'win32' && !directory) {
      windowsFileSession.current = selectedSession;
      windowsFileInput.current?.click();
      return;
    }
    void (directory ? host.chooseDirectory().then(path => path ? [path] : []) : host.chooseFiles()).then(paths => {
      if (!paths.length || !workbenchRef.current) return;
      if (pickerCurrent.current.sessionId !== selectedSession || pickerCurrent.current.blocked || queueClicks.current.has('composer-edit')) {
        onNotify('文件未加入草稿', '会话已切换或输入框暂不可编辑，请重新选择。', 'warning'); return;
      }
      draftStore.insertPaths(selectedSession, paths, directory, 'end', windowActiveRef.current);
    }).catch(error => {
      if (workbenchRef.current) onNotify('文件未加入草稿', error instanceof Error ? error.message : '请选择文件后重试。', 'warning');
    });
  };
  const updateJumpPosition = useCallback(() => {
    const workbench = workbenchRef.current;
    const composer = composerWrapRef.current;
    if (!workbench || !composer) return;
    const maximum = Math.max(12, Math.floor(workbench.clientHeight - 105));
    const queue = composer.querySelector<HTMLElement>('.composer-queue');
    const todoTrigger = composer.querySelector<HTMLElement>('.todo-dock__trigger');
    const todoPopover = composer.querySelector<HTMLElement>('.todo-dock__popover');
    if (queue) {
      // The queue grows into the conversation's available space. Only scroll
      // once the editor, TODO dock, and the existing topbar/latest-button
      // reserve would otherwise be pushed outside the workbench.
      const otherComposerHeight = composer.offsetHeight - queue.offsetHeight;
      // An open TODO list protrudes above the dock. Measure its natural
      // CSS-bounded size first: reusing its previously clipped height would
      // let a tall queue squeeze the list to zero and prevent its recovery.
      let todoSpace = 0;
      if (todoTrigger && todoPopover) {
        todoPopover.style.maxHeight = 'none';
        todoSpace = todoPopover.offsetHeight + 9 + 12;
      }
      const availableHeight = Math.max(0, maximum - otherComposerHeight - todoSpace);
      queue.style.setProperty('--composer-queue-available-height', `${availableHeight}px`);
      if (workbench.clientHeight > 0 && queue.clientWidth > 0) {
        const capacity = queuePreviewCapacity(availableHeight, queue.clientWidth);
        setQueueVisibleItems(current => current === capacity ? current : capacity);
      }
    }
    const composerTop = composer.getBoundingClientRect().top;
    if (todoTrigger && todoPopover) {
      // Keep the scrollable TODO list below the topbar and leave room for the
      // latest button (the same 105px ceiling used below), plus its 12px gap.
      const popoverBottom = composer.offsetTop + todoTrigger.getBoundingClientRect().top - composerTop - 9;
      todoPopover.style.maxHeight = `${Math.max(0, popoverBottom - (workbench.clientHeight - maximum) - 12)}px`;
    }
    let protrusion = 0;
    for (const element of composer.querySelectorAll<HTMLElement>('.todo-dock__trigger, .todo-dock__popover')) {
      protrusion = Math.max(protrusion, composerTop - element.getBoundingClientRect().top);
    }
    // The composer is a direct positioned child of the workbench. offsetTop
    // follows layout, unlike its viewport rect during the welcome departure
    // animation. Relative TODO protrusions cancel that shared translation.
    const requested = Math.ceil(workbench.clientHeight - composer.offsetTop + protrusion + 12);
    const next = Math.min(maximum, requested);
    setJumpBottom((current) => current === next ? current : next);
  }, []);

  useLayoutEffect(() => {
    const previous = acceptedDraftLayout;
    const editor = composerEditorRef.current;
    if (!previous || previous.sessionId !== session.id || !editor) return;
    if (previous.restoreFocus && windowActiveRef.current) draftStore.focus(session.id);
    const height = editor.getBoundingClientRect().height;
    if (previous.height === height) return;
    // The accepted submission clears the editor below the queue. Animate that
    // layout change too, otherwise a stable queue card still jumps vertically.
    const animation = editor.animate?.([
      { height: `${previous.height}px`, overflow: 'hidden' },
      { height: `${height}px`, overflow: 'hidden' },
    ], { duration: 240, easing: 'cubic-bezier(.2, .7, .2, 1)' });
    return () => animation?.cancel();
  }, [acceptedDraftLayout, draftStore, session.id]);

  useLayoutEffect(() => {
    acceptedDraftView.current = {
      sessionId: session.id,
      accept(snapshot, choices, followSend) {
        const editor = composerEditorRef.current;
        const layout = editor ? {
          sessionId: session.id,
          height: editor.getBoundingClientRect().height,
          restoreFocus: editor.contains(document.activeElement),
        } : null;
        if (!draftStore.clearIfSnapshot(session.id, snapshot)) return;
        setAcceptedDraftLayout(layout);
        if (submittedChoices.current !== choices) return;
        if (followSend) void jumpToLatest();
        if (choices.plan) setRequestPlan(false);
        if (choices.permission) selectPermission('bypass-permissions');
      },
    };
    return () => { acceptedDraftView.current = undefined; };
  });

  const submit = useCallback(async () => {
    if (!canControl || promptPanelOpen || modelBindingBusy) return;
    if (!draft.hasContent || submitting || editingQueue) return;
    if (!modelReady) {
      if (!welcome) onNotify(
        modelBindingMissing ? '原模型配置已删除' : '请先选择模型配置',
        modelBindingMissing
          ? '请为这个会话显式选择另一条模型配置。'
          : '模型会固定到这个会话，直到你再次更改。',
      );
      setModelOpen(true);
      return;
    }
    const choices = {permission: true, plan: true};
    submittedChoices.current = choices;
    setSubmitting(true);
    let snapshot;
    try {
      snapshot = await draftStore.capture(session.id);
    } catch (error) {
      setSubmitting(false);
      onNotify(
        '输入还未准备好',
        error instanceof Error ? error.message : '请稍后重试。',
      );
      return;
    }
    if (welcome && composerWrapRef.current) {
      welcomeDeparture.current = { sessionId: session.id, top: composerWrapRef.current.getBoundingClientRect().top };
      setWelcomeState({ sessionId: session.id, started: true });
    }
    const accept = draftAcceptance(draftStore, session.id, snapshot, acceptedDraftView, choices,
      !isRunning && queuedCount === 0 && !interaction);
    try {
      await onSend(snapshot.content, permission, requestPlan && !isRunning && !activePlanMode, accept);
    } finally {
      setSubmitting(false);
    }
  }, [canControl, promptPanelOpen, activePlanMode, draft.hasContent, draftStore, editingQueue, isRunning,
    modelBindingBusy, modelBindingMissing, modelReady, onNotify, onSend, permission,
    requestPlan, session.id, submitting, welcome, queuedCount, interaction]);

  const changeBinding = async (binding: ModelCallBindingPayload) => {
    if (!canControl || modelBindingBusy) return;
    const model = modelConfigurations.find(item => item.id === binding.connection_id);
    if (!model) return;
    const save = { sessionId: session.id, modelName: model.display_name ?? model.model_id };
    setModelBindingSave(save);
    setModelOpen(false);
    setReasoningOpen(false);
    try {
      await onModelCallBindingChange(binding);
    } catch (error) {
      onNotify('模型选择未保存', error instanceof Error ? error.message : '请稍后重试。');
    } finally {
      setModelBindingSave(current => current === save ? null : current);
    }
  };

  useEffect(() => {
    const workbench = workbenchRef.current;
    const composer = composerWrapRef.current;
    let frame = window.requestAnimationFrame(updateJumpPosition);
    const schedule = () => {
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(updateJumpPosition);
    };
    window.addEventListener('resize', schedule);
    if (typeof ResizeObserver === 'undefined' || !workbench || !composer) {
      return () => {
        window.removeEventListener('resize', schedule);
        window.cancelAnimationFrame(frame);
      };
    }
    const observer = new ResizeObserver(schedule);
    observer.observe(workbench);
    observer.observe(composer);
    // At the viewport boundary the queue shrinks as the editor grows, so the
    // outer composer can stay the same height. Observe the editor separately.
    const editor = composer.querySelector<HTMLElement>('.composer');
    if (editor) observer.observe(editor);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', schedule);
      window.cancelAnimationFrame(frame);
    };
  }, [latestVisible, interaction?.id, isObserver, queuedCount, session.id, todo?.id, updateJumpPosition, welcome]);


  const scheduledTaskButton = onOpenScheduledTask && <button type="button" className="session-schedule-button" title="查看此会话的定时任务" aria-label="查看此会话的定时任务" onClick={onOpenScheduledTask}><Clock size={14} aria-hidden="true" /></button>;
  const titleIdentity = <div className={`session-title${inCanvas ? ' is-in-canvas' : ''}`}>
    {sessionStatusLabel && <span className={`live-badge live-badge--${readOnlyDock ? 'readonly' : session.status}`}>{sessionStatusLabel}</span>}
    <div>
      <div className="session-title-heading">
        <h2 title={session.title}>{session.title}</h2>
        {scheduledTaskButton}
      </div>
      {!inCanvas && <p>{workspace.kind === 'quick' ? '快速开始' : '指定目录'} · {workspace.path}</p>}
    </div>
  </div>;
  const titleActions = session.id ? <div className={`topbar-actions${inCanvas ? ' is-in-canvas' : ''}`} data-canvas-no-drag="">
    {queuedDisplayCount > 0 && <span className="queue-badge">{queuedDisplayCount} 条等待处理</span>}
    <div className="popover-anchor session-actions" ref={sessionActionsRef}>
      <button
        ref={sessionActionsTriggerRef}
        className={`icon-button${sessionActionsOpen ? ' is-active' : ''}`}
        type="button"
        aria-label="更多会话操作"
        title="更多会话操作"
        aria-expanded={sessionActionsOpen}
        disabled={!session.id || runtimeReopenBusy || !canControl}
        onClick={() => setSessionActionsOpen((open) => !open)}
      >
        {runtimeReopenBusy ? <LoaderCircle size={15} className="session-actions__busy" /> : <MoreHorizontal size={16} />}
      </button>
      {sessionActionsOpen && <div className="menu-popover session-actions-menu" aria-label="会话操作">
        <button type="button" onClick={() => { if (!canControl) return; setSessionActionsOpen(false); onRenameSession(); }}>
          <Pencil size={15} />
          <span><strong>重命名</strong></span>
        </button>
        {canControl && <button
          type="button"
          aria-busy={compactionBusy}
          disabled={compactionBusy || !hasCompactionContext || runtimeStatus !== 'online'}
          title={!hasCompactionContext ? '开始对话后即可压缩上下文' : undefined}
          onClick={() => {
            setSessionActionsOpen(false);
            sessionActionsTriggerRef.current?.focus();
            setCompacting(true);
            void onCompact().finally(() => setCompacting(false));
          }}
        >
          {compactionBusy ? <LoaderCircle size={15} className="session-actions__busy" aria-hidden="true" /> : <Minimize2 size={15} aria-hidden="true" />}
          <span><strong>{compactionBusy ? '压缩中…' : '压缩上下文'}</strong></span>
        </button>}
        <button type="button" onClick={() => { if (!canControl) return; setSessionActionsOpen(false); onReopenRuntime(); }}>
          <RotateCcw size={15} />
          <span><strong>重新加载会话</strong></span>
        </button>
        {onCloseSession && <button type="button" onClick={() => { if (!canControl) return; setSessionActionsOpen(false); onCloseSession(); }}>
          <Square size={15} />
          <span><strong>关闭会话标签</strong></span>
        </button>}
      </div>}
    </div>
    <button type="button" className={`icon-button${inspectorOpen ? ' is-active' : ''}`} onClick={onToggleInspector} aria-label="切换检查器" aria-expanded={inspectorOpen} title={inspectorOpen ? '收起工作区' : '展开工作区'}><PanelRight size={15} /></button>
  </div> : null;

  return (
    <HistoryDisclosureContext.Provider value={disclosureChoices}>
    <HistoryHydrationContext.Provider value={onHydrateEntries}>
    <ResponseAnnotations skills={skills} completePaths={onCompletePaths} sessionId={session.id} store={draftStore} onLocate={locateAnnotation} onNotify={onNotify}
      canAnnotate={canControl && !isObserver && runtimeStatus === 'online' && Boolean(session.id) && !editingQueue}>
    <section className={`workbench${inCanvas ? ' is-in-canvas' : ''}${welcome ? ' is-welcome' : ''}${fileDrop.dragging ? ' is-file-dragging' : ''}`} aria-label="会话工作台" ref={workbenchRef} {...fileDrop.handlers}>
      {fileDrop.dragging && <div className="workbench-file-drop" role="status">
        <span><Upload size={22} aria-hidden="true" />松开以添加文件</span>
      </div>}
      {inCanvas ? <>
        <SessionCanvasTitleIdentity>{titleIdentity}</SessionCanvasTitleIdentity>
        <SessionCanvasTitleActions>{titleActions}</SessionCanvasTitleActions>
      </> : <header className="topbar">{titleIdentity}{titleActions}</header>}

      <ConversationScroll reading={reading}>
        <div className="thread-column conversation-transcript" data-transcript-released={!reading.mountTranscript || undefined}>
          {runtimeStatus !== 'online' && (
            <div className={`runtime-banner runtime-banner--${runtimeStatus}`}>
              <span role="status">{runtimeStatus === 'starting' ? '正在连接本地服务…' : runtimeStatus === 'reconnecting' ? '连接中断，正在恢复会话…' : '连接恢复未完成'}</span>
              {(runtimeStatus === 'offline' || runtimeStatus === 'failed') && !runtimeRecoveryBlocked && <button onClick={onReconnect}>重新连接</button>}
              {runtimeRecoveryBlocked && <span>任务仍在停止。</span>}
              {runtimeRecoveryBlocked && desktopHost() && <button onClick={() => {
                void desktopHost()!.restartWorkbench().catch(error => onNotify('工作台未能重启',
                  error instanceof Error ? error.message : '请重新打开 Pulsara。', 'warning'));
              }}>重启工作台</button>}
              {(runtimeErrorDetails || runtimeError) && <details className="runtime-error-details"><summary>技术详情</summary><pre>{runtimeErrorDetails || runtimeError}</pre></details>}
            </div>
          )}
          {retainedHistory?.error && <div className="history-boundary" role="status">
            {retainedHistory.error}
            {retainedHistory.retry && <button type="button" onClick={retainedHistory.retry}>重试读取</button>}
          </div>}
          {initialContextBase?.base_kind === 'SNAPSHOT' && <ContextCompactionDivider inherited />}
          {history && !messages.length && !interruptionNotices?.length && (hasCanonicalHistory || history.loading || history.error) && <div className="history-boundary" role="status">
            {history.loading ? '正在读取最近记录…' : history.error ?? '此区域有已保存记录，暂无主对话正文。'}
            {onLoadHistory && !history.windows.length && (history.hasOlder || history.error) && <button type="button" disabled={history.loading} onClick={() => { void loadHistory(history.windows[0]?.id).catch(() => {}); }}>{history.error ? '重试' : '加载更早记录'}</button>}
          </div>}
          {reading.mountTranscript && <ConversationMessages key={session.id} history={history} onLoadHistory={retainedHistory ? undefined : loadHistory} localSubmissions={retainedHistory ? [] : localSubmissions} activeTurnId={retainedHistory ? undefined : activeTurnId} messages={messages} interruptionNotices={interruptionNotices} skills={skills} outputOwnerKey={outputOwnerKey} isRunning={!retainedHistory && isRunning}
            canAutoCollapse={canAutoCollapse} onReadProcessEnd={onReadProcessEnd ? readProcessEnd : undefined} onReadProcessPrompt={onReadProcessPrompt} onProcessLayout={restoreReadingPosition}
            onReadToolOutput={onReadToolOutput} onReadPromptImage={onReadPromptImage}
            onReadVisualization={onReadVisualization}
            onReadVisualizationThumbnail={onReadVisualizationThumbnail}
            onNotify={onNotify} onFork={onFork} canFork={canControl && !retainedHistory}
            contextCompactionInProgress={atLatestHistory && contextCompactionInProgress} focusedEntry={locatedFocus?.sessionId === session.id ? locatedFocus : undefined} />}
          {atLatestHistory && <ProviderRetryStatus retry={providerRetry} />}
          {atLatestHistory && conversationSubmissions.map(item => (
            <div key={item.commandId} data-pending-message={item.commandId}
              aria-busy={item.status === 'sending' || item.status === 'synchronizing'}>
              <UserMessage message={{ id: item.commandId, role: 'user', userKind: 'prompt', time: '',
                body: item.content ? promptContentTextProjection(item.content) : '消息内容暂时无法读取。' }}
                pendingContent={item.content} onNotify={onNotify} onReadPromptImage={onReadPromptImage}
                deliveryStatus={item.status === 'sending' ? '正在发送…'
                  : item.status === 'rejected' ? `发送失败${item.detail ? `：${item.detail}` : ''}`
                    : item.status === 'cancelled' ? '发送已取消'
                      : item.status === 'unknown' ? '发送状态待确认'
                        : item.status === 'consumed' ? item.execution?.status === 'stopped' ? '已接收 · 执行已中断' : '已接收'
                          : '已送达'} />
            </div>
          ))}
          {atLatestHistory && (preparingSubmission || awaitingFirstActivity) && (
            <article className="assistant-turn assistant-turn--operational assistant-turn--run-start" aria-label="Pulsara 处理状态">
              <AssistantHeading message={{ id: 'pending-preparation', role: 'assistant', time: '', body: '' }} response={false} />
              <div className="assistant-progress" role="status"><i aria-hidden="true" />
                {preparingSubmission ? '准备开始…' : '正在处理…'}
              </div>
            </article>
          )}
          {atLatestHistory && pendingSteers.map(item => (
            <div key={item.queueItemId} data-queue-item-id={item.queueItemId} data-action-command-id={item.commandId}
              aria-description="引导已提交，等待当前任务接收">
              <UserMessage message={{ id: item.queueItemId, turnId: item.targetTurnId,
                role: 'user', userKind: 'steer', inputOrigin: item.inputOrigin, scheduledInput: item.scheduledInput, cellOutput: item.cellOutput, inputSource: { identityKind: 'queue', ...item }, body: promptContentTextProjection(item.content),
                promptContent: item.content, status: 'completed',
                time: item.submittedAt ? new Date(item.submittedAt).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) : '' }}
                {...pendingSteerSender(item)} onNotify={onNotify} onReadPromptImage={onReadPromptImage} />
            </div>
          ))}
          {atLatestHistory && steerReadError && <div role="status">补充输入刷新失败：{steerReadError}</div>}
          {atLatestHistory && steerNextCursor && onLoadMoreSteers && <button type="button" disabled={steerLoading} onClick={onLoadMoreSteers}>加载更多补充输入</button>}
          {atLatestHistory && canControl && interaction && (
            <InteractionCard
              key={`${interaction.id}:${'workflowRevision' in interaction ? interaction.workflowRevision : 'live'}`}
              interaction={interaction}
              toolDecisionPending={toolDecisionPending}
              onRead={onReadInteraction}
              onResolve={onResolveInteraction}
              onNotify={onNotify}
            />
          )}
          <div data-thread-tail-end="" aria-hidden="true" />
        </div>
      </ConversationScroll>

      {!atLatestHistory && canControl && interaction && <section className="history-current-interaction" aria-label="当前待处理事项">
        <p>当前任务需要你处理</p>
        <InteractionCard key={`${interaction.id}:${'workflowRevision' in interaction ? interaction.workflowRevision : 'live'}`}
          interaction={interaction} toolDecisionPending={toolDecisionPending} onRead={onReadInteraction}
          onResolve={onResolveInteraction} onNotify={onNotify} />
      </section>}
      {!welcome && (!latestVisible || !atLatestHistory) && (
        <button className="jump-to-bottom" style={{ bottom: `${jumpBottom}px` }} disabled={jumpingToLatest}
          onClick={() => { void jumpToLatest(); }}>
          <span className="jump-to-bottom__icon" aria-hidden="true">
            {isRunning ? <LoaderCircle size={14} className="is-spinning" /> : <ArrowDown size={14} />}
          </span>
          <span>{jumpingToLatest ? '正在读取最新消息…' : '回到最新'}</span>
        </button>
      )}

      {!readOnlyDock ? <div className="composer-wrap" ref={composerWrapRef}>
        <div className="composer-frame">
          <div className="welcome-heading" aria-hidden={!welcome}>
            <WelcomeTypewriter key={session.id} active={welcome} cycling={!draft.hasContent} />
          </div>
          <TodoDock
            key={todo?.id ?? 'no-todo'}
            todo={todo}
            interactionOpen={Boolean(interaction)}
            onLayoutChange={updateJumpPosition}
          />
          <PermissionNotice key={session.id} sessionId={session.id} />
          {composerQueue}
          <div data-prompt-panel-host="" />
          <div className={`composer${draft.hasContent ? ' has-content' : ''}`}>
          <div className="composer-editor" ref={composerEditorRef}>
            {((requestPlan && !isRunning) || activePlanMode) && <span className="composer-plan-status"><WandSparkles size={12} />{activePlanMode ? '规划进行中' : '本轮先规划'}</span>}
            <PromptComposer
              key={session.id}
              store={draftStore}
              sessionId={session.id}
              disabled={runtimeStatus !== 'online' || !session.id || editingQueue}
              placeholder={isRunning ? '输入下一轮任务…' : '让 Pulsara 处理复杂工作…'}
              suggestion={isRunning ? undefined : suggestion}
              onSubmit={() => void submit()}
              onNotify={onNotify}
              skills={skills}
              onCompletePaths={onCompletePaths}
              onListMcpPrompts={onListMcpPrompts}
              onPreviewMcpPrompt={onPreviewMcpPrompt}
              interactionOpen={Boolean(interaction)}
              onPromptPanelOpenChange={setPromptPanelOpen}
            />
          </div>
          <div className="composer-actions">
            <div className="composer-utilities">
              <div className="composer-add-anchor">
                <button ref={addTrigger} type="button" className="composer-add-trigger" aria-label="添加文件、技能或规划" aria-haspopup="dialog" aria-expanded={addOpen}
                  disabled={fileEntryBlocked}
                  onClick={() => { setAddOpen(value => !value); setSkillOpen(false); setModelOpen(false); setReasoningOpen(false); setPermissionOpen(false); }}
                  onKeyDown={event => { if (event.key === 'ArrowDown') { event.preventDefault(); setAddOpen(true); setSkillOpen(false); setModelOpen(false); setReasoningOpen(false); setPermissionOpen(false); } }}><Plus size={18} /></button>
                  <input ref={windowsFileInput} type="file" multiple hidden aria-label="从 Windows 添加文件" onChange={event => {
                    const files = Array.from(event.currentTarget.files ?? []);
                    event.currentTarget.value = '';
                    const selectedSession = windowsFileSession.current;
                    windowsFileSession.current = null;
                    if (!files.length || !selectedSession) return;
                    if (pickerCurrent.current.sessionId !== selectedSession || pickerCurrent.current.blocked || queueClicks.current.has('composer-edit')) {
                      onNotify('文件未加入草稿', '会话已切换或输入框暂不可编辑，请重新选择。', 'warning'); return;
                    }
                    try { draftStore.insertFiles(selectedSession, files, 'end', windowActiveRef.current && !!workbenchRef.current); }
                    catch (error) { onNotify('文件未加入草稿', error instanceof Error ? error.message : '请重新选择文件。', 'warning'); }
                  }} />
                {addOpen && <div ref={addMenu} className={`menu-popover composer-add-menu${skillOpen ? ' is-skills' : ''}`} role="dialog" aria-label="添加内容与模式" onKeyDown={event => {
                  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
                  const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)')];
                  const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
                  const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 : (index + (event.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length;
                  event.preventDefault(); buttons[next]?.focus();
                }}>
                  {skillOpen ? <>
                    <button type="button" className="mode-chip composer-skills-back" aria-label="返回添加菜单" onClick={() => setSkillOpen(false)}><ArrowLeft size={12} /><span>技能</span></button>
                    <DraftSkillOptions store={draftStore} sessionId={session.id} skills={skills}
                      disabled={editingQueue} onSelect={insertSkill} />
                  </> : <>

                  <button type="button" className="mode-chip" disabled={fileEntryBlocked} title={desktopHost()?.platform === 'win32' ? 'Windows 本地文件导入为副本；所选 WSL 文件保留 Linux 引用。' : undefined} onClick={() => openFilePicker(false)}><FileText size={12} /> 添加文件</button>
                  <button type="button" className="mode-chip" disabled={fileEntryBlocked} onClick={() => openFilePicker(true)}><FolderPlus size={12} /> 添加文件夹</button>
                    <button
                      className={`mode-chip${skillOpen ? ' is-active' : ''}`}
                      onClick={() => {
                        setSkillOpen((value) => !value);
                        setPermissionOpen(false);
                        setReasoningOpen(false);
                        setModelOpen(false);
                      }}
                      aria-expanded={skillOpen}
                      aria-label="选择技能"
                      disabled={submitting || editingQueue || skills.length === 0}
                    ><BookOpenText size={12} /> 技能 <ChevronRight className="composer-skill-chevron" size={10} /></button>
                <button
                  className={`mode-chip${(requestPlan && !isRunning) || activePlanMode ? ' is-active' : ''}`}
                  onClick={() => { setRequestPlan((value) => !value); setAddOpen(false); draftStore.focus(session.id); }}
                  disabled={isRunning || activePlanMode || submitting}
                  aria-pressed={requestPlan && !isRunning}
                  title={isRunning ? '当前运行结束后可为下一轮启用规划' : undefined}
                ><WandSparkles size={12} /> {activePlanMode ? '规划进行中' : requestPlan && !isRunning ? '本轮先规划' : '先规划'}</button>
                </>}
                </div>}
              </div>
              <div className="popover-anchor">
                <button className={`mode-chip permission-chip${permission === 'bypass-permissions' ? ' is-danger' : ''}`} onClick={() => {setPermissionOpen((value) => !value); setAddOpen(false); setReasoningOpen(false); setSkillOpen(false); setModelOpen(false);}} aria-label={permissionLabels[permission]} title={permissionLabels[permission]} aria-expanded={permissionOpen} disabled={submitting}>
                  {permission === 'bypass-permissions' ? <TriangleAlert size={12} /> : <ShieldCheck size={12} />}<span>{permissionLabels[permission]}</span><ChevronDown size={10} />
                </button>
                {permissionOpen && (
                  <div className="menu-popover permission-menu permission-menu--composer">
                    <span className="menu-label">本轮权限</span>
                    {permissionModeOrder.map((mode) => (
                      <button key={mode} className={`${mode === permission ? 'is-selected' : ''}${mode === 'bypass-permissions' ? ' permission-option--danger' : ''}`} onClick={() => { selectPermission(mode); setPermissionOpen(false); }}>
                        <span><strong className="permission-option-title">{permissionLabels[mode]}{mode === 'bypass-permissions' && <TriangleAlert className="permission-warning-icon" size={13} aria-hidden="true" />}</strong><small>{mode === 'accept-edits' ? '工作区编辑直接执行；其他操作询问' : mode === 'read-only' ? '只观察和读取，不做改动' : mode === 'ask-permissions' ? '每次有副作用的操作都询问' : '跳过询问，可操作本机'}</small></span>
                        {mode === permission && <Check size={13} />}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>
            <div className="composer-controls">
              {Boolean(session.id) && modelReady && onReadContextUsage && <ContextUsageIndicator
                sessionId={session.id} binding={modelCallBinding!} revision={contextUsageRevision}
                isRunning={isRunning} readUsage={onReadContextUsage} />}
              <div className="popover-anchor model-picker">
                <button
                  type="button"
                  className={`mode-chip model-chip${modelOpen ? ' is-active' : ''}${welcome && !modelReady && !modelOpen && !modelBindingBusy ? ' needs-selection' : ''}`}
                  aria-label={modelSaveStatus ?? modelLabel}
                  title={modelSaveStatus ?? (modelBindingMissing ? modelLabel : modelConnectionLabel(selectedModel))}
                  aria-expanded={modelOpen}
                  aria-busy={modelBindingBusy || undefined}
                  disabled={modelBindingBusy}
                  onClick={() => {
                    setModelOpen(value => !value);
                    setAddOpen(false);
                    setReasoningOpen(false);
                    setSkillOpen(false);
                    setPermissionOpen(false);
                  }}
                >
                  {!pendingModelBinding && <Bot className="model-chip__icon" size={15} aria-hidden="true" />}
                  <span className="model-chip__label">{pendingModelBinding ? `保存中 · ${pendingModelBinding.modelName}` : modelLabel}</span>
                  {pendingModelBinding ? <LoaderCircle size={13} className="is-spinning" aria-hidden="true" />
                    : <ChevronDown className="model-chip__chevron" size={10} />}
                </button>
                <span className="model-chip__status" aria-live="polite">{modelSaveStatus}</span>
                {modelOpen && <div className="menu-popover model-menu">
                  <div className="model-menu__header">
                    <span className="menu-label">此会话的模型</span>
                    <button type="button" className="model-menu__settings" aria-label="模型设置" title="模型设置" onClick={onOpenModelSettings}><Settings size={15} /></button>
                  </div>
                  <div className="model-menu__list">
                  {modelConfigurations.length ? modelConfigurations.map((connection) => <button key={connection.id} className={connection.id === modelCallBinding?.connection_id ? 'is-selected' : ''} disabled={connection.status !== 'ready' || modelBindingBusy} onClick={() => void changeBinding({ connection_id: connection.id, reasoning: connection.default_reasoning ?? null })}>
                    <span><strong>{connection.route_name ?? connection.route_id} · {connection.display_name ?? connection.model_id}</strong><small>{connection.wire_api === 'openai_responses' ? 'Responses' : 'Chat Completions'} · {connection.authentication === 'none' ? '无需认证' : connection.credential_configured ? '密钥已配置' : '密钥未配置'}</small></span>
                    {connection.id === modelCallBinding?.connection_id && <Check size={13} />}
                  </button>) : <div className="model-menu__empty">还没有模型配置。</div>}
                  </div>
                </div>}
              </div>
              <div className="popover-anchor">
                <button aria-label={reasoningSelectionLabel(selectedModel, modelCallBinding?.reasoning)} title={reasoningSelectionLabel(selectedModel, modelCallBinding?.reasoning)} className={`mode-chip reasoning-chip${reasoningOpen ? ' is-active' : ''}`} onClick={() => { setReasoningOpen((value) => !value); setAddOpen(false); setModelOpen(false); setSkillOpen(false); setPermissionOpen(false); }} aria-expanded={reasoningOpen} disabled={!selectedModel || selectedModel.reasoning.kind !== 'selectable' || modelBindingBusy}>
                  <BrainCircuit size={15} aria-hidden="true" /><span className="reasoning-chip__label">{reasoningSelectionLabel(selectedModel, modelCallBinding?.reasoning)}</span> {selectedModel?.reasoning.kind === 'selectable' && <ChevronDown className="reasoning-chip__chevron" size={10} />}
                </button>
                {reasoningOpen && selectedModel?.reasoning.kind === 'selectable' && modelCallBinding && <div className="menu-popover reasoning-menu">
                  {selectedModel.reasoning.effort && <><span className="menu-label">推理档位</span>{selectedModel.reasoning.effort.values.map((effort) => {
                    const selected = modelCallBinding.reasoning?.kind === 'effort' && modelCallBinding.reasoning.value === effort;
                    return <button key={effort ?? 'provider-none'} className={selected ? 'is-selected' : ''} onClick={() => void changeBinding({ connection_id: modelCallBinding.connection_id, reasoning: { kind: 'effort', value: effort } })}><span><strong>{effort === null || effort === 'none' ? '关闭' : effort}</strong></span>{selected && <Check size={13} />}</button>;
                  })}</>}
                  {selectedModel.reasoning.toggle && <><span className="menu-label">推理开关</span>{[true, false].map((enabled) => {
                    const selected = modelCallBinding.reasoning?.kind === 'toggle' && modelCallBinding.reasoning.enabled === enabled;
                    return <button key={enabled ? 'enabled' : 'disabled'} className={selected ? 'is-selected' : ''} onClick={() => void changeBinding({ connection_id: modelCallBinding.connection_id, reasoning: { kind: 'toggle', enabled } })}><span><strong>{enabled ? '开启' : '关闭'}</strong></span>{selected && <Check size={13} />}</button>;
                  })}</>}
                  {selectedModel.reasoning.budget_tokens?.minimum != null && selectedModel.reasoning.budget_tokens.maximum != null && <div className="reasoning-budget"><span className="menu-label">Token 预算</span><div><input ref={budgetInputRef} type="number" min={selectedModel.reasoning.budget_tokens.minimum} max={selectedModel.reasoning.budget_tokens.maximum} defaultValue={modelCallBinding.reasoning?.kind === 'budget_tokens' ? modelCallBinding.reasoning.tokens : Math.ceil((selectedModel.reasoning.budget_tokens.minimum + selectedModel.reasoning.budget_tokens.maximum) / 2)} /><button onClick={() => { const tokens = Number(budgetInputRef.current?.value); if (Number.isInteger(tokens)) void changeBinding({ connection_id: modelCallBinding.connection_id, reasoning: { kind: 'budget_tokens', tokens } }); }}>应用</button></div><small>{selectedModel.reasoning.budget_tokens.minimum.toLocaleString('zh-CN')}–{selectedModel.reasoning.budget_tokens.maximum.toLocaleString('zh-CN')}</small></div>}
                </div>}
              </div>
              <div className="composer-submit">
                {(isRunning || Boolean(manualCompactionCommandId)) && !draft.hasContent ? (
                  <button
                    className="send-button is-stop"
                    onClick={onStop}
                    disabled={stopControl?.busy}
                    aria-label="停止本轮运行"
                    title="停止主助手本轮生成和后续执行；已启动操作仍按各自规则收尾，任务、排队输入和后台命令不会自动取消。"
                  ><Square size={14} fill="currentColor" strokeWidth={0} aria-hidden="true" /></button>
                ) : (
                  <button className="send-button" onClick={() => void submit()}
                    disabled={promptPanelOpen || !draft.hasContent || draft.pendingFiles > 0 || draft.failedFiles > 0
                      || submitting || modelBindingBusy || runtimeStatus !== 'online' || !session.id || (!modelReady && !welcome)}
                    aria-label={isRunning || interaction ? '排队发送' : '发送'}>
                    {isRunning ? <Play size={14} fill="currentColor" /> : <ArrowUp size={16} />}
                  </button>
                )}
              </div>
            </div>
          </div>
          </div>
        </div>
        {stopControl && <div className="composer-note" role="status">
          <span>{stopControl.message}</span>
          {stopControl.onRetry && <button type="button" onClick={stopControl.onRetry}>再次请求停止</button>}
          <button type="button" onClick={stopControl.onDismiss}>结束结果观察</button>
        </div>}
        {modelPending ? <p className="composer-note" role="status">模型目录正在载入，请稍候。</p> : !welcome && !modelReady && <p className="composer-note composer-note--attention">{modelBindingMissing ? '原模型配置已删除，请重新选择' : '请先为此会话选择模型配置'}</p>}
      </div> : (
        <div className="observer-wrap composer-wrap" ref={composerWrapRef}>
          {composerQueue}
          {runtimeClosing || runtimeCloseFailed ? <div className="observer-dock readonly-dock">
            <span className="observer-dock__icon"><Square size={15} /></span>
            <strong role="status">{runtimeCloseFailed ? '暂时无法接入会话，已显示保存的历史。' : '任务仍在停止'}</strong>
            {desktopHost() && <button type="button" onClick={() => {
              void desktopHost()!.restartWorkbench().catch(error => onNotify('工作台未能重启',
                error instanceof Error ? error.message : '请重新打开 Pulsara。', 'warning'));
            }}>重启工作台</button>}
          </div> : <WorkspaceRecoveryDock isObserver={isObserver} availability={workspaceAvailability} busy={workspaceRecoveryBusy} error={workspaceRecoveryError}
            onTakeControl={onTakeControl} onRestore={onRestoreWorkspace} onRecheck={onRecheckWorkspace} onNotify={onNotify} />}
        </div>
      )}
    </section>
    </ResponseAnnotations>
    </HistoryHydrationContext.Provider>
    </HistoryDisclosureContext.Provider>
  );
}
