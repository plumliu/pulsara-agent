import { strict as assert } from 'node:assert';
import { test } from 'node:test';
import { systemPermissions, type SystemPermissionId } from './system-permissions';

test('permission probes reflect the device, including denial and subsequent revocation', async () => {
  const requests: SystemPermissionId[] = [];
  const opened: URL[] = [];
  const device = {accessibility:true, capture:false};
  const service = systemPermissions('macos', '', false, async url => { opened.push(new URL(url)); }, async id => {
    if (id) requests.push(id);
    return device;
  });
  const granted = async () => (await service.list()).filter(row => row.granted).map(row => row.id);
  assert.deepEqual(await granted(), ['accessibility']);
  assert.equal(requests.length, 0);
  await service.request('capture');
  assert.deepEqual(await granted(), ['accessibility']);
  assert.deepEqual(requests, ['capture']);
  assert.equal(opened.length, 0);
  await service.openSettings('capture');
  assert.equal(opened.length, 1);
  device.capture = true;
  device.accessibility = false;
  assert.deepEqual(await granted(), ['capture']);
  await service.openSettings('accessibility');
  assert.notDeepEqual(opened[0], opened[1]);
});

test('no platform, unknown grant or invalid probe can grant access or open an arbitrary URL', async () => {
  let dispatched = 0;
  for (const platform of ['windows','linux',null,'macos'] as const) {
    const service = systemPermissions(platform, '', true, async () => { dispatched++; },
      async id => { if (id) dispatched++; return {accessibility:true,capture:null}; });
    if (platform !== 'macos') assert.deepEqual(await service.list(), []);
    else await assert.rejects(service.list());
    const grant = platform === 'macos' ? 'https://invalid.test/' as SystemPermissionId : 'capture';
    await assert.rejects(service.request(grant));
    await assert.rejects(service.openSettings(grant));
  }
  assert.equal(dispatched, 0);
});
