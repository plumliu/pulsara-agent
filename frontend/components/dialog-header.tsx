import { X } from 'lucide-react';
import type { ReactNode, Ref } from 'react';

export function DialogHeader({ id, title, closeLabel, busy, onClose, closeRef, children }: {
  id?: string; title: string; closeLabel?: string; busy: boolean; onClose: () => void; closeRef?: Ref<HTMLButtonElement>; children?: ReactNode;
}) {
  return <header className="dialog-header">
    <h2 id={id}>{title}</h2>
    {children}
    <button ref={closeRef} type="button" className="dialog-close" aria-label={closeLabel ?? `关闭${title}`} disabled={busy} onClick={onClose}>
      <X size={18} aria-hidden="true" />
    </button>
  </header>;
}
