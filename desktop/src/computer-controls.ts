import type { Menu, MenuItemConstructorOptions, Tray } from 'electron';
import { ComputerController, type ComputerState, type ComputerUI } from './computer-controller';
import { ComputerHelper } from './computer-helper';

type Shell = Pick<typeof import('electron'), 'Menu' | 'nativeImage' | 'powerMonitor' | 'Tray'>;
function quote(value: unknown): string {
  // Show control characters literally, including bidi overrides in untrusted titles.
  return JSON.stringify(value).replace(/[\u2028-\u202e\u2066-\u2069]/g, c => '\\u' + c.charCodeAt(0).toString(16));
}
export class ComputerControls {
  readonly controller: ComputerController;
  private tray?: Tray;
  private menu?: Menu;
  private handoff?: {sessionId: string; reason: string};
  private state?: ComputerState;
  private readonly available: boolean;
  constructor(private readonly shell: Shell, root: string, packaged: boolean, private readonly icon: string,
              stop: (sessionId:string, reason:string) => void, permissionRequired?: ComputerUI['permissionRequired']) {
    const device = new ComputerHelper(root, packaged);
    this.available = !!device.backend;
    this.controller = new ComputerController(device, {
      locked: () => {
        // Electron requires a positive threshold. Both active and idle are
        // interactive; no elapsed-idle-time policy is applied.
        const idle = shell.powerMonitor.getSystemIdleState(1);
        return idle === 'unknown' ? null : idle === 'locked';
      },
      handoff: request => {
        if (this.state?.control !== 'user') return false;
        this.handoff = request;
        this.render(this.state);
        return !!this.menu || !!this.tray;
      },
      render: state => this.render(state), stop, permissionRequired,
    });
  }

  install(): MenuItemConstructorOptions {
    if (!this.available) return {label:'桌面控制不可用', enabled:false};
    const stop = () => this.controller.screenLocked();
    this.shell.powerMonitor.on('lock-screen', stop);
    this.shell.powerMonitor.on('suspend', stop);
    this.shell.powerMonitor.on('user-did-resign-active', stop);
    this.menu = this.shell.Menu.buildFromTemplate([
      {id:'state', label:'桌面未连接', enabled:false},
      {id:'reason', label:'', visible:false, enabled:false},
      {type:'separator'},
      {id:'pause', label:'我来接管', enabled:false, click:() => this.controller.takeOver()},
      {id:'release', label:'重试释放输入', visible:false, click:() => void this.controller.retryRelease()},
    ]);
    if (this.state) this.render(this.state);
    return {label:'桌面控制', submenu:this.menu};
  }

  private render(state: ComputerState) {
    this.state = state;
    const user = state.control === 'user';
    if (!user) this.handoff = undefined;
    const ready = state.connected && state.supported;
    const label = !ready ? '桌面未连接' : user ? '由你接管 · 下一轮自动恢复' : state.running ? '正在操作桌面' : '桌面就绪';
    const retry = ready && user && !state.cleaning && state.held.length > 0;
    const reason = this.handoff && !retry && !state.cleaning && ready
      ? '接管原因 ' + quote(this.handoff.reason) : state.notice;
    if (this.menu) {
      const item = (id: string) => this.menu!.getMenuItemById(id)!;
      item('state').label = label;
      item('reason').label = reason;
      item('reason').visible = !!reason;
      item('pause').visible = !user;
      item('pause').enabled = ready;
      item('release').visible = retry;
    }
    if (!user && !state.activity && !state.cleaning && !state.held.length && !state.notice) {
      this.tray?.destroy();
      this.tray = undefined;
      return;
    }
    // The application menu is always available even if the OS has no tray.
    try {
      if (!this.tray) {
        const icon = this.shell.nativeImage.createFromPath(this.icon).resize({width:18,height:18});
        this.tray = new this.shell.Tray(icon);
        const open = () => this.openTray();
        this.tray.on('click', open);
        this.tray.on('right-click', open);
      }
      this.tray.setTitle(user ? ' 由你接管' : '');
      this.tray.setToolTip([label, reason].filter(Boolean).join(' · '));
    } catch { this.tray?.destroy(); this.tray = undefined; }
  }

  private openTray() {
    if (!this.state || !this.tray || !this.menu) return;
    const {activity, held} = this.state;
    const lines = [
      this.handoff?.sessionId,
      ...(activity ? [activity.sessionId, [activity.app,activity.window].filter(Boolean).map(quote).join(' · '),
        [activity.method, activity.route].filter(Boolean).join(' · ')] : []),
      ...held.map(h => `持有 ${quote(h.key ?? h.button)} · ${h.route}${h.uncertain ? ' · 释放未确认' : ''}`),
    ].filter((line): line is string => !!line);
    const items: MenuItemConstructorOptions[] = this.menu.items.filter(i => i.visible).map(i =>
      i.type === 'separator' ? {type:'separator'} : {label:i.label, enabled:i.enabled, click:(_item, window, event) => i.click(i, window, event)});
    this.tray.popUpContextMenu(this.shell.Menu.buildFromTemplate([
      ...items, ...lines.map(label => ({label, enabled:false})),
    ]));
  }
}
