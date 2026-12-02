import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { errorMessage } from '../../api/client';
import { directoriesApi } from '../../api/directories';
import { moviesApi } from '../../api/movies';
import { scanApi } from '../../api/scan';
import { settingsApi } from '../../api/settings';
import { DEFAULT_QUEUE_FILTERS, useFilterQueue } from '../../context/FilterQueueContext';
import { DEFAULT_DISPLAY_SIZE, useSettings } from '../../context/SettingsContext';
import { useStats } from '../../context/StatsContext';
import { useToast } from '../../context/ToastContext';
import { useAuth } from '../../context/AuthContext';
import type { AppRoute } from '../../hooks/useHashRoute';
import { useMovieScreenshots } from '../../hooks/useMovieScreenshots';
import { folderBasename, hasNativeFolderPicker, pickNativeFolders } from '../../lib/desktop';
import { formatBytes, formatDuration } from '../../lib/format';
import {
  SCREENSHOT_STATUS_LABELS,
  SCREENSHOT_STATUS_TONE,
  isScreenshotInProgress,
} from '../../lib/labels';
import type {
  Category,
  DirectoryItem,
  FilterCategory,
  FolderMoviesResponse,
  MovieSummary,
  ScreenshotFilter,
  SortOption,
} from '../../types/api';
import { ConfirmDialog } from '../common/ConfirmDialog';
import { EmptyState } from '../common/EmptyState';
import { ErrorState } from '../common/ErrorState';
import { ShortcutHelpModal } from '../common/ShortcutHelpModal';
import { Spinner } from '../common/Spinner';
import {
  IconClose,
  IconFolder,
  IconKeep,
  IconMinus,
  IconPlay,
  IconPlus,
  IconRefresh,
  IconSearch,
  IconSettings,
  IconTrash,
  IconWarning,
} from '../Icons';
import { ActionDock } from './ActionDock';
import { Lightbox } from './Lightbox';
import { ScreenshotGrid } from './ScreenshotGrid';
import { VideoPreviewModal } from './VideoPreviewModal';
import { DirectoryBrowserModal, type PickedDirectoryInput } from '../settings/DirectoryBrowserModal';

interface FilterPageProps {
  category: FilterCategory;
  onNavigate: (route: AppRoute) => void;
}

const KEY_ACTIONS: Record<string, Category> = {
  '1': 'keep',
  '2': 'trash',
  '3': 'unclassified',
};

/** 同时兼容主键盘数字和小键盘；小键盘关闭 NumLock 时用 code 判定。 */
function actionForKeyboardEvent(event: KeyboardEvent): Category | null {
  const numpadActions: Record<string, Category> = {
    Numpad1: 'keep',
    Numpad2: 'trash',
    Numpad3: 'unclassified',
  };
  return numpadActions[event.code] ?? KEY_ACTIONS[event.key] ?? null;
}

const SORT_LABELS: { value: SortOption; label: string }[] = [
  { value: 'ready_first', label: '已完成优先' },
  { value: 'size_desc', label: '体积大 → 小' },
  { value: 'size_asc', label: '体积小 → 大' },
  { value: 'duration_desc', label: '时长长 → 短' },
  { value: 'duration_asc', label: '时长短 → 长' },
  { value: 'folder_asc', label: '按文件夹顺序' },
  { value: 'newest', label: '最新文件优先' },
];

/** 同文件夹面板里点击任意影片，可查看它的全部截图或直接播原片。 */
function FolderMovieLightbox({
  movie,
  onClose,
  onPreviewVideo,
}: {
  movie: { id: number; filename: string; index: number };
  onClose: () => void;
  onPreviewVideo: () => void;
}) {
  const { state, retry } = useMovieScreenshots(movie.id, null);
  const [index, setIndex] = useState(movie.index);
  useEffect(() => {
    setIndex(movie.index);
  }, [movie.id, movie.index]);
  return (
    <Lightbox
      open
      title={movie.filename}
      images={state.screenshots}
      index={Math.min(index, Math.max(0, state.screenshots.length - 1))}
      status={state.status}
      error={state.error}
      loading={state.loading}
      retrying={state.retrying}
      onIndexChange={setIndex}
      onClose={onClose}
      onRetry={retry}
      onPreviewVideo={onPreviewVideo}
    />
  );
}

const CATEGORY_LABELS: Record<Category, string> = {
  unclassified: '未分类',
  keep: '保留',
  trash: '不保留',
};

/** 瀑布流里的单部影片：显示全部截图，并允许一键预览原片或右侧大按钮保留。 */
function FolderMovieSection({
  movie,
  isCurrent,
  keep,
  keepBusy,
  onToggleKeep,
  onOpenShot,
  onPreviewVideo,
}: {
  movie: MovieSummary;
  isCurrent: boolean;
  keep: boolean;
  keepBusy: boolean;
  onToggleKeep: () => void;
  onOpenShot: (index: number) => void;
  onPreviewVideo: () => void;
}) {
  const { state } = useMovieScreenshots(movie.id, null);
  const shots = state.screenshots;
  return (
    <section className={`folder-movie-block${isCurrent ? ' is-current' : ''}`}>
      <header className="folder-movie-head">
        <div className="folder-movie-title">
          {isCurrent ? <span className="folder-movie-current">当前</span> : null}
          <strong className="folder-movie-name" title={movie.filename}>
            {movie.filename}
          </strong>
          <span className="folder-movie-meta">
            {CATEGORY_LABELS[movie.category]} · {shots.length}/{movie.screenshot_expected} 张 ·{' '}
            {formatDuration(movie.duration)} · {formatBytes(movie.size)}
          </span>
        </div>
        <button
          type="button"
          className="btn btn--ghost btn--sm"
          onClick={onPreviewVideo}
          title="预览该影片原片"
        >
          <IconPlay size={12} />
          预览
        </button>
      </header>
      <div className="folder-movie-body">
        {shots.length > 0 ? (
          <div className="folder-waterfall">
            {shots.map((shot, index) => (
              <button
                key={shot.index}
                type="button"
                className="folder-waterfall__shot"
                title={`查看第 ${index + 1} 张`}
                onClick={() => onOpenShot(index)}
              >
                <img src={shot.url} alt="" loading="lazy" />
              </button>
            ))}
          </div>
        ) : (
          <div className="folder-movie-empty">
            {state.loading || state.status === 'pending' || state.status === 'running'
              ? '截图生成中…'
              : state.status === 'failed'
                ? state.error || '截图生成失败'
                : '暂无截图，打开时自动生成'}
          </div>
        )}
        <button
          type="button"
          className={`folder-movie-keep${keep ? ' is-kept' : ''}`}
          onClick={onToggleKeep}
          disabled={keepBusy}
          aria-pressed={keep}
          title={keep ? '点击取消保留，改回未分类' : '点击勾选为保留'}
        >
          <IconKeep size={22} />
          <b>{keepBusy ? '保存中…' : keep ? '已选保留' : '勾选保留'}</b>
          <small>{keep ? '点击可取消' : '不选则标不保留'}</small>
        </button>
      </div>
    </section>
  );
}

export function FilterPage({ category, onNavigate }: FilterPageProps) {
  const {
    session,
    current,
    counts,
    actions,
    filters,
    inFlightCount,
    canUndo,
    lastUndoLabel,
    undoBusy,
  } = useFilterQueue();
  const { settings, refresh: refreshSettings, update: updateSettings } = useSettings();
  const { stats, refresh: refreshStats } = useStats();
  const { desktopMode } = useAuth();
  const toast = useToast();
  const { activate, classify, next, previous, refresh, setFilters, undo, pushFolderUndo } =
    actions;

  const [lightboxIndex, setLightboxIndex] = useState<number | null>(null);
  const [directories, setDirectories] = useState<DirectoryItem[]>([]);
  const [dirBrowserOpen, setDirBrowserOpen] = useState(false);
  const [dirBatchBusy, setDirBatchBusy] = useState(false);
  const [startingWork, setStartingWork] = useState(false);
  const [searchInput, setSearchInput] = useState(filters.q);
  const [shortcutHelpOpen, setShortcutHelpOpen] = useState(false);
  const [videoPreview, setVideoPreview] = useState<{
    id: number;
    filename: string;
    size?: number;
    duration?: number | null;
  } | null>(null);

  const [folderMode, setFolderMode] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem('dk-folder-mode') === '1';
    } catch {
      return false;
    }
  });
  const [folderData, setFolderData] = useState<FolderMoviesResponse | null>(null);
  const [folderLoading, setFolderLoading] = useState(false);
  const [folderError, setFolderError] = useState<string | null>(null);
  const [folderRefreshToken, setFolderRefreshToken] = useState(0);
  const [folderVisibleCount, setFolderVisibleCount] = useState(12);
  const [keepIds, setKeepIds] = useState<Set<number>>(new Set());
  const [keepSavingIds, setKeepSavingIds] = useState<Set<number>>(new Set());
  const [folderConfirmOpen, setFolderConfirmOpen] = useState(false);
  const [folderBatchBusy, setFolderBatchBusy] = useState(false);
  const [folderBatchError, setFolderBatchError] = useState<string | null>(null);
  const [folderKeepAllBusy, setFolderKeepAllBusy] = useState(false);
  const [folderPreview, setFolderPreview] = useState<{
    id: number;
    filename: string;
    index: number;
    size?: number;
    duration?: number | null;
  } | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const modalBlockingRef = useRef(false);

  const displaySize = settings?.display_size ?? DEFAULT_DISPLAY_SIZE;

  const adjustDisplaySize = useCallback(
    (delta: number) => {
      const nextSize = Math.max(160, Math.min(720, Math.round((displaySize + delta) / 10) * 10));
      if (nextSize === displaySize) return;
      updateSettings({ display_size: nextSize }, { key: 'display_size', debounceMs: 350 });
    },
    [displaySize, updateSettings],
  );

  const handleQuickPickDirectories = useCallback(
    async (picked: PickedDirectoryInput[], autoScan: boolean) => {
      if (picked.length === 0 || dirBatchBusy) return;
      setDirBatchBusy(true);
      try {
        const resp = await directoriesApi.createBatch(picked, autoScan);
        if (resp.created.length > 0) {
          toast.success(
            resp.scan_started
              ? `已添加 ${resp.created.length} 个目录并开始扫描`
              : `已添加 ${resp.created.length} 个目录；确认全部设置后点击「开始扫描并生成截图」即可开始`,
          );
          setDirBrowserOpen(false);
          const listed = await directoriesApi.list();
          setDirectories(listed.items);
          void refreshStats();
          refresh();
        } else {
          toast.info(resp.skipped[0]?.reason || '没有新增目录');
        }
      } catch (err) {
        toast.error(errorMessage(err, '批量添加目录失败'));
      } finally {
        setDirBatchBusy(false);
      }
    },
    [dirBatchBusy, refresh, refreshStats, toast],
  );

  useEffect(() => {
    setSearchInput(filters.q);
  }, [filters.q]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const trimmed = searchInput.trim();
      if (trimmed !== filters.q) {
        setFilters({ q: trimmed });
      }
    }, 320);
    return () => window.clearTimeout(timer);
  }, [searchInput, filters.q, setFilters]);

  useEffect(() => {
    let cancelled = false;
    directoriesApi
      .list()
      .then((response) => {
        if (!cancelled) setDirectories(response.items);
      })
      .catch(() => {
        // 目录列表只用于筛选下拉；失败时仍可使用“全部媒体库”继续浏览。
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!folderMode || !current) {
      setFolderData(null);
      setFolderError(null);
      return;
    }
    let cancelled = false;
    setFolderLoading(true);
    setFolderError(null);
    moviesApi
      .folder(current.id)
      .then((response) => {
        if (cancelled) return;
        setFolderData(response);
        setFolderVisibleCount(12);
        setKeepIds(
          new Set(
            response.items
              .filter((item) => item.category === 'keep')
              .map((item) => item.id),
          ),
        );
      })
      .catch((error: unknown) => {
        if (!cancelled) setFolderError(errorMessage(error, '读取同文件夹影片失败'));
      })
      .finally(() => {
        if (!cancelled) setFolderLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [folderMode, current, folderRefreshToken]);

  const toggleFolderMode = useCallback(() => {
    setFolderMode((prev) => {
      const nextMode = !prev;
      try {
        window.localStorage.setItem('dk-folder-mode', nextMode ? '1' : '0');
      } catch {
        // 无痕模式下忽略
      }
      setFolderConfirmOpen(false);
      setFolderData(null);
      setFolderVisibleCount(12);
      setKeepIds(new Set());
      if (!nextMode) refresh();
      return nextMode;
    });
  }, [refresh]);

  const folderItems = useMemo(() => folderData?.items ?? [], [folderData?.items]);
  const folderDisplayItems = current
    ? [
        ...folderItems.filter((item) => item.id === current.id),
        ...folderItems.filter((item) => item.id !== current.id),
      ]
    : folderItems;
  const validKeepIds = new Set(
    [...keepIds].filter((id) => folderItems.some((item) => item.id === id)),
  );
  const folderBatchCount = Math.max(0, folderItems.length - validKeepIds.size);
  const folderAllKept = folderItems.length > 0 && folderBatchCount === 0;

  /** 一键把当前文件夹内所有影片保存为保留。 */
  const keepAllFolder = useCallback(async () => {
    if (
      !current ||
      !folderData ||
      folderKeepAllBusy ||
      folderBatchBusy ||
      folderAllKept
    ) {
      return;
    }
    setFolderKeepAllBusy(true);
    try {
      const result = await moviesApi.classifyFolder(current.id, [], 'keep');
      if (result.previous && result.previous.length > 0) {
        pushFolderUndo(`整文件夹全选保留（${result.affected} 部）`, result.previous);
      }
      setKeepIds(new Set(folderItems.map((item) => item.id)));
      setFolderData((prev) =>
        prev
          ? {
              ...prev,
              items: prev.items.map((item) => ({ ...item, category: 'keep' })),
            }
          : prev,
      );
      toast.success(`已把本文件夹 ${result.affected} 部全部标记为保留`);
      refreshStats();
      refresh();
    } catch (error) {
      toast.error(errorMessage(error, '全选保留失败'));
    } finally {
      setFolderKeepAllBusy(false);
    }
  }, [
    current,
    folderAllKept,
    folderBatchBusy,
    folderData,
    folderItems,
    folderKeepAllBusy,
    pushFolderUndo,
    refresh,
    refreshStats,
    toast,
  ]);

  const handleClassify = useCallback(
    (target: Category) => {
      if (folderMode && target === 'trash') {
        if (!current) return;
        if (!folderData) {
          toast.info('正在读取同文件夹影片，请稍候');
          return;
        }
        if (folderBatchCount === 0) {
          toast.info('本文件夹影片已全部保留，没有可标为不保留的影片');
          return;
        }
        setFolderBatchError(null);
        setFolderConfirmOpen(true);
        return;
      }
      if (folderMode && target === 'keep') {
        void keepAllFolder();
        return;
      }
      classify(target);
    },
    [classify, current, folderBatchCount, folderData, folderMode, keepAllFolder, toast],
  );

  const toggleKeepId = (movieId: number) => {
    const movie = folderItems.find((item) => item.id === movieId);
    if (!movie || keepSavingIds.has(movieId)) return;
    const nextKeep = !validKeepIds.has(movieId);
    setKeepIds((prev) => {
      const nextSet = new Set(prev);
      if (nextKeep) nextSet.add(movieId);
      else nextSet.delete(movieId);
      return nextSet;
    });
    setFolderData((prev) =>
      prev
        ? {
            ...prev,
            items: prev.items.map((item) =>
              item.id === movieId
                ? { ...item, category: nextKeep ? 'keep' : 'unclassified' }
                : item,
            ),
          }
        : prev,
    );
    setKeepSavingIds((prev) => new Set(prev).add(movieId));
    void moviesApi
      .setCategory(movieId, nextKeep ? 'keep' : 'unclassified')
      .then(() => {
        toast.success(
          nextKeep ? `已保留：${movie.filename}` : `已取消保留：${movie.filename}`,
        );
        refreshStats();
      })
      .catch((error: unknown) => {
        setKeepIds((prev) => {
          const nextSet = new Set(prev);
          if (nextKeep) nextSet.delete(movieId);
          else nextSet.add(movieId);
          return nextSet;
        });
        setFolderData((prev) =>
          prev
            ? {
                ...prev,
                items: prev.items.map((item) =>
                  item.id === movieId ? { ...item, category: movie.category } : item,
                ),
              }
            : prev,
        );
        toast.error(errorMessage(error, '保存保留状态失败'));
      })
      .finally(() => {
        setKeepSavingIds((prev) => {
          const nextSet = new Set(prev);
          nextSet.delete(movieId);
          return nextSet;
        });
      });
  };

  const runFolderBatch = async () => {
    if (!current || !folderData || folderBatchBusy) return;
    setFolderBatchBusy(true);
    setFolderBatchError(null);
    try {
      const result = await moviesApi.classifyFolder(current.id, [...validKeepIds]);
      if (result.previous && result.previous.length > 0) {
        pushFolderUndo(`整文件夹批量分类（${result.affected} 部）`, result.previous);
      }
      toast.success(
        `整文件夹已处理 ${result.affected} 部：保留 ${result.kept} 部，不保留 ${
          result.affected - result.kept
        } 部`,
      );
      setFolderConfirmOpen(false);
      setKeepIds(new Set());
      setFolderData(null);
      refreshStats();
      refresh();
    } catch (error) {
      setFolderBatchError(errorMessage(error, '整文件夹分类失败'));
    } finally {
      setFolderBatchBusy(false);
    }
  };

  const seed = current
    ? {
        screenshots: current.screenshots ?? [],
        status: current.screenshot_status,
        error: current.screenshot_error,
        expected: current.screenshot_expected,
        generated: current.screenshot_count,
      }
    : null;
  const { state: shotState, retry: retryScreenshots, reload: reloadScreenshots } =
    useMovieScreenshots(current?.id ?? null, seed);

  const lightboxOpen = lightboxIndex !== null;
  modalBlockingRef.current =
    lightboxOpen ||
    folderPreview !== null ||
    folderConfirmOpen ||
    videoPreview !== null ||
    shortcutHelpOpen;

  useEffect(() => {
    activate(category);
  }, [activate, category]);

  useEffect(() => {
    setLightboxIndex(null);
    setFolderPreview(null);
    setVideoPreview(null);
  }, [current?.id]);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: 0, behavior: 'auto' });
  }, [current?.id]);

  // 全局快捷键：1/2/3 分类，Z/Ctrl+Z 撤回，←/→ 上下部，P/Space 预览，[/] 调图大小，F 文件夹批量。
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || modalBlockingRef.current) return;
      if (document.querySelector('[role="dialog"]')) return;
      const target = event.target as HTMLElement | null;
      if (target) {
        const tag = target.tagName.toLowerCase();
        if (tag === 'input' || tag === 'textarea' || tag === 'select' || target.isContentEditable) {
          return;
        }
      }

      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
        if (event.key.toLowerCase() === 'z') {
          event.preventDefault();
          void undo();
        }
        return;
      }

      if (event.ctrlKey || event.metaKey || event.altKey) return;

      const lower = event.key.toLowerCase();
      if (lower === 'z') {
        event.preventDefault();
        void undo();
        return;
      }
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        previous();
        return;
      }
      if (event.key === 'ArrowRight') {
        event.preventDefault();
        next();
        return;
      }
      if (lower === 'p' || event.key === ' ') {
        if (current) {
          event.preventDefault();
          setVideoPreview({
            id: current.id,
            filename: current.filename,
            size: current.size,
            duration: current.duration,
          });
        }
        return;
      }
      if (lower === 'f') {
        event.preventDefault();
        toggleFolderMode();
        return;
      }
      if (event.key === '[' || event.key === '-') {
        event.preventDefault();
        adjustDisplaySize(-40);
        return;
      }
      if (event.key === ']' || event.key === '=' || event.key === '+') {
        event.preventDefault();
        adjustDisplaySize(40);
        return;
      }

      const action = actionForKeyboardEvent(event);
      if (action) {
        event.preventDefault();
        handleClassify(action);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [adjustDisplaySize, current, handleClassify, next, previous, toggleFolderMode, undo]);

  // 预加载当前与后续影片截图，减少切换时的等待。
  const prefetchCount = Math.max(1, Math.min(12, settings?.prefetch_count ?? 4));
  const sessionItems = session.items;
  const sessionIndex = session.index;
  useEffect(() => {
    const urls = new Set<string>();
    const images: HTMLImageElement[] = [];
    const preload = (url: string | null | undefined) => {
      if (!url || urls.has(url)) return;
      urls.add(url);
      const image = new Image();
      image.decoding = 'async';
      image.src = url;
      images.push(image);
    };
    for (const shot of shotState.screenshots) preload(shot.url);
    for (let offset = 0; offset < prefetchCount; offset += 1) {
      const movie = sessionItems[sessionIndex + offset];
      if (!movie) break;
      for (const shot of movie.screenshots ?? []) preload(shot.url);
    }
    return () => {
      for (const image of images) image.src = '';
    };
  }, [sessionItems, sessionIndex, shotState.screenshots, prefetchCount]);

  const hasActiveFilters =
    filters.directory_id !== null ||
    filters.screenshot_filter !== DEFAULT_QUEUE_FILTERS.screenshot_filter ||
    filters.sort !== DEFAULT_QUEUE_FILTERS.sort ||
    filters.q !== '';

  const resetFilters = () => {
    setSearchInput('');
    setFilters({ ...DEFAULT_QUEUE_FILTERS });
  };

  const statusLabel = SCREENSHOT_STATUS_LABELS[shotState.status];
  const statusTone = SCREENSHOT_STATUS_TONE[shotState.status];
  const shotBusy = isScreenshotInProgress(shotState.status) || shotState.loading;

  const filterBar = (
    <div className="filter-toolbar" aria-label="筛选与显示控制">
      <div className="filter-toolbar__left">
        <select
          className="select-input select-input--compact"
          aria-label="选择媒体库"
          value={filters.directory_id ?? ''}
          onChange={(event) =>
            setFilters({
              directory_id: event.target.value ? Number(event.target.value) : null,
            })
          }
        >
          <option value="">全部媒体库</option>
          {directories.map((directory) => (
            <option key={directory.id} value={directory.id}>
              {directory.name}（{directory.file_count}）
            </option>
          ))}
        </select>

        <select
          className="select-input select-input--compact"
          aria-label="截图状态筛选"
          value={filters.screenshot_filter}
          onChange={(event) =>
            setFilters({ screenshot_filter: event.target.value as ScreenshotFilter })
          }
        >
          <option value="all">全部截图状态</option>
          <option value="ready">已完成截图</option>
          <option value="incomplete">截图未完成</option>
          <option value="failed">截图失败</option>
        </select>

        <select
          className="select-input select-input--compact"
          aria-label="排序方式"
          value={filters.sort}
          onChange={(event) => setFilters({ sort: event.target.value as SortOption })}
        >
          {SORT_LABELS.map((item) => (
            <option key={item.value} value={item.value}>
              {item.label}
            </option>
          ))}
        </select>

        <div className="filter-search">
          <IconSearch size={13} />
          <input
            type="search"
            className="filter-search__input"
            placeholder="搜片名或路径…"
            value={searchInput}
            onChange={(event) => setSearchInput(event.target.value)}
            aria-label="搜索片名或路径"
          />
          {searchInput ? (
            <button
              type="button"
              className="icon-btn icon-btn--xs"
              onClick={() => {
                setSearchInput('');
                setFilters({ q: '' });
              }}
              aria-label="清除搜索"
            >
              <IconClose size={12} />
            </button>
          ) : null}
        </div>

        {hasActiveFilters ? (
          <button type="button" className="btn btn--ghost btn--sm" onClick={resetFilters}>
            重置
          </button>
        ) : null}
      </div>

      <div className="filter-toolbar__right">
        {current && !folderMode ? (
          <div className="filter-movie-meta">
            <span className={`badge tone ${statusTone}`}>{statusLabel}</span>
            {shotState.expected > 0 ? (
              <span className="shot-count">
                {shotState.screenshots.length}/{shotState.expected} 张
              </span>
            ) : null}
            {shotBusy ? (
              <span className="shot-busy">
                <Spinner size={11} />
                生成中
              </span>
            ) : null}
            <span className="shot-meta">
              {formatDuration(current.duration)} · {formatBytes(current.size)}
            </span>
            {shotState.status === 'failed' ? (
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={retryScreenshots}
                disabled={shotState.retrying}
              >
                {shotState.retrying ? <Spinner size={12} /> : <IconRefresh size={12} />}
                重试
              </button>
            ) : null}
            {shotState.pollError ? (
              <button type="button" className="btn btn--ghost btn--sm" onClick={reloadScreenshots}>
                <IconRefresh size={12} />
                重读
              </button>
            ) : null}
          </div>
        ) : null}

        <div className="density-control" title="调整筛选页展示墙截图大小（快捷键 [ / ]）">
          <button
            type="button"
            className="icon-btn icon-btn--xs"
            onClick={() => adjustDisplaySize(-40)}
            disabled={displaySize <= 160}
            aria-label="缩小截图"
          >
            <IconMinus size={13} />
          </button>
          <input
            type="range"
            className="density-slider"
            min={160}
            max={720}
            step={20}
            value={displaySize}
            onChange={(event) =>
              updateSettings(
                { display_size: Number(event.target.value) },
                { key: 'display_size', debounceMs: 350 },
              )
            }
            aria-label="展示墙截图大小"
          />
          <button
            type="button"
            className="icon-btn icon-btn--xs"
            onClick={() => adjustDisplaySize(40)}
            disabled={displaySize >= 720}
            aria-label="放大截图"
          >
            <IconPlus size={13} />
          </button>
          <span className="density-value">{displaySize}px</span>
        </div>

        {current ? (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={() =>
              setVideoPreview({
                id: current.id,
                filename: current.filename,
                size: current.size,
                duration: current.duration,
              })
            }
            title="弹窗在线预览原片（快捷键 P 或 空格）"
          >
            <IconPlay size={13} />
            预览原片
          </button>
        ) : null}

        <button
          type="button"
          className={`btn btn--ghost btn--sm folder-mode-toggle${folderMode ? ' is-active' : ''}`}
          aria-pressed={folderMode}
          onClick={toggleFolderMode}
          title="同文件夹批量筛选（快捷键 F）"
        >
          <IconFolder size={14} />
          <span>同文件夹批量筛选</span>
          {folderMode ? <span className="folder-mode-toggle__pill">进行中</span> : null}
        </button>
      </div>
    </div>
  );

  const categoryLabel = category === 'keep' ? '保留' : '未分类';
  const allCounts = counts ?? stats?.counts ?? null;
  const totalTracks = allCounts?.total ?? null;
  const directoriesCount = stats?.directories_count ?? directories.length;
  const screenshotsPaused = Boolean(settings?.screenshots_paused ?? stats?.screenshots_paused);

  const handleStartWork = async (runScan: boolean) => {
    if (startingWork) return;
    setStartingWork(true);
    try {
      await settingsApi.patch({ screenshots_paused: false });
      await refreshSettings();
      if (runScan) {
        await scanApi.start('incremental');
        toast.success('已开始扫描媒体目录并在后台生成截图');
      } else {
        toast.success('已开始后台生成预览截图');
      }
      void refreshStats();
      refresh();
      reloadScreenshots();
    } catch (err) {
      toast.error(errorMessage(err, '启动扫描或截图失败'));
    } finally {
      setStartingWork(false);
    }
  };

  const initialLoading = session.loading && session.items.length === 0;
  const fatalError = session.error !== null && session.items.length === 0;
  const empty = session.loaded && session.items.length === 0 && !session.hasMore;
  const exhausted = session.loaded && session.items.length > 0 && current === null && !session.loading;

  const dock = (
    <ActionDock
      hasCurrent={current !== null}
      position={session.index + session.dropped}
      skippedCount={session.skippedCount}
      counts={allCounts}
      category={category}
      inFlightCount={inFlightCount}
      canPrev={session.index > 0}
      canNext={session.index < session.items.length || session.hasMore}
      canUndo={canUndo}
      undoBusy={undoBusy}
      lastUndoLabel={lastUndoLabel}
      folderMode={folderMode}
      folderTotal={folderItems.length}
      folderKeptCount={validKeepIds.size}
      folderRestCount={folderBatchCount}
      folderLoading={folderLoading}
      folderBusy={folderBatchBusy || folderKeepAllBusy || keepSavingIds.size > 0}
      onFolderKeepAll={() => void keepAllFolder()}
      onFolderTrashRest={() => handleClassify('trash')}
      onExitFolderMode={toggleFolderMode}
      onClassify={handleClassify}
      onUndo={() => void undo()}
      onPrev={previous}
      onNext={next}
      onOpenShortcuts={() => setShortcutHelpOpen(true)}
    />
  );

  if (initialLoading) {
    return (
      <div className="filter-page">
        {filterBar}
        <div className="filter-loading" aria-busy="true" aria-live="polite">
          <div className="screenshot-grid">
            {Array.from({ length: 6 }, (_, index) => (
              <div key={index} className="shot-tile shot-tile--placeholder">
                <Spinner size={18} />
              </div>
            ))}
          </div>
          <p className="filter-loading__text">
            <Spinner size={16} /> 正在加载筛选队列…
          </p>
        </div>
      </div>
    );
  }

  if (fatalError) {
    return (
      <div className="filter-page filter-page--center">
        <ErrorState
          title="筛选队列加载失败"
          message={session.error ?? '未知错误'}
          onRetry={refresh}
          retryLabel="重新加载"
        />
      </div>
    );
  }

  if (empty) {
    const isUnclassifiedEmpty = category === 'unclassified';
    const nothingInLibrary = totalTracks !== null && totalTracks === 0;
    return (
      <div className="filter-page filter-page--center">
        {filterBar}
        {nothingInLibrary ? (
          directoriesCount > 0 ? (
            <EmptyState
              title={
                stats?.scan?.running
                  ? '正在后台扫描媒体目录…'
                  : `已配置 ${directoriesCount} 个媒体目录，准备就绪`
              }
              description={
                stats?.scan?.running
                  ? '扫描完成后影片会自动加入列表；你也可以稍等片刻后点击「刷新」。'
                  : '可继续前往「设置」添加更多文件夹、排除子目录或更改截图保存盘符；全部设置妥当后，点击下方按钮开始扫描并生成截图。'
              }
              icon={<IconFolder size={30} />}
              actions={
                <>
                  {!stats?.scan?.running ? (
                    <button
                      type="button"
                      className="btn btn--primary"
                      disabled={startingWork}
                      onClick={() => void handleStartWork(true)}
                    >
                      {startingWork ? <Spinner size={16} /> : <IconPlay size={16} />}
                      开始扫描并生成截图
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className="btn btn--ghost"
                    onClick={() => onNavigate({ name: 'settings' })}
                  >
                    <IconSettings size={16} />
                    继续调整设置
                  </button>
                  <button type="button" className="btn btn--ghost" onClick={refresh}>
                    <IconRefresh size={16} />
                    刷新
                  </button>
                </>
              }
            />
          ) : (
            <>
              <EmptyState
                title="媒体库中还没有影片"
                description={
                  desktopMode
                    ? '先选择一个或多个本地影片文件夹；全部设置好后再点击「开始扫描并生成截图」。'
                    : '可以直接勾选已挂载的媒体目录一键导入，或前往设置页查看挂载与授权向导。'
                }
                icon={<IconFolder size={30} />}
                actions={
                  <>
                    {desktopMode && hasNativeFolderPicker() ? (
                      <button
                        type="button"
                        className="btn btn--primary"
                        disabled={dirBatchBusy}
                        onClick={() => {
                          void (async () => {
                            try {
                              const paths = await pickNativeFolders();
                              if (paths.length === 0) return;
                              await handleQuickPickDirectories(
                                paths.map((p) => ({ path: p, name: folderBasename(p) })),
                                false,
                              );
                            } catch (err) {
                              toast.error(errorMessage(err, '打开系统文件夹选择窗口失败'));
                            }
                          })();
                        }}
                      >
                        <IconPlus size={16} />
                        选择本地影片文件夹
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="btn btn--primary"
                        onClick={() => setDirBrowserOpen(true)}
                      >
                        <IconPlus size={16} />
                        一键添加媒体目录
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn btn--ghost"
                      onClick={() => onNavigate({ name: 'settings' })}
                    >
                      <IconSettings size={16} />
                      {desktopMode ? '设置' : '设置与授权向导'}
                    </button>
                    <button type="button" className="btn btn--ghost" onClick={refresh}>
                      <IconRefresh size={16} />
                      刷新
                    </button>
                  </>
                }
              />
              <DirectoryBrowserModal
                open={dirBrowserOpen}
                mode="pick"
                busy={dirBatchBusy}
                onClose={() => setDirBrowserOpen(false)}
                onPickDirectories={handleQuickPickDirectories}
                onOpenAuthGuide={
                  desktopMode
                    ? undefined
                    : () => {
                        setDirBrowserOpen(false);
                        onNavigate({ name: 'settings' });
                      }
                }
              />
            </>
          )
        ) : hasActiveFilters ? (
          <EmptyState
            title="当前筛选条件下没有影片"
            description="可以换一个媒体库、清除搜索词或切换截图状态。"
            actions={
              <>
                <button type="button" className="btn btn--primary" onClick={resetFilters}>
                  重置筛选
                </button>
                <button type="button" className="btn btn--ghost" onClick={refresh}>
                  <IconRefresh size={16} />
                  刷新队列
                </button>
              </>
            }
          />
        ) : isUnclassifiedEmpty && allCounts && allCounts.unclassified === 0 ? (
          <EmptyState
            title="所有影片都筛选完成 🎉"
            description={`共保留 ${allCounts.keep} 部，不保留 ${allCounts.trash} 部。可以随时回看或调整分类。`}
            actions={
              <>
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => onNavigate({ name: 'filter', category: 'keep' })}
                >
                  查看保留
                </button>
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => onNavigate({ name: 'trash' })}
                >
                  <IconTrash size={16} />
                  查看不保留
                </button>
                <button type="button" className="btn btn--ghost" onClick={refresh}>
                  <IconRefresh size={16} />
                  刷新
                </button>
              </>
            }
          />
        ) : (
          <EmptyState
            title={`暂无${categoryLabel}的影片`}
            description={
              isUnclassifiedEmpty
                ? '当前没有待筛选的影片。可以刷新队列，或去其他分类查看。'
                : '还没有被标记为保留的影片，先去未分类里挑一挑吧。'
            }
            icon={isUnclassifiedEmpty ? <IconKeep size={30} /> : undefined}
            actions={
              <>
                {isUnclassifiedEmpty ? (
                  <button
                    type="button"
                    className="btn btn--primary"
                    onClick={() => onNavigate({ name: 'filter', category: 'keep' })}
                  >
                    查看保留
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn btn--primary"
                    onClick={() => onNavigate({ name: 'filter', category: 'unclassified' })}
                  >
                    去筛选未分类
                  </button>
                )}
                <button type="button" className="btn btn--ghost" onClick={refresh}>
                  <IconRefresh size={16} />
                  刷新
                </button>
              </>
            }
          />
        )}
      </div>
    );
  }

  if (!current) {
    if (exhausted) {
      return (
        <div className="filter-page filter-page--center">
          {filterBar}
          <EmptyState
            title="本批队列已浏览完"
            description={
              session.hasMore
                ? '正在获取更多影片…'
                : '已浏览完本地队列中的影片。重新加载或撤回上一步可以继续操作。'
            }
            actions={
              <>
                {canUndo ? (
                  <button type="button" className="btn btn--ghost" onClick={() => void undo()}>
                    撤回上一步
                  </button>
                ) : null}
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={previous}
                  disabled={session.index === 0}
                >
                  上一部
                </button>
                <button type="button" className="btn btn--primary" onClick={refresh}>
                  <IconRefresh size={16} />
                  重新加载队列
                </button>
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => onNavigate({ name: 'trash' })}
                >
                  <IconTrash size={16} />
                  查看不保留
                </button>
              </>
            }
          />
        </div>
      );
    }
    return (
      <div className="filter-page">
        {filterBar}
        <div className="filter-loading" aria-busy="true" aria-live="polite">
          <div className="screenshot-grid">
            {Array.from({ length: 3 }, (_, index) => (
              <div key={index} className="shot-tile shot-tile--placeholder">
                <Spinner size={18} />
              </div>
            ))}
          </div>
          <p className="filter-loading__text">
            <Spinner size={16} /> 正在获取更多影片…
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className={`filter-page${folderMode ? ' filter-page--folder-mode' : ''}`}>
      {filterBar}
      {screenshotsPaused ? (
        <div className="paused-banner" role="status">
          <div className="paused-banner__text">
            <strong>后台截图已暂停（待开始）</strong>
            <span>请先确认设置中的媒体目录、截图数量和缓存保存盘符，准备就绪后点击右侧按钮开始。</span>
          </div>
          <div className="paused-banner__actions">
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              onClick={() => onNavigate({ name: 'settings' })}
            >
              <IconSettings size={13} />
              去设置
            </button>
            <button
              type="button"
              className="btn btn--primary btn--sm"
              disabled={startingWork}
              onClick={() => void handleStartWork(false)}
            >
              {startingWork ? <Spinner size={13} /> : <IconPlay size={13} />}
              开始生成截图
            </button>
          </div>
        </div>
      ) : null}
      {folderMode ? (
        <section className="folder-panel" aria-label="同文件夹批量筛选">
          <div className="folder-panel__head">
            <div className="folder-panel__title">
              <strong>同文件夹批量筛选</strong>
              <span>
                {folderData
                  ? `当前目录共 ${folderData.total} 部直属影片 · ${folderData.folder}`
                  : folderLoading
                    ? '正在读取同文件夹影片…'
                    : '—'}
              </span>
            </div>
            <div className="folder-panel__actions">
              {folderError ? (
                <span className="inline-error" title={folderError}>
                  <IconWarning size={13} />
                  {folderError}
                </span>
              ) : null}
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={() => setFolderRefreshToken((value) => value + 1)}
                disabled={folderLoading}
              >
                <IconRefresh size={13} />
                刷新本目录
              </button>
            </div>
          </div>
          <p className="folder-panel__hint">
            右侧「勾选保留」即时生效；请使用下方悬浮栏一键「全部保留」或把其余 <b>{folderBatchCount}</b> 部「其余标为不保留」（不立即删除源文件）。
          </p>
        </section>
      ) : null}

      {folderMode ? (
        <div className="folder-gallery-scroll" aria-label="同文件夹全部影片截图">
          {folderLoading && !folderData ? (
            <p className="folder-panel__loading">
              <Spinner size={15} /> 正在读取同文件夹影片…
            </p>
          ) : folderError && !folderData ? (
            <p className="folder-movie-empty">
              <IconWarning size={14} /> {folderError}
            </p>
          ) : folderItems.length === 0 ? (
            <p className="folder-movie-empty">本文件夹没有可显示的影片</p>
          ) : (
            <>
              {folderDisplayItems.slice(0, folderVisibleCount).map((movie) => (
                <FolderMovieSection
                  key={movie.id}
                  movie={movie}
                  isCurrent={movie.id === current.id}
                  keep={validKeepIds.has(movie.id)}
                  keepBusy={keepSavingIds.has(movie.id)}
                  onToggleKeep={() => toggleKeepId(movie.id)}
                  onOpenShot={(index) =>
                    setFolderPreview({
                      id: movie.id,
                      filename: movie.filename,
                      index,
                      size: movie.size,
                      duration: movie.duration,
                    })
                  }
                  onPreviewVideo={() =>
                    setVideoPreview({
                      id: movie.id,
                      filename: movie.filename,
                      size: movie.size,
                      duration: movie.duration,
                    })
                  }
                />
              ))}
              {folderDisplayItems.length > folderVisibleCount ? (
                <div className="folder-load-more">
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    onClick={() => setFolderVisibleCount((count) => count + 12)}
                  >
                    加载更多（还有 {folderDisplayItems.length - folderVisibleCount} 部）
                  </button>
                </div>
              ) : null}
            </>
          )}
        </div>
      ) : (
        <div className="grid-scroll" ref={scrollRef}>
          {shotState.error || shotState.status === 'failed' || shotState.pollError ? (
            <div className="grid-alert">
              <IconWarning size={14} />
              <span>{shotState.pollError || shotState.error || '截图生成失败'}</span>
            </div>
          ) : null}
          <ScreenshotGrid
            screenshots={shotState.screenshots}
            expected={shotState.expected}
            status={shotState.status}
            loading={shotState.loading}
            onOpen={(index) => setLightboxIndex(index)}
          />
        </div>
      )}

      {lightboxOpen ? null : dock}

      <Lightbox
        open={lightboxOpen}
        title={current.filename}
        images={shotState.screenshots}
        index={lightboxIndex ?? 0}
        status={shotState.status}
        error={shotState.error}
        loading={shotState.loading}
        retrying={shotState.retrying}
        onIndexChange={(index) => setLightboxIndex(index)}
        onClose={() => setLightboxIndex(null)}
        onRetry={retryScreenshots}
        onPreviewVideo={() =>
          setVideoPreview({
            id: current.id,
            filename: current.filename,
            size: current.size,
            duration: current.duration,
          })
        }
      />

      {folderPreview ? (
        <FolderMovieLightbox
          movie={folderPreview}
          onClose={() => setFolderPreview(null)}
          onPreviewVideo={() =>
            setVideoPreview({
              id: folderPreview.id,
              filename: folderPreview.filename,
              size: folderPreview.size,
              duration: folderPreview.duration,
            })
          }
        />
      ) : null}

      <VideoPreviewModal
        open={videoPreview !== null}
        movieId={videoPreview?.id ?? null}
        filename={videoPreview?.filename ?? ''}
        size={videoPreview?.size}
        duration={videoPreview?.duration}
        onClose={() => setVideoPreview(null)}
      />

      <ShortcutHelpModal
        open={shortcutHelpOpen}
        onClose={() => setShortcutHelpOpen(false)}
      />

      <ConfirmDialog
        open={folderConfirmOpen}
        title="整文件夹标记为不保留"
        danger
        busy={folderBatchBusy}
        error={folderBatchError}
        confirmLabel={`确认标记 ${folderBatchCount} 部`}
        onCancel={() => {
          if (folderBatchBusy) return;
          setFolderConfirmOpen(false);
          setFolderBatchError(null);
        }}
        onConfirm={() => void runFolderBatch()}
        warning={
          <>
            将把当前文件夹内 <strong>{folderBatchCount} 部影片</strong>改为“不保留”
            {validKeepIds.size > 0
              ? `；已勾选“保留”的 ${validKeepIds.size} 部除外`
              : ''}
            。
            <br />
            这里只修改分类，<strong>不会立即删除源文件</strong>；只影响本文件夹直接包含的文件，不会影响子文件夹。
          </>
        }
      >
        <p className="muted">
          文件夹：<code className="inline-code">{folderData?.folder ?? ''}</code>
        </p>
        {validKeepIds.size > 0 ? (
          <p className="muted">已勾选保留：{validKeepIds.size} 部</p>
        ) : null}
      </ConfirmDialog>
    </div>
  );
}
