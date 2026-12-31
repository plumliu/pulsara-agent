const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const prepare = require('./linux-hooks.cjs');

test('Electron Builder desktop entry matches the runtime identity and installed icon', async () => {
  const metadata = require('../package.json');
  const { LinuxTargetHelper } = require('app-builder-lib/out/targets/LinuxTargetHelper');
  const linux = metadata.build.linux;
  const helper = new LinuxTargetHelper({
    info: { metadata },
    platformSpecificBuildOptions: linux,
    executableName: linux.executableName,
    config: metadata.build,
    appInfo: { productName: metadata.productName, sanitizedProductName: metadata.productName,
      description: metadata.description },
    fileAssociations: [],
  });
  const entry = await helper.computeDesktopEntry(linux);
  const fields = Object.fromEntries(entry.split('\n').filter(line => line.includes('='))
    .map(line => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)]));
  assert.equal(helper.getDesktopFileName() + '.desktop', metadata.desktopName);
  assert.equal(fields.StartupWMClass + '.desktop', metadata.desktopName);
  assert.equal(fields.Icon, linux.executableName);
  assert.equal(fields.Exec, path.posix.join('/opt', metadata.productName, linux.executableName) + ' %U');
  assert.deepEqual(fields.MimeType.split(';').filter(Boolean),
    metadata.build.protocols.flatMap(protocol => protocol.schemes.map(scheme => 'x-scheme-handler/' + scheme)));
});

test('Linux icon conversion supplies standard hicolor sizes', async () => {
  const metadata = require('../package.json');
  const { convertIcon, getPngSize } = require('app-builder-lib/out/util/iconConverter');
  const output = await fs.mkdtemp(path.join(os.tmpdir(), 'pulsara-icons-'));
  try {
    const result = await convertIcon({ sources: [metadata.build.linux.icon],
      fallbackSources: [], roots: [path.resolve(__dirname, '..')], format: 'set', outDir: output });
    assert.equal(result.isFallback, false);
    for (const size of [32, 128, 256, 512]) {
      const icon = result.icons.find(icon => icon.size === size);
      assert.ok(icon, `Missing ${size}px icon for the hicolor theme`);
      assert.deepEqual(await getPngSize(icon.file), { width: size, height: size });
    }
  } finally { await fs.rm(output, { recursive: true, force: true }); }
});

test('Debian CLI lifecycle preserves an unrelated command and removes only its own symlink', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'pulsara-deb-'));
  try {
    await prepare({ electronPlatformName: 'linux', packager: { projectDir: root } });
    const {default:FpmTarget} = require('app-builder-lib/out/targets/FpmTarget');
    const {build, productName} = require('../package.json');
    const {executableName} = build.linux;
    const packager = {
      projectDir:root, executableName, config:build, platformSpecificBuildOptions:build.linux,
      appInfo:{sanitizedProductName:productName, productFilename:productName},
      info:{tempDirManager:{getTempFile:({suffix}) => path.join(root, suffix)}},
    };
    const scripts = await new FpmTarget('deb', packager, {}, root).scriptFiles;
    const bin = path.join(root, 'bin');
    const app = path.join(root, 'opt', productName);
    const target = path.join(app, 'resources/bin/pulsara');
    const command = path.join(bin, 'pulsara');
    const policy = path.join(root, 'apparmor.d', executableName);
    await fs.mkdir(bin);
    await fs.mkdir(path.dirname(policy));
    await fs.mkdir(path.dirname(target), { recursive: true });
    await fs.writeFile(target, '#!/bin/sh\n');
    await fs.copyFile(scripts.appArmor, path.join(app, 'resources/apparmor-profile'));
    const executable = path.join(app, executableName);
    await fs.writeFile(executable, 'fixture');
    const original = await fs.stat(executable);
    await require('./linux-cli-entry.cjs')({electronPlatformName:'linux', packager, appOutDir:app});

    // Run the complete rendered hooks with private installation paths. Only
    // file operations are real. No host service or policy loader is on PATH.
    const commands = path.join(root, 'commands');
    await fs.mkdir(commands);
    for (const name of ['ln', 'readlink', 'cp', 'rm']) {
      const binary = await fs.realpath('/bin/' + name).catch(() => fs.realpath('/usr/bin/' + name));
      await fs.symlink(binary, path.join(commands, name));
    }
    const hooks = {};
    for (const [name, script] of [['after-install', scripts.afterInstall], ['after-remove', scripts.afterRemove]]) {
      hooks[name] = (await fs.readFile(script, 'utf8'))
        .replaceAll('/usr/bin/', bin + '/')
        .replaceAll('/etc/apparmor.d/', path.dirname(policy) + '/')
        .replaceAll('/opt/', root + '/opt/');
    }
    const run = name => execFileSync('/bin/bash', ['-e', '-c', [
      'apparmor_status() { :; }', 'apparmor_parser() { :; }', 'unshare() { :; }', 'chmod() { :; }', hooks[name],
    ].join('\n')], {cwd:root, env:{PATH:commands}, stdio:'pipe'});
    const unrelated = Buffer.from('unrelated command');
    await fs.writeFile(command, unrelated);
    run('after-install');
    assert.deepEqual(await fs.readFile(command), unrelated);
    const profile = await fs.readFile(policy, 'utf8');
    const header = profile.split('\n').find(line => line.trimStart().startsWith('profile '));
    const [, name, , attachedPath] = header.split('"');
    assert.equal(name, executableName);
    assert.equal((await fs.stat(path.join(root, attachedPath))).ino, original.ino);
    const upstream = await new FpmTarget('deb', {...packager, config:{}}, {}, root).scriptFiles;
    const rules = source => new Set(source.split('\n').map(line => line.trim()).filter(line => line.endsWith(',')));
    assert.deepEqual(rules(profile), rules(await fs.readFile(upstream.appArmor, 'utf8')));
    run('after-remove');
    await assert.rejects(fs.lstat(policy), {code:'ENOENT'});
    assert.deepEqual(await fs.readFile(command), unrelated);
    await fs.unlink(command);
    run('after-install');
    assert.equal(await fs.readlink(command), target);
    run('after-install');
    assert.equal(await fs.readlink(command), target);
    run('after-remove');
    await assert.rejects(fs.lstat(command), { code: 'ENOENT' });
  } finally {
    await fs.rm(root, { recursive: true, force: true });
  }
});
