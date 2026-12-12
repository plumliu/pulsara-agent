import {
  CalendarClock,
  Blocks,
  Brain,
  MessageSquare,
  Settings,
} from 'lucide-react';
import type { AppView } from '../lib/pulsara-types';
import { BrandMark } from './brand-mark';

const navigation = [
  { id: 'workbench' as const, label: '会话', icon: MessageSquare },
  { id: 'capabilities' as const, label: '能力', icon: Blocks },
  { id: 'memory' as const, label: '记忆', icon: Brain },
  { id: 'scheduled' as const, label: '定时任务', icon: CalendarClock },
];

interface ActivityRailProps {
  activeView: AppView;
  onNavigate: (view: AppView) => void;
}

export function ActivityRail({ activeView, onNavigate }: ActivityRailProps) {
  return (
    <nav className="activity-rail" aria-label="主要功能">
      <button className="rail-logo" onClick={() => onNavigate('workbench')} aria-label="返回 Pulsara 会话">
        <BrandMark compact /><strong>Pulsara</strong>
      </button>

      <div className="rail-nav">
        {navigation.map(({ id, label, icon: Icon }) => (
          <button
            className={`rail-button${activeView === id ? ' is-active' : ''}`}
            key={id}
            onClick={() => onNavigate(id)}
            aria-label={label}
            aria-current={activeView === id ? 'page' : undefined}
            title={label}
          >
            <Icon size={18} strokeWidth={1.75} /><span>{label}</span>
          </button>
        ))}
      </div>

      <div className="rail-nav rail-nav--bottom">
        <button
          className={`rail-button${activeView === 'settings' ? ' is-active' : ''}`}
          onClick={() => onNavigate('settings')}
          aria-label="设置"
          aria-current={activeView === 'settings' ? 'page' : undefined}
          title="设置"
        >
          <Settings size={18} strokeWidth={1.75} /><span>设置</span>
        </button>
      </div>
    </nav>
  );
}
