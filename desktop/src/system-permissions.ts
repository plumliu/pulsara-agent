import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { backendFor, type Platform } from './computer-platform';

export type SystemPermissionId = 'accessibility' | 'capture';
export interface SystemPermission {
  id: SystemPermissionId;
  name: string;
  purpose: string;
  granted: boolean;
}

export interface SystemPermissionService {
  list(): Promise<SystemPermission[]>;
  request(id: SystemPermissionId): Promise<void>;
  openSettings(id: SystemPermissionId): Promise<void>;
}

export interface SystemPermissionBridge extends SystemPermissionService {
  onRequired(listener: (sessionId: string, id: SystemPermissionId) => void): () => void;
}

const macPermissions = [
  {id:'accessibility', name:'辅助功能', purpose:'读取控件，操作窗口、键盘和鼠标', panel:'Privacy_Accessibility'},
  {id:'capture', name:'屏幕录制', purpose:'查看目标窗口截图，识别图表和自绘界面', panel:'Privacy_ScreenCapture'},
] as const;

const execute = promisify(execFile);
export function systemPermissions(
  platform: Platform, root: string, packaged: boolean, open: (url: string) => Promise<void>,
  query = async (id?: SystemPermissionId): Promise<unknown> => {
    // Use the same executable and responsible app as Computer Use. A separate
    // invocation needs no agent session and cannot block input release.
    const file = await backendFor('macos')!.verifyExecutable(root, packaged);
    const {stdout} = await execute(file, ['--system-permissions', ...(id ? [id] : [])], {env:{}});
    return JSON.parse(stdout);
  },
): SystemPermissionService {
  const items = platform === 'macos' ? macPermissions : [];
  function permission(id: unknown) {
    const item = items.find(entry => entry.id === id);
    if (!item) throw new Error('系统权限不可用。');
    return item;
  }
  return {
    async list() {
      if (!items.length) return [];
      const status = await query();
      return items.map(({id,name,purpose}) => {
        const granted = (status as Record<string, unknown> | null)?.[id];
        if (typeof granted !== 'boolean') throw new Error('无法确认系统权限。');
        return {id,name,purpose,granted};
      });
    },
    async request(id) {
      await query(permission(id).id);
    },
    async openSettings(id) {
      const {panel} = permission(id);
      await open('x-apple.systempreferences:com.apple.preference.security?' + panel);
    },
  };
}
