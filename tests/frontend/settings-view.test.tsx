import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { SettingsView } from '../../frontend/components/settings-view';
import type { LocalSettingsReadModel, ModelCatalogReadModel, ModelConfigurationDetail, ModelConfigurationInput, ModelConfigurationSummary, RuntimeAdapter, WebSettingsStatus } from '../../frontend/lib/runtime-adapter';
import { randomIdentity } from '../../frontend/lib/identity';

beforeEach(() => {
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value: function (this: HTMLDialogElement) { this.setAttribute('open', ''); } });
});
afterEach(() => { cleanup(); Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal"); vi.restoreAllMocks(); });

function savedModelCards() {
  const section = screen.getByRole('heading', { name: '模型连接', exact: true }).closest('section');
  expect(section).not.toBeNull();
  return within(section!).getAllByRole('article');
}

function announcedModelRange() {
  const navigation = screen.getByRole('navigation', {name: '模型配置分页'});
  return navigation.querySelector('[aria-live="polite"]')?.textContent?.match(/[0-9]+/g)?.map(Number);
}

function modelConfiguration(index: number): ModelConfigurationSummary {
  return {
    id: `connection-${index}`, source: 'user_declared', route_id: 'test', route_name: 'Test',
    display_name: `Model ${index}`, model_id: `model-${index}`, base_url: 'http://localhost:8000/v1',
    wire_api: 'openai_chat_completions', authentication: 'none', credential_configured: false,
    status: 'ready', context_tokens: 256_000, input_modalities: ['text', 'image'],
    reasoning: { kind: 'selectable', effort: { values: ['low', 'high'] } }, reasoning_wire_profile: 'effort',
  };
}

function setup(configurations: ModelConfigurationSummary[] = [], detail?: ModelConfigurationDetail, catalog: ModelCatalogReadModel = { status: 'ready', routes: [] }, web?: WebSettingsStatus) {
  let settings: LocalSettingsReadModel = {
    local_settings: { web, input_suggestions_enabled: true, cache_warming_enabled: false, pulsara_home: '/custom/pulsara-home', memory_retrieval: { embedding: null, embedding_enabled: false, history_enabled: true, rerank: null, decision: null, ranking_mode: 'off' } },
    database_state: 'database_reset_required', model_configurations: configurations,
  };
  const reset = vi.fn(async () => {
    settings = { ...settings, database_state: 'ready' };
    return { database_name: 'pulsara', restart_required: false };
  });
  const refresh = vi.fn(async () => {});
  const notify = vi.fn();
  const check = vi.fn(async () => ({database_name:'pulsara'}));
  const deleteModel = vi.fn(async (id: string) => {
    settings = { ...settings, model_configurations: settings.model_configurations.filter((connection) => connection.id !== id) };
    const selectedWeb = settings.local_settings.web;
    if (selectedWeb?.connection?.model_connection_id === id) settings.local_settings.web = {
      ...selectedWeb, mode: 'free', deepseek_candidate: null,
      connection: { ...selectedWeb.connection, has_api_key: false, model_connection_label: null },
    };
    return { deleted: true, model_configurations: settings.model_configurations };
  });
  const addModel = vi.fn(async (_input: ModelConfigurationInput) => {
    const connection = modelConfiguration(settings.model_configurations.length + 1);
    settings = { ...settings, model_configurations: [...settings.model_configurations, connection] };
    return { model_configuration: connection, wire_shape_warning: false };
  });
  const readModel = vi.fn(async () => {
    if (!detail) throw new Error('unexpected edit');
    return detail;
  });
  const updateModel = vi.fn(async (id: string, input: ModelConfigurationInput) => {
    const current = settings.model_configurations.find((item) => item.id === id)!;
    const connection = { ...current, model_id: input.model_id, route_name: input.source === 'user_declared' ? input.configuration_name : current.route_name };
    settings = { ...settings, model_configurations: settings.model_configurations.map((item) => item.id === id ? connection : item) };
    return { model_configuration: connection, wire_shape_warning: false };
  });
  const probeModel = vi.fn(async () => ({ status: 'ready' as const }));
  const discoverModels = vi.fn(async () => ({ model_ids: ['alpha-model', 'beta-model', 'org/alpha-large'] }));
  const setInputSuggestions = vi.fn(async (enabled: boolean) => {
    settings = { ...settings, local_settings: { ...settings.local_settings, input_suggestions_enabled: enabled } };
    return { enabled };
  });
  const setCacheWarming = vi.fn(async (enabled: boolean) => {
    settings = { ...settings, local_settings: { ...settings.local_settings, cache_warming_enabled: enabled } };
    return { enabled };
  });
  const modelCatalog = vi.fn(async (_refresh?: boolean) => catalog);
  const adapter = {
    setInputSuggestionsEnabled: setInputSuggestions,
    setCacheWarmingEnabled: setCacheWarming,
    localSettings: async () => settings,
    modelCatalog,
    resetPostgres: reset,
    checkPostgres: check,
    deleteModelConfiguration: deleteModel,
    addModelConfiguration: addModel,
    modelConfiguration: readModel,
    updateModelConfiguration: updateModel,
    testModelConfiguration: probeModel,
    discoverModels,
  } as unknown as RuntimeAdapter;
  render(<SettingsView adapter={adapter} theme="light" runtimeStatus="online" onThemeChange={() => {}} onConfigurationChanged={refresh} onNotify={notify} sessionRevision={0} onSessionsChanged={refresh} onDeleteSession={() => {}} />);
  return { setInputSuggestions, setCacheWarming, reset, refresh, notify, check, deleteModel, addModel, readModel, updateModel, probeModel, discoverModels, modelCatalog };
}

it('refreshes the directory and global configuration directly from the models page', async () => {
  const { modelCatalog, refresh, notify } = setup([modelConfiguration(1)]);
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  fireEvent.click(await screen.findByRole('button', { name: '刷新目录' }));
  await waitFor(() => expect(notify).toHaveBeenCalledWith(expect.any(String), expect.any(String), 'success'));
  expect(modelCatalog).toHaveBeenCalledWith(true);
  expect(refresh).toHaveBeenCalled();
});

function customDetail(inputModalities: string[] | null = null): ModelConfigurationDetail {
  return {
    base_url: 'https://private.example/v1', credential_configured: true,
    configuration: {
      source: 'user_declared', configuration_name: 'Saved Custom', base_url: 'https://private.example/v1',
      model_id: 'custom-model', wire_api: 'openai_chat_completions', authentication: 'bearer_api_key', api_key: null,
      context_tokens: 300_000, max_output_tokens: 16_384, tool_call: false, streaming: false, input_modalities: inputModalities,
      reasoning: { kind: 'broad_compat', values: ['none', 'medium', 'high'] },
    },
  };
}

it.each([{ modalities: null }, { modalities: ['text', 'image', 'audio', 'future-input'] }])('edits exact custom declarations without losing modalities ($modalities) or exposing the key', async ({ modalities }) => {
  const detail = customDetail(modalities);
  const { readModel, updateModel, addModel, probeModel } = setup([modelConfiguration(1)], detail);
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  fireEvent.click(await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ }));
  fireEvent.click(await screen.findByRole('button', { name: '修改模型配置 Model 1（Test）' }));
  const dialog = await screen.findByRole('dialog', { name: '编辑模型连接' });
  expect(readModel).toHaveBeenCalledExactlyOnceWith('connection-1');
  expect(within(dialog).getByLabelText('配置名称')).toHaveProperty('value', 'Saved Custom');
  expect(within(dialog).getByLabelText('上下文窗口大小')).toHaveProperty('value', '300000');
  expect(within(dialog).getAllByRole('spinbutton')).toEqual([within(dialog).getByLabelText('上下文窗口大小')]);
  expect(within(dialog).getByLabelText('流式输出')).toHaveProperty('checked', false);
  expect(within(dialog).getByLabelText('支持工具调用')).toHaveProperty('checked', false);
  expect(within(dialog).getByLabelText('推理请求格式')).toHaveProperty('value', 'broad_compat');
  expect(within(dialog).getByLabelText('Effort 列表')).toHaveProperty('value', 'none, medium, high');
  expect(within(dialog).getByLabelText('API key')).toHaveProperty('value', '');
  expect(within(dialog).queryByRole('group', { name: '模型配置来源' })).toBeNull();
  fireEvent.change(within(dialog).getByLabelText('配置名称'), { target: { value: 'Edited' } });
  fireEvent.click(within(dialog).getByRole('button', { name: '测试连接' }));
  await waitFor(() => expect(probeModel).toHaveBeenCalledExactlyOnceWith({ ...detail.configuration, configuration_name: 'Edited' }, 'connection-1'));
  expect(updateModel).not.toHaveBeenCalled();
  await waitFor(() => expect((within(dialog).getByRole('button', { name: '保存修改' }).closest('fieldset') as HTMLFieldSetElement).disabled).toBe(false));
  fireEvent.click(within(dialog).getByRole('button', { name: '保存修改' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(updateModel).toHaveBeenCalledExactlyOnceWith('connection-1', { ...detail.configuration, configuration_name: 'Edited' });
  expect(addModel).not.toHaveBeenCalled();
  expect(savedModelCards()).toHaveLength(1);
  expect(screen.getByRole('button', { name: /^Model 1 Edited/ })).toBeTruthy();
});

it('requires a fresh key for a changed endpoint, preserves failed drafts and cancels without saving', async () => {
  const { updateModel, probeModel } = setup([modelConfiguration(1)], customDetail());
  updateModel.mockRejectedValueOnce(new Error('写入失败，请重试。'));
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  fireEvent.click(await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ }));
  fireEvent.click(await screen.findByRole('button', { name: '修改模型配置 Model 1（Test）' }));
  const dialog = await screen.findByRole('dialog', { name: '编辑模型连接' });
  fireEvent.change(within(dialog).getByLabelText('Base URL'), { target: { value: 'https://another.example/v1' } });
  expect(within(dialog).getByRole('button', { name: '保存修改' })).toHaveProperty('disabled', true);
  expect(within(dialog).getByRole('button', { name: '测试连接' })).toHaveProperty('disabled', true);
  fireEvent.change(within(dialog).getByLabelText('API key'), { target: { value: 'new-key-sentinel' } });
  fireEvent.click(within(dialog).getByRole('button', { name: '保存修改' }));
  expect(await within(dialog).findByRole('alert')).toHaveProperty('textContent', '写入失败，请重试。');
  expect(within(dialog).getByLabelText('Base URL')).toHaveProperty('value', 'https://another.example/v1');
  expect(dialog.textContent).not.toContain('new-key-sentinel');
  fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(updateModel).toHaveBeenCalledTimes(1);
  expect(probeModel).not.toHaveBeenCalled();
});

it('edits a catalog profile using the saved selection and matching catalog choices', async () => {
  const detail: ModelConfigurationDetail = {
    base_url: 'https://catalog.example/v1', credential_configured: true,
    configuration: { source: 'models_dev', context_window_tokens: null, route_id: 'test', model_id: 'catalog-model', wire_api: 'openai_chat_completions', reasoning_wire_profile: 'thinking_type', api_key: null },
  };
  const catalog: ModelCatalogReadModel = { status: 'ready', routes: [{ route_id: 'test', display_name: 'Catalog Test', models: [{
    model_id: 'catalog-model', display_name: 'Catalog Model', wire_dialect: 'openai_compatible', context_tokens: 256_000, input_tokens: 256_000, output_tokens: 8192, tool_call: true, input_modalities: ['text'], output_modalities: ['text'], wire_shape_hint: null,
    wire_apis: [{ wire_api: 'openai_chat_completions', executable: true, reason: null, endpoint: detail.base_url, reasoning: { kind: 'fixed_on' }, reasoning_wire_profiles: ['catalog_standard', 'thinking_type'] }],
  }] }] };
  const { updateModel } = setup([{ ...modelConfiguration(1), source: 'models_dev' }], detail, catalog);
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  fireEvent.click(await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ }));
  fireEvent.click(await screen.findByRole('button', { name: '修改模型配置 Model 1（Test）' }));
  const dialog = await screen.findByRole('dialog', { name: '编辑模型连接' });
  expect(within(dialog).getByLabelText('提供方')).toHaveProperty('value', 'test');
  expect(within(dialog).getByLabelText('模型')).toHaveProperty('value', 'catalog-model');
  expect(within(dialog).getByLabelText('推理请求格式')).toHaveProperty('value', 'thinking_type');
  expect(within(dialog).queryByLabelText('Effort 列表')).toBeNull();
  fireEvent.change(within(dialog).getByLabelText('推理请求格式'), { target: { value: 'catalog_standard' } });
  fireEvent.click(within(dialog).getByRole('button', { name: '保存修改' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(updateModel).toHaveBeenCalledExactlyOnceWith('connection-1', { ...detail.configuration, reasoning_wire_profile: 'catalog_standard' });
});

it('edits a catalog context allowance within its limits without changing output limits', async () => {
  const detail: ModelConfigurationDetail = {
    base_url: 'https://catalog.example/v1', credential_configured: true,
    configuration: { source: 'models_dev', context_window_tokens: 512_000, route_id: 'test', model_id: 'catalog-model', wire_api: 'openai_chat_completions', reasoning_wire_profile: 'catalog_standard', api_key: null },
  };
  const catalog: ModelCatalogReadModel = { status: 'ready', routes: [{ route_id: 'test', display_name: 'Test', models: [{
    model_id: 'catalog-model', display_name: 'Catalog Model', wire_dialect: 'openai_compatible', context_tokens: 1_000_000, input_tokens: 1_000_000, output_tokens: 384_000, tool_call: true, input_modalities: ['text'], output_modalities: ['text'], wire_shape_hint: null,
    wire_apis: [{ wire_api: 'openai_chat_completions', executable: true, reason: null, endpoint: detail.base_url, reasoning: { kind: 'provider_default' }, reasoning_wire_profiles: ['catalog_standard'] }],
  }] }] };
  const { updateModel } = setup([{ ...modelConfiguration(1), source: 'models_dev' }], detail, catalog);
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  fireEvent.click(await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ }));
  fireEvent.click(await screen.findByRole('button', { name: '修改模型配置 Model 1（Test）' }));
  const dialog = await screen.findByRole('dialog', { name: '编辑模型连接' });
  const allowance = within(dialog).getByLabelText('上下文窗口大小');
  expect(allowance).toHaveProperty('value', '512000');
  expect(allowance.getAttribute('min')).toBe('256000');
  expect(allowance.getAttribute('max')).toBe('1000000');
  expect(within(dialog).getAllByRole('spinbutton')).toEqual([within(dialog).getByLabelText('上下文窗口大小')]);
  for (const invalid of ['255999', '1000001', '256000.5']) {
    fireEvent.change(allowance, { target: { value: invalid } });
    expect(within(dialog).getByRole('button', { name: '保存修改' })).toHaveProperty('disabled', true);
  }
  fireEvent.change(allowance, { target: { value: '256000' } });
  fireEvent.click(within(dialog).getByRole('button', { name: '保存修改' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(updateModel).toHaveBeenCalledExactlyOnceWith('connection-1', { ...detail.configuration, context_window_tokens: 256000 });
});

it('paginates all saved models in compact summaries and clears pending deletion when changing pages', async () => {
  const { deleteModel } = setup(Array.from({ length: 11 }, (_, index) => modelConfiguration(index + 1)));
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  expect(await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ })).toBeTruthy();
  expect(savedModelCards()).toHaveLength(5);
  expect(announcedModelRange()).toEqual([1,5,11]);
  expect(savedModelCards().every(card => card.querySelector('[aria-expanded]')?.getAttribute('aria-expanded') === 'false')).toBe(true);
  expect(screen.getByRole('button', { name: '上一页' })).toHaveProperty('disabled', true);
  fireEvent.click(await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ }));
  fireEvent.click(screen.getByRole('button', { name: '删除模型配置 Model 1（Test）' }));
  expect(screen.getByRole('button', { name: '确认删除' })).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '下一页' }));
  expect(announcedModelRange()).toEqual([6,10,11]);
  expect(screen.queryByText('Model 1')).toBeNull();
  for (let index = 6; index <= 10; index += 1) expect(screen.getByRole('button', { name: new RegExp(`^Model ${index} Test Chat Completions`) })).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '下一页' }));
  expect(announcedModelRange()).toEqual([11,11,11]);
  expect(savedModelCards()).toHaveLength(1);
  expect(screen.getByRole('button', { name: /^Model 11 Test Chat Completions/ })).toBeTruthy();
  expect(screen.getByRole('button', { name: '下一页' })).toHaveProperty('disabled', true);
  fireEvent.click(screen.getByRole('button', { name: '上一页' }));
  fireEvent.click(screen.getByRole('button', { name: '上一页' }));
  expect(screen.queryByRole('button', { name: '确认删除' })).toBeNull();
  expect(deleteModel).not.toHaveBeenCalled();
});

it('returns to the preceding page after deleting the only model on the last page', async () => {
  const { deleteModel } = setup(Array.from({ length: 6 }, (_, index) => modelConfiguration(index + 1)));
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ });
  fireEvent.click(screen.getByRole('button', { name: '下一页' }));
  fireEvent.click(await screen.findByRole('button', { name: /^Model 6 Test Chat Completions/ }));
  fireEvent.click(screen.getByRole('button', { name: '删除模型配置 Model 6（Test）' }));
  fireEvent.click(screen.getByRole('button', { name: '确认删除' }));
  expect(await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ })).toBeTruthy();
  expect(deleteModel).toHaveBeenCalledExactlyOnceWith('connection-6');
  expect(savedModelCards()).toHaveLength(5);
  expect(screen.queryByRole('navigation', { name: '模型配置分页' })).toBeNull();
  expect(screen.queryByText('Model 6')).toBeNull();
});

it('shows the page containing a newly saved model while retaining capability controls in the form', async () => {
  const { addModel } = setup(Array.from({ length: 5 }, (_, index) => modelConfiguration(index + 1)));
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ });
  fireEvent.click(screen.getByRole('button', { name: '添加连接' }));
  const dialog = await screen.findByRole('dialog', { name: '添加模型连接' });
  expect(within(dialog).getAllByRole('spinbutton')).toEqual([within(dialog).getByLabelText('上下文窗口大小')]);
  fireEvent.click(within(dialog).getByRole('button', { name: '自定义服务' }));
  expect(within(dialog).getAllByRole('spinbutton')).toEqual([within(dialog).getByLabelText('上下文窗口大小')]);
  fireEvent.change(within(dialog).getByLabelText('配置名称'), { target: { value: 'Test' } });
  fireEvent.change(within(dialog).getByLabelText('Base URL'), { target: { value: 'http://localhost:8000/v1' } });
  fireEvent.change(within(dialog).getByLabelText('Model ID'), { target: { value: 'model-6' } });
  fireEvent.change(within(dialog).getByLabelText('API 协议'), { target: { value: 'openai_chat_completions' } });
  fireEvent.change(within(dialog).getByLabelText('认证方式'), { target: { value: 'none' } });
  fireEvent.change(within(dialog).getByLabelText('推理请求格式'), { target: { value: 'effort' } });
  fireEvent.click(within(dialog).getByLabelText('支持图像输入'));
  fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
  expect(await screen.findByRole('button', { name: /^Model 6 Test Chat Completions/ })).toBeTruthy();
  expect(announcedModelRange()).toEqual([6,6,6]);
  expect(savedModelCards()).toHaveLength(1);
  expect(screen.queryByRole('heading', { name: '添加模型连接' })).toBeNull();
  expect(addModel).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    max_output_tokens: 8192, input_modalities: ['text', 'image'], reasoning: { kind: 'effort', values: ['low', 'medium', 'high'] },
  }));
});

it('closes the add modal without saving and resets its draft when reopened', async () => {
  const { addModel } = setup();
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  fireEvent.click(await screen.findByRole('button', { name: '添加连接' }));
  const dialog = await screen.findByRole('dialog', { name: '添加模型连接' });
  fireEvent.click(within(dialog).getByRole('button', { name: '自定义服务' }));
  fireEvent.change(within(dialog).getByLabelText('配置名称'), { target: { value: 'Unsaved' } });
  fireEvent.click(within(dialog).getByRole('button', { name: '关闭添加模型连接' }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(addModel).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '添加连接' }));
  const reopened = await screen.findByRole('dialog', { name: '添加模型连接' });
  expect(within(reopened).getByLabelText('配置名称')).toHaveProperty('value', '');
  fireEvent.click(within(reopened).getByRole('button', { name: '取消' }));
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('separates local service and opens database actions when reset is required', async () => {
  const { check, notify } = setup();
  expect(screen.queryByRole('region', { name: '本地服务' })).toBeNull();
  fireEvent.click(screen.getByRole('button', {name:'本地服务'}));
  const card = await screen.findByRole('region', {name:'本地服务'});
  expect(within(card).getByText('PostgreSQL')).toBeTruthy();
  const db = await within(card).findByRole('button', {name:/数据库.*需要重置/});
  expect(db.getAttribute('aria-expanded')).toBe('true');
  expect(within(card).getByRole('button', {name:'重置数据'})).toHaveProperty('disabled',false);
  fireEvent.click(within(card).getByRole('button', {name:'检查数据'}));
  await waitFor(() => expect(check).toHaveBeenCalledOnce());
  expect(notify).toHaveBeenCalledWith(expect.any(String), expect.stringContaining('pulsara'), 'success');
});

it('shows the managed target without editable DSNs and resets only after confirmation', async () => {
  const { reset, refresh, notify } = setup();
  fireEvent.click(screen.getByRole('button', { name: '本地服务' }));
  const opener = await screen.findByRole('button', { name: '重置数据' });
  expect(screen.queryByRole('button', { name: '初始化 / 升级' })).toBeNull();
  expect(screen.queryByLabelText('Runtime DSN')).toBeNull();
  expect(screen.queryByLabelText('Admin DSN')).toBeNull();
  fireEvent.click(opener);
  let dialog = screen.getByRole('dialog', { name: '重置 Pulsara 数据？' });
  expect(dialog.querySelector('.database-reset-impact')).toBeTruthy();
  expect(dialog.textContent).toContain('PostgreSQL');
  expect(reset).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(reset).not.toHaveBeenCalled();
  fireEvent.click(opener);
  dialog = screen.getByRole('dialog', { name: '重置 Pulsara 数据？' });
  fireEvent.click(within(dialog).getByRole('button', { name: '确认清空并初始化' }));
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(reset).toHaveBeenCalledExactlyOnceWith();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(notify).toHaveBeenCalledWith(expect.any(String), expect.stringContaining('pulsara'), 'success');
});

it('keeps a failed reset visible without automatically retrying', async () => {
  const { reset } = setup();
  reset.mockRejectedValue(new Error('目标已变更，请重新确认。'));
  fireEvent.click(screen.getByRole('button', { name: '本地服务' }));
  const opener = await screen.findByRole('button', { name: '重置数据' });
  await waitFor(() => expect((opener as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(opener);
  fireEvent.click(screen.getByRole('button', { name: '确认清空并初始化' }));
  expect(await screen.findByRole('alert')).toHaveProperty('textContent', '目标已变更，请重新确认。');
  expect(reset).toHaveBeenCalledOnce();
  expect(screen.getByRole('dialog')).toBeTruthy();
});


it('shows the effective Pulsara Home above PostgreSQL in local services', async () => {
  setup();
  fireEvent.click(screen.getByRole('button', { name: '本地服务' }));
  const home = screen.getByRole('region', { name: 'Pulsara 家目录' });
  const path = within(home).getByRole('textbox', { name: 'Pulsara 家目录' });
  await waitFor(() => expect(path).toHaveProperty('value', '/custom/pulsara-home'));
  expect(path).toHaveProperty('disabled', true);
  path.focus();
  expect(document.activeElement).not.toBe(path);
  const help = within(home).getByRole('button', { name: '家目录说明' });
  expect(within(home).getAllByRole('button')).toEqual([help]);
  fireEvent.focus(help);
  expect(help.getAttribute('aria-describedby')).toBe(screen.getByRole('tooltip').id);
  fireEvent.blur(help);
  expect(screen.queryByRole('tooltip')).toBeNull();
  expect(home.classList.contains('is-highlighted')).toBe(false);
  const serviceCard = screen.getByRole('region', { name: '本地服务' });
  expect(serviceCard.contains(home)).toBe(true);
  expect(within(serviceCard).getByRole('heading', { name: '本地服务' })).toBeTruthy();
  expect(within(serviceCard).getByText('PostgreSQL').closest('.settings-disclosure')?.previousElementSibling).toBe(home);
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  expect(screen.queryByRole('region', { name: 'Pulsara 家目录' })).toBeNull();
});

async function openCustomForm() {
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  fireEvent.click(await screen.findByRole('button', { name: '添加连接' }));
  const dialog = await screen.findByRole('dialog', { name: '添加模型连接' });
  fireEvent.click(within(dialog).getByRole('button', { name: '自定义服务' }));
  return dialog;
}

it('discovers with just a base URL and supports substring search, keyboard and mouse selection, and manual IDs', async () => {
  const { discoverModels, addModel } = setup();
  const dialog = await openCustomForm();
  const fetch = within(dialog).getByRole('button', { name: '获取模型' });
  const input = within(dialog).getByRole('combobox', { name: 'Model ID' });
  expect(fetch).toHaveProperty('disabled', true);
  fireEvent.change(within(dialog).getByLabelText('Base URL'), { target: { value: 'https://gateway.example/v1' } });
  expect(fetch).toHaveProperty('disabled', false);
  fireEvent.click(fetch);
  await within(dialog).findByRole('option', { name: 'beta-model' });
  expect(discoverModels).toHaveBeenCalledExactlyOnceWith({
    base_url: 'https://gateway.example/v1', authentication: 'bearer_api_key', api_key: null, connection_id: null,
  }, expect.any(AbortSignal));
  expect(input).toHaveProperty('value', '');
  fireEvent.change(input, { target: { value: 'ALPHA' } });
  expect(within(within(dialog).getByRole('listbox', { name: '模型候选列表' })).getAllByRole('option')).toHaveLength(2);
  fireEvent.keyDown(input, { key: 'ArrowDown' });
  fireEvent.keyDown(input, { key: 'ArrowDown' });
  fireEvent.keyDown(input, { key: 'Enter' });
  expect(input).toHaveProperty('value', 'org/alpha-large');
  expect(input.getAttribute('aria-expanded')).toBe('false');
  fireEvent.change(input, { target: { value: 'beta' } });
  fireEvent.click(within(dialog).getByRole('option', { name: 'beta-model' }));
  expect(input).toHaveProperty('value', 'beta-model');
  fireEvent.change(input, { target: { value: 'manual-unlisted' } });
  expect(within(dialog).getByRole('listbox').querySelector('.model-id-empty')).toBeTruthy();
  expect(within(dialog).queryAllByRole('option', {name:'beta-model'})).toHaveLength(0);
  fireEvent.keyDown(input, { key: 'Escape' });
  expect(dialog.hasAttribute('open')).toBe(true);
  expect(input.getAttribute('aria-expanded')).toBe('false');
  fireEvent.change(within(dialog).getByLabelText('配置名称'), { target: { value: 'Custom' } });
  fireEvent.change(within(dialog).getByLabelText('认证方式'), { target: { value: 'none' } });
  fireEvent.change(within(dialog).getByLabelText('API 协议'), { target: { value: 'openai_responses' } });
  fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
  await waitFor(() => expect(addModel).toHaveBeenCalledWith(expect.objectContaining({ model_id: 'manual-unlisted' })));
});

it.each(['error', 'empty', 'pending'])('allows manual saving with a %s discovery result', async (outcome) => {
  const { discoverModels, addModel } = setup();
  if (outcome === 'error') discoverModels.mockRejectedValueOnce(new Error('HTTP 401，请填写密钥。'));
  if (outcome === 'empty') discoverModels.mockResolvedValueOnce({ model_ids: [] });
  if (outcome === 'pending') discoverModels.mockImplementationOnce(() => new Promise(() => {}));
  const dialog = await openCustomForm();
  fireEvent.change(within(dialog).getByLabelText('Base URL'), { target: { value: 'https://gateway.example/v1' } });
  fireEvent.change(within(dialog).getByLabelText('配置名称'), { target: { value: 'Custom' } });
  fireEvent.change(within(dialog).getByLabelText('API 协议'), { target: { value: 'openai_responses' } });
  fireEvent.change(within(dialog).getByLabelText('API key'), { target: { value: 'test-secret' } });
  fireEvent.click(within(dialog).getByRole('button', { name: '获取模型' }));
  if (outcome === 'error') {
    const status = await within(dialog).findByRole('status');
    expect(status.textContent).toContain('HTTP 401，请填写密钥。');
    expect(within(dialog).getByLabelText('Model ID').getAttribute('aria-describedby')).toBe(status.id);
  }
  if (outcome === 'empty') {
    const list = await within(dialog).findByRole('listbox');
    expect(list.querySelector('.model-id-empty')).toBeTruthy();
    expect(within(list).queryAllByRole('option')).toHaveLength(0);
  }
  fireEvent.change(within(dialog).getByLabelText('Model ID'), { target: { value: 'typed-model' } });
  expect(within(dialog).getByRole('button', { name: '保存配置' })).toHaveProperty('disabled', false);
  fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
  await waitFor(() => expect(addModel).toHaveBeenCalledWith(expect.objectContaining({ model_id: 'typed-model', api_key: 'test-secret' })));
  expect(discoverModels).toHaveBeenCalledWith(expect.objectContaining({ api_key: 'test-secret' }), expect.any(AbortSignal));
});

it.each(['Base URL', 'API key', '认证方式', 'close'])('discards an in-flight result after changing %s', async (field) => {
  const { discoverModels } = setup();
  let resolve!: (value: { model_ids: string[] }) => void;
  discoverModels.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
  const dialog = await openCustomForm();
  fireEvent.change(within(dialog).getByLabelText('Base URL'), { target: { value: 'https://old.example/v1' } });
  fireEvent.change(within(dialog).getByLabelText('API key'), { target: { value: 'old-secret' } });
  fireEvent.click(within(dialog).getByRole('button', { name: '获取模型' }));
  if (field === 'close') {
    fireEvent.click(within(dialog).getByRole('button', { name: '关闭添加模型连接' }));
    fireEvent.click(screen.getByRole('button', { name: '添加连接' }));
    fireEvent.click(screen.getByRole('button', { name: '自定义服务' }));
  } else {
    fireEvent.change(within(dialog).getByLabelText(field), { target: { value: field === '认证方式' ? 'none' : field === 'Base URL' ? 'https://new.example/v1' : 'new-secret' } });
  }
  const signal = (discoverModels.mock.calls[0] as unknown as [unknown, AbortSignal])[1];
  expect(signal.aborted).toBe(true);
  resolve({ model_ids: ['stale-model'] });
  await waitFor(() => expect(screen.queryByRole('button', { name: '获取中…' })).toBeNull());
  expect(screen.queryByRole('option', { name: 'stale-model' })).toBeNull();
  expect(screen.getByLabelText('Model ID').hasAttribute('aria-describedby')).toBe(false);
});

it('queries an edited connection without reading the saved key into the renderer', async () => {
  const { discoverModels } = setup([modelConfiguration(1)], customDetail());
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  fireEvent.click(await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ }));
  fireEvent.click(await screen.findByRole('button', { name: '修改模型配置 Model 1（Test）' }));
  const dialog = await screen.findByRole('dialog', { name: '编辑模型连接' });
  fireEvent.click(within(dialog).getByRole('button', { name: '获取模型' }));
  await waitFor(() => expect(discoverModels).toHaveBeenCalledWith(expect.objectContaining({ api_key: null, connection_id: 'connection-1' }), expect.any(AbortSignal)));
  expect(within(dialog).getByLabelText('API key')).toHaveProperty('value', '');
});


it('saves the user-level input suggestion toggle and retains the saved value on failure', async () => {
  const { setInputSuggestions, notify, refresh } = setup();
  const toggle = await screen.findByRole('switch', { name: '输入框建议' });
  await waitFor(() => expect(toggle).toHaveProperty('disabled', false));
  expect(toggle.getAttribute('aria-checked')).toBe('true');
  fireEvent.click(toggle);
  expect(toggle.getAttribute('aria-busy')).toBe('true');
  expect(toggle).toHaveProperty('disabled', true);
  expect(toggle.getAttribute('aria-checked')).toBe('true');
  await waitFor(() => expect(toggle.getAttribute('aria-checked')).toBe('false'));
  await waitFor(() => expect(toggle.getAttribute('aria-busy')).toBe('false'));
  expect(setInputSuggestions).toHaveBeenCalledExactlyOnceWith(false);
  expect(refresh).toHaveBeenCalledTimes(1);
  setInputSuggestions.mockRejectedValueOnce(new Error('保存失败'));
  fireEvent.click(toggle);
  await waitFor(() => expect(notify).toHaveBeenCalledWith(expect.any(String), '保存失败', 'warning'));
  expect(toggle.getAttribute('aria-checked')).toBe('false');
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle.getAttribute('aria-checked')).toBe('true'));
});


it('keeps both optional toggles last and saves warming independently', async () => {
  const { setCacheWarming, setInputSuggestions, notify } = setup();
  const warming = await screen.findByRole('switch', { name: '缓存保温（实验性）' });
  await waitFor(() => expect(warming).toHaveProperty('disabled', false));
  const suggestion = screen.getByRole('switch', { name: '输入框建议' });
  const sections = [...warming.closest('.setting-row')!.parentElement!.children];
  expect(sections.slice(-2)).toEqual([suggestion.closest('.setting-row'), warming.closest('.setting-row')]);
  expect(warming.closest('.setting-row')!.className).toBe(suggestion.closest('.setting-row')!.className);
  const caution = warming.closest('.setting-row')!.querySelector('.settings-caution')!;
  expect(warming.getAttribute('aria-describedby')).toBe(caution.id);
  const hint = screen.getByRole('button', { name: '缓存保温说明' });
  fireEvent.mouseEnter(hint);
  expect(screen.queryByRole('tooltip')).toBeNull();
  const tooltip = await screen.findByRole('tooltip');
  expect(hint.getAttribute('aria-describedby')).toBe(tooltip.id);
  expect(tooltip.textContent?.match(/[0-9]+/g)?.map(Number)).toEqual([20,4]);
  fireEvent.click(hint);
  fireEvent.mouseLeave(hint);
  fireEvent.keyDown(document, { key: 'Escape' });
  expect(screen.queryByRole('tooltip')).toBeNull();
  expect(warming.getAttribute('aria-checked')).toBe('false');
  fireEvent.click(warming);
  expect(warming.getAttribute('aria-busy')).toBe('true');
  expect(warming.getAttribute('aria-checked')).toBe('false');
  await waitFor(() => expect(warming.getAttribute('aria-checked')).toBe('true'));
  await waitFor(() => expect(warming.getAttribute('aria-busy')).toBe('false'));
  expect(setCacheWarming).toHaveBeenCalledExactlyOnceWith(true);
  expect(setInputSuggestions).not.toHaveBeenCalled();
  expect(suggestion.getAttribute('aria-checked')).toBe('true');
  setCacheWarming.mockRejectedValueOnce(new Error('保存失败'));
  fireEvent.click(warming);
  await waitFor(() => expect(notify).toHaveBeenCalledWith(expect.any(String), '保存失败', 'warning'));
  expect(warming.getAttribute('aria-checked')).toBe('true');
});

it('groups web service settings with transcription separately from models', async () => {
  setup();
  fireEvent.click(screen.getByRole('button', { name: '搜索与转写' }));
  const web = await screen.findByRole('heading', { name: '网页搜索与读取', exact: true });
  const models = screen.queryByRole('heading', { name: '模型连接', exact: true });
  const asr = screen.getByRole('heading', { name: '语音转写', exact: true });
  expect(models).toBeNull();
  expect(web.compareDocumentPosition(asr) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(web.closest('section')?.querySelector('.credential-state')).toBeNull();
});

it('refreshes web credential availability after its saved model connection is deleted', async () => {
  const model = { ...modelConfiguration(1), id: randomIdentity('connection') };
  setup([model], undefined, undefined, { mode: 'account', deepseek_candidate: { model_connection_id: model.id, label: 'Saved DeepSeek' }, connection: { provider: 'deepseek', has_api_key: true, credential_source: 'model_connection', model_connection_id: model.id, model_connection_label: 'Saved DeepSeek' } });
  fireEvent.click(screen.getByRole('button', { name: '搜索与转写' }));
  fireEvent.click(await screen.findByRole('button', {name:/搜索服务/}));
  expect(document.querySelector('.web-settings .credential-state--present')).toBeTruthy();
  expect(document.querySelector('.web-settings .settings-detail')?.textContent).toContain('Saved DeepSeek');
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  fireEvent.click(await screen.findByRole('button', { name: /^Model 1 Test Chat Completions/ }));
  fireEvent.click(screen.getByRole('button', { name: /删除模型配置 Model 1（Test）/ }));
  fireEvent.click(screen.getByRole('button', { name: '确认删除' }));
  await waitFor(() => expect(screen.queryByRole('article')).toBeNull());
  fireEvent.click(screen.getByRole('button', { name: '搜索与转写' }));
  await waitFor(() => expect(document.querySelector('.web-settings .credential-state--missing')).toBeTruthy());
  expect(document.querySelector('.web-settings .settings-detail')?.textContent).not.toContain('Saved DeepSeek');
});

it('keeps draft actions present, shows help inside the modal, and preserves the current source draft', async () => {
  setup();
  fireEvent.click(screen.getByRole('button', { name: '模型连接' }));
  fireEvent.click(await screen.findByRole('button', { name: '添加连接' }));
  const dialog = await screen.findByRole('dialog', { name: '添加模型连接' });
  const form = within(dialog);
  expect(form.getByRole('button', { name: '保存配置' })).toHaveProperty('disabled', true);
  expect(form.getByRole('button', { name: '测试连接' })).toHaveProperty('disabled', true);
  const hint = form.getByRole('button', { name: '推理请求格式说明' });
  fireEvent.click(hint);
  expect(hint.getAttribute('aria-describedby')).toBe(form.getByRole('tooltip').id);
  expect(fireEvent.keyDown(hint, { key: 'Escape' })).toBe(false);
  expect(form.queryByRole('tooltip')).toBeNull();
  const custom = form.getByRole('button', { name: '自定义服务' });
  fireEvent.click(custom);
  fireEvent.change(form.getByLabelText('配置名称'), { target: { value: 'Local gateway' } });
  fireEvent.click(custom);
  expect(form.getByLabelText('配置名称')).toHaveProperty('value', 'Local gateway');
  fireEvent.click(form.getByRole('button', { name: '取消' }));
  expect(screen.queryByRole('dialog')).toBeNull();
});
