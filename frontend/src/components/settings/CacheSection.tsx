import { useCallback, useEffect, useState } from 'react';
import { errorMessage } from '../../api/client';
import { cacheApi } from '../../api/settings';
import { useAuth } from '../../context/AuthContext';
import { useStats } from '../../context/StatsContext';
import { useToast } from '../../context/ToastContext';
import {
  hasExplorerOpener,
  hasNativeFolderPicker,
  openFolderInExplorer,
  pickNativeFolder,
} from '../../lib/desktop';
import { formatBytes, formatCount, percent } from '../../lib/format';
import type { AppSettings, CacheInfo, SettingsPatch } from '../../types/api';
import { ConfirmDialog } from '../common/ConfirmDialog';
import { ErrorState } from '../common/ErrorState';
import { Spinner } from '../common/Spinner';
import { IconDatabase, IconFolder, IconRefresh, IconTrash } from '../Icons';
import { SettingsCard } from './SettingsCard';

interface CacheSectionProps {
  settings: AppSettings;
  onUpdate: (patch: SettingsPatch, options?: { debounceMs?: number; key?: string }) => void;
}

export function CacheSection({ settings, onUpdate }: CacheSectionProps) {
  const { desktopMode } = useAuth();
  const toast = useToast();
  const { refresh: refreshStats } = useStats();
  const [info, setInfo] = useState<CacheInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<'cleanup' | 'clear' | 'dir' | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const [limitInput, setLimitInput] = useState(String(settings.cache_limit_gb));
  const [editingDir, setEditingDir] = useState(false);
  const [dirInput, setDirInput] = useState('');
  const [pendingDir, setPendingDir] = useState<{ path: string; isReset: boolean } | null>(null);
  const [migrateShots, setMigrateShots] = useState(true);
  const [dirError, setDirError] = useState<string | null>(null);

  useEffect(() => {
    setLimitInput(String(settings.cache_limit_gb));
  }, [settings.cache_limit_gb]);

  const loadInfo = useCallback(async () => {
    setLoading(true);
    try {
      const response = await cacheApi.info();
      setInfo(response);
      setError(null);
    } catch (err) {
      setError(errorMessage(err, '读取缓存信息失败'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadInfo();
  }, [loadInfo]);

  const runCleanup = async () => {
    if (busy) return;
    setBusy('cleanup');
    try {
      const result = await cacheApi.cleanup();
      toast.success(
        `清理完成：删除 ${formatCount(result.deleted_images)} 张截图（${formatCount(result.deleted_movies)} 部影片）`,
      );
      await loadInfo();
      refreshStats();
    } catch (err) {
      toast.error(`缓存清理失败：${errorMessage(err)}`);
    } finally {
      setBusy(null);
    }
  };

  const runClearAll = async () => {
    if (busy) return;
    setBusy('clear');
    try {
      const result = await cacheApi.clearAll();
      toast.success(
        `已清空截图缓存：删除 ${formatCount(result.deleted_images)} 张截图（${formatCount(result.deleted_movies)} 部影片）`,
      );
      setConfirmClear(false);
      await loadInfo();
      refreshStats();
    } catch (err) {
      toast.error(`清空缓存失败：${errorMessage(err)}`);
    } finally {
      setBusy(null);
    }
  };

  const handlePickCacheDir = async () => {
    if (busy) return;
    if (hasNativeFolderPicker()) {
      try {
        const picked = await pickNativeFolder();
        if (!picked) return;
        setDirError(null);
        setMigrateShots(true);
        setPendingDir({ path: picked, isReset: false });
      } catch (err) {
        toast.error(errorMessage(err, '打开系统文件夹选择窗口失败'));
      }
      return;
    }
    setDirInput(info?.screenshot_dir ?? '');
    setEditingDir((prev) => !prev);
  };

  const handleManualDirSubmit = () => {
    const cleaned = dirInput.trim();
    if (!cleaned) {
      toast.error('请填写截图保存目录绝对路径');
      return;
    }
    setDirError(null);
    setMigrateShots(true);
    setPendingDir({ path: cleaned, isReset: false });
  };

  const confirmChangeDir = async () => {
    if (!pendingDir || busy) return;
    setBusy('dir');
    setDirError(null);
    try {
      const result = await cacheApi.setScreenshotDir(
        pendingDir.isReset ? '' : pendingDir.path,
        migrateShots,
      );
      if (result.unchanged) {
        toast.info('当前已在使用该目录');
      } else if (migrateShots && result.migrated_images > 0) {
        toast.success(
          `截图保存目录已切换，已迁移 ${formatCount(result.migrated_images)} 张截图（${formatCount(result.migrated_movies)} 部影片）`,
        );
      } else {
        toast.success(`截图保存目录已更新：${result.screenshot_dir}`);
      }
      setPendingDir(null);
      setEditingDir(false);
      await loadInfo();
      refreshStats();
    } catch (err) {
      setDirError(errorMessage(err, '修改截图保存目录失败'));
    } finally {
      setBusy(null);
    }
  };

  const usage = info && info.limit_bytes > 0 ? percent(info.bytes, info.limit_bytes) : 0;
  const hasLimit = info !== null && info.limit_bytes > 0;
  const nativePicker = hasNativeFolderPicker();
  const canOpenExplorer = hasExplorerOpener();

  return (
    <SettingsCard
      title="截图缓存与保存目录"
      description="截图缓存只包含由本应用生成的预览图，不影响源影片文件；桌面端可随时把缓存改存到其他磁盘。"
      icon={<IconDatabase size={18} />}
      actions={
        <button
          type="button"
          className="icon-btn"
          onClick={() => void loadInfo()}
          aria-label="刷新缓存信息"
          title="刷新缓存信息"
        >
          {loading ? <Spinner size={16} /> : <IconRefresh size={16} />}
        </button>
      }
    >
      {error && !info ? (
        <ErrorState title="缓存信息读取失败" message={error} onRetry={() => void loadInfo()} compact />
      ) : info ? (
        <>
          <div className="cache-stats">
            <div className="cache-stat">
              <span className="cache-stat__label">截图图片</span>
              <span className="cache-stat__value">{formatCount(info.images)} 张</span>
            </div>
            <div className="cache-stat">
              <span className="cache-stat__label">缓存影片</span>
              <span className="cache-stat__value">{formatCount(info.movies)} 部</span>
            </div>
            <div className="cache-stat">
              <span className="cache-stat__label">已用空间</span>
              <span className="cache-stat__value">{formatBytes(info.bytes)}</span>
            </div>
            <div className="cache-stat">
              <span className="cache-stat__label">容量上限</span>
              <span className="cache-stat__value">
                {hasLimit ? formatBytes(info.limit_bytes) : '不限制'}
              </span>
            </div>
          </div>
          {hasLimit ? (
            <div className="cache-usage">
              <div className="progress-track" aria-hidden="true">
                <div
                  className={`progress-fill${usage >= 90 ? ' progress-fill--warn' : ''}`}
                  style={{ width: `${usage}%` }}
                />
              </div>
              <span className="muted">已使用 {usage}%</span>
            </div>
          ) : null}

          <div className="cache-dir-box">
            <div className="cache-dir-box__head">
              <div className="cache-dir-box__title">
                <span>截图保存目录</span>
                <span className={`badge ${info.is_custom_dir ? 'tone tone--ok' : 'badge--muted'}`}>
                  {info.is_custom_dir ? '自定义目录' : '默认目录'}
                </span>
              </div>
              <div className="cache-dir-box__actions">
                {desktopMode || nativePicker ? (
                  <button
                    type="button"
                    className="btn btn--primary btn--sm"
                    onClick={() => void handlePickCacheDir()}
                    disabled={busy !== null}
                  >
                    <IconFolder size={13} />
                    {nativePicker ? '修改保存目录' : editingDir ? '收起修改' : '修改目录'}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    onClick={() => {
                      setDirInput(info.screenshot_dir ?? '');
                      setEditingDir((prev) => !prev);
                    }}
                    disabled={busy !== null}
                  >
                    <IconFolder size={13} />
                    {editingDir ? '收起' : '修改子目录'}
                  </button>
                )}
                {canOpenExplorer && info.screenshot_dir ? (
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    onClick={() => void openFolderInExplorer(info.screenshot_dir ?? '')}
                    disabled={busy !== null}
                  >
                    打开目录
                  </button>
                ) : null}
                {info.is_custom_dir ? (
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    onClick={() => {
                      setDirError(null);
                      setMigrateShots(true);
                      setPendingDir({
                        path: info.default_screenshot_dir ?? '',
                        isReset: true,
                      });
                    }}
                    disabled={busy !== null}
                  >
                    恢复默认目录
                  </button>
                ) : null}
              </div>
            </div>
            {info.screenshot_dir ? (
              <code className="cache-dir-box__path" title={info.screenshot_dir}>
                {info.screenshot_dir}
              </code>
            ) : null}
            {!desktopMode ? (
              <p className="field-hint">
                容器模式下可将数据目录映射到宿主机大容量磁盘，或在数据目录内指定子目录。
              </p>
            ) : null}
            {editingDir ? (
              <div className="cache-dir-manual">
                <input
                  type="text"
                  className="text-input"
                  value={dirInput}
                  onChange={(event) => setDirInput(event.target.value)}
                  placeholder={desktopMode ? '例如 D:\\DK截图缓存' : '/data/screenshots_fast'}
                  aria-label="截图保存目录路径"
                />
                <button
                  type="button"
                  className="btn btn--primary btn--sm"
                  onClick={handleManualDirSubmit}
                  disabled={busy !== null}
                >
                  应用
                </button>
              </div>
            ) : null}
          </div>
        </>
      ) : (
        <p className="muted">
          <Spinner size={14} /> 正在读取缓存信息…
        </p>
      )}

      <div className="setting-row">
        <div className="setting-row__label">
          <span>缓存容量上限（GB）</span>
          <p className="field-hint">0 表示不限制。超出上限时后台按最久未查看优先清理截图。</p>
        </div>
        <div className="setting-row__control">
          <input
            type="number"
            className="number-input"
            min={0}
            max={10000}
            step={1}
            value={limitInput}
            onChange={(event) => {
              const raw = event.target.value;
              setLimitInput(raw);
              const parsed = Number(raw);
              if (Number.isInteger(parsed) && parsed >= 0 && parsed <= 10000) {
                onUpdate({ cache_limit_gb: parsed }, { key: 'cache_limit_gb', debounceMs: 600 });
              }
            }}
            aria-label="缓存容量上限 GB"
          />
        </div>
      </div>

      <div className="cache-actions">
        <button
          type="button"
          className="btn btn--ghost"
          onClick={() => void runCleanup()}
          disabled={busy !== null}
        >
          {busy === 'cleanup' ? <Spinner size={14} /> : <IconRefresh size={14} />}
          按上限立即清理
        </button>
        <button
          type="button"
          className="btn btn--danger-outline"
          onClick={() => setConfirmClear(true)}
          disabled={busy !== null || !info || info.images === 0}
        >
          {busy === 'clear' ? <Spinner size={14} /> : <IconTrash size={14} />}
          清空全部截图缓存
        </button>
        <span className="muted">清空后，影片截图会在下次查看时重新生成；分类数据不受影响。</span>
      </div>

      <ConfirmDialog
        open={confirmClear}
        title="清空截图缓存"
        danger
        busy={busy === 'clear'}
        confirmLabel="确认清空"
        onCancel={() => {
          if (busy === 'clear') return;
          setConfirmClear(false);
        }}
        onConfirm={() => void runClearAll()}
        warning="清空会删除所有已生成的截图缓存，但不会删除源影片。之后查看影片时会重新生成截图。"
      >
        <p>确定要清空全部截图缓存吗？</p>
      </ConfirmDialog>

      <ConfirmDialog
        open={pendingDir !== null}
        title={pendingDir?.isReset ? '恢复默认截图目录' : '更改截图保存目录'}
        busy={busy === 'dir'}
        error={dirError}
        confirmLabel={migrateShots ? '确认迁移并切换' : '确认切换'}
        onCancel={() => {
          if (busy === 'dir') return;
          setPendingDir(null);
          setDirError(null);
        }}
        onConfirm={() => void confirmChangeDir()}
        warning="切换时会短暂暂停后台截图队列，完成后自动恢复；源影片文件不会被修改。"
      >
        <div className="cache-dir-confirm">
          <p className="muted">
            当前目录：<code className="inline-code">{info?.screenshot_dir ?? '—'}</code>
          </p>
          <p className="muted">
            目标目录：<code className="inline-code">{pendingDir?.path || info?.default_screenshot_dir || '默认目录'}</code>
          </p>
          <label className="cache-dir-migrate">
            <input
              type="checkbox"
              className="checkbox"
              checked={migrateShots}
              onChange={(event) => setMigrateShots(event.target.checked)}
              disabled={busy === 'dir'}
            />
            <span>迁移已有截图到新目录（共 {formatCount(info?.images ?? 0)} 张，避免重新生成）</span>
          </label>
        </div>
      </ConfirmDialog>
    </SettingsCard>
  );
}
