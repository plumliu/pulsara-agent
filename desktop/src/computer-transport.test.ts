import assert from 'node:assert/strict';
import {test} from 'node:test';
import {setImmediate} from 'node:timers/promises';
import {CONTROL_LINE_BYTES, ComputerTransport, type ComputerController, type ComputerRequest} from './computer-transport';
import {randomIdentity} from './identity';

function header() {
  return {type:'computer-request', requestId:randomIdentity('request'), sessionId:randomIdentity('session'),
    cellId:randomIdentity('cell'), callId:randomIdentity('call'), method:'typeText'};
}
function start(frame: ReturnType<typeof header>, body: Buffer) {
  return {...frame, transfer:{purpose:'request', bytes:body.length, encoding:'base64-json-utf8'}};
}
function chunk({requestId}: ReturnType<typeof header>, offset: number, body: Buffer) {
  return {type:'computer-chunk', requestId, offset, value:body.toString('base64')};
}
function complete({requestId}: ReturnType<typeof header>) {
  return {type:'computer-request', requestId, complete:true};
}
function fixture(request: ComputerController['request'], write?: (frame: object) => Promise<void>) {
  const messages: Record<string, any>[] = [];
  const errors: string[] = [];
  const channel = new ComputerTransport({request, humanTurnStarted() {}, desktopIdle() {}, disconnect() {}}, async frame => {
    assert.ok(Buffer.byteLength(JSON.stringify(frame)) + 1 <= CONTROL_LINE_BYTES);
    messages.push(frame);
    if (write) await write(frame);
  }, () => errors.push('invalid frame'));
  return {channel, messages, errors};
}

test('chunked requests dispatch once after complete, large results wait for each physical write', async () => {
  const request = header();
  const data = {text:'🟢内容\n'.repeat(CONTROL_LINE_BYTES)};
  const body = Buffer.from(JSON.stringify(data));
  const observed: ComputerRequest[] = [];
  const response = {ok:true, complete:true, nodes:[{value:data.text}], pngBase64:body.toString('base64')};
  let release!: () => void;
  const blocked = new Promise<void>(resolve => { release = resolve; });
  const {channel,messages,errors} = fixture(async value => {
    observed.push(value);
    return response;
  }, async value => { if ('transfer' in value) await blocked; });
  channel.accept(start(request, body));
  // Deliberately split a Unicode scalar. Only the full byte stream is UTF-8.
  const stride = Math.floor(CONTROL_LINE_BYTES / 2) - 1;
  for (let offset = 0; offset < body.length; offset += stride) {
    channel.accept(chunk(request, offset, body.subarray(offset, offset + stride)));
  }
  assert.equal(observed.length, 0);
  channel.accept(complete(request));
  await setImmediate();
  assert.equal(observed.length, 1);
  assert.deepEqual({type:request.type,...observed[0]}, {...request, data});
  assert.equal(messages.length, 1);
  assert.deepEqual(messages[0], {type:'computer-result', requestId:request.requestId,
    transfer:{purpose:'result',bytes:Buffer.byteLength(JSON.stringify(response)),encoding:'base64-json-utf8'}});
  // Stop is independent of a stalled screenshot.
  channel.stop(request.sessionId, 'locked');
  assert.deepEqual(messages[1], {type:'computer-stop',sessionId:request.sessionId,reason:'locked'});
  release();
  await setImmediate();
  const parts: Buffer[] = [];
  let bytes = 0;
  for (const frame of messages.slice(2,-1)) {
    assert.equal(frame.type, 'computer-chunk');
    assert.equal(frame.requestId, request.requestId);
    assert.equal(frame.offset, bytes);
    const part = Buffer.from(frame.value,'base64');
    bytes += part.length;
    parts.push(part);
  }
  assert.deepEqual(JSON.parse(Buffer.concat(parts).toString('utf8')), response);
  assert.deepEqual(messages.at(-1), {type:'computer-result', requestId:request.requestId, complete:true});
  assert.deepEqual(errors, []);
  await channel.close();
});

test('user stop prevents an incomplete upload from starting on a later turn', async () => {
  let count = 0;
  const {channel,messages} = fixture(async () => { count++; return {ok:true}; });
  const request = header(), data = Buffer.from('{}');
  channel.accept(start(request, data));
  channel.stop(request.sessionId,'interference');
  channel.accept(chunk(request,0,data));
  channel.accept(complete(request));
  assert.equal(count, 0);
  assert.equal(messages[1].error.code, 'cancelled');
  await channel.close();
});

test('cancel only signals the original request, retaining effects and held input on settlement', async () => {
  let settle!: (value: Record<string, unknown>) => void;
  const one = header(), two = header(), three = header();
  const signals = new Map<string, AbortSignal>();
  const {channel,messages,errors} = fixture(async ({requestId}, signal) => {
    signals.set(requestId, signal);
    if (requestId === one.requestId) return new Promise(resolve => { settle = resolve; });
    return {ok:true};
  });
  channel.accept({...one, data:{}});
  channel.accept({...two, data:{}});
  channel.accept({type:'computer-cancel', requestId:one.requestId});
  channel.accept(start(three,Buffer.from('{}')));
  channel.accept({type:'computer-cancel', requestId:three.requestId});
  assert.equal(signals.get(one.requestId)?.aborted, true);
  assert.equal(signals.get(two.requestId)?.aborted, false);
  assert.equal(signals.size, 2);
  await setImmediate();
  assert.equal(messages.length, 2);
  assert.equal(messages.find(item => item.requestId === three.requestId)?.error.code,'cancelled');
  const reply = {ok:false,error:{code:'cancelled',message:'cancelled'},effect:{dispatch:'partial'},held:[]};
  settle(reply);
  await setImmediate();
  assert.deepEqual(messages.at(-1), {type:'computer-result', requestId:one.requestId, ...reply});
  channel.accept({type:'computer-cancel',requestId:one.requestId});
  assert.equal(messages.length, 3);
  assert.deepEqual(errors, []);
  await channel.close();
});

test('malformed identity, data or byte stream never reaches controller', async () => {
  let dispatches = 0;
  const {channel} = fixture(async () => { dispatches++; return {ok:true}; });
  const request = header(), body = Buffer.from('{"name":"测试"}');
  for (const field of ['requestId','sessionId','cellId','callId']) {
    assert.throws(() => channel.accept({...request, data:{}, [field]:randomIdentity('image')}));
  }
  for (const data of [[], {key:'\ud800'}, {key:Infinity}, JSON.parse('{"nested":{"__proto__":123}}')]) {
    assert.throws(() => channel.accept({...request,data}));
  }
  assert.throws(() => channel.accept({...request,data:{},other:true}));
  assert.throws(() => channel.accept({...request,transfer:{...start(request, body).transfer,purpose:'result'}}));
  channel.accept(start(request, body));
  const first = chunk(request, 0, body.subarray(0,2));
  channel.accept(first);
  for (const invalid of [
    first, complete(request), chunk(request, 2, body), chunk(header(),2,body.subarray(2)),
    {...first,offset:2,value:'QQ==' + '!'}, {...first,offset:true}, {...request,data:{}},
  ]) assert.throws(() => channel.accept(invalid));
  assert.equal(dispatches, 0);
  await channel.close();
});

test('disconnect joins controller cleanup and suppresses writes on a retired pipe', async () => {
  const request = header();
  let settled!: () => void;
  let aborted = false;
  let disconnected = false;
  const channel = new ComputerTransport({
    humanTurnStarted() {},
    desktopIdle() {},
    request:(_, signal) => new Promise(resolve => {
      signal.addEventListener('abort', () => { aborted = true; });
      settled = () => resolve({ok:true});
    }),
    async disconnect() {
      assert.equal(aborted,true);
      settled();
      await setImmediate();
      disconnected = true;
    },
  }, async () => assert.fail('late response crossed a closed connection'), () => assert.fail('unexpected error'));
  channel.accept({...request, data:{}});
  await channel.close();
  assert.equal(disconnected,true);
});

// Exercise the production child entry point on POSIX (the kernel also runs on
// Linux under WSL). Neither the test application nor the controller uses a
// database, a user's saved settings or a native device.
test('private child stdio keeps bidirectional transfers and native cleanup off inherited descriptors', {timeout:15000}, async () => {
  const {mkdtemp, realpath, rm} = await import('node:fs/promises');
  const path = await import('node:path');
  const {PythonRuntime} = await import('./runtime.js');
  const {desktopResourcePaths} = await import('./resource-paths.js');
  const {posixHostOperations} = await import('./host-posix.js');
  const home = await realpath(await mkdtemp('/tmp/pd-')); // Unix diagnostic socket pathname bound.
  const root = path.resolve(__dirname,'../..');
  const child = String.raw`
import asyncio, os, subprocess, sys
from pulsara_agent import desktop_runtime as runtime
from pulsara_agent.desktop_app.application import DatabaseDataPlaneState
from pulsara_agent.identity import random_id

class App:
    database_state = DatabaseDataPlaneState.READY
    origin = "http://127.0.0.1:1234"
    def __init__(self, computer_host, **kwargs):
        self.host = computer_host
        self.stops = asyncio.Queue()
        self.host.subscribe_stop(lambda *args: self.stops.put_nowait(args))
    async def start(self):
        subprocess.run([sys.executable, '-c', "import os; assert os.read(0,1) == b''; os.write(1,b'diagnostic')"], check=True)
        ids = dict(session_id=random_id("session"), cell_id=random_id("cell"), call_id=random_id("call"))
        self.host.human_turn_started(ids["session_id"])
        data = {"text":"🌏星\n"*100000}
        assert await self.host.request(**ids,method="typeText",data=data) == dict(ok=True,**data)
        cancel = asyncio.Event()
        ids["call_id"] = random_id("call")
        action = asyncio.create_task(self.host.request(**ids,method="click",data={},cancel=cancel))
        assert await self.stops.get() == (ids["session_id"], "locked")
        cancel.set()
        assert (await action)["effect"]["dispatch"] == "partial"
        self.host.desktop_idle(ids["session_id"])
    async def aclose(self):
        assert self.stops.get_nowait() == (None,"disconnected")

original = runtime.run_desktop_child
async def run(*args, **kwargs):
    return await original(*args, **kwargs, application_factory=App, database_preparer=lambda *a,**kw:None)
runtime.run_desktop_child = run
runtime.main()
`;
  const events: string[] = [];
  const calls: string[] = [];
  let diagnostic = '', closed = 0;
  let activeSession: string | undefined;
  const runtime = new PythonRuntime(desktopResourcePaths(home), home, event => events.push(event.type), {
    ...posixHostOperations,
    spawn(_file, _args, options) {
      return posixHostOperations.spawn(path.join(root,'.venv/bin/python'), ['-c',child], {
        ...options, env:{...options.env, PYTHONPATH:path.join(root,'src')},
      });
    },
    async appendRuntimeLog(_home, chunk) { diagnostic += chunk.toString('utf8'); },
  }, undefined, {
    humanTurnStarted(sessionId) { activeSession = sessionId; },
    desktopIdle(sessionId) {
      assert.equal(activeSession, sessionId);
      activeSession = undefined;
    },
    async request(req, signal) {
      assert.equal(activeSession, req.sessionId);
      calls.push(req.method);
      if (req.method === 'typeText') {
        assert.equal(req.data.text, '🌏星\n'.repeat(100000));
        return {ok:true,...req.data};
      }
      runtime.stopComputer(req.sessionId, 'locked');
      await new Promise(resolve => signal.addEventListener('abort', resolve, {once:true}));
      return {ok:false,error:{code:'cancelled', message:'已取消'}, effect:{dispatch:'partial'}, held:[]};
    },
    async disconnect() { closed++; },
  });
  try {
    const postgres = {runtime_dsn:'host=/tmp/test dbname=pulsara user=pulsara_runtime',
      admin_dsn:'host=/tmp/test dbname=pulsara user=pulsara_admin'};
    await runtime.start(async () => postgres, () => false);
    await Promise.all([runtime.stop(), runtime.stop()]);
    assert.deepEqual(calls,['typeText','click']);
    assert.equal(activeSession, undefined);
    assert.equal(closed, 1);
    assert.deepEqual(events,['starting','ready','stopping','stopped','exited']);
    assert.equal(diagnostic,'diagnostic');
  } finally {
    await runtime.stop().catch(() => {});
    await rm(home, {recursive:true,force:true});
  }
});
