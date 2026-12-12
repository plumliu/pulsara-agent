import type { ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';

export type InteractionTone = 'blue' | 'amber' | 'red';

export function InteractionCardHeader({icon: Icon, title, tone = 'blue', subtitle, scope, children}: {
  icon: LucideIcon;
  title: string;
  tone?: InteractionTone;
  subtitle?: string;
  scope?: string;
  children?: ReactNode;
}) {
  return <header className="interaction-card__header" data-tone={tone}>
    <span className="interaction-card__icon" aria-hidden="true"><Icon size={18} strokeWidth={1.8} /></span>
    <div className="interaction-card__heading"><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div>
    {scope && <span className="dialog-badge">{scope}</span>}
    {children}
  </header>;
}
