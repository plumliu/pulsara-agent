import { ChevronRight, CircleHelp, TriangleAlert, type LucideIcon } from 'lucide-react';
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { usePromptHover } from '../lib/prompt-hover';

export function SettingsHint({ label, children, warning = false }: {
  label: string; children: string; warning?: boolean;
}) {
  const id = useId();
  // Native modal dialogs make body-level portals inert.
  const [modal, setModal] = useState<HTMLDialogElement | null>(null);
  const { trigger, details, position, show, hide, keep, dismiss } = usePromptHover(278, () => {
    setModal(trigger.current?.closest('dialog') ?? null);
  });
  const opening = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const pinned = useRef(false);
  useEffect(() => () => clearTimeout(opening.current), []);
  useEffect(() => { if (!position) pinned.current = false; }, [position]);
  const leave = () => {
    clearTimeout(opening.current);
    if (!pinned.current) hide();
  };
  const Icon = warning ? TriangleAlert : CircleHelp;
  return <>
    <button type="button" ref={trigger} className={warning ? 'settings-hint is-warning' : 'settings-hint'}
      aria-label={label} aria-describedby={position ? id : undefined}
      onMouseEnter={() => {
        keep();
        if (warning) show();
        else if (!position) opening.current = setTimeout(show, 300);
      }}
      onMouseLeave={leave}
      onFocus={() => { clearTimeout(opening.current); show(); }}
      onKeyDown={event => {
        if (event.key === 'Escape' && position) {
          event.preventDefault();
          event.stopPropagation();
          dismiss();
        }
      }}
      onBlur={() => { clearTimeout(opening.current); dismiss(); }}
      onClick={() => {
        clearTimeout(opening.current);
        if (pinned.current) dismiss();
        else { pinned.current = true; show(); }
      }}>
      <Icon size={15} aria-hidden="true" />
    </button>
    {position && createPortal(<span ref={details} id={id} role="tooltip" className="settings-help-popover"
      style={{ left: position.left, top: position.top, translate: position.above ? '0 calc(-100% - 5px)' : '0 5px' }}
      onMouseEnter={keep} onMouseLeave={leave}>{children}</span>, modal ?? document.body)}
  </>;
}

export function SettingIcon({ icon: Icon }: { icon: LucideIcon }) {
  return <span className="setting-icon" aria-hidden="true"><Icon size={18} strokeWidth={1.75} /></span>;
}

export function SettingsDisclosure({ icon, title, status, children, initiallyOpen = false, onCollapse }: {
  icon: LucideIcon; title: ReactNode; status: ReactNode; children: ReactNode; initiallyOpen?: boolean; onCollapse?: () => void;
}) {
  const [open, setOpen] = useState(initiallyOpen);
  const id = useId();
  return <div className="settings-disclosure">
    <button type="button" className="setting-row" aria-expanded={open} aria-controls={id}
      onClick={() => { if (open) onCollapse?.(); setOpen(!open); }}>
      <span className="setting-name"><SettingIcon icon={icon} />{title}</span>
      <span className="setting-value">{status}</span>
      <ChevronRight size={16} aria-hidden="true" />
    </button>
    <div className="settings-detail" id={id} hidden={!open}>{children}</div>
  </div>;
}
