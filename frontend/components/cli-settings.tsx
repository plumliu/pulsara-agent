import { useEffect, useState } from 'react';
import { RefreshCw, RotateCcw, Terminal } from 'lucide-react';
import { SettingsDisclosure } from './settings-controls';
import { desktopHost, type CliStatus } from '../lib/desktop-host';

const labels = { ready: '已安装', missing: '未注册', outdated: '需要更新', conflict: '已有同名命令', error: '暂时不可用' };

export function CliSettings() {
  const host = desktopHost();
  const [status, setStatus] = useState<CliStatus>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    if (!host) return;
    let current = true;
    void host.cliStatus().then(value => { if (current) setStatus(value); }).catch(reason => { if (current) setError(String(reason)); });
    return () => { current = false; };
  }, [host]);
  if (!host) return null;
  const run = async (repair = false) => {
    setBusy(true); setError('');
    try { setStatus(await (repair ? host.repairCli(status?.state === 'conflict') : host.cliStatus())); }
    catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  };
  return <section className="settings-cli" aria-label="命令行入口">
    <SettingsDisclosure icon={Terminal} title={host.platform === 'win32' ? 'WSL 内命令行入口' : '命令行入口'}
      status={<span className={status?.state === 'ready' ? 'settings-ready' : 'settings-caution'}>
        {error ? '检查失败' : status ? labels[status.state] : '正在检查…'}
      </span>}>
      {host.platform === 'win32' && <p>在 WSL 终端中使用 pulsara 命令，管理和诊断应用。</p>}
      {status?.state === 'conflict' ? <div className="settings-cli-details" role="region" aria-label="命令行冲突详情">
        <p>此命令正由其他安装使用。</p>
        <dl className="settings-fields">
          <div><dt>命令入口</dt><dd>{status.path}</dd></div>
          {status.existingTarget && <div><dt>当前指向</dt><dd>{status.existingTarget}</dd></div>}
        </dl>
        <p>{status.managedBy === 'package' ? '解决命令冲突后，重新安装 Pulsara。' : '改用当前版本的命令入口。'}</p>
      </div> : status && <dl className="settings-fields"><div><dt>路径</dt><dd>{status.existingTarget ?? status.path}</dd></div></dl>}
      <div className="settings-detail-actions">
        <button disabled={busy} onClick={() => void run()}><RefreshCw size={13} />重新检查</button>
        {status?.managedBy === 'application' && <button className="subtle-danger" disabled={busy} title={status.state === 'conflict' ? '只替换命令入口，保留原有安装目录' : '重置桌面版命令入口'} onClick={() => void run(true)}><RotateCcw size={13} />重置入口</button>}
      </div>
    </SettingsDisclosure>
    {status?.managedBy === 'package' && status.state !== 'ready' && status.state !== 'conflict' && <small className="settings-cli-notice">请通过系统软件管理器重新安装 Pulsara。</small>}
    {status?.state === 'ready' && status.shadowedBy && <small className="settings-cli-notice">应用检测到同名命令：<code>{status.shadowedBy}</code>。在终端运行 <code>command -v pulsara</code> 查看当前命令。</small>}
    {(error || status?.message) && <small role="alert" className="settings-cli-notice">{error || status?.message}</small>}
  </section>;
}
