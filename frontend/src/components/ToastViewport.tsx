import { IconCheck, IconClose, IconInfo, IconWarning } from './Icons';
import type { ToastItem } from '../context/ToastContext';

interface ToastViewportProps {
  items: ToastItem[];
  onDismiss: (id: number) => void;
}

const ICONS = {
  success: IconCheck,
  error: IconWarning,
  info: IconInfo,
} as const;

export function ToastViewport({ items, onDismiss }: ToastViewportProps) {
  if (items.length === 0) return null;
  return (
    <div className="toast-viewport" role="status" aria-live="polite" aria-atomic="false">
      {items.map((item) => {
        const Icon = ICONS[item.kind];
        return (
          <div key={item.id} className={`toast toast--${item.kind}`}>
            <span className="toast__icon">
              <Icon size={18} />
            </span>
            <span className="toast__message">{item.message}</span>
            <button
              type="button"
              className="toast__close"
              onClick={() => onDismiss(item.id)}
              aria-label="关闭提示"
            >
              <IconClose size={15} />
            </button>
          </div>
        );
      })}
    </div>
  );
}
