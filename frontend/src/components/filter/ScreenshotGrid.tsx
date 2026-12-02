import { useState } from 'react';
import { IconImage, IconSpinner, IconZoom } from '../Icons';
import type { Screenshot, ScreenshotStatus } from '../../types/api';
import { isScreenshotInProgress } from '../../lib/labels';

interface ScreenshotGridProps {
  screenshots: Screenshot[];
  expected: number;
  status: ScreenshotStatus;
  loading: boolean;
  onOpen: (index: number) => void;
}

function ScreenshotTile({
  shot,
  position,
  onOpen,
}: {
  shot: Screenshot;
  position: number;
  onOpen: (index: number) => void;
}) {
  const [broken, setBroken] = useState(false);
  return (
    <button
      type="button"
      className={`shot-tile${broken ? ' shot-tile--broken' : ''}`}
      onClick={() => onOpen(position)}
      aria-label={`放大查看第 ${position + 1} 张截图`}
    >
      {broken ? (
        <span className="shot-tile__broken">
          <IconImage size={24} />
          <span>截图加载失败</span>
        </span>
      ) : (
        <img
          src={shot.url}
          alt={`第 ${position + 1} 张截图`}
          loading="lazy"
          draggable={false}
          onError={() => setBroken(true)}
        />
      )}
      <span className="shot-tile__index">{position + 1}</span>
      <span className="shot-tile__zoom" aria-hidden="true">
        <IconZoom size={16} />
      </span>
    </button>
  );
}

export function ScreenshotGrid({ screenshots, expected, status, loading, onOpen }: ScreenshotGridProps) {
  const inProgress = isScreenshotInProgress(status);
  const baseExpected = expected > 0 ? expected : 9;
  let placeholderCount = 0;
  if (inProgress || loading) {
    placeholderCount = Math.max(0, baseExpected - screenshots.length);
  } else if (status === 'failed') {
    placeholderCount = Math.max(0, Math.min(baseExpected, 6) - screenshots.length);
  }
  placeholderCount = Math.min(placeholderCount, 60);

  const totalTiles = screenshots.length + placeholderCount;

  if (totalTiles === 0) {
    return (
      <div className="screenshots-empty">
        <IconImage size={34} />
        <p>{status === 'failed' ? '截图生成失败，仍可直接分类该影片' : '暂无截图'}</p>
      </div>
    );
  }

  return (
    <div className="screenshot-grid">
      {screenshots.map((shot, position) => (
        <ScreenshotTile key={`${shot.index}-${shot.url}`} shot={shot} position={position} onOpen={onOpen} />
      ))}
      {Array.from({ length: placeholderCount }, (_, offset) => (
        <div
          key={`placeholder-${offset}`}
          className={`shot-tile shot-tile--placeholder${status === 'failed' ? ' shot-tile--placeholder-failed' : ''}`}
          aria-hidden="true"
        >
          {inProgress || loading ? <IconSpinner size={20} /> : null}
          <span className="shot-tile__placeholder-text">
            {status === 'failed' ? '生成失败' : loading ? '读取中' : '生成中'}
          </span>
        </div>
      ))}
    </div>
  );
}
