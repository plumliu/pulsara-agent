import { DialogHeader } from './dialog-header';
import { SettingIcon, SettingsHint } from './settings-controls';
import { useEffect, useRef, useState } from 'react';
import { AudioLines, Check, FolderClock, LoaderCircle, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react';
import type { AsrConnection, AsrModelInput, RuntimeAdapter } from '../lib/runtime-adapter';

type Notify = (title: string, detail?: string, tone?: 'neutral' | 'success' | 'warning') => void;

export function AsrSettingsPanel({ adapter, value, onChanged, onNotify }: {
  adapter: RuntimeAdapter; value: AsrConnection | null; onChanged: (value: AsrConnection | null) => void; onNotify: Notify;
}) {
  const [editing, setEditing] = useState(false);
  const [clearing, setClearing] = useState(false);
  async function clearCache() {
    setClearing(true);
    try { const result = await adapter.clearOldAsrCache(); onNotify(result.message, undefined, 'success'); }
    catch (error) { onNotify('清理转写缓存失败', String(error), 'warning'); }
    finally { setClearing(false); }
  }
  const [deletePending, setDeletePending] = useState(false);
  const [deleting, setDeleting] = useState(false);
  async function remove() {
    setDeleting(true);
    try {
      onChanged(await adapter.clearAsrModel());
      setDeletePending(false);
    } catch (error) {
      onNotify('删除转写配置失败', String(error), 'warning');
    } finally {
      setDeleting(false);
    }
  }
  return <section className="settings-group" aria-labelledby="asr-settings-title">
    <header><h2 id="asr-settings-title">语音转写</h2></header>
    <div className="settings-list">
      <div className="setting-row">
        <span className="setting-name"><SettingIcon icon={AudioLines} />转写模型<SettingsHint label="转写模型说明">通过 OpenAI Transcriptions 接口将音频转换为文字。</SettingsHint></span>
        <div className="setting-value">
          {value ? <span className="settings-model-id" title={value.model_id}>{value.model_id}</span> : '未配置'}
          {value && <span className="credential-state credential-state--present"><i />密钥已配置</span>}
          {deletePending && value ? <div className="model-delete-confirmation">
            <button disabled={deleting} onClick={() => setDeletePending(false)}>取消</button>
            <button className="subtle-danger" disabled={deleting} onClick={() => void remove()}><Trash2 size={13} />确认删除</button>
          </div> : <div className="settings-actions">
            <button onClick={() => setEditing(true)}>{value ? <Pencil size={13} /> : <Plus size={13} />}{value ? '修改' : '配置'}</button>
            {value && <button className="subtle-danger" onClick={() => setDeletePending(true)}><Trash2 size={13} />删除</button>}
          </div>}
        </div>
      </div>
      {value && <dl className="settings-fields"><div><dt>OpenAI Transcriptions</dt><dd><code>{value.endpoint}</code></dd></div></dl>}
      <p className="settings-caution">转写和连接测试会上传音频并可能计费。</p>
      <div className="setting-row"><span className="setting-name"><SettingIcon icon={FolderClock} />转写缓存<SettingsHint label="转写缓存说明">仅清理超过 24 小时未使用的转写缓存。</SettingsHint></span>
        <button type="button" disabled={clearing} className="settings-header-action" onClick={() => void clearCache()}>{clearing && <LoaderCircle size={13} />}清理旧转写缓存</button></div>
    </div>
    {editing && <AsrDialog adapter={adapter} value={value} onClose={() => setEditing(false)} onChanged={onChanged} onNotify={onNotify} />}
  </section>;
}

function AsrDialog({ adapter, value, onChanged, onClose, onNotify }: {
  adapter: RuntimeAdapter; value: AsrConnection | null; onChanged: (value: AsrConnection | null) => void; onClose: () => void; onNotify: Notify;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [endpoint, setEndpoint] = useState(value?.endpoint ?? '');
  const [model, setModel] = useState(value?.model_id ?? '');
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState<'save' | 'test' | null>(null);
  const ready = Boolean(endpoint.trim() && model.trim() && (key || (value && endpoint.trim() === value.endpoint)));
  const [error, setError] = useState('');
  useEffect(() => { dialog.current?.showModal(); }, []);
  const input = (): AsrModelInput => ({ connection: { endpoint: endpoint.trim(), model_id: model.trim() },
    key_action: key ? 'replace' : 'keep', ...(key ? { api_key: key } : {}) });
  async function run(action: 'save' | 'test') {
    setBusy(action); setError('');
    try {
      if (action === 'test') {
        const result = await adapter.testAsrModel(input());
        onNotify('转写连接测试通过', `${result.granularity === 'word' ? '词级' : '段级'}时间戳 · ${Math.round(result.elapsed_ms)} ms`, 'success');
      } else {
        const result = await adapter.saveAsrModel(input());
        onChanged(result); onClose();
      }
    } catch (failure) { setError(String(failure)); }
    finally { setBusy(null); }
  }
  return <dialog ref={dialog} className="model-config-dialog retrieval-dialog" aria-labelledby="asr-dialog-title" onClose={onClose} onCancel={event => { if (busy) event.preventDefault(); }}>
    <section className="settings-dialog-panel">
    <DialogHeader id="asr-dialog-title" title="配置语音转写" closeLabel="关闭转写配置" busy={Boolean(busy)} onClose={onClose} />
    <fieldset disabled={Boolean(busy)} className="retrieval-fields"><div className="settings-form-grid">
      <label className="retrieval-wide"><span>请求地址</span><input type="url" value={endpoint} onChange={event => setEndpoint(event.target.value)} placeholder="https://api.openai.com/v1/audio/transcriptions" /></label>
      <label><span>模型 ID</span><input placeholder="输入模型 ID" value={model} onChange={event => setModel(event.target.value)} /></label>
      <label><span>API key</span><input type="password" autoComplete="new-password" value={key} onChange={event => setKey(event.target.value)} placeholder={value ? '同一请求地址留空保留' : '填写 API key'} /></label>
    </div></fieldset>
    {error && <p role="alert" className="retrieval-error">{error}</p>}
    <footer><span className="settings-fee">转写和连接测试会上传音频并可能计费。</span><div className="form-actions">
      <button type="button" disabled={Boolean(busy)} onClick={onClose}>取消</button>
      <button type="button" disabled={!ready || Boolean(busy)} onClick={() => void run('test')}>{busy === 'test' ? <LoaderCircle size={13} /> : <RefreshCw size={13} />}测试连接</button>
      <button type="button" className="primary-action" disabled={!ready || Boolean(busy)} onClick={() => void run('save')}>{busy === 'save' ? <LoaderCircle size={13} /> : <Check size={13} />}保存</button>
    </div></footer>
    </section>
  </dialog>;
}
