import type { ReactNode } from 'react';
import { IconFilm } from '../Icons';

interface EmptyStateProps {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
  icon?: ReactNode;
  compact?: boolean;
}

export function EmptyState({ title, description, actions, icon, compact = false }: EmptyStateProps) {
  return (
    <div className={`state-card state-card--empty${compact ? ' state-card--compact' : ''}`}>
      <span className="state-card__icon state-card__icon--muted">{icon ?? <IconFilm size={compact ? 20 : 30} />}</span>
      <div className="state-card__body">
        <h3>{title}</h3>
        {description ? <p>{description}</p> : null}
      </div>
      {actions ? <div className="state-card__actions">{actions}</div> : null}
    </div>
  );
}
