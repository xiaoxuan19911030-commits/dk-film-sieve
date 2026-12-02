import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { SCREENSHOT_STATUS_LABELS, isScreenshotInProgress } from '../../lib/labels';
import type { Screenshot, ScreenshotStatus } from '../../types/api';
import { Spinner } from '../common/Spinner';
import {
  IconChevronLeft,
  IconChevronRight,
  IconClose,
  IconImage,
  IconPlay,
  IconRefresh,
  IconSpinner,
} from '../Icons';

interface LightboxProps {
  open: boolean;
  title: string;
  images: Screenshot[];
  index: number;
  status: ScreenshotStatus;
  error: string | null;
  loading?: boolean;
  retrying?: boolean;
  onIndexChange: (index: number) => void;
  onClose: () => void;
  onRetry?: () => void;
  onPreviewVideo?: () => void;
}

export function Lightbox({
  open,
  title,
  images,
  index,
  status,
  error,
  loading = false,
  retrying = false,
  onIndexChange,
  onClose,
  onRetry,
  onPreviewVideo,
}: LightboxProps) {
  const [brokenUrl, setBrokenUrl] = useState<string | null>(null);

  useEffect(() => {
    setBrokenUrl(null);
  }, [index, open]);

  useEffect(() => {
    if (!open) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        onClose();
        return;
      }
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        event.stopPropagation();
        if (images.length > 0) onIndexChange(Math.max(0, index - 1));
      } else if (event.key === 'ArrowRight') {
        event.preventDefault();
        event.stopPropagation();
        if (images.length > 0) onIndexChange(Math.min(images.length - 1, index + 1));
      }
    };
    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [open, images.length, index, onClose, onIndexChange]);

  if (!open) return null;

  const safeIndex = images.length > 0 ? Math.min(Math.max(index, 0), images.length - 1) : 0;
  const image = images[safeIndex] ?? null;
  const canPrev = safeIndex > 0;
  const canNext = safeIndex < images.length - 1;

  return createPortal(
    <div
      className="lightbox"
      role="dialog"
      aria-modal="true"
      aria-label={`截图预览：${title}`}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <header className="lightbox__header">
        <div className="lightbox__title" title={title}>
          {title}
        </div>
        <div className="lightbox__meta">
          <span className="lightbox__hint">← / → 切图 · Esc 关闭</span>
          {onPreviewVideo ? (
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              onClick={() => {
                onClose();
                onPreviewVideo();
              }}
            >
              <IconPlay size={13} />
              预览原片
            </button>
          ) : null}
          {images.length > 0 ? (
            <span className="lightbox__counter">
              {safeIndex + 1} / {images.length}
            </span>
          ) : null}
          <span
            className={`badge tone ${status === 'failed' ? 'tone--danger' : isScreenshotInProgress(status) ? 'tone--info' : 'tone--ok'}`}
          >
            {SCREENSHOT_STATUS_LABELS[status]}
          </span>
          <button
            type="button"
            className="icon-btn icon-btn--on-dark"
            onClick={onClose}
            aria-label="关闭截图预览"
          >
            <IconClose size={20} />
          </button>
        </div>
      </header>

      <div className="lightbox__stage">
        {images.length > 0 ? (
          <>
            <button
              type="button"
              className="lightbox__nav lightbox__nav--prev"
              onClick={() => canPrev && onIndexChange(safeIndex - 1)}
              disabled={!canPrev}
              aria-label="上一张截图"
            >
              <IconChevronLeft size={26} />
            </button>
            <div className="lightbox__image-wrap">
              {image && brokenUrl !== image.url ? (
                <img
                  src={image.url}
                  alt={`截图 ${safeIndex + 1}`}
                  className="lightbox__image"
                  draggable={false}
                  onError={() => setBrokenUrl(image.url)}
                />
              ) : image ? (
                <div className="lightbox__placeholder">
                  <IconImage size={40} />
                  <p>截图加载失败，可能尚未生成完成</p>
                  {onRetry ? (
                    <button type="button" className="btn btn--ghost" onClick={onRetry} disabled={retrying}>
                      {retrying ? <Spinner size={15} /> : <IconRefresh size={15} />}
                      重新生成截图
                    </button>
                  ) : null}
                </div>
              ) : null}
            </div>
            <button
              type="button"
              className="lightbox__nav lightbox__nav--next"
              onClick={() => canNext && onIndexChange(safeIndex + 1)}
              disabled={!canNext}
              aria-label="下一张截图"
            >
              <IconChevronRight size={26} />
            </button>
          </>
        ) : (
          <div className="lightbox__empty">
            {isScreenshotInProgress(status) || loading ? (
              <>
                <IconSpinner size={30} />
                <p>{loading ? '正在读取截图…' : '截图正在后台生成，完成后会自动显示'}</p>
              </>
            ) : (
              <>
                <IconImage size={40} />
                <p>{status === 'failed' ? error || '截图生成失败' : '暂无截图'}</p>
                {onRetry ? (
                  <button type="button" className="btn btn--ghost" onClick={onRetry} disabled={retrying}>
                    {retrying ? <Spinner size={15} /> : <IconRefresh size={15} />}
                    重新生成截图
                  </button>
                ) : null}
              </>
            )}
          </div>
        )}
      </div>

      {images.length > 1 ? (
        <footer className="lightbox__thumbs">
          {images.map((item, itemIndex) => (
            <button
              key={`${item.index}-${item.url}`}
              type="button"
              className={`lightbox__thumb${itemIndex === safeIndex ? ' is-active' : ''}`}
              onClick={() => onIndexChange(itemIndex)}
              aria-label={`查看第 ${itemIndex + 1} 张截图`}
            >
              <img src={item.url} alt="" loading="lazy" draggable={false} />
            </button>
          ))}
        </footer>
      ) : null}
    </div>,
    document.body,
  );
}
