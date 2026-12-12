import { DialogHeader } from './dialog-header';
import {
  Check,
  CircleCheck,
  Info,
  TriangleAlert,
  ChevronRight,
  FolderOpen,
  FolderPlus,
  X,
} from 'lucide-react';
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { PointerEvent as ReactPointerEvent } from 'react';
import { createPortal } from 'react-dom';
import type { SessionWorkspaceSelection, ToastMessage } from '../lib/pulsara-types';

interface NewSessionDialogProps {
  open: boolean;
  canCreateSession: boolean;
  onClose: () => void;
  onCreate: (selection: SessionWorkspaceSelection) => Promise<boolean>;
  onPickDirectory: (signal: AbortSignal) => Promise<string | null>;
}

export function NewSessionDialog({ open, canCreateSession, onClose, onCreate, onPickDirectory }: NewSessionDialogProps) {
  const [workspaceKind, setWorkspaceKind] = useState<'quick' | 'project'>('quick');
  const [workspacePath, setWorkspacePath] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [picking, setPicking] = useState(false);
  const [pickerError, setPickerError] = useState('');
  const pickerRequest = useRef<AbortController | null>(null);
  const dialog = useRef<HTMLFormElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  useEffect(() => () => { pickerRequest.current?.abort(); }, []);
  useLayoutEffect(() => {
    if (!open) return;
    const previous = document.activeElement as HTMLElement | null;
    const app = document.querySelector<HTMLElement>('main.pulsara-shell');
    const inert = app?.inert ?? false;
    if (app) app.inert = true;
    closeButton.current?.focus();
    return () => { if (app) app.inert = inert; if (previous?.isConnected) previous.focus(); };
  }, [open]);

  const pickDirectory = async () => {
    if (pickerRequest.current || submitting) return;
    const request = new AbortController();
    pickerRequest.current = request;
    setPicking(true);
    setPickerError('');
    try {
      const path = await onPickDirectory(request.signal);
      if (!request.signal.aborted && path !== null) setWorkspacePath(path);
    } catch (error) {
      if (!request.signal.aborted) setPickerError(error instanceof Error ? error.message : '无法打开目录选择窗口，请重试。');
    } finally {
      if (!request.signal.aborted) {
        pickerRequest.current = null;
        setPicking(false);
      }
    }
  };

  if (!open) return null;

  const submit = async () => {
    if (!canCreateSession || submitting || picking || (workspaceKind === 'project' && !workspacePath)) return;
    setSubmitting(true);
    const created = await onCreate(
      workspaceKind === 'quick'
        ? { kind: 'quick' }
        : { kind: 'project', path: workspacePath },
    );
    setSubmitting(false);
    if (created) {
      setWorkspaceKind('quick');
      setWorkspacePath('');
      onClose();
    }
  };

  return createPortal(
    <div className="overlay-root" role="dialog" aria-modal="true" aria-labelledby="new-session-title">
      <button className="overlay-scrim" onClick={onClose} aria-label="关闭新建会话" />
      <form ref={dialog} className="new-session-dialog" onKeyDown={event => {
        if (event.key !== 'Tab') return;
        const controls = [...(dialog.current?.querySelectorAll<HTMLElement>('input:not(:disabled),button:not(:disabled)') ?? [])];
        const first = controls[0], last = controls.at(-1);
        if (!first || !last) { event.preventDefault(); return; }
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }} onSubmit={(event) => { event.preventDefault(); void submit(); }}>
        <DialogHeader id="new-session-title" title="新建会话" closeLabel="关闭" closeRef={closeButton} busy={false} onClose={onClose} />
        <div className="dialog-body">
          <div className="dialog-field-label">工作目录</div>
          <div className="workspace-kind-grid" role="radiogroup" aria-label="工作目录来源">
            <button type="button" role="radio" aria-checked={workspaceKind === 'quick'} className={`workspace-kind-card${workspaceKind === 'quick' ? ' is-selected' : ''}`} onClick={() => setWorkspaceKind('quick')}>
              <span className="workspace-kind-icon"><FolderPlus size={21} /></span>
              <span><strong>快速开始</strong><small>自动创建工作目录</small></span>
              <i>{workspaceKind === 'quick' && <Check size={11} />}</i>
            </button>
            <button type="button" role="radio" aria-checked={workspaceKind === 'project'} className={`workspace-kind-card${workspaceKind === 'project' ? ' is-selected' : ''}`} onClick={() => setWorkspaceKind('project')}>
              <span className="workspace-kind-icon"><FolderOpen size={21} /></span>
              <span><strong>指定目录</strong><small>选择已有文件夹</small></span>
              <i>{workspaceKind === 'project' && <Check size={11} />}</i>
            </button>
          </div>
          {workspaceKind === 'project' && (
            <div className="workspace-path-field">
              <label htmlFor="workspace-path-preview">目录路径</label>
              <div className="workspace-path-selection">
                <input id="workspace-path-preview" readOnly value={workspacePath} title={workspacePath} placeholder="尚未选择目录" />
                <button type="button" onClick={() => void pickDirectory()} disabled={picking || submitting}>
                  <FolderOpen size={15} />{picking ? '正在选择…' : '选择目录'}
                </button>
              </div>
              {pickerError && <small role="alert">{pickerError}</small>}
            </div>
          )}
        </div>
        <footer className="dialog-actions form-actions">
          <button type="button" onClick={onClose}>取消</button>
          <button className="primary-action" type="submit" disabled={!canCreateSession || submitting || picking || (workspaceKind === 'project' && !workspacePath)}>{submitting ? '正在创建…' : '创建会话'}</button>
        </footer>
      </form>
    </div>, document.body
  );
}

function activeModal(): HTMLDialogElement | null {
  // Inline galleries use non-modal open dialogs; only a real modal owns toasts.
  return typeof document === 'undefined' ? null : Array.from(document.querySelectorAll<HTMLDialogElement>('dialog[open]')).find(dialog => dialog.matches(':modal')) ?? null;
}

function subscribeToModalChange(onChange: () => void): () => void {
  const observer = new MutationObserver(onChange);
  observer.observe(document.body, { attributes: true, attributeFilter: ['open'], childList: true, subtree: true });
  return () => observer.disconnect();
}

const noModalSubscription = () => () => {};

function Toast<Id extends string | number>({ toast, exiting, onDismiss, onExitComplete }: {
  toast: ToastMessage<Id>; exiting: boolean;
  onDismiss: (id: Id) => void; onExitComplete: (id: Id) => void;
}) {
  const button = useRef<HTMLElement | null>(null);
  const entrance = useRef<Animation | undefined>(undefined);
  const drag = useRef<{ pointerId: number; x: number; y: number; width: number } | undefined>(undefined);
  const suppressClick = useRef(false);
  const [offset, setOffset] = useState(0);
  const cancelEntrance = useCallback(() => { entrance.current?.cancel(); entrance.current = undefined; }, []);
  const releaseDrag = useCallback((target: HTMLElement) => {
    const current = drag.current;
    drag.current = undefined;
    if (current && target.hasPointerCapture(current.pointerId)) target.releasePointerCapture(current.pointerId);
  }, []);
  const startDrag = (event: ReactPointerEvent<HTMLElement>) => {
    if (exiting || event.button !== 0 || event.isPrimary === false || drag.current) return;
    suppressClick.current = false;
    drag.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY,
      width: event.currentTarget.getBoundingClientRect().width };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const moveDrag = (event: ReactPointerEvent<HTMLElement>) => {
    const current = drag.current;
    if (exiting || !current || current.pointerId !== event.pointerId) return;
    const x = event.clientX - current.x;
    const y = event.clientY - current.y;
    if (Math.hypot(x, y) < 6) { setOffset(0); return; }
    suppressClick.current = true;
    cancelEntrance();
    setOffset(x > Math.abs(y) ? x : 0);
    if (x >= Math.min(96, current.width * .3) && x > Math.abs(y)) {
      releaseDrag(event.currentTarget);
      onDismiss(toast.id);
    }
  };
  const finishDrag = (event: ReactPointerEvent<HTMLElement>) => {
    const current = drag.current;
    if (exiting || !current || current.pointerId !== event.pointerId) return;
    const x = event.clientX - current.x;
    const y = event.clientY - current.y;
    if (Math.hypot(x, y) >= 6) suppressClick.current = true;
    releaseDrag(event.currentTarget);
    if (x >= Math.min(96, current.width * .3) && x > Math.abs(y)) {
      setOffset(x);
      onDismiss(toast.id);
    } else setOffset(0);
  };
  const cancelDrag = (event: ReactPointerEvent<HTMLElement>) => {
    if (drag.current?.pointerId !== event.pointerId) return;
    releaseDrag(event.currentTarget);
    if (!exiting) setOffset(0);
  };
  useEffect(() => {
    // Moving the portal between modals preserves this element's lifetime.
    entrance.current = button.current?.animate?.([
      { opacity: 0, transform: 'translateY(8px) scale(.985)' },
      { opacity: 1, transform: 'none' },
    ], { duration: 220, easing: 'ease-out' });
    return cancelEntrance;
  }, [cancelEntrance]);
  useLayoutEffect(() => {
    const target = button.current;
    if (!exiting || !target) return;
    cancelEntrance();
    releaseDrag(target);
    if (!target.animate) {
      onExitComplete(toast.id);
      return;
    }
    const style = window.getComputedStyle(target);
    const distance = offset + window.innerWidth - target.getBoundingClientRect().left + 24;
    const animation = target.animate([
      { translate: style.translate, opacity: style.opacity },
      { translate: `${distance}px 0`, opacity: 0 },
    ], { duration: 220, easing: 'cubic-bezier(.2,.7,.2,1)', fill: 'forwards' });
    let current = true;
    void animation.finished.then(() => { if (current) onExitComplete(toast.id); }, () => {});
    return () => { current = false; animation.cancel(); };
  }, [exiting, offset, onExitComplete, toast.id, cancelEntrance, releaseDrag]);
  const detail = toast.detail;
  const linked = typeof detail === 'object';
  const Mark = toast.tone === 'success' ? CircleCheck : toast.tone === 'warning' ? TriangleAlert : Info;
  const Container = linked ? 'div' : 'button';
  return <Container ref={(element: HTMLButtonElement | HTMLDivElement | null) => { button.current = element; }} className={`toast toast--${toast.tone ?? 'neutral'}${offset > 0 && !exiting ? ' is-dragging' : ''}${exiting ? ' is-exiting' : ''}`}
    style={{ translate: `${offset}px 0` }} {...(linked ? { 'aria-disabled': exiting } : { disabled: exiting })}
    onPointerDown={startDrag} onPointerMove={moveDrag} onPointerUp={finishDrag}
    onPointerCancel={cancelDrag} onLostPointerCapture={cancelDrag}
    onClick={event => {
      if (linked) return;
      // A captured drag can still produce a click. Keyboard activation remains.
      if (suppressClick.current && event.detail !== 0) { event.preventDefault(); return; }
      (toast.onClick ?? (() => onDismiss(toast.id)))();
    }}>
    <span className="toast-mark" aria-hidden="true"><Mark size={18} /></span>
    <span className="toast-content">
      <strong>{toast.title}</strong>
      {detail && <small>{linked ? <>{detail.before}<a href={detail.href}
        onPointerDown={event => event.stopPropagation()}
        onClick={event => { event.preventDefault(); detail.onClick(); onDismiss(toast.id); }}>
        {detail.label}</a>{detail.after}</> : detail}</small>}
    </span>
    {linked ? <button type="button" className="toast-close" aria-label="关闭提示" disabled={exiting}
      onPointerDown={event => event.stopPropagation()} onClick={() => onDismiss(toast.id)}><X size={15} /></button>
      : toast.onClick ? <ChevronRight size={16} aria-hidden="true" /> : <X size={15} aria-hidden="true" />}
  </Container>;
}

export function ToastStack<Id extends string | number>({ toasts, onDismiss }: { toasts: ToastMessage<Id>[]; onDismiss: (id: Id) => void }) {
  const stackRef = useRef<HTMLDivElement>(null);
  const items = useRef(new Map<Id, HTMLDivElement>());
  const positions = useRef(new Map<Id, { element: HTMLDivElement; top: number; animation?: Animation }>());
  const [presentToasts, setPresentToasts] = useState(toasts);
  useLayoutEffect(() => {
    // Retain removed nodes only until their shared exit animation completes.
    setPresentToasts(current => [
      ...current.map(toast => toasts.find(next => next.id === toast.id) ?? toast),
      ...toasts.filter(toast => !current.some(existing => existing.id === toast.id)),
    ]);
  }, [toasts]);
  const finishExit = useCallback((id: Id) => {
    setPresentToasts(current => current.filter(toast => toast.id !== id));
  }, []);
  const [portalHost] = useState<HTMLDivElement | null>(() => (
    typeof window === 'undefined' ? null : window.document.createElement('div')
  ));
  const hasToasts = presentToasts.length > 0;
  const modal = useSyncExternalStore(hasToasts ? subscribeToModalChange : noModalSubscription, activeModal, () => null);

  useLayoutEffect(() => () => {
    for (const position of positions.current.values()) position.animation?.cancel();
    portalHost?.remove();
  }, [portalHost]);

  useLayoutEffect(() => {
    // Wait for the modal observer if this commit has just detached its target.
    if (!portalHost || (modal && !modal.isConnected)) return;
    // Keep the React portal target stable so rehoming preserves toast nodes,
    // their entrance animations and their existing dismissal lifetime.
    const parent = modal ?? window.document.body;
    parent.appendChild(portalHost);
    const stack = stackRef.current;
    if (!stack?.isConnected || !hasToasts || typeof stack.showPopover !== 'function') return;
    stack.showPopover();
    return () => { if (stack.isConnected && stack.matches(':popover-open')) stack.hidePopover(); };
  }, [modal, hasToasts, portalHost]);

  useLayoutEffect(() => {
    const next = new Map<Id, { element: HTMLDivElement; top: number; animation?: Animation }>();
    for (const [id, element] of items.current) {
      const previous = positions.current.get(id);
      const transform = window.getComputedStyle(element).transform;
      const offset = transform && transform !== 'none' ? new DOMMatrixReadOnly(transform).m42 : 0;
      const top = element.getBoundingClientRect().top - offset;
      const distance = previous?.element === element ? previous.top - top + offset : 0;
      previous?.animation?.cancel();
      const animation = Math.abs(distance) > .5 ? element.animate?.([
        { transform: `translateY(${distance}px)` }, { transform: 'none' },
      ], { duration: 220, easing: 'cubic-bezier(.2,.7,.2,1)' }) : undefined;
      next.set(id, { element, top, animation });
    }
    for (const [id, previous] of positions.current) if (!next.has(id)) previous.animation?.cancel();
    positions.current = next;
  }, [presentToasts]);

  const content = (
    <div ref={stackRef} className="toast-stack" popover="manual" aria-live="polite">
      {presentToasts.map((toast) => <div className="toast-stack__item" key={toast.id}
        ref={element => { if (element) items.current.set(toast.id, element); else items.current.delete(toast.id); }}>
        <Toast toast={toast} exiting={!toasts.some(current => current.id === toast.id)} onDismiss={onDismiss} onExitComplete={finishExit} />
      </div>)}
    </div>
  );
  return portalHost && hasToasts ? createPortal(content, portalHost) : null;
}
