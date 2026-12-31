// Test-only scope. Model input cannot choose the fixture or expand this policy.
const {realpathSync, statSync} = require('node:fs');
const {join} = require('node:path');
const {isDeepStrictEqual: same} = require('node:util');

function fixturePolicy({directory, pid, nativeProbes, lifecycle, systemProbe}, record) {
  const path = join(directory, 'Pulsara Fixture.app');
  const executablePath = join(path, 'Contents/MacOS/Pulsara Fixture');
  const source = statSync(path, {bigint:true});
  const binary = statSync(executablePath, {bigint:true});
  const app = {path, executablePath, platformId:'dev.pulsara.fixture', name:'Pulsara Fixture',
    dev:String(source.dev), ino:String(source.ino),
    executableDev:String(binary.dev), executableIno:String(binary.ino)};
  let target;
  const controls = new Map();
  const probe = nativeProbes && systemProbe;

  function allowed({method, data, sessionId}) {
    if (data.instance !== undefined && (!target || !same(data.instance, target))) return false;
    if (['status', 'apps', 'actionSchema', 'forget', 'handoff', 'releaseAll', 'up', 'closeSession'].includes(method))
      return true;
    if (method === 'launch') return nativeProbes && lifecycle && target && data.instance === undefined && same(data.app, target.app);
    if (!target || !same(data.instance, target)) return false;
    // AppKit implicitly attaches a system-wide Recent Items submenu.
    if (method === 'observe' && data.options?.includeMenus) return false;
    if (method === 'windows' || method === 'observe' || method === 'actions' || method === 'elementAt')
      return true;
    if (!data.window) return false;
    if (data.options?.route === 'system' && probe) {
      return (method === 'pressKey' && data.chord === 'ArrowLeft' && data.options.expectFocus !== undefined)
        || (method === 'move' && Array.isArray(data.to?.normalized));
    }
    if ((data.options?.route ?? 'direct') !== 'direct') return false;
    switch (method) {
      case 'activate': return probe || (nativeProbes && lifecycle);
      case 'show': return nativeProbes && lifecycle;
      case 'setValue': case 'selectText': case 'typeText': return true;
      // Menu items can access the clipboard even via AXPress. Limit semantic
      // presses to these fixture controls from a real snapshot in this session.
      case 'invoke': case 'perform': {
        if (method === 'perform' && /^AXText(Field|Area)\.AX(Value|SelectedTextRange)\.Set$/.test(data.name)) return true;
        const snapshot = controls.get(data.element?.observationId);
        return snapshot?.sessionId === sessionId && snapshot.names.has(data.element.index)
          && (method === 'invoke' || data.name === 'AXPress');
      }
      case 'click':
        return nativeProbes || ((data.options?.button ?? 'left') === 'left'
          && !data.options?.modifiers?.length && !data.at?.element);
      case 'move': case 'scroll': case 'drag': return nativeProbes;
      case 'down': return (probe && data.input?.button === 'left')
        || (nativeProbes && ['shift', 'A', 'ArrowRight'].includes(data.input?.key));
      case 'pressKey': return nativeProbes && ['ArrowLeft', 'shift+ArrowLeft'].includes(data.chord);
      default: return false;
    }
  }

  async function request(device, request, signal) {
    const {sessionId, method, data} = request;
    if (!allowed(request)) {
      record({kind:'blocked', sessionId, method});
      return {ok:false, error:{code:'unsupported', message:'This operation or target is outside the isolated fixture test.'}};
    }
    if (method === 'apps') {
      // Never let a model query initiate arbitrary path or installation scans.
      const result = await device.request({...request, data:{query:app.name, running:true}}, signal);
      if (!result.ok) return result;
      const apps = [];
      for (const row of result.apps) {
        const instances = row.instances.filter(i => i.pid === pid && same(i.app, row.app) && (!target || same(i, target)));
        if (instances.length !== 1) continue;
        // Foundation may present /private/var as /var. Verify the actual
        // bundle and binary but preserve the native identity on every call.
        if (!same({...row.app, path:realpathSync.native(row.app.path),
          executablePath:realpathSync.native(row.app.executablePath)}, app)) continue;
        target = instances[0];
        if (data.running !== false && [app.name, row.app.path, app.platformId].some(
          text => text.toLowerCase().includes((data.query ?? '').toLowerCase()))) apps.push({app:row.app, instances});
      }
      return {...result, apps};
    }
    const control = method === 'invoke' ? controls.get(data.element.observationId).names.get(data.element.index) : undefined;
    const result = await device.request(request, signal);
    if (method === 'invoke') {
      record({kind:'invoke', sessionId, control, dispatch:result.effect?.dispatch, code:result.error?.code});
    }
    if (result.ok && (result.nodes || result.node)) {
      const names = new Map((result.nodes ?? [result.node]).filter(node =>
        (node.role === 'button' && ['Apply', 'Details', 'Done', 'Publish'].includes(node.name))
        || (node.role === 'checkBox' && node.name === 'Pinned')).map(node => [node.index, node.name]));
      controls.set(data.observationId, {sessionId, names});
    }
    if (method === 'forget') for (const id of data.observationIds) controls.delete(id);
    if (method === 'closeSession') for (const [id, snapshot] of controls)
      if (snapshot.sessionId === sessionId) controls.delete(id);
    return result;
  }
  return {request};
}

module.exports = {fixturePolicy};
