import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import path from 'node:path';
import { backendFor, hostPlatform, type ComputerBackend, type Platform } from './computer-platform';
import { isCanonicalIdentity, randomIdentity } from './identity';
import { CELL_BYTES, type ComputerRequest } from './computer-transport';

export type Reply = Record<string, unknown>;
export interface ComputerDevice {
  readonly platform: Platform;
  readonly backend: ComputerBackend | null;
  request(request: ComputerRequest, signal: AbortSignal): Promise<Reply>;
  onStop?: (sessionId: string, reason: string, held: unknown[]) => void;
  onLoss?: () => void;
  close(): Promise<void>;
}

export function failure(code: string, message: string, facts: Reply = {}): Reply {
  return {ok:false, error:{code, message}, ...facts};
}

/** A single inherited pipe. No address, shell, environment options or renderer endpoint. */
class NativePipe {
  private pending = new Map<string, {resolve: (reply: Reply) => void, reject: () => void}>();
  private closed = false;
  private readonly exit: Promise<void>;
  private readonly child: ChildProcessWithoutNullStreams;

  constructor(file: string, private readonly owner: ComputerDevice) {
    const child = this.child = spawn(file, [], {cwd:path.dirname(file), env:{}, stdio:'pipe'});
    this.exit = new Promise(resolve => child.once('close', () => { this.finish(true); resolve(); }));
    child.once('error', () => this.finish(true));
    child.stdin.on('error', () => this.finish(true));
    child.stdout.on('error', () => this.finish(true));
    child.stdout.on('end', () => this.finish(true));
    child.stderr.on('error', () => this.finish(true));
    child.stderr.resume(); // Never forward private payloads to the workbench log.
    const decoder = new TextDecoder('utf-8', {fatal:true});
    let bytes = 0, line = '';
    child.stdout.on('data', (chunk: Buffer) => {
      try {
        for (let start = 0; !this.closed && start < chunk.length;) {
          const end = chunk.indexOf(10, start);
          const part = chunk.subarray(start, end < 0 ? chunk.length : end);
          bytes += part.length;
          // One native reply per line, including any base64 payload, obeys
          // the Code Mode per-Cell in-flight allowance.
          if (bytes > CELL_BYTES) throw new Error();
          line += decoder.decode(part, {stream:end < 0});
          if (end < 0) break;
          this.accept(JSON.parse(line));
          bytes = 0; line = ''; start = end + 1;
        }
      } catch { this.finish(true); }
    });
  }

  private accept(frame: Reply) {
    if (isCanonicalIdentity(frame.stopped, 'session') && !('requestId' in frame)
        && typeof frame.reason === 'string' && Array.isArray(frame.held)) {
      this.owner.onStop?.(frame.stopped, frame.reason, frame.held);
      return;
    }
    const {requestId, ...reply} = frame;
    const pending = typeof requestId === 'string' && this.pending.get(requestId);
    const error = reply.error as Reply | undefined;
    if (!pending || typeof reply.ok !== 'boolean'
      || (!reply.ok && (typeof error?.code !== 'string' || typeof error.message !== 'string'))
      || ('held' in reply && !Array.isArray(reply.held))) throw new Error();
    pending.resolve(reply);
  }

  send(request: ComputerRequest, signal?: AbortSignal): Promise<Reply> {
    if (signal?.aborted) return Promise.resolve(failure('cancelled', '桌面请求已取消，未派发。'));
    const {requestId} = request;
    if (this.closed || this.pending.has(requestId)) throw new Error('原生通道不可用。');
    const line = JSON.stringify(request);
    if (Buffer.byteLength(line) > CELL_BYTES) {
      return Promise.resolve(failure('resource_exhausted', '桌面请求超过 Cell 在途容量，请缩小传输范围。'));
    }
    // Cancellation signals the native owner. Keep the reply slot until the
    // actual dispatch/cleanup result, including a late side effect, settles.
    const cancel = () => {
      if (!this.closed) this.child.stdin.write(JSON.stringify({cancel:requestId}) + '\n');
    };
    return new Promise<Reply>((resolve, reject) => {
      const clear = () => {
        signal?.removeEventListener('abort', cancel);
        this.pending.delete(requestId);
      };
      this.pending.set(requestId, {
        resolve: reply => { clear(); resolve(reply); },
        reject: () => { clear(); reject(new Error('原生通道已断开。')); },
      });
      signal?.addEventListener('abort', cancel, {once:true});
      this.child.stdin.write(line + '\n');
    });
  }

  private finish(lost: boolean) {
    if (this.closed) return;
    this.closed = true;
    this.child.stdin.end(); // EOF tells the helper to release owned input.
    for (const pending of this.pending.values()) pending.reject();
    if (lost) this.owner.onLoss?.();
  }

  close(): Promise<void> { this.finish(false); return this.exit; }
}

export class ComputerHelper implements ComputerDevice {
  readonly platform = hostPlatform(process.platform);
  readonly backend = backendFor(this.platform);
  onStop?: ComputerDevice['onStop'];
  onLoss?: ComputerDevice['onLoss'];
  private opening?: Promise<NativePipe>;
  constructor(private readonly root: string, private readonly packaged: boolean) {}

  private async open(backend: ComputerBackend, request: ComputerRequest) {
    const file = await backend.verifyExecutable(this.root, this.packaged);
    const pipe = new NativePipe(file, this);
    try {
      const status = await pipe.send({...request, requestId:randomIdentity('request'), method:'status', data:{}});
      if (!status.ok || status.platform !== this.platform || status.parentPid !== process.pid
          || !backend.acceptsPeer(status) || typeof status.interactive !== 'boolean') {
        throw new Error('原生程序与当前桌面连接不匹配。');
      }
      return pipe;
    } catch (error) { await pipe.close(); throw error; }
  }

  async request(request: ComputerRequest, signal: AbortSignal): Promise<Reply> {
    if (!this.backend) return failure('unsupported', '当前图形桌面没有已安装的原生控制后端。');
    // Never replace a lost helper within a live connection or replay work.
    let pipe: NativePipe;
    try { pipe = await (this.opening ??= this.open(this.backend, request)); }
    catch (error) {
      const detail = error instanceof Error ? error.message : '';
      return failure('unavailable', `无法验证或启动随包桌面程序，请检查 Pulsara 安装。${detail}`);
    }
    return pipe.send(request, signal);
  }

  async close() {
    const opening = this.opening;
    if (!opening) return;
    await opening.then(pipe => pipe.close(), () => {});
    this.opening = undefined;
  }
}
