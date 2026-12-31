// Development only. electron-builder owns release signing. Electron's npm
// installer owns the pinned download, checksum verification and extraction.
if (process.platform !== 'darwin') process.exit(0);

const { execFileSync, spawnSync } = require('node:child_process');
const { existsSync, readFileSync, realpathSync } = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const dependency = path.join(root, 'node_modules/electron');
const dist = path.join(dependency, 'dist');
const bundle = path.join(dist, 'Electron.app');
const executable = path.join(bundle, 'Contents/MacOS/Electron');
const codesign = '/usr/bin/codesign';
const check = ['--verify', '--deep', '--strict', '-R=identifier "com.github.Electron"', bundle];
if (process.env.ELECTRON_OVERRIDE_DIST_PATH || realpathSync(dependency) !== dependency ||
    (existsSync(dist) && realpathSync(dist) !== dist)) {
  throw new Error('Computer Use requires the project-local Electron runtime.');
}

// Never sign an override, a symlink to an installed app or a broken bundle seal.
if (!existsSync(bundle)) {
  execFileSync(process.execPath, [require.resolve('electron/install.js')], { stdio: 'inherit' });
}
// Electron's module entry point triggers a fresh extraction when path.txt
// is absent. Inspect the installer output without modifying an existing app.
if (realpathSync(executable) !== executable ||
    readFileSync(path.join(dependency, 'path.txt'), 'utf8') !== path.relative(dist, executable)) {
  throw new Error('Unexpected development Electron path.');
}
if (spawnSync(codesign, check).status !== 0) {
  const info = spawnSync(codesign, ['--display', '--verbose=2', bundle], { encoding: 'utf8' });
  // The ARM64 ZIP contains a Mach-O linker signature without an app seal.
  if (info.status !== 0 || !info.stderr.includes('linker-signed') ||
      existsSync(path.join(bundle, 'Contents/_CodeSignature'))) {
    throw new Error('Electron signature check failed. Reinstall the locked desktop dependencies.');
  }
  execFileSync(codesign, ['--force', '--deep', '--sign', '-', bundle]);
  execFileSync(codesign, check);
}
// The desktop:application task already builds the helper in resources/bin.
if (!process.argv.includes('--host-only')) {
  execFileSync(path.join(root, 'native/computer-use/build.sh'), { stdio: 'inherit' });
}
