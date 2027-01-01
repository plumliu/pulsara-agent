/** The private Python child is the only caller. The controller owns policy,
 * native method validation and settlement, including after abort. */
import { isCanonicalIdentity } from './identity';

// Python's existing asyncio.StreamReader line limit, including room for LF.
// The data limits are CodeModeLimits (§10.2), shared by all simultaneous calls.
export const CONTROL_LINE_BYTES = 64 * 1024;
export const CELL_BYTES = 32 * 1024 * 1024;
const HOST_BYTES = 128 * 1024 * 1024;
// Small releases and handoff share the separate control scratch, so ordinary
// in-flight data cannot fence cleanup. Larger transfers always need admission.
const control = new Set(['releaseAll', 'up', 'closeSession', 'handoff', 'forget']);

type ObjectValue = Record<string, unknown>;
export interface ComputerRequest {
  requestId: string;
  sessionId: string;
  cellId: string;
  callId: string;
  method: string;
  data: ObjectValue;
}
export interface ComputerController {
  connect?(): void;
  humanTurnStarted(sessionId: string): void;
  desktopIdle(sessionId: string): void;
  request(request: ComputerRequest, signal: AbortSignal): Promise<ObjectValue>;
  disconnect(): Promise<void> | void;
}

interface Transfer {
  size: number;
  offset: number;
  buffer?: Buffer;
}
interface Pending {
  request: ComputerRequest;
  abort: AbortController;
  transfer?: Transfer;
  charge: number;
}

function object(value: unknown): value is ObjectValue {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function exact(value: ObjectValue, ...names: string[]) {
  return Object.keys(value).length === names.length && names.every(name => Object.hasOwn(value, name));
}

function check(valid: unknown): asserts valid {
  if (!valid) throw new Error('Invalid computer control frame');
}

function checkedData(value: unknown): ObjectValue {
  check(object(value));
  function validate(item: unknown) {
    if (typeof item === 'number') check(Number.isFinite(item) && (!Number.isInteger(item) || Number.isSafeInteger(item)));
    if (typeof item === 'string') check(!/[\0\uD800-\uDFFF]/u.test(item));
    if (item && typeof item === 'object') {
      for (const [key, child] of Object.entries(item)) {
        check(!['__proto__', 'prototype', 'constructor'].includes(key));
        validate(key);
        validate(child);
      }
    }
  }
  validate(value);
  return value;
}

function failure(code: string, message: string): ObjectValue {
  return {ok:false, error:{code, message}};
}

function exhausted(result = false): ObjectValue {
  const warning = result ? '请先核实操作与释放状态，勿自动重试。' : '';
  return failure('resource_exhausted', warning + '桌面数据超出当前容量，请缩小图片、限制范围或按子树读取。');
}

// JSON bytes (including any PNG Base64) overlap their decoded representation
// or one in-flight Base64 line. Each write completes before the next chunk.
function charge(bytes: number) {
  return bytes + Math.max(bytes, Math.min(CONTROL_LINE_BYTES, 4 * Math.ceil(bytes / 3)));
}

function lineBytes(value: object) {
  return Buffer.byteLength(JSON.stringify(value)) + 1;
}

export class ComputerTransport {
  private readonly pending = new Map<string, Pending>();
  private closed = false;

  constructor(private readonly controller: ComputerController | undefined,
              private readonly write: (frame: object) => Promise<void>,
              private readonly fail: () => void) {}

  private reserve(call: Pending, bytes: number): boolean {
    let cell = 0, host = 0;
    for (const other of this.pending.values()) {
      host += other.charge;
      if (call.request.cellId === other.request.cellId) cell += other.charge;
    }
    if (cell + bytes > CELL_BYTES || host + bytes > HOST_BYTES) return false;
    call.charge += bytes;
    return true;
  }

  /** Called synchronously in pipe order. Never wait on native work here. */
  accept(value: unknown): void {
    if (this.closed) return;
    check(object(value));
    if (value.type === 'computer-human-turn' || value.type === 'computer-idle') {
      check(exact(value, 'type', 'sessionId') && isCanonicalIdentity(value.sessionId, 'session'));
      if (value.type === 'computer-human-turn') this.controller?.humanTurnStarted(value.sessionId);
      else this.controller?.desktopIdle(value.sessionId);
      return;
    }
    check(isCanonicalIdentity(value.requestId, 'request'));
    const {requestId} = value;
    const pending = this.pending.get(requestId);
    if (value.type === 'computer-cancel') {
      check(exact(value, 'type', 'requestId'));
      // Cancellation may cross an already-written result. Never look up a
      // session or a call by any other ID, or release another request's input.
      pending?.abort.abort();
      if (pending?.transfer) {
        pending.transfer = undefined;
        this.run(pending, failure('cancelled', '已在派发前取消桌面操作。'));
      }
      return;
    }
    if (value.type === 'computer-chunk') {
      const transfer = pending?.transfer;
      check(transfer && exact(value, 'type', 'requestId', 'offset', 'value')
        && value.offset === transfer.offset && typeof value.value === 'string' && value.value.length > 0);
      const bytes = Buffer.from(value.value, 'base64');
      check(bytes.toString('base64') === value.value && bytes.length <= transfer.size - transfer.offset);
      if (transfer.buffer) bytes.copy(transfer.buffer, transfer.offset);
      transfer.offset += bytes.length;
      return;
    }
    check(value.type === 'computer-request');
    if (pending) {
      const transfer = pending.transfer;
      check(transfer && exact(value, 'type', 'requestId', 'complete') && value.complete === true
        && transfer.offset === transfer.size);
      pending.transfer = undefined;
      if (pending.abort.signal.aborted) this.run(pending, failure('cancelled', '已在派发前停止桌面操作。'));
      else if (!transfer.buffer) this.run(pending, exhausted());
      else {
        const json = new TextDecoder('utf-8', {fatal:true}).decode(transfer.buffer);
        pending.request.data = checkedData(JSON.parse(json));
        this.run(pending);
      }
      return;
    }
    const {sessionId, cellId, callId, method, transfer} = value;
    check(isCanonicalIdentity(sessionId, 'session') && isCanonicalIdentity(cellId, 'cell')
      && isCanonicalIdentity(callId, 'call') && typeof method === 'string' && /^[a-zA-Z]+$/.test(method)
      && exact(value, 'type', 'requestId', 'sessionId', 'cellId', 'callId', 'method', transfer === undefined ? 'data' : 'transfer'));
    const call: Pending = {
      request:{requestId, sessionId, cellId, callId, method, data:{}}, abort:new AbortController(), charge:0,
    };
    if (transfer !== undefined) {
      check(object(transfer) && exact(transfer, 'purpose', 'bytes', 'encoding')
        && transfer.purpose === 'request' && transfer.encoding === 'base64-json-utf8'
        && typeof transfer.bytes === 'number' && Number.isSafeInteger(transfer.bytes) && transfer.bytes > 0);
      const size = transfer.bytes;
      call.transfer = {size, offset:0};
      if (this.reserve(call, charge(size))) call.transfer.buffer = Buffer.allocUnsafe(size);
      this.pending.set(requestId, call);
    } else {
      call.request.data = checkedData(value.data);
      this.pending.set(requestId, call);
      this.run(call, control.has(method) || this.reserve(call, lineBytes(value)) ? undefined : exhausted());
    }
  }

  private run(call: Pending, rejection?: ObjectValue) {
    void this.respond(call, rejection).catch(() => {
      if (!this.closed) this.fail();
    }).finally(() => this.pending.delete(call.request.requestId));
  }

  private async respond(call: Pending, rejection?: ObjectValue) {
    const {requestId} = call.request;
    let result: ObjectValue;
    if (rejection) result = rejection;
    else if (!this.controller) result = failure('unavailable', '桌面控制暂不可用。');
    else {
      try {
        result = await this.controller.request(call.request, call.abort.signal);
      } catch {
        result = failure('native_error', '桌面控制异常，操作与清理结果未知。请核实当前状态，勿自动重试。');
      }
    }
    if (this.closed) return;
    check(object(result) && typeof result.ok === 'boolean' && !Object.hasOwn(result, 'type')
      && !Object.hasOwn(result, 'transfer') && !Object.hasOwn(result, 'requestId'));
    const header = {type:'computer-result', requestId};
    const encoded = JSON.stringify(result);
    const total = lineBytes(header) + Buffer.byteLength(encoded) - 1;
    const chunked = total > CONTROL_LINE_BYTES;
    const {effect, held, ...payload} = result;
    if ((chunked || !control.has(call.request.method)) && !this.reserve(call, chunked ? charge(total) : total)) {
      const error = {...header, ...exhausted(true), effect, held};
      await this.write(lineBytes(error) <= CONTROL_LINE_BYTES ? error : {...header, ...exhausted(true)});
      return;
    }
    if (!chunked) {
      await this.write({...header, ...result});
      return;
    }
    // Preserve compact action/cleanup facts even if other Cell work fills
    // the receiving VM's data allowance before the body can be admitted.
    const complete: ObjectValue = {...header, complete:true};
    const facts = {...(effect !== undefined ? {effect} : {}), ...(held !== undefined ? {held} : {})};
    const separate = Object.keys(facts).length > 0 && lineBytes({...complete, ...facts}) <= CONTROL_LINE_BYTES;
    const body = Buffer.from(separate ? JSON.stringify(payload) : encoded);
    const size = body.length;
    await this.write({...header, transfer:{purpose:'result', bytes:size, encoding:'base64-json-utf8'}});
    for (let offset = 0; offset < size && !this.closed;) {
      const chunk = {type:'computer-chunk', requestId, offset, value:''};
      const capacity = 3 * Math.floor((CONTROL_LINE_BYTES - lineBytes(chunk)) / 4);
      const part = body.subarray(offset, offset + capacity);
      chunk.value = part.toString('base64');
      await this.write(chunk);
      offset += part.length;
    }
    if (!this.closed) await this.write(separate ? {...complete, ...facts} : complete);
  }

  stop(sessionId: string, reason: string): void {
    if (this.closed) return;
    const frame = {type:'computer-stop', sessionId, reason};
    if (!isCanonicalIdentity(sessionId, 'session') || !reason.trim() || lineBytes(frame) > CONTROL_LINE_BYTES) {
      this.fail();
      return;
    }
    // Already-dispatched calls are stopped by the controller. Prevent partial
    // uploads from reaching that controller after the next user turn.
    for (const call of this.pending.values()) {
      if (call.request.sessionId === sessionId && call.transfer) {
        call.abort.abort();
        call.transfer.buffer = undefined;
      }
    }
    void this.write(frame).catch(() => { if (!this.closed) this.fail(); });
  }

  async close() {
    this.closed = true;
    for (const call of this.pending.values()) call.abort.abort();
    this.pending.clear();
    await this.controller?.disconnect();
  }
}
