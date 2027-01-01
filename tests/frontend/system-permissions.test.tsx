import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { PermissionNotice, PermissionSettings } from '../../frontend/components/system-permissions';
import { initializeUiPreferences } from '../../frontend/lib/ui-preferences';
import type { SystemPermission, SystemPermissionBridge, SystemPermissionId } from '../../desktop/src/system-permissions';
import { macPermissions } from '../../desktop/src/system-permission-catalog';
import { randomIdentity } from '../../frontend/lib/identity';

beforeEach(() => {
  initializeUiPreferences({});
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', {
    configurable:true, value(this: HTMLDialogElement) { this.open = true; },
  });
});
afterEach(() => {
  cleanup();
  Reflect.deleteProperty(HTMLDialogElement.prototype, 'showModal');
  vi.unstubAllGlobals();
  initializeUiPreferences({});
});

function host(platform: 'darwin' | 'win32' = 'darwin') {
  let granted = false;
  const listeners = new Set<(sessionId:string, id:SystemPermissionId) => void>();
  const service = {
    list:vi.fn(async (): Promise<SystemPermission[]> => platform === 'darwin'
      ? macPermissions.map(item => ({...item, granted:item.id === 'accessibility' || granted})) : []),
    request:vi.fn(async () => {}),
    openSettings:vi.fn(async () => {}),
    onRequired(fn) { listeners.add(fn); return () => { listeners.delete(fn); }; },
  } satisfies SystemPermissionBridge;
  vi.stubGlobal('pulsaraDesktop', {platform, systemPermissions:service, writeUiPreference:vi.fn(async () => {})});
  return {
    ...service, listeners,
    grant() { granted = true; fireEvent.focus(window); },
    require(session:string) { act(() => listeners.forEach(fn => fn(session, 'capture'))); },
  };
}

it('shows the applicable rows before probing and shares the pending probe with a manual check', async () => {
  const h = host();
  const pending = Promise.withResolvers<SystemPermission[]>();
  h.list.mockReturnValueOnce(pending.promise);
  const notify = vi.fn();
  render(<PermissionSettings onNotify={notify} />);
  const section = screen.getByRole('region');
  const labels = macPermissions.map(item => within(section).getByText(item.name));
  const check = within(section).getByRole('button');
  fireEvent.click(check);
  expect(check).toHaveProperty('disabled', true);
  expect(within(section).getByRole('button', {busy:true})).toBe(check);
  fireEvent.click(check);
  expect(h.list).toHaveBeenCalledTimes(1);
  expect(notify).not.toHaveBeenCalled();
  await act(async () => pending.resolve(macPermissions.map(item => ({...item, granted:item.id !== 'capture'}))));
  expect(labels.every(label => section.contains(label))).toBe(true);
  expect(check).toHaveProperty('disabled', false);
  expect(notify).toHaveBeenCalledTimes(1);
  expect(notify.mock.calls[0][2]).toBe('warning');
  expect(h.request).not.toHaveBeenCalled();
});

it('keeps automatic refresh silent and reports the latest manual result, including a failed read and retry', async () => {
  const h = host();
  const notify = vi.fn();
  render(<PermissionSettings onNotify={notify} />);
  const check = screen.getByRole('button');
  await waitFor(() => expect(screen.getAllByRole('button')).toHaveLength(2));
  h.grant();
  await waitFor(() => expect(screen.getAllByRole('button')).toHaveLength(1));
  expect(notify).not.toHaveBeenCalled();
  h.list.mockRejectedValueOnce(new Error());
  fireEvent.click(check);
  expect(await screen.findByRole('alert')).toBeTruthy();
  expect(notify.mock.calls[0][2]).toBe('warning');
  fireEvent.click(check);
  await waitFor(() => expect(notify).toHaveBeenCalledTimes(2));
  expect(notify.mock.calls[1][2]).toBe('success');
  expect(screen.queryByRole('alert')).toBeNull();
  expect(check).toHaveProperty('disabled', false);
});

it('discards late replies after leaving settings and hides the section on hosts without permissions', async () => {
  const h = host();
  const pending = Promise.withResolvers<SystemPermission[]>();
  h.list.mockReturnValueOnce(pending.promise);
  const notify = vi.fn();
  const view = render(<PermissionSettings onNotify={notify} />);
  fireEvent.click(screen.getByRole('button'));
  view.unmount();
  await act(async () => pending.reject(new Error()));
  expect(notify).not.toHaveBeenCalled();
  host('win32');
  await act(async () => { render(<PermissionSettings onNotify={notify} />); });
  expect(screen.queryByRole('region')).toBeNull();
});

it('skipping the guide suppresses subsequent launches, settings remain available without a session', async () => {
  const h = host();
  const view = render(<PermissionSettings guide />);
  const guide = await screen.findByRole('dialog');
  fireEvent.click(within(guide).getByRole('button', {name:'稍后设置'}));
  view.unmount();
  render(<PermissionSettings guide />);
  render(<PermissionSettings onNotify={vi.fn()} />);
  const section = await screen.findByRole('region');
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(h.request).not.toHaveBeenCalled();
  expect(h.openSettings).not.toHaveBeenCalled();
  fireEvent.click(await within(section).findByRole('button', {name:/前往授权/}));
  await waitFor(() => expect(h.request).toHaveBeenCalledWith('capture'));
  fireEvent.click(await within(section).findByRole('button', {name:/打开系统设置/}));
  await waitFor(() => expect(h.openSettings).toHaveBeenCalledWith('capture'));
  h.grant();
  await waitFor(() => expect(within(section).queryByRole('button', {name:/打开系统设置/})).toBeNull());
  expect(h.request).toHaveBeenCalledTimes(1);
});

it('an already configured application needs no guide or system prompt', async () => {
  const h = host();
  h.grant();
  render(<PermissionSettings guide />);
  await waitFor(() => expect(h.list).toHaveBeenCalled());
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(h.request).not.toHaveBeenCalled();
});

it('only the requesting session has an actionable notice, which disappears after granting access', async () => {
  const h = host();
  const a = randomIdentity('session'), b = randomIdentity('session');
  const view = render(<><aside><PermissionNotice sessionId={a} /></aside><main><PermissionNotice sessionId={b} /></main></>);
  h.require(b);
  const notice = await screen.findByRole('status');
  expect(screen.getByRole('main').contains(notice)).toBe(true);
  expect(h.request).not.toHaveBeenCalled();
  h.grant();
  await waitFor(() => expect(screen.queryByRole('status')).toBeNull());
  view.unmount();
  expect(h.listeners.size).toBe(0);
});
