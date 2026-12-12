import { DialogHeader } from './dialog-header';
import { randomIdentity } from '../lib/identity';
import { useCallback, useEffect, useRef, useState, type ReactNode, type SyntheticEvent } from 'react';
import { createPortal } from 'react-dom';
import { CalendarClock, ChevronDown, ChevronRight, CircleAlert, Clock3, LoaderCircle, MessageSquare, Pencil, Play, Plus, RefreshCw, Search, SlidersHorizontal, Trash2, X } from 'lucide-react';
import type { SessionSummary, ToastMessage, PermissionMode } from '../lib/pulsara-types';
import type { ModelCallBindingPayload, ModelConfigurationSummary, ReasoningSelectionPayload } from '../lib/runtime-adapter';
import { LocalScheduledTasksApi, ScheduledApiError, scheduleLabel, type ScheduledTask, type ScheduledValues, type ScheduleRule, type ScheduledRunRequest, type ScheduledSession } from '../lib/scheduled-tasks-api';

import { ScheduledSessionFilter } from './scheduled-session-filter';

// Use the same portal/focus boundary as existing session management dialogs.
function ScheduledDialog({label,busy,onClose,children}: {label:string;busy:boolean;onClose:()=>void;children:ReactNode}) {
  const dialog=useRef<HTMLElement>(null);
  useEffect(()=>{
    const previous=document.activeElement as HTMLElement|null;
    const app=document.querySelector<HTMLElement>('main.pulsara-shell');const wasInert=app?.inert??false;
    if(app)app.inert=true;
    dialog.current?.focus();
    return()=>{if(app)app.inert=wasInert;if(previous?.isConnected)previous.focus();};
  },[]);
  return createPortal(<div className="scheduled-overlay"><section ref={dialog} className="scheduled-dialog" role="dialog" aria-modal="true" aria-label={label} tabIndex={-1} onKeyDown={event=>{
    event.stopPropagation();
    if(event.key==='Escape'&&!event.nativeEvent.isComposing){event.preventDefault();if(!busy)onClose();}
    if(event.key!=='Tab')return;
    const controls=[...(dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled)')??[])];const first=controls[0],last=controls.at(-1);
    if(!first||!last){event.preventDefault();return;}
    if(event.shiftKey&&(document.activeElement===first||document.activeElement===dialog.current)){event.preventDefault();last.focus();}
    else if(!event.shiftKey&&(document.activeElement===last||document.activeElement===dialog.current)){event.preventDefault();first.focus();}
  }}>{children}</section></div>,document.body);
}

const statusFilters = { ACTIVE: '已启用', PAUSED: '已暂停' };
// This is a view of recurring wall times, independent of next-run dates.
function DailySchedule({ tasks, partial }: { tasks: ScheduledTask[]; partial: boolean }) {
  const zones = new Map<string, Map<string, ScheduledTask[]>>();
  for (const task of tasks) {
    if (task.schedule.kind !== 'daily') continue;
    const times = zones.get(task.timezone) ?? new Map<string, ScheduledTask[]>();
    const group = times.get(task.schedule.time) ?? [];
    group.push(task);
    times.set(task.schedule.time, group);
    zones.set(task.timezone, times);
  }
  return <>{Array.from(zones, ([zone, times]) => {
    const marks = Array.from(times, ([time, group]) => {
      const [hour, minute, second = 0] = time.split(':').map(Number);
      return { time, group, position: (hour + minute / 60 + second / 3600) / 24 * 100 };
    }).sort((a, b) => a.position - b.position);
    return <section key={zone} className="daily-schedule" aria-label={`每日计划 · ${zone}`}>
      <h2>每日计划 <small>{zone}{partial && ' · 仅含已加载任务'}</small></h2>
      <div className="daily-axis" aria-hidden="true">
        {marks.map(({ time, group, position }, i) => {
          // Alternate lanes, reserving the space between same-lane neighbours.
          const left = i < 2 ? 0 : (marks[i - 2].position + position) / 2;
          const right = i + 2 >= marks.length ? 100 : (position + marks[i + 2].position) / 2;
          const width = Math.min(15, right - left);
          const start = Math.max(left, Math.min(position - width / 2, right - width));
          return <div className="daily-mark" key={time} data-paused={group.every(t => t.status === 'PAUSED') || undefined}
            title={`${time} · ${group.map(t => t.name).join('、')}`} style={{ left: `${position}%` }}>
            <span style={{ left: `${start - position}%`, width: `${width}%` }}
              data-label={group.length === 1 ? group[0].name : `${time} · ${group.length} 项`} />
          </div>;
        })}
        <div className="daily-ticks">{['00', '06', '12', '18', '24'].map(hour => <span key={hour}>{hour}:00</span>)}</div>
      </div>
    </section>;
  })}</>;
}

function runState(task: ScheduledTask) { return task.last_turn_status === 'RUNNING' ? '运行中' : task.pending_queue_item_id ? '已排队' : null; }
function dateTime(value: string | null, zone: string, withOffset = true) { return value ? new Intl.DateTimeFormat('zh-CN', { timeZone: zone, year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', ...(withOffset ? {timeZoneName:'longOffset' as const} : {}) }).format(new Date(value)) : '—'; }
function localInput(value: string, zone: string) { const parts = new Intl.DateTimeFormat('sv-SE', { timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(value)); const get = (name: string) => parts.find(p => p.type === name)?.value; return `${get('year')}-${get('month')}-${get('day')}T${get('hour')}:${get('minute')}`; }
interface Props { onNotify: (title: string, detail?: string, tone?: ToastMessage['tone']) => void; focusTaskId?: string; modelConfigurations: ModelConfigurationSummary[]; modelCatalogLoading?: boolean; onCreateSession: (binding: ModelCallBindingPayload) => Promise<string>; api: LocalScheduledTasksApi; sessions: SessionSummary[]; ready: boolean; onOpenSession: (id: string) => void; onOpenSettings: (section: 'local' | 'models') => void }
export function ScheduledTasksView({ onNotify, focusTaskId, modelConfigurations, modelCatalogLoading = false, onCreateSession, api, sessions, ready, onOpenSession, onOpenSettings }: Props) {
  const [items, setItems] = useState<ScheduledTask[]>([]); const [status, setStatus] = useState(''); const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true); const [busy, setBusy] = useState(false); const [loadFailed, setLoadFailed] = useState(false);
  const [editor, setEditor] = useState<{task?: ScheduledTask} | null>(null); const [confirmDelete, setConfirmDelete] = useState<ScheduledTask | null>(null);
  const sessionFilter = useRef<HTMLDetailsElement>(null);
  const [selectedSession, setSelectedSession] = useState<ScheduledSession | null>(null);
  const selectedSessionId = selectedSession?.id;
  const [sessionRefresh, setSessionRefresh] = useState(0);
  const [uncertainRun, setUncertainRun] = useState<ScheduledTask | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [highlightedTaskId, setHighlightedTaskId] = useState<string>();
  const focusedRow = useRef<HTMLElement>(null);
  const locatedTaskId = useRef<string | undefined>(undefined);
  const actionInFlight = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const toggleExpanded = (taskId: string) => setExpanded(current => current === taskId ? null : taskId);
  const revision = useRef(0); const runRequests = useRef(new Map<string, ScheduledRunRequest>());
  // Invalidate every outstanding list request, including manual reloads, on cleanup.
  const invalidateListRequests = useCallback(() => { revision.current++; }, []);
  const reload = async (more = false) => {
    const captured = ++revision.current; setLoading(true); setLoadFailed(false);
    if (!more) setSessionRefresh(value => value + 1);
    try { const page = await api.list(status, more ? cursor ?? undefined : undefined, undefined, selectedSession?.id); if (revision.current !== captured) return; setItems(old => more ? [...old.filter(x => !page.tasks.some(y => y.id === x.id)), ...page.tasks] : page.tasks); setCursor(page.next_cursor); }
    catch (e) { if (revision.current === captured) { setLoadFailed(true); onNotify(more ? '无法加载更多任务' : '无法读取定时任务', (e as Error).message, 'warning'); } }
    finally { if (revision.current === captured) setLoading(false); }
  };
  useEffect(() => {
    if (focusTaskId && locatedTaskId.current !== focusTaskId) { setSelectedSession(null); setStatus(''); }
  }, [focusTaskId]);
  useEffect(() => {
    const captured = ++revision.current;
    setLoading(true); setItems([]); setCursor(null); setLoadFailed(false);
    const controller = new AbortController();
    if (ready) void api.list(status, undefined, controller.signal, selectedSessionId).then(async page => {
      // A direct target can be beyond the first page. Fetch that row by ID;
      // keep the page cursor, and ordinary pagination deduplicates it later.
      const target = !status && selectedSessionId === undefined && focusTaskId && locatedTaskId.current !== focusTaskId;
      if (target && !page.tasks.some(task => task.id === focusTaskId)) {
        try {
          const task = await api.get(focusTaskId, controller.signal);
          page = { ...page, tasks: [task, ...page.tasks] };
        } catch (e) {
          if (!controller.signal.aborted && revision.current === captured) onNotify('无法定位定时任务', (e as Error).message, 'warning');
        }
      }
      if (revision.current !== captured) return;
      setItems(page.tasks); setCursor(page.next_cursor); setLoading(false);
      if (target && page.tasks.some(task => task.id === focusTaskId)) setHighlightedTaskId(focusTaskId);
    }).catch(e => { if (!controller.signal.aborted && revision.current === captured) { setLoadFailed(true); onNotify('无法读取定时任务', (e as Error).message, 'warning'); setLoading(false); } });
    return () => { controller.abort(); invalidateListRequests(); };
  }, [api, ready, status, selectedSessionId, focusTaskId, invalidateListRequests, onNotify]);
  useEffect(() => {
    if (!highlightedTaskId || !focusedRow.current) return;
    locatedTaskId.current = highlightedTaskId;
    focusedRow.current.scrollIntoView?.({ block: 'center' });
    focusedRow.current.focus({ preventScroll: true });
    // Match the home-directory locator; do not depend on animationend delivery.
    const timer = setTimeout(() => setHighlightedTaskId(undefined), 2200);
    return () => clearTimeout(timer);
  }, [highlightedTaskId]);
  useEffect(() => {
    if (!ready || busy || !items.length) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let refreshing = false;
    const refresh = async (all = false) => {
      if (refreshing || document.visibilityState === 'hidden') return;
      const targets = all ? items : items.filter(task => runState(task));
      if (!targets.length) return;
      refreshing = true;
      const captured = revision.current;
      try {
        const updates = await Promise.all(targets.map(async task => {
          try { return {id: task.id, task: await api.get(task.id, controller.signal)}; }
          catch (e) { return {id: task.id, task: e instanceof ScheduledApiError && e.status === 404 ? null : task}; }
        }));
        if (!controller.signal.aborted && revision.current === captured) {
          const byId = new Map(updates.map(update => [update.id, update.task]));
          setItems(current => current.flatMap(task => {
            const updated = byId.has(task.id) ? byId.get(task.id) : task;
            return updated ? [updated] : [];
          }));
        }
      } finally { refreshing = false; }
    };
    const onFocus = () => { void refresh(true); };
    // Display refresh cadence only; backend admission owns duplicate prevention.
    if (items.some(task => runState(task))) timer = setTimeout(() => { void refresh(); }, 2000);
    window.addEventListener('focus', onFocus);
    document.addEventListener('visibilitychange', onFocus);
    return () => { controller.abort(); clearTimeout(timer); window.removeEventListener('focus', onFocus); document.removeEventListener('visibilitychange', onFocus); };
  }, [api, ready, busy, items]);
  const act = async (task: ScheduledTask, action: 'pause' | 'resume' | 'delete' | 'run') => {
    if (actionInFlight.current) return;
    actionInFlight.current = true;
    setBusy(true);
    try {
      if (action === 'resume') {
        const active = (await api.list('ACTIVE', undefined, undefined, task.session_id)).tasks.find(item => item.id !== task.id);
        if (active) await api.switch(active, {kind: 'existing', target: {kind: 'SCHEDULE', task_id: task.id}, expected_revision: task.revision});
        else await api.action(task, 'resume');
      }
      else if (action === 'run') {
        let request = runRequests.current.get(task.id);
        if (!request) {
          request = { task_id: task.id, session_id: task.session_id, expected_revision: task.revision, client_command_id: randomIdentity('command'), request_at_utc: new Date(Math.floor(Date.now() / 1000) * 1000).toISOString() };
          runRequests.current.set(task.id, request);
        }
        const result = await api.runNow(request);
        if (!mounted.current) return;
        runRequests.current.delete(task.id); setUncertainRun(null);
        const state = result.execution?.status;
        const title = result.delivery_mode === 'STEER_ACTIVE_TURN' ? '已作为补充发送到当前任务' : '已加入队列';
        onNotify(title, result.execution?.terminal_reason ?? '可在会话中查看', state === 'stopped' ? 'warning' : 'success');
      }
      else await api.action(task, action);
      if (!mounted.current) return;
      if (action !== 'run') onNotify(action === 'delete' ? '任务已删除' : action === 'pause' ? '任务已暂停' : '任务已启用', undefined, 'success');
      setConfirmDelete(null); await reload();
    } catch (e) {
      if (!mounted.current) return;
      if (action === 'run') {
        const definite = e instanceof ScheduledApiError && e.status >= 400 && e.status < 500 && !e.retryable;
        if (definite) { runRequests.current.delete(task.id); setUncertainRun(null); }
        else setUncertainRun(task);
        onNotify(definite ? '未能运行任务' : '提交结果尚未确认', (e as Error).message, 'warning');
      } else onNotify(action === 'delete' ? '任务未删除' : action === 'pause' ? '未能暂停任务' : '未能启用任务', (e as Error).message, 'warning');
      await reload();
    } finally { actionInFlight.current = false; if (mounted.current) setBusy(false); }
  };
  const filterStatus = (value: string) => {
    if (value === status) return;
    invalidateListRequests();
    setStatus(value);
  };
  return <section className="surface-view scheduled-view">
    <header className="page-header scheduled-page-header">
      <h1>定时任务</h1>
      {ready && <div className="scheduled-page-actions">
        <button className="scheduled-primary" disabled={busy} onClick={() => setEditor({})}><Plus size={15} aria-hidden="true" />新建任务</button>
      </div>}
    </header>
    <div className="page-content scheduled-inner">
      {!ready ? <div className="scheduled-collection scheduled-empty">
        <span className="scheduled-empty-icon"><CalendarClock size={25} aria-hidden="true" /></span><h2>连接数据库后即可管理任务</h2>
        <button className="secondary-action" onClick={() => onOpenSettings('local')}>打开设置</button>
      </div> : <div className="scheduled-collection">
        <div className="scheduled-toolbar">
          <div className="page-tabs" role="group" aria-label="按状态筛选">
            {Object.entries({ '': '全部任务', ...statusFilters }).map(([value, label]) =>
              <button key={value} disabled={busy} aria-pressed={status === value} onClick={() => filterStatus(value)}>{label}</button>)}
          </div>
          <div className="scheduled-toolbar-actions">
            <details className="scheduled-session-filter" ref={sessionFilter}
              onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false; }}
              onKeyDown={event => {
                if (event.key === 'Escape' && event.currentTarget.open) {
                  event.stopPropagation();
                  event.currentTarget.open = false;
                  event.currentTarget.querySelector('summary')?.focus();
                }
              }}>
              <summary className="scheduled-search" role="button" aria-label={selectedSession ? `筛选会话：${selectedSession.title}` : '搜索会话'}>
                <Search size={15} /><span>{selectedSession?.title || '搜索会话'}</span><ChevronDown size={14} />
              </summary>
              <ScheduledSessionFilter onNotify={onNotify} api={api} selected={selectedSession} onSelect={session => { if (sessionFilter.current) sessionFilter.current.open = false; if (session?.id !== selectedSession?.id) { invalidateListRequests(); setSelectedSession(session); } }} disabled={busy} refresh={sessionRefresh} />
            </details>
            <label className="scheduled-filter"><SlidersHorizontal size={15} aria-hidden="true" /><select aria-label="任务状态" value={status} disabled={busy} onChange={e => filterStatus(e.target.value)}><option value="">全部状态</option>{Object.entries(statusFilters).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select><ChevronDown size={13} aria-hidden="true" /></label>
            {uncertainRun && <button className="secondary-action" disabled={busy} onClick={() => void act(uncertainRun, 'run')}>确认上次提交</button>}
            <button className="scheduled-icon-button" disabled={busy || loading} onClick={() => void reload()} aria-label="刷新定时任务">{loading ? <LoaderCircle size={16} aria-hidden="true" /> : <RefreshCw size={16} aria-hidden="true" />}</button>
          </div>
        </div>
        {selectedSession && <div className="scheduled-collection-title"><MessageSquare size={17} aria-hidden="true" />
          <h2><button className="scheduled-session-heading" title={selectedSession.title} aria-label={`打开会话：${selectedSession.title}`} onClick={() => onOpenSession(selectedSession.id)}>{selectedSession.title}</button></h2>
          <button className="scheduled-icon-button" aria-label="清除会话筛选" disabled={busy} onClick={() => { invalidateListRequests(); setSelectedSession(null); }}><X size={14} /></button>
        </div>}
        <DailySchedule tasks={items} partial={Boolean(cursor)} />
        {loading && !items.length ? <div className="scheduled-empty" role="status"><span className="scheduled-empty-icon"><LoaderCircle size={25} aria-hidden="true" /></span><p>正在读取任务…</p></div> : !items.length && !loadFailed ? <div className="scheduled-empty">
          <span className="scheduled-empty-icon"><CalendarClock size={25} aria-hidden="true" /></span><h2>{status || selectedSession ? '没有符合条件的任务' : '还没有定时任务'}</h2>
          {!status && !selectedSession && <button className="secondary-action" onClick={() => setEditor({})}><Plus size={14} aria-hidden="true" />创建第一个任务</button>}
        </div> : <div className="scheduled-list">{items.map(task => {
          const open = expanded === task.id;
          const sessionTitle = task.session_title ?? sessions.find(s => s.id === task.session_id)?.title ?? '打开会话';
          const detailId = `scheduled-detail-${task.id}`;
          return <article key={task.id} ref={task.id === focusTaskId ? focusedRow : undefined} tabIndex={-1}
            className={`scheduled-row${open ? ' is-expanded' : ''}${highlightedTaskId === task.id ? ' is-highlighted' : ''}`}
            onAnimationEnd={event => { if (event.target === event.currentTarget && event.animationName === 'home-setting-highlight' && highlightedTaskId === task.id) setHighlightedTaskId(undefined); }}>
            <div className="scheduled-row-heading">
              {task.schedule.kind === 'daily'
                ? <span className="scheduled-time">{task.schedule.time}<small>每天</small></span>
                : <span className="scheduled-row-icon"><CalendarClock size={20} aria-hidden="true" /></span>}
              <button className="scheduled-row-title" title={task.name} aria-expanded={open} aria-controls={detailId} onClick={() => toggleExpanded(task.id)}>
                <h3>{task.name}</h3><span>{task.schedule.kind === 'daily' ? task.timezone : scheduleLabel(task)}</span>
              </button>
              <button type="button" role="switch" className="settings-switch scheduled-task-switch" aria-label={`启用${task.name}`} aria-checked={task.status === 'ACTIVE'} disabled={busy} onClick={() => void act(task, task.status === 'ACTIVE' ? 'pause' : 'resume')}><span /></button>
              <button className="scheduled-icon-button scheduled-expand" aria-label={`${open ? '收起' : '展开'}${task.name}`} aria-expanded={open} aria-controls={detailId} onClick={() => toggleExpanded(task.id)}><ChevronRight size={16} aria-hidden="true" /></button>
            </div>
            <div className="scheduled-row-body">
              <p id={detailId} className={`scheduled-prompt${open ? ' is-full' : ''}`}>{task.prompt}</p>
              {task.prepare_error && <p className="scheduled-task-error"><CircleAlert size={14} aria-hidden="true" />{task.prepare_error}</p>}
              <footer className="scheduled-row-footer">
                <div className="scheduled-row-context">
                  <div className="scheduled-links"><button title={sessionTitle} onClick={() => onOpenSession(task.session_id)}><MessageSquare size={13} aria-hidden="true" /><span>{sessionTitle}</span></button></div>
                  {task.next_run_at && <div className="scheduled-row-meta">
                    {task.next_run_at && <span><Clock3 size={13} aria-hidden="true" />{`下一次：${dateTime(task.next_run_at, task.timezone, task.timezone !== 'Asia/Shanghai')}`}</span>}
                  </div>}
                </div>
                <div className="scheduled-row-actions">
                  <button disabled={busy} onClick={() => setEditor({task})}><Pencil size={13} aria-hidden="true" />编辑</button>
                  <button className="scheduled-run" disabled={busy} onClick={() => void act(task,'run')}><Play size={13} aria-hidden="true" />运行一次</button>
                  <button className="scheduled-danger" disabled={busy} onClick={() => setConfirmDelete(task)}><Trash2 size={13} aria-hidden="true" />删除任务</button>
                </div>
              </footer>
            </div>
          </article>;
        })}</div>}
        {cursor && <div className="scheduled-pagination"><button className="secondary-action" disabled={loading || busy} onClick={() => void reload(true)}>加载更多任务</button></div>}
      </div>}
    </div>
    {editor && <TaskEditor onNotify={onNotify} modelCatalogLoading={modelCatalogLoading} modelConfigurations={modelConfigurations} onCreateSession={onCreateSession} onOpenSettings={onOpenSettings} key={editor.task?.id ?? 'new'} task={editor.task} api={api} onClose={() => setEditor(null)} onSaved={() => { setEditor(null); void reload(); }} />}
    {confirmDelete && <ScheduledDialog label="删除定时任务" busy={busy} onClose={()=>setConfirmDelete(null)}>
      <DialogHeader title={`删除「${confirmDelete.name}」？`} busy={busy} closeLabel="关闭删除确认" onClose={() => setConfirmDelete(null)} />
      <div className="scheduled-confirm-body"><p>待运行输入会取消，会话和历史仍然保留。正在执行的回复会继续。</p></div>
      <footer className="dialog-actions form-actions"><button className="secondary-action" disabled={busy} onClick={() => setConfirmDelete(null)}>保留任务</button><button className="scheduled-delete-action" disabled={busy} onClick={() => void act(confirmDelete,'delete')}>删除任务</button></footer>
    </ScheduledDialog>}
  </section>;
}
function TaskEditor({onNotify, modelConfigurations, modelCatalogLoading, onCreateSession, onOpenSettings, task, api, onClose, onSaved}: {onNotify: Props['onNotify']; modelConfigurations: ModelConfigurationSummary[]; modelCatalogLoading?: boolean; onCreateSession: (binding: ModelCallBindingPayload) => Promise<string>; onOpenSettings: (section: 'local' | 'models') => void; task?: ScheduledTask; api: LocalScheduledTasksApi; onClose: () => void; onSaved: () => void}) {
  const [createdSessionId, setCreatedSessionId] = useState('');
  const [modelId, setModelId] = useState('');
  const [reasoning, setReasoning] = useState<ReasoningSelectionPayload | null>(null);
  const model = modelConfigurations.find(item => item.id === modelId);
  const reasoningOptions: Array<{label:string; value:ReasoningSelectionPayload | null}> = [{label:'模型默认',value:null}];
  if (model?.reasoning.kind === 'selectable') {
    for (const value of model.reasoning.effort?.values ?? []) reasoningOptions.push({label: value === null || value === 'none' ? '关闭' : ({low:'低',medium:'中',high:'高',xhigh:'很高',max:'最高',ultra:'最高',minimal:'最低'}[value] ?? value), value:{kind:'effort',value}});
    if (model.reasoning.toggle) reasoningOptions.push({label:'开启',value:{kind:'toggle',enabled:true}},{label:'关闭',value:{kind:'toggle',enabled:false}});
  }
  const [current, setCurrent] = useState(task);
  const [timezone, setTimezone] = useState(current?.timezone ?? 'Asia/Shanghai');
  const timezoneLabel = timezone === 'Asia/Shanghai' ? '' : timezone;
  const [permission, setPermission] = useState<PermissionMode>(current?.permission_mode ?? 'bypass-permissions');
  const [name,setName] = useState(task?.name ?? ''); const [prompt,setPrompt] = useState(task?.prompt ?? '');
  const [kind,setKind] = useState<ScheduleRule['kind']>(task?.schedule.kind ?? 'daily');
  const initial = task?.schedule; const [start,setStart] = useState(() => initial && 'start_date' in initial ? initial.start_date : new Intl.DateTimeFormat('sv-SE', {timeZone:timezone}).format(new Date()));
  const [time,setTime] = useState(initial && 'time' in initial ? initial.time : '08:00'); const [day,setDay] = useState(initial?.kind === 'monthly' ? initial.day : 1);
  const [days,setDays] = useState(initial?.kind === 'weekly' ? initial.weekdays : [1]); const [seconds,setSeconds] = useState(initial?.kind === 'interval' ? initial.seconds : 86400);
  const [once,setOnce] = useState(() => initial?.kind === 'once' ? initial.run_at.slice(0, 19) : localInput(new Date(Date.now()+3600000).toISOString(),timezone));
  const [onceChanged, setOnceChanged] = useState(false);
  const [anchor,setAnchor] = useState(() => initial?.kind === 'interval' ? initial.anchor_at_utc : new Date(Math.floor(Date.now()/1000)*1000).toISOString());
  const [preview,setPreview] = useState<string | null>(''); const [busy,setBusy] = useState(false); const previewRevision = useRef(0);
  const previewError = useRef('');
  const mounted = useRef(true);
  const saving = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const invalidatePreviewRequests = useCallback(() => { previewRevision.current++; }, []);
  const rule = async (signal?: AbortSignal): Promise<ScheduleRule> => {
    if (kind === 'once') return current?.schedule.kind === 'once' && !onceChanged ? current.schedule : (await api.localOnce(once, timezone, signal)).schedule;
    if (kind === 'interval') return { kind, anchor_at_utc: anchor, seconds };
    if (kind === 'weekly') return {kind,start_date:start,time,weekdays:days };
    if (kind === 'monthly') return {kind,start_date:start,time,day };
    return {kind,start_date:start,time };
  };
  useEffect(() => {
    const controller = new AbortController();
    const captured = ++previewRevision.current;
    setPreview('');
    void rule(controller.signal).then(schedule => api.preview(schedule, timezone, controller.signal)).then(p => {
      if (controller.signal.aborted || captured !== previewRevision.current) return;
      previewError.current = '';
      setPreview(dateTime(p.next_run_at, timezone, timezone !== 'Asia/Shanghai') + (p.local_time_fold === 0 ? ' · 重复时间的第一次' : p.local_time_fold === 1 ? ' · 重复时间的第二次' : ''));
    }).catch(e => {
      if (controller.signal.aborted || captured !== previewRevision.current) return;
      setPreview(null);
      const message = (e as Error).message;
      // Editing several fields must not repeat the same preview failure.
      if (previewError.current !== message) onNotify('无法预览下次运行时间', message, 'warning');
      previewError.current = message;
    });
    return () => { controller.abort(); invalidatePreviewRequests(); };
  }, [kind, start,time,day,days,seconds,once,anchor,timezone,onceChanged,current,invalidatePreviewRequests,onNotify]); // eslint-disable-line react-hooks/exhaustive-deps
  const save = async () => {
    if (saving.current) return;
    saving.current = true; setBusy(true);
    try {
      if (!name.trim() || !prompt.trim()) throw new Error('请填写名称和提示词。');
      const values: ScheduledValues = { name,prompt,timezone,permission_mode:permission,schedule:await rule() };
      if (current) {
        const changed = Object.fromEntries(Object.entries(values).filter(([key, value]) =>
          JSON.stringify(value) !== JSON.stringify(current[key as keyof ScheduledValues]))) as Partial<ScheduledValues>;
        if (Object.keys(changed).length) await api.update(current, changed);
      }
      else {
        if (!model || model.status !== 'ready') throw new Error('请先选择可用的供应商和模型。');
        // Validate the schedule before allocating an ordinary quick workspace.
        await api.preview(values.schedule, timezone);
        const sessionId = createdSessionId || await onCreateSession({connection_id:model.id,reasoning});
        if (mounted.current) setCreatedSessionId(sessionId);
        await api.create(sessionId,values);
      }
      if (mounted.current) { onNotify(task ? '任务已保存' : '任务已创建', undefined, 'success'); onSaved(); }
    } catch(e) {
      if (!mounted.current) return;
      onNotify('任务未保存', (e as Error).message, 'warning');
      if (e instanceof ScheduledApiError && e.status === 409 && current) {
        try {
          const latest = await api.get(current.id); if (!mounted.current) return; setCurrent(latest); setName(latest.name); setPrompt(latest.prompt); setKind(latest.schedule.kind); setTimezone(latest.timezone); setPermission(latest.permission_mode);
          const r = latest.schedule; if ('start_date' in r) setStart(r.start_date); if ('time' in r) setTime(r.time); if (r.kind === 'monthly') setDay(r.day); if (r.kind === 'weekly') setDays(r.weekdays); if (r.kind === 'once') { setOnce(r.run_at.slice(0, 19)); setOnceChanged(false); } if (r.kind === 'interval') { setSeconds(r.seconds); setAnchor(r.anchor_at_utc); }
        } catch(refreshError) { if (mounted.current) onNotify('无法读取最新任务配置', (refreshError as Error).message, 'warning'); }
      }
    } finally { saving.current = false; if (mounted.current) setBusy(false); }
  };
  const notifyInvalidField = (event: SyntheticEvent<HTMLFormElement>) => {
    event.preventDefault();
    const first = Array.from(event.currentTarget.elements).find(element =>
      (element instanceof HTMLInputElement || element instanceof HTMLSelectElement || element instanceof HTMLTextAreaElement)
      && element.willValidate && !element.validity.valid);
    if (event.target !== first) return;
    const field = first as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;
    field.focus();
    onNotify('请检查任务配置', field.validationMessage, 'warning');
  };
  const title = task ? '编辑定时任务' : '新建定时任务';
  return <ScheduledDialog label={title} busy={busy} onClose={onClose}>
    <DialogHeader title={title} closeLabel="关闭任务表单" busy={busy} onClose={onClose} />
    <form onInvalid={notifyInvalidField} onSubmit={e => { e.preventDefault(); void save(); }}>
      <div className="scheduled-form-body dialog-body">
        <label>名称<input placeholder="例如，每日项目简报" required disabled={busy} value={name} onChange={e => setName(e.target.value)} /></label>
        <label>提示词<textarea required disabled={busy} rows={3} placeholder="写下每次运行时希望 Pulsara 做的事" value={prompt} onChange={e => setPrompt(e.target.value)} /></label>
        <div className="scheduled-fields">
          {!task && <label>供应商 / 模型<select required disabled={busy || Boolean(createdSessionId)} value={modelId} onChange={e=>{const next=modelConfigurations.find(item=>item.id===e.target.value);setModelId(e.target.value);setReasoning(next?.default_reasoning ?? null);}}><option value="">选择供应商和模型</option>{modelConfigurations.map(item=><option key={item.id} value={item.id} disabled={item.status!=='ready'}>{item.route_name ?? item.route_id} · {item.display_name ?? item.model_id}</option>)}</select></label>}
          <label>执行权限<select value={permission} disabled={busy} onChange={event => setPermission(event.target.value as PermissionMode)}><option value="read-only">只读</option><option value="ask-permissions">请求权限</option><option value="accept-edits">允许编辑</option><option value="bypass-permissions">允许全部操作</option></select></label>
          {!task && model?.reasoning.kind === 'selectable' && <label>推理强度<select disabled={busy || Boolean(createdSessionId)} value={reasoning?.kind==='budget_tokens' ? 'budget' : JSON.stringify(reasoning)} onChange={e=>setReasoning(e.target.value==='budget' ? {kind:'budget_tokens',tokens:Math.ceil(((model.reasoning.budget_tokens?.minimum ?? 0)+(model.reasoning.budget_tokens?.maximum ?? 0))/2)} : JSON.parse(e.target.value) as ReasoningSelectionPayload | null)}>{reasoningOptions.map(item=><option key={JSON.stringify(item.value)} value={JSON.stringify(item.value)}>{item.label}</option>)}{model.reasoning.budget_tokens?.minimum!=null && model.reasoning.budget_tokens.maximum!=null && <option value="budget">自定义推理预算</option>}</select></label>}
          {!task && reasoning?.kind==='budget_tokens' && <label>推理预算<input type="number" required step="1" disabled={busy || Boolean(createdSessionId)} min={model?.reasoning.budget_tokens?.minimum ?? undefined} max={model?.reasoning.budget_tokens?.maximum ?? undefined} value={reasoning.tokens} onChange={e=>setReasoning({kind:'budget_tokens',tokens:Number(e.target.value)})}/></label>}
        </div>
        {!task && !modelConfigurations.some(item=>item.status==='ready') && <p className="scheduled-muted">{modelCatalogLoading ? '模型目录正在载入，请稍候。' : <>还没有可用的模型。<button type="button" className="scheduled-settings-link" onClick={()=>{onClose();onOpenSettings('models');}}>配置模型</button></>}</p>}
        <div className="scheduled-fields scheduled-time-rule">
          <label>时间规则<select disabled={busy} value={kind} onChange={e => setKind(e.target.value as ScheduleRule['kind'])}><option value="daily">每天</option><option value="weekly">每周</option><option value="monthly">每月</option><option value="interval">固定间隔</option><option value="once">只运行一次</option></select></label>
          <label>时区<input value={timezone} disabled={busy} onChange={event => setTimezone(event.target.value)} placeholder="Asia/Shanghai" /></label>
        </div>
        {kind === 'once' ? (
          <label>运行时间{timezoneLabel && `（${timezoneLabel}）`}<input type="datetime-local" step="1" required disabled={busy} value={once} onChange={e => { setOnceChanged(true); setOnce(e.target.value); }} /></label>
        ) : kind === 'interval' ? (
          <div className="scheduled-fields">
            <label>间隔（秒）<input type="number" min="900" step="1" required disabled={busy} value={seconds} onChange={e => setSeconds(Number(e.target.value))} /></label>
            <label>固定起点（UTC）<input required disabled={busy} value={anchor} onChange={e => setAnchor(e.target.value)} /></label>
          </div>
        ) : <>
          <div className="scheduled-fields">
            <label>开始日期<input type="date" required disabled={busy} value={start} onChange={e => setStart(e.target.value)} /></label>
            <label>时间{timezoneLabel && `（${timezoneLabel}）`}<input type="time" required disabled={busy} value={time} onChange={e => setTime(e.target.value)} /></label>
          </div>
          {kind === 'monthly' && <label>每月几号<input type="number" min="1" max="31" step="1" required disabled={busy} value={day} onChange={e => setDay(Number(e.target.value))} /></label>}
          {kind === 'weekly' && <fieldset><legend>星期</legend><div className="scheduled-weekdays">{['一','二','三','四','五','六','日'].map((d,i) => <label key={d}><input type="checkbox" disabled={busy} checked={days.includes(i+1)} onChange={e => setDays(old => e.target.checked ? [...old,i+1].sort() : old.filter(x => x!==i+1))} />{d}</label>)}</div></fieldset>}
        </>}
      </div>
      <footer className="dialog-actions form-actions">
        {preview !== null && <p className="scheduled-preview"><Clock3 size={15} aria-hidden="true" /><span>{current?.status === 'ACTIVE' ? '下一次' : '启用后下一次'}：{preview || '正在计算…'}{timezoneLabel && ` · ${timezoneLabel}`}</span></p>}
        <button className="secondary-action" type="button" disabled={busy} onClick={onClose}>取消</button>
        <button className="primary-action" disabled={busy || (!task && (!model || model.status !== 'ready'))}>{busy ? '保存中…' : '保存任务'}</button>
      </footer>
    </form>
  </ScheduledDialog>;
}
