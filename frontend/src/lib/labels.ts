import type { Category, DeleteJobStatus, ScreenshotStatus } from '../types/api';

export const CATEGORY_LABELS: Record<Category, string> = {
  unclassified: '未分类',
  keep: '保留',
  trash: '不保留',
};

export const SCREENSHOT_STATUS_LABELS: Record<ScreenshotStatus, string> = {
  pending: '排队中',
  running: '生成中',
  partial: '部分完成',
  ready: '已就绪',
  failed: '生成失败',
};

export const SCREENSHOT_STATUS_TONE: Record<ScreenshotStatus, string> = {
  pending: 'tone--muted',
  running: 'tone--info',
  partial: 'tone--warn',
  ready: 'tone--ok',
  failed: 'tone--danger',
};

export const DELETE_STATUS_LABELS: Record<DeleteJobStatus, string> = {
  queued: '等待执行',
  running: '删除中',
  completed: '已完成',
  partial: '部分失败',
  failed: '删除失败',
};

export const DELETE_STATUS_TONE: Record<DeleteJobStatus, string> = {
  queued: 'tone--muted',
  running: 'tone--info',
  completed: 'tone--ok',
  partial: 'tone--warn',
  failed: 'tone--danger',
};

export function isScreenshotInProgress(status: ScreenshotStatus): boolean {
  return status === 'pending' || status === 'running' || status === 'partial';
}

export function isDeleteJobActive(status: DeleteJobStatus): boolean {
  return status === 'queued' || status === 'running';
}
