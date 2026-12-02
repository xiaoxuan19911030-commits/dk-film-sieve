import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { moviesApi } from '../../api/movies';
import { formatBytes, formatDuration } from '../../lib/format';
import { IconClose, IconPlay, IconRefresh } from '../Icons';

interface VideoPreviewModalProps {
  open: boolean;
  movieId: number | null;
  filename: string;
  size?: number;
  duration?: number | null;
  onClose: () => void;
}

const JUMP_PERCENTS = [0.05, 0.25, 0.5, 0.75];

export function VideoPreviewModal({
  open,
  movieId,
  filename,
  size,
  duration,
  onClose,
}: VideoPreviewModalProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [transcode, setTranscode] = useState(false);
  const [startSec, setStartSec] = useState(0);
  const [playError, setPlayError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setTranscode(false);
    setStartSec(0);
    setPlayError(null);
  }, [open, movieId]);

  useEffect(() => {
    if (!open) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }
    };
    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      document.body.style.overflow = prevOverflow;
      document.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [open, onClose]);

  if (!open || movieId === null) return null;

  const src = moviesApi.videoUrl(movieId, { transcode, start: transcode ? startSec : undefined });

  const jumpTo = (ratio: number) => {
    const total = duration && duration > 0 ? duration : videoRef.current?.duration ?? 0;
    const target = Math.max(0, Math.floor(total * ratio));
    if (transcode) {
      setStartSec(target);
      setPlayError(null);
      return;
    }
    const el = videoRef.current;
    if (el && Number.isFinite(target)) {
      try {
        el.currentTime = target;
        void el.play();
      } catch {
        // 忽略未就绪时的 seek 异常
      }
    }
  };

  return createPortal(
    <div
      className="video-modal"
      role="dialog"
      aria-modal="true"
      aria-label={`原片预览：${filename}`}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="video-modal__panel">
        <header className="video-modal__header">
          <div className="video-modal__title-wrap">
            <IconPlay size={16} />
            <strong className="video-modal__title" title={filename}>
              {filename}
            </strong>
            <span className="video-modal__meta">
              {duration ? formatDuration(duration) : '—'}
              {size ? ` · ${formatBytes(size)}` : ''}
            </span>
          </div>
          <div className="video-modal__actions">
            <button
              type="button"
              className={`btn btn--sm ${transcode ? 'btn--primary' : 'btn--ghost'}`}
              onClick={() => {
                setPlayError(null);
                setTranscode((prev) => !prev);
              }}
              title="浏览器无法直接解码 MKV/AVI/TS/WMV 等格式时，可切换为兼容转码流放"
            >
              <IconRefresh size={13} />
              {transcode ? '已开启兼容转码' : '无法播放？切兼容转码'}
            </button>
            <button
              type="button"
              className="icon-btn icon-btn--on-dark"
              onClick={onClose}
              aria-label="关闭原片预览"
            >
              <IconClose size={19} />
            </button>
          </div>
        </header>

        <div className="video-modal__stage">
          <video
            key={src}
            ref={videoRef}
            className="video-modal__player"
            src={src}
            controls
            autoPlay
            playsInline
            preload="metadata"
            onError={() => {
              if (!transcode) {
                setPlayError('浏览器原生播放器不支持此视频编码，请点击切换「兼容转码」播放。');
              } else {
                setPlayError('转码流读取失败，请确认源文件正常或容器内 FFmpeg 可用。');
              }
            }}
          />
          {playError ? (
            <div className="video-modal__error">
              <p>{playError}</p>
              {!transcode ? (
                <button
                  type="button"
                  className="btn btn--primary btn--sm"
                  onClick={() => {
                    setPlayError(null);
                    setTranscode(true);
                  }}
                >
                  立即使用兼容转码播放
                </button>
              ) : null}
            </div>
          ) : null}
        </div>

        <footer className="video-modal__footer">
          <div className="video-modal__jumps">
            <span className="muted">快速跳转：</span>
            {JUMP_PERCENTS.map((ratio) => (
              <button
                key={ratio}
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={() => jumpTo(ratio)}
              >
                {Math.round(ratio * 100)}%
              </button>
            ))}
          </div>
          <span className="video-modal__hint">按 Esc 关闭预览 · 关闭即停止串流</span>
        </footer>
      </div>
    </div>,
    document.body,
  );
}
