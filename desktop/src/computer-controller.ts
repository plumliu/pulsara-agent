import { isDeepStrictEqual } from 'node:util';
import { isCanonicalIdentity, randomIdentity } from './identity';
import { failure, type ComputerDevice, type Reply } from './computer-helper';
import type { App, Instance, Platform } from './computer-platform';
import type { ComputerRequest } from './computer-transport';
import type { SystemPermissionId } from './system-permissions';

type Control = 'agent' | 'user';
interface Held {target: Reply; key?: string; button?: string; route: string; uncertain: boolean}
interface Activity {sessionId: string; app?: string; window?: string; method: string; route?: string}
export interface ComputerState {
  platform: Platform;
  supported: boolean;
  connected: boolean;
  control: Control;
  activity?: Activity;
  running: boolean;
  held: Held[];
  notice: string;
  cleaning: boolean;
}
export interface ComputerUI {
  permissionRequired?(sessionId: string, id: SystemPermissionId): void;
  locked(): boolean | null;
  handoff(request: {sessionId: string; reason: string}): boolean;
  stop(sessionId: string, reason: string): void;
  render(state: ComputerState): void;
}

// One live ROOT, not a persisted permission store. Native code independently
// resolves the installation, executable and process birth time before use.
interface Owner {
  sessionId: string;
  cellId: string;
  callId: string;
  windows: Map<number, Map<string, string>>;
  held: Held[];
  abort: AbortController;
  used: boolean;
}

const reads = new Set(['apps', 'windows', 'observe', 'elementAt', 'actions', 'actionSchema']);
const actions = new Set(['launch','show','activate','perform','invoke','setValue','selectText',
  'move','click','scroll','drag','typeText','paste','pressKey','down']);
const cleanup = new Set(['releaseAll','up','forget','closeSession']);
const routed = new Set(['move','click','scroll','drag','typeText','paste','pressKey','down']);
const foreground = new Set(['launch','show','activate']);
const cancelled = () => failure('cancelled', '桌面请求已取消，未派发。请重新检查目标。');
const conflict = () => failure('input_conflict', '存在尚未释放的输入。请由持有者先释放，再重新开始操作。');
function controlEffect(dispatch: string, extra: Reply = {}) {
  return {via:'control', dispatch, foregroundChanged:null, pointerMoved:null, ...extra};
}
function windowKey(value: unknown) {
  const ref = value as Reply;
  return isCanonicalIdentity(ref?.observationId, 'observation') && typeof ref.index === 'number' && Number.isSafeInteger(ref.index) && ref.index > 0
    ? `${ref.observationId}/${ref.index}` : undefined;
}

function validTarget(data: Reply) {
  const target = data.target as Reply;
  if (!isCanonicalIdentity(target?.instanceId, 'desktop-instance')) return false;
  if (target.kind === 'DESKTOP_APP') return !('windowId' in target) && !('window' in data);
  return target.kind === 'DESKTOP_WINDOW' && isCanonicalIdentity(target.windowId, 'desktop-window') && !!windowKey(data.window);
}

function routeFor({method, data}: ComputerRequest) {
  return routed.has(method) ? ((data.options as Reply)?.route ?? 'direct') : undefined;
}

// Node's promise chain serializes complete gestures. A cancelled waiter can
// leave immediately without letting its successor overtake the running action.
class Serial {
  private tail = Promise.resolve();
  run(signal: AbortSignal, task: () => Promise<Reply>): Promise<Reply> {
    if (signal.aborted) return Promise.resolve(cancelled());
    return new Promise((resolve, reject) => {
      // Release the request payload now, even if the previous gesture lasts
      // much longer than the cancelled waiter's lifetime.
      const abort = () => { task = async () => cancelled(); resolve(cancelled()); };
      signal.addEventListener('abort', abort, {once:true});
      this.tail = this.tail.then(async () => {
        signal.removeEventListener('abort', abort);
        if (!signal.aborted) {
          try { resolve(await task()); } catch (error) { reject(error); }
        }
      });
    });
  }
}

export class ComputerController {
  private connected = false;
  private lost = false;
  private readonly permitted = new Set<'accessibility'|'capture'>();
  private control: Control = 'agent';
  private notice = '';
  private readonly owners = new Map<string, Owner>();
  // A new user turn in A must not restart an interrupted turn in B.
  private readonly interrupted = new Set<string>();
  private readonly operations = new Set<Activity>();
  private readonly deviceQueue = new Serial();
  private readonly settling = new Map<Owner, Promise<Reply>>();
  // Retain the last operation only while its ROOT or a desktop Cell still runs.
  private readonly tasks = new Map<string, Activity>();

  constructor(private readonly device: ComputerDevice, private readonly ui: ComputerUI) {
    device.onLoss = () => this.loss();
    device.onStop = (id, reason, held) => {
      const owner = this.owners.get(id);
      if (!owner) return;
      owner.held = held as Held[];
      if (reason === 'locked' || reason === 'permission_required') this.invalidate(reason);
      else {
        void this.retire(owner, reason);
        this.publish();
      }
    };
  }

  connect() {
    this.connected = true;
    this.lost = false;
    this.permitted.clear();
    if (this.control === 'agent') this.notice = '';
    this.publish();
  }

  humanTurnStarted(sessionId: string) {
    if (!this.connected || this.lost || Array.from(this.owners.values()).some(o => o.abort.signal.aborted && o.held.length)) return;
    this.interrupted.delete(sessionId);
    if (this.control !== 'user') return;
    // New operations still join outstanding physical cleanup before dispatch.
    this.tasks.clear();
    this.control = 'agent';
    this.notice = '';
    this.publish();
  }

  desktopIdle(sessionId: string) {
    // Presentation only. The selection and any outstanding releases have
    // their own lifetimes, including when another ROOT is still working.
    if (this.tasks.delete(sessionId)) this.publish();
  }

  private paused(sessionId: string) {
    return this.control === 'user' || this.interrupted.has(sessionId);
  }

  async retryRelease() {
    for (const owner of this.owners.values()) {
      if (!this.lost && owner.abort.signal.aborted && owner.held.length) {
        await this.request({...this.ids(owner), method:'releaseAll', data:{}}, new AbortController().signal);
      }
    }
  }

  takeOver() {
    if (this.control === 'user' || this.lost) return;
    this.control = 'user';
    this.notice = '';
    this.invalidate('takeover');
  }

  screenLocked() { this.invalidate('locked'); }

  // Losing OS access invalidates every live selection. Only a takeover
  // transfers control to the user and requires an explicit return.
  private invalidate(reason: string) {
    if (this.lost) return;
    if (reason !== 'takeover') this.tasks.clear();
    for (const owner of this.owners.values()) {
      if (this.control === 'user') this.interrupted.add(owner.sessionId);
      if (!owner.abort.signal.aborted) this.retire(owner, reason);
    }
    this.publish();
  }

  private loss() {
    if (this.lost) return;
    this.lost = true;
    this.control = 'user';
    this.notice = '原生连接中断，派发或释放结果未知。请检查键鼠及应用状态并重启工作台。';
    for (const owner of [...this.owners.values(), ...this.settling.keys()]) {
      owner.abort.abort();
      owner.held = owner.held.map(key => ({...key, uncertain:true}));
      if (this.connected && this.owners.has(owner.sessionId)) this.ui.stop(owner.sessionId, 'disconnected');
    }
    this.publish();
  }

  async disconnect() {
    this.connected = false;
    this.invalidate('disconnected');
    await Promise.allSettled(this.settling.values());
    await this.device.close();
    this.owners.clear();
    this.interrupted.clear();
    this.publish();
  }

  private publish() {
    const owners = [...this.owners.values(), ...this.settling.keys()];
    const active = Array.from(this.operations);
    this.ui.render({platform:this.device.platform, supported:!!this.device.backend && !this.lost, connected:this.connected,
      control:this.control, running:active.length > 0,
      activity:active.find(item => actions.has(item.method)) ?? active.at(-1) ?? Array.from(this.tasks.values()).at(-1),
      held:owners.flatMap(owner => owner.held), notice:this.settling.size && !this.lost ? '正在确认输入释放结果…' : this.notice,
      cleaning:this.settling.size > 0});
  }

  private session(request: ComputerRequest): Owner {
    const {sessionId,cellId,callId} = request;
    let owner = this.owners.get(sessionId);
    if (!owner) {
      owner = {sessionId,cellId,callId,abort:new AbortController(),windows:new Map(),held:[],used:false};
      this.owners.set(sessionId, owner);
    }
    owner.cellId = cellId;
    owner.callId = callId;
    return owner;
  }

  private retire(owner: Owner, reason?: string, request?: ComputerRequest): Promise<Reply> {
    const {sessionId} = owner;
    owner.abort.abort();
    owner.windows.clear();
    this.owners.delete(sessionId);
    if (reason !== 'takeover') this.tasks.delete(sessionId);
    if (reason && this.connected) this.ui.stop(sessionId, reason);
    const closing = this.cleanup(owner, request ?? {...this.ids(owner), method:'closeSession', data:{}});
    this.settling.set(owner, closing);
    void closing.then(reply => {
      if (owner.held.length) {
        // A live helper can still release the original pair on explicit
        // request, for example after the user lets go of the same key.
        if (!this.lost) {
          this.control = 'user';
          this.invalidate('input_conflict');
          owner.held = owner.held.map(item => ({...item, uncertain:true}));
          this.notice = '释放结果未知。请检查按键及鼠标状态，确认后从菜单栏重试释放。';
        }
        this.owners.set(sessionId, owner);
      } else if (!reply.ok && !this.lost) {
        this.notice = '未能确认清理结果，请检查实际桌面状态。';
      }
      this.settling.delete(owner);
      this.publish();
    });
    return closing;
  }

  private async cleanup(owner: Owner | undefined, request: ComputerRequest): Promise<Reply> {
    if (!owner?.used) return {ok:true, held:[], effect:controlEffect('none', {released:[]})};
    if (this.lost) return failure('disconnected', '原生连接中断，无法确认输入是否已释放，请手动检查。',
      {effect:controlEffect('unknown'), held:owner.held});
    // Never admission-gate release on a selected window or the cancelled operation's signal.
    return this.native(owner, request, new AbortController().signal);
  }

  private permissions(reply: Reply) {
    // A first-time missing permission blocks the requested channel. Once a
    // granted OS permission is lost, revoke all live roots on this desktop.
    for (const permission of ['accessibility','capture'] as const) {
      if (reply[permission] === false || reply.requiredGrant === permission) {
        if (this.permitted.delete(permission) && this.control === 'agent') this.invalidate('permission_required');
      } else if (reply[permission] === true) this.permitted.add(permission);
    }
  }

  private async native(owner: Owner, request: ComputerRequest, signal: AbortSignal): Promise<Reply> {
    owner.used = true;
    try {
      const reply = await this.device.request(request, signal);
      if (Array.isArray(reply.held)) {
        owner.held = reply.held as Held[];
      }
      if (signal.aborted && reads.has(request.method) && reply.ok) {
        // A completed input keeps its native effect. Late private observations
        // have no delivery authority after cancellation or a user takeover.
        return failure('cancelled', '桌面读取已停止，未交付内容。', {held:owner.held});
      }
      const rows = reply.ok && Array.isArray(reply.windows) ? reply.windows
        : reply.receiverWindow ? [reply.receiverWindow] : [];
      if (request.data.instance && (rows.length || (reply.ok && request.method === 'windows'))) {
        const {pid} = request.data.instance as Instance;
        // Only windows() enumerates the instance. Observation and conflict
        // reports update individual labels without evicting the others.
        const titles = request.method === 'windows' && reply.complete === true
          ? new Map<string,string>() : owner.windows.get(pid) ?? new Map<string,string>();
        for (const row of rows) {
          const key = windowKey(row.ref);
          if (key && typeof row.title === 'string') titles.set(key, row.title);
        }
        owner.windows.set(pid,titles);
      }
      const code = (reply.error as Reply)?.code;
      if (code === 'locked') this.screenLocked();
      if (reply.ok && request.data.instance && !cleanup.has(request.method)) this.permitted.add('accessibility');
      if (reply.ok && reply.pngBase64) this.permitted.add('capture');
      this.permissions(reply);
      const grant = reply.requiredGrant;
      if (!signal.aborted && (grant === 'accessibility' || grant === 'capture')) {
        this.ui.permissionRequired?.(owner.sessionId, grant);
      }
      return reply;
    } catch {
      this.loss();
      const action = actions.has(request.method) || cleanup.has(request.method);
      return failure('disconnected', '原生连接中断，请检查实际效果和键鼠状态，避免重复操作。',
        {held:owner.held, ...(action ? {effect:controlEffect('unknown')} : {})});
    }
  }

  private async status(request: ComputerRequest, signal: AbortSignal): Promise<Reply> {
    const lock = this.ui.locked();
    const native = this.device.backend && !this.lost ? await this.device.request(request, signal).catch(() => {
      this.loss(); return {} as Reply;
    }) : {};
    this.permissions(native);
    const owner = this.owners.get(request.sessionId) ?? Array.from(this.settling.keys()).find(o => o.sessionId === request.sessionId);
    if (owner && Array.isArray(native.held) && !this.lost) owner.held = native.held as Held[];
    const connected = native.ok === true && this.connected && !this.lost;
    const locked = lock === true || native.locked === true ? true : lock === false && native.locked === false ? false : null;
    if (connected && locked !== false) this.screenLocked();
    return {ok:true, platform:this.device.platform, connected, control:!connected ? 'unknown' : this.paused(request.sessionId) ? 'user' : 'agent',
      locked, held:owner?.held ?? [],
      accessibility:native.accessibility, capture:native.capture, keys:native.keys, modifiers:native.modifiers,
      ...(connected && locked === false && native.systemDialog === true ? {systemDialog:true} : {}),
      interactive:locked === true ? false : locked === null ? null : native.interactive, warnings:native.warnings,
      ...(native.error ? {issues:[(native.error as Reply).message]} : {})};
  }

  private gate(sessionId: string, signal: AbortSignal): Reply | undefined {
    if (signal.aborted) return cancelled();
    if (!this.connected || this.lost) return failure('disconnected', '桌面连接已断开，请用户检查实际状态。');
    if (!this.device.backend) return failure('unsupported', '当前图形桌面尚无原生后端。请查看 computer.status()。');
    if (this.paused(sessionId)) {
      this.interrupted.add(sessionId);
      return failure('interference', '用户已接管，本轮桌面操作已暂停。等用户发起下一轮后重新选择目标。', {interference:['user']});
    }
    if (this.ui.locked() !== false) {
      this.screenLocked();
      return failure('locked', '无法确认交互桌面已解锁。请在桌面解锁后重新选择目标。');
    }
  }

  private ids({sessionId, cellId, callId}: Owner) {
    return {sessionId, cellId, callId, requestId:randomIdentity('request')};
  }

  async request(request: ComputerRequest, cancel: AbortSignal): Promise<Reply> {
    const {method, data, sessionId} = request;
    if (method === 'status') return this.status(request, cancel);
    if (cleanup.has(method)) {
      if (method === 'closeSession') {
        this.interrupted.delete(sessionId);
        this.desktopIdle(sessionId);
      }
      // An explicit release racing a Stop joins the original cleanup instead
      // of reporting an empty set merely because the owner has been revoked.
      for (const [retiring, result] of this.settling) {
        if (retiring.sessionId === sessionId) return result;
      }
      const owner = this.owners.get(sessionId);
      if (method === 'closeSession' && owner) return this.retire(owner, undefined, request);
      const result = await this.cleanup(owner, request);
      if (owner?.abort.signal.aborted && !owner.held.length && result.ok && this.owners.get(sessionId) === owner) {
        this.owners.delete(sessionId);
        this.notice = '';
      }
      this.publish();
      return result;
    }
    const blocked = this.gate(sessionId, cancel);
    if (blocked) return blocked;
    if (!reads.has(method) && !actions.has(method) && method !== 'handoff') return failure('invalid_argument', '未知的桌面操作。');
    const owner = this.session(request);
    const signal = AbortSignal.any([cancel, owner.abort.signal]);
    if (method === 'handoff') {
      if (typeof data.reason !== 'string' || !data.reason.trim()) return failure('invalid_argument', '请提供接管原因。');
      if (Array.from(this.owners.values()).some(other => other !== owner && other.held.length)
          || Array.from(this.operations).some(op => op.sessionId !== sessionId && op.method === 'down')) return conflict();
      this.takeOver();
      const shown = this.ui.handoff({sessionId,reason:data.reason});
      const released = await this.settling.get(owner);
      await Promise.allSettled(this.settling.values());
      const detail = {released:(released?.effect as Reply)?.released ?? []};
      if (released?.ok !== true || owner.held.length) {
        return failure('input_conflict', '控制已暂停，释放结果未知。请用户检查键鼠及接管状态。', {
          effect:controlEffect(shown ? 'partial' : 'unknown', detail), held:owner.held,
        });
      }
      const facts = {effect:controlEffect(shown ? 'sent' : 'none', detail), held:owner.held};
      return shown ? {ok:true, ...facts} : failure('unavailable', '控制已暂停，无法显示接管请求。请告知用户。', facts);
    }
    if (this.settling.size) await Promise.allSettled(this.settling.values());
    const instance = data.instance as Instance | undefined;
    const app = method === 'launch' ? data.app as App : instance?.app;
    const route = routeFor(request);
    if (route !== undefined && route !== 'direct' && route !== 'system') return failure('invalid_argument', '无效的输入路线。');
    const win = windowKey(data.window);
    const title = () => win && instance ? owner.windows.get(instance.pid)?.get(win) ?? '' : undefined;
    if (method !== 'apps' && method !== 'actionSchema') {
      const backend = this.device.backend;
      if (!backend?.validApp(app) || (method !== 'launch'
          && (!backend.validInstance(instance) || (method !== 'windows' && !validTarget(data))))) {
        return failure('stale_target', '无法确认目标应用来源及归属，请重新发现目标。');
      }
      if (route === 'system' && !win) return failure('invalid_argument', '系统输入要求已选中的具体窗口。');
    }

    const run = async () => {
      const stopped = this.gate(sessionId, signal);
      if (stopped) return stopped;
      if (actions.has(method)) {
        for (const other of this.owners.values()) {
          if (other.held.some(h => foreground.has(method) || other !== owner || h.uncertain || !isDeepStrictEqual(h.target,data.target)
            || (route && h.route !== route))) return conflict();
        }
      }
      const activity = {sessionId, method, app:app?.name, window:title(), route};
      this.tasks.delete(sessionId);
      this.tasks.set(sessionId, activity);
      this.operations.add(activity);
      this.publish();
      try {
        const result = await this.native(owner, request, signal);
        if (!signal.aborted && this.tasks.get(sessionId) === activity) {
          this.tasks.set(sessionId, {...activity, window:title()});
        }
        return result;
      } finally { this.operations.delete(activity); this.publish(); }
    };
    return actions.has(method) ? this.deviceQueue.run(signal, run) : run();
  }
}
