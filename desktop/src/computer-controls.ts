import type { Menu, MenuItemConstructorOptions, Tray } from 'electron';
import { ComputerController, type ComputerState, type ComputerUI } from './computer-controller';
import type { ComputerDevice } from './computer-helper';

type Shell = Pick<typeof import('electron'), 'Menu' | 'nativeImage' | 'powerMonitor' | 'Tray'>;
type Subject = {id: string; title?: string; loading?: boolean};

const operations: Record<string,string> = {
  apps:'查找应用', windows:'查看窗口列表', observe:'读取窗口', elementAt:'查看指定位置的控件',
  actions:'查看控件可用操作', actionSchema:'查看操作要求', launch:'启动应用', show:'显示窗口',
  activate:'切换到前台', perform:'操作控件', invoke:'触发控件', setValue:'修改控件值',
  selectText:'选择文字', move:'移动指针', click:'点击', scroll:'滚动', drag:'拖动',
  typeText:'输入文字', paste:'粘贴', pressKey:'按键', down:'按住按键或鼠标',
};

// Titles and handoff text are untrusted, single-line menu values. Keep control
// characters literal and escape Electron mnemonic markers outside macOS.
function text(value: string, mac: boolean) {
  const line = value.replace(/[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]/g,
    c => '\\u' + c.charCodeAt(0).toString(16));
  return mac ? line : line.replaceAll('&', '&&');
}
function route(value: string) {
  return value === 'system' ? '系统输入' : '定向输入';
}

export class ComputerControls {
  readonly controller: ComputerController;
  private tray?: Tray;
  private menu?: Menu;
  private handoff?: {sessionId: string; reason: string};
  private subject?: Subject;
  private state?: ComputerState;
  private readonly available: boolean;
  constructor(private readonly shell: Shell, device: ComputerDevice, private readonly icon: string,
              stop: (sessionId:string, reason:string) => void, permissionRequired: ComputerUI['permissionRequired'],
              private readonly readTitle: (sessionId:string) => Promise<string | undefined>) {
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
      {id:'details', type:'separator', visible:false},
      ...['session','app','window','operation','route','held','reason','resume'].map(id =>
        ({id, label:'', visible:false, enabled:false})),
      {id:'actions', type:'separator', visible:false},
      {id:'pause', label:'我来接管', visible:false, click:() => this.controller.takeOver()},
      {id:'release', label:'重试释放输入', visible:false, click:() => void this.controller.retryRelease()},
    ]);
    this.menu?.on('menu-will-show', () => this.refreshTitle());
    if (this.state) this.render(this.state);
    return {label:'桌面控制', submenu:this.menu};
  }

  private async refreshTitle() {
    const subject = this.subject;
    if (!subject || subject.loading) return;
    subject.loading = true;
    try {
      const title = await this.readTitle(subject.id);
      if (this.subject === subject && title && title !== subject.title && this.state) {
        subject.title = title;
        this.render(this.state);
      }
    } catch { /* Title availability never gates takeover. */ }
    finally { subject.loading = false; }
  }

  private render(state: ComputerState) {
    this.state = state;
    const user = state.control === 'user';
    if (!user) this.handoff = undefined;
    const ready = state.connected && state.supported;
    const mac = state.platform === 'macos';
    const activity = ready && !user ? state.activity : undefined;
    const session = this.handoff?.sessionId ?? activity?.sessionId;
    if (session !== this.subject?.id) {
      this.subject = session ? {id:session} : undefined;
      void this.refreshTitle();
    }
    const retry = ready && user && !state.cleaning && state.held.length > 0;
    const pause = ready && !user && (!!activity || state.held.length > 0);
    const label = !ready ? '桌面未连接' : user ? '已由你接管' : state.running ? '正在操作电脑'
      : activity ? '电脑任务进行中' : state.held.length ? '有按键或鼠标未释放' : '当前没有电脑操作';
    const paused = user && ready && !retry && !state.cleaning;
    const reason = state.notice || (paused
      ? this.handoff ? '接管原因　' + this.handoff.reason : '本轮电脑操作已暂停'
      : '');
    if (this.menu) {
      const item = (id:string) => this.menu!.getMenuItemById(id)!;
      const show = (id:string, value?:string) => {
        const row = item(id);
        row.label = value ? text(value,mac) : '';
        row.visible = !!value;
      };
      item('state').label = label;
      item('details').visible = !!(this.subject || state.held.length || reason);
      show('session', this.subject && '会话　' + (this.subject.title ?? '标题暂不可用'));
      show('app', activity?.app && '应用　' + activity.app);
      show('window', activity?.window === undefined ? undefined : '窗口　' + (activity.window || '无标题窗口'));
      if (activity) {
        const operation = activity.method === 'observe' && activity.window === undefined
          ? '读取应用' : operations[activity.method] ?? '操作电脑';
        show('operation', (state.running ? '操作　正在' : '最近操作　') + operation);
      } else show('operation');
      show('route', activity?.route && '输入方式　' + route(activity.route));
      show('held', state.held.map(h => {
        const key = h.key ?? ({left:'鼠标左键', right:'鼠标右键', middle:'鼠标中键'}[h.button ?? ''] ?? '鼠标键');
        return '按住 ' + key + '（' + route(h.route) + (h.uncertain ? '，释放未确认' : '') + '）';
      }).join('，'));
      show('reason', reason);
      show('resume', paused ? '发送下一轮消息后自动恢复' : undefined);
      item('actions').visible = pause || retry;
      item('pause').visible = pause;
      item('release').visible = retry;
    }
    // Closing an already idle session must not flash the tray back into view.
    const needsAttention = this.handoff || state.held.length || (state.cleaning ? !!this.tray : !!state.notice);
    if (!state.activity && !needsAttention) {
      this.tray?.destroy();
      this.tray = undefined;
      return;
    }
    if (!this.menu) return;
    // The same menu remains available when the host has no tray.
    try {
      if (!this.tray) {
        const icon = this.shell.nativeImage.createFromPath(this.icon).resize({width:18,height:18});
        this.tray = new this.shell.Tray(icon);
        this.tray.setContextMenu(this.menu);
        if (state.platform === 'windows') this.tray.on('click', () => this.tray?.popUpContextMenu());
      } else if (state.platform === 'linux') this.tray.setContextMenu(this.menu);
      if (mac) this.tray.setTitle(user ? ' 已由你接管' : '');
      this.tray.setToolTip([label, reason].filter(Boolean).join('\n'));
    } catch { this.tray?.destroy(); this.tray = undefined; }
  }
}
