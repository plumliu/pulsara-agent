import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { PermissionNotice, PermissionSettings } from '../../frontend/components/system-permissions';
import { initializeUiPreferences } from '../../frontend/lib/ui-preferences';
import type { SystemPermissionBridge, SystemPermissionId } from '../../desktop/src/system-permissions';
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

function host() {
  let granted = false;
  const listeners = new Set<(sessionId:string, id:SystemPermissionId) => void>();
  const service = {
    list:vi.fn(async () => [
      {id:'accessibility' as const, name:'辅助功能', purpose:'', granted:true},
      {id:'capture' as const, name:'屏幕录制', purpose:'', granted},
    ]),
    request:vi.fn(async () => {}),
    openSettings:vi.fn(async () => {}),
    onRequired(fn) { listeners.add(fn); return () => { listeners.delete(fn); }; },
  } satisfies SystemPermissionBridge;
  vi.stubGlobal('pulsaraDesktop', {systemPermissions:service, writeUiPreference:vi.fn(async () => {})});
  return {
    ...service, listeners,
    grant() { granted = true; fireEvent.focus(window); },
    require(session:string) { act(() => listeners.forEach(fn => fn(session, 'capture'))); },
  };
}

it('skipping the guide suppresses subsequent launches, settings remain available without a session', async () => {
  const h = host();
  const view = render(<PermissionSettings guide />);
  const guide = await screen.findByRole('dialog');
  fireEvent.click(within(guide).getByRole('button', {name:'稍后设置'}));
  view.unmount();
  render(<PermissionSettings guide />);
  render(<PermissionSettings />);
  const section = await screen.findByRole('region');
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(h.request).not.toHaveBeenCalled();
  expect(h.openSettings).not.toHaveBeenCalled();
  fireEvent.click(within(section).getByRole('button', {name:/前往授权/}));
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
