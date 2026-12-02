import type { ReactNode } from 'react';

interface SettingsCardProps {
  title: string;
  description?: ReactNode;
  icon?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}

export function SettingsCard({ title, description, icon, actions, children, className }: SettingsCardProps) {
  return (
    <section className={`settings-card${className ? ` ${className}` : ''}`}>
      <header className="settings-card__header">
        <div className="settings-card__heading">
          {icon ? <span className="settings-card__icon">{icon}</span> : null}
          <div>
            <h3>{title}</h3>
            {description ? <p>{description}</p> : null}
          </div>
        </div>
        {actions ? <div className="settings-card__actions">{actions}</div> : null}
      </header>
      <div className="settings-card__body">{children}</div>
    </section>
  );
}
