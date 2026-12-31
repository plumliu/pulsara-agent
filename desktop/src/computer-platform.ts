import {execFile} from 'node:child_process';
import {lstat, realpath} from 'node:fs/promises';
import path from 'node:path';
import {promisify} from 'node:util';

export type Platform = 'macos' | 'windows' | 'linux' | null;
export function hostPlatform(host: NodeJS.Platform): Platform {
  return host === 'darwin' ? 'macos' : host === 'win32' ? 'windows' : host === 'linux' ? 'linux' : null;
}

// Only presentation fields and the PID are portable. Store and compare the
// complete records, including the platform's installation and birth facts.
export interface App extends Record<string, unknown> {
  name: string;
  path: string | null;
  executablePath: string | null;
  platformId: string | null;
}
export interface Instance extends Record<string, unknown> {app: App; pid: number}

export interface ComputerBackend {
  validApp(app?: App): app is App;
  validInstance(instance?: Instance): instance is Instance;
  verifyExecutable(root: string, packaged: boolean): Promise<string>;
  acceptsPeer(status: Record<string, unknown>): boolean;
}

export function backendFor(platform: Platform): ComputerBackend | null {
  return platform === 'macos' ? macOS : null;
}

function validApp(app?: App): app is App {
  return !!app && typeof app.name === 'string' && !!app.name
    && typeof app.path === 'string' && app.path.startsWith('/')
    && typeof app.executablePath === 'string' && app.executablePath.startsWith('/')
    && (app.platformId === null || typeof app.platformId === 'string')
    && !['dev.pulsara.desktop','com.github.electron'].includes(app.platformId?.toLowerCase() ?? '')
    && [app.dev, app.ino, app.executableDev, app.executableIno].every(value => typeof value === 'string' && value.length > 0);
}

function validInstance(value?: Instance): value is Instance {
  return !!value && validApp(value.app) && Number.isSafeInteger(value.pid) && value.pid > 0 && value.pid !== process.pid
    && Number.isSafeInteger(value.startSeconds) && Number.isSafeInteger(value.startMicros);
}

const execute = promisify(execFile);
const helperId = 'dev.pulsara.desktop.computer-use';

async function verifyExecutable(root: string, packaged: boolean): Promise<string> {
  const directory = await realpath(root);
  const file = path.join(directory, 'bin', 'pulsara-computer-use');
  const before = await lstat(file);
  if (!before.isFile() || !(before.mode & 0o111) || before.mode & 0o022 || await realpath(file) !== file) {
    throw new Error('原生程序路径或文件权限不可信。');
  }
  // The application seal binds the exact Resources bytes to the installed app.
  // Development builds are signed independently by the native build script.
  const verify = (target: string, identifier: string) => execute('/usr/bin/codesign',
    ['--verify', '--strict', `-R=identifier "${identifier}"`, target], {env:{}});
  if (packaged) await verify(path.resolve(directory, '../..'), 'dev.pulsara.desktop');
  await verify(file, helperId);
  const after = await lstat(file);
  if (after.dev !== before.dev || after.ino !== before.ino || after.ctimeMs !== before.ctimeMs) {
    throw new Error('验证过程中原生程序发生变化。');
  }
  return file;
}

const macOS: ComputerBackend = {
  validApp, validInstance, verifyExecutable,
  acceptsPeer: status => status.uid === process.getuid!(),
};
