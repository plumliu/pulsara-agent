import { CircleCheck, ExternalLink, Monitor, MousePointer2, RefreshCw, X } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { SystemPermission, SystemPermissionId } from '../../desktop/src/system-permissions';
import { desktopHost } from '../lib/desktop-host';
import { uiPreferences } from '../lib/ui-preferences';
import { DialogHeader } from './dialog-header';

const seenKey = 'pulsara-permission-guide-seen';

function useSystemPermissions(active: boolean) {
  const service = desktopHost()?.systemPermissions;
  const [items, setItems] = useState<SystemPermission[]>();
  const [busy, setBusy] = useState<SystemPermissionId>();
  const [attempted, setAttempted] = useState<Partial<Record<SystemPermissionId, boolean>>>({});
  const [error, setError] = useState('');
  const current = useRef<Promise<SystemPermission[]> | null>(null);
  const refresh = useCallback(async () => {
    if (!service) return;
    const read = current.current = service.list();
    try {
      const rows = await read;
      if (current.current !== read) return;
      setItems(rows);
      setError('');
    } catch {
      if (current.current === read) {
        setItems(undefined);
        setError('暂时无法读取系统权限，请重新检查。');
      }
    }
  }, [service]);
  useEffect(() => {
    if (!active || !service) return;
    void refresh();
    const check = () => { void refresh(); };
    window.addEventListener('focus', check);
    return () => {
      current.current = null;
      window.removeEventListener('focus', check);
    };
  }, [active, service, refresh]);

  async function authorize(id: SystemPermissionId) {
    if (!service || busy) return;
    setBusy(id);
    setError('');
    try {
      if (attempted[id]) await service.openSettings(id);
      else {
        setAttempted(previous => ({...previous, [id]:true}));
        await service.request(id);
      }
      await refresh();
    } catch {
      setError('未能完成授权，请在系统设置中检查 Pulsara 的权限。');
    } finally { setBusy(undefined); }
  }

  function action(item: SystemPermission) {
    return item.granted ? <span className="permission-granted"><CircleCheck size={15} />已授权</span>
      : <button type="button" className="permission-link" disabled={!!busy}
        aria-label={item.name + (attempted[item.id] ? '，打开系统设置' : '，前往授权')}
        onClick={() => void authorize(item.id)}>
        {busy === item.id ? '正在检查…' : attempted[item.id] ? '打开系统设置' : '前往授权'}<ExternalLink size={13} />
      </button>;
  }
  return {items, refresh, error, action, attempted};
}

export function PermissionSettings({guide = false}: {guide?: boolean}) {
  const [phase, setPhase] = useState(() => guide && uiPreferences.getItem(seenKey) === 'true' ? 'closed' : 'checking');
  const {items, action, error, refresh, attempted} = useSystemPermissions(phase !== 'closed');
  const dialog = useRef<HTMLDialogElement>(null);
  const ready = !!items?.length && items.every(item => item.granted);
  useEffect(() => {
    if (!guide || phase !== 'checking' || !items?.length) return;
    // A later revocation is handled in the affected session.
    uiPreferences.setItem(seenKey, 'true');
    setPhase(ready ? 'closed' : 'open');
  }, [guide, items, phase, ready]);
  useEffect(() => {
    const node = dialog.current;
    if (phase === 'open' && node && !node.open) node.showModal();
  }, [phase]);
  if (guide ? phase !== 'open' : (!items?.length && !error)) return null;
  const rows = <>
    {items?.length ? <div className="settings-list permission-rows">
      {items.map(item => {
        const Icon = item.id === 'capture' ? Monitor : MousePointer2;
        return <div className="setting-row" key={item.id}>
          <Icon size={18} aria-hidden="true" />
          <div className="permission-detail"><strong>{item.name}</strong><small>{item.purpose}</small></div>
          {action(item)}
        </div>;
      })}
    </div> : null}
    {error && <p className="permission-error" role="alert">{error}
      {guide && <button type="button" className="permission-link" onClick={() => void refresh()}>重新检查</button>}</p>}
    {items?.some(item => attempted[item.id] && !item.granted) &&
      <p className="permission-help">若没有出现提示，请打开系统设置，找到并启用 Pulsara。若系统要求重启，请保存工作后完整退出并重新打开应用。</p>}
  </>;
  if (!guide) return <section className="settings-group" aria-label="系统权限">
    <header><h2>系统权限</h2><button type="button" className="permission-link" onClick={() => void refresh()}><RefreshCw size={13} />重新检查</button></header>
    {rows}
  </section>;
  const close = () => setPhase('closed');
  return <dialog className="model-config-dialog permission-guide" aria-labelledby="permission-title" ref={dialog} onCancel={close}>
    <div className="settings-dialog-panel">
      <DialogHeader id="permission-title" title="让 Pulsara 操作电脑" busy={false} onClose={close} />
      <p>完全访问模式下，Pulsara 可以操作其他应用。窗口内容和截图可能会发送给你选择的模型。</p>
      {rows}
      <footer className="form-actions">
        <span className="dialog-status">可随时在「设置 → 通用」中管理</span>
        <button type="button" className="primary-action" onClick={close}>{ready ? '完成' : '稍后设置'}</button>
      </footer>
    </div>
  </dialog>;
}

export function PermissionNotice({sessionId}: {sessionId: string}) {
  const service = desktopHost()?.systemPermissions;
  const [required, setRequired] = useState<SystemPermissionId>();
  const {items, action, error, refresh} = useSystemPermissions(!!required);
  useEffect(() => service?.onRequired((session, id) => {
    if (session === sessionId) setRequired(id);
  }), [service, sessionId]);
  const item = items?.find(row => row.id === required);
  useEffect(() => { if (item?.granted) setRequired(undefined); }, [item]);
  if (!required || item?.granted || (!item && !error)) return null;
  return <div className="permission-notice" role="status">
    {error ? <><span>{error}</span><button className="permission-link" onClick={() => void refresh()}>重新检查</button></>
      : item && <><span>{item.id === 'capture' ? '查看窗口截图需要屏幕录制权限' : '操作桌面需要辅助功能权限'}</span>{action(item)}</>}
    <button className="permission-dismiss" aria-label="关闭权限提示" onClick={() => setRequired(undefined)}><X size={15} /></button>
  </div>;
}
