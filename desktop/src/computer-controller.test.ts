import assert from 'node:assert/strict';
import {test} from 'node:test';
import {setImmediate as tick} from 'node:timers/promises';
import {ComputerController, type ComputerState} from './computer-controller';
import {ComputerHelper, type ComputerDevice, type Reply} from './computer-helper';
import {backendFor, hostPlatform, type Platform} from './computer-platform';
import type {ComputerRequest} from './computer-transport';
import {randomIdentity} from './identity';

const app = {name:'Fixture', platformId:'dev.pulsara.fixture', path:'/Applications/Fixture.app',
  executablePath:'/Applications/Fixture.app/Contents/MacOS/Fixture', dev:'1', ino:'2', executableDev:'1', executableIno:'3'};
const instance = {app, pid:process.pid + 1, startSeconds:11, startMicros:22};
const window = {observationId:randomIdentity('observation'),index:1};
const target = {kind:'DESKTOP_WINDOW',instanceId:randomIdentity('desktop-instance'),windowId:randomIdentity('desktop-window')};
const selected = {instance,window,target};
const held = {target, route:'direct', key:'shift', uncertain:false};
const code = (reply: Reply) => (reply.error as Reply)?.code;
const sent = {ok:true, effect:{dispatch:'sent'}, held:[]};
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(accept => { resolve = accept; });
  return {promise, resolve};
}

// Drive the real controller with only the physical desktop replaced.
// No test here opens an application, probes system permissions or injects input.
function harness(platform: Platform = 'macos') {
  const session = randomIdentity('session');
  const calls: ComputerRequest[] = [];
  const stops: string[] = [];
  const handoffs: string[] = [];
  const requirements: [string, string][] = [];
  const states: ComputerState[] = [];
  const behavior: {dispatch: ComputerDevice['request']; locked: boolean | null} = {
    locked:false,
    dispatch:async request => {
      if (request.method === 'status') return {ok:true, locked:false, interactive:true, accessibility:true, capture:false};
      if (request.method === 'down') return {...sent,held:[held]};
      if (request.method === 'windows') return {ok:true,windows:[{ref:window,title:'Draft'}]};
      return sent;
    },
  };
  const device: ComputerDevice = {
    platform, backend:backendFor(platform),
    request(request, signal) { calls.push(request); return behavior.dispatch(request,signal); },
    close:async () => {},
  };
  const controller = new ComputerController(device,{
    locked:() => behavior.locked,
    stop(id) { stops.push(id); },
    permissionRequired(id, grant) { requirements.push([id, grant]); },
    handoff({reason}) { handoffs.push(reason); return true; },
    render(state) { states.push(state); },
  });
  controller.connect();
  const call = (method: string, data: Reply = {}, sessionId = session, signal = new AbortController().signal) =>
    controller.request({requestId:randomIdentity('request'),sessionId,cellId:randomIdentity('cell'),callId:randomIdentity('call'),method,data},signal);
  return {call,controller,device,calls,stops,handoffs,behavior,session,states,requirements};
}

test('only a missing grant at operation time produces a session-scoped notice, including partial observations', async () => {
  const h = harness();
  await h.call('status');
  assert.deepEqual(h.requirements, []);
  h.behavior.dispatch = async () => ({ok:true, requiredGrant:'capture', complete:false});
  const reply = await h.call('observe', selected);
  assert.equal(reply.ok, true);
  assert.deepEqual(h.requirements, [[h.session,'capture']]);
  const other = randomIdentity('session');
  h.behavior.dispatch = async () => ({ok:false, requiredGrant:'accessibility', error:{code:'permission_required'}});
  assert.equal(code(await h.call('windows', {instance}, other)), 'permission_required');
  assert.deepEqual(h.requirements.at(-1), [other,'accessibility']);
});

test('a visible system prompt does not revoke grants, request permission or pause input', async () => {
  const h = harness();
  h.behavior.dispatch = async () => ({ok:true, systemDialog:true, locked:false, interactive:true,
    accessibility:true, capture:true});
  const status = await h.call('status');
  assert.equal(status.systemDialog, true);
  assert.equal(status.capture, true);
  assert.equal(status.control, 'agent');
  assert.deepEqual(h.requirements, []);
  assert.deepEqual(h.stops, []);
  h.behavior.locked = true;
  assert.equal((await h.call('status')).systemDialog, undefined);
});

test('the physical host selects the backend, including when Python is in WSL', async () => {
  for (const [host, platform] of [['win32','windows'],['linux','linux'],['darwin','macos']] as const) {
    assert.equal(hostPlatform(host), platform);
    if (platform === 'macos') continue;
    const h = harness(platform);
    const status = await h.call('status');
    assert.equal(status.platform, platform);
    assert.equal(status.connected, false);
    assert.equal(code(await h.call('apps')), 'unsupported');
    assert.equal(h.calls.length,0);
  }
});

test('a missing helper stays unavailable without loading any program from PATH', async () => {
  const helper = new ComputerHelper(__filename, false);
  const reply = await helper.request({sessionId:randomIdentity('session'), requestId:randomIdentity('request'),
    cellId:randomIdentity('cell'),callId:randomIdentity('call'),method:'apps',data:{}},new AbortController().signal);
  assert.equal(code(reply), process.platform === 'darwin' ? 'unavailable' : 'unsupported');
  await helper.close();
});

test('first use is direct and a new user turn restores control after handoff', async () => {
  const h = harness();
  assert.equal((await h.call('status')).control,'agent');
  assert.equal((await h.call('releaseAll')).ok,true);
  const empty = await h.call('up',{input:{key:'shift'}});
  assert.equal(empty.ok,true);
  assert.equal((empty.effect as Reply).dispatch,'none');
  assert.deepEqual((empty.effect as Reply).released,[]);
  assert.deepEqual(h.calls.map(c => c.method), ['status']);
  assert.equal((await h.call('apps')).ok,true);
  assert.equal((await h.call('handoff',{reason:'密码请手动输入'})).ok,true);
  assert.deepEqual(h.handoffs,['密码请手动输入']);
  assert.deepEqual(h.stops,[h.session]);
  assert.equal((await h.call('status')).control,'user');
  for (const method of ['apps','handoff','observe','activate','actionSchema','resume']) {
    assert.equal(code(await h.call(method,selected)),'interference');
  }
  h.controller.humanTurnStarted(h.session);
  assert.equal(code(await h.call('resume')),'invalid_argument');
  assert.equal((await h.call('status')).control,'agent');
});

test('a new user turn cannot restart interrupted work in another session', async () => {
  const h = harness();
  const other = randomIdentity('session');
  await h.call('windows', {instance}, other);
  await h.call('windows', {instance});
  h.controller.takeOver();
  h.controller.humanTurnStarted(other);
  assert.equal((await h.call('apps', {}, other)).ok,true);
  assert.equal((await h.call('status')).control,'user');
  assert.equal(code(await h.call('observe',selected)),'interference');
  h.controller.humanTurnStarted(h.session);
  assert.equal((await h.call('windows',{instance})).ok,true);
});

test('window details belong to the observing ROOT and are retired on reconnect', async () => {
  const h = harness();
  const other = randomIdentity('session');
  await h.call('windows',{instance});
  await h.call('observe',selected);
  assert.equal(h.states.at(-1)?.activity?.window,'Draft');
  await h.call('observe',selected,other);
  assert.equal(h.states.at(-1)?.activity?.window,'');
  await h.controller.disconnect();
  h.controller.connect();
  await h.call('observe',selected);
  assert.equal(h.states.at(-1)?.activity?.window,'');
});

test('ending one desktop task keeps another visible and preserves the window for a later task', async () => {
  const h = harness();
  const other = randomIdentity('session');
  await h.call('windows',{instance});
  await h.call('apps',{},other);
  assert.equal(h.states.at(-1)?.running,false);
  assert.equal(h.states.at(-1)?.activity?.sessionId,other);
  h.controller.desktopIdle(other);
  assert.equal(h.states.at(-1)?.activity?.sessionId,h.session);
  h.controller.desktopIdle(h.session);
  assert.equal(h.states.at(-1)?.activity,undefined);
  assert.deepEqual(h.stops,[]);
  await h.call('observe',selected);
  assert.equal(h.states.at(-1)?.activity?.window,'Draft');
  h.controller.takeOver();
  await tick();
  h.controller.desktopIdle(h.session);
  assert.equal(h.states.at(-1)?.activity,undefined);
  assert.equal((await h.call('status')).control,'user');
});

test('idle cannot release held input or conceal pending cleanup', async () => {
  const h = harness();
  await h.call('down',{...selected,input:{key:'shift'}});
  h.controller.desktopIdle(h.session);
  assert.deepEqual(h.states.at(-1)?.held,[held]);
  const release = deferred<Reply>();
  h.behavior.dispatch = () => release.promise;
  h.controller.takeOver();
  assert.equal(h.states.at(-1)?.cleaning,true);
  release.resolve(sent);
  await tick();
  assert.deepEqual(h.states.at(-1)?.held,[]);
});

test('an explicit takeover survives reconnect and prevents a fresh ROOT from starting', async () => {
  const h = harness();
  h.controller.takeOver();
  await h.controller.disconnect();
  h.controller.connect();
  assert.equal(code(await h.call('apps',{},randomIdentity('session'))),'interference');
  assert.equal(h.calls.length,0);
  h.controller.humanTurnStarted(h.session);
  assert.equal((await h.call('apps')).ok,true);
});

test('self, unowned targets, app/system and unknown routes cannot be dispatched', async () => {
  const h = harness();
  for (const invalid of [
    {...selected,instance:{...instance,pid:process.pid}},
    {...selected,instance:{...instance,app:{...app,platformId:'dev.pulsara.desktop'}}},
    {...selected,target:{...target,windowId:target.instanceId}},
    {...selected,window:{index:1,observationId:target.windowId}},
    {...selected,options:{route:'auto'}},
    {instance,target:{kind:'DESKTOP_APP',instanceId:target.instanceId},options:{route:'system'}},
  ]) assert.equal((await h.call('down',invalid)).ok,false);
  assert.equal(h.calls.length,0);
});

test('foreground, paste and system input each dispatch once with the requested route', async () => {
  const h = harness();
  for (const method of ['show','activate','activate']) await h.call(method,selected);
  await h.call('launch',{app});
  await h.call('perform',{...selected,name:'AXApplication.AXFrontmost.Set',argument:true});
  await h.call('perform',{...selected,name:'AXPress'});
  await h.call('paste',{...selected,text:'Draft',options:{route:'system'}});
  await h.call('click',{...selected,options:{route:'system'}});
  assert.deepEqual(h.calls.map(c => c.method), ['show','activate','activate','launch','perform','perform','paste','click']);
  for (const c of h.calls.slice(-2)) assert.deepEqual(c.data.options,{route:'system'});
});

test('gestures are exclusive across sessions; cancellation leaves the queue immediately', async () => {
  const h = harness();
  const other = randomIdentity('session');
  await h.call('observe',selected);
  await h.call('observe',selected,other);
  const first = deferred<Reply>();
  h.behavior.dispatch = async r => r.method === 'drag' ? first.promise : sent;
  const running = h.call('drag',selected);
  const cancel = new AbortController();
  const waiting = h.call('click',selected,other,cancel.signal);
  const after = h.call('setValue',selected,other);
  await tick();
  cancel.abort();
  assert.equal(code(await waiting),'cancelled');
  assert.equal(h.calls.at(-1)?.method,'drag');
  first.resolve(sent);
  await Promise.all([running,after]);
  assert.deepEqual(h.calls.slice(-2).map(r => r.method),['drag','setValue']);
});

test('takeover cancels ongoing input, preserves a late dispatch and drains queued input', async () => {
  const h = harness();
  const started = deferred<AbortSignal>(), done = deferred<Reply>();
  h.behavior.dispatch = async (request,signal) => {
    if (request.method === 'drag') { started.resolve(signal); return done.promise; }
    return sent;
  };
  const running = h.call('drag', selected);
  const signal = await started.promise;
  const pending = h.call('click', selected);
  h.controller.takeOver();
  assert.equal(signal.aborted,true);
  assert.equal(code(await pending),'cancelled');
  assert.deepEqual(h.calls.map(c => c.method),['drag','closeSession']);
  done.resolve(sent);
  assert.equal(((await running).effect as Reply).dispatch,'sent');
  h.controller.humanTurnStarted(h.session);
  assert.equal((await h.call('observe',selected)).ok,true);
});

test('held input excludes competing ROOTs and foreground changes until released', async () => {
  const h = harness();
  const other = randomIdentity('session');
  await h.call('observe',selected,other);
  await h.call('down',{...selected,input:{key:'shift'}});
  assert.deepEqual(h.states.at(-1)?.held,[held]);
  assert.equal(code(await h.call('click',selected,other)),'input_conflict');
  assert.equal(code(await h.call('activate',selected)),'input_conflict');
  assert.deepEqual(h.states.at(-1)?.held,[held]);
  await h.call('releaseAll');
  assert.equal(h.calls.at(-1)?.method,'releaseAll');
  assert.equal(h.calls.at(-1)?.sessionId,h.session);
  assert.deepEqual(h.states.at(-1)?.held,[]);
});

test('lock invalidates live owners and an idle lock never creates a takeover', async () => {
  const h = harness();
  await h.call('observe',selected);
  h.behavior.locked = null;
  assert.equal(code(await h.call('click',selected)),'locked');
  h.behavior.locked = false;
  h.controller.screenLocked();
  assert.equal((await h.call('windows',{instance})).ok,true);
  assert.deepEqual(h.stops,[h.session]);
});

test('helper loss keeps the full uncertain input fact and prevents a replay', async () => {
  const h = harness();
  await h.call('down',{...selected,input:{key:'shift'}});
  h.behavior.dispatch = async () => { throw new Error('helper closed'); };
  const result = await h.call('click',selected);
  assert.equal((result.effect as Reply).dispatch,'unknown');
  assert.deepEqual((await h.call('status')).held,[{...held,uncertain:true}]);
  assert.equal(code(await h.call('click',selected)),'disconnected');
  assert.equal(h.calls.filter(r => r.method === 'click').length,1);
});

test('unlocking cannot override a manual takeover', async () => {
  const h = harness();
  await h.call('observe', selected);
  h.controller.takeOver();
  h.controller.screenLocked();
  h.behavior.locked = true;
  assert.equal(code(await h.call('apps')),'interference');
  h.behavior.locked = false;
  assert.equal(code(await h.call('windows',{instance})),'interference');
});

test('another ROOT cannot use handoff as a device-wide release', async () => {
  const h = harness();
  await h.call('down',{...selected,input:{key:'shift'}});
  const other = randomIdentity('session');
  assert.equal(code(await h.call('handoff',{reason:'wait'},other)),'input_conflict');
  assert.deepEqual(h.handoffs,[]);
  assert.deepEqual(h.stops,[]);
  assert.deepEqual(h.states.at(-1)?.held,[held]);
  assert.equal((await h.call('up',{input:{key:'shift'}})).ok,true);
  assert.equal(h.calls.at(-1)?.method,'up');
});

test('an OS grant lost after a successful read stops every live ROOT', async () => {
  const h = harness();
  const other = randomIdentity('session');
  await h.call('observe',selected,other);
  await h.call('observe',selected);
  h.behavior.dispatch = async request => request.method === 'status'
    ? {ok:true,locked:false,accessibility:false,capture:false} : sent;
  assert.equal((await h.call('status')).control,'agent');
  assert.deepEqual(new Set(h.stops),new Set([h.session,other]));
  assert.equal((await h.call('apps')).ok,true);
});

test('a revocation discards late private read data and joins in-flight cleanup', async () => {
  const h = harness();
  await h.call('down',{...selected,input:{key:'shift'}});
  const releasing = deferred<Reply>(), observation = deferred<Reply>();
  h.behavior.dispatch = async request => request.method === 'closeSession' ? releasing.promise : request.method === 'observe' ? observation.promise : sent;
  const read = h.call('observe',selected);
  h.controller.takeOver();
  assert.equal(h.states.at(-1)?.control,'user');
  h.controller.humanTurnStarted(h.session);
  const waiting = h.call('windows',{instance});
  assert.equal(h.calls.at(-1)?.method,'closeSession');
  const release = h.call('releaseAll');
  assert.equal(h.states.at(-1)?.cleaning,true);
  assert.deepEqual(h.states.at(-1)?.held,[held]);
  observation.resolve({ok:true,nodes:[{name:'private text'}]});
  const reply = await read;
  assert.equal(code(reply),'cancelled');
  assert.equal(reply.nodes,undefined);
  releasing.resolve({...sent,effect:{dispatch:'sent',released:[held]}});
  assert.deepEqual(((await release).effect as Reply).released,[held]);
  assert.equal((await waiting).ok,true);
  assert.equal(h.calls.at(-1)?.method,'windows');
  assert.deepEqual(h.states.at(-1)?.held,[]);
  assert.equal(h.states.at(-1)?.cleaning,false);
});

test('an input collision never transfers control or cancels another session', async () => {
  const h = harness();
  const other = randomIdentity('session');
  await h.call('windows', {instance}, other);
  const dispatch = h.behavior.dispatch;
  h.behavior.dispatch = async (request, signal) => request.method === 'drag'
    ? {ok:false, error:{code:'interference'}, effect:{dispatch:'partial',via:'system'}}
    : dispatch(request,signal);
  const result = await h.call('drag',{...selected,options:{route:'system'}});
  assert.equal((result.effect as Reply).dispatch,'partial');
  assert.equal((await h.call('status')).control,'agent');
  assert.deepEqual(h.stops,[]);
  await h.call('down',{...selected,input:{key:'shift'},options:{route:'system'}});
  h.device.onStop?.(h.session,'interference',[]);
  await tick();
  assert.deepEqual(h.stops,[h.session]);
  assert.equal((await h.call('status')).control,'agent');
  assert.equal((await h.call('observe',selected,other)).ok,true);
  assert.equal(h.states.at(-1)?.activity?.window,'Draft');
  assert.equal((await h.call('windows',{instance})).ok,true);
});

test('failed release after a system input collision remains visible and blocks new input', async () => {
  const h = harness();
  h.controller.takeOver();
  const ordinaryStop = h.states.at(-1)!;
  h.controller.humanTurnStarted(h.session);
  await h.call('down',{...selected,input:{key:'shift'}});
  const remaining = {...held,uncertain:true};
  h.behavior.dispatch = async () => ({ok:false,error:{code:'input_conflict'},held:[remaining]});
  h.device.onStop?.(h.session,'interference',[remaining]);
  const pending = h.states.at(-1)!;
  assert.equal(pending.cleaning, true);
  await tick();
  assert.deepEqual(h.stops,[h.session]);
  const failed = h.states.at(-1)!;
  assert.deepEqual(failed.held,[remaining]);
  assert.equal(failed.control,'user');
  assert.equal(failed.cleaning,false);
  assert.equal(failed.supported,true);
  assert.ok(failed.notice);
  assert.notEqual(failed.notice, ordinaryStop.notice);
  assert.notEqual(failed.notice, pending.notice);
  assert.equal(h.calls.at(-1)?.method,'closeSession');
  assert.deepEqual((await h.call('status')).held,[remaining]);
  h.controller.humanTurnStarted(h.session);
  assert.equal(code(await h.call('apps')),'interference');
  h.behavior.dispatch = async () => ({...sent,effect:{dispatch:'sent',released:[remaining]}});
  await h.controller.retryRelease();
  assert.equal(h.calls.at(-1)?.method,'releaseAll');
  assert.equal(h.calls.at(-1)?.sessionId,h.session);
  assert.deepEqual(h.states.at(-1)?.held,[]);
  assert.notEqual(h.states.at(-1)?.notice, failed.notice);
  h.controller.humanTurnStarted(h.session);
  assert.equal(h.states.at(-1)?.control,'agent');
});

test('the release channel remains reachable during a pending read', async () => {
  const h = harness();
  await h.call('observe',selected);
  const answer = deferred<Reply>();
  h.behavior.dispatch = async request => request.method === 'observe' ? answer.promise : sent;
  const pending = h.call('observe', selected);
  await tick();
  assert.equal((await h.call('releaseAll',{onlyCell:true})).ok,true);
  assert.equal(h.calls.at(-1)?.method,'releaseAll');
  assert.equal(h.calls.at(-1)?.data.onlyCell,true);
  answer.resolve(sent);
  assert.equal((await pending).ok,true);
});
