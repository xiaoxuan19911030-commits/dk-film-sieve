import type { ReactNode } from 'react';
import { IconWarning } from '../Icons';
import { ErrorState } from './ErrorState';
import { Modal } from './Modal';
import { Spinner } from './Spinner';

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  children: ReactNode;
  warning?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  busy?: boolean;
  error?: string | null;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmDialog({
  open,
  title,
  children,
  warning,
  confirmLabel = '确认',
  cancelLabel = '取消',
  danger = false,
  busy = false,
  error = null,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  return (
    <Modal
      open={open}
      title={title}
      onClose={onCancel}
      busy={busy}
      width="sm"
      footer={
        <>
          <button type="button" className="btn btn--ghost" onClick={onCancel} disabled={busy}>
            {cancelLabel}
          </button>
          <button
            type="button"
            className={`btn ${danger ? 'btn--danger' : 'btn--primary'}`}
            onClick={onConfirm}
            disabled={busy}
          >
            {busy ? <Spinner size={15} /> : null}
            {confirmLabel}
          </button>
        </>
      }
    >
      <div className="confirm-content">
        <div className="confirm-content__text">{children}</div>
        {warning ? (
          <div className="confirm-warning" role="alert">
            <IconWarning size={18} />
            <div>{warning}</div>
          </div>
        ) : null}
        {error ? <ErrorState title="操作未完成" message={error} compact /> : null}
      </div>
    </Modal>
  );
}
