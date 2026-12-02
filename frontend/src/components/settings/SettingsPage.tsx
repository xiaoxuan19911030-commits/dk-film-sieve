import { useCallback, useEffect, useState } from 'react';
import { useAuth } from '../../context/AuthContext';
import { useSettings } from '../../context/SettingsContext';
import { useStats } from '../../context/StatsContext';
import { formatBytes, formatClock, formatCount } from '../../lib/format';
import { ErrorState } from '../common/ErrorState';
import { Spinner } from '../common/Spinner';
import {
  IconDatabase,
  IconFolder,
  IconImage,
  IconInfo,
  IconRefresh,
  IconScan,
  IconWarning,
} from '../Icons';
import { CacheSection } from './CacheSection';
import { DirectoriesSection } from './DirectoriesSection';
import { ScanSection } from './ScanSection';
import { ScreenshotSection } from './ScreenshotSection';
import { SettingsCard } from './SettingsCard';

type SettingsTab = 'directories' | 'screenshots' | 'scan' | 'cache' | 'overview';

const TAB_STORAGE_KEY = 'dk-settings-tab';
const VALID_TABS: SettingsTab[] = ['directories', 'screenshots', 'scan', 'cache', 'overview'];

function readInitialTab(): SettingsTab {
  try {
    const saved = window.sessionStorage.getItem(TAB_STORAGE_KEY) as SettingsTab | null;
    if (saved && VALID_TABS.includes(saved)) return saved;
  } catch {
    // 忽略无痕模式限制
  }
  return 'directories';
}

export function SettingsPage() {
  const { desktopMode } = useAuth();
  const { settings, loading, error, saving, lastSavedAt, refresh, update } = useSettings();
  const { stats, refresh: refreshStats } = useStats();
  const [refreshing, setRefreshing] = useState(false);
  const [activeTab, setActiveTab] = useState<SettingsTab>(readInitialTab);

  const selectTab = (tab: SettingsTab) => {
    setActiveTab(tab);
    try {
      window.sessionStorage.setItem(TAB_STORAGE_KEY, tab);
    } catch {
      // 忽略
    }
  };

  const refreshAll = useCallback(async () => {
    setRefreshing(true);
    try {
      await Promise.all([refresh(), Promise.resolve(refreshStats())]);
    } finally {
      setRefreshing(false);
    }
  }, [refresh, refreshStats]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  const handleDirectoryChanged = useCallback(() => {
    refreshStats();
  }, [refreshStats]);

  const hw = settings?.hardware ?? stats?.hardware;
  const cacheSizeLabel = stats?.cache ? formatBytes(stats.cache.bytes) : null;
  const scanRunning = Boolean(stats?.scan?.running);
  const ffmpegBroken = Boolean(stats && !stats.ffmpeg_ok);

  const navItems: Array<{
    id: SettingsTab;
    label: string;
    subtitle: string;
    icon: typeof IconFolder;
    badge?: string | null;
    badgeTone?: 'ok' | 'warn' | 'accent';
  }> = [
    {
      id: 'directories',
      label: '媒体目录',
      subtitle: '目录管理与排除规则',
      icon: IconFolder,
    },
    {
      id: 'screenshots',
      label: '显示与截图',
      subtitle: '尺寸、数量、画质与并发',
      icon: IconImage,
    },
    {
      id: 'scan',
      label: '扫描设置',
      subtitle: '手动扫描与定时计划',
      icon: IconScan,
      badge: scanRunning ? '扫描中' : null,
      badgeTone: 'accent',
    },
    {
      id: 'cache',
      label: '缓存与存储',
      subtitle: '保存目录与容量上限',
      icon: IconDatabase,
      badge: cacheSizeLabel,
    },
    {
      id: 'overview',
      label: '系统与概况',
      subtitle: '统计、截图队列与硬件',
      icon: IconInfo,
      badge: ffmpegBroken ? '异常' : null,
      badgeTone: 'warn',
    },
  ];

  return (
    <div className="page page--settings">
      <div className="page-intro">
        <div>
          <h2>系统设置</h2>
          <p>按分类管理媒体目录、显示与截图策略、自动扫描、缓存保存位置与运行概况。修改后自动保存。</p>
        </div>
        <div className="settings-status">
          {saving ? (
            <span className="muted">
              <Spinner size={13} /> 保存中…
            </span>
          ) : lastSavedAt ? (
            <span className="muted">已保存 {formatClock(lastSavedAt)}</span>
          ) : null}
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={() => void refreshAll()}
            disabled={refreshing}
          >
            {refreshing ? <Spinner size={13} /> : <IconRefresh size={14} />}
            刷新设置
          </button>
        </div>
      </div>

      {ffmpegBroken ? (
        <div className="notice notice--warn" role="alert">
          <IconWarning size={18} />
          <div>
            <strong>FFmpeg 不可用</strong>
            <p>
              后端检测不到可用的 FFmpeg，截图与转码预览功能将无法工作。请检查{desktopMode ? '内置 bin/ 目录或系统 PATH' : '容器内'}是否安装了 FFmpeg 并重新启动服务。
            </p>
          </div>
        </div>
      ) : null}

      {loading && !settings ? (
        <div className="settings-loading">
          <Spinner size={20} /> 正在读取设置…
        </div>
      ) : !settings ? (
        <ErrorState
          title="设置读取失败"
          message={error ?? '没有获取到设置数据'}
          onRetry={() => void refreshAll()}
        />
      ) : (
        <>
          {error ? (
            <ErrorState title="设置同步失败" message={error} onRetry={() => void refreshAll()} compact />
          ) : null}

          <div className="settings-shell">
            <nav className="settings-nav" aria-label="设置分类">
              {navItems.map((item) => {
                const Icon = item.icon;
                const active = activeTab === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`settings-nav__item${active ? ' is-active' : ''}`}
                    aria-current={active ? 'page' : undefined}
                    onClick={() => selectTab(item.id)}
                  >
                    <span className="settings-nav__icon">
                      <Icon size={17} />
                    </span>
                    <span className="settings-nav__text">
                      <span className="settings-nav__title">{item.label}</span>
                      <span className="settings-nav__sub">{item.subtitle}</span>
                    </span>
                    {item.badge ? (
                      <span
                        className={`settings-nav__badge${
                          item.badgeTone ? ` settings-nav__badge--${item.badgeTone}` : ''
                        }`}
                      >
                        {item.badge}
                      </span>
                    ) : null}
                  </button>
                );
              })}
            </nav>

            <div className="settings-content">
              {activeTab === 'directories' ? (
                <DirectoriesSection
                  settings={settings}
                  onUpdateSettings={update}
                  onChanged={handleDirectoryChanged}
                />
              ) : activeTab === 'screenshots' ? (
                <ScreenshotSection settings={settings} onUpdate={update} />
              ) : activeTab === 'scan' ? (
                <ScanSection settings={settings} onUpdate={update} />
              ) : activeTab === 'cache' ? (
                <CacheSection settings={settings} onUpdate={update} />
              ) : (
                <SettingsCard
                  title="系统与媒体库概况"
                  description="查看影片分类数量、后台截图队列、硬件并发上限与当前运行环境。"
                  icon={<IconInfo size={18} />}
                  actions={
                    <button
                      type="button"
                      className="icon-btn"
                      onClick={() => void refreshAll()}
                      aria-label="刷新运行概况"
                      title="刷新运行概况"
                    >
                      {refreshing ? <Spinner size={16} /> : <IconRefresh size={16} />}
                    </button>
                  }
                >
                  {stats ? (
                    <div className="overview-stack">
                      <div className="overview-grid">
                        <div className="overview-stat">
                          <span>影片总数</span>
                          <b>{formatCount(stats.counts.total)} 部</b>
                        </div>
                        <div className="overview-stat">
                          <span>未分类</span>
                          <b>{formatCount(stats.counts.unclassified)} 部</b>
                        </div>
                        <div className="overview-stat">
                          <span>保留</span>
                          <b className="tone--ok">{formatCount(stats.counts.keep)} 部</b>
                        </div>
                        <div className="overview-stat">
                          <span>不保留</span>
                          <b className="tone--danger">{formatCount(stats.counts.trash)} 部</b>
                        </div>
                      </div>

                      <div className="settings-subsection">
                        <h4>后台截图队列</h4>
                        <div className="overview-grid">
                          <div className="overview-stat">
                            <span>已完成</span>
                            <b className="tone--ok">{formatCount(stats.screenshots.ready)}</b>
                          </div>
                          <div className="overview-stat">
                            <span>生成中</span>
                            <b>{formatCount(stats.screenshots.running + stats.screenshots.partial)}</b>
                          </div>
                          <div className="overview-stat">
                            <span>待生成</span>
                            <b>{formatCount(stats.screenshots.pending)}</b>
                          </div>
                          <div className="overview-stat">
                            <span>生成失败</span>
                            <b className={stats.screenshots.failed > 0 ? 'tone--danger' : ''}>
                              {formatCount(stats.screenshots.failed)}
                            </b>
                          </div>
                        </div>
                      </div>

                      <div className="settings-subsection">
                        <h4>运行环境与硬件</h4>
                        <div className="overview-kv-list">
                          <div className="overview-kv">
                            <span>运行模式</span>
                            <b>{desktopMode ? 'Windows 桌面独立版（系统托盘后台常驻）' : 'Docker / 网页服务端'}</b>
                          </div>
                          <div className="overview-kv">
                            <span>应用版本</span>
                            <b>v{stats.version}</b>
                          </div>
                          <div className="overview-kv">
                            <span>FFmpeg 状态</span>
                            <b className={stats.ffmpeg_ok ? 'tone--ok' : 'tone--danger'}>
                              {stats.ffmpeg_ok ? '正常可用' : '不可用'}
                            </b>
                          </div>
                          {hw ? (
                            <>
                              <div className="overview-kv">
                                <span>计算资源</span>
                                <b>
                                  {hw.effective_cpus} 核 CPU
                                  {hw.memory_gb !== null ? ` · ${hw.memory_gb} GB 内存` : ''}
                                  {hw.gpu_hint ? ` · ${hw.gpu_hint}` : ''}
                                </b>
                              </div>
                              <div className="overview-kv">
                                <span>截图并发与格式</span>
                                <b>
                                  当前 {settings.screenshot_concurrency} / 上限 {hw.max_concurrency} ·{' '}
                                  {hw.webp_supported === false ? 'JPEG 兼容模式' : '原片分辨率 WebP'}
                                </b>
                              </div>
                            </>
                          ) : null}
                          {stats.scan?.running ? (
                            <div className="overview-kv">
                              <span>当前后台扫描</span>
                              <b>
                                已扫描 {formatCount(stats.scan.scanned ?? 0)} 个文件
                                {stats.scan.current_path ? `（${stats.scan.current_path}）` : ''}
                              </b>
                            </div>
                          ) : null}
                        </div>
                      </div>
                    </div>
                  ) : (
                    <p className="muted">
                      <Spinner size={14} /> 正在读取系统概况…
                    </p>
                  )}
                </SettingsCard>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
