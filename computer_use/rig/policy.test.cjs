const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const {join, dirname} = require('node:path');
const {randomIdentity} = require('../../desktop/src/identity-core.mjs');
const {fixturePolicy} = require('./policy.cjs');

function fixture(t) {
  const directory = fs.realpathSync.native(fs.mkdtempSync(join(os.tmpdir(), 'pulsara-test-')));
  t.after(() => fs.rmSync(directory, {recursive:true, force:true}));
  const path = join(directory, 'Pulsara Fixture.app');
  const executablePath = join(path, 'Contents/MacOS/Pulsara Fixture');
  fs.mkdirSync(dirname(executablePath), {recursive:true});
  fs.writeFileSync(executablePath, '');
  const source = fs.statSync(path, {bigint:true});
  const binary = fs.statSync(executablePath, {bigint:true});
  const app = {path, executablePath, name:'Pulsara Fixture', platformId:'dev.pulsara.fixture',
    dev:String(source.dev), ino:String(source.ino), executableDev:String(binary.dev), executableIno:String(binary.ino)};
  const instance = {app, pid:process.pid, startSeconds:10, startMicros:4};
  const other = {...instance, pid:process.pid + 1};
  const impostor = {...app, executableIno:'0'};
  return {directory, app, instance, other, impostor};
}

test('only verified fixture requests reach the controller, including the first read', async t => {
  const {directory, app, instance, other, impostor} = fixture(t);
  const events = [];
  const policy = fixturePolicy({directory, pid:process.pid}, event => events.push(event));
  const sent = [];
  const sessionId = randomIdentity('session');
  const signal = new AbortController().signal;
  const observationId = randomIdentity('observation');
  const device = {
    async request({method, data}) {
      sent.push(method);
      if (method === 'apps') {
        assert.deepEqual(data, {query:app.name, running:true});
        return {ok:true, apps:[
          {app:impostor, instances:[{...instance,app:impostor}]},
          {app, instances:[other, instance]},
        ]};
      }
      if (method === 'observe') return {ok:true, nodes:[
        {index:1, name:'Apply', role:'button'}, {index:2, name:'Paste', role:'menuItem'},
        {index:3, name:'Publish', role:'button', state:{enabled:false}},
      ]};
      if (method === 'forget') return {ok:true};
      assert.equal(method, 'invoke');
      if (data.element.index === 3) return {ok:false, error:{code:'not_actionable'}, effect:{dispatch:'none'}};
      assert.equal(data.element.index, 1);
      return {ok:true, effect:{dispatch:'sent'}};
    },
  };
  const run = (method, data) => policy.request(device, {sessionId, method, data}, signal);
  const scope = {instance, window:{observationId:randomIdentity('observation'), index:1}};
  assert.deepEqual((await run('apps', {query:'Fixture'})).apps, [{app, instances:[instance]}]);
  assert.deepEqual((await run('apps', {query:'/unrelated.app'})).apps, []);
  await run('observe', {...scope, observationId});
  assert.equal((await run('invoke', {...scope, element:{observationId, index:1}})).ok, true);
  const rejected = await run('invoke', {...scope, element:{observationId, index:3}});
  assert.equal(rejected.error.code, 'not_actionable');
  assert.deepEqual(events.at(-1), {kind:'invoke', sessionId, control:'Publish', code:'not_actionable', dispatch:'none'});
  const crossSession = await policy.request(device, {sessionId:randomIdentity('session'),
    method:'invoke', data:{...scope, element:{observationId, index:1}}}, signal);
  assert.equal(crossSession.error.code, 'unsupported');
  for (const [method, args] of [
    ['windows', {instance:other}], ['windows', {instance:{...instance,startMicros:5}}],
    ['windows', {instance:{...instance,app:impostor}}],
    ['observe', {options:{tree:true,includeMenus:true}}],
    ['launch', {app}], ['activate', {}], ['paste', {text:'a'}],
    ['perform', {name:'AXPress', element:{observationId,index:2}}],
    ['invoke', {element:{observationId,index:2}}],
    ['click', {options:{route:'system'}}], ['pressKey', {chord:'cmd+v'}],
    ['down', {input:{key:'cmd'}}], ['down', {input:{key:'ArrowRight'}}],
    ['click', {options:{button:'right'}}], ['click', {options:{modifiers:['ctrl']}}],
  ]) {
    assert.equal((await run(method, {...scope, ...args})).error.code, 'unsupported');
    assert.deepEqual(events.at(-1), {kind:'blocked', sessionId, method});
  }
  await run('forget', {observationIds:[observationId]});
  assert.equal((await run('invoke', {...scope, element:{observationId,index:1}})).ok, false);
  assert.deepEqual(sent, ['apps','apps','observe','invoke','invoke','forget']);
});

test('lifecycle and system probes stay opt-in and cannot expand each other’s scope', async t => {
  const {directory, app, instance, impostor} = fixture(t);
  const sessionId = randomIdentity('session');
  const signal = new AbortController().signal;
  const scope = {instance, window:{observationId:randomIdentity('observation'), index:1}};
  const system = {route:'system', expectFocus:{observationId:randomIdentity('observation'), index:1}};
  for (const [settings, expected] of [
    [{lifecycle:true, systemProbe:true}, []],
    [{nativeProbes:true}, []],
    [{nativeProbes:true, lifecycle:true}, ['launch', 'show', 'activate']],
    [{nativeProbes:true, systemProbe:true}, ['activate', 'pressKey', 'move']],
  ]) {
    const sent = [];
    const policy = fixturePolicy({directory, pid:process.pid, ...settings}, () => {});
    const device = {async request({method, data}) {
      if (method === 'apps') return {ok:true, apps:[{app, instances:[instance]}]};
      if (method === 'launch') assert.deepEqual(data, {app});
      sent.push(method);
      return {ok:true};
    }};
    const run = (method, data) => policy.request(device, {sessionId, method, data}, signal);
    await run('apps', {});
    await run('launch', {app:impostor});
    await run('launch', {app, instance});
    await run('launch', {app});
    await run('show', scope);
    await run('activate', scope);
    await run('pressKey', {...scope, chord:'ArrowLeft', options:system});
    await run('pressKey', {...scope, chord:'ArrowLeft', options:{route:'system'}});
    await run('pressKey', {...scope, chord:'cmd+v', options:system});
    await run('move', {...scope, to:{normalized:[400,500]}, options:{route:'system'}});
    await run('paste', {...scope, text:'a'});
    assert.deepEqual(sent, expected);
  }
});
