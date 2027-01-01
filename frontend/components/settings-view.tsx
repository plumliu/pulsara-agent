import { BrandMark } from './brand-mark';
import { DialogHeader } from './dialog-header';
import { ModelIdInput } from './model-id-input';
import { CliSettings } from './cli-settings';
import { PermissionSettings } from './system-permissions';
import {
  Archive, Bot, Check, ChevronLeft, ChevronRight, CircleAlert, Boxes, Brain, Globe, HardDrive,
  LoaderCircle, Pencil, Plus, RefreshCw,
  SlidersHorizontal, Trash2, Cpu, Database, FolderOpen, SquareTerminal, Lightbulb, Flame, type LucideIcon,
} from 'lucide-react';
import { useContext, useEffect, useMemo, useRef, useState } from 'react';
import type {
  LocalSettingsReadModel, ModelCatalogReadModel,
  CustomReasoningProfile, ModelConfigurationDetail, ModelConfigurationInput, ModelConfigurationSummary,
  ReasoningWireProfile,
  RuntimeAdapter, RuntimeBootstrap,
} from '../lib/runtime-adapter';
import type { RuntimeStatus, SessionSummary } from '../lib/pulsara-types';
import { AsrSettingsPanel } from './asr-settings';
import { WebSettingsPanel } from './web-settings';
import { MemoryRetrievalSettingsPanel } from './memory-retrieval-settings';
import { ArchivedSessions } from './archived-sessions';
import { SettingIcon, SettingsDisclosure, SettingsHint } from './settings-controls';
import { AvatarSetting } from './user-avatar';
import { RuntimeApiError } from '../lib/runtime-adapter';

import { ToolResultDisplayContext } from '../lib/tool-result-display';

export type SettingsSection = typeof navItems[number]['id'];
type ModelConfigurationSource = 'models_dev' | 'user_declared';
type CustomReasoningKind = CustomReasoningProfile;

interface SettingsViewProps {
  initialSection?: SettingsSection;
  highlightHome?: boolean;
  sessionRevision: number;
  onSessionsChanged: () => Promise<void>;
  onDeleteSession: (session: SessionSummary) => void;
  onDeleteArchivedSessions: (sessions: SessionSummary[]) => void;
  sessionDeletionBusy: boolean;
  theme: 'light' | 'dark';
  bootstrap?: RuntimeBootstrap;
  runtimeStatus: RuntimeStatus;
  adapter: RuntimeAdapter;
  onThemeChange: (theme: 'light' | 'dark') => void;
  onConfigurationChanged: () => Promise<void>;
  onDatabaseReset?: () => void;
  onNotify: (title: string, detail?: string, tone?: 'neutral' | 'success' | 'warning') => void;
}

const navItems = [
  { id: 'general', label: '通用', icon: SlidersHorizontal },
  { id: 'models', label: '模型连接', icon: Boxes },
  { id: 'services', label: '搜索与转写', icon: Globe },
  { id: 'memory', label: '记忆检索', icon: Brain },
  { id: 'local', label: '本地服务', icon: HardDrive },
  { id: 'archived', label: '已归档会话', icon: Archive },
] as const;

const databaseLabels = {
  database_not_configured: '未配置',
  database_configured_unverified: '待检查',
  database_unavailable: '暂不可用',
  database_schema_action_required: '需要检查',
  database_reset_required: '需要重置',
  database_resetting: '正在重置',
  database_restart_required: '需要重启',
  ready: '已连接',
};

const minimumContextTokens = 256_000;
// Presentation batch only; every saved connection remains available across pages.
const modelPageSize = 5;

const alphabeticalCollator = new Intl.Collator('en', {
  numeric: true,
  sensitivity: 'base',
});

function PreferenceRow({ icon, title, help, experimental, children }: {
  icon: LucideIcon; title: string; help: string; experimental?: boolean; children: React.ReactNode;
}) {
  return <div className="setting-row">
    <span className="setting-name"><SettingIcon icon={icon} />{title}<SettingsHint label={`${title}说明`}>{help}</SettingsHint>
      {experimental && <span className="settings-badge">实验性</span>}
    </span>
    <div className="setting-value">{children}</div>
  </div>;
}

function formatTokens(value?: number | null): string {
  return value ? new Intl.NumberFormat('zh-CN').format(value) : '限制未知';
}

function wireLabel(value: string): string {
  return value === 'openai_responses' ? 'Responses' : 'Chat Completions';
}

function formatModalities(values?: readonly string[] | null): string {
  if (values == null) return '未声明';
  const labels: Record<string, string> = {
    text: '文字', image: '图片', audio: '音频', video: '视频', pdf: 'PDF',
  };
  return values.length ? values.map((value) => labels[value] ?? value).join('、') : '无';
}

function connectionTitle(connection: ModelConfigurationSummary): string {
  return `${connection.display_name ?? connection.model_id}（${connection.route_name ?? connection.route_id}）`;
}

function ModelConnectionStatus({ connection, catalogLoading }: {
  connection: ModelConfigurationSummary; catalogLoading?: boolean;
}) {
  const needsKey = connection.authentication !== 'none' && !connection.credential_configured;
  const ready = connection.status === 'ready' && !needsKey;
  const Icon = ready ? Check : CircleAlert;
  let label = connection.authentication === 'none' ? '无需认证' : needsKey ? '密钥未配置' : '密钥已配置';
  if (connection.status !== 'ready') {
    label = catalogLoading && connection.source === 'models_dev' ? '模型目录正在载入' : connection.unavailable_reason ?? '配置不可用';
  }
  return <span className={`credential-state credential-state--${ready ? 'present' : 'missing'}`}>
    <Icon size={14} aria-hidden="true" />{label}
  </span>;
}

function catalogErrorLabel(error: NonNullable<RuntimeBootstrap['model_catalog_error']>): string {
  const labels: Record<string, string> = {
    connect_timeout: '连接超时', timeout: '请求超时', proxy: '代理连接失败',
    tls: 'TLS 连接失败', dns: '域名解析失败', connection: '网络连接失败',
    invalid: '目录内容无法识别', unknown: '未知错误',
  };
  return error.kind === 'http_status' ? `HTTP ${error.status_code}` : labels[error.kind] ?? '未知错误';
}

function parseEffortValues(value: string): string[] {
  return [...new Set(value.split(/[,，]/).map((item) => item.trim()).filter(Boolean))];
}

const effortReasoningProfiles = new Set<CustomReasoningKind>([
  'effort', 'thinking_effort', 'broad_compat',
]);
const chatOnlyReasoningProfiles = new Set<CustomReasoningKind>([
  'enable_thinking', 'thinking_type', 'thinking_effort', 'broad_compat',
]);

function reasoningProfileDescription(profile: ReasoningWireProfile): string {
  return {
    provider_default: '不发送推理控制字段，由服务端自行决定。',
    effort: '使用所选协议的标准 effort 字段。',
    toggle: 'Chat 发送 reasoning.enabled；Responses 映射为 high / none。',
    enable_thinking: '发送 enable_thinking 布尔值。',
    thinking_type: '发送 thinking.type 的 enabled / disabled。',
    thinking_effort: '同时发送 thinking.type 与 reasoning_effort；关闭时只发送 disabled。',
    broad_compat: '同时发送四种常见兼容字段；严格服务端可能拒绝未知字段。',
    catalog_standard: '按照目录声明的能力使用所选协议的标准字段。',
  }[profile];
}

function reasoningProfileLabel(profile: ReasoningWireProfile): string {
  return {
    provider_default: '由服务端决定',
    effort: '标准 effort',
    toggle: '推理开关',
    enable_thinking: 'enable_thinking 开关',
    thinking_type: 'thinking.type 开关',
    thinking_effort: 'thinking.type + effort',
    broad_compat: '多字段兼容组合',
    catalog_standard: '目录标准映射',
  }[profile];
}

function catalogReasoningProfileDescription(
  profile: ReasoningWireProfile,
  reasoningKind?: string,
): string {
  if (reasoningKind !== 'fixed_on') return reasoningProfileDescription(profile);
  return {
    toggle: '目录声明该模型固定开启推理；此连接固定发送启用形状，会话中不显示开关。',
    enable_thinking: '目录声明该模型固定开启推理；发送 enable_thinking: true，会话中不显示开关。',
    thinking_type: '目录声明该模型固定开启推理；发送 thinking.type: enabled，会话中不显示开关。',
  }[profile as 'toggle' | 'enable_thinking' | 'thinking_type']
    ?? reasoningProfileDescription(profile);
}

function reasoningProfilePayload(
  profile: CustomReasoningKind,
  values: string[],
): Extract<ModelConfigurationInput, { source: 'user_declared' }>['reasoning'] {
  if (profile === 'effort' || profile === 'thinking_effort' || profile === 'broad_compat') {
    return { kind: profile, values };
  }
  return { kind: profile };
}

function DatabaseResetDialog({ busy, error, onClose, onConfirm }: {
  busy: boolean; error?: string; onClose: () => void; onConfirm: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="database-reset-dialog" aria-labelledby="database-reset-title" onClose={onClose} onCancel={(event) => { if (busy) event.preventDefault(); }}>
    <DialogHeader id="database-reset-title" title="重置 Pulsara 数据？" busy={busy} onClose={onClose} />
    <p className="database-reset-impact">将永久删除目标数据库中的 Pulsara 会话、图片、任务和记忆，并重新初始化。此操作无法撤销。</p>
    <p>目标：此应用管理的专用 PostgreSQL 数据库。</p>
    <p>模型配置、API key 和工作目录中的文件会保留。重置前会关闭数据服务。若内核已启动，完成后需要重启 Pulsara。</p>
    {error && <p role="alert" className="database-reset-error">{error}</p>}
    <footer className="form-actions"><button autoFocus disabled={busy} onClick={onClose}>取消</button><button className="database-reset-confirm" disabled={busy} onClick={onConfirm}>{busy ? '正在重置…' : '确认清空并初始化'}</button></footer>
  </dialog>;
}

function ModelFormContainer({ busy, onClose, children }: {
  busy: boolean; onClose: () => void; children: React.ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  const content = <fieldset className="model-editor-fields" disabled={busy}>{children}</fieldset>;
  return <dialog ref={dialog} className="model-config-dialog" aria-labelledby="connection-dialog-title" onClose={onClose} onCancel={(event) => { if (busy) event.preventDefault(); else onClose(); }}>{content}</dialog>;
}

export function SettingsView({ initialSection, highlightHome, theme, bootstrap, runtimeStatus, adapter, onThemeChange, onConfigurationChanged, onDatabaseReset, onNotify, sessionRevision, onSessionsChanged, onDeleteSession, onDeleteArchivedSessions, sessionDeletionBusy }: SettingsViewProps) {
  const { showBuiltinToolResults, onChange: onToolResultDisplayChange } = useContext(ToolResultDisplayContext);
  const [section, setSection] = useState<SettingsSection>(initialSection ?? 'general');
  const settingsView = useRef<HTMLElement>(null);
  const homeSetting = useRef<HTMLElement>(null);
  const homeLocated = useRef(false);
  const [homeHighlighted, setHomeHighlighted] = useState(Boolean(highlightHome));
  useEffect(() => {
    if (!highlightHome) return;
    // Clear the highlight even if its element disappears before animationend.
    const timer = setTimeout(() => setHomeHighlighted(false), 2200);
    return () => clearTimeout(timer);
  }, [highlightHome]);
  useEffect(() => {
    if (!highlightHome || section !== 'local' || homeLocated.current) return;
    homeLocated.current = true;
    homeSetting.current?.scrollIntoView?.({ block: 'center' });
    homeSetting.current?.focus({ preventScroll: true });
  }, [highlightHome, section]);
  const [settings, setSettings] = useState<LocalSettingsReadModel | undefined>(bootstrap);
  const [catalog, setCatalog] = useState<ModelCatalogReadModel>();
  const [loading, setLoading] = useState(true);
  const [savingSuggestions, setSavingSuggestions] = useState(false);
  const [savingWarming, setSavingWarming] = useState(false);
  const [catalogRefreshing, setCatalogRefreshing] = useState(false);
  const [error, setError] = useState<string>();
  const [adding, setAdding] = useState(false);
  const [editingConfiguration, setEditingConfiguration] = useState<ModelConfigurationDetail & { id: string }>();
  const [loadingModelId, setLoadingModelId] = useState<string>();
  const [modelFormError, setModelFormError] = useState<string>();
  const [configurationSource, setConfigurationSource] = useState<ModelConfigurationSource>('models_dev');
  const [routeId, setRouteId] = useState('');
  const [modelId, setModelId] = useState('');
  const [wireApi, setWireApi] = useState<'' | 'openai_chat_completions' | 'openai_responses'>('');
  const [configurationName, setConfigurationName] = useState('');
  const [baseUrl, setBaseUrl] = useState('');
  const [authentication, setAuthentication] = useState<'bearer_api_key' | 'none'>('bearer_api_key');
  const [contextTokens, setContextTokens] = useState('256000');
  const [catalogContextTokens, setCatalogContextTokens] = useState<string>();
  const [maxOutputTokens, setMaxOutputTokens] = useState('8192');
  const [streaming, setStreaming] = useState(true);
  const [toolCall, setToolCall] = useState(true);
  const [inputModalities, setInputModalities] = useState<string[] | null>(['text']);
  const [catalogReasoningProfile, setCatalogReasoningProfile] = useState<ReasoningWireProfile>('catalog_standard');
  const [customReasoning, setCustomReasoning] = useState<CustomReasoningKind>('provider_default');
  const [effortValues, setEffortValues] = useState('low, medium, high');
  const [modelApiKey, setModelApiKey] = useState('');
  const keyPresent = Boolean(modelApiKey);
  const [savingModel, setSavingModel] = useState(false);
  const [testingModel, setTestingModel] = useState(false);
  const [deleteCandidateId, setDeleteCandidateId] = useState<string>();
  const [deletingModelId, setDeletingModelId] = useState<string>();
  const [modelPage, setModelPage] = useState(0);
  const [databaseBusy, setDatabaseBusy] = useState<'check' | 'reset'>();
  const [resetTarget, setResetTarget] = useState(false);
  const [resetError, setResetError] = useState<string>();

  const setInputSuggestions = async (enabled: boolean) => {
    setSavingSuggestions(true);
    try {
      const result = await adapter.setInputSuggestionsEnabled(enabled);
      setSettings(current => current ? { ...current, local_settings: {
        ...current.local_settings, input_suggestions_enabled: result.enabled,
      } } : current);
      await onConfigurationChanged();
    } catch (saveError) {
      onNotify('输入框建议设置未能完成', saveError instanceof Error ? saveError.message : '请重试。', 'warning');
    } finally { setSavingSuggestions(false); }
  };

  const setCacheWarming = async (enabled: boolean) => {
    setSavingWarming(true);
    try {
      const result = await adapter.setCacheWarmingEnabled(enabled);
      setSettings(current => current ? { ...current, local_settings: {
        ...current.local_settings, cache_warming_enabled: result.enabled,
      } } : current);
      await onConfigurationChanged();
    } catch (saveError) {
      onNotify('缓存保温设置未能完成', saveError instanceof Error ? saveError.message : '请重试。', 'warning');
    } finally { setSavingWarming(false); }
  };

  const load = async () => {
    setLoading(true); setError(undefined);
    try {
      const [nextSettings, nextCatalog] = await Promise.all([adapter.localSettings(), adapter.modelCatalog()]);
      setSettings(nextSettings); setCatalog(nextCatalog);
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : '本机设置暂时无法读取。');
    } finally { setLoading(false); }
  };

  useEffect(() => {
    let active = true;
    void Promise.all([adapter.localSettings(), adapter.modelCatalog()])
      .then(([nextSettings, nextCatalog]) => {
        if (!active) return;
        setSettings(nextSettings);
        setCatalog(nextCatalog);
      })
      .catch((loadError: unknown) => {
        if (!active) return;
        setError(loadError instanceof Error ? loadError.message : '本机设置暂时无法读取。');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [adapter, bootstrap?.model_catalog_loading, bootstrap?.model_catalog_recovering]);

  useEffect(() => {
    if (bootstrap) setSettings(current => current ? { ...current, model_configurations: bootstrap.model_configurations } : current);
  }, [bootstrap]);

  const selectableRoutes = useMemo(() => [...(catalog?.routes ?? [])].sort((left, right) => (
    alphabeticalCollator.compare(left.display_name, right.display_name)
    || alphabeticalCollator.compare(left.route_id, right.route_id)
  )), [catalog]);
  const selectedRoute = selectableRoutes.find((route) => route.route_id === routeId);
  const selectableModels = useMemo(() => [...(selectedRoute?.models ?? [])].sort((left, right) => (
    alphabeticalCollator.compare(left.model_id, right.model_id)
  )), [selectedRoute]);
  const selectedModel = selectableModels.find((model) => model.model_id === modelId);
  const catalogAllowanceReady = Boolean(selectedModel?.context_tokens != null && (
    !catalogContextTokens || (Number.isSafeInteger(Number(catalogContextTokens))
      && Number(catalogContextTokens) >= minimumContextTokens
      && Number(catalogContextTokens) <= selectedModel.context_tokens)
  ));
  const selectedWire = selectedModel?.wire_apis.find((wire) => wire.wire_api === wireApi);
  const hasExecutableWire = selectedModel?.wire_apis.some((wire) => wire.executable) ?? false;
  const modelConfigurations = settings?.model_configurations ?? [];
  const modelPageCount = Math.max(1, Math.ceil(modelConfigurations.length / modelPageSize));
  const currentModelPage = Math.min(modelPage, modelPageCount - 1);
  const modelPageStart = currentModelPage * modelPageSize;
  const visibleModelConfigurations = modelConfigurations.slice(modelPageStart, modelPageStart + modelPageSize);
  const draftEndpoint = configurationSource === 'models_dev' ? selectedWire?.endpoint : baseUrl.trim();
  const canKeepModelKey = Boolean(editingConfiguration?.credential_configured && draftEndpoint
    && draftEndpoint.replace(/\/+$/, '') === editingConfiguration.base_url.replace(/\/+$/, ''));
  const editingId = editingConfiguration?.id ?? null;
  const discoveryInput = useMemo(() => ({
    base_url: baseUrl.trim(), authentication,
    api_key: authentication === 'none' ? null : modelApiKey || null,
    connection_id: editingId,
  }), [baseUrl, authentication, modelApiKey, editingId]);
  const incompatibleCustomProfile = wireApi === 'openai_responses' && chatOnlyReasoningProfiles.has(customReasoning);

  const changeModelPage = (page: number) => {
    setModelPage(page);
    setDeleteCandidateId(undefined);
  };

  const resetModelDraft = () => {
    setModelApiKey('');
    setRouteId(''); setModelId(''); setWireApi('');
    setConfigurationName(''); setBaseUrl('');
    setAuthentication('bearer_api_key');
    setContextTokens('256000'); setMaxOutputTokens('8192');
    setCatalogContextTokens(undefined);
    setStreaming(true); setToolCall(true); setCatalogReasoningProfile('catalog_standard');
    setCustomReasoning('provider_default');
    setInputModalities(['text']);
    setEffortValues('low, medium, high');
    setModelFormError(undefined);
  };

  const closeModelForm = () => {
    if (savingModel || testingModel) return;
    resetModelDraft(); setEditingConfiguration(undefined); setAdding(false);
  };

  const editModel = async (connection: ModelConfigurationSummary) => {
    setLoadingModelId(connection.id);
    try {
      const detail = await adapter.modelConfiguration(connection.id);
      const value = detail.configuration;
      resetModelDraft(); setDeleteCandidateId(undefined);
      setEditingConfiguration({ ...detail, id: connection.id });
      setConfigurationSource(value.source); setModelId(value.model_id); setWireApi(value.wire_api);
      if (value.source === 'models_dev') {
        setRouteId(value.route_id); setCatalogReasoningProfile(value.reasoning_wire_profile);
        setCatalogContextTokens(value.context_window_tokens == null ? undefined : String(value.context_window_tokens));
      } else {
        setConfigurationName(value.configuration_name); setBaseUrl(value.base_url);
        setAuthentication(value.authentication); setContextTokens(String(value.context_tokens));
        setMaxOutputTokens(String(value.max_output_tokens)); setToolCall(value.tool_call); setStreaming(value.streaming);
        setInputModalities(value.input_modalities); setCustomReasoning(value.reasoning.kind);
        if ('values' in value.reasoning) setEffortValues(value.reasoning.values.join(', '));
      }
      setAdding(true);
    } catch (loadError) {
      onNotify('模型配置无法读取', loadError instanceof Error ? loadError.message : '请刷新列表后重试。', 'warning');
    } finally { setLoadingModelId(undefined); }
  };

  const modelDraft = (): ModelConfigurationInput | undefined => {
    const apiKey = modelApiKey || null;
    if (configurationSource === 'models_dev') {
      if (!routeId || !modelId || !wireApi || !catalogAllowanceReady || (!apiKey && !canKeepModelKey) || !selectedWire?.executable
        || !selectedWire.reasoning_wire_profiles?.includes(catalogReasoningProfile)) return undefined;
      return {
        source: 'models_dev', route_id: routeId, model_id: modelId, wire_api: wireApi,
        reasoning_wire_profile: catalogReasoningProfile, api_key: apiKey,
        context_window_tokens: catalogContextTokens ? Number(catalogContextTokens) : null,
      };
    }
    const context = Number(contextTokens);
    const output = Number(maxOutputTokens);
    const efforts = parseEffortValues(effortValues);
    if (!configurationName.trim() || !baseUrl.trim() || !modelId.trim() || !wireApi || incompatibleCustomProfile
      || !Number.isInteger(context) || context < minimumContextTokens
      || !Number.isInteger(output) || output < 1 || output > context
      || (authentication === 'bearer_api_key' && !apiKey && !canKeepModelKey)
      || (effortReasoningProfiles.has(customReasoning) && !efforts.length)) return undefined;
    return {
      source: 'user_declared', configuration_name: configurationName.trim(),
      base_url: baseUrl.trim(), model_id: modelId.trim(), wire_api: wireApi,
      authentication, api_key: authentication === 'none' ? null : apiKey,
      context_tokens: context, max_output_tokens: output, tool_call: toolCall, streaming,
      input_modalities: inputModalities,
      reasoning: reasoningProfilePayload(customReasoning, efforts),
    };
  };

  const refreshCatalog = async () => {
    setCatalogRefreshing(true);
    try {
      setCatalog(await adapter.modelCatalog(true));
      await load();
      await onConfigurationChanged();
      onNotify('模型目录已刷新', '选择器已经使用最新的 models.dev 快照。', 'success');
    }
    catch (refreshError) {
      await onConfigurationChanged().catch(() => {});
      onNotify('模型目录未刷新', refreshError instanceof Error ? refreshError.message : '请稍后重试。', 'warning');
    }
    finally { setCatalogRefreshing(false); }
  };

  const saveModel = async () => {
    const draft = modelDraft();
    if (!draft) return;
    setSavingModel(true); setModelFormError(undefined);
    const editingId = editingConfiguration?.id;
    try {
      const result = editingId
        ? await adapter.updateModelConfiguration(editingId, draft)
        : await adapter.addModelConfiguration(draft);
      const savedModels = editingId
        ? modelConfigurations.map((connection) => connection.id === editingId ? result.model_configuration : connection)
        : [...modelConfigurations, result.model_configuration];
      setSettings((current) => current ? { ...current, model_configurations: savedModels } : current);
      const savedIndex = savedModels.findIndex((connection) => connection.id === result.model_configuration.id);
      changeModelPage(Math.floor(Math.max(0, savedIndex) / modelPageSize));
      resetModelDraft(); setEditingConfiguration(undefined); setAdding(false);
      onNotify(editingId ? '模型配置已修改' : '模型配置已添加', connectionTitle(result.model_configuration), 'success');
      try {
        const nextSettings = await adapter.localSettings();
        setSettings(nextSettings);
        const refreshedIndex = nextSettings.model_configurations.findIndex((connection) => connection.id === result.model_configuration.id);
        changeModelPage(Math.floor(Math.max(0, refreshedIndex) / modelPageSize));
        await onConfigurationChanged();
      } catch { onNotify('配置已保存，但页面刷新失败', '请重新打开页面读取最新状态。', 'warning'); }
    } catch (saveError) {
      const detail = saveError instanceof Error ? saveError.message : '请检查所选模型与本机配置。';
      setModelFormError(detail);
      onNotify(editingId ? '模型配置未修改' : '模型配置未添加', detail, 'warning');
    } finally { setSavingModel(false); }
  };

  const testModel = async () => {
    const draft = modelDraft();
    if (!draft) return;
    setTestingModel(true); setModelFormError(undefined);
    try {
      if (editingConfiguration) await adapter.testModelConfiguration(draft, editingConfiguration.id);
      else await adapter.testModelConfiguration(draft);
      onNotify('连接测试通过', '所选 endpoint、模型与 API 协议完成了一次极短请求。', 'success');
    } catch (testError) {
      setModelFormError(testError instanceof Error ? testError.message : '请检查连接信息。');
      onNotify('连接测试未通过', testError instanceof Error ? testError.message : '请检查连接信息。', 'warning');
    } finally { setTestingModel(false); }
  };

  const deleteModel = async (connection: ModelConfigurationSummary) => {
    setDeletingModelId(connection.id);
    try {
      const result = await adapter.deleteModelConfiguration(connection.id);
      setSettings((current) => current ? {
        ...current,
        model_configurations: result.model_configurations,
      } : current);
      setModelPage((current) => Math.min(current, Math.max(0, Math.ceil(result.model_configurations.length / modelPageSize) - 1)));
      setDeleteCandidateId(undefined);
      onNotify(
        result.deleted ? '模型配置已删除' : '模型配置已经不存在',
        result.deleted
          ? '本机配置与其中的访问密钥已一并移除；已有会话不会自动改用其他模型。'
          : '页面已经刷新为当前配置。',
        'success',
      );
      try {
        setSettings(await adapter.localSettings());
        await onConfigurationChanged();
      } catch (refreshError) {
        onNotify(
          '模型配置已删除，但页面刷新失败',
          refreshError instanceof Error ? refreshError.message : '重新打开设置页即可读取最新状态。',
          'warning',
        );
      }
    } catch (deleteError) {
      onNotify('模型配置未删除', deleteError instanceof Error ? deleteError.message : '请检查本机设置文件。', 'warning');
    } finally {
      setDeletingModelId(undefined);
    }
  };

  const databaseAction = async () => {
    setDatabaseBusy('check');
    try {
      const result = await adapter.checkPostgres();
      const databaseName = typeof result.database_name === 'string' ? `数据库 ${result.database_name}` : '已保存的数据库';
      onNotify('数据检查通过', `${databaseName} 连接与结构检查通过。`, 'success');
      setSettings(await adapter.localSettings()); await onConfigurationChanged();
    } catch (actionError) {
      onNotify('数据检查未通过', actionError instanceof Error ? actionError.message : '数据库操作没有完成。', 'warning');
      if (actionError instanceof RuntimeApiError && actionError.code === 'DATABASE_RESET_REQUIRED') {
        setSettings((current) => current ? { ...current, database_state: 'database_reset_required' } : current);
      }
    }
    finally { setDatabaseBusy(undefined); }
  };

  const resetDatabase = async () => {
    if (!resetTarget || databaseBusy || runtimeStatus !== 'online') return;
    setDatabaseBusy('reset'); setResetError(undefined);
    try {
      const result = await adapter.resetPostgres();
      onDatabaseReset?.();
      setResetTarget(false);
      onNotify('数据已重置', result.restart_required
        ? `数据库 ${result.database_name} 已重置。请重启 Pulsara 后继续使用。`
        : `数据库 ${result.database_name} 已重置并完成初始化。`, 'success');
      try {
        setSettings(await adapter.localSettings());
        await onConfigurationChanged();
      } catch {
        onNotify('数据已重置，界面尚未更新', `数据库 ${result.database_name} 已重置，但页面状态未刷新。请重新打开页面检查；如果提示数据服务已关闭，请重启 Pulsara。`, 'warning');
      }
    } catch (resetFailure) {
      setResetError(resetFailure instanceof Error ? resetFailure.message : '重置没有完成。');
    } finally { setDatabaseBusy(undefined); }
  };

  const databaseState = settings?.database_state ?? bootstrap?.database_state ?? 'database_not_configured';
  const selectedShapeWarning = Boolean(selectedModel?.wire_shape_hint && wireApi
    && ((selectedModel.wire_shape_hint === 'responses') !== (wireApi === 'openai_responses')));
  const parsedContextTokens = Number(contextTokens);
  const parsedMaxOutputTokens = Number(maxOutputTokens);
  const customDeclarationReady = Boolean(
    configurationName.trim() && baseUrl.trim() && modelId.trim() && wireApi
    && Number.isInteger(parsedContextTokens) && parsedContextTokens >= minimumContextTokens
    && Number.isInteger(parsedMaxOutputTokens) && parsedMaxOutputTokens >= 1
    && parsedMaxOutputTokens <= parsedContextTokens
    && (!effortReasoningProfiles.has(customReasoning) || parseEffortValues(effortValues).length),
  );
  const draftReady = configurationSource === 'models_dev'
    ? Boolean(routeId && modelId && wireApi && catalogAllowanceReady && selectedWire?.executable && (keyPresent || canKeepModelKey)
      && selectedWire.reasoning_wire_profiles?.includes(catalogReasoningProfile))
    : customDeclarationReady && !incompatibleCustomProfile && (authentication === 'none' || keyPresent || canKeepModelKey);

  return <section ref={settingsView} className="surface-view settings-view">
    {resetTarget && <DatabaseResetDialog busy={databaseBusy === 'reset'} error={resetError} onClose={() => { if (!databaseBusy) setResetTarget(false); }} onConfirm={() => void resetDatabase()} />}
    <header className="page-header"><h1>设置</h1></header>
    <div className="page-content settings-layout">
      <nav className="settings-nav" aria-label="设置分类">
        {navItems.map(({ id, label, icon: Icon }) => <button key={id} type="button"
          aria-current={section === id ? 'page' : undefined} className={section === id ? 'is-active' : ''}
          onClick={() => {
            if (id !== section) {
              setDeleteCandidateId(undefined);
              setSection(id);
            }
            if (settingsView.current) settingsView.current.scrollTop = 0;
          }}><Icon size={17} aria-hidden="true" />{label}</button>)}
      </nav>
      <div className="settings-content">
        {section === 'archived' && <ArchivedSessions adapter={adapter} revision={sessionRevision} onRestored={onSessionsChanged} onDelete={onDeleteSession} onDeleteAll={onDeleteArchivedSessions} deletionBusy={sessionDeletionBusy} />}
        {error && <div className="settings-alert"><CircleAlert size={15} /><span>{error}</span><button onClick={() => void load()}>重试</button></div>}
        {loading && <div className="settings-loading"><LoaderCircle size={15} />正在读取本机设置…</div>}
        {section === 'general' && <><section className="settings-group settings-appearance">
          <header><h2>外观</h2></header>
          <div className="theme-picker" role="group" aria-label="主题">
            {(['light', 'dark'] as const).map(mode => <button key={mode} data-theme-preview={mode}
              aria-pressed={theme === mode} onClick={() => onThemeChange(mode)}>
              <span className="theme-preview" aria-hidden="true"><i /><i /></span>
              <span className="theme-choice">{theme === mode && <Check size={13} strokeWidth={3} />}</span>
              {mode === 'light' ? '浅色' : '深色'}
            </button>)}
          </div>
          <div className="settings-list"><AvatarSetting onNotify={onNotify} /></div>
        </section>
        <section className="settings-group">
          <header><h2>会话</h2></header>
          <div className="settings-list">
            <PreferenceRow icon={SquareTerminal} title="显示内置工具结果" help="开启后，可在处理过程中展开能力目录、运行状态等内置工具的返回内容。">
              <button type="button" role="switch" className="settings-switch" aria-label="显示内置工具结果详情" aria-checked={showBuiltinToolResults} onClick={() => onToolResultDisplayChange(!showBuiltinToolResults)}><span /></button>
            </PreferenceRow>
            <PreferenceRow icon={Lightbulb} title="输入框建议" help="回答结束后，当前模型会生成一条建议，供你继续提问。">
              <button type="button" role="switch" className="settings-switch" aria-label="输入框建议"
                  aria-checked={settings?.local_settings.input_suggestions_enabled ?? false} aria-busy={savingSuggestions || runtimeStatus === 'reconnecting'}
                  disabled={loading || !settings || settings.local_settings.state === 'unavailable' || savingSuggestions || runtimeStatus !== 'online'}
                  onClick={() => void setInputSuggestions(!settings?.local_settings.input_suggestions_enabled)}><span /></button>
            </PreferenceRow>
            <PreferenceRow icon={Flame} title="缓存保温" experimental help="已载入的会话进入空闲后，Pulsara 会在 20 分钟内每 4 分钟尝试保活。效果取决于模型供应商。">
              <span className="settings-caution" id="cache-warming-cost">会增加模型请求</span>
              <button type="button" role="switch" className="settings-switch" aria-label="缓存保温（实验性）" aria-describedby="cache-warming-cost"
                  aria-checked={settings?.local_settings.cache_warming_enabled ?? false} aria-busy={savingWarming || runtimeStatus === 'reconnecting'}
                  disabled={loading || !settings || settings.local_settings.state === 'unavailable' || savingWarming || runtimeStatus !== 'online'}
                  onClick={() => void setCacheWarming(!settings?.local_settings.cache_warming_enabled)}><span /></button>
            </PreferenceRow>
          </div>
        </section><PermissionSettings onNotify={onNotify} /></>}
        {section === 'local' && <>
          <section className="settings-group" aria-label="本地服务">
            <header><h2>本地服务</h2></header>
            <div className="settings-list">
              <section ref={homeSetting} id="pulsara-home" tabIndex={-1} aria-labelledby="pulsara-home-title"
                className={`setting-row settings-home${homeHighlighted ? ' is-highlighted' : ''}`} onAnimationEnd={() => setHomeHighlighted(false)}>
                <span className="setting-name"><SettingIcon icon={FolderOpen} /><span id="pulsara-home-title">Pulsara 家目录</span>
                  <SettingsHint label="家目录说明">这里保存用户级技能、MCP、插件和模型连接。</SettingsHint>
                </span>
                <input className="settings-readonly-path" aria-label="Pulsara 家目录" disabled title={settings?.local_settings.pulsara_home ?? undefined} value={settings?.local_settings.pulsara_home ?? ''} placeholder={loading ? '正在读取…' : '暂时无法读取目录'} />
              </section>
              <CliSettings />
              <SettingsDisclosure icon={Database} title="数据库" initiallyOpen={databaseState !== 'ready' && !highlightHome}
                status={<><span>PostgreSQL</span><span className={databaseState === 'ready' && runtimeStatus === 'online' ? 'settings-ready' : 'settings-caution'}>
                  {runtimeStatus !== 'online' ? '本地服务未连接' : databaseLabels[databaseState]}
                </span></>}>
                <div className="setting-row"><span className="setting-name">数据检查<SettingsHint label="数据库说明">Pulsara 使用 PostgreSQL 保存会话、记忆和任务。</SettingsHint></span>
                  <button disabled={Boolean(databaseBusy)} onClick={() => void databaseAction()}>{databaseBusy === 'check' ? <LoaderCircle size={13} /> : <RefreshCw size={13} />}检查数据</button>
                </div>
                <div className="setting-row"><span className="settings-caution">重置会永久删除数据库中的会话、图片、任务和记忆</span>
                  <button className="subtle-danger" disabled={Boolean(databaseBusy) || runtimeStatus !== 'online' || databaseState === 'database_resetting'} onClick={() => { setResetError(undefined); setResetTarget(true); }}><Trash2 size={13} />重置数据</button>
                </div>
              </SettingsDisclosure>
            </div>
          </section>
          <section className="settings-group"><header><h2>关于</h2></header>
            <div className="settings-list">
              <div className="setting-row"><span className="setting-name"><BrandMark compact />Pulsara</span><span className="settings-badge">{bootstrap?.application.version ?? '本地版本'}</span></div>
            </div>
          </section>
        </>}
        {section === 'models' && <>
          <section className="settings-group model-settings-group"><header><h2>模型连接</h2><button className="settings-header-action" disabled={catalogRefreshing} onClick={() => void refreshCatalog()}><RefreshCw size={13} />{catalogRefreshing ? '正在刷新目录…' : '刷新目录'}</button><button className="primary-action" disabled={Boolean(loadingModelId) || savingModel || testingModel} onClick={() => { if (adding) closeModelForm(); else { resetModelDraft(); setEditingConfiguration(undefined); setAdding(true); } }}><Plus size={15} />添加连接</button></header>
            {bootstrap?.model_catalog_error && <p className="inline-warning">模型目录加载失败：{catalogErrorLabel(bootstrap.model_catalog_error)}{bootstrap.model_catalog_recovering ? '，正在后台重试。' : '；继续使用已加载的目录（如有）。'}</p>}
            {modelConfigurations.length ? <>
              <div className="model-card-list">{visibleModelConfigurations.map(connection => <article key={connection.id}>
                <SettingsDisclosure icon={Cpu} title={<span className="model-identity">
                  <strong>{connection.display_name ?? connection.model_id}</strong>{' '}
                  <span className="model-source">{connection.route_name ?? connection.route_id}{' '}<span>{wireLabel(connection.wire_api)}</span></span>
                </span>}
                  onCollapse={() => { if (deleteCandidateId === connection.id) setDeleteCandidateId(undefined); }}
                  status={<ModelConnectionStatus connection={connection} catalogLoading={bootstrap?.model_catalog_loading} />}>
                  <dl className="settings-fields">
                    <div><dt>模型 ID</dt><dd><code>{connection.model_id}</code></dd></div>
                    <div><dt>上下文长度</dt><dd>{formatTokens(connection.context_window_tokens ?? connection.context_tokens)} tokens</dd></div>
                  </dl>
                  <div className="settings-detail-actions">
                    {deleteCandidateId === connection.id ? <div className="model-delete-confirmation"><button disabled={deletingModelId === connection.id} onClick={() => setDeleteCandidateId(undefined)}>取消</button><button className="subtle-danger" disabled={deletingModelId === connection.id} onClick={() => void deleteModel(connection)}>{deletingModelId === connection.id ? <LoaderCircle size={13} /> : <Trash2 size={13} />}确认删除</button></div> : <div className="settings-actions"><button aria-label={`修改模型配置 ${connectionTitle(connection)}`} disabled={Boolean(deletingModelId || loadingModelId) || savingModel || testingModel} onClick={() => void editModel(connection)}>{loadingModelId === connection.id ? <LoaderCircle size={13} /> : <Pencil size={13} />}修改</button><button className="subtle-danger" aria-label={`删除模型配置 ${connectionTitle(connection)}`} disabled={Boolean(deletingModelId || loadingModelId) || savingModel || testingModel} onClick={() => setDeleteCandidateId(connection.id)}><Trash2 size={13} />删除</button></div>}
                  </div>
                </SettingsDisclosure>
              </article>)}</div>
              {modelPageCount > 1 && <nav className="model-pagination" aria-label="模型配置分页">
                <span aria-live="polite">{modelPageStart + 1}–{modelPageStart + visibleModelConfigurations.length} / 共 {modelConfigurations.length} 项</span>
                <div><button disabled={currentModelPage === 0 || Boolean(deletingModelId)} onClick={() => changeModelPage(currentModelPage - 1)}><ChevronLeft size={13} />上一页</button><span>{currentModelPage + 1} / {modelPageCount}</span><button disabled={currentModelPage === modelPageCount - 1 || Boolean(deletingModelId)} onClick={() => changeModelPage(currentModelPage + 1)}>下一页<ChevronRight size={13} /></button></div>
              </nav>}
            </>
              : <div className="settings-empty"><Bot size={18} /><strong>还没有模型配置</strong><span>添加后，在每个会话的输入框下方显式选择要使用的连接。</span></div>}
          </section>
          {adding && <ModelFormContainer busy={savingModel || testingModel} onClose={closeModelForm}>
            <section className="settings-dialog-panel">
              <DialogHeader id="connection-dialog-title" title={editingConfiguration ? '编辑模型连接' : '添加模型连接'}
                busy={savingModel || testingModel} onClose={closeModelForm}>
                {editingConfiguration && <span className="settings-badge">{configurationSource === 'models_dev' ? 'Models.dev 目录' : '自定义服务'}</span>}
              </DialogHeader>
              <div className="model-source-bar">
                {editingConfiguration ? <p className="model-edit-notice">已有会话不会自动切换。修改模型或接口参数后，请在会话空闲时重新载入运行时，以免请求中断。</p> :
                  <div className="model-source-picker" role="group" aria-label="模型配置来源">
                    {(['models_dev', 'user_declared'] as const).map(source => <button key={source}
                      aria-pressed={configurationSource === source} onClick={() => {
                        if (source !== configurationSource) { resetModelDraft(); setConfigurationSource(source); }
                      }}>{source === 'models_dev' ? 'Models.dev 目录' : '自定义服务'}</button>)}
                  </div>}
                {configurationSource === 'models_dev' && <button className="settings-header-action" disabled={catalogRefreshing} onClick={() => void refreshCatalog()}>
                  {catalogRefreshing ? <LoaderCircle size={14} /> : <RefreshCw size={14} />}刷新目录
                </button>}
              </div>
              {configurationSource === 'models_dev' ? <>
                <div className="settings-form-grid">
                  <label><span>提供方</span><select value={routeId} onChange={(event) => { setCatalogContextTokens(undefined); setRouteId(event.target.value); setModelId(''); setWireApi(''); setCatalogReasoningProfile('catalog_standard'); }}><option value="">选择提供方</option>{routeId && !selectedRoute && <option value={routeId}>{routeId}（当前目录不可用）</option>}{selectableRoutes.map((route) => <option key={route.route_id} value={route.route_id}>{route.display_name}</option>)}</select></label>
                  <label><span>模型</span><select value={modelId} disabled={!selectedRoute} onChange={(event) => { setCatalogContextTokens(undefined); setModelId(event.target.value); setWireApi(''); setCatalogReasoningProfile('catalog_standard'); }}><option value="">选择模型</option>{modelId && !selectedModel && <option value={modelId}>{modelId}（当前目录不可用）</option>}{selectableModels.map((model) => <option key={model.model_id} value={model.model_id}>{model.display_name === model.model_id ? model.model_id : `${model.display_name}（${model.model_id}）`}</option>)}</select></label>
                  <label><span>API 协议</span><select value={wireApi} disabled={!selectedModel || !hasExecutableWire} onChange={(event) => { setWireApi(event.target.value as typeof wireApi); setCatalogReasoningProfile('catalog_standard'); }}><option value="">选择 Chat 或 Responses</option>{selectedModel?.wire_apis.map((wire) => <option key={wire.wire_api} value={wire.wire_api} disabled={!wire.executable}>{wireLabel(wire.wire_api)}{wire.recommended ? '（models.dev 建议）' : ''}{wire.executable ? '' : '（暂不支持）'}</option>)}</select></label>
                  <div className="model-field">
                    <span className="model-field-heading"><label htmlFor="connection-reasoning">推理请求格式</label>
                      <SettingsHint label="推理请求格式说明">{catalogReasoningProfileDescription(catalogReasoningProfile, selectedWire?.reasoning?.kind)}</SettingsHint>
                    </span>
                    <select id="connection-reasoning" value={catalogReasoningProfile} disabled={!selectedWire} onChange={(event) => setCatalogReasoningProfile(event.target.value as ReasoningWireProfile)}>{!selectedWire?.reasoning_wire_profiles?.includes(catalogReasoningProfile) && <option value={catalogReasoningProfile}>{wireApi ? `${reasoningProfileLabel(catalogReasoningProfile)}（当前不可用）` : '请先选择 API 协议'}</option>}{selectedWire?.reasoning_wire_profiles?.map((profile) => <option key={profile} value={profile}>{reasoningProfileLabel(profile)}</option>)}</select>
                  </div>
                  <div className="model-field">
                    <span className="model-field-heading"><label htmlFor="connection-context">上下文窗口大小</label>
                      <SettingsHint label="上下文窗口说明">{`最小值为 256,000 tokens。留空使用目录上限${selectedModel?.context_tokens ? `（${selectedModel.context_tokens.toLocaleString('zh-CN')}）` : ''}。`}</SettingsHint>
                    </span>
                    <input id="connection-context" type="number" min={minimumContextTokens} max={selectedModel?.context_tokens ?? undefined} step="1" disabled={!selectedModel} value={catalogContextTokens ?? (selectedModel?.context_tokens == null ? '' : String(selectedModel.context_tokens))} placeholder={selectedModel ? '使用目录上限' : '请先选择模型'} onChange={(event) => setCatalogContextTokens(event.target.value)} />
                  </div>
                  <label><span>API key</span><input value={modelApiKey} aria-label="API key" type="password" autoComplete="new-password" placeholder={canKeepModelKey ? '留空保留现有密钥' : '保存到本机配置'} onChange={(event) => setModelApiKey(event.target.value)} />{editingConfiguration && !canKeepModelKey && <small className="settings-caution">密钥缺失或服务地址已变更，请重新填写。</small>}</label>
                </div>
                {catalogReasoningProfile !== 'catalog_standard' && <p className="settings-fee">使用非标准映射可能导致调用失败。</p>}
                {selectedModel && !catalogAllowanceReady && <p className="settings-fee">上下文窗口需在 256,000 与目录上限 {formatTokens(selectedModel.context_tokens)} 之间。</p>}
                {selectedModel && !hasExecutableWire && <p className="settings-fee"><CircleAlert size={14} />该提供方没有声明 OpenAI-compatible 接口，无法使用 Chat 或 Responses。</p>}
                {selectedShapeWarning && <p className="settings-fee">所选协议与 models.dev 建议不同。请确认提供方支持该协议。</p>}
                {selectedModel && <details className="model-confirmation">
                  <summary>确认连接</summary>
                  <dl>
                    <div><dt>提供方</dt><dd>{selectedRoute?.display_name}</dd></div>
                    <div><dt>模型</dt><dd>{selectedModel.model_id}</dd></div>
                    <div><dt>协议</dt><dd>{selectedWire ? wireLabel(selectedWire.wire_api) : '未选择'}</dd></div>
                    <div><dt>推理格式</dt><dd>{selectedWire ? reasoningProfileLabel(catalogReasoningProfile) : '未选择'}</dd></div>
                    <div><dt>Endpoint</dt><dd>{selectedWire?.endpoint ?? '目录未提供'}</dd></div>
                    <div><dt>上下文</dt><dd>{formatTokens(catalogContextTokens ? Number(catalogContextTokens) : selectedModel.context_tokens)}</dd></div>
                    <div><dt>输入模态</dt><dd>{formatModalities(selectedModel.input_modalities)}</dd></div>
                    <div><dt>输出模态</dt><dd>{formatModalities(selectedModel.output_modalities)}</dd></div>
                  </dl>
                  <p>模态与推理能力来自 models.dev。Pulsara 只支持与 OpenAI Chat Completions 或 Responses 兼容的接口，请确认提供方支持所选协议。</p>
                </details>}
              </> : <>
                <div className="settings-form-grid">
                  <label><span>配置名称</span><input value={configurationName} onChange={(event) => setConfigurationName(event.target.value)} placeholder="例如：公司内网模型" /></label>
                  <label><span>Base URL</span><input value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} placeholder="https://example.com/v1" /></label>
                  <label><span>API 协议</span><select value={wireApi} onChange={(event) => { const value = event.target.value as typeof wireApi; setWireApi(value); if (value === 'openai_responses' && chatOnlyReasoningProfiles.has(customReasoning)) setCustomReasoning('provider_default'); }}><option value="">选择 Chat 或 Responses</option><option value="openai_chat_completions">Chat Completions</option><option value="openai_responses">Responses</option></select></label>
                  <label><span>认证方式</span><select value={authentication} onChange={(event) => { const value = event.target.value as typeof authentication; setAuthentication(value); if (value === 'none') setModelApiKey(''); }}><option value="bearer_api_key">Bearer API key</option><option value="none">无需认证</option></select></label>
                  {authentication === 'bearer_api_key' && <label className="form-wide"><span>API key</span><input value={modelApiKey} aria-label="API key" type="password" autoComplete="new-password" placeholder={canKeepModelKey ? '留空保留现有密钥' : '保存到本机配置'} onChange={(event) => setModelApiKey(event.target.value)} />{editingConfiguration && !canKeepModelKey && <small className="settings-caution">密钥缺失或服务地址已变更，请重新填写。</small>}</label>}
                  <ModelIdInput value={modelId} onChange={setModelId} input={discoveryInput} adapter={adapter} />
                  <label><span>上下文窗口大小</span><input type="number" min={minimumContextTokens} step="1" value={contextTokens} onChange={(event) => setContextTokens(event.target.value)} /></label>
                  <div className="model-field">
                    <span className="model-field-heading"><label htmlFor="connection-reasoning">推理请求格式</label>
                      <SettingsHint label="推理请求格式说明">{reasoningProfileDescription(customReasoning)}</SettingsHint>
                    </span>
                    <select id="connection-reasoning" value={incompatibleCustomProfile ? '' : customReasoning} onChange={(event) => setCustomReasoning(event.target.value as CustomReasoningKind)}>{incompatibleCustomProfile && <option value="" disabled>原请求形状不支持此协议，请重新选择</option>}<option value="provider_default">由服务端决定</option><option value="effort">标准 effort</option><option value="toggle">推理开关</option>{wireApi !== 'openai_responses' && <><option value="enable_thinking">enable_thinking 开关</option><option value="thinking_type">thinking.type 开关</option><option value="thinking_effort">thinking.type + effort</option><option value="broad_compat">多字段兼容组合</option></>}</select>
                  </div>
                  {effortReasoningProfiles.has(customReasoning) && <label className="form-wide"><span>Effort 列表</span><input value={effortValues} onChange={(event) => setEffortValues(event.target.value)} placeholder="low, medium, high" /></label>}
                  <div className="model-capabilities form-wide" role="group" aria-label="模型能力">
                    <label className="model-boolean-field"><input type="checkbox" checked={streaming} onChange={(event) => setStreaming(event.target.checked)} /><span>流式输出</span></label>
                    <label className="model-boolean-field"><input type="checkbox" checked={toolCall} onChange={(event) => setToolCall(event.target.checked)} /><span>支持工具调用</span></label>
                    <label className="model-boolean-field"><input type="checkbox" checked={inputModalities?.includes('image') ?? false} onChange={(event) => { const checked = event.target.checked; setInputModalities((values) => checked ? [...(values ?? ['text']), 'image'] : (values ?? ['text']).filter((value) => value !== 'image')); }} /><span>支持图像输入</span></label>
                  </div>
                </div>
                {parsedContextTokens < minimumContextTokens && <p className="settings-fee">上下文窗口至少为 256,000 tokens。</p>}
                {customReasoning === 'broad_compat' && <p className="settings-fee">{reasoningProfileDescription(customReasoning)}</p>}
                {customDeclarationReady && <details className="model-confirmation">
                  <summary>确认连接</summary>
                  <dl>
                    <div><dt>配置</dt><dd>{configurationName.trim()}</dd></div>
                    <div><dt>模型</dt><dd>{modelId.trim()}</dd></div>
                    <div><dt>协议</dt><dd>{wireApi ? wireLabel(wireApi) : '未选择'}</dd></div>
                    <div><dt>Endpoint</dt><dd>{baseUrl.trim()}</dd></div>
                    <div><dt>推理格式</dt><dd>{reasoningProfileLabel(customReasoning)}</dd></div>
                    <div><dt>上下文</dt><dd>{formatTokens(parsedContextTokens)}</dd></div>
                    <div><dt>输入模态</dt><dd>{formatModalities(inputModalities)}</dd></div>
                    <div><dt>认证</dt><dd>{authentication === 'none' ? '无需认证' : 'Bearer API key'}</dd></div>
                  </dl>
                  <p>Pulsara 按你填写的能力与协议发送请求，不会自动更换参数重试。若不确定推理格式，可选“由服务端决定”。</p>
                </details>}
              </>}
              {modelFormError && <p role="alert" className="retrieval-error">{modelFormError}</p>}
              <footer className="form-actions">
                <button className="model-test" disabled={!draftReady || savingModel || testingModel} onClick={() => void testModel()}>
                  {testingModel ? <LoaderCircle size={14} /> : <RefreshCw size={14} />}测试连接
                </button>
                <span className="settings-fee">仅测试会发送请求，可能计费</span>
                <button onClick={closeModelForm}>取消</button>
                <button className="primary-action" disabled={!draftReady || savingModel || testingModel} onClick={() => void saveModel()}>
                  {savingModel ? <LoaderCircle size={14} /> : <Check size={14} />}{editingConfiguration ? '保存修改' : '保存配置'}
                </button>
              </footer>
            </section>
          </ModelFormContainer>}
        </>}
        {section === 'services' && settings && <>
          <WebSettingsPanel adapter={adapter} value={settings.local_settings.web} onNotify={onNotify} onChanged={(web) => {
            setSettings(current => current ? { ...current, local_settings: { ...current.local_settings, web } } : current);
          }} />
          <AsrSettingsPanel adapter={adapter} value={settings.local_settings.asr ?? null} onNotify={onNotify} onChanged={(asr) => {
            setSettings(current => current ? { ...current, local_settings: { ...current.local_settings, asr } } : current);
          }} />
        </>}
        {section === 'memory' && settings && <MemoryRetrievalSettingsPanel adapter={adapter} value={settings.local_settings.memory_retrieval} onNotify={onNotify} onChanged={(memory_retrieval) => {
            setSettings(current => current ? { ...current, local_settings: { ...current.local_settings, memory_retrieval } } : current);
            void onConfigurationChanged();
          }} />}
      </div>
    </div>
  </section>;
}
