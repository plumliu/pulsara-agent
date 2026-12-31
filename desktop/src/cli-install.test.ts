import assert from 'node:assert/strict';
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { test } from 'node:test';
import { cliLauncherScript } from './cli-install';
import { desktopResourcePaths } from './resource-paths';

const afterPack = require('../scripts/linux-cli-entry.cjs');
const quote = (value: string) => "'" + value.replaceAll("'", "'\\''") + "'";

test('installed desktop CLI resolves bundled Python and preserves arguments and exit status', async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), "pulsara cli's "));
  try {
    const resources = path.join(root, 'relocated resources');
    const python = path.join(resources, 'python/bin/python3');
    const fixture = path.join(root, 'fixture.cjs');
    await mkdir(path.dirname(python), { recursive: true });
    await writeFile(fixture, 'console.log(JSON.stringify(process.argv.slice(2))); process.exit(37);');
    await writeFile(python, `#!/bin/sh\nexec ${quote(process.execPath)} ${quote(fixture)} "$@"\n`, { mode: 0o755 });
    const cli = path.join(root, 'pulsara');
    await writeFile(cli, cliLauncherScript(desktopResourcePaths(resources).pythonExecutable), { mode: 0o755 });
    const args = ['mcp', 'a b', "quote's", '$(touch forbidden)', '中文'];
    const result = spawnSync(cli, args, { encoding: 'utf8' });
    assert.equal(result.status, 37, result.stderr);
    assert.deepEqual(JSON.parse(result.stdout), ['-m', 'pulsara_agent', ...args]);
  } finally { await rm(root, { recursive: true, force: true }); }
});

test('Linux packaged CLI dispatches before Electron without a display; GUI retains its arguments', async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), "pulsara dispatch's "));
  try {
    const executable = path.join(root, 'pulsara-desktop');
    const python = path.join(root, 'resources/python/bin/python3');
    const fixture = path.join(root, 'fixture.cjs');
    await mkdir(path.dirname(python), { recursive: true });
    await writeFile(fixture, 'console.log(JSON.stringify(process.argv.slice(2))); process.exit(29);');
    for (const [filename, kind] of [[executable, 'electron'], [python, 'python']]) {
      await writeFile(filename, `#!/bin/sh\nexec ${quote(process.execPath)} ${quote(fixture)} ${kind} "$@"\n`, { mode: 0o755 });
    }
    await afterPack({ electronPlatformName: 'linux', appOutDir: root, packager: { executableName: 'pulsara-desktop' } });
    const env = { ...process.env };
    delete env.DISPLAY;
    delete env.WAYLAND_DISPLAY;
    const args = ['mcp', 'a b', "quote's", '$(touch forbidden)', '中文'];
    const management = spawnSync(executable, ['--pulsara-cli', ...args], { encoding: 'utf8', env });
    assert.equal(management.status, 29, management.stderr);
    assert.deepEqual(JSON.parse(management.stdout), ['python', '-m', 'pulsara_agent', ...args]);
    const result = spawnSync(executable, ['--no-sandbox', '--pulsara-launch'], { encoding: 'utf8' });
    assert.equal(result.status, 29, result.stderr);
    assert.deepEqual(JSON.parse(result.stdout), ['electron', '--no-sandbox', '--pulsara-launch']);

  } finally { await rm(root, { recursive: true, force: true }); }
});

import { readFile, symlink, readlink, chmod } from 'node:fs/promises';
import { registerCli, cliStatus } from './cli-install';

test('automatic registration creates and updates its own launcher after the app moves', async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), 'pulsara-cli-register-'));
  try {
    const config = { destination: path.join(root, 'bin/pulsara'), script: cliLauncherScript(desktopResourcePaths('/Applications/Pulsara.app/Contents/Resources').pythonExecutable), searchPath: path.join(root, 'bin') };
    assert.equal((await registerCli(config)).state, 'ready');
    const moved = { ...config, script: cliLauncherScript(desktopResourcePaths('/other/Pulsara.app/Contents/Resources').pythonExecutable) };
    assert.equal((await cliStatus(moved)).state, 'outdated');
    assert.equal((await registerCli(moved)).state, 'ready');
    assert.equal(await readFile(config.destination, 'utf8'), moved.script);
    await chmod(config.destination, 0o644);
    assert.equal((await registerCli(moved)).state, 'ready');
  } finally { await rm(root, { recursive: true, force: true }); }
});

test('old CLI symlinks are preserved automatically and explicit replacement never modifies their target', async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), 'pulsara-cli-conflict-'));
  try {
    const old = path.join(root, 'uv-cli');
    const original = Buffer.from('#!/bin/sh\necho old\n');
    await writeFile(old, original, { mode: 0o755 });
    const destination = path.join(root, 'pulsara');
    await symlink(old, destination);
    const config = { destination, script: cliLauncherScript(desktopResourcePaths('/app/resources').pythonExecutable), searchPath: root };
    const before = await registerCli(config);
    assert.equal(before.state, 'conflict');
    assert.equal(before.existingTarget, old);
    assert.equal(await readlink(destination), old);
    assert.equal((await registerCli(config, true)).state, 'ready');
    assert.deepEqual(await readFile(old), original);
    await rm(destination);
    await symlink(path.join(root, 'missing-old-cli'), destination);
    assert.equal((await registerCli(config)).state, 'conflict');
    assert.equal((await registerCli(config, true)).state, 'ready');
  } finally { await rm(root, { recursive: true, force: true }); }
});

test('package entries remain package-owned; PATH shadowing is reported without changing other commands', async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), 'pulsara-cli-package-'));
  try {
    const bin = path.join(root, 'bin'), first = path.join(root, 'first');
    await mkdir(bin); await mkdir(first);
    const packageTarget = path.join(root, 'bundled-cli');
    await writeFile(packageTarget, '#!/bin/sh\nexit 0\n', {mode:0o755});
    const config = { destination:path.join(bin,'pulsara'), packageTarget, script:'unused', searchPath:`${first}${path.delimiter}${bin}` };
    assert.equal((await registerCli(config)).state, 'missing');
    await symlink(packageTarget, config.destination);
    await writeFile(path.join(first,'pulsara'), 'old', {mode:0o755});
    const status = await registerCli(config);
    assert.equal(status.state,'ready');
    assert.equal(status.managedBy,'package');
    assert.equal(status.shadowedBy,path.join(first,'pulsara'));
    assert.equal(await readlink(config.destination),packageTarget);
  } finally { await rm(root, { recursive: true, force: true }); }
});
