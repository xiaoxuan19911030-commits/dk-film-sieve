import { IconRefresh, IconWarning } from '../Icons';

interface ErrorStateProps {
  title?: string;
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
  compact?: boolean;
}

export function ErrorState({
  title = '操作失败',
  message,
  onRetry,
  retryLabel = '重试',
  compact = false,
}: ErrorStateProps) {
  return (
    <div className={`state-card state-card--error${compact ? ' state-card--compact' : ''}`} role="alert">
      <span className="state-card__icon">
        <IconWarning size={compact ? 18 : 26} />
      </span>
      <div className="state-card__body">
        <h3>{title}</h3>
        <p>{message}</p>
      </div>
      {onRetry ? (
        <button type="button" className="btn btn--ghost" onClick={onRetry}>
          <IconRefresh size={16} />
          {retryLabel}
        </button>
      ) : null}
    </div>
  );
}
